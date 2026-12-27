import base64
import json

import pytest


def create_note(client, headers, **fields):
    r = client.post("/notes", json={"title": "Untitled", **fields}, headers=headers)
    assert r.status_code == 201, r.text
    return r.json()


def patch(client, headers, note, etag=None, **fields):
    if_match = etag if etag is not None else f'"{note["version"]}"'
    return client.patch(
        f"/notes/{note['id']}", json=fields, headers={**headers, "If-Match": if_match}
    )


# --- CRUD -----------------------------------------------------------------


def test_create_and_fetch_private_note(client, make_user):
    alice = make_user("alice")
    r = client.post("/notes", json={"title": "  Standup  ", "body": "- ship it"}, headers=alice)
    assert r.status_code == 201
    note = r.json()
    assert note["title"] == "Standup"
    assert note["version"] == 1
    assert note["team_id"] is None
    assert r.headers["etag"] == '"1"'
    assert r.headers["location"] == f"/notes/{note['id']}"

    got = client.get(f"/notes/{note['id']}", headers=alice)
    assert got.status_code == 200
    assert got.json() == note
    assert got.headers["etag"] == '"1"'


@pytest.mark.parametrize(
    "payload",
    [{}, {"title": ""}, {"title": "x" * 201}, {"title": "ok", "body": "x" * 100_001}],
)
def test_create_validation(client, make_user, payload):
    assert client.post("/notes", json=payload, headers=make_user("alice")).status_code == 422


def test_update_bumps_version_and_tracks_editor(client, make_user):
    alice = make_user("alice")
    note = create_note(client, alice, title="Draft", body="v1")

    r = patch(client, alice, note, body="v2")
    assert r.status_code == 200
    updated = r.json()
    assert updated["title"] == "Draft"
    assert updated["body"] == "v2"
    assert updated["version"] == 2
    assert updated["updated_at"] > note["updated_at"]
    assert r.headers["etag"] == '"2"'


def test_update_rejects_null_title(client, make_user):
    alice = make_user("alice")
    note = create_note(client, alice)
    assert patch(client, alice, note, title=None).status_code == 422


def test_delete(client, make_user):
    alice = make_user("alice")
    note = create_note(client, alice)
    assert client.delete(f"/notes/{note['id']}", headers=alice).status_code == 204
    assert client.get(f"/notes/{note['id']}", headers=alice).status_code == 404


# --- Optimistic concurrency ---------------------------------------------


def test_patch_requires_if_match(client, make_user):
    alice = make_user("alice")
    note = create_note(client, alice)
    r = client.patch(f"/notes/{note['id']}", json={"body": "x"}, headers=alice)
    assert r.status_code == 428


def test_stale_write_is_rejected_not_lost(client, make_user, make_team):
    alice, bob = make_user("alice"), make_user("bob")
    team_id = make_team(alice, "bob")
    note = create_note(client, alice, team_id=team_id, body="original")

    assert patch(client, alice, note, body="alice's edit").status_code == 200

    stale = patch(client, bob, note, body="bob's edit")
    assert stale.status_code == 412
    assert stale.headers["etag"] == '"2"'

    current = client.get(f"/notes/{note['id']}", headers=bob).json()
    assert current["body"] == "alice's edit"
    assert patch(client, bob, current, body="bob's edit").status_code == 200


def test_if_match_star_overwrites_unconditionally(client, make_user):
    alice = make_user("alice")
    note = create_note(client, alice)
    patch(client, alice, note, body="v2")
    assert patch(client, alice, note, etag="*", body="forced").json()["version"] == 3


def test_malformed_if_match(client, make_user):
    alice = make_user("alice")
    note = create_note(client, alice)
    assert patch(client, alice, note, etag='"abc"', body="x").status_code == 400
    oversized = '"' + "9" * 30 + '"'
    assert patch(client, alice, note, etag=oversized, body="x").status_code == 400
    r = client.delete(f"/notes/{note['id']}", headers={**alice, "If-Match": oversized})
    assert r.status_code == 400


def test_conditional_delete(client, make_user):
    alice = make_user("alice")
    note = create_note(client, alice)
    patch(client, alice, note, body="v2")
    url = f"/notes/{note['id']}"
    assert client.delete(url, headers={**alice, "If-Match": '"1"'}).status_code == 412
    assert client.delete(url, headers={**alice, "If-Match": '"2"'}).status_code == 204


# --- Access control -------------------------------------------------------


def test_private_notes_are_invisible_to_others(client, make_user, make_team):
    alice, bob = make_user("alice"), make_user("bob")
    make_team(alice, "bob")
    note = create_note(client, alice)

    assert client.get(f"/notes/{note['id']}", headers=bob).status_code == 404
    assert patch(client, bob, note, body="x").status_code == 404
    assert client.delete(f"/notes/{note['id']}", headers=bob).status_code == 404
    assert client.get("/notes", headers=bob).json()["items"] == []


def test_team_members_can_read_and_edit_shared_notes(client, make_user, make_team):
    alice, bob, eve = make_user("alice"), make_user("bob"), make_user("eve")
    team_id = make_team(alice, "bob")
    note = create_note(client, alice, team_id=team_id)

    assert client.get(f"/notes/{note['id']}", headers=bob).status_code == 200
    r = patch(client, bob, note, body="bob was here")
    assert r.status_code == 200
    assert r.json()["updated_by_id"] == bob["X-User-Id"]
    assert r.json()["owner_id"] == alice["X-User-Id"]

    assert client.get(f"/notes/{note['id']}", headers=eve).status_code == 404


