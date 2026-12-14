"""The small RANDOM national pilot (founder PRD, 14 Dec 2026): max 250 EUR over 15 days, about 50 contacts a day, owners across Spain drawn at random
(not hand-picked cities) so the numbers are honest.

How it works: the operator DRAWS a sample (a seed, logged, makes it reproducible): the catalogue of places (app/data/places_es.py: capitals, medium towns,
small towns and villages) is shuffled per stratum with that seed and each day takes its slice. Each day's places are looked up in CASAFARI (free search,
remembered) and added to the pool's search; owners found there are messaged like any other cold owner from the shared number. Nothing sends until the
operator ARMS it, and the operator can KILL it at any moment. It stops by itself at the spend cap, on day 15, when opt-outs pass 5% (rolling) or when
Meta rates the number badly. A "yes" in a zone no agent covers becomes a lead with status no_buyer (/admin/nobuyer)."""
from __future__ import annotations

import random
from datetime import date, datetime, timedelta

from sqlalchemy import func, select

from . import jobs
from .config import get_settings
from .data.places_es import STRATA
from .db import utcnow
from .models import Account, Event, Job, Lead, Message

DEFAULTS = {"armed": False, "paused_reason": "", "start": "2026-12-16", "days": 15, "daily_cap": 50, "spend_cap_eur": 250, "places_per_day": 6, "seed": None}
STRATA_ORDER = ("capital", "medium", "small")
CANCEL_TYPES = ["first_contact", "followup", "chase", "prospect"]


def _norm(text: str) -> str:
    from .zones import _norm as n

    return n(text)


def pool_account(s) -> Account | None:
    return next((a for a in s.execute(select(Account).order_by(Account.id)).scalars() if (a.settings or {}).get("pool")), None)


def cfg(pool: Account) -> dict:
    return {**DEFAULTS, **dict((pool.settings or {}).get("pilot") or {})}


def save(pool: Account, **kw) -> None:
    pool.settings = {**(pool.settings or {}), "pilot": {**dict((pool.settings or {}).get("pilot") or {}), **kw}}


def _today(pool: Account) -> date:
    from .guards import to_local

    return to_local(utcnow(), pool.timezone).date()


def window(pool: Account) -> tuple[date, date]:
    c = cfg(pool)
    start = date.fromisoformat(str(c["start"]))
    return start, start + timedelta(days=int(c["days"]) - 1)


def is_active(pool: Account) -> bool:
    c = cfg(pool)
    if not c["armed"] or c["paused_reason"]:
        return False
    start, end = window(pool)
    return start <= _today(pool) <= end


# ---------------------------------------------------------------- the random sample

def quota(places_per_day: int) -> dict:
    n = max(3, int(places_per_day))
    cap, med = max(1, round(n / 6)), max(1, round(n * 2 / 6))
    return {"capital": cap, "medium": med, "small": max(1, n - cap - med)}


def draw(s, pool: Account, *, seed=None, start=None, days=None, daily_cap=None, spend_cap=None, places_per_day=None) -> dict:
    """Shuffle every stratum with a (logged) seed. The same seed always gives the same order."""
    seed = int(seed) if seed not in (None, "") else random.SystemRandom().randrange(1, 10**9)
    rng = random.Random(seed)
    order = {k: [list(p) for p in rng.sample(STRATA[k], len(STRATA[k]))] for k in STRATA_ORDER}
    kw = {"seed": seed, "order": order, "resolved": {}}
    for key, val in (("start", start), ("days", days), ("daily_cap", daily_cap), ("spend_cap_eur", spend_cap), ("places_per_day", places_per_day)):
        if val not in (None, ""):
            kw[key] = date.fromisoformat(str(val)).isoformat() if key == "start" else (float(val) if key == "spend_cap_eur" else int(val))
    save(pool, **kw)
    from .engine import log_event

    log_event(s, "pilot_sample_drawn", pool.id, places={k: [f"{n} ({p})" for n, p in order[k]] for k in STRATA_ORDER}, **{k: v for k, v in kw.items() if k not in ("order", "resolved")})
    return {"seed": seed, "places": sum(len(v) for v in order.values())}


