"""Flow B funnel (founder, 14 Dec): the cold owner gets the first message, then one value message on day 1 and a last one on day 3, then silence;
an owner who answered but never agreed gets ONE chase about 20 h after their last message. Fakes + frozen clock."""
from datetime import timedelta

import pytest
from sqlalchemy import select

from app import db, engine, jobs, managed
from app.config import get_settings
from app.llm import FakeBackend
from app.models import Account, Job, Lead
from tests.conftest import run_jobs, sent
from tests.test_managed import OWNER, buyer, lead_by_phone, pool_id, pull, say  # noqa: F401  (autouse env + fake CASAFARI come with the import)
from tests.test_managed import env, fake_casafari  # noqa: F401


def first_message(clock):
    buyer()
    pull()
    clock.advance(seconds=31)
    run_jobs()
    assert sent(OWNER) and sent(OWNER)[0]["template"] == "cold_managed_v1"
    return lead_by_phone()


def pending(lid, kind):
    with db.session_scope() as s:
        return s.execute(select(Job).where(Job.lead_id == lid, Job.type == kind, Job.status == "pending")).scalars().all()


def test_a_silent_owner_gets_one_value_message_on_day_1_and_a_last_one_on_day_3_then_nothing(clock):
    lid = first_message(clock)
    assert sorted((j.payload or {}).get("n") for j in pending(lid, "followup")) == [2, 3]
    clock.advance(days=1, hours=2)
    run_jobs()
    two = [m for m in sent(OWNER) if m.get("template") == "managed_nudge_2_v1"]
    assert len(two) == 1 and "exclusiva" in two[0]["text"] and "BAJA" in two[0]["text"] and "Soy" not in two[0]["text"] and "persona" not in two[0]["text"]
    assert "Delicias" not in two[0]["text"] and "{{" not in two[0]["text"]
    clock.advance(days=2, hours=2)
    run_jobs()
    three = [m for m in sent(OWNER) if m.get("template") == "managed_nudge_3_v1"]
    assert len(three) == 1 and "último mensaje" in three[0]["text"] and "BAJA" in three[0]["text"] and "certificado" not in three[0]["text"]
    clock.advance(days=10)
    run_jobs()
    assert len([m for m in sent(OWNER) if m["type"] == "template"]) == 3  # first + two follow-ups, never a fourth
    with db.session_scope() as s:
        assert s.get(Lead, lid).status == "no_reply"


def test_a_reply_stops_the_follow_ups(clock):
    lid = first_message(clock)
    say(pool_id(), "Hola, sí, sigo vendiendo", "r1")
    assert pending(lid, "followup") == []
    clock.advance(days=4)
    FakeBackend.push({"text": "Genial. ¿Qué días te vienen bien para que un agente te llame?"})
    run_jobs()
    assert not [m for m in sent(OWNER) if str(m.get("template", "")).startswith("managed_nudge")]


def test_baja_after_a_follow_up_ends_everything(clock):
    lid = first_message(clock)
    clock.advance(days=1, hours=2)
    run_jobs()
    say(pool_id(), "BAJA", "r2")
    run_jobs()
    clock.advance(days=5)
    run_jobs()
    assert len([m for m in sent(OWNER) if m["type"] == "template"]) == 2
    with db.session_scope() as s:
        assert s.get(Lead, lid).do_not_contact


def offers(account_id, value):
    with db.session_scope() as s:
        a = s.get(Account, account_id)
        a.settings = {**(a.settings or {}), "offers": value}


def test_the_energy_certificate_is_only_promised_when_every_agent_of_the_zone_offers_it_and_the_home_is_expensive_enough(clock):
    laura, pepe = buyer(), buyer("Pepe", "+34633000222")
    pull()
    lid = lead_by_phone()
    with db.session_scope() as s:
        lead = s.get(Lead, lid)
        assert managed.nudge(s, 3, lead)[0].name == "managed_nudge_3_v1"  # nobody offers it: no promise
    offers(laura, ["cert"])
    with db.session_scope() as s:
        assert managed.nudge(s, 3, s.get(Lead, lid))[0].name == "managed_nudge_3_v1"  # only one of two: still no promise
    offers(pepe, ["cert", "report"])
    with db.session_scope() as s:
        lead = s.get(Lead, lid)
        assert managed.nudge(s, 3, lead)[0].name == "managed_nudge_3_cert_v1"
        lead.price = 60000
        assert managed.nudge(s, 3, lead)[0].name == "managed_nudge_3_v1"  # too cheap: the certificate would eat the commission


