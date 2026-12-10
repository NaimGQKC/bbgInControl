"""Several agents on the same zone: one CASAFARI pull, each owner to ONE agent (alternating by owner), nothing messaged twice;
agents on different zones do not interact. Fake CASAFARI/WhatsApp, frozen clock."""
from datetime import datetime, timedelta

from sqlalchemy import select

from app import db, prospecting as P
from app.casafari import FakeCasafari, _l
from app.config import get_settings
from app.models import Account, Event, Integration, Lead
from app.crypto import encrypt
from tests.test_prospecting import COLD, configure, fake_casafari  # noqa: F401  (autouse fixture)

CAPITAL, HUESCA = 312416, 777001


def second_agent(name="Naim"):
    with db.session_scope() as s:
        a = Account(agent_name=name, agency="Remax", city="Zaragoza", zones="Zaragoza", personal_whatsapp="+34622222222", status="live", onboarding_step="done")
        s.add(a)
        s.flush()
        s.add(Integration(account_id=a.id, provider="meta", external={"waba_id": "w2", "phone_number_id": "pn2"}, token_enc=encrypt("t")))
        return a.id


def listings(n, loc=CAPITAL, start=0):
    return [_l(900 + start + i, "Idealista", "apartment", 100000 + i * 1000, 60 + i, f"+346007{start + i:05d}", loc=loc) for i in range(n)]


def run(account_id):
    with db.session_scope() as s:
        return P.run_for_account(s, s.get(Account, account_id))


def phones_of(account_id):
    with db.session_scope() as s:
        return set(s.execute(select(Lead.phone).where(Lead.account_id == account_id, Lead.source == P.SOURCE)).scalars())


def both_on_capital(account, other):
    for a in (account, other):
        configure(a, locations=[{"id": CAPITAL, "name": "Zaragoza capital"}], location_id=None, zone_name="", daily_cap=None)


def test_two_agents_on_the_same_zone_pay_once_and_split_the_owners(account):
    other = second_agent()
    both_on_capital(account, other)
    FakeCasafari.listings = listings(20)
    first, second = run(account), run(other)
    assert first["searches"] >= 1 and first["tokens"] > 0
    assert second["searches"] == 0 and second["tokens"] == 0 and second["cache_hits"] >= 1  # the second agent paid nothing
    a, b = phones_of(account), phones_of(other)
    assert a and b and not (a & b) and len(a) + len(b) == 20  # every owner reached, none by two agents, both agents get some
    assert first["created"] + second["created"] == 20


def test_the_split_does_not_depend_on_who_runs_first(account):
    other = second_agent()
    both_on_capital(account, other)
    FakeCasafari.listings = listings(20)
    run(other)
    run(account)
    a, b = phones_of(account), phones_of(other)
    assert not (a & b) and len(a) + len(b) == 20 and a and b


def test_agents_on_different_zones_do_not_share_or_alternate(account):
    other = second_agent()
    configure(account, locations=[{"id": CAPITAL, "name": "Zaragoza capital"}], location_id=None, zone_name="", daily_cap=None)
    configure(other, locations=[{"id": HUESCA, "name": "Huesca"}], location_id=None, zone_name="", daily_cap=None)
    FakeCasafari.listings = listings(6, CAPITAL) + listings(5, HUESCA, start=50)
    r1, r2 = run(account), run(other)
    assert r1["created"] == 6 and r2["created"] == 5 and r1["searches"] >= 1 and r2["searches"] >= 1  # each pays for their own zone
    assert not (phones_of(account) & phones_of(other))


def test_an_owner_another_agent_already_has_is_never_contacted_again(account):
    other = second_agent()
    configure(account, locations=[{"id": CAPITAL, "name": "Zaragoza capital"}], location_id=None, zone_name="", daily_cap=None)
    FakeCasafari.listings = listings(4)
    run(account)
    had = phones_of(account)
    assert len(had) == 4
    configure(other, locations=[{"id": CAPITAL, "name": "Zaragoza capital"}], location_id=None, zone_name="", daily_cap=None)  # joins the next day, same zone
    r = run(other)
    assert r["created"] == 0 and r["skipped"].get("other_agent_has_owner", 0) + r["skipped"].get("assigned_to_other_agent", 0) == 4
    assert phones_of(other) == set()


def test_a_test_lead_in_another_account_blocks_nobody(account):
    other = second_agent()
    configure(other, locations=[{"id": CAPITAL, "name": "Zaragoza capital"}], location_id=None, zone_name="", daily_cap=None)
    FakeCasafari.listings = listings(3)
    with db.session_scope() as s:
        s.add(Lead(account_id=account, phone="+346007" + "00000", name="x", source=P.SOURCE, is_test=True))  # the simulator's lead, not a real owner
    assert run(other)["created"] == 3


def test_one_agent_alone_on_a_zone_behaves_as_before(account):
    configure(account, locations=[{"id": CAPITAL, "name": "Zaragoza capital"}], location_id=None, zone_name="", daily_cap=None)
    FakeCasafari.listings = listings(5)
    r = run(account)
    assert r["created"] == 5 and "cache_hits" not in r and not P._PAGE_CACHE


def test_the_shared_pull_is_not_reused_the_next_day(account, clock):
    other = second_agent()
    both_on_capital(account, other)
    FakeCasafari.listings = listings(4)
    run(account)
    clock.advance(days=1)
    assert run(other)["searches"] >= 1  # a new day is a new pull


def test_the_overall_daily_cap_stops_everyone(account, monkeypatch):
    other = second_agent()
    both_on_capital(account, other)
    monkeypatch.setenv("PROSPECTING_GLOBAL_DAILY_TOKEN_BUDGET", "10")  # one page for all agents together
    get_settings.cache_clear()
    FakeCasafari.listings = listings(60)
    r1 = run(account)
    assert r1["searches"] == 1 and r1.get("budget_stop")
    with db.session_scope() as s:
        s.add(Event(name="prospect_run", account_id=other, data={"tokens": 10}))
    r2 = run(other)
    assert r2["searches"] == 0


def test_weekends_are_worked_like_any_other_day(account, clock):
    configure(account, locations=[{"id": CAPITAL, "name": "Zaragoza capital"}], location_id=None, zone_name="", daily_cap=None)
    clock.set(datetime(2026, 10, 4, 7, 30))  # Sunday 09:30 Madrid
    with db.session_scope() as s:
        assert P.schedule_prospecting(s) == 1  # the daily pull is queued on a Sunday
    FakeCasafari.listings = listings(3)
    assert run(account)["created"] == 3
    with db.session_scope() as s:
        job_times = [j.run_at for j in s.execute(select(__import__("app.models", fromlist=["Job"]).Job).where(__import__("app.models", fromlist=["Job"]).Job.type == "first_contact")).scalars()]
    assert job_times and all(t.weekday() == 6 or t.weekday() == 0 for t in job_times)  # sent on the Sunday (or next morning), never skipped as "weekend"
