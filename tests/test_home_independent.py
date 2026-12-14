"""The chat is the first page; an independent agent never shows the word "Independiente" next to their name."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import db, engine, lang as L, onboarding, web
from app.config import get_settings
from app.main import app
from app.models import Account


@pytest.fixture(autouse=True)
def flow_a_home(monkeypatch):
    """These tests are about the chat (flow A): the code default is the short sign-up (flow B), so the home page is switched back here."""
    monkeypatch.setenv("DEFAULT_FLOW", "a")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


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


# ---------------------------------------------------------------- more cases (review pass)

@pytest.mark.parametrize("word", ["Independiente", "independiente ", "INDEPENDIENTE.", "autónomo", "Autónoma", "freelance", "por mi cuenta", "Ninguna", "-", "Indépendant", "Independent"])
def test_every_way_of_saying_independent(word):
    assert onboarding.is_independent_word(word)


@pytest.mark.parametrize("name", ["Independiente Real Estate", "RE/MAX Independencia", "Century 21 Autónomos Madrid", "Inmobiliaria Sol"])
def test_a_real_agency_with_a_similar_word_is_kept(name):
    assert not onboarding.is_independent_word(name)


def test_switching_from_independent_to_an_agency_and_back():
    web._auto_starts.clear()
    with TestClient(app) as c:
        tok = c.get("/", follow_redirects=False).headers["location"].split("/o/")[1].split("?")[0]
        c.post(f"/api/o/{tok}/answers", json={"agent_name": "Naim García", "agency": "Independiente", "zones": "Delicias"})
        r = c.post(f"/api/o/{tok}/answers", json={"agency": "RE/MAX Sol"}).json()
        assert r["independent"] is False and r["answers"]["agency"] == "RE/MAX Sol"
        r = c.post(f"/api/o/{tok}/answers", json={"agency": "autónomo"}).json()
        assert r["independent"] is True and r["answers"]["agency"] == "Independiente"
    with db.session_scope() as s:
        assert s.execute(select(Account)).scalars().one().agency == ""


def test_independent_label_follows_the_screen_language():
    web._auto_starts.clear()
    with TestClient(app) as c:
        tok = c.get("/?lang=fr", follow_redirects=False).headers["location"].split("/o/")[1].split("?")[0]
        r = c.post(f"/api/o/{tok}/answers", json={"agent_name": "Laura Martin", "agency": "indépendant", "zones": "Lyon 3e"}).json()
        assert r["answers"]["agency"] == "Indépendant"
    with db.session_scope() as s:
        a = s.execute(select(Account)).scalars().one()
        assert engine.first_contact_values(a, "Marie", "Lyon 3e")[2] == "agent immobilier"


def test_a_cookie_for_a_deleted_account_starts_a_new_one():
    web._auto_starts.clear()
    with TestClient(app) as c:
        c.cookies.set("sp_onb", "does-not-exist")
        r = c.get("/", follow_redirects=False)
        assert r.status_code == 303 and "does-not-exist" not in r.headers["location"]
    assert len(accounts()) == 1


def test_the_hourly_limit_is_per_address_not_global():
    web._auto_starts.clear()
    for i in range(web.AUTO_STARTS_PER_HOUR + 2):
        with TestClient(app) as c:
            c.get("/", headers={"x-forwarded-for": "10.0.0.1"}, follow_redirects=False)
    assert len(accounts()) == web.AUTO_STARTS_PER_HOUR
    with TestClient(app) as c:
        assert c.get("/", headers={"x-forwarded-for": "10.0.0.2"}, follow_redirects=False).status_code == 303
    assert len(accounts()) == web.AUTO_STARTS_PER_HOUR + 1


def test_home_keeps_the_language_choice():
    web._auto_starts.clear()
    with TestClient(app) as c:
        r = c.get("/?lang=en", follow_redirects=False)
        assert r.headers["location"].endswith("?lang=en")
    with db.session_scope() as s:
        assert s.execute(select(Account)).scalars().one().settings["lang"] == "en"
