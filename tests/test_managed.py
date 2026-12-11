"""Flow B, "Sparrow lo gestiona": the agent connects nothing. Owners are messaged from ONE shared Sparrow number with common templates, there is no
Google Calendar (weekly availability + Sparrow's own meetings), and the agent gets a WhatsApp with each booked meeting. Fakes + frozen clock."""
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import db, engine, managed, prospecting as P
from app.casafari import FakeCasafari, _l
from app.config import get_settings
from app.gcal import FakeCalendar
from app.llm import FakeBackend
from app.main import app
from app.models import Account, Event, Integration, Job, Lead, Meeting, Message
from tests.conftest import run_jobs, sent
from tests.test_prospecting import fake_casafari  # noqa: F401  (autouse: fake CASAFARI)

AUTH = ("admin", "pw")
OWNER = "+34600000001"
AGENT = "+34611222333"
LEAD = {"name": "Marta Gómez", "phone": OWNER, "zone": "Delicias", "property_type": "piso", "source": "meta_ads"}


def make_agent(name="Laura García", phone=AGENT):
    with db.session_scope() as s:
        return managed.create_account(s, name=name, agency="Remax Zaragoza", phone=phone).id


def ingest(account_id, data=LEAD):
    with db.session_scope() as s:
        lead, res = engine.ingest_lead(s, s.get(Account, account_id), dict(data))
        return lead.id


def owner_says(account_id, text, mid):
    with db.session_scope() as s:
        return engine.handle_inbound(s, s.get(Account, account_id), OWNER.lstrip("+"), {"id": mid, "type": "text", "text": text})


def test_a_managed_agent_is_live_at_once_with_nothing_to_connect():
    a = make_agent()
    with db.session_scope() as s:
        acc = s.get(Account, a)
        assert acc.status == "live" and engine.is_managed(acc) and acc.personal_whatsapp == AGENT
        assert not s.execute(select(Integration).where(Integration.account_id == a)).first()  # no Meta, no Google
        assert acc.settings["slot_days"] == [0, 1, 2, 3, 4]


def test_owners_are_messaged_from_the_shared_number_with_the_common_template(clock):
    a = make_agent()
    ingest(a)
    clock.advance(seconds=31)
    run_jobs()
    out = sent(OWNER)
    assert len(out) == 1 and out[0]["from"] == "managed" and out[0]["template"] == "lead_first_contact_v3"
    assert "de parte de Laura (Remax Zaragoza)" in out[0]["text"] and "Soy IA" in out[0]["text"]
    assert sent(AGENT) == []  # the agent is not copied on the chat


def test_a_meeting_is_booked_without_google_and_the_agent_gets_a_whatsapp(clock):
    a = make_agent()
    lid = ingest(a)
    clock.advance(seconds=31)
    run_jobs()
    FakeBackend.push({"tool": "get_free_slots"})
    FakeBackend.push({"text": "Laura puede mañana o pasado. ¿Cuál te va mejor?"})
    owner_says(a, "Sí, quiero la valoración", "m1")
    clock.advance(seconds=120)
    run_jobs()
    with db.session_scope() as s:
        slot = s.get(Lead, lid).offered_slots[0]
    FakeBackend.push({"tool": "book_slot", "input": {"slot_id": slot, "meeting_type": "visit", "address": "Calle Delicias 12"}})
    FakeBackend.push({"text": "Perfecto, anotado."})
    owner_says(a, "El primero", "m2")
    clock.advance(seconds=120)
    run_jobs()
    with db.session_scope() as s:
        m = s.execute(select(Meeting)).scalar_one()
        assert m.google_event_id.startswith("local:") and m.status == "booked" and m.account_id == a
    assert FakeCalendar.events == {}  # nothing in any Google calendar
    note = [x for x in sent(AGENT) if x["template"] == "agent_meeting_booked_v1"]
    assert len(note) == 1 and note[0]["from"] == "sparrow" and "Calle Delicias 12" in note[0]["text"] and "Marta" in note[0]["text"] and OWNER in note[0]["text"]


def test_slots_follow_the_weekly_availability_and_two_owners_never_get_the_same_hour(clock):
    a = make_agent()
    with db.session_scope() as s:
        acc = s.get(Account, a)
        acc.settings = {**acc.settings, "slot_days": [2], "slot_windows": [["11:00", "12:00"]]}  # Wednesdays 11-12 only
    l1, l2 = ingest(a), ingest(a, {**LEAD, "phone": "+34600000002", "name": "Pepe"})
    with db.session_scope() as s:
        acc = s.get(Account, a)
        slots = engine.compute_free_slots(s, acc, max_slots=6)
        assert slots and all("miércoles" in x["label"] for x in slots)
        first = slots[0]["slot_id"]
        for lid in (l1, l2):
            s.get(Lead, lid).offered_slots = [first]
        assert engine.book_slot(s, acc, s.get(Lead, l1), first, "call")["ok"]
        assert engine.book_slot(s, acc, s.get(Lead, l2), first, "call") == {"ok": False, "error": "slot_taken"}


def test_the_shared_number_routes_each_owner_to_the_agent_who_wrote_to_them(clock):
    a, b = make_agent("Laura"), make_agent("Naim", "+34622000111")
    la = ingest(a)
    ingest(b, {**LEAD, "phone": "+34600000009", "name": "Otro"})
    clock.advance(seconds=31)
    run_jobs()
    FakeBackend.push({"text": "Genial, cuéntame más."})
    with db.session_scope() as s:
        assert engine.handle_managed_inbound(s, "34600000001", {"id": "w1", "type": "text", "text": "Hola, sí"}) == "scheduled"
        assert s.get(Lead, la).has_replied
    with db.session_scope() as s:
        assert engine.handle_managed_inbound(s, "34699999999", {"id": "w2", "type": "text", "text": "¿quién es?"}) == "unknown_sender"  # G1: not a lead


