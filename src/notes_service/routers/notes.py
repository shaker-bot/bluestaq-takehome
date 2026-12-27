import base64
import binascii
import json
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Query, Response, status
from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.orm import Session

from notes_service.auth import CurrentUser, DBSession
from notes_service.db import utcnow
from notes_service.models import Note
from notes_service.permissions import (
    check_can_delete,
    check_can_share,
    get_readable_note,
    require_team_member,
    visible_notes_clause,
)
from notes_service.schemas import NoteCreate, NoteOut, NotePage, NoteUpdate

router = APIRouter(prefix="/notes", tags=["notes"])

IfMatch = Annotated[
    str | None,
    Header(description='The note version from its ETag, e.g. "3". "*" skips the check.'),
]


def etag(note: Note) -> str:
    return f'"{note.version}"'


def parse_if_match(value: str | None) -> int | None:
    """Returns the expected version, or None for "*" (match any version)."""
    if value is None:
        return None
    value = value.strip()
    if value == "*":
        return None
    value = value.removeprefix("W/").strip('"')
    # Versions are 64-bit integers; anything longer can't be a real ETag and would
    # overflow when bound. isascii() keeps out digits like "²" that int() rejects.
    if not (value.isascii() and value.isdigit() and len(value) <= 18):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, 'If-Match must be a note ETag, e.g. "3"')
    return int(value)


def precondition_failed(session: Session, note_id: str) -> HTTPException:
    current = session.get(Note, note_id, populate_existing=True)
    if current is None:
        return HTTPException(status.HTTP_404_NOT_FOUND, "Note not found")
    return HTTPException(
        status.HTTP_412_PRECONDITION_FAILED,
        f"Note was modified by someone else (now at version {current.version}). "
        "Re-fetch it, reapply your change, and retry with the new ETag.",
        headers={"ETag": etag(current)},
    )


def encode_cursor(note: Note) -> str:
    raw = json.dumps({"u": note.updated_at.isoformat(), "i": note.id})
    return base64.urlsafe_b64encode(raw.encode()).decode()


def decode_cursor(cursor: str) -> tuple[datetime, str]:
    try:
        data = json.loads(base64.urlsafe_b64decode(cursor.encode()))
        updated_at = datetime.fromisoformat(data["u"])
        if updated_at.tzinfo is None:
            raise ValueError("cursor timestamp has no timezone")
        return updated_at, str(data["i"])
    except (binascii.Error, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid cursor") from exc


def escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@router.post("", status_code=status.HTTP_201_CREATED, response_model=NoteOut)
def create_note(
    payload: NoteCreate, user: CurrentUser, session: DBSession, response: Response
) -> Note:
    if payload.team_id is not None:
        require_team_member(session, user, payload.team_id)
    now = utcnow()
    note = Note(
        owner_id=user.id,
        team_id=payload.team_id,
        title=payload.title,
        body=payload.body,
        created_at=now,
        updated_at=now,
        updated_by_id=user.id,
    )
    session.add(note)
    session.commit()
    response.headers["ETag"] = etag(note)
    response.headers["Location"] = f"/notes/{note.id}"
    return note


@router.get("", response_model=NotePage)
def list_notes(
    user: CurrentUser,
    session: DBSession,
    team_id: Annotated[str | None, Query(description="Only notes shared with this team")] = None,
    q: Annotated[
        str | None,
        Query(min_length=1, max_length=200, description="Case-insensitive title/body search"),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query(description="next_cursor from the previous page")] = None,
) -> NotePage:
    """Notes visible to the caller, most recently updated first."""
    stmt = select(Note).where(visible_notes_clause(user))
    if team_id is not None:
        require_team_member(session, user, team_id)
        stmt = stmt.where(Note.team_id == team_id)
    if q:
        pattern = f"%{escape_like(q)}%"
        stmt = stmt.where(
            or_(Note.title.ilike(pattern, escape="\\"), Note.body.ilike(pattern, escape="\\"))
        )
    if cursor:
        after_ts, after_id = decode_cursor(cursor)
        stmt = stmt.where(
            or_(
                Note.updated_at < after_ts,
                and_(Note.updated_at == after_ts, Note.id < after_id),
            )
        )
    stmt = stmt.order_by(Note.updated_at.desc(), Note.id.desc()).limit(limit + 1)
    rows = list(session.scalars(stmt))
    has_more = len(rows) > limit
    items = rows[:limit]
    return NotePage(
        items=[NoteOut.model_validate(n) for n in items],
        next_cursor=encode_cursor(items[-1]) if has_more else None,
    )


@router.get("/{note_id}", response_model=NoteOut)
def get_note(note_id: str, user: CurrentUser, session: DBSession, response: Response) -> Note:
    note = get_readable_note(session, user, note_id)
    response.headers["ETag"] = etag(note)
    return note


@router.patch("/{note_id}", response_model=NoteOut)
def update_note(
    note_id: str,
    payload: NoteUpdate,
    user: CurrentUser,
    session: DBSession,
    response: Response,
    if_match: IfMatch = None,
) -> Note:
    """Partially update a note. Requires If-Match so concurrent edits can't silently clobber."""
    if if_match is None:
        raise HTTPException(
            status.HTTP_428_PRECONDITION_REQUIRED,
            'Send If-Match with the note\'s ETag (or "*" to overwrite unconditionally)',
        )
    expected = parse_if_match(if_match)
    note = get_readable_note(session, user, note_id)
    changes = payload.model_dump(exclude_unset=True)
    if "team_id" in changes and changes["team_id"] != note.team_id:
        check_can_share(session, user, note, changes["team_id"])

    if not changes:
        if expected is not None and expected != note.version:
            raise precondition_failed(session, note.id)
        response.headers["ETag"] = etag(note)
        return note

    # Compare-and-swap in a single UPDATE so two concurrent writers can't both pass the
    # version check (a read-then-write in Python would have that race).
    stmt = update(Note).where(Note.id == note.id)
    if expected is not None:
        stmt = stmt.where(Note.version == expected)
    stmt = stmt.values(
        **changes,
        version=Note.version + 1,
        updated_at=utcnow(),
        updated_by_id=user.id,
    ).execution_options(synchronize_session=False)
    if session.execute(stmt).rowcount == 0:
        session.rollback()
        raise precondition_failed(session, note.id)
    session.commit()
    session.refresh(note)
    response.headers["ETag"] = etag(note)
    return note


@router.delete("/{note_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_note(
    note_id: str, user: CurrentUser, session: DBSession, if_match: IfMatch = None
) -> Response:
    """Delete a note. If-Match is optional here; when sent it is enforced."""
    expected = parse_if_match(if_match)
    note = get_readable_note(session, user, note_id)
    check_can_delete(session, user, note)
    stmt = delete(Note).where(Note.id == note.id)
    if expected is not None:
        stmt = stmt.where(Note.version == expected)
    if session.execute(stmt.execution_options(synchronize_session=False)).rowcount == 0:
        session.rollback()
        raise precondition_failed(session, note.id)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
