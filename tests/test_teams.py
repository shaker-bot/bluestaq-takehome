def test_creator_is_admin_and_can_add_members(client, make_user, make_team):
    alice, bob = make_user("alice"), make_user("bob")
    team_id = make_team(alice, "bob")

    detail = client.get(f"/teams/{team_id}", headers=bob).json()
    roles = {m["user"]["email"]: m["role"] for m in detail["members"]}
    assert roles == {"alice@example.com": "admin", "bob@example.com": "member"}

    assert [t["id"] for t in client.get("/teams", headers=bob).json()] == [team_id]


def test_non_members_cannot_see_team(client, make_user, make_team):
    alice, eve = make_user("alice"), make_user("eve")
    team_id = make_team(alice)
    assert client.get(f"/teams/{team_id}", headers=eve).status_code == 404
    assert client.get("/teams", headers=eve).json() == []


def test_only_admins_add_members(client, make_user, make_team):
    alice, bob, _carol = make_user("alice"), make_user("bob"), make_user("carol")
    team_id = make_team(alice, "bob")
    r = client.post(f"/teams/{team_id}/members", json={"email": "carol@example.com"}, headers=bob)
    assert r.status_code == 403


def test_add_member_errors(client, make_user, make_team):
    alice, _bob = make_user("alice"), make_user("bob")
    team_id = make_team(alice, "bob")
    url = f"/teams/{team_id}/members"
    assert client.post(url, json={"email": "bob@example.com"}, headers=alice).status_code == 409
    assert client.post(url, json={"email": "ghost@example.com"}, headers=alice).status_code == 404


def test_member_can_leave_but_not_remove_others(client, make_user, make_team):
    alice, bob, carol = make_user("alice"), make_user("bob"), make_user("carol")
    team_id = make_team(alice, "bob", "carol")

    url = f"/teams/{team_id}/members"
    assert client.delete(f"{url}/{carol['X-User-Id']}", headers=bob).status_code == 403
    assert client.delete(f"{url}/{bob['X-User-Id']}", headers=bob).status_code == 204
    assert client.get(f"/teams/{team_id}", headers=bob).status_code == 404
    assert client.delete(f"{url}/{carol['X-User-Id']}", headers=alice).status_code == 204


def test_last_admin_cannot_leave(client, make_user, make_team):
    alice, _bob, _carol = make_user("alice"), make_user("bob"), make_user("carol")
    team_id = make_team(alice, "bob")
    url = f"/teams/{team_id}/members/{alice['X-User-Id']}"
    assert client.delete(url, headers=alice).status_code == 409

    r = client.post(
        f"/teams/{team_id}/members",
        json={"email": "carol@example.com", "role": "admin"},
        headers=alice,
    )
    assert r.status_code == 201
    assert client.delete(url, headers=alice).status_code == 204
