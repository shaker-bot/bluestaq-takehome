import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from notes_service.db import Base, make_engine, make_sessionmaker
from notes_service.routers import notes, teams, users

DEFAULT_DATABASE_URL = "sqlite:///./notes.db"


def create_app(database_url: str | None = None) -> FastAPI:
    engine = make_engine(database_url or os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL))

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        Base.metadata.create_all(engine)
        yield
        engine.dispose()

    app = FastAPI(
        title="Team Notes API",
        version="0.1.0",
        description="Capture private notes and share them with your teams.",
        lifespan=lifespan,
    )
    app.state.sessionmaker = make_sessionmaker(engine)
    app.include_router(users.router)
    app.include_router(teams.router)
    app.include_router(notes.router)

    @app.get("/healthz", tags=["ops"])
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app