def test_the_webhook_for_the_shared_number_reaches_the_right_agent(clock, monkeypatch):
    monkeypatch.setenv("MANAGED_PHONE_NUMBER_ID", "mpn1")
    get_settings.cache_clear()
    a = make_agent()
    lid = ingest(a)
    clock.advance(seconds=31)
    run_jobs()
    body = {"entry": [{"id": "wabaM", "changes": [{"field": "messages", "value": {"metadata": {"phone_number_id": "mpn1"}, "messages": [
        {"id": "wamid.in1", "from": OWNER.lstrip("+"), "type": "text", "text": {"body": "Sí, dime"}}]}}]}]}
    FakeBackend.push({"text": "Perfecto, ¿cuántos metros tiene?"})
    with TestClient(app) as c:
        assert c.post("/webhooks/meta", json=body).status_code == 200
    run_jobs()
    with db.session_scope() as s:
        assert s.get(Lead, lid).has_replied
        assert s.execute(select(Message).where(Message.lead_id == lid, Message.direction == "in")).scalar_one().text == "Sí, dime"


def test_cold_owners_of_a_managed_agent_get_the_shared_cold_template_and_nobody_waits_for_meta(clock, monkeypatch):
    monkeypatch.setenv("PROSPECTING_ENABLED", "true")
    get_settings.cache_clear()
    a = make_agent()
    with db.session_scope() as s:
        res = P.apply_setup(s, s.get(Account, a), locations=[{"id": 312416, "name": "Zaragoza capital"}], acknowledged=True)
        assert res["ok"] and res["enabled"]
        cfg = P.config_for(s.get(Account, a))
        assert cfg["cold_template_status"] == "approved" and cfg["cold_submitted"]["version"] == 1
    assert FakeWhatsApp_created() == []  # no per-agent template was submitted
    FakeCasafari.listings = [_l(901, "Idealista", "apartment", 150000, 80, "+34600777001", loc=312416)]
    with db.session_scope() as s:
        r = P.run_for_account(s, s.get(Account, a))
        assert r["created"] == 1
    clock.advance(seconds=31)
    run_jobs()
    out = sent("+34600777001")
    assert len(out) == 1 and out[0]["from"] == "managed" and out[0]["template"] == "cold_first_contact_v1" and "BAJA" in out[0]["text"]


def FakeWhatsApp_created():
    from app.whatsapp import FakeWhatsApp
    return FakeWhatsApp.created_templates


def test_a_bad_rating_on_the_shared_number_pauses_prospecting_for_every_managed_agent(clock, monkeypatch):
    monkeypatch.setenv("PROSPECTING_ENABLED", "true")
    get_settings.cache_clear()
    a = make_agent()
    with db.session_scope() as s:
        P.apply_setup(s, s.get(Account, a), locations=[{"id": 312416, "name": "Zaragoza capital"}], acknowledged=True)
        s.add(Event(name="managed_quality", data={"rating": "RED"}))
    FakeCasafari.listings = [_l(902, "Idealista", "apartment", 150000, 80, "+34600777002", loc=312416)]
    with db.session_scope() as s:
        r = P.run_for_account(s, s.get(Account, a))
        assert r["ran"] is False and r["reason"] == "paused"


def test_admin_page_creates_a_managed_agent_and_sends_the_common_templates(monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", "pw")
    monkeypatch.setenv("MANAGED_ENABLED", "true")
    get_settings.cache_clear()
    with TestClient(app) as c:
        page = c.get("/admin/managed", auth=AUTH)
        assert page.status_code == 200 and "Sparrow" in page.text
        r = c.post("/admin/managed/accounts", data={"agent_name": "Diego", "agency": "Remax", "phone": "611 000 111"}, auth=AUTH, follow_redirects=False)
        assert r.status_code == 303 and "/prospecting_setup" in r.headers["location"]
        bad = c.post("/admin/managed/accounts", data={"agent_name": "X", "phone": "123"}, auth=AUTH, follow_redirects=False)
        assert "/admin/managed" in bad.headers["location"] and "prospecting_setup" not in bad.headers["location"]
        c.post("/admin/managed/templates", auth=AUTH, follow_redirects=False)
        names = {t["name"] for t in FakeWhatsApp_created()}
        assert {"lead_first_contact_v3", "meeting_confirmation_v1", "cold_first_contact_v1"} <= names
    with db.session_scope() as s:
        assert s.execute(select(Account).where(Account.agent_name == "Diego")).scalar_one().settings["managed"] is True


def test_flow_a_is_untouched(clock, account):
    lid = ingest(account)
    clock.advance(seconds=31)
    run_jobs()
    out = sent(OWNER)
    assert out and out[0]["from"] == "pn1" and out[0]["template"] == "lead_first_contact_v2"  # the agent's own number, as before
    assert not [x for x in sent() if x.get("template") == "agent_meeting_booked_v1"]


def test_managed_agents_never_get_the_keep_whatsapp_business_open_reminder(clock):
    a = make_agent()
    clock.advance(days=20)
    with db.session_scope() as s:
        engine.job_phone_health(s, Job(type="phone_health", run_at=db.utcnow()))
    assert not [x for x in sent(AGENT) if x["template"] == "agent_phone_inactive_v1"]