def planned_places(pool: Account, today: date | None = None) -> list[tuple[str, str, str]]:
    """The places of one day: (name, province, stratum). Each stratum takes its quota, walking through its shuffled order."""
    c = cfg(pool)
    order = dict((pool.settings or {}).get("pilot", {}).get("order") or {})
    if not order:
        return []
    start, _ = window(pool)
    day = max(0, ((today or _today(pool)) - start).days)
    out = []
    for k, q in quota(c["places_per_day"]).items():
        lst = order.get(k) or []
        for i in range(q):
            if lst:
                name, prov = lst[(day * q + i) % len(lst)]
                out.append((name, prov, k))
    return out


def resolve_place(s, name: str, province: str, stratum: str) -> dict | None:
    """The CASAFARI place for a catalogue entry (free search, remembered). A place we cannot match by name AND province is never guessed."""
    from . import casafari
    from .web import _place

    key = f"pilot:{_norm(name)}|{_norm(province)}"
    for e in s.execute(select(Event).where(Event.name == "place_resolved").order_by(Event.id.desc()).limit(3000)).scalars():
        if (e.data or {}).get("key") == key:
            return {"id": int(e.data["id"]), "name": e.data["name"]} if e.data.get("id") else None
    query = f"{name} capital" if stratum == "capital" else f"{name}, {province}"
    try:
        found = casafari.client().find_location(query)
    except casafari.CasafariError:
        return None  # not remembered: try again next time
    want = {_norm(name), _norm("area de " + name), _norm(name + " capital")}
    pick = None
    for p in (_place(x) for x in found):
        if p and _norm(p["name"]) in want and _norm(province) in _norm(p.get("detail", "") + " " + p["name"]):
            pick = p
            break
    s.add(Event(name="place_resolved", data={"key": key, "id": pick["id"] if pick else 0, "name": pick["name"] if pick else name}))
    return {"id": pick["id"], "name": pick["name"]} if pick else None


def check_sample(s, pool: Account, days: int = 3) -> dict:
    """The "does CASAFARI know these places?" dry run: look up (free search, remembered, no message, no lead) the places of the first days. A place CASAFARI does
    not match by name and province is listed, never guessed. Nothing is verified against the real service until this has been run once with the real key."""
    start, _ = window(pool)
    found, missing = [], []
    for d in range(max(1, days)):
        for name, prov, k in planned_places(pool, start + timedelta(days=d)):
            (found if resolve_place(s, name, prov, k) else missing).append(f"{name} ({prov})")
    res = {"at": utcnow().isoformat(timespec="minutes"), "found": len(found), "total": len(found) + len(missing), "missing": missing}
    save(pool, last_check=res)
    return res


MIN_FOUND_SHARE = 0.5  # arming is refused when CASAFARI knows fewer than this share of the first days' places


def todays_locations(s, pool: Account) -> list[dict]:
    """The pool's search entries for today (empty unless the pilot is armed and inside its dates)."""
    if not is_active(pool):
        return []
    out = []
    for name, prov, stratum in planned_places(pool):
        place = resolve_place(s, name, prov, stratum)
        if place:
            out.append({"id": place["id"], "name": place["name"], "national": True, "province": prov, "stratum": stratum})
    return out


# ---------------------------------------------------------------- numbers (spend, rates, by area)

def _since(pool: Account) -> datetime:
    from .prospecting import _local_midnight_utc

    start, _ = window(pool)
    return _local_midnight_utc(pool, start)


