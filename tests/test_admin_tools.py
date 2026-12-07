"""Ops console tools: set prospecting up for an agent's zones, and link a Meta connection that the server never received."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import db, onboarding, prospecting as P
from app.casafari import FakeCasafari
from app.config import get_settings
from app.main import app
from app.models import Account, Event, Integration
from app.whatsapp import FakeWhatsApp

ADMIN = ("admin", "pw")


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", "pw")
    monkeypatch.setenv("PROSPECTING_ENABLED", "true")
    monkeypatch.setenv("CASAFARI_MODE", "fake")
    get_settings.cache_clear()
    FakeCasafari.reset()
    with TestClient(app) as c:
        yield c


def cfg(account):
    with db.session_scope() as s:
        return P.config_for(s.get(Account, account))


# ---------------------------------------------------------------- prospecting setup

def test_setup_page_looks_the_zones_up_and_needs_login(client, account):
    with db.session_scope() as s:
        s.get(Account, account).zones = "Zaragoza"
    assert client.get(f"/admin/accounts/{account}/prospecting_setup").status_code == 401
    page = client.get(f"/admin/accounts/{account}/prospecting_setup?look=1", auth=ADMIN)
    assert page.status_code == 200 and "Zaragoza capital" in page.text and "#312416" in page.text


def test_saving_needs_the_agents_acceptance_and_a_zone(client, account):
    r = client.post(f"/admin/accounts/{account}/prospecting_setup", data={"place": "312416|Zaragoza capital"}, auth=ADMIN, follow_redirects=False)
    assert "aceptar" in r.headers["location"] and not cfg(account).get("enabled")
    r = client.post(f"/admin/accounts/{account}/prospecting_setup", data={"ack": "on"}, auth=ADMIN, follow_redirects=False)
    assert "al+menos+una+zona" in r.headers["location"].lower() or "una%20zona" in r.headers["location"].lower() or "zona" in r.headers["location"]
    assert not cfg(account).get("enabled")


def test_saving_for_a_live_account_turns_it_on_with_all_zones_and_the_message_to_meta(client, account):
    r = client.post(f"/admin/accounts/{account}/prospecting_setup", data={"place": ["1001|Actur", "1002|Centro"], "ack": "on"}, auth=ADMIN, follow_redirects=False)
    assert r.status_code == 303
    c = cfg(account)
    assert c["enabled"] and [l["id"] for l in c["locations"]] == [1001, 1002] and c["location_id"] == 1001 and c["zone_name"] == "Actur, Centro"
    assert c["daily_cap"] is None and c["ack_by"] == "operator" and c["ack_at"] and c["cold_template_status"] == "pending"
    assert any(t["name"].startswith("cold_first_contact_v") for t in FakeWhatsApp.created_templates)  # the message went to Meta


def test_an_account_not_live_yet_switches_on_at_go_live(client, account):
    with db.session_scope() as s:
        a = s.get(Account, account)
        a.status = "onboarding"
        res = P.apply_setup(s, a, locations=[{"id": 5, "name": "Actur"}], acknowledged=True)
    assert res["ok"] and not res["enabled"]
    c = cfg(account)
    assert c["enabled"] is False and c["enable_when_live"] is True


def test_a_pause_is_never_lifted_by_saving(client, account):
    with db.session_scope() as s:
        a = s.get(Account, account)
        a.settings = {**(a.settings or {}), "prospecting": {"paused_reason": "quality"}}
        res = P.apply_setup(s, a, locations=[{"id": 5, "name": "Actur"}], acknowledged=True)
    assert res["paused"] and cfg(account)["enabled"] is False and cfg(account)["paused_reason"] == "quality"


def test_an_invalid_message_is_refused_and_a_new_one_bumps_the_version(client, account):
    with db.session_scope() as s:
        a = s.get(Account, account)
        bad = P.apply_setup(s, a, locations=[{"id": 5, "name": "Actur"}], cold_body="corto", acknowledged=True)
    assert not bad["ok"] and "no es válido" in bad["error"]
    with db.session_scope() as s:
        P.apply_setup(s, s.get(Account, account), locations=[{"id": 5, "name": "Actur"}], acknowledged=True)
    v1 = cfg(account)["cold_version"]
    with db.session_scope() as s:
        P.apply_setup(s, s.get(Account, account), locations=[{"id": 5, "name": "Actur"}], acknowledged=True)
    assert cfg(account)["cold_version"] == v1  # same text: no new template
    with db.session_scope() as s:
        P.apply_setup(s, s.get(Account, account), locations=[{"id": 5, "name": "Actur"}], cold_body="Hola {nombre}, soy el asistente virtual de {agente}. ¿Sigues vendiendo en {zona} por tu cuenta?", acknowledged=True)
    assert cfg(account)["cold_version"] == v1 + 1


def test_setup_is_logged_without_personal_data(client, account):
    client.post(f"/admin/accounts/{account}/prospecting_setup", data={"place": "5|Actur", "ack": "on"}, auth=ADMIN)
    with db.session_scope() as s:
        ev = s.execute(select(Event).where(Event.name == "prospecting_setup")).scalar_one()
    assert ev.data == {"by": "operator", "zones": 1}


# ---------------------------------------------------------------- Meta: link an existing connection

def no_meta(account):
    with db.session_scope() as s:
        s.query(Integration).filter_by(account_id=account, provider="meta").delete()
        a = s.get(Account, account)
        a.status, a.onboarding_step = "onboarding", "whatsapp"


def test_attach_links_the_connection_and_sends_the_templates(client, account):
    no_meta(account)
    r = client.post(f"/admin/accounts/{account}/meta_attach", data={"waba_id": "111222", "phone_number_id": "333444"}, auth=ADMIN, follow_redirects=False)
    assert r.status_code == 303 and "Conectado" in r.headers["location"] or "Conectado" in r.headers["location"].replace("%20", " ")
    with db.session_scope() as s:
        a = s.get(Account, account)
        meta = onboarding.integrations_status(s, a)["meta"]
        assert meta["status"] == "active" and a.onboarding_step == "waiting_templates"
    assert any(t["name"].startswith("lead_first_contact") for t in FakeWhatsApp.created_templates)


def test_attach_refuses_ids_that_are_not_numbers(client, account):
    no_meta(account)
    r = client.post(f"/admin/accounts/{account}/meta_attach", data={"waba_id": "12; drop", "phone_number_id": "333"}, auth=ADMIN, follow_redirects=False)
    assert "solo" in r.headers["location"].lower() and not FakeWhatsApp.created_templates
    with db.session_scope() as s:
        assert "meta" not in onboarding.integrations_status(s, s.get(Account, account))


def test_attach_needs_login(client, account):
    assert client.post(f"/admin/accounts/{account}/meta_attach", data={"waba_id": "1", "phone_number_id": "2"}).status_code == 401


def test_attach_saves_nothing_when_meta_does_not_answer_for_that_number(client, account, monkeypatch):
    no_meta(account)
    monkeypatch.setenv("WHATSAPP_MODE", "live")
    monkeypatch.setenv("WA_TOKEN", "system-token")
    get_settings.cache_clear()
    from app.whatsapp import WhatsAppError

    def boom(pn, token):
        raise WhatsAppError("(#100) Unsupported get request")

    monkeypatch.setattr(onboarding, "get_phone_number", boom)
    r = client.post(f"/admin/accounts/{account}/meta_attach", data={"waba_id": "111", "phone_number_id": "222"}, auth=ADMIN, follow_redirects=False)
    assert "no" in r.headers["location"].lower()
    with db.session_scope() as s:
        assert "meta" not in onboarding.integrations_status(s, s.get(Account, account))


def test_attach_without_the_system_token_says_so(client, account, monkeypatch):
    no_meta(account)
    monkeypatch.setenv("WHATSAPP_MODE", "live")
    monkeypatch.delenv("WA_TOKEN", raising=False)
    get_settings.cache_clear()
    r = client.post(f"/admin/accounts/{account}/meta_attach", data={"waba_id": "111", "phone_number_id": "222"}, auth=ADMIN, follow_redirects=False)
    assert "WA_TOKEN" in r.headers["location"]
