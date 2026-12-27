from fastapi import APIRouter, HTTPException, Response, status
from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import aliased

from notes_service.auth import CurrentUser, DBSession
from notes_service.models import Membership, Role, Team, User
from notes_service.permissions import forbidden, not_found, require_team_member
from notes_service.schemas import MemberAdd, MemberOut, TeamCreate, TeamDetail, TeamOut, UserOut

router = APIRouter(prefix="/teams", tags=["teams"])


def _member_out(m: Membership) -> MemberOut:
    return MemberOut(user=UserOut.model_validate(m.user), role=m.role, joined_at=m.created_at)


def _team_detail(team: Team) -> TeamDetail:
    members = sorted(team.memberships, key=lambda m: m.created_at)
    return TeamDetail(
        id=team.id,
        name=team.name,
        created_at=team.created_at,
        members=[_member_out(m) for m in members],
    )


@router.post("", status_code=status.HTTP_201_CREATED, response_model=TeamDetail)
def create_team(payload: TeamCreate, user: CurrentUser, session: DBSession) -> TeamDetail:
    team = Team(name=payload.name)
    team.memberships.append(Membership(user=user, role=Role.ADMIN))
    session.add(team)
    session.commit()
    return _team_detail(team)


@router.get("", response_model=list[TeamOut])
def list_my_teams(user: CurrentUser, session: DBSession) -> list[Team]:
    stmt = (
        select(Team)
        .join(Membership)
        .where(Membership.user_id == user.id)
        .order_by(Team.created_at, Team.id)
    )
    return list(session.scalars(stmt))


@router.get("/{team_id}", response_model=TeamDetail)
def get_team(team_id: str, user: CurrentUser, session: DBSession) -> TeamDetail:
    team, _ = require_team_member(session, user, team_id)
    return _team_detail(team)


@router.post("/{team_id}/members", status_code=status.HTTP_201_CREATED, response_model=MemberOut)
def add_member(
    team_id: str, payload: MemberAdd, user: CurrentUser, session: DBSession
) -> MemberOut:
    _, mine = require_team_member(session, user, team_id)
    if mine.role != Role.ADMIN:
        raise forbidden("Only team admins can add members")
    invitee = session.scalar(select(User).where(User.email == payload.email.lower()))
    if invitee is None:
        raise not_found("User")
    if session.get(Membership, (team_id, invitee.id)):
        raise HTTPException(status.HTTP_409_CONFLICT, "User is already a member of this team")
    m = Membership(team_id=team_id, user=invitee, role=payload.role)
    session.add(m)
    session.commit()
    return _member_out(m)


@router.delete("/{team_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_member(team_id: str, user_id: str, user: CurrentUser, session: DBSession) -> Response:
    _, mine = require_team_member(session, user, team_id)
    if user_id != user.id and mine.role != Role.ADMIN:
        raise forbidden("Only team admins can remove other members")
    target = session.get(Membership, (team_id, user_id))
    if target is None:
        raise not_found("Member")
    # Check-and-delete in one statement, so two admins leaving at the same moment can't
    # both pass a "there is another admin" check and leave the team with none. SQLite runs
    # the statement under its write lock; the row lock on the team serializes it elsewhere.
    session.execute(select(Team.id).where(Team.id == team_id).with_for_update())
    other = aliased(Membership)
    admin_count = (
        select(func.count())
        .select_from(other)
        .where(other.team_id == team_id, other.role == Role.ADMIN)
        .scalar_subquery()
    )
    stmt = delete(Membership).where(
        Membership.team_id == team_id,
        Membership.user_id == user_id,
        or_(Membership.role != Role.ADMIN, admin_count > 1),
    )
    if session.execute(stmt.execution_options(synchronize_session=False)).rowcount == 0:
        session.rollback()
        if session.get(Membership, (team_id, user_id), populate_existing=True) is None:
            raise not_found("Member")
        raise HTTPException(status.HTTP_409_CONFLICT, "A team must keep at least one admin")
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