def stats(s, pool: Account) -> dict:
    """Everything the pilot page shows, from real counts. Spend is an ESTIMATE: delivered templates x the Meta rate + leads found x the CASAFARI rate."""
    st, since = get_settings(), _since(pool)
    leads = s.execute(select(Lead).where(Lead.account_id == pool.id, Lead.is_test.is_(False), Lead.created_at >= since)).scalars().all()
    ids = [l.id for l in leads]
    templates_sent = s.execute(select(func.count()).select_from(Message).where(Message.account_id == pool.id, Message.direction == "out", Message.type == "template",
                                                                             Message.status != "failed", Message.created_at >= since, Message.lead_id.in_(ids or [0]))).scalar_one()
    first_sent = {e for (e,) in s.execute(select(Event.lead_id).where(Event.name == "first_message_sent", Event.lead_id.in_(ids or [0]))).all()}
    yes = {e for (e,) in s.execute(select(Event.lead_id).where(Event.name == "lead_qualified", Event.lead_id.in_(ids or [0]))).all()}
    sold = {e for (e,) in s.execute(select(Event.lead_id).where(Event.name == "lead_sold", Event.lead_id.in_(ids or [0]))).all()}
    spend = round(templates_sent * float(st.pilot_meta_rate_eur) + len(leads) * float(st.pilot_casafari_lead_rate_eur), 2)
    areas: dict[str, dict] = {}
    for l in leads:
        src = (l.facts or {}).get("_source") or {}
        a = areas.setdefault(src.get("area") or l.zone or "—", {"stratum": src.get("stratum") or "", "found": 0, "contacted": 0, "replied": 0, "opted_out": 0, "yes": 0})
        a["found"] += 1
        a["contacted"] += l.id in first_sent
        a["replied"] += bool(l.has_replied)
        a["opted_out"] += bool(l.do_not_contact)
        a["yes"] += l.id in yes
    contacted = len(first_sent)
    replied = sum(1 for l in leads if l.has_replied)
    opted = sum(1 for l in leads if l.do_not_contact)
    created_today = sum(1 for l in leads if l.created_at >= utcnow().replace(hour=0, minute=0, second=0, microsecond=0))
    return {"found": len(leads), "contacted": contacted, "replied": replied, "opted_out": opted, "yes": len(yes), "no_buyer": sum(1 for l in leads if l.status == "no_buyer"),
            "sold": len(sold), "templates_sent": templates_sent, "spend": spend, "created_today": created_today,
            "cost_per_contact": round(spend / contacted, 3) if contacted else None, "cost_per_reply": round(spend / replied, 2) if replied else None,
            "reply_rate": round(replied / contacted, 3) if contacted else None, "optout_rate": round(opted / contacted, 3) if contacted else None, "areas": areas}


def rolling_optout(s, pool: Account) -> tuple[int, int]:
    """(opted out, contacted) among the last N owners contacted since the pilot started."""
    since, n = _since(pool), int(get_settings().pilot_optout_window)
    ids = [i for (i,) in s.execute(select(Event.lead_id).where(Event.name == "first_message_sent", Event.account_id == pool.id, Event.at >= since).order_by(Event.id.desc()).limit(n)).all()]
    if not ids:
        return 0, 0
    out = s.execute(select(func.count()).select_from(Lead).where(Lead.id.in_(ids), Lead.do_not_contact.is_(True))).scalar_one()
    return out, len(ids)


# ---------------------------------------------------------------- arm, stop, kill

