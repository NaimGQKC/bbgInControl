"""The chat is the first page; an independent agent never shows the word "Independiente" next to their name."""
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import db, engine, lang as L, onboarding, web
from app.main import app
from app.models import Account


def accounts():
    with db.session_scope() as s:
        return s.execute(select(Account)).scalars().all()


def test_home_starts_the_chat_and_reuses_it_on_reload():
    web._auto_starts.clear()
    with TestClient(app) as c:
        r = c.get("/", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"].startswith("/o/") and "sp_onb=" in r.headers["set-cookie"]
        first = r.headers["location"]
        assert c.get("/", follow_redirects=False).headers["location"] == first  # same browser: same onboarding, no second account
    assert len(accounts()) == 1


def test_home_keeps_the_static_page_for_crawlers_and_link_previews():
    web._auto_starts.clear()
    with TestClient(app) as c:
        r = c.get("/", headers={"user-agent": "Mozilla/5.0 (compatible; Googlebot/2.1)"}, follow_redirects=False)
        assert r.status_code == 200 and "Sparrow AI" in r.text
    assert accounts() == []


def test_home_does_not_start_unlimited_accounts_from_one_address():
    web._auto_starts.clear()
    for _ in range(web.AUTO_STARTS_PER_HOUR + 3):
        with TestClient(app) as c:  # a fresh browser each time (no cookie)
            c.get("/", follow_redirects=False)
    assert len(accounts()) == web.AUTO_STARTS_PER_HOUR


def test_independent_agent_shows_no_agency_and_still_completes_the_questions():
    web._auto_starts.clear()
    with TestClient(app) as c:
        tok = c.get("/", follow_redirects=False).headers["location"].split("/o/")[1].split("?")[0]
        r = c.post(f"/api/o/{tok}/answers", json={"agent_name": "Naim García", "agency": "Independiente", "zones": "Delicias"}).json()
        assert r["ok"] and r["independent"] is True
    with db.session_scope() as s:
        a = s.execute(select(Account)).scalars().one()
        assert a.agency == ""  # the word is never stored as an agency
        assert onboarding.answers_complete(a)
        vals = engine.first_contact_values(a, "Marta", "Delicias")
        assert vals[2] == "agente inmobiliario" and "ndependiente" not in " ".join(vals)
        assert L.agency_label(a) == "agente inmobiliario"


def test_a_real_agency_still_counts():
    web._auto_starts.clear()
    with TestClient(app) as c:
        tok = c.get("/", follow_redirects=False).headers["location"].split("/o/")[1].split("?")[0]
        r = c.post(f"/api/o/{tok}/answers", json={"agent_name": "Naim García", "agency": "RE/MAX Sol", "zones": "Delicias"}).json()
        assert r["independent"] is False and r["answers"]["agency"] == "RE/MAX Sol"
