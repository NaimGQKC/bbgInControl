"""The cold first message no longer says "asistente virtual de {agente}" twice; agents whose approved text carries the old footer are upgraded on the
side (the old text keeps sending until Meta approves the new one). Fakes + frozen clock."""
from sqlalchemy import select

from app import coldmsg, db, jobs, onboarding, prospecting as P
from app.casafari import FakeCasafari, _l
from app.models import Account, Event
from app.whatsapp import FakeWhatsApp
from tests.conftest import run_jobs, sent
from tests.test_prospecting import ZGZ, configure, fake_casafari  # noqa: F401  (autouse)

PRIV = "https://example.eu/privacidad"


def test_the_footer_does_not_repeat_the_introduction_the_text_already_makes():
    body = coldmsg.default_body("es")
    new = coldmsg.render(body, "es", PRIV, coldmsg.SAMPLE["es"], "cold", 2)
    old = coldmsg.render(body, "es", PRIV, coldmsg.SAMPLE["es"])
    assert new.count("asistente virtual") == 1 and old.count("asistente virtual") == 2
    assert "responde BAJA" in new and "Soy una IA" in new and "http" not in new and "privacidad" not in new  # short, no link, no domain


def test_without_the_phrase_in_the_text_the_footer_still_discloses_the_assistant():  # G13
    text = coldmsg.render("Hola {nombre}, vimos tu {tipo} en {zona}.", "es", PRIV, coldmsg.SAMPLE["es"], "cold", 2)
    assert "asistente virtual de Laura" in text


def test_new_submissions_use_the_new_footer(account):
    configure(account)
    with db.session_scope() as s:
        sub = P.config_for(s.get(Account, account))["cold_submitted"]
        assert sub["footer_v"] == 2
    created = [t for t in FakeWhatsApp.created_templates if t["name"].startswith("cold_first_contact")]
    assert created


def _pull(account, phone, listing_id):
    FakeCasafari.listings = [_l(listing_id, "Idealista", "apartment", 150000 + listing_id, 80, phone, loc=ZGZ, first_seen="2026-09-29")]
    with db.session_scope() as s:
        r = P.run_for_account(s, s.get(Account, account))
        assert r["created"] == 1, (r["skipped"], r["since"])


def test_an_approved_template_with_the_old_footer_is_upgraded_without_a_pause(account, clock):
    configure(account)
    with db.session_scope() as s:  # make it look like the template approved before this change
        a = s.get(Account, account)
        cfg = dict(a.settings["prospecting"])
        cfg["cold_submitted"] = {k: v for k, v in cfg["cold_submitted"].items() if k != "footer_v"}
        a.settings = {**a.settings, "prospecting": cfg}
    with db.session_scope() as s:
        onboarding.job_cold_footer_upgrade(s, None)
    with db.session_scope() as s:
        cfg = P.config_for(s.get(Account, account))
        assert cfg["cold_template_status"] == "approved" and cfg["cold_version"] == 1 and cfg["cold_next"]["version"] == 2  # still sending v1
    assert FakeWhatsApp.created_templates[-1]["name"] == "cold_first_contact_v2"
    _pull(account, "+34600555001", 801)  # while v2 waits, owners still get the approved v1 (old footer): no pause
    clock.advance(seconds=31)
    run_jobs()
    first = sent("+34600555001")
    assert len(first) == 1 and first[0]["template"] == "cold_first_contact_v1" and first[0]["text"].count("asistente virtual") == 2
    # Meta approves the new text at the next check
    with db.session_scope() as s:
        job = jobs.schedule(s, "check_templates", db.utcnow(), account_id=account, dedupe_key=f"check_templates:{account}", reuse=True, replace_run_at=True)
        job.status = "pending"
    run_jobs()
    with db.session_scope() as s:
        cfg = P.config_for(s.get(Account, account))
        assert cfg["cold_version"] == 2 and cfg["cold_submitted"]["footer_v"] == 2 and not cfg.get("cold_next") and cfg["cold_template_status"] == "approved"
        assert s.execute(select(Event).where(Event.name == "cold_template_promoted", Event.account_id == account)).first()
    _pull(account, "+34600555002", 802)
    clock.advance(seconds=200)
    run_jobs()
    second = sent("+34600555002")
    assert len(second) == 1 and second[0]["template"] == "cold_first_contact_v2" and second[0]["text"].count("asistente virtual") == 1


# ---------------------------------------------------------------- review findings: the upgrade must never hurt a working or pending template