def test_an_owner_promised_the_certificate_is_only_offered_to_agents_who_offer_it(clock):
    laura, pepe = buyer(), buyer("Pepe", "+34633000222")
    offers(laura, ["cert"]); offers(pepe, ["cert"])
    pull(); clock.advance(seconds=31); run_jobs()
    lid = lead_by_phone()
    clock.advance(days=3, hours=2)
    run_jobs()
    assert [m for m in sent(OWNER) if m.get("template") == "managed_nudge_3_cert_v1"]
    offers(pepe, [])  # Pepe changes his mind before the owner agrees
    FakeBackend.push({"tool": "submit_lead", "input": {"availability": "martes por la tarde"}})
    FakeBackend.push({"text": "Perfecto, busco al agente de tu zona."})
    say(pool_id(), "Sí, martes por la tarde", "c1")
    clock.advance(seconds=120)
    run_jobs()
    from tests.test_managed import offers_of
    assert len(offers_of(laura)) == 1 and offers_of(pepe) == []


def test_the_sign_up_stores_only_known_offers():
    assert managed.clean_offers(["cert", "report", "yate", 5]) == ["cert", "report"]
    assert managed.clean_offers("cert") == [] and managed.clean_offers(None) == []


def test_a_follow_up_whose_template_is_not_approved_is_never_sent(clock, monkeypatch):
    lid = first_message(clock)
    monkeypatch.setattr(managed, "template_ready", lambda name: False)
    clock.advance(days=1, hours=2)
    run_jobs()
    assert not [m for m in sent(OWNER) if str(m.get("template", "")).startswith("managed_nudge")]


def talk(clock, lid):
    """The owner answers; the AI replies without sending anything to the agents (no hours given yet)."""
    say(pool_id(), "Sí, lo estoy pensando", "t1")
    FakeBackend.push({"text": "Genial. ¿Te interesaría una valoración sin compromiso?"})
    clock.advance(seconds=120)
    run_jobs()


def test_an_owner_who_answered_but_never_agreed_is_chased_once_about_20_hours_later(clock):
    lid = first_message(clock)
    talk(clock, lid)
    jobs_pending = pending(lid, "chase")
    assert len(jobs_pending) == 1
    delta = jobs_pending[0].run_at - db.utcnow()
    assert timedelta(hours=3) < delta < timedelta(hours=23)
    before = len(sent(OWNER))
    clock.advance(seconds=int(delta.total_seconds()) + 60)
    run_jobs()
    free = [m for m in sent(OWNER)[before:] if m["type"] == "text"]
    assert len(free) == 1 and "agente de tu zona" in free[0]["text"] and "Sigo por aquí" in free[0]["text"]
    assert not [m for m in sent(OWNER)[before:] if m["type"] == "template"]  # inside the free 24 h window: never a template


def test_the_chase_goes_out_once_even_if_the_owner_keeps_chatting(clock):
    lid = first_message(clock)
    talk(clock, lid)
    clock.advance(seconds=int((pending(lid, "chase")[0].run_at - db.utcnow()).total_seconds()) + 60)
    run_jobs()
    n1 = len([m for m in sent(OWNER) if m["type"] == "text" and "Sigo por aquí" in m["text"]])
    assert n1 == 1
    with db.session_scope() as s:
        assert s.get(Lead, lid).facts.get("_chased") is True
    say(pool_id(), "Perdona, estaba liado", "t2")
    FakeBackend.push({"text": "Sin problema. ¿Qué días te vienen bien?"})
    clock.advance(seconds=120)
    run_jobs()
    assert pending(lid, "chase") == []  # never a second chase
    clock.advance(days=2)
    run_jobs()
    assert len([m for m in sent(OWNER) if m["type"] == "text" and "Sigo por aquí" in m["text"]]) == 1


def test_an_owner_who_agreed_is_not_chased(clock):
    lid = first_message(clock)
    FakeBackend.push({"tool": "submit_lead", "input": {"availability": "martes por la tarde"}})
    FakeBackend.push({"text": "Perfecto, busco al agente de tu zona."})
    say(pool_id(), "Sí, martes por la tarde", "t3")
    clock.advance(seconds=120)
    run_jobs()
    assert pending(lid, "chase") == []
    clock.advance(days=2)
    run_jobs()
    assert not [m for m in sent(OWNER) if "Sigo por aquí" in m.get("text", "")]
