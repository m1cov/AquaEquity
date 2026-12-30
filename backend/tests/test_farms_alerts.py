from app.db_models import Alert, Farm
from tests.conftest import FARM_BODY, auth_header, register


def test_create_farm_requires_login(client):
    assert client.post("/farms/", json=FARM_BODY).status_code == 401


def test_create_farm_sets_owner_from_token(client):
    data = register(client).json()
    body = {**FARM_BODY, "owner_name": "Someone Else", "user_id": "hacker"}
    res = client.post("/farms/", json=body, headers=auth_header(data["access_token"]))
    assert res.status_code == 201
    farm = res.json()
    assert farm["user_id"] == data["user"]["id"]
    assert farm["owner_name"] == "Ana Petrova"


def test_farm_list_stays_public_and_shows_user_id(client):
    res = client.get("/farms/")
    assert res.status_code == 200
    assert all("user_id" in f for f in res.json())


def test_alerts_require_login(client):
    assert client.get("/alerts/").status_code == 401
    assert client.post("/alerts/send", json={"farm_id": None, "message": "x"}).status_code == 401


def _make_farm(client, token, name="Plot"):
    res = client.post("/farms/", json={**FARM_BODY, "name": name}, headers=auth_header(token))
    return res.json()["id"]


def test_alerts_only_show_own_farms(client, db):
    ana = register(client).json()["access_token"]
    bob = register(client, email="bob@example.com", username="bob").json()["access_token"]
    ana_farm = _make_farm(client, ana, "Ana Plot")
    bob_farm = _make_farm(client, bob, "Bob Plot")
    db.add_all([
        Alert(farm_id=ana_farm, message="for ana"),
        Alert(farm_id=bob_farm, message="for bob"),
        Alert(farm_id=None, message="no farm"),
    ])
    db.commit()

    messages = [a["message"] for a in client.get("/alerts/", headers=auth_header(ana)).json()]
    assert messages == ["for ana"]


def test_send_alert_only_for_own_farm(client):
    ana = register(client).json()["access_token"]
    bob = register(client, email="bob@example.com", username="bob").json()["access_token"]
    ana_farm = _make_farm(client, ana)

    ok = client.post("/alerts/send", json={"farm_id": ana_farm, "message": "hi"}, headers=auth_header(ana))
    assert ok.status_code == 201

    other = client.post("/alerts/send", json={"farm_id": ana_farm, "message": "hi"}, headers=auth_header(bob))
    assert other.status_code == 404

    no_farm = client.post("/alerts/send", json={"farm_id": None, "message": "hi"}, headers=auth_header(ana))
    assert no_farm.status_code == 400
