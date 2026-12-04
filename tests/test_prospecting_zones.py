"""Prospecting across the zones the agent chose (founder decision): every FSBO of every zone, once a day, with a token budget,
CASAFARI's rate limit respected and the first messages spread over the day. Fake CASAFARI/WhatsApp, frozen clock."""
from datetime import timedelta

import pytest
from sqlalchemy import select

from app import casafari, db, prospecting as P
from app.casafari import FakeCasafari, _l
from app.config import get_settings
from app.models import Account, Event, Job, Lead
from tests.test_prospecting import COLD, ON, configure, leads, run  # noqa: F401  (fixtures: fake_casafari is autouse there)
from tests.test_prospecting import fake_casafari  # noqa: F401

ACTUR, CENTRO, DELICIAS = 1001, 1002, 1003
ZONES = [{"id": ACTUR, "name": "Actur"}, {"id": CENTRO, "name": "Centro"}, {"id": DELICIAS, "name": "Delicias"}]


def zone_listings(n_by_zone, start=0):
    out, i = [], start
    for loc, n in n_by_zone.items():
        for _ in range(n):
            out.append(_l(500 + i, "Idealista", "apartment", 100000 + i * 1000, 60 + i, f"+346003{i:05d}", loc=loc))
            i += 1
    return out


def multi(account, **kw):
    # the setup helper wants a single location_id: the new list wins
    configure(account, **{"locations": ZONES, "location_id": None, "zone_name": "", "daily_cap": None, **kw})


def env(monkeypatch, **kv):
    for k, v in kv.items():
        monkeypatch.setenv(k, str(v))
    get_settings.cache_clear()


def test_every_zone_is_searched_and_leads_carry_their_zone(account):
    multi(account)
    FakeCasafari.listings = zone_listings({ACTUR: 3, CENTRO: 2, DELICIAS: 4})
    r = run(account)
    assert r["zones"] == 3 and r["searches"] == 3 and r["created"] == 9 and r["tokens"] == 30
    by_zone = {}
    for lead in leads(account):
        by_zone[lead.zone] = by_zone.get(lead.zone, 0) + 1
    assert by_zone == {"Actur": 3, "Centro": 2, "Delicias": 4}
    assert sorted(c["location_id"] for c in FakeCasafari.calls) == sorted([ACTUR, CENTRO, DELICIAS])


def test_every_page_of_each_zone_is_read_until_the_last(account):
    multi(account)
    FakeCasafari.listings = zone_listings({ACTUR: 60, CENTRO: 5})
    r = run(account)
    assert r["searches"] == 5 and r["created"] == 65 and r["complete"] is True  # Actur 25+25+10, Centro 5, Delicias empty


def test_a_listing_published_in_two_zones_is_one_lead(account):
    multi(account)
    one = _l(900, "Idealista", "apartment", 150000, 80, "+34600311111", loc=ACTUR)
    FakeCasafari.listings = [one, {**one, "location_id": CENTRO}]
    assert run(account)["created"] == 1


def test_no_daily_cap_by_default_everything_found_is_a_lead(account):
    multi(account)
    FakeCasafari.listings = zone_listings({ACTUR: 40, CENTRO: 40})
    assert run(account)["created"] == 80


def test_the_token_budget_stops_the_run_and_the_next_day_continues(account, clock, monkeypatch):
    env(monkeypatch, PROSPECTING_DAILY_TOKEN_BUDGET=25)  # two searches
    multi(account)
    FakeCasafari.listings = zone_listings({ACTUR: 3, CENTRO: 3, DELICIAS: 3})
    r = run(account)
    assert r["searches"] == 2 and r["budget_stop"] is True and r["complete"] is False and r["created"] == 6
    again = run(account)  # same day: the budget is already spent
    assert again["searches"] == 0 and again["budget_stop"] is True
    clock.advance(days=1)
    with db.session_scope() as s:
        assert P.config_for(s.get(Account, account))["resume_location_id"] == DELICIAS  # the zone it did not reach
    r = run(account)  # tomorrow: a fresh budget, and it starts at the zone left behind, then the first again
    assert FakeCasafari.calls[-2]["location_id"] == DELICIAS and r["searches"] == 2 and r["created"] == 3


def test_tokens_spent_are_counted_per_local_day(account, clock):
    multi(account)
    FakeCasafari.listings = zone_listings({ACTUR: 1})
    run(account)
    with db.session_scope() as s:
        assert P.tokens_spent_today(s, s.get(Account, account)) == 30
    clock.advance(days=1)
    with db.session_scope() as s:
        assert P.tokens_spent_today(s, s.get(Account, account)) == 0


def test_casafari_rate_limit_is_respected_between_searches(account, monkeypatch):
    env(monkeypatch, CASAFARI_MIN_INTERVAL_SECONDS=11)
    sleeps = []
    import time

    monkeypatch.setattr(time, "sleep", lambda s: sleeps.append(s))
    multi(account)
    FakeCasafari.listings = zone_listings({ACTUR: 1, CENTRO: 1, DELICIAS: 1})
    run(account)
    assert sleeps == [11, 11]  # between searches, never before the first


