"""Breadcrumbs from the page while an agent connects WhatsApp, shown in /admin so a lost connection can be diagnosed."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import db
from app.config import get_settings
from app.main import app
from app.models import Account, Event


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", "pw")
    get_settings.cache_clear()
    with TestClient(app) as c:
        yield c


def token(account):
    with db.session_scope() as s:
        return s.get(Account, account).public_token


def events(account):
    with db.session_scope() as s:
        return [(e.name, e.data) for e in s.execute(select(Event).where(Event.account_id == account).order_by(Event.id)).scalars()]


def test_known_breadcrumbs_are_stored(client, account):
    r = client.post(f"/api/o/{token(account)}/client_event", json={"name": "fb_callback", "data": {"code": False, "status": "unknown"}})
    assert r.json() == {"ok": True}
    assert ("client_fb_callback", {"code": False, "status": "unknown"}) in events(account)


def test_unknown_names_and_junk_are_ignored(client, account):
    t = token(account)
    assert client.post(f"/api/o/{t}/client_event", json={"name": "drop_table"}).json() == {"ok": False}
    assert client.post(f"/api/o/{t}/client_event", content=b"not json", headers={"content-type": "application/json"}).json() == {"ok": False}
    assert client.post(f"/api/o/{t}/client_event", json={"name": "meta_click", "data": "x"}).json() == {"ok": True}
    assert not [n for n, _ in events(account) if n == "client_drop_table"]


def test_values_are_small(client, account):
    big = {f"k{i}": "x" * 500 for i in range(20)}
    client.post(f"/api/o/{token(account)}/client_event", json={"name": "meta_click", "data": big})
    (name, data), = [e for e in events(account) if e[0] == "client_meta_click"]
    assert len(data) <= 6 and all(len(str(v)) <= 80 for v in data.values())


def test_a_wrong_token_is_refused(client):
    assert client.post("/api/o/nope/client_event", json={"name": "meta_click"}).status_code in (404, 400)


def test_the_admin_account_page_lists_the_latest_events(client, account):
    client.post(f"/api/o/{token(account)}/client_event", json={"name": "fb_finish", "data": {"pending": True}})
    page = client.get(f"/admin/accounts/{account}", auth=("admin", "pw"))
    assert page.status_code == 200 and "Últimos eventos" in page.text and "client_fb_finish" in page.text
