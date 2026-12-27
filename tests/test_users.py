def test_register_returns_token_once_and_authenticates(client):
    r = client.post("/users", json={"email": "Ada@Example.com", "name": "Ada"})
    assert r.status_code == 201
    body = r.json()
    assert body["user"]["email"] == "ada@example.com"

    me = client.get("/users/me", headers={"Authorization": f"Bearer {body['token']}"})
    assert me.status_code == 200
    assert me.json()["id"] == body["user"]["id"]
    assert "token" not in me.json()


def test_duplicate_email_is_case_insensitive(client):
    client.post("/users", json={"email": "ada@example.com", "name": "Ada"})
    r = client.post("/users", json={"email": "ADA@example.com", "name": "Ada 2"})
    assert r.status_code == 409


def test_invalid_registration_payload(client):
    assert client.post("/users", json={"email": "nope", "name": "Ada"}).status_code == 422
    assert client.post("/users", json={"email": "a@b.co", "name": "  "}).status_code == 422


def test_missing_or_bad_token_is_401(client):
    assert client.get("/users/me").status_code == 401
    r = client.get("/users/me", headers={"Authorization": "Bearer not-a-real-token"})
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"
