"""Silent failures reach the operator: a Meta connection we lost (linked by itself when it is certain whose it is), an agent stuck at
the WhatsApp step, a daily prospecting pull that never ran. Fake Meta/WhatsApp, frozen clock."""
from datetime import timedelta

from sqlalchemy import select

from app import db, engine, onboarding
from app.config import get_settings
from app.models import Account, Event, Integration, Job, WebhookEvent
from tests.conftest import sent
from tests.test_prospecting import configure, fake_casafari  # noqa: F401  (autouse fixture)

OPS = "+34699000111"


def watchdog(clock, minutes=5):
    clock.advance(minutes=minutes)
    with db.session_scope() as s:
        engine.job_watchdog(s, Job(type="watchdog", run_at=db.utcnow()))


def ops_texts():
    return [m["text"] for m in sent(OPS)]


def ops_on(monkeypatch):
    monkeypatch.setenv("OPS_WHATSAPP", "699 000 111")
    get_settings.cache_clear()


def connecting_agent(name="Nadia", minutes_ago=10, **kw):
    """An agent who finished Google and is at the WhatsApp step with nothing from Meta recorded."""
    with db.session_scope() as s:
        a = Account(agent_name=name, agency="Remax", city="Zaragoza", zones="Centro", personal_whatsapp=kw.get("phone", ""), status="onboarding", onboarding_step="whatsapp")
        s.add(a)
        s.flush()
        s.add(Event(name="google_connected", account_id=a.id, data={}, at=db.utcnow() - timedelta(minutes=minutes_ago)))
        return a.id


def webhook_from(waba, n=1):
    with db.session_scope() as s:
        for i in range(n):
            s.add(WebhookEvent(provider="meta", external_id=f"{waba}-{i}-{db.utcnow().timestamp()}", payload={"entry": [{"id": waba, "changes": [{"field": "history", "value": {}}]}]},
                               received_at=db.utcnow(), processed_at=db.utcnow()))


def meta_of(account_id):
    with db.session_scope() as s:
        row = s.execute(select(Integration).where(Integration.account_id == account_id, Integration.provider == "meta")).scalar_one_or_none()
        return (row.external or {}).get("waba_id") if row else None


def test_a_connection_meta_has_but_we_lost_is_linked_to_the_only_agent_connecting(clock, account, monkeypatch):
    ops_on(monkeypatch)
    nadia = connecting_agent("Nadia")
    webhook_from("777")
    watchdog(clock)
    assert meta_of(nadia) == "777"
    with db.session_scope() as s:
        assert s.execute(select(Event).where(Event.name == "meta_autolinked", Event.account_id == nadia)).first()
    assert any("vinculada sola" in t for t in ops_texts())  # the operator is told it happened
    n = len(ops_texts())
    watchdog(clock)
    assert len(ops_texts()) == n  # nothing new: no repeats


def test_with_two_agents_connecting_nothing_is_guessed_and_the_operator_is_told_once(clock, account, monkeypatch):
    ops_on(monkeypatch)
    a, b = connecting_agent("Nadia"), connecting_agent("Laura")
    webhook_from("777")
    for _ in range(3):
        watchdog(clock)
    assert meta_of(a) is None and meta_of(b) is None
    alerts = [t for t in ops_texts() if "meta_connection_not_linked" in t]
    assert len(alerts) == 1 and "777" in alerts[0] and "meta_scan" in alerts[0]


def test_the_agents_own_number_picks_between_two_candidates(clock, account, monkeypatch):
    ops_on(monkeypatch)
    from app import health
    monkeypatch.setattr(health, "_phones", lambda waba: [{"id": "pn9", "display_phone_number": "+34 649 60 54 04"}])
    a, b = connecting_agent("Nadia", phone="+34649605404"), connecting_agent("Laura", phone="+34600000000")
    webhook_from("777")
    watchdog(clock)
    assert meta_of(a) == "777" and meta_of(b) is None


def test_a_connection_sparrow_cannot_see_says_what_to_do(clock, account, monkeypatch):
    ops_on(monkeypatch)
    from app import health
    from app.whatsapp import WhatsAppError

    def refuse(waba):
        raise WhatsAppError("(#200) no permission", 200)

    monkeypatch.setattr(health, "_phones", refuse)
    connecting_agent("Nadia")
    webhook_from("777")
    watchdog(clock)
    assert any("asigna sparrow-server" in t for t in ops_texts())


def test_our_own_and_already_linked_accounts_never_count_as_lost(clock, account, monkeypatch):
    ops_on(monkeypatch)
    connecting_agent("Nadia")
    webhook_from("w1", 3)  # the fixture's linked account
    monkeypatch.setenv("SPARROW_WABA_ID", "999")
    get_settings.cache_clear()
    webhook_from("999")
    watchdog(clock)
    assert ops_texts() == []


def test_an_agent_stuck_at_the_whatsapp_step_is_reported_once(clock, account, monkeypatch):
    ops_on(monkeypatch)
    connecting_agent("Nadia", minutes_ago=50)
    connecting_agent("Recién llegada", minutes_ago=5)  # not yet: still doing it
    watchdog(clock, 0)
    alerts = [t for t in ops_texts() if "agent_stuck_at_whatsapp" in t]
    assert len(alerts) == 1 and "1 agente" in alerts[0]
    for _ in range(3):
        watchdog(clock)
    assert len([t for t in ops_texts() if "agent_stuck_at_whatsapp" in t]) == 1


def test_a_missing_daily_prospecting_pull_is_reported(clock, account, monkeypatch):
    ops_on(monkeypatch)
    monkeypatch.setenv("PROSPECTING_ENABLED", "true")
    get_settings.cache_clear()
    configure(account)
    clock.set(__import__("datetime").datetime(2026, 9, 30, 10, 30))  # 12:30 Madrid, two hours after the 09:00 run hour... 
    watchdog(clock, 0)
    assert any("prospecting_not_run" in t for t in ops_texts())


def test_a_prospecting_pull_that_ran_is_fine(clock, account, monkeypatch):
    ops_on(monkeypatch)
    monkeypatch.setenv("PROSPECTING_ENABLED", "true")
    get_settings.cache_clear()
    configure(account)
    clock.set(__import__("datetime").datetime(2026, 9, 30, 10, 30))
    with db.session_scope() as s:
        s.add(Event(name="prospect_run", account_id=account, data={"tokens": 10}, at=db.utcnow() - timedelta(hours=1)))
    watchdog(clock, 0)
    assert not any("prospecting_not_run" in t for t in ops_texts())
