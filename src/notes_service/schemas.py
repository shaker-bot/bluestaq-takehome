from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints, model_validator

from notes_service.models import Role

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Body = Annotated[str, Field(max_length=100_000)]


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class UserCreate(BaseModel):
    email: EmailStr
    name: Name


class UserOut(ORMModel):
    id: str
    email: str
    name: str
    created_at: datetime


class UserWithToken(BaseModel):
    user: UserOut
    token: str = Field(description="Bearer token. Shown once; only its hash is stored.")


class TeamCreate(BaseModel):
    name: Name


class TeamOut(ORMModel):
    id: str
    name: str
    created_at: datetime


class MemberOut(BaseModel):
    user: UserOut
    role: Role
    joined_at: datetime


class TeamDetail(TeamOut):
    members: list[MemberOut]


class MemberAdd(BaseModel):
    email: EmailStr
    role: Role = Role.MEMBER


class NoteCreate(BaseModel):
    title: Title
    body: Body = ""
    team_id: str | None = Field(default=None, description="Share with this team; null = private")


class NoteUpdate(BaseModel):
    """Partial update. Omitted fields are untouched; team_id: null un-shares the note."""

    title: Title | None = None
    body: Body | None = None
    team_id: str | None = None

    @model_validator(mode="after")
    def _reject_null_content(self) -> "NoteUpdate":
        for field in ("title", "body"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self


class NoteOut(ORMModel):
    id: str
    title: str
    body: str
    owner_id: str
    team_id: str | None
    version: int
    created_at: datetime
    updated_at: datetime
    updated_by_id: str | None


class NotePage(BaseModel):
    items: list[NoteOut]
    next_cursor: str | None = Field(description="Pass as ?cursor= to fetch the next page")
