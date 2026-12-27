from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from fastapi.testclient import TestClient

from notes_service.app import create_app


def test_concurrent_writers_with_same_etag_only_one_wins(tmp_path):
    """Fires simultaneous PATCHes carrying the same ETag at a file-backed DB.

    Exactly one may succeed; the rest must get 412 rather than overwriting it.
    """
    writers = 8
    with TestClient(create_app(f"sqlite:///{tmp_path / 'notes.db'}")) as client:
        token = client.post("/users", json={"email": "a@example.com", "name": "A"}).json()["token"]
        auth = {"Authorization": f"Bearer {token}"}
        note = client.post("/notes", json={"title": "race"}, headers=auth).json()

        barrier = Barrier(writers)

        def write(i: int) -> int:
            barrier.wait()
            return client.patch(
                f"/notes/{note['id']}",
                json={"body": f"writer {i}"},
                headers={**auth, "If-Match": '"1"'},
            ).status_code

        with ThreadPoolExecutor(writers) as pool:
            statuses = sorted(pool.map(write, range(writers)))

        assert statuses == [200] + [412] * (writers - 1)
        assert client.get(f"/notes/{note['id']}", headers=auth).json()["version"] == 2


def test_two_admins_leaving_at_once_cannot_empty_the_team(tmp_path):
    """Both admins of a team leave simultaneously; one must be refused."""
    with TestClient(create_app(f"sqlite:///{tmp_path / 'notes.db'}")) as client:
        users = []
        for name in ("a", "b"):
            body = client.post("/users", json={"email": f"{name}@example.com", "name": name}).json()
            users.append((body["user"]["id"], {"Authorization": f"Bearer {body['token']}"}))
        (_, a_auth), _ = users

        for _round in range(10):
            team_id = client.post("/teams", json={"name": "T"}, headers=a_auth).json()["id"]
            r = client.post(
                f"/teams/{team_id}/members",
                json={"email": "b@example.com", "role": "admin"},
                headers=a_auth,
            )
            assert r.status_code == 201, r.text

            barrier = Barrier(2)

            def leave(user, team_id=team_id, barrier=barrier) -> int:
                user_id, auth = user
                barrier.wait()
                return client.delete(
                    f"/teams/{team_id}/members/{user_id}", headers=auth
                ).status_code

            with ThreadPoolExecutor(2) as pool:
                statuses = sorted(pool.map(leave, users))

            assert statuses == [204, 409]
