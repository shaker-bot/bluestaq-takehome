"""Every access rule in the service lives here, so it can be read (and reviewed) in one place.

Notes
  - read / edit:  the owner, or any member of the team the note is shared with
  - delete:       the owner, or an admin of the team the note is shared with
  - share/unshare (change team_id): the owner only, and only into a team they belong to
Teams
  - view:           members
  - add members:    admins
  - remove members: admins, or anyone removing themselves (leaving)

Anything a user cannot read is reported as 404, not 403, so note and team IDs
don't leak across team boundaries.
"""

from fastapi import HTTPException, status
from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.orm import Session

from notes_service.models import Membership, Note, Role, Team, User


def not_found(kind: str) -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, f"{kind} not found")


def forbidden(detail: str) -> HTTPException:
    return HTTPException(status.HTTP_403_FORBIDDEN, detail)


def membership(session: Session, user: User, team_id: str) -> Membership | None:
    return session.get(Membership, (team_id, user.id))


def require_team_member(session: Session, user: User, team_id: str) -> tuple[Team, Membership]:
    m = membership(session, user, team_id)
    if m is None:
        raise not_found("Team")
    return m.team, m


def visible_notes_clause(user: User) -> ColumnElement[bool]:
    my_team_ids = select(Membership.team_id).where(Membership.user_id == user.id)
    return or_(Note.owner_id == user.id, Note.team_id.in_(my_team_ids))


def get_readable_note(session: Session, user: User, note_id: str) -> Note:
    note = session.scalar(select(Note).where(Note.id == note_id, visible_notes_clause(user)))
    if note is None:
        raise not_found("Note")
    return note


def check_can_delete(session: Session, user: User, note: Note) -> None:
    if note.owner_id == user.id:
        return
    m = membership(session, user, note.team_id) if note.team_id else None
    if m is None or m.role != Role.ADMIN:
        raise forbidden("Only the note's owner or a team admin can delete it")


def check_can_share(session: Session, user: User, note: Note, team_id: str | None) -> None:
    if note.owner_id != user.id:
        raise forbidden("Only the note's owner can change which team it is shared with")
    if team_id is not None and membership(session, user, team_id) is None:
        raise not_found("Team")
