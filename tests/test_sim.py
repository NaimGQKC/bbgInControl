"""The simulator (/admin/sim): the operator plays the owner against the engine; nothing leaves the server."""
import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import db, engine
from app.config import get_settings
from app.gcal import FakeCalendar
from app.llm import FakeBackend
from app.main import app
from app.models import Account, Event, Lead, Message, Meeting
from app.whatsapp import FakeWhatsApp
from tests.conftest import run_jobs

AUTH = ("admin", "pw")


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", "pw")
    get_settings.cache_clear()
    with TestClient(app) as c:
        yield c


def start(client, **kw):
    data = {"agent_name": "Laura", "agency": "Demo", "zone": "Chamberí", "owner_name": "Marta", "property_type": "piso", "lang": "es", **kw}
    r = client.post("/admin/sim/start", data=data, auth=AUTH, follow_redirects=False)
    assert r.status_code == 303
    return int(re.search(r"/admin/sim/(\d+)", r.headers["location"]).group(1))


def state(client, lid):
    return client.get(f"/admin/sim/{lid}/state", auth=AUTH).json()


def test_first_message_arrives_at_once_and_nothing_leaves_the_server(client):
    lid = start(client)
    run_jobs()  # no 30 s wait, no opening hours
    st = state(client, lid)
    assert st["messages"] and st["messages"][0]["dir"] == "out" and "asistente virtual" in st["messages"][0]["text"].lower()
    assert FakeWhatsApp.outbox == []  # the sandbox client never touches the real (or the fake) WhatsApp


def test_owner_reply_gets_an_ai_answer_without_the_30s_wait(client):
    lid = start(client)
    run_jobs()
    FakeBackend.push({"text": "Genial, ¿el piso está en Chamberí? ¿Cuántos metros tiene?"})
    assert client.post(f"/admin/sim/{lid}/reply", data={"text": "Sí, quiero vender"}, auth=AUTH).json()["result"] == "scheduled"
    run_jobs()
    msgs = state(client, lid)["messages"]
    assert [m["dir"] for m in msgs][-2:] == ["in", "out"] and "metros" in msgs[-1]["text"]


def test_booking_goes_to_a_fake_calendar_and_the_agent_alert_stays_on_screen(client):
    lid = start(client)
    run_jobs()
    FakeBackend.push({"tool": "get_free_slots"})
    FakeBackend.push({"text": "Laura puede el miércoles o el jueves. ¿Cuál te va mejor?"})
    client.post(f"/admin/sim/{lid}/reply", data={"text": "Sí, quiero la valoración"}, auth=AUTH)
    run_jobs()
    with db.session_scope() as s:
        slot = s.get(Lead, lid).offered_slots[-1]
    FakeBackend.push({"tool": "book_slot", "input": {"slot_id": slot, "meeting_type": "visit", "address": "Calle Delicias 12"}})
    FakeBackend.push({"text": "Perfecto."})
    client.post(f"/admin/sim/{lid}/reply", data={"text": "El primero"}, auth=AUTH)
    run_jobs()
    st = state(client, lid)
    assert st["status"] == "booked" and st["meeting"]["address"] == "Calle Delicias 12"
    assert len(FakeCalendar.events) == 1
    with db.session_scope() as s:
        m = s.execute(select(Meeting)).scalar_one()
        assert m.is_test  # never counted for billing
    client.post(f"/admin/sim/{lid}/reply", data={"text": "BAJA"}, auth=AUTH)
    assert FakeWhatsApp.outbox == []


def test_agent_alert_is_shown_not_sent(client):
    lid = start(client)
    run_jobs()
    FakeBackend.push({"tool": "handoff", "input": {"reason": "quiere hablar con una persona"}})
    client.post(f"/admin/sim/{lid}/reply", data={"text": "Quiero hablar con alguien"}, auth=AUTH)
    run_jobs()
    st = state(client, lid)
    assert st["status"] == "handoff" and st["alerts"]
    assert FakeWhatsApp.outbox == []


def test_simulator_never_touches_real_leads_or_accounts(client):
    with db.session_scope() as s:
        acc = Account(agent_name="Real", status="live", settings={"lang": "es"})
        s.add(acc)
        s.flush()
        lead, _ = engine.ingest_lead(s, acc, {"name": "Real Owner", "phone": "600111222", "source": "intake"})
        lid = lead.id
    assert client.get(f"/admin/sim/{lid}/state", auth=AUTH).status_code == 404
    assert client.post(f"/admin/sim/{lid}/reply", data={"text": "hola"}, auth=AUTH).status_code == 404


def test_simulator_needs_the_admin_password(client):
    assert client.get("/admin/sim").status_code == 401
    assert client.post("/admin/sim/start", data={}).status_code == 401


def test_sandbox_account_has_no_alert_number_and_is_not_live(client):
    start(client)
    with db.session_scope() as s:
        acc = s.execute(select(Account)).scalars().all()[-1]
        assert acc.personal_whatsapp == "" and acc.status != "live"


def test_pages_render(client):
    lid = start(client, lang="fr")
    assert client.get("/admin/sim", auth=AUTH).status_code == 200
    assert client.get(f"/admin/sim/{lid}", auth=AUTH).status_code == 200
