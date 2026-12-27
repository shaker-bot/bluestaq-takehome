from fastapi import APIRouter, HTTPException, Response, status
from sqlalchemy import func, select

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
    if target.role == Role.ADMIN:
        admins = session.scalar(
            select(func.count())
            .select_from(Membership)
            .where(Membership.team_id == team_id, Membership.role == Role.ADMIN)
        )
        if admins == 1:
            raise HTTPException(status.HTTP_409_CONFLICT, "A team must keep at least one admin")
    session.delete(target)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
