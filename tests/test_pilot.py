"""W5 (PRD 14 Dec): the random national pilot. Seeded random sample across strata, hard caps and stop rules, arm and kill switches, the leads nobody wanted,
the 48 h notice, the funnel without test leads. Fakes + frozen clock: nothing here can message a real person."""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import db, engine, managed, pilot, prospecting as P
from app.casafari import FakeCasafari, _l
from app.config import get_settings
from app.llm import FakeBackend
from app.main import app
from app.models import Account, Event, Job, Lead
from tests.conftest import run_jobs, sent
from tests.test_managed import AUTH, buyer, say  # noqa: F401
from tests.test_managed import env  # noqa: F401  (autouse: managed mode, brand, admin password)
from tests.test_prospecting import fake_casafari  # noqa: F401  (autouse: fake CASAFARI)

START = "2026-09-29"  # the frozen clock's day


def pool():
    with db.session_scope() as s:
        return managed.ensure_pool(s).id


def fake_places(monkeypatch):
    """Every catalogue place resolves to a stable fake CASAFARI id, so a dry run can spread across the country."""
    ids = {}

    def resolve(s, name, province, stratum):
        ids.setdefault((name, province), 900000 + len(ids))
        return {"id": ids[(name, province)], "name": name}

    monkeypatch.setattr(pilot, "resolve_place", resolve)
    return ids


def drawn(seed=7, **kw):
    with db.session_scope() as s:
        p = managed.ensure_pool(s)
        pilot.draw(s, p, seed=seed, start=START, days=kw.get("days", 15), daily_cap=kw.get("daily_cap", 50), spend_cap=kw.get("spend_cap", 250), places_per_day=6)
        if kw.get("checked", True):
            pilot.save(p, last_check={"at": "t", "found": 18, "total": 18, "missing": []})  # the "Probar zonas" step (tested on its own below)
        return p.id


def listings_for(ids, per_place=12):
    rows, n = [], 0
    for (name, prov), pid in ids.items():
        for k in range(per_place):
            n += 1
            rows.append(_l(n, "Idealista", "apartment", 150000 + n, 80, f"+346{n:08d}"[:12], f"Owner {n}", loc=pid, first_seen=START))
    FakeCasafari.listings = rows


# ---------------------------------------------------------------- the sample

def test_the_same_seed_gives_the_same_sample_and_a_different_seed_a_different_one():
    a, b, c = drawn(7), None, None
    with db.session_scope() as s:
        p = s.get(Account, a)
        first = {k: list(v) for k, v in p.settings["pilot"]["order"].items()}
        day0 = pilot.planned_places(p)
    drawn(7)
    with db.session_scope() as s:
        assert {k: list(v) for k, v in s.get(Account, a).settings["pilot"]["order"].items()} == first
    drawn(8)
    with db.session_scope() as s:
        assert {k: list(v) for k, v in s.get(Account, a).settings["pilot"]["order"].items()} != first
        ev = s.execute(select(Event).where(Event.name == "pilot_sample_drawn")).scalars().all()
        assert [e.data["seed"] for e in ev] == [7, 7, 8] and "places" in ev[0].data  # logged: reproducible
    assert len(day0) == 6


def test_every_day_mixes_capitals_medium_towns_and_small_towns():
    pid = drawn(11)
    with db.session_scope() as s:
        p = s.get(Account, pid)
        from datetime import date
        for d in range(15):
            plan = pilot.planned_places(p, date(2026, 9, 29) + timedelta(days=d))
            kinds = [k for _, _, k in plan]
            assert kinds.count("capital") == 1 and kinds.count("medium") == 2 and kinds.count("small") == 3
        small_provinces = {prov for d in range(15) for _, prov, k in pilot.planned_places(p, date(2026, 9, 29) + timedelta(days=d)) if k == "small"}
    assert len(small_provinces) >= 10  # villages from many provinces, not only the capitals


# ---------------------------------------------------------------- arm and kill

def test_arming_needs_a_drawn_sample_a_ready_number_and_an_approved_template(monkeypatch):
    with db.session_scope() as s:
        p = managed.ensure_pool(s)
        ok, why = pilot.arm(s, p)
        assert not ok and "sortear" in why
    drawn()
    monkeypatch.setenv("MANAGED_ENABLED", "false")
    get_settings.cache_clear()
    with db.session_scope() as s:
        ok, why = pilot.arm(s, s.get(Account, pool()))
        assert not ok and "MANAGED" in why
    monkeypatch.setenv("MANAGED_ENABLED", "true")
    get_settings.cache_clear()
    monkeypatch.setattr(managed, "template_ready", lambda name: False)
    with db.session_scope() as s:
        ok, why = pilot.arm(s, s.get(Account, pool()))
        assert not ok and "aprobado" in why
    with db.session_scope() as s:
        assert not pilot.is_active(s.get(Account, pool()))  # nothing is armed by a refusal