def arm(s, pool: Account) -> tuple[bool, str]:
    """Switch the pilot on. Only when everything it needs is in place: a drawn sample, the shared number configured, the first-message template approved."""
    from . import managed
    from .engine import log_event

    c = cfg(pool)
    if not (pool.settings or {}).get("pilot", {}).get("order"):
        return False, "Primero hay que sortear la muestra (botón «Sortear muestra»)."
    if not get_settings().prospecting_enabled:
        return False, "PROSPECTING_ENABLED está apagado en Railway."
    if not managed.ready():
        return False, "El número compartido no está configurado en Railway (MANAGED_*)."
    if not managed.template_ready(managed.T.MANAGED_COLD_NAME):
        return False, "Meta todavía no ha aprobado la plantilla del primer mensaje (cold_managed_v1)."
    chk = (pool.settings or {}).get("pilot", {}).get("last_check")
    if not chk:
        return False, "Antes de armar pulsa «Probar zonas»: comprueba que CASAFARI conoce los lugares del sorteo."
    if chk["total"] == 0 or chk["found"] / chk["total"] < MIN_FOUND_SHARE:
        return False, f"CASAFARI solo conoce {chk['found']} de {chk['total']} lugares del sorteo: no se puede armar. Revisa la lista o sortea otra vez."
    save(pool, armed=True, paused_reason="", armed_at=utcnow().isoformat())
    pr = dict((pool.settings or {}).get("prospecting") or {})
    pr.update({"enabled": True, "paused_reason": ""})
    pr.pop("paused_at", None)
    pool.settings = {**(pool.settings or {}), "prospecting": pr}
    managed.sync_pool_locations(s)
    log_event(s, "pilot_armed", pool.id, seed=c.get("seed"))
    return True, "Piloto armado."


def stop(s, pool: Account, reason: str) -> str:
    """Stop EVERYTHING that would write first: no more searches, no queued first messages, no follow-ups or chases. Conversations an owner started are
    not touched (an answer is not a new contact). `reason`: kill_switch | day_limit | spend_cap | opt_outs | quality."""
    from . import templates as T
    from .engine import alert_ops, log_event

    save(pool, armed=False, paused_reason=reason, paused_at=utcnow().isoformat())
    pr = dict((pool.settings or {}).get("prospecting") or {})
    pr.update({"enabled": False, "paused_reason": reason, "paused_at": utcnow().isoformat()})
    pool.settings = {**(pool.settings or {}), "prospecting": pr}
    lead_ids = [i for (i,) in s.execute(select(Lead.id).where(Lead.account_id == pool.id)).all()]
    cancelled = 0
    if lead_ids:
        for j in s.execute(select(Job).where(Job.status == "pending", Job.type.in_(CANCEL_TYPES), Job.lead_id.in_(lead_ids))).scalars():
            j.status = "cancelled"
            cancelled += 1
    for j in s.execute(select(Job).where(Job.status == "pending", Job.type == "prospect", Job.account_id == pool.id)).scalars():
        j.status = "cancelled"
    log_event(s, "pilot_stopped", pool.id, reason=reason, cancelled=cancelled)
    names = {"kill_switch": "parado por ti", "day_limit": "llegó al día 15", "spend_cap": "llegó al tope de gasto", "opt_outs": "demasiadas bajas",
             "quality": "Meta bajó la calidad del número"}
    alert_ops(s, pool, T.OPS_NEEDS_HELP, ["Piloto nacional", "parado", "-", f"{names.get(reason, reason)}; envíos cancelados: {cancelled}"])
    return reason


def kill(s, pool: Account) -> str:
    return stop(s, pool, "kill_switch")


def enforce(s, pool: Account) -> str | None:
    """Run every 30 minutes with the prospecting scan: the pilot's own stop rules. Returns the reason it stopped, if it did."""
    from . import prospecting

    c = cfg(pool)
    if not c["armed"]:
        return None
    _, end = window(pool)
    if _today(pool) > end:
        return stop(s, pool, "day_limit")
    if stats(s, pool)["spend"] >= float(c["spend_cap_eur"]):
        return stop(s, pool, "spend_cap")
    out, total = rolling_optout(s, pool)
    if total >= int(get_settings().pilot_optout_min_sample) and out / total > float(get_settings().pilot_optout_max_rate):
        return stop(s, pool, "opt_outs")
    if prospecting.health_problem(s, pool) == "quality":
        return stop(s, pool, "quality")
    return None


def daily_refresh(s) -> None:
    """Called by the prospecting scan: enforce the stop rules, then put today's places in the pool's search."""
    pool = pool_account(s)
    if pool is None or not cfg(pool)["armed"]:
        return
    if enforce(s, pool):
        return
    from . import managed

    managed.sync_pool_locations(s)
