from collections.abc import Callable, Iterator

import pytest
from fastapi.testclient import TestClient

from notes_service.app import create_app

Headers = dict[str, str]


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app("sqlite://")) as c:
        yield c


@pytest.fixture
def make_user(client: TestClient) -> Callable[..., Headers]:
    """Registers a user and returns auth headers; the user's id is under "X-User-Id"."""

    def _make(name: str) -> Headers:
        r = client.post("/users", json={"email": f"{name}@example.com", "name": name.title()})
        assert r.status_code == 201, r.text
        body = r.json()
        return {"Authorization": f"Bearer {body['token']}", "X-User-Id": body["user"]["id"]}

    return _make


@pytest.fixture
def make_team(client: TestClient) -> Callable[..., str]:
    def _make(admin: Headers, *members: str, name: str = "Platform") -> str:
        r = client.post("/teams", json={"name": name}, headers=admin)
        assert r.status_code == 201, r.text
        team_id = r.json()["id"]
        for member in members:
            r = client.post(
                f"/teams/{team_id}/members",
                json={"email": f"{member}@example.com"},
                headers=admin,
            )
            assert r.status_code == 201, r.text
        return team_id

    return _make
