"""Flow B funnel (founder, 14 Dec): the cold owner gets the first message, then one value message on day 1 and a last one on day 3, then silence;
an owner who answered but never agreed gets ONE chase about 20 h after their last message. Fakes + frozen clock."""
from datetime import timedelta

import pytest
from sqlalchemy import select

from app import db, engine, jobs, managed
from app.config import get_settings
from app.llm import FakeBackend
from app.models import Account, Event, Job, Lead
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
    assert len(two) == 1 and "exclusiva" in two[0]["text"] and "Soy" not in two[0]["text"] and "persona" not in two[0]["text"]
    assert "BAJA" not in two[0]["text"] and "sparrowai" not in two[0]["text"] and "quiénes somos" not in two[0]["text"] and "{{" not in two[0]["text"]
    clock.advance(days=2, hours=2)
    run_jobs()
    three = [m for m in sent(OWNER) if m.get("template") == "managed_nudge_3_v2"]
    assert len(three) == 1 and "último mensaje" in three[0]["text"] and "BAJA" in three[0]["text"] and "papeles" in three[0]["text"]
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


def test_message_3_gifts_education_not_money(clock):
    first_message(clock)
    clock.advance(days=3, hours=2)
    run_jobs()
    m = [x for x in sent(OWNER) if x.get("template") == "managed_nudge_3_v2"]
    assert len(m) == 1 and "lista de papeles" in m[0]["text"] and "BAJA" in m[0]["text"]
    assert not any(w in m[0]["text"] for w in ("€", "euros", "gratis el certificado", "descuento"))  # no money, no promise an agent has to keep


def test_saying_yes_to_message_3_sends_the_list_of_papers_once_and_the_ai_carries_on(clock):
    lid = first_message(clock)
    clock.advance(days=3, hours=2)
    run_jobs()
    FakeBackend.push({"text": "Genial. ¿Sigues pensando en vender y te gustaría una valoración sin compromiso?"})
    say(pool_id(), "Sí, envíamela", "g1")
    clock.advance(seconds=120)
    run_jobs()
    papers = [m for m in sent(OWNER) if m["type"] == "text" and "Nota simple" in m["text"]]
    assert len(papers) == 1 and "Certificado energético" in papers[0]["text"] and "IBI" in papers[0]["text"]
    FakeBackend.push({"text": "Perfecto, ¿qué días te vienen bien?"})
    say(pool_id(), "Sí, gracias", "g2")
    clock.advance(seconds=120)
    run_jobs()
    assert len([m for m in sent(OWNER) if m["type"] == "text" and "Nota simple" in m["text"]]) == 1  # never twice
    with db.session_scope() as s:
        assert s.get(Lead, lid).facts["_guide_sent"] is True


def test_the_list_is_only_sent_after_message_3(clock):
    first_message(clock)
    FakeBackend.push({"text": "Hola, ¿sigues vendiendo?"})
    say(pool_id(), "Sí", "g3")
    clock.advance(seconds=120)
    run_jobs()
    assert not [m for m in sent(OWNER) if "Nota simple" in m.get("text", "")]


def test_flow_a_offers_are_stored_clean_and_reach_the_ai_prompt(account):
    from fastapi.testclient import TestClient
    from app.main import app
    from app.prompt import build_system_prompt
    from app.models import Account
    with db.session_scope() as s:
        token = s.get(Account, account).public_token
    with TestClient(app) as c:
        r = c.post(f"/api/o/{token}/answers", json={"offers": ["cert", "yate"]})
        assert r.status_code == 200
    with db.session_scope() as s:
        acc = s.get(Account, account)
        assert acc.settings["offers"] == ["cert"]
        lead = Lead(account_id=acc.id, phone="+34600999111", name="Marta")
        s.add(lead); s.flush()
        text = build_system_prompt(acc, lead, must_introduce=True)
        assert "certificado energético gratis" in text and "informe de valoración" not in text and "ni dinero" in text
        acc.settings = {**acc.settings, "offers": []}
        assert "PUEDE ofrecer" not in build_system_prompt(acc, lead, must_introduce=True)


def test_clean_offers_keeps_only_known_ones():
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
    assert len(free) == 1 and "qué te está costando más" in free[0]["text"] and "Sigo por aquí" in free[0]["text"]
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


