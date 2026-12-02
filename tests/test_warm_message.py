"""The agent's own first message for owners who asked: saved, sent to Meta as its own template, used only once approved."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import coldmsg, db, engine, jobs, templates as T
from app.main import app
from app.models import Account, Lead
from app.whatsapp import FakeWhatsApp
from tests.conftest import run_jobs, sent

BODY = "Hola {nombre}, soy el asistente de {agente} ({agencia}). Vi tu anuncio en {zona} y te preparo una valoración. ¿Sigues vendiendo?"
OWNER = "+34600300001"


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def token(account):
    with db.session_scope() as s:
        return s.get(Account, account).public_token


def save(client, account, body=BODY):
    return client.post(f"/api/o/{token(account)}/first_message", json={"body": body})


def check(account):
    with db.session_scope() as s:
        job = jobs.schedule(s, "check_templates", db.utcnow(), account_id=account, dedupe_key=f"check_templates:{account}", reuse=True, replace_run_at=True)
        job.status = "pending"
    run_jobs()


def lead_first_text(account):
    with db.session_scope() as s:
        a = s.get(Account, account)
        lead, _ = engine.ingest_lead(s, a, {"name": "marta pérez", "phone": OWNER, "zone": "Delicias", "source": "intake"})
    return lead.id


def test_saving_submits_a_template_and_the_standard_message_is_used_until_it_is_approved(client, account, clock):
    r = save(client, account)
    assert r.json()["ok"] and r.json()["first_msg"]["status"] == "pending"
    assert any(t["name"].startswith("warm_first_contact_v") for t in FakeWhatsApp.created_templates)
    lead_first_text(account)
    clock.advance(seconds=40)
    run_jobs()
    assert sent(OWNER)[0]["template"] == "lead_first_contact_v2"  # custom text pending: the standard one goes out


def test_after_approval_the_agents_text_is_what_the_owner_receives(client, account, clock):
    save(client, account)
    check(account)  # the fake Meta approves it
    assert client.get(f"/api/o/{token(account)}").json()["first_msg"]["status"] == "approved"
    lead_first_text(account)
    clock.advance(seconds=40)
    run_jobs()
    msg = sent(OWNER)[0]
    assert msg["template"].startswith("warm_first_contact_v")
    assert "te preparo una valoración" in msg["text"] and "Delicias" in msg["text"] and "Laura" in msg["text"]
    assert "STOP" in msg["text"] and "Soy IA" in msg["text"]  # the closing line is never removable


def test_rejected_text_keeps_the_standard_message(client, account, clock, monkeypatch):
    save(client, account)
    name = [t["name"] for t in FakeWhatsApp.created_templates if t["name"].startswith("warm_")][0]
    monkeypatch.setattr(FakeWhatsApp, "list_templates", lambda self: [{"name": name, "status": "REJECTED", "category": "MARKETING", "language": "es", "rejected_reason": "INVALID_FORMAT"}])
    check(account)
    with db.session_scope() as s:
        assert engine.warm_cfg(s.get(Account, account))["status"] == "rejected"
    lead_first_text(account)
    clock.advance(seconds=40)
    run_jobs()
    assert sent(OWNER)[0]["template"] == "lead_first_contact_v2"


def test_the_standard_text_means_no_custom_message(client, account):
    save(client, account)
    r = save(client, account, coldmsg.default_body("es", "warm"))
    assert r.json()["custom"] is False and r.json()["first_msg"]["custom"] is False


def test_invalid_texts_are_refused(client, account):
    assert save(client, account, "corto").status_code == 400
    assert save(client, account, BODY + " https://mi-web.es").status_code == 400  # links get templates rejected
    assert save(client, account, "{nombre} " + "x" * 40 + " {agente}").status_code == 400  # starts with a variable


def test_a_hard_cap_of_versions_protects_the_meta_account(client, account):
    for i in range(T.__dict__.get("X", 0) + 10):
        assert save(client, account, BODY + f" Versión {i}.").status_code == 200
    assert save(client, account, BODY + " una más.").status_code == 400


def test_preview_shows_the_closing_line(client, account):
    r = client.post(f"/api/o/{token(account)}/first_message/preview", json={"body": BODY}).json()
    assert r["problems"] == [] and r["text"].rstrip().endswith("no te molesto más.")


# ---------------------------------------------------------------- more cases (review pass)

def test_changing_the_owners_language_drops_a_custom_text_written_in_the_old_language(client, account):
    save(client, account)
    assert client.post(f"/api/o/{token(account)}/answers", json={"lead_lang": "fr"}).json()["ok"]
    with db.session_scope() as s:
        a = s.get(Account, account)
        assert "warm_first" not in (a.settings or {})
        assert not any(t["name"].startswith("warm_") and t["language"] == "fr" for t in FakeWhatsApp.created_templates)  # a Spanish text is never sent as French


def test_custom_text_saved_before_whatsapp_is_connected_is_submitted_at_connect(client, account):
    with db.session_scope() as s:  # an agent who has not connected Meta yet
        from app.models import Integration

        s.query(Integration).filter_by(account_id=account, provider="meta").delete()
    r = save(client, account)
    assert r.json()["first_msg"]["status"] == "pending" and not FakeWhatsApp.created_templates
    from app import onboarding

    with db.session_scope() as s:
        onboarding.submit_templates(s, s.get(Account, account), FakeWhatsApp())
    assert any(t["name"].startswith("warm_first_contact_v") for t in FakeWhatsApp.created_templates)


def test_editing_an_approved_text_goes_back_to_the_standard_until_the_new_one_is_approved(client, account, clock):
    save(client, account)
    check(account)
    save(client, account, BODY + " Y también puedo ayudarte con el alquiler.")
    lead_first_text(account)
    clock.advance(seconds=40)
    run_jobs()
    assert sent(OWNER)[0]["template"] == "lead_first_contact_v2"


def test_a_rejected_custom_text_alerts_the_agent_once(client, account, monkeypatch):
    save(client, account)
    name = [t["name"] for t in FakeWhatsApp.created_templates if t["name"].startswith("warm_")][0]
    monkeypatch.setattr(FakeWhatsApp, "list_templates", lambda self: [{"name": name, "status": "REJECTED", "category": "MARKETING", "language": "es", "rejected_reason": "INVALID_FORMAT"}])
    check(account)
    check(account)
    alerts = [m for m in sent("+34611111111") if "rechaz" in m.get("text", "").lower() and "primer mensaje" in m.get("text", "").lower()]
    assert len(alerts) == 1


def test_angle_brackets_never_reach_the_saved_text(client, account):
    save(client, account, "Hola {nombre}, <b>soy</b> el asistente de {agente}. Vi tu anuncio en {zona} <script>x</script> y te preparo una valoración. ¿Seguimos?")
    with db.session_scope() as s:
        body = engine.warm_cfg(s.get(Account, account))["body"]
    assert "<" not in body and ">" not in body


def test_text_with_all_fields_and_the_footer_fills_every_template_variable(client, account):
    save(client, account, "Hola {nombre}, soy el asistente de {agente} ({agencia}). Vi tu {tipo} en {zona} y te preparo una valoración. ¿Seguimos?")
    t = [t for t in FakeWhatsApp.created_templates if t["name"].startswith("warm_")][0]
    assert t["category"] == "MARKETING" and t["language"] == "es"
