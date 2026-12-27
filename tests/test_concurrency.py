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