def test_nothing_is_searched_until_the_shared_number_works_and_meta_approved_the_template(monkeypatch):
    buyer()
    with db.session_scope() as s:
        p = managed.ensure_pool(s)
        managed.sync_pool_locations(s)
        assert P.why_not(p, P.config_for(p)) is None
    monkeypatch.setattr(managed, "template_ready", lambda name: False)
    with db.session_scope() as s:
        p = s.get(Account, pool())
        assert P.why_not(p, P.config_for(p)) == "template_pending"
    monkeypatch.setenv("MANAGED_ENABLED", "false")
    get_settings.cache_clear()
    with db.session_scope() as s:
        assert P.why_not(s.get(Account, pool()), P.config_for(s.get(Account, pool()))) == "managed_not_ready"


def test_the_kill_switch_stops_searching_cancels_queued_first_messages_and_alerts(clock, monkeypatch):
    ids = fake_places(monkeypatch)
    drawn()
    with db.session_scope() as s:
        assert pilot.arm(s, s.get(Account, pool()))[0]
    with db.session_scope() as s:
        planned = pilot.todays_locations(s, s.get(Account, pool()))
    FakeCasafari.listings = []
    listings_for({(l["name"], l["province"]): l["id"] for l in planned})
    with db.session_scope() as s:
        managed.sync_pool_locations(s)
        r = P.run_for_account(s, s.get(Account, pool()))
    assert r["created"] > 0
    with db.session_scope() as s:
        queued = s.execute(select(Job).where(Job.type == "first_contact", Job.status == "pending")).scalars().all()
        assert queued
        pilot.kill(s, s.get(Account, pool()))
    with db.session_scope() as s:
        assert not s.execute(select(Job).where(Job.type == "first_contact", Job.status == "pending")).scalars().all()
        assert s.execute(select(Event).where(Event.name == "pilot_stopped")).scalars().one().data["reason"] == "kill_switch"
        p = s.get(Account, pool())
        assert not pilot.is_active(p) and P.why_not(p, P.config_for(p)) == "disabled"
    clock.advance(hours=3)
    run_jobs()
    assert not [m for m in sent() if m.get("template") == "cold_managed_v1"]  # not a single first message after the kill


# ---------------------------------------------------------------- the dry run: spread, daily cap, spend cap

def test_a_three_day_dry_run_spreads_across_provinces_respects_50_a_day_and_stops_at_the_spend_cap(clock, monkeypatch):
    ids = fake_places(monkeypatch)
    drawn(seed=3, days=3, spend_cap=30, daily_cap=50)
    with db.session_scope() as s:
        assert pilot.arm(s, s.get(Account, pool()))[0]
    per_day, stopped = [], None
    for day in range(3):
        with db.session_scope() as s:
            planned = pilot.todays_locations(s, s.get(Account, pool()))
        listings_for({**{(l["name"], l["province"]): l["id"] for l in planned}}, per_place=20)  # 6 places x 20 = 120 found a day: the cap decides
        with db.session_scope() as s:
            managed.sync_pool_locations(s)
            r = P.run_for_account(s, s.get(Account, pool()))
        per_day.append(r["created"])
        clock.advance(hours=4)
        run_jobs()
        with db.session_scope() as s:
            stopped = pilot.enforce(s, s.get(Account, pool())) or stopped
        clock.advance(days=1, hours=-4)
        if stopped:
            break
    assert per_day[0] <= 50 and all(n <= 50 for n in per_day)
    with db.session_scope() as s:
        st = pilot.stats(s, s.get(Account, pool()))
        provinces = {a for a in st["areas"]}
        assert len(provinces) >= 4 and {v["stratum"] for v in st["areas"].values()} >= {"capital", "medium", "small"}
        assert st["spend"] == round(st["templates_sent"] * 0.0585 + st["found"] * 0.20, 2)
    assert stopped == "spend_cap"  # 30 EUR is reached long before day 3 at 0.20 per lead found
    with db.session_scope() as s:
        assert not pilot.is_active(s.get(Account, pool()))


def test_the_pilot_stops_on_day_16(clock, monkeypatch):
    fake_places(monkeypatch)
    drawn(days=2)
    with db.session_scope() as s:
        assert pilot.arm(s, s.get(Account, pool()))[0]
    clock.advance(days=1)
    with db.session_scope() as s:
        assert pilot.enforce(s, s.get(Account, pool())) is None
    clock.advance(days=2)
    with db.session_scope() as s:
        assert pilot.enforce(s, s.get(Account, pool())) == "day_limit"


