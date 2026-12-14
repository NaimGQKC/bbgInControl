"""W6 (PRD 14 Dec): retention and indexes, the admin notices list, nothing sensitive committed. Fakes + frozen clock."""
import subprocess
from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app import db, engine
from app.config import get_settings
from app.main import app
from app.models import Event, Job, WebhookEvent
from tests.conftest import run_jobs

AUTH = ("admin", "pw")


def test_retention_deletes_old_webhooks_and_finished_jobs_but_keeps_pending_jobs_and_the_billing_events(clock):
    old, new = db.utcnow() - timedelta(days=40), db.utcnow() - timedelta(days=2)
    with db.session_scope() as s:
        s.add_all([WebhookEvent(provider="meta", external_id="old", payload={}, received_at=old), WebhookEvent(provider="meta", external_id="new", payload={}, received_at=new)])
        s.add_all([Job(type="x", run_at=old, status="done", created_at=old), Job(type="x", run_at=old, status="pending", created_at=old),
                   Job(type="x", run_at=new, status="done", created_at=new)])
        s.add_all([Event(name="webhook_history", data={}, at=old), Event(name="webhook_history", data={}, at=new), Event(name="lead_sold", data={"price": 100}, at=old)])
    with db.session_scope() as s:
        engine.job_retention(s, Job(type="retention", run_at=db.utcnow()))
    with db.session_scope() as s:
        assert [w.external_id for w in s.execute(select(WebhookEvent)).scalars()] == ["new"]
        assert sorted(j.status for j in s.execute(select(Job).where(Job.type == "x")).scalars()) == ["done", "pending"]
        names = sorted(e.name for e in s.execute(select(Event).where(Event.name.in_(("webhook_history", "lead_sold")))).scalars())
        assert names == ["lead_sold", "webhook_history"]  # the old webhook_history went, the new one and the sale stay


def test_the_indexes_exist_and_creating_them_twice_is_harmless():
    db.ensure_indexes()
    db.ensure_indexes()
    with db.session_scope() as s:
        have = {r[0] for r in s.execute(text("SELECT name FROM sqlite_master WHERE type='index'")).all()}
    assert {"ix_webhook_events_received_at", "ix_webhook_events_processed_received", "ix_jobs_status_run_at", "ix_events_name_at"} <= have


def test_the_admin_hides_the_webhook_history_flood_and_says_how_many(monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", "pw")
    get_settings.cache_clear()
    with db.session_scope() as s:
        s.add_all([Event(name="webhook_history", account_id=19, data={"phone_number_id": "1"}) for _ in range(30)] + [Event(name="webhook_calidad", data={})])
    with TestClient(app) as c:
        html = c.get("/admin", auth=AUTH).text
    assert html.count("webhook_history") == 1 and "Más 30 avisos de historial" in html and "webhook_calidad" in html


def test_no_database_files_are_tracked_and_the_legal_details_are_not_in_the_code():
    tracked = subprocess.run(["git", "ls-files"], capture_output=True, text=True, cwd=".").stdout.split()
    assert not [f for f in tracked if f.endswith(("-journal", ".db", ".db-wal", ".db-shm"))]
    cfg = open("app/config.py").read()
    assert 'legal_entity: str = ""' in cfg and 'legal_nif: str = ""' in cfg and 'legal_address: str = ""' in cfg


def test_the_watchdog_tells_the_operator_when_the_legal_identification_is_not_set(monkeypatch):
    from app import health
    monkeypatch.delenv("LEGAL_ENTITY", raising=False)
    monkeypatch.setenv("BASE_URL", "https://app.example.test")
    get_settings.cache_clear()
    with db.session_scope() as s:
        assert "legal_identity_missing" in health.extra_problems(s, db.utcnow())
    monkeypatch.setenv("LEGAL_ENTITY", "X Ltd")
    monkeypatch.setenv("LEGAL_NIF", "B123")
    monkeypatch.setenv("LEGAL_ADDRESS", "Calle 1")
    get_settings.cache_clear()
    with db.session_scope() as s:
        assert "legal_identity_missing" not in health.extra_problems(s, db.utcnow())
