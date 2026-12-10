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


# ---------------------------------------------------------------- cold owners, review of the AI's work, notes, export, repeat, clean admin

def test_a_cold_owner_gets_the_agents_cold_message_with_the_footer_and_the_cold_rules(client):
    lid = start(client, contact="cold", price="185000")
    run_jobs()
    st = state(client, lid)
    first = st["messages"][0]
    assert first["template"].startswith("cold_first_contact") and "asistente virtual de Laura" in first["text"] and "BAJA" in first["text"] and "privacidad" in first["text"]
    with db.session_scope() as s:
        lead = s.get(Lead, lid)
        assert engine.is_cold(lead) and lead.price == 185000 and lead.is_test
    client.post(f"/admin/sim/{lid}/reply", data={"text": "BAJA"}, auth=AUTH)  # the hard stop is code, not the model
    run_jobs()
    assert state(client, lid)["do_not_contact"] is True
    assert FakeWhatsApp.outbox == []


def test_a_cold_owner_who_never_asked_is_not_followed_up(client):
    lid = start(client, contact="cold")
    run_jobs()
    from app.models import Job
    with db.session_scope() as s:
        assert not s.execute(select(Job).where(Job.lead_id == lid, Job.type == "followup")).first()


def test_you_can_see_how_the_ai_got_to_its_answer_and_what_it_was_told(client):
    lid = start(client, contact="cold")
    run_jobs()
    FakeBackend.push({"tool": "save_facts", "input": {"facts": {"motivo": "herencia"}}})
    FakeBackend.push({"text": "Entiendo, gracias por contármelo."})
    client.post(f"/admin/sim/{lid}/reply", data={"text": "Es una herencia, no tengo prisa"}, auth=AUTH)
    run_jobs()
    d = client.get(f"/admin/sim/{lid}/turns", auth=AUTH).json()
    assert d["turns"][-1]["tools"][0]["tool"] == "save_facts" and "Entiendo" in d["turns"][-1]["reply"]
    assert "asistente" in d["prompt"].lower()


def test_notes_and_exports_gather_the_conversations_for_review(client):
    a, b = start(client, owner_name="Marta"), start(client, contact="cold", owner_name="Pepe")
    run_jobs()
    FakeBackend.push({"text": "Vale, sin problema."})
    client.post(f"/admin/sim/{b}/reply", data={"text": "No me interesa"}, auth=AUTH)
    run_jobs()
    client.post(f"/admin/sim/{b}/note", data={"note": "se rindió demasiado pronto"}, auth=AUTH)
    md = client.get(f"/admin/sim/{b}/export", auth=AUTH)
    assert md.status_code == 200 and "attachment" in md.headers["content-disposition"]
    assert "No me interesa" in md.text and "Vale, sin problema" in md.text and "se rindió demasiado pronto" in md.text and "en frío" in md.text
    everything = client.get("/admin/sim/export_all", auth=AUTH).text
    assert "Marta" in client.get(f"/admin/sim/{a}/export", auth=AUTH).text and f"Prueba #{a}" in everything and f"Prueba #{b}" in everything
    assert "📝" in client.get("/admin/sim", auth=AUTH).text


def test_repeat_starts_a_fresh_conversation_with_the_same_scenario(client):
    lid = start(client, contact="cold", zone="Delicias", owner_name="Pepe", price="120000")
    run_jobs()
    r = client.get(f"/admin/sim/{lid}/again", auth=AUTH, follow_redirects=False)
    new = int(re.search(r"/admin/sim/(\d+)", r.headers["location"]).group(1))
    assert new != lid
    with db.session_scope() as s:
        old, fresh = s.get(Lead, lid), s.get(Lead, new)
        assert fresh.zone == "Delicias" and fresh.name == "Pepe" and fresh.price == 120000 and engine.is_cold(fresh) and fresh.phone != old.phone


def test_admin_hides_simulator_and_nameless_accounts_and_keeps_them_out_of_the_funnel(client):
    with db.session_scope() as s:
        s.add(Account(agent_name="Agente Real", status="live", settings={"lang": "es"}))
        s.add(Account(agent_name="", status="onboarding", onboarding_step="google"))
    start(client)
    run_jobs()
    page = client.get("/admin", auth=AUTH).text
    assert "Agente Real" in page and "Laura" not in page and "cuentas ocultas" in page and "lead_received: <b>0</b>" in page.replace("\n", "")
    everything = client.get("/admin?all=1", auth=AUTH).text
    assert "Laura" in everything and "(sin nombre)" in everything


def test_cleanup_deletes_only_what_is_ticked_with_everything_attached_and_asks_for_the_word(client, account):
    from app.models import Job
    with db.session_scope() as s:
        junk = Account(agent_name="", status="onboarding", onboarding_step="google")
        s.add(junk)
        s.flush()
        lead, _ = engine.ingest_lead(s, junk, {"name": "X", "phone": "600555444", "source": "intake"})
        junk_id, lead_id = junk.id, lead.id
    page = client.get("/admin/cleanup", auth=AUTH).text
    assert f'value="{junk_id}" checked' in page and f'value="{account}" checked' not in page  # the live, connected one is not pre-ticked
    assert "BORRAR" in client.post("/admin/cleanup", data={"delete": junk_id}, auth=AUTH, follow_redirects=False).headers["location"].replace("%20", " ")
    with db.session_scope() as s:
        assert s.get(Account, junk_id) is not None  # nothing happened without the word
    r = client.post("/admin/cleanup", data={"delete": junk_id, "confirm": "BORRAR"}, auth=AUTH, follow_redirects=False)
    assert r.status_code == 303
    with db.session_scope() as s:
        assert s.get(Account, junk_id) is None and s.get(Lead, lead_id) is None
        assert not s.execute(select(Job).where(Job.account_id == junk_id)).first() and not s.execute(select(Event).where(Event.account_id == junk_id)).first()
        assert s.get(Account, account) is not None  # the real one is untouched