def test_the_ai_hands_over_the_checklist_once_and_the_text_is_ours(clock):
    lid = first_message(clock)
    FakeBackend.push({"tool": "send_guide", "input": {"which": "checklist"}})
    FakeBackend.push({"text": "Te paso unas preguntas que conviene aclarar antes de firmar con cualquiera."})
    say(pool_id(), "Ya hablo con una agencia, me han propuesto exclusiva", "k1")
    clock.advance(seconds=120)
    run_jobs()
    docs = [m for m in sent(OWNER) if m["type"] == "text" and "Antes de firmar con una inmobiliaria" in m["text"]]
    assert len(docs) == 1 and "¿Puedo cancelarlo?" in docs[0]["text"] and "por escrito" in docs[0]["text"]
    FakeBackend.push({"tool": "send_guide", "input": {"which": "checklist"}})  # the model asks again: refused in code
    FakeBackend.push({"text": "¿Sigues pensando en vender?"})
    say(pool_id(), "vale gracias", "k2")
    clock.advance(seconds=120)
    run_jobs()
    assert len([m for m in sent(OWNER) if "Antes de firmar con una inmobiliaria" in m.get("text", "")]) == 1
    with db.session_scope() as s:
        assert s.get(Lead, lid).facts["_guides"] == ["checklist"]
        assert s.execute(select(Event).where(Event.name == "guide_sent", Event.lead_id == lid)).scalars().first().data["which"] == "checklist"


def test_the_kit_and_an_unknown_guide(clock):
    first_message(clock)
    FakeBackend.push({"tool": "send_guide", "input": {"which": "kit"}})
    FakeBackend.push({"tool": "send_guide", "input": {"which": "invented"}})
    FakeBackend.push({"text": "Ahí tienes una ayuda para las visitas."})
    say(pool_id(), "Vendo yo, pero me cuesta organizar las visitas", "k3")
    clock.advance(seconds=120)
    run_jobs()
    kits = [m for m in sent(OWNER) if "Para llevar tú las visitas" in m.get("text", "")]
    assert len(kits) == 1 and "Después de la visita" in kits[0]["text"]
    assert not [m for m in sent(OWNER) if "invented" in m.get("text", "")]


def test_the_pool_prompt_explains_the_documents_and_the_diagnostic_but_flow_a_has_no_such_tool():
    from app.llm import TOOLS, TOOLS_POOL
    from app.prompt import build_system_prompt
    assert "send_guide" in [t["name"] for t in TOOLS_POOL] and "send_guide" not in [t["name"] for t in TOOLS]
    with db.session_scope() as s:
        pool = managed.ensure_pool(s)
        lead = Lead(account_id=pool.id, phone="+34600999222", name="Ana")
        s.add(lead); s.flush()
        text = build_system_prompt(pool, lead, must_introduce=False)
    assert "send_guide" in text and "bottleneck" in text and "consultas" in text and "sin cifras ni promesas" in text


def test_every_funnel_step_is_counted_on_the_dashboard():
    from app.admin import FUNNEL
    for step in ("nudge_2_sent", "nudge_3_sent", "guide_sent", "chase_sent", "lead_qualified", "lead_sold"):
        assert step in FUNNEL


def test_the_first_answer_introduces_the_assistant_because_the_first_message_no_longer_does(clock):
    first_message(clock)
    FakeBackend.push({"text": "Genial. ¿Te interesaría una valoración sin compromiso?"})
    say(pool_id(), "Sí, sigo vendiendo", "i1")
    clock.advance(seconds=120)
    run_jobs()
    reply = [m for m in sent(OWNER) if m["type"] == "text"][0]["text"]
    assert "asistente" in reply.lower() and "Casa Directa" in reply  # G13: who writes, said once, in our first answer


def test_a_polite_no_gets_good_luck_and_the_viewings_kit_once_and_never_a_third_message(clock):
    lid = first_message(clock)
    before = len(sent(OWNER))
    say(pool_id(), "No gracias", "n1")
    out = sent(OWNER)[before:]
    assert len(out) == 2 and "mucho ánimo" in out[0]["text"] and "Para llevar tú las visitas" in out[1]["text"]  # one answer: good luck + the kit
    clock.advance(days=5)
    run_jobs()
    assert len(sent(OWNER)) == before + 2  # nothing else: no follow-ups, no chase, after a no
    say(pool_id(), "No gracias", "n2")  # a second no ends it: the owner is blocked and nothing more is sent
    assert len(sent(OWNER)) <= before + 3
    with db.session_scope() as s:
        lead = s.get(Lead, lid)
        assert lead.do_not_contact and lead.facts["_guides"] == ["kit"]
    say(pool_id(), "hola otra vez", "n3")
    clock.advance(seconds=120)
    run_jobs()
    assert len(sent(OWNER)) <= before + 3  # still nothing after the end
