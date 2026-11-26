import base64

import pytest
from fastapi.testclient import TestClient

from inventory.__main__ import seed_demo
from inventory.app import create_app
from inventory.db import Database
from inventory.service import Inventory

KEY = "test-key-0123456789"
HEADERS = {"X-API-Key": KEY, "X-Actor": "it@example.com"}
LAPTOP = {"asset_tag": "LT-00001", "serial": "C02SERIAL01", "model": "MacBook Pro 14", "category": "laptop"}


@pytest.fixture
def client(tmp_path):
    inventory = Inventory(Database(str(tmp_path / "inv.db")))
    return TestClient(create_app(inventory, KEY))


def test_every_endpoint_needs_the_key(client):
    assert client.get("/health").status_code == 200
    for path in ("/", "/api/assets", "/api/summary", "/api/export.csv", "/api/people/a@b.com/assets"):
        response = client.get(path)
        assert response.status_code == 401, path
        assert response.headers["WWW-Authenticate"] == "Basic"
    assert client.get("/api/assets", headers={"X-API-Key": "wrong-key-0000000"}).status_code == 401


def test_short_api_keys_are_refused(tmp_path):
    with pytest.raises(ValueError):
        create_app(Inventory(Database(str(tmp_path / "x.db"))), "short")


def test_create_assign_return_flow(client):
    assert client.post("/api/assets", json=LAPTOP, headers=HEADERS).status_code == 201
    assert client.post("/api/assets", json=LAPTOP, headers=HEADERS).status_code == 409

    r = client.post("/api/assets/LT-00001/assign", json={"email": "dana@example.com"}, headers=HEADERS)
    assert r.json()["status"] == "assigned"
    again = client.post("/api/assets/LT-00001/assign", json={"email": "omer@example.com"}, headers=HEADERS)
    assert again.status_code == 409

    people = client.get("/api/people/dana@example.com/assets", headers=HEADERS).json()
    assert [a["asset_tag"] for a in people] == ["LT-00001"]

    r = client.post("/api/assets/LT-00001/return", json={"condition": "ok"}, headers=HEADERS)
    assert r.json()["status"] == "in_stock"

    history = client.get("/api/assets/LT-00001/history", headers=HEADERS).json()
    assert [(h["action"], h["actor"]) for h in history] == [
        ("created", "it@example.com"),
        ("assigned", "it@example.com"),
        ("returned", "it@example.com"),
    ]


def test_validation_errors(client):
    bad = {**LAPTOP, "asset_tag": "laptop 1"}
    assert client.post("/api/assets", json=bad, headers=HEADERS).status_code == 422
    client.post("/api/assets", json=LAPTOP, headers=HEADERS)
    r = client.post("/api/assets/LT-00001/assign", json={"email": "not-an-email"}, headers=HEADERS)
    assert r.status_code == 422
    assert client.get("/api/assets/LT-99999", headers=HEADERS).status_code == 404


def test_csv_round_trip(client):
    client.post("/api/assets", json=LAPTOP, headers=HEADERS)
    exported = client.get("/api/export.csv", headers=HEADERS)
    assert exported.headers["content-type"].startswith("text/csv")
    renamed = exported.text.replace("LT-00001", "LT-00002").replace("C02SERIAL01", "C02SERIAL02")
    csv_headers = {**HEADERS, "Content-Type": "text/csv"}
    r = client.post("/api/import", content=renamed.encode(), headers=csv_headers)
    assert r.json() == {"imported": 1}

    bad = b"asset_tag,serial,model,category\nbad,x,y,z\n"
    r = client.post("/api/import", content=bad, headers=csv_headers)
    assert r.status_code == 400
    assert r.json()["errors"][0].startswith("line 2: invalid")


def test_web_page_works_with_basic_auth_and_escapes_html(client):
    evil = {**LAPTOP, "model": "<script>alert(1)</script>"}
    client.post("/api/assets", json=evil, headers=HEADERS)
    token = base64.b64encode(f"dana:{KEY}".encode()).decode()
    page = client.get("/?q=LT", headers={"Authorization": f"Basic {token}"})
    assert page.status_code == 200
    assert "<script>alert(1)</script>" not in page.text
    assert "&lt;script&gt;" in page.text


def test_demo_seed(tmp_path):
    inventory = Inventory(Database(str(tmp_path / "demo.db")))
    assert seed_demo(inventory) == 7
    assert seed_demo(inventory) == 0  # safe to run twice
    assert inventory.summary()["by_status"] == {"assigned": 4, "in_stock": 2, "repair": 1}


def test_browser_sign_in_is_read_only_so_other_sites_cannot_change_data(client):
    token = base64.b64encode(f"dana:{KEY}".encode()).decode()
    basic = {"Authorization": f"Basic {token}"}
    assert client.get("/api/assets", headers=basic).status_code == 200
    # what a hidden cross-site form would send: Basic credentials, no API key header
    r = client.post(
        "/api/import",
        content=b"asset_tag,serial,model,category\n",
        headers={**basic, "Content-Type": "text/plain"},
    )
    assert r.status_code == 401
    assert client.post("/api/assets", json=LAPTOP, headers=basic).status_code == 401


def test_import_needs_a_csv_content_type(client):
    body = b"asset_tag,serial,model,category\nLT-00009,SER00009,Air,laptop\n"
    assert client.post("/api/import", content=body, headers=HEADERS).status_code == 415


def test_demo_seed_never_changes_a_real_asset(tmp_path):
    from inventory.models import AssetIn

    inventory = Inventory(Database(str(tmp_path / "real.db")))
    real = AssetIn(asset_tag="LT-00104", serial="REALSERIAL1", model="Real laptop", category="laptop")
    inventory.create(real, "it")
    inventory.assign("LT-00104", "real.person@example.com", "it")
    assert seed_demo(inventory) == 6
    asset = inventory.get("LT-00104")
    assert (asset.status, asset.assigned_to) == ("assigned", "real.person@example.com")