def test_more_than_5_percent_opt_outs_among_the_last_contacted_stops_it(clock, monkeypatch):
    fake_places(monkeypatch)
    drawn()
    with db.session_scope() as s:
        assert pilot.arm(s, s.get(Account, pool()))[0]
        p = s.get(Account, pool())
        for i in range(24):
            lead = Lead(account_id=p.id, phone=f"+3460000{i:04d}", name="x", lead_type="seller", source="casafari", status="contacted", do_not_contact=(i < 2))
            s.add(lead)
            s.flush()
            s.add(Event(name="first_message_sent", account_id=p.id, lead_id=lead.id, data={}))
    with db.session_scope() as s:
        assert pilot.rolling_optout(s, s.get(Account, pool())) == (2, 24)  # 8.3 % > 5 %
        assert pilot.enforce(s, s.get(Account, pool())) == "opt_outs"


def test_five_percent_or_less_or_too_few_contacts_does_not_stop_it(clock, monkeypatch):
    fake_places(monkeypatch)
    drawn()
    with db.session_scope() as s:
        assert pilot.arm(s, s.get(Account, pool()))[0]
        p = s.get(Account, pool())
        for i in range(10):  # 1 of 10 opted out is 10 %, but ten contacts are too few to judge
            lead = Lead(account_id=p.id, phone=f"+3460001{i:04d}", name="x", lead_type="seller", source="casafari", status="contacted", do_not_contact=(i < 1))
            s.add(lead)
            s.flush()
            s.add(Event(name="first_message_sent", account_id=p.id, lead_id=lead.id, data={}))
    with db.session_scope() as s:
        assert pilot.enforce(s, s.get(Account, pool())) is None


# ---------------------------------------------------------------- owners nobody wanted

def no_buyer_lead(clock):
    """A national owner who says yes in a zone no agent covers."""
    fake = fake_places
    with db.session_scope() as s:
        p = managed.ensure_pool(s)
        lead, _ = engine.ingest_lead(s, p, {"name": "Rosa Secreta", "phone": "+34600123987", "lead_type": "seller", "source": "casafari", "zone": "Tarazona", "price": 180000,
                                            "property_type": "piso"})
        lead.facts = {"_source": {"provider": "casafari", "place_id": 999001, "area": "Zaragoza", "stratum": "small"}}
        lid = lead.id
    clock.advance(seconds=31)
    run_jobs()
    FakeBackend.push({"tool": "submit_lead", "input": {"availability": "mañanas"}})
    FakeBackend.push({"text": ""})  # the model says nothing: our fixed words go out
    say(pool(), "Sí, me interesa, por las mañanas", "nb1", phone="+34600123987")
    clock.advance(seconds=120)
    run_jobs()
    return lid


def test_an_owner_who_says_yes_where_no_agent_works_waits_in_the_no_buyer_list_with_no_personal_data(clock):
    lid = no_buyer_lead(clock)
    with db.session_scope() as s:
        assert s.get(Lead, lid).status == "no_buyer"
    with TestClient(app) as c:
        page = c.get("/admin/nobuyer", auth=AUTH).text
        csv = c.get("/admin/nobuyer.csv", auth=AUTH)
    assert "Tarazona" in page and "180.000" in page or "180000" in page
    assert "Rosa" not in page and "600123987" not in page and "Secreta" not in page
    assert "Rosa" not in csv.text and "600123987" not in csv.text and csv.headers["content-type"].startswith("text/csv")
    line = csv.text.strip().splitlines()[1].split(",")
    assert line[1] == "Tarazona" and line[5] == "310" and line[6] == "250"  # 0.17% of 180.000 = 306 -> 310; 20% off = 248 -> 250
    assert "Un propietario quiere vender en Tarazona" in page and "un 20 % menos: 250 €" in page and "/alta" in page


def test_the_owner_hears_24_to_48_hours_and_after_48_hours_without_an_agent_gets_one_polite_message_and_you_are_told(clock):
    lid = no_buyer_lead(clock)
    owner_texts = [m["text"] for m in sent("+34600123987") if m["type"] == "text"]
    assert any("24 a 48 horas" in t for t in owner_texts)
    clock.advance(hours=49)
    run_jobs()
    waiting = [m for m in sent("+34600123987") if m.get("template") == "managed_waiting_v1"]
    assert len(waiting) == 1 and "seguimos buscando un agente" in waiting[0]["text"] and "BAJA" in waiting[0]["text"]
    with db.session_scope() as s:
        assert s.get(Lead, lid).facts["_waiting_notice"] is True
        assert s.execute(select(Event).where(Event.name == "owner_waiting_notice", Event.lead_id == lid)).scalars().one()
    clock.advance(hours=30)
    run_jobs()
    assert len([m for m in sent("+34600123987") if m.get("template") == "managed_waiting_v1"]) == 1  # once