def test_cannot_create_note_in_someone_elses_team(client, make_user, make_team):
    alice, eve = make_user("alice"), make_user("eve")
    team_id = make_team(alice)
    r = client.post("/notes", json={"title": "sneaky", "team_id": team_id}, headers=eve)
    assert r.status_code == 404


def test_only_owner_can_change_sharing(client, make_user, make_team):
    alice, bob = make_user("alice"), make_user("bob")
    team_id = make_team(alice, "bob")
    note = create_note(client, alice, team_id=team_id)

    assert patch(client, bob, note, team_id=None).status_code == 403

    r = patch(client, alice, note, team_id=None)
    assert r.status_code == 200
    assert client.get(f"/notes/{note['id']}", headers=bob).status_code == 404


def test_owner_cannot_share_into_team_they_are_not_in(client, make_user, make_team):
    alice, eve = make_user("alice"), make_user("eve")
    eves_team = make_team(eve, name="Eve's")
    note = create_note(client, alice)
    assert patch(client, alice, note, team_id=eves_team).status_code == 404


def test_delete_permissions(client, make_user, make_team):
    alice, bob, carol = make_user("alice"), make_user("bob"), make_user("carol")
    team_id = make_team(alice, "bob", "carol")
    carols_note = create_note(client, carol, team_id=team_id)

    assert client.delete(f"/notes/{carols_note['id']}", headers=bob).status_code == 403
    assert client.delete(f"/notes/{carols_note['id']}", headers=alice).status_code == 204


def test_leaving_team_revokes_access_but_owner_keeps_notes(client, make_user, make_team):
    alice, bob = make_user("alice"), make_user("bob")
    team_id = make_team(alice, "bob")
    alices = create_note(client, alice, team_id=team_id)
    bobs = create_note(client, bob, team_id=team_id)

    client.delete(f"/teams/{team_id}/members/{bob['X-User-Id']}", headers=bob)

    assert client.get(f"/notes/{alices['id']}", headers=bob).status_code == 404
    assert client.get(f"/notes/{bobs['id']}", headers=bob).status_code == 200
    assert client.get(f"/notes/{bobs['id']}", headers=alice).status_code == 200


# --- Listing, search, pagination -----------------------------------------


def test_list_includes_own_and_team_notes_newest_first(client, make_user, make_team):
    alice, bob = make_user("alice"), make_user("bob")
    team_id = make_team(alice, "bob")
    a = create_note(client, alice, title="alice private")
    b = create_note(client, bob, title="bob shared", team_id=team_id)
    c = create_note(client, bob, title="bob private")

    ids = [n["id"] for n in client.get("/notes", headers=alice).json()["items"]]
    assert ids == [b["id"], a["id"]]
    ids = [n["id"] for n in client.get("/notes", headers=bob).json()["items"]]
    assert ids == [c["id"], b["id"]]

    patch(client, alice, a, body="touched")
    ids = [n["id"] for n in client.get("/notes", headers=alice).json()["items"]]
    assert ids == [a["id"], b["id"]]


def test_filter_by_team(client, make_user, make_team):
    alice, eve = make_user("alice"), make_user("eve")
    team_id = make_team(alice)
    shared = create_note(client, alice, team_id=team_id)
    create_note(client, alice)

    r = client.get("/notes", params={"team_id": team_id}, headers=alice)
    assert [n["id"] for n in r.json()["items"]] == [shared["id"]]
    assert client.get("/notes", params={"team_id": team_id}, headers=eve).status_code == 404


def test_search_matches_title_or_body_case_insensitively(client, make_user):
    alice = make_user("alice")
    t = create_note(client, alice, title="Quarterly ROADMAP")
    b = create_note(client, alice, title="Retro", body="roadmap slipped")
    create_note(client, alice, title="Lunch")

    r = client.get("/notes", params={"q": "roadmap"}, headers=alice)
    assert {n["id"] for n in r.json()["items"]} == {t["id"], b["id"]}


def test_search_treats_wildcards_literally(client, make_user):
    alice = make_user("alice")
    pct = create_note(client, alice, title="Hit 100% of goals")
    create_note(client, alice, title="Hit 1000 of goals")

    r = client.get("/notes", params={"q": "100%"}, headers=alice)
    assert [n["id"] for n in r.json()["items"]] == [pct["id"]]
    assert client.get("/notes", params={"q": "_"}, headers=alice).json()["items"] == []


def test_cursor_pagination_walks_every_note_exactly_once(client, make_user):
    alice = make_user("alice")
    created = [create_note(client, alice, title=f"n{i}")["id"] for i in range(7)]

    seen, cursor = [], None
    while True:
        params = {"limit": 3, **({"cursor": cursor} if cursor else {})}
        page = client.get("/notes", params=params, headers=alice).json()
        seen += [n["id"] for n in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break

    assert seen == list(reversed(created))


def test_invalid_cursor_and_limit(client, make_user):
    alice = make_user("alice")
    assert client.get("/notes", params={"cursor": "garbage!"}, headers=alice).status_code == 400
    assert client.get("/notes", params={"limit": 0}, headers=alice).status_code == 422
    assert client.get("/notes", params={"limit": 101}, headers=alice).status_code == 422


def test_cursor_without_timezone_is_rejected(client, make_user):
    alice = make_user("alice")
    raw = json.dumps({"u": "2024-01-01T00:00:00", "i": "x"})
    cursor = base64.urlsafe_b64encode(raw.encode()).decode()
    assert client.get("/notes", params={"cursor": cursor}, headers=alice).status_code == 400