def _old_footer(account, status="approved", body=None):
    with db.session_scope() as s:
        a = s.get(Account, account)
        cfg = dict(a.settings["prospecting"])
        cfg["cold_submitted"] = {k: v for k, v in cfg["cold_submitted"].items() if k != "footer_v"}
        if body:
            cfg["cold_body"] = cfg["cold_submitted"]["body"] = body
        cfg["cold_template_status"] = status
        a.settings = {**a.settings, "prospecting": cfg}


def _cfg(account):
    with db.session_scope() as s:
        return P.config_for(s.get(Account, account))


def test_a_pending_template_with_the_old_footer_is_never_touched(account):
    configure(account)
    _old_footer(account, status="pending")
    before = len(FakeWhatsApp.created_templates)
    with db.session_scope() as s:
        assert onboarding.submit_cold_template(s, s.get(Account, account))["status"] == "unchanged"
    assert len(FakeWhatsApp.created_templates) == before and "footer_v" not in _cfg(account)["cold_submitted"]


def test_a_text_without_the_introduction_phrase_is_upgraded_too_to_drop_the_link(account):
    configure(account)
    _old_footer(account, body="Hola {nombre}, vimos tu {tipo} en {zona}. ¿Sigues vendiendo?")  # the footer carries the introduction either way
    with db.session_scope() as s:
        onboarding.job_cold_footer_upgrade(s, None)
    cfg = _cfg(account)
    assert cfg["cold_next"]["version"] == 2 and cfg["cold_template_status"] == "approved" and cfg["cold_version"] == 1  # v1 keeps sending until Meta approves v2
    assert coldmsg.footer("es", PRIV, "cold", 2, "Hola {nombre}.").startswith("Te escribe el asistente virtual de {agente}.")


def test_a_rejected_upgrade_is_not_resubmitted_every_day_and_the_old_text_keeps_working(account, monkeypatch):
    configure(account)
    _old_footer(account)
    with db.session_scope() as s:
        onboarding.job_cold_footer_upgrade(s, None)
    assert _cfg(account)["cold_next"]["version"] == 2
    monkeypatch.setattr(FakeWhatsApp, "list_templates", lambda self: [{"name": "cold_first_contact_v1", "status": "APPROVED", "language": "es"},
                                                                       {"name": "cold_first_contact_v2", "status": "REJECTED", "language": "es", "rejected_reason": "TAG_CONTENT_MISMATCH"}])
    with db.session_scope() as s:
        job = jobs.schedule(s, "check_templates", db.utcnow(), account_id=account, dedupe_key=f"check_templates:{account}", reuse=True, replace_run_at=True)
        job.status = "pending"
    run_jobs()
    cfg = _cfg(account)
    assert not cfg.get("cold_next") and cfg["cold_upgrade_rejected"] and cfg["cold_template_status"] == "approved" and cfg["cold_version"] == 1
    n = len(FakeWhatsApp.created_templates)
    with db.session_scope() as s:
        onboarding.job_cold_footer_upgrade(s, None)
    assert len(FakeWhatsApp.created_templates) == n  # not again


def test_editing_the_text_while_an_upgrade_waits_does_not_reuse_its_version_number(account):
    configure(account)
    _old_footer(account)
    with db.session_scope() as s:
        onboarding.job_cold_footer_upgrade(s, None)
    assert _cfg(account)["cold_next"]["version"] == 2
    with db.session_scope() as s:
        res = P.apply_setup(s, s.get(Account, account), locations=[{"id": ZGZ, "name": "Zaragoza"}], cold_body="Hola {nombre}, soy el asistente virtual de {agente}. ¿Vendes tu {tipo} en {zona}?", acknowledged=True)
        assert res["ok"]
    cfg = _cfg(account)
    assert cfg["cold_version"] == 3 and not cfg.get("cold_next") and FakeWhatsApp.created_templates[-1]["name"] == "cold_first_contact_v3"


def test_a_stuck_upgrade_keeps_being_checked(account):
    configure(account)
    _old_footer(account)
    with db.session_scope() as s:
        onboarding.job_cold_footer_upgrade(s, None)
        s.execute(__import__("sqlalchemy").delete(jobs.Job).where(jobs.Job.type == "check_templates"))
    with db.session_scope() as s:
        onboarding.job_cold_footer_upgrade(s, None)  # the daily run notices a waiting upgrade and re-arms the check
        assert s.execute(select(jobs.Job).where(jobs.Job.type == "check_templates", jobs.Job.account_id == account, jobs.Job.status == "pending")).first()
