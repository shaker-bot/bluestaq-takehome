from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select

from notes_service.auth import CurrentUser, DBSession, generate_token, hash_token
from notes_service.models import User
from notes_service.schemas import UserCreate, UserOut, UserWithToken

router = APIRouter(tags=["users"])


@router.post("/users", status_code=status.HTTP_201_CREATED, response_model=UserWithToken)
def register(payload: UserCreate, session: DBSession) -> UserWithToken:
    email = payload.email.lower()
    if session.scalar(select(User.id).where(User.email == email)):
        raise HTTPException(status.HTTP_409_CONFLICT, "A user with that email already exists")
    token = generate_token()
    user = User(email=email, name=payload.name, token_hash=hash_token(token))
    session.add(user)
    session.commit()
    return UserWithToken(user=UserOut.model_validate(user), token=token)


@router.get("/users/me", response_model=UserOut)
def me(user: CurrentUser) -> User:
    return user
