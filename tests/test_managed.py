"""Flow B, "Sparrow lo gestiona": ONE agency account (the pool) talks to the owners from a shared number under a brand name; agents only sign up with
zones and receive offers for the qualified owners of their zones, first to accept wins and is billed. Fakes + frozen clock."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import db, engine, managed, prospecting as P
from app.casafari import FakeCasafari, _l
from app.config import get_settings
from app.llm import FakeBackend
from app.main import app
from app.models import Account, Event, Job, Lead, Message
from app.whatsapp import FakeWhatsApp
from tests.conftest import run_jobs, sent
from tests.test_prospecting import fake_casafari  # noqa: F401  (autouse: fake CASAFARI)

AUTH = ("admin", "pw")
PICARRAL, ACTUR = 544490, 544489
LAURA, NAIM = "+34611222333", "+34622000111"
OWNER = "+34600777001"


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv("PROSPECTING_ENABLED", "true")
    monkeypatch.setenv("MANAGED_ENABLED", "true")
    monkeypatch.setenv("OPS_WHATSAPP", "699 000 111")
    monkeypatch.setenv("MANAGED_BRAND_NAME", "Casa Directa")
    monkeypatch.setenv("ADMIN_PASSWORD", "pw")
    get_settings.cache_clear()


def buyer(name="Laura García", phone=LAURA, zones=((PICARRAL, "Picarral"),), agency="Remax Zaragoza"):
    with db.session_scope() as s:
        return managed.create_buyer(s, name=name, agency=agency, phone=phone, zones=[{"id": i, "name": n} for i, n in zones], approved=True).id


def pool_id():
    with db.session_scope() as s:
        return managed.ensure_pool(s).id


def pull(place=PICARRAL, phone=OWNER, listing=901):
    FakeCasafari.listings = [_l(listing, "Idealista", "apartment", 150000 + listing, 80, phone, "Marta Gómez", loc=place, first_seen="2026-09-29")]
    with db.session_scope() as s:
        r = P.run_for_account(s, s.get(Account, pool_id()))
    assert r["created"] == 1, r
    return r


def say(account_id, text, mid, phone=OWNER):
    with db.session_scope() as s:
        return engine.handle_inbound(s, s.get(Account, account_id), phone.lstrip("+"), {"id": mid, "type": "text", "text": text})


def lead_by_phone(phone=OWNER):
    with db.session_scope() as s:
        return s.execute(select(Lead).where(Lead.phone == phone)).scalar_one().id


def qualified_lead(clock, availability="martes y jueves por la tarde"):
    """One owner from Picarral who agreed to a valuation and gave hours."""
    pull()
    clock.advance(seconds=31)
    run_jobs()
    FakeBackend.push({"tool": "submit_lead", "input": {"availability": availability}})
    FakeBackend.push({"text": "Perfecto, busco al agente de tu zona y te contactará en esos horarios."})
    say(pool_id(), "Sí, me interesa. Martes y jueves por la tarde", "in1")
    clock.advance(seconds=120)
    run_jobs()
    return lead_by_phone()


def agent_says(phone, text, mid, context_id=None):
    with db.session_scope() as s:
        return engine.handle_sparrow_inbound(s, phone.lstrip("+"), {"id": mid, "type": "button" if context_id else "text", "text": text, "context_id": context_id})


def offers_of(account_id):
    with db.session_scope() as s:
        return [e.data["wamid"] for e in s.execute(select(Event).where(Event.name == "lead_offer", Event.account_id == account_id).order_by(Event.id)).scalars()]


# ---------------------------------------------------------------- agents sign up with zones

def test_an_agent_signs_up_with_name_phone_and_zones_and_the_pool_searches_their_zones():
    a = buyer(zones=((PICARRAL, "Picarral"), (ACTUR, "Actur")))
    b = buyer("Naim", NAIM, zones=((ACTUR, "Actur"), (544491, "Delicias")))
    with db.session_scope() as s:
        acc = s.get(Account, a)
        assert acc.status == "live" and engine.is_buyer(acc) and not s.execute(select(Lead).where(Lead.account_id == a)).first()
        assert P.why_not(acc, P.config_for(acc)) == "buyer_only"  # agents never search by themselves
        pool = managed.ensure_pool(s)
        assert {l["id"] for l in P.locations_for(P.config_for(pool))} == {PICARRAL, ACTUR, 544491}  # the union, each place once
        assert P.why_not(pool, P.config_for(pool)) is None


def test_sign_up_needs_a_valid_mobile_a_name_and_a_zone_and_the_same_mobile_updates_instead_of_duplicating():
    with db.session_scope() as s:
        for kw in ({"phone": "123"}, {"name": " "}, {"zones": []}):
            args = {"name": "Laura", "agency": "", "phone": LAURA, "zones": [{"id": PICARRAL, "name": "Picarral"}], **kw}
            with pytest.raises(ValueError):
                managed.create_buyer(s, **args)
    a = buyer()
    with db.session_scope() as s:
        with pytest.raises(ValueError):  # the same mobile never edits an existing agent (anyone could overwrite them)
            managed.create_buyer(s, name="Impostor", agency="X", phone=LAURA, zones=[{"id": ACTUR, "name": "Actur"}])
    with db.session_scope() as s:
        acc = s.get(Account, a)
        assert acc.agent_name == "Laura García" and [z["id"] for z in acc.settings["zones"]] == [PICARRAL]


# ---------------------------------------------------------------- the agency talks to the owners

def test_the_owner_hears_from_the_agency_not_from_an_agent_and_not_from_sparrow(clock):
    buyer()
    pull()
    clock.advance(seconds=31)
    run_jobs()
    out = sent(OWNER)
    assert len(out) == 1 and out[0]["from"] == "managed" and out[0]["template"] == "cold_managed_v1"
    text = out[0]["text"]
    assert "Hola Marta" in text and "anuncio de piso" in text and text.endswith("Si prefieres que no te escriba más, responde BAJA. Soy una IA.") and "http" not in text and "asistente" not in text  # AI disclosure (G13) + opt-out, no agency or agent named
    assert "Laura" not in text and "Remax" not in text and "Sparrow" not in text
    with db.session_scope() as s:
        lead = s.get(Lead, lead_by_phone())
        assert (not lead.introduced) and lead.account_id == pool_id() and lead.facts["_source"]["place_id"] == PICARRAL


def test_nothing_is_searched_when_no_agent_has_chosen_a_zone():
    with db.session_scope() as s:
        pool = managed.ensure_pool(s)
        assert P.why_not(pool, P.config_for(pool)) == "no_location"


def test_the_shared_number_is_subscribed_to_our_webhook_with_the_template_button():
    with TestClient(app) as c:
        r = c.post("/admin/managed/templates", auth=AUTH, follow_redirects=False)
    assert "Avisos del n" in r.headers["location"].replace("%C3%BA", "ú").replace("%20", " ")


def test_the_shared_templates_are_submitted_to_the_shared_number():
    rows = managed.submit_shared_templates()
    assert [r["name"] for r in rows] == ["cold_managed_v1", "managed_nudge_2_v1", "managed_nudge_3_v2", "managed_waiting_v1"] and all(r["ok"] for r in rows)


# ---------------------------------------------------------------- qualified owners are offered to the agents of the zone

def test_a_qualified_owner_is_offered_only_to_the_agents_of_their_zone(clock):
    laura = buyer()
    actur_only = buyer("Pepe", "+34633000222", zones=((ACTUR, "Actur"),))
    lid = qualified_lead(clock)
    with db.session_scope() as s:
        lead = s.get(Lead, lid)
        assert lead.status == "qualified" and lead.facts["availability"] == "martes y jueves por la tarde"
    assert len(offers_of(laura)) == 1 and offers_of(actur_only) == []
    offer = [m for m in sent(LAURA) if m["template"] == "agent_lead_offer_v3"]
    assert len(offer) == 1 and offer[0]["from"] == "sparrow"
    assert "30 €" in offer[0]["text"] and "Lo quiero" in offer[0]["text"] and "Marta" not in offer[0]["text"] and OWNER not in offer[0]["text"]  # no owner data before accepting
    assert sent(OWNER)[-1]["from"] == "managed" and "agente de tu zona" in sent(OWNER)[-1]["text"]


def test_the_first_agent_to_accept_gets_the_owner_pays_once_and_the_ai_steps_out(clock):
    laura, naim = buyer(), buyer("Naim", NAIM)
    lid = qualified_lead(clock)
    r = agent_says(LAURA, "Lo quiero", "a1", offers_of(laura)[0])
    assert r == "accepted"
    detail = [m for m in sent(LAURA) if m["type"] == "text"][-1]["text"]
    assert OWNER in detail and "Marta Gómez" in detail and "martes y jueves por la tarde" in detail and "30 €" in detail
    assert "ListingUrl" not in detail and "example.test" not in detail  # CASAFARI listing data never reaches the agent
    with db.session_scope() as s:
        lead = s.get(Lead, lid)
        assert lead.status == "sold" and lead.human_owned
        sold = s.execute(select(Event).where(Event.name == "lead_sold")).scalars().all()
        assert len(sold) == 1 and sold[0].account_id == laura and sold[0].data["price"] == 30
        assert sold[0].data["source"] == "promo" and sold[0].data["accepted"] is True and sold[0].data["asking"] == 150901 and sold[0].data["rate"] == 0.0017 and sold[0].data["computed"] == 260  # the data for dynamic pricing later
    assert "Laura" in sent(OWNER)[-1]["text"] and "Remax Zaragoza" in sent(OWNER)[-1]["text"]  # the owner learns who will call
    assert agent_says(NAIM, "Lo quiero", "n1", offers_of(naim)[0]) == "late"  # second agent: already taken
    assert "ya lo ha cogido otro agente" in [m for m in sent(NAIM) if m["type"] == "text"][-1]["text"]
    with db.session_scope() as s:
        assert len(s.execute(select(Event).where(Event.name == "lead_sold")).scalars().all()) == 1


def test_a_plain_yes_works_too_and_the_button_picks_the_right_offer_among_several(clock):
    laura = buyer()
    qualified_lead(clock)
    pull(phone="+34600777002", listing=902)
    clock.advance(seconds=300)
    run_jobs()
    FakeBackend.push({"tool": "submit_lead", "input": {"availability": "mañanas"}})
    FakeBackend.push({"text": "Hecho."})
    say(pool_id(), "Sí, por las mañanas", "in2", phone="+34600777002")
    clock.advance(seconds=120)
    run_jobs()
    first, second = offers_of(laura)
    assert agent_says(LAURA, "Lo quiero", "b1", second) == "accepted"  # the button answered the SECOND offer
    with db.session_scope() as s:
        sold = s.execute(select(Event).where(Event.name == "lead_sold")).scalar_one()
        assert s.get(Lead, sold.lead_id).phone == "+34600777002"
    assert agent_says(LAURA, "sí", "b3") != "accepted"  # a plain "sí" never buys a lead
    with db.session_scope() as s:
        assert len(s.execute(select(Event).where(Event.name == "lead_sold")).scalars().all()) == 1
    assert agent_says(LAURA, "lo quiero", "b2") == "accepted"  # no button, explicit words: the oldest still-open offer
    with db.session_scope() as s:
        assert len(s.execute(select(Event).where(Event.name == "lead_sold")).scalars().all()) == 2


def test_an_agent_who_declines_is_left_alone_and_the_lead_can_still_go_to_someone_else(clock):
    laura, naim = buyer(), buyer("Naim", NAIM)
    lid = qualified_lead(clock)
    assert agent_says(LAURA, "No, gracias", "d1", offers_of(laura)[0]) == "declined"
    assert agent_says(NAIM, "Lo quiero", "n1", offers_of(naim)[0]) == "accepted"
    with db.session_scope() as s:
        assert s.get(Lead, lid).status == "sold"


def test_a_lead_in_a_zone_nobody_chose_goes_to_the_operator(clock):
    buyer(zones=((ACTUR, "Actur"),))
    pull(place=ACTUR)  # the agent is in Actur...
    with db.session_scope() as s:  # ...but the pool searched a place nobody covers anymore
        lead = s.execute(select(Lead)).scalar_one()
        lead.facts = {**lead.facts, "_source": {**lead.facts["_source"], "place_id": PICARRAL, "location_id": None}}
    clock.advance(seconds=31)
    run_jobs()
    FakeBackend.push({"tool": "submit_lead", "input": {"availability": "lunes"}})
    FakeBackend.push({"text": "Perfecto."})
    say(pool_id(), "Sí, los lunes", "in1")
    clock.advance(seconds=120)
    run_jobs()
    with db.session_scope() as s:
        assert s.execute(select(Lead)).scalar_one().status == "no_buyer"
    assert any("sin agente" in m["text"] for m in sent("+34699000111"))


def test_a_lead_nobody_accepts_is_reported_once_after_the_deadline(clock):
    buyer()
    lid = qualified_lead(clock)
    clock.advance(hours=25)
    run_jobs()
    with db.session_scope() as s:
        assert s.get(Lead, lid).status == "unsold"
    assert len([m for m in sent("+34699000111") if "sin vender" in m["text"]]) == 1


def test_the_ai_cannot_hand_over_an_owner_without_hours(clock):
    buyer()
    pull()
    clock.advance(seconds=31)
    run_jobs()
    FakeBackend.push({"tool": "submit_lead", "input": {"availability": "  "}})
    FakeBackend.push({"text": "¿Qué días te vendrían bien?"})
    say(pool_id(), "Sí, me interesa", "in1")
    clock.advance(seconds=120)
    run_jobs()
    with db.session_scope() as s:
        assert s.get(Lead, lead_by_phone()).status != "qualified"
    assert not [m for m in sent(LAURA) if m["template"] == "agent_lead_offer_v3"]


# ---------------------------------------------------------------- hard rules still hold for the agency account

def test_an_owner_who_says_baja_is_never_offered_to_anyone(clock):
    buyer()
    pull()
    clock.advance(seconds=31)
    run_jobs()
    say(pool_id(), "BAJA", "in1")
    clock.advance(seconds=120)
    run_jobs()
    with db.session_scope() as s:
        assert s.get(Lead, lead_by_phone()).do_not_contact
    assert not [m for m in sent(LAURA) if m["template"] == "agent_lead_offer_v3"]


def test_an_owner_message_on_the_shared_number_reaches_the_agency_and_strangers_are_ignored(clock, monkeypatch):
    monkeypatch.setenv("MANAGED_PHONE_NUMBER_ID", "mpn1")
    get_settings.cache_clear()
    buyer()
    pull()
    clock.advance(seconds=31)
    run_jobs()
    body = lambda frm, mid: {"entry": [{"id": "w", "changes": [{"field": "messages", "value": {"metadata": {"phone_number_id": "mpn1"}, "messages": [
        {"id": mid, "from": frm, "type": "text", "text": {"body": "Hola, sí"}}]}}]}]}
    FakeBackend.push({"text": "Genial, ¿te vendría bien que te llame un agente?"})
    with TestClient(app) as c:
        assert c.post("/webhooks/meta", json=body(OWNER.lstrip("+"), "wamid.1")).status_code == 200
        assert c.post("/webhooks/meta", json=body("34699999999", "wamid.2")).status_code == 200  # G1: not a lead
    run_jobs()
    with db.session_scope() as s:
        assert s.get(Lead, lead_by_phone()).has_replied
        assert not s.execute(select(Message).where(Message.wa_message_id == "wamid.2")).first()


def test_the_button_reply_arrives_with_the_id_of_the_offer_it_answers(clock, monkeypatch):
    monkeypatch.setenv("SPARROW_PHONE_NUMBER_ID", "sparrow")
    get_settings.cache_clear()
    laura = buyer()
    lid = qualified_lead(clock)
    wamid = offers_of(laura)[0]
    body = {"entry": [{"id": "w", "changes": [{"field": "messages", "value": {"metadata": {"phone_number_id": "sparrow"}, "messages": [
        {"id": "wamid.btn", "from": LAURA.lstrip("+"), "type": "button", "button": {"text": "Lo quiero", "payload": "Lo quiero"}, "context": {"id": wamid}}]}}]}]}
    with TestClient(app) as c:
        assert c.post("/webhooks/meta", json=body).status_code == 200
    with db.session_scope() as s:
        assert s.get(Lead, lid).status == "sold"


def test_a_bad_rating_on_the_shared_number_pauses_the_agency_search(clock):
    buyer()
    with db.session_scope() as s:
        s.add(Event(name="managed_quality", data={"rating": "RED"}))
    FakeCasafari.listings = [_l(903, "Idealista", "apartment", 150003, 80, "+34600777003", loc=PICARRAL, first_seen="2026-09-29")]
    with db.session_scope() as s:
        r = P.run_for_account(s, s.get(Account, pool_id()))
        assert r["ran"] is False and r["reason"] == "paused"


# ---------------------------------------------------------------- the public sign-up and the switch

def test_the_sign_up_page_creates_an_agent_and_turns_zone_names_into_places():
    with TestClient(app) as c:
        page = c.get("/alta")
        assert page.status_code == 200 and "Picarral" in page.text and "Casa Directa" in page.text and "const PRICE = 50, PROMO = 30, PROMO_N = 5, CONTACT = " in page.text and "/static/vendor/leaflet/leaflet.js" in page.text
        ok = c.post("/api/alta", json={"name": "Diego Ruiz", "agency": "MundoCasa", "phone": "611 000 222", "zones": ["Picarral", "Actur", "Zona Inventada"], "accept": True})
        assert ok.json()["ok"] and ok.json()["zones"] == ["Picarral", "Actur"] and ok.json()["missing"] == ["Zona Inventada"] and ok.json()["pending"] is True
        assert c.post("/api/alta", json=["x"]).status_code == 400 and c.post("/api/alta", json={"zones": "Actur"}).status_code == 400  # not an object / not a list
        z = c.post("/api/alta", json={"name": "Z", "phone": "611000444", "zones": ["Zaragoza"], "accept": True}).json()
        assert z["ok"] and z["zones"] == [] and z["missing"] == ["Zaragoza"]  # the whole province/city is not a barrio: saved on the waiting list, searched later
        assert c.post("/api/alta", json={"name": "Whole", "phone": "611000555", "zones": ["Toda Zaragoza"], "accept": True}).json()["zones"] == ["Toda Zaragoza"]
        again = c.post("/api/alta", json={"name": "Dup", "phone": "611 000 222", "zones": ["Actur"], "accept": True}).json()
        assert again["ok"] and again["already"] is True  # same mobile again: a retry is a success for them, the first sign-up is never edited
        assert not c.post("/api/alta", json={"name": "X", "phone": "611000333", "zones": ["Picarral"], "accept": False}).json()["ok"]  # terms
        assert not c.post("/api/alta", json={"name": "X", "phone": "611000333", "zones": [], "accept": True}).json()["ok"]  # no zone at all
        assert c.post("/api/alta", json={"website": "spam"}).json() == {"ok": True}  # honeypot: nothing created
    with db.session_scope() as s:
        accs = [a for a in s.execute(select(Account)).scalars() if engine.is_buyer(a)]
        diego = next(a for a in accs if a.agent_name == "Diego Ruiz")
        assert diego.status == "onboarding" and {z["id"] for z in diego.settings["zones"]} == {PICARRAL, ACTUR}  # waits for the operator
        assert not P.locations_for(P.config_for(managed.ensure_pool(s)))  # a pending agent adds nothing to the search
        assert any("alta de agente" in m["text"] for m in sent("+34699000111"))  # the operator is told
    with TestClient(app) as c:
        assert c.post(f"/admin/managed/approve/{diego.id}", auth=AUTH, follow_redirects=False).status_code == 303
    with db.session_scope() as s:
        assert s.get(Account, diego.id).status == "live" and {l["id"] for l in P.locations_for(P.config_for(managed.ensure_pool(s)))} == {PICARRAL, ACTUR}


def test_home_sends_new_agents_to_the_short_sign_up_by_default_and_flow_a_stays_reachable(monkeypatch):
    with TestClient(app) as c:
        assert c.get("/", headers={"user-agent": "Mozilla/5.0"}, follow_redirects=False).headers["location"] == "/alta"  # the short flow is the core one
        assert c.get("/?flow=a", headers={"user-agent": "Mozilla/5.0"}, follow_redirects=False).headers["location"].startswith("/o/")
    monkeypatch.setenv("DEFAULT_FLOW", "a")  # the operator can still switch it back
    get_settings.cache_clear()
    with TestClient(app) as c:
        assert c.get("/", headers={"user-agent": "Mozilla/5.0"}, follow_redirects=False).headers["location"].startswith("/o/")


def test_the_admin_page_and_hand_sign_up_work_and_billing_lists_accepted_leads(clock):
    laura = buyer()
    lid = qualified_lead(clock)
    agent_says(LAURA, "Lo quiero", "a1", offers_of(laura)[0])
    with TestClient(app) as c:
        page = c.get("/admin/managed", auth=AUTH).text
        assert "Casa Directa" in page and "Laura García" in page and "Picarral" in page and "sold: 1" in page
        r = c.post("/admin/managed/accounts", data={"agent_name": "Diego", "phone": "611 000 111", "zones": "Picarral, Zona Inventada"}, auth=AUTH, follow_redirects=False)
        assert r.status_code == 303 and "Zona Inventada" in r.headers["location"].replace("%20", " ")
        bill = c.get("/admin/billing", auth=AUTH).text
        assert "Leads aceptados por agentes" in bill and "30 €" in bill
        assert "cold_managed_v1" in c.get("/admin/managed", auth=AUTH).text


def test_flow_a_is_untouched(clock, account):
    with db.session_scope() as s:
        lead, _ = engine.ingest_lead(s, s.get(Account, account), {"name": "Marta", "phone": "600 000 001", "zone": "Delicias", "property_type": "piso", "source": "lystos"})
    clock.advance(seconds=31)
    run_jobs()
    out = sent("+34600000001")
    assert out and out[0]["from"] == "pn1" and out[0]["template"] == "lead_first_contact_v2" and "asistente virtual de Laura" in out[0]["text"]


def test_an_owner_who_writes_again_after_being_passed_on_is_not_offered_twice(clock):
    laura = buyer()
    qualified_lead(clock)
    FakeBackend.push({"tool": "submit_lead", "input": {"availability": "otro día"}})
    FakeBackend.push({"text": "Ya está en marcha."})
    say(pool_id(), "¿Y cuándo me llaman?", "in9")
    clock.advance(seconds=120)
    run_jobs()
    assert len(offers_of(laura)) == 1


def test_a_flow_a_agent_who_also_signs_up_as_an_agent_still_gets_their_offers(clock, account):
    with db.session_scope() as s:
        s.get(Account, account).personal_whatsapp = LAURA  # the same mobile as the old flow A account
    laura = buyer()
    lid = qualified_lead(clock)
    assert agent_says(LAURA, "Lo quiero", "x1", offers_of(laura)[0]) == "accepted"
    with db.session_scope() as s:
        assert s.get(Lead, lid).status == "sold"


# ---------------------------------------------------------------- review findings

def test_an_old_button_never_buys_or_declines_another_lead(clock):
    laura = buyer()
    qualified_lead(clock)
    pull(phone="+34600777002", listing=902)
    clock.advance(seconds=300)
    run_jobs()
    FakeBackend.push({"tool": "submit_lead", "input": {"availability": "mañanas"}})
    FakeBackend.push({"text": "Hecho."})
    say(pool_id(), "Sí, por las mañanas", "in2", phone="+34600777002")
    clock.advance(seconds=120)
    run_jobs()
    first, second = offers_of(laura)
    assert agent_says(LAURA, "Lo quiero", "c1", first) == "accepted"
    assert agent_says(LAURA, "Lo quiero", "c2", first) == "closed"  # the same (now closed) button again
    assert agent_says(LAURA, "No, gracias", "c3", first) == "closed"
    with db.session_scope() as s:
        assert [e.lead_id for e in s.execute(select(Event).where(Event.name == "lead_sold")).scalars()] == [lead_by_phone()]  # the second lead was not touched


def test_loose_phrases_never_buy_or_decline(clock):
    laura = buyer()
    qualified_lead(clock)
    assert agent_says(LAURA, "Quiero darme de baja", "l1") not in ("accepted", "declined")
    assert agent_says(LAURA, "No me llega el teléfono", "l2") not in ("accepted", "declined")
    with db.session_scope() as s:
        assert not s.execute(select(Event).where(Event.name.in_(("lead_sold", "lead_declined")))).first()
    assert offers_of(laura)


def test_offers_survive_a_failed_final_reply_and_are_not_sent_twice(clock, monkeypatch):
    laura = buyer()
    pull()
    clock.advance(seconds=31)
    run_jobs()
    calls = {"n": 0}
    real = FakeBackend.complete

    def flaky(self, system, messages, tools):
        calls["n"] += 1
        if calls["n"] == 2:
            raise TimeoutError("the model timed out after the tool call")
        return real(self, system, messages, tools)

    monkeypatch.setattr(FakeBackend, "complete", flaky)
    FakeBackend.push({"tool": "submit_lead", "input": {"availability": "martes"}})
    say(pool_id(), "Sí, martes", "in1")
    clock.advance(seconds=120)
    run_jobs()
    clock.advance(seconds=300)
    run_jobs()
    assert len(offers_of(laura)) == 1  # sent once, not on every retry
    assert any("agente de tu zona te contactará" in m["text"] for m in sent(OWNER))  # and the owner still got an answer


def test_the_sale_survives_a_failed_confirmation_and_the_operator_gets_the_details(clock):
    laura = buyer()
    lid = qualified_lead(clock)
    def boom(text):
        raise RuntimeError("meta down")

    with db.session_scope() as s:
        assert managed.accept_offer(s, s.get(Account, laura), s.get(Lead, lid), boom) == "accepted"
    with db.session_scope() as s:
        assert s.get(Lead, lid).status == "sold" and len(s.execute(select(Event).where(Event.name == "lead_sold")).scalars().all()) == 1
    assert any("sin datos enviados" in m["text"] for m in sent("+34699000111"))


def test_free_text_from_an_agent_is_cleaned_before_an_owner_reads_it(clock):
    laura = buyer(name="Laura <b>García</b>", agency="Remax http://evil.example/x?a=1 Zaragoza")
    qualified_lead(clock)
    agent_says(LAURA, "Lo quiero", "a1", offers_of(laura)[0])
    notice = sent(OWNER)[-1]["text"]
    assert "http" not in notice and "<" not in notice and "evil" not in notice and "//" not in notice and "Laura" in notice


def test_a_lead_found_under_a_parent_place_still_reaches_the_barrio_agent(clock):
    barrio = buyer(zones=((PICARRAL, "Picarral"),))
    city_agent = buyer("Pepe", "+34633000222", zones=((312416, "Zaragoza capital"),))
    pull(place=312416)  # searched under the whole city...
    with db.session_scope() as s:
        lead = s.execute(select(Lead)).scalar_one()
        lead.facts = {**lead.facts, "_source": {**lead.facts["_source"], "location_id": PICARRAL}}  # ...but the listing says Picarral
    clock.advance(seconds=31)
    run_jobs()
    FakeBackend.push({"tool": "submit_lead", "input": {"availability": "lunes"}})
    FakeBackend.push({"text": "Perfecto."})
    say(pool_id(), "Sí, lunes", "in1")
    clock.advance(seconds=120)
    run_jobs()
    assert offers_of(barrio) and offers_of(city_agent)


def test_the_sign_up_rate_limit_uses_the_hop_our_proxy_added(monkeypatch):
    from app import web
    web._alta_hits.clear()
    with TestClient(app) as c:
        for i in range(web.ALTA_PER_HOUR):
            c.post("/api/alta", json={"name": "A", "phone": "611000333", "zones": [], "accept": True}, headers={"x-forwarded-for": f"9.9.9.{i}, 5.5.5.5"})
        r = c.post("/api/alta", json={"name": "A", "phone": "611000333", "zones": [], "accept": True}, headers={"x-forwarded-for": "1.2.3.4, 5.5.5.5"})
        assert r.status_code == 429  # spoofing the first entry does not help


def test_first_leads_cost_the_pilot_price_then_the_zone_rate_and_the_agent_pays_what_the_offer_said(clock, monkeypatch):
    monkeypatch.setenv("MANAGED_PROMO_LEADS", "1")
    monkeypatch.setenv("MANAGED_PROMO_PRICE_EUR", "30")
    get_settings.cache_clear()
    laura = buyer()
    with db.session_scope() as s:  # the operator's rate for Picarral
        pool = managed.ensure_pool(s)
        pool.settings = {**pool.settings, "zone_prices": {str(PICARRAL): 55}}
    qualified_lead(clock)
    assert agent_says(LAURA, "Lo quiero", "a1", offers_of(laura)[0]) == "accepted"  # first lead: pilot price
    with db.session_scope() as s:
        assert [e.data["price"] for e in s.execute(select(Event).where(Event.name == "lead_sold")).scalars()] == [30]
    FakeCasafari.listings = [_l(902, "Idealista", "apartment", 190000, 90, "+34600777002", "Pedro Ruiz", loc=PICARRAL, first_seen="2026-09-29")]
    with db.session_scope() as s:
        assert P.run_for_account(s, s.get(Account, pool_id()))["created"] == 1
    clock.advance(seconds=31)
    run_jobs()
    FakeBackend.push({"tool": "submit_lead", "input": {"availability": "lunes por la mañana"}}, {"text": "Perfecto, te contactarán."})
    say(pool_id(), "Sí, me interesa. Lunes por la mañana", "in2", "+34600777002")
    clock.advance(seconds=120)
    run_jobs()
    offer_text = [m for m in sent(LAURA) if m["type"] == "template"][-1]["text"]
    assert "55" in offer_text  # second lead: the zone's rate
    assert agent_says(LAURA, "Lo quiero", "a2", offers_of(laura)[-1]) == "accepted"
    with db.session_scope() as s:
        assert [e.data["price"] for e in s.execute(select(Event).where(Event.name == "lead_sold").order_by(Event.id)).scalars()] == [30, 55]


@pytest.mark.parametrize("asking,expected", [(60000, 100), (100000, 170), (245000, 420), (400000, 680), (2000000, 3400), (20000, 50), (None, None), (0, None)])
def test_the_price_is_017_percent_of_the_asking_price_floor_50_rounded_to_10_no_cap(asking, expected):
    assert managed.formula_price(asking) == expected


def test_a_listing_without_a_price_costs_the_default_price_and_the_operator_rates_and_agent_overrides_win(clock, monkeypatch):
    monkeypatch.setenv("MANAGED_PROMO_LEADS", "0")  # the launch price is tested below
    get_settings.cache_clear()
    laura = buyer()
    pull()
    with db.session_scope() as s:
        lead, agent = s.get(Lead, lead_by_phone()), s.get(Account, laura)
        assert managed.price_breakdown(s, agent, lead)["source"] == "formula"
        lead.price = None
        bd = managed.price_breakdown(s, agent, lead)
        assert bd["source"] == "default" and bd["price"] == 50 and bd["asking"] is None
        lead.price = 400000
        pool = s.get(Account, lead.account_id)
        pool.settings = {**pool.settings, "zone_prices": {str(PICARRAL): 90}}
        assert managed.price_breakdown(s, agent, lead)["price"] == 90  # the operator's rate for the zone
        agent.settings = {**agent.settings, "lead_price": 120}
        assert managed.price_breakdown(s, agent, lead)["price"] == 120 and managed.price_for(s, agent, lead) == 120  # the agent's own price wins


def test_the_price_in_the_offer_is_the_price_billed_even_if_the_formula_changes_later(clock, monkeypatch):
    monkeypatch.setenv("MANAGED_PROMO_LEADS", "0")
    get_settings.cache_clear()
    laura = buyer()
    lid = qualified_lead(clock)
    offer = [m for m in sent(LAURA) if m["template"] == "agent_lead_offer_v3"][0]["text"]
    assert "260 €" in offer
    monkeypatch.setenv("MANAGED_PRICE_RATE", "0.01")
    get_settings.cache_clear()
    assert agent_says(LAURA, "Lo quiero", "p1", offers_of(laura)[0]) == "accepted"
    with db.session_scope() as s:
        sold = s.execute(select(Event).where(Event.name == "lead_sold")).scalars().one()
        assert sold.data["price"] == 260


def test_the_operator_marks_whether_the_meeting_happened_and_billing_shows_the_share(clock, monkeypatch):
    laura = buyer()
    lid = qualified_lead(clock)
    assert agent_says(LAURA, "Lo quiero", "h1", offers_of(laura)[0]) == "accepted"
    with TestClient(app) as c:
        assert "Reunión hecha: sí" in c.get(f"/admin/leads/{lid}", auth=AUTH).text
        assert "sin marcar" in c.get("/admin/billing", auth=AUTH).text
        r = c.post(f"/admin/leads/{lid}/action", data={"action": "held_yes"}, auth=AUTH, follow_redirects=False)
        assert r.status_code == 303
        assert "1 sí" in c.get("/admin/billing", auth=AUTH).text
    with db.session_scope() as s:
        assert s.get(Lead, lid).facts["_meeting_held"] == "yes"
        assert s.execute(select(Event).where(Event.name == "meeting_held", Event.lead_id == lid)).scalars().one().data["value"] == "yes"


def test_launch_price_an_agents_first_five_leads_cost_30_then_the_formula(clock):
    """No reviews yet: the first 5 accepted leads of every agent cost 30 (IVA included) whatever the home is worth; from the 6th the formula applies."""
    laura = buyer()
    pull()
    with db.session_scope() as s:
        lead, agent = s.get(Lead, lead_by_phone()), s.get(Account, laura)
        lead.price = 400000
        assert managed.price_breakdown(s, agent, lead)["source"] == "promo" and managed.price_for(s, agent, lead) == 30
        for i in range(5):  # five leads already bought
            s.add(Event(name="lead_sold", account_id=laura, lead_id=None, data={"price": 30}))
        s.flush()
        bd = managed.price_breakdown(s, agent, lead)
        assert bd["source"] == "formula" and bd["price"] == 680