def test_out_of_tokens_in_the_second_zone_keeps_the_first_and_pauses(account):
    multi(account)
    FakeCasafari.listings = zone_listings({ACTUR: 2, CENTRO: 2})
    real = FakeCasafari.search
    calls = {"n": 0}

    def flaky(self, *a, **k):
        calls["n"] += 1
        if calls["n"] == 2:
            raise casafari.CasafariOutOfTokens("no tokens")
        return real(self, *a, **k)

    FakeCasafari.search = flaky
    try:
        r = run(account)
    finally:
        FakeCasafari.search = real
    assert r["created"] == 2 and r["error"] == "CasafariOutOfTokens" and r["complete"] is False
    with db.session_scope() as s:
        assert P.config_for(s.get(Account, account))["paused_reason"] == "source_credit"


def test_first_messages_are_spread_not_a_burst(account, clock, monkeypatch):
    env(monkeypatch, PROSPECTING_SEND_INTERVAL_SECONDS=90)
    multi(account)
    FakeCasafari.listings = zone_listings({ACTUR: 5})
    run(account)
    with db.session_scope() as s:
        times = sorted(j.run_at for j in s.execute(select(Job).where(Job.type == "first_contact")).scalars())
    gaps = {(b - a).total_seconds() for a, b in zip(times, times[1:])}
    assert len(times) == 5 and gaps == {90}


def test_spread_messages_never_leave_outside_the_allowed_hours(account, clock, monkeypatch):
    env(monkeypatch, PROSPECTING_SEND_INTERVAL_SECONDS=3600)  # one an hour
    multi(account)
    clock.set(clock.now.replace(hour=18, minute=30))  # 20:30 Madrid
    FakeCasafari.listings = zone_listings({ACTUR: 4})
    run(account)
    with db.session_scope() as s:
        a = s.get(Account, account)
        from app.guards import in_allowed_hours, to_local

        times = sorted(j.run_at for j in s.execute(select(Job).where(Job.type == "first_contact")).scalars())
        for t in times:
            local = to_local(t, a.timezone)
            assert 8 <= local.hour < 22, local
        assert times[-1].date() > times[0].date()  # the rest rolled over to the next morning


def test_the_old_single_location_setting_still_works(account):
    configure(account)  # location_id + zone_name, as set by hand before
    FakeCasafari.listings = zone_listings({312416: 2})
    r = run(account)
    assert r["zones"] == 1 and r["created"] == 2


def test_locations_are_deduplicated_and_limited():
    cfg = {"locations": [{"id": 1, "name": "A"}, {"id": "1", "name": "again"}, {"id": "x"}, {"name": "no id"}] + [{"id": 100 + i, "name": str(i)} for i in range(30)]}
    locs = P.locations_for(cfg)
    assert locs[0] == {"id": 1, "name": "A"} and len(locs) == P.MAX_LOCATIONS and len({l["id"] for l in locs}) == len(locs)


def test_no_location_means_no_run(account):
    configure(account, locations=[], location_id=None)
    assert run(account)["reason"] == "no_location"


def test_a_complete_run_moves_the_window_to_today(account, clock):
    multi(account)
    FakeCasafari.listings = zone_listings({ACTUR: 2})
    first = run(account)
    assert first["complete"] is True
    clock.advance(days=1)
    run(account)
    assert FakeCasafari.calls[-1]["since"] == first["until"]


def test_daily_pull_runs_through_the_queue_at_nine(account, clock):
    multi(account)
    FakeCasafari.listings = zone_listings({ACTUR: 2, CENTRO: 2})
    from tests.conftest import run_jobs

    with db.session_scope() as s:
        assert P.schedule_prospecting(s) == 1  # 10:00 Madrid
    run_jobs()
    assert len(FakeCasafari.calls) == 3 and len(leads(account)) == 4  # three zones searched, the third had nothing
    with db.session_scope() as s:
        assert P.schedule_prospecting(s) == 0  # not twice on the same day


def test_a_zone_is_never_starved_by_the_budget(account, clock, monkeypatch):
    """With a budget for fewer searches than zones, the zones take turns instead of the first ones always winning."""
    env(monkeypatch, PROSPECTING_DAILY_TOKEN_BUDGET=20)
    multi(account)
    FakeCasafari.listings = zone_listings({ACTUR: 1, CENTRO: 1, DELICIAS: 1})
    seen = []
    for _ in range(3):
        run(account)
        seen += [c["location_id"] for c in FakeCasafari.calls[len(seen):]]
        clock.advance(days=1)
    assert set(seen) == {ACTUR, CENTRO, DELICIAS}


def test_a_complete_run_forgets_where_it_stopped(account, clock, monkeypatch):
    env(monkeypatch, PROSPECTING_DAILY_TOKEN_BUDGET=20)
    multi(account)
    FakeCasafari.listings = zone_listings({ACTUR: 1})
    run(account)
    with db.session_scope() as s:
        assert "resume_location_id" in P.config_for(s.get(Account, account))
    env(monkeypatch, PROSPECTING_DAILY_TOKEN_BUDGET=100)
    clock.advance(days=1)
    run(account)
    with db.session_scope() as s:
        assert "resume_location_id" not in P.config_for(s.get(Account, account))