def test_a_sold_lead_never_gets_the_waiting_message(clock):
    laura = buyer()
    from tests.test_managed import agent_says, offers_of, qualified_lead
    lid = qualified_lead(clock)
    assert agent_says("+34611222333", "Lo quiero", "w1", offers_of(laura)[0]) == "accepted"
    clock.advance(hours=60)
    run_jobs()
    assert not [m for m in sent() if m.get("template") == "managed_waiting_v1"]


# ---------------------------------------------------------------- the funnel

def test_the_funnel_leaves_out_test_leads():
    with db.session_scope() as s:
        a = Account(agent_name="Real", agency="X", status="live", onboarding_step="done")
        s.add(a)
        s.flush()
        real, test = Lead(account_id=a.id, phone="+34600000001", is_test=False), Lead(account_id=a.id, phone="+34600000002", is_test=True)
        s.add_all([real, test])
        s.flush()
        s.add_all([Event(name="lead_received", account_id=a.id, lead_id=real.id, data={}), Event(name="lead_received", account_id=a.id, lead_id=test.id, data={}),
                   Event(name="lead_received", account_id=a.id, lead_id=test.id, data={})])
    with TestClient(app) as c:
        html = c.get("/admin", auth=AUTH).text
    assert "lead_received: <b>1</b>" in html  # two events of the test lead are not counted


def test_the_operator_can_send_the_first_message_to_their_own_phone_and_sees_the_exact_text(clock):
    pool()
    with TestClient(app) as c:
        page = c.get("/admin/pilot", auth=AUTH).text
        assert "Hola Marta, hemos visto tu anuncio de piso en Zaragoza" in page and "Soy una IA." in page
        r = c.post("/admin/pilot/test_send", data={"phone": "611 222 333"}, auth=AUTH, follow_redirects=False)
        assert r.status_code == 303
        assert c.post("/admin/pilot/test_send", data={"phone": "12"}, auth=AUTH, follow_redirects=False).headers["location"].endswith("no%20es%20v%C3%A1lido")
    out = [m for m in sent("+34611222333") if m.get("template") == "cold_managed_v1"]
    assert len(out) == 1 and out[0]["text"].startswith("Hola Marta, hemos visto tu anuncio")
    with db.session_scope() as s:
        assert not s.execute(select(Lead)).scalars().all()  # a test send creates no lead


def test_arming_needs_the_zone_check_and_refuses_when_casafari_knows_too_few_of_the_places(monkeypatch):
    drawn(checked=False)
    with db.session_scope() as s:
        ok, why = pilot.arm(s, s.get(Account, pool()))
        assert not ok and "Probar zonas" in why
    # the real check against a CASAFARI that knows only some of the places (the fake one knows 3 names, so most are not found)
    with db.session_scope() as s:
        r = pilot.check_sample(s, s.get(Account, pool()))
        assert r["total"] == 18 and r["found"] < 9 and r["missing"]
        ok, why = pilot.arm(s, s.get(Account, pool()))
        assert not ok and "solo conoce" in why
    assert not [e for e in _events("pilot_armed")]
    # a CASAFARI that knows them: the check passes and arming works
    fake_places(monkeypatch)
    with db.session_scope() as s:
        r = pilot.check_sample(s, s.get(Account, pool()))
        assert r["found"] == r["total"] == 18
        assert pilot.arm(s, s.get(Account, pool()))[0]


def _events(name):
    with db.session_scope() as s:
        return s.execute(select(Event).where(Event.name == name)).scalars().all()


def test_the_zone_check_button_shows_what_casafari_does_not_know():
    pool()
    drawn(checked=False)
    with TestClient(app) as c:
        assert "sin probar" in c.get("/admin/pilot", auth=AUTH).text
        r = c.post("/admin/pilot/check", auth=AUTH, follow_redirects=False)
        assert r.status_code == 303
        page = c.get("/admin/pilot", auth=AUTH).text
    assert "CASAFARI conoce" in page and "No encontrados:" in page


def test_the_half_hourly_scan_puts_todays_places_in_the_pool_and_queues_the_pull(clock, monkeypatch):
    """The real job path (prospect_scan -> pilot.daily_refresh -> pool search -> prospect job), not just the functions."""
    from app import jobs
    fake_places(monkeypatch)
    drawn()
    with db.session_scope() as s:
        assert pilot.arm(s, s.get(Account, pool()))[0]
        jobs.schedule(s, "prospect_scan", db.utcnow(), dedupe_key="scan:test")
    clock.advance(hours=2)  # after the 09:00 run hour in Madrid
    run_jobs()
    with db.session_scope() as s:
        p = s.get(Account, pool())
        locs = P.locations_for(P.config_for(p))
        assert len(locs) == 6 and all(l.get("national") for l in locs) and {l["stratum"] for l in locs} == {"capital", "medium", "small"}
        assert P.config_for(p)["daily_cap"] == 50
        assert s.execute(select(Job).where(Job.type == "prospect", Job.account_id == p.id)).scalars().first() is not None
