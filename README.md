# Team Notes API

A REST backend for a note-taking service shared across several small teams. Users capture
notes privately, share them with a team, and edit them together without overwriting each
other's work.

**Stack:** Python 3.12, FastAPI, SQLAlchemy 2, SQLite, pytest. Dependencies are managed with [uv](https://docs.astral.sh/uv/).

## Running it

```bash
# Install uv if you don't have it: https://docs.astral.sh/uv/getting-started/installation/
uv sync                 # creates .venv and installs locked dependencies
uv run notes-service    # serves on http://127.0.0.1:8765
```

Interactive API docs (OpenAPI / Swagger UI) are at <http://127.0.0.1:8765/docs>.

| Env var        | Default                 | Purpose                    |
| -------------- | ----------------------- | -------------------------- |
| `DATABASE_URL` | `sqlite:///./notes.db`  | Any SQLAlchemy URL         |
| `HOST`, `PORT` | `127.0.0.1`, `8765`     | Bind address               |

Tables are created on startup, so no separate migration step is needed.

```bash
uv run pytest           # 39 tests, about 3 seconds
uv run ruff check . && uv run ruff format --check .
```

## A two-minute tour

```bash
B=http://127.0.0.1:8765
# 1. Register. The token is returned exactly once.
curl -s -X POST $B/users -H 'content-type: application/json' \
  -d '{"email":"alice@example.com","name":"Alice"}'
#    → {"user": {...}, "token": "<ALICE_TOKEN>"}
A="authorization: Bearer <ALICE_TOKEN>"

# 2. Create a team (you become its admin) and add an existing user.
curl -s -X POST $B/teams -H "$A" -H 'content-type: application/json' -d '{"name":"Platform"}'
curl -s -X POST $B/teams/<TEAM_ID>/members -H "$A" -H 'content-type: application/json' \
  -d '{"email":"bob@example.com"}'

# 3. Write a note and share it with the team. The response carries ETag: "1".
curl -s -i -X POST $B/notes -H "$A" -H 'content-type: application/json' \
  -d '{"title":"Incident review","body":"Timeline TBD","team_id":"<TEAM_ID>"}'

# 4. Edit it. You must say which version you are editing.
curl -s -i -X PATCH $B/notes/<NOTE_ID> -H "$A" -H 'If-Match: "1"' \
  -H 'content-type: application/json' -d '{"body":"09:14 alert fired"}'
#    → 200, ETag: "2". Anyone else still holding "1" now gets 412 instead of clobbering it.

# 5. Search and page through everything you can see.
curl -s "$B/notes?q=incident&limit=20" -H "$A"
```

## API

All endpoints except `POST /users` and `GET /healthz` require `Authorization: Bearer <token>`.
Errors use FastAPI's shape: `{"detail": "..."}`.

| Method & path                          | What it does                                                         |
| -------------------------------------- | -------------------------------------------------------------------- |
| `POST /users`                          | Register and receive an API token. Returns 409 if the email is taken. |
| `GET /users/me`                        | The caller                                                           |
| `POST /teams`                          | Create a team; the caller becomes its admin.                         |
| `GET /teams`                           | Teams the caller belongs to                                          |
| `GET /teams/{id}`                      | Team with its members (members only)                                 |
| `POST /teams/{id}/members`             | Add an existing user by email, as `member` or `admin` (admins only)   |
| `DELETE /teams/{id}/members/{user_id}` | Remove a member (admins), or leave the team yourself. The last admin can't leave. |
| `POST /notes`                          | Create a note: `{title, body?, team_id?}`. Omit `team_id` for a private note. |
| `GET /notes`                           | Notes the caller can see, newest-updated first. Accepts `?team_id=`, `?q=`, `?limit=` (1–100) and `?cursor=`. |
| `GET /notes/{id}`                      | One note, with an `ETag` header                                      |
| `PATCH /notes/{id}`                    | Partial update of `title`, `body` and `team_id`. `If-Match` is **required**. |
| `DELETE /notes/{id}`                   | Delete (owner or team admin). `If-Match` is optional and enforced when sent. |

### Status codes worth knowing

- **404** means the resource doesn't exist *or you can't see it*. These cases are deliberately indistinguishable.
- **403** means you can see the resource, but this action isn't allowed. For example, a team member tries to delete someone else's note.
- **412** means your `If-Match` version is stale. The response includes the current `ETag`.
- **428** means a `PATCH` was sent without `If-Match`.

## Data model

```
users        (id, email UNIQUE, name, token_hash UNIQUE, created_at)
teams        (id, name, created_at)
memberships  (team_id, user_id) PK, role ∈ {admin, member}, created_at
notes        (id, owner_id → users, team_id → teams NULLABLE, title, body,
              version, created_at, updated_at, updated_by_id → users)
```

IDs are random UUIDs, so they don't reveal how many notes or teams exist and can't be guessed
sequentially. Notes have composite indexes on `(owner_id, updated_at, id)` and `(team_id, updated_at, id)`. Each one finds its half of the "notes I can see" query (mine, and my teams'). The two halves are then merged and sorted, which is the first thing I'd rework; see the end of this document.

## The three design decisions I spent the most time on

### 1. Sharing model: one owner, optionally shared with one team

I considered three options:

- Per-note ACLs, where any user or team can be added to any note.
- Team-owned notes only.
- What I chose: **a note belongs to its author and may be shared with at most one team.**

This covers the two jobs in the brief: *capture* (a private scratchpad) and *share with my team*. It avoids the complexity of ACLs, which needs grant tables, inheritance questions and much harder "what can I see?" queries. The rules are:

| Action                    | Allowed for                                                   |
| ------------------------- | ------------------------------------------------------------- |
| Read and edit             | the owner, and every member of the note's team                |
| Delete                    | the owner, and admins of the note's team                      |
| Share, move or unshare    | the owner only, and only into a team they belong to           |

These are small teams that trust each other, so every member can edit shared notes, as in a shared doc. Deleting is destructive and irreversible in v1, so it is limited to the owner and team admins. If someone leaves a team, they lose access to that team's notes but keep the notes they own.

Every rule lives in [`permissions.py`](src/notes_service/permissions.py) instead of being spread across handlers, so a reviewer can audit access control in one file. Listing reuses the same visibility predicate (`visible_notes_clause`) as single-note reads. That way "can I fetch it?" and "does it show up in my list?" can't drift apart. Unreadable resources return **404 rather than 403**, so you can't probe for notes or teams you don't belong to.

### 2. Concurrent edits: optimistic concurrency with ETag / If-Match

Shared notes are edited by several people, so lost updates are the main correctness risk. Here is what can happen with last-write-wins: Alice and Bob both open v1, and Alice saves. Then Bob saves and silently erases Alice's paragraph. I considered these approaches:

- **Last-write-wins.** The simplest option, but it causes silent data loss, which is the worst failure mode for a notes app.
- **Pessimistic locks (check-out / check-in).** Abandoned locks need expiry and admin overrides, and they block colleagues.
- **Real-time merging (OT or CRDTs).** The right end state for a live editor, but far outside the scope of a REST backend.
- **Optimistic concurrency (what I chose).** Each note has a `version` that is exposed as its `ETag`. `PATCH` must send `If-Match: "<version>"`. A stale version gets **412 Precondition Failed** with the current ETag, so the client can re-fetch, merge and retry. This uses standard HTTP semantics (RFC 9110), so off-the-shelf HTTP clients and caches already understand it.

Two details matter:

- **The check is atomic.** The handler doesn't read the version in Python and then write, because two concurrent requests could both pass that check. It issues a single `UPDATE … SET version = version + 1 WHERE id = ? AND version = ?`, and zero affected rows means 412. [`test_concurrency.py`](tests/test_concurrency.py) fires eight simultaneous writers carrying the same ETag at a file-backed database and asserts that exactly one wins. I confirmed that this test **fails** against a naive read-then-write implementation. The same rule protects team membership: "a team must keep one admin" is checked and applied in one conditional `DELETE`, with its own two-admins-leave-at-once test.
- **`If-Match` is required on PATCH (428 if missing).** If it were optional, the safe path would be opt-in, and most clients would skip it. A client that really wants to overwrite must say so explicitly with `If-Match: *`. On `DELETE` the header is optional, which is a deliberate concession to simple clients. It is enforced when sent.

### 3. Listing: keyset pagination over "everything I can see", plus search

The main read is "show me my notes", meaning my private notes plus my teams' notes, most recently updated first. I used **keyset (cursor) pagination** on `(updated_at, id)` instead of `OFFSET`:

- It doesn't skip or duplicate rows when new notes are inserted while someone is paging.
- A page deep in the list costs the same as the first page, whereas `OFFSET` has to walk past all the earlier rows.

One honest limit: because visibility is "mine OR my teams'", the database currently collects every visible note and sorts them before taking a page. Paging is stable and correct, but each page costs in proportion to how many notes you can see. The fix is listed under "with more time".

The cursor is opaque (base64 JSON), so the encoding can change without breaking clients. `id` is the tie-breaker, so ordering is total even when timestamps collide. One known tradeoff: sorting by *updated* time means that a note edited mid-pagination jumps to the front. A client already partway through will miss it in that pass. I chose "recently updated first" because it matches what a notes user expects, and accepted this edge case. Sorting by `created_at` would remove the edge case but give a less useful default.

Search is a case-insensitive substring match on title and body. User input is escaped, so `%` and `_` are matched literally rather than treated as wildcards. This is deliberately simple; see below.

### Smaller choices

- **Auth is a stand-in.** `POST /users` issues a random 256-bit bearer token, and only its SHA-256 hash is stored. A fast hash is fine for high-entropy random tokens, unlike passwords. This keeps the service runnable and testable without an identity provider. In production I would delegate to the company's SSO or OIDC and validate JWTs. Nothing outside [`auth.py`](src/notes_service/auth.py) would need to change, because everything else depends only on `CurrentUser`.
- **SQLite with SQLAlchemy.** There is nothing to install, and reviewers can run it immediately. The data is relational, with memberships and joins for visibility. The code avoids SQLite-specific SQL, so pointing `DATABASE_URL` at Postgres is the intended production path. Timestamps go through a small `UTCDateTime` type, so the API always returns timezone-aware UTC even though SQLite has no such column type.
- **Validation at the edge.** Pydantic enforces lengths: titles are 1–200 characters after trimming, and bodies are at most 100,000 characters. An explicit `null` for `title` or `body` in a PATCH returns 422. `team_id: null` is meaningful: it unshares the note.

## If I had more time: what I'd change and improve

**Change first** (these are the limits of the current design, in the order they would bite)
- **Search.** `LIKE '%term%'` scans every visible note and doesn't rank results. I'd use Postgres full-text search (`tsvector` with a GIN index) or SQLite FTS5, with relevance ranking.
- **The list query.** Rewrite it as a `UNION ALL` of "my notes" and "my teams' notes", each ordered and limited by its own index, so a page no longer sorts everything the caller can see.
- **List payloads.** Lists should return a title and a snippet, with the full body from `GET /notes/{id}`.
- **Postgres in production.** SQLite is one file with one writer and no replication. The code is written to be portable, but the suite has only ever run on SQLite, so the first step is running it against Postgres in CI. I already know of two differences to handle: Postgres rejects NUL characters in text, and case-insensitive matching follows its collation rather than ASCII.
- **Schema migrations.** Tables are created at startup, which can't evolve a schema. I'd add Alembic.
- **Real identity.** Anyone can self-register any email and the token never expires. I'd delegate to SSO or OIDC, and until then add token expiry, rotation and revocation.

**Tighten** (correctness edges I know about and haven't closed)
- **Re-check access inside the write.** `PATCH` and `DELETE` confirm the caller can see the note, then write by ID. Someone removed from a team mid-request can still land one edit. The visibility clause belongs in the `UPDATE` and `DELETE` themselves.
- **Lean on the unique constraints.** Registration and add-member check for a duplicate and then insert. Two simultaneous requests would hit the constraint and surface as a 500 instead of a 409.
- **Stricter `If-Match` parsing.** It accepts weak and unquoted ETags and rejects a valid list of them; RFC 9110 says otherwise on both counts.
- **Require `If-Match` on `DELETE`** once deletes are recoverable.

**Add**
- **Revision history and soft delete (trash).** Every write already bumps `version`, so storing each revision in a `note_revisions` table is a small step. That enables "see what changed", restoring old versions, and undoing accidental deletes. I'd then let members delete, since it would no longer be irreversible.
- **Team management gaps:** changing a member's role, renaming a team, deleting a team (shared notes would revert to private, which the foreign key already does with `ON DELETE SET NULL`), and inviting people who haven't signed up yet.
- **Sharing with more than one team,** if real usage shows the one-team limit hurting. The visibility predicate in `permissions.py` is the single place that would change for reads.
- **Tags and pinning,** plus filtering by owner and by "private only".
- **Operational basics:** structured logging, request IDs, metrics, rate limiting, a Dockerfile and CI running the tests and ruff.
- **Real-time collaboration,** if teams edit the same note simultaneously often enough that 412-and-retry becomes painful. I'd move to CRDT-based sync (for example Yjs) over WebSockets, keeping this API for everything else.

## Project layout

```
src/notes_service/
  app.py           app factory, router wiring, health check
  auth.py          bearer-token authentication
  permissions.py   every access rule, in one place
  models.py        SQLAlchemy models
  schemas.py       request/response models and validation
  db.py            engine/session setup, UTC datetime type
  routers/         users, teams, notes
tests/             API-level tests with an in-memory DB, plus a file-DB concurrency test
```
