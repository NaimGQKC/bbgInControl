"""Prospecting: private-seller ("particular") listings from CASAFARI become ordinary leads.

Opt-in twice: the global kill switch PROSPECTING_ENABLED and, per account, settings["prospecting"]["enabled"]. Spain only.
A run fetches at most a few pages (each costs CASAFARI tokens), keeps listings with a valid Spanish phone that match the
agent's filters, removes duplicates (same phone, same URL, same flat on several portals, already a lead, opted out
anywhere), stops at the daily cap, and hands each one to `engine.ingest_lead`. Nothing here messages anybody: the
normal first_contact job, `can_contact` and `send_to_lead` do that, with all their guards.

Cost: every pull (one CASAFARI page, up to 25 listings) costs 10 CASAFARI tokens = EUR 0.40 (casafari.TOKENS_PER_SEARCH,
EUR_PER_TOKEN). With PROSPECTING_MAX_PAGES_PER_RUN=1 and a pull every PROSPECTING_POLL_HOURS (default 3) inside the allowed
hours (08:00-22:00, about 4 pulls a day) one enabled account costs about EUR 1.60 a day at most. A run that finds the daily
cap already reached pulls nothing.

Safety: before every pull the account is checked. If the WhatsApp number quality is not healthy, or more than 15% of the
last 50 prospecting leads opted out, prospecting is switched off for that account ("paused_reason") and the operator (and
the agent) are alerted. A CASAFARI 402 (no tokens) pauses it too, operator alert only. Nothing resumes by itself: only the
operator ("Reanudar" in /admin/prospecting). The agent's own cold first message must have an APPROVED Meta template
("cold_template_status") before anything is pulled. New accounts ramp up: at most 3 leads a day for the first 3 days after
the agent confirmed, 5 a day until day 7, then their own cap.

Each lead keeps where it came from in `facts["_source"]` (keys starting with "_" never reach the AI), including the
date CASAFARI's terms make us delete it (`expires`). The daily `source_cleanup` job does that deletion.
"""
import hashlib
import logging
from collections import Counter
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select, update

from . import casafari, jobs
from . import lang as L
from .config import get_settings
from .db import utcnow
from .guards import in_allowed_hours, next_allowed_time, normalize_phone, tidy_name, to_local, to_utc_naive
from .models import Account, Event, Integration, Job, Lead, LlmTurn, Meeting, Message

log = logging.getLogger("sparrow.prospecting")

SOURCE = "casafari"
RAMP = ((3, 3), (7, 5))  # only with cfg["ramp"]=True: (days since confirmed_at below which, daily cap): 3 a day for 3 days, 5 a day until day 7
OPT_OUT_WINDOW = 50  # the last N prospecting leads
OPT_OUT_MAX_RATE = 0.15  # more than this share opted out -> pause
OPT_OUT_MIN_SAMPLE = 10  # fewer leads than this say nothing yet (one "no" out of two is not a trend)
QUALITY_OK = {"", "GREEN", "UNKNOWN", "NA"}  # "NA" is what Meta says about a number that has no rating yet  # Meta quality_rating of the agent's number; YELLOW, RED, FLAGGED... are not healthy
MAX_PAGES_HARD = 4  # the Free plan's page depth (100 results); never more, whatever the settings say
MAX_DAILY_CAP = 250  # Meta's first messaging tier is 250 business-started conversations per day
MAX_LOCATIONS = 12  # zones searched per account (each costs at least one page a day)
MAX_LOOKBACK_DAYS = 89  # the API accepts at most 90 days back

DEFAULTS = {
    "enabled": False,
    "location_id": None,
    "zone_name": "",
    "property_types": ["apartment", "house"],
    "min_price": None,
    "max_price": None,
    "daily_cap": None,  # None: every private seller found in the agent's zones (bounded by MAX_DAILY_CAP, the token budget and Meta's own limits)
    "operation": "sale",
    "since_days": 7,  # first run looks this far back; later runs start from the previous run's day
}

PROPERTY_TYPE_ES = {"apartment": "piso", "house": "casa", "studio": "estudio", "duplex": "dúplex", "penthouse": "ático"}
GENERIC_NAMES = {"particular", "anunciante", "propietario", "propietaria", "dueño", "dueña", "vendedor", "contacto", "privado", "n/a", "-"}


# ---------------------------------------------------------------- pure helpers (also used by scripts/casafari_yield.py)

def locations_for(cfg: dict) -> list[dict]:
    """The CASAFARI places to search: cfg["locations"] = [{"id", "name"}], or the single older location_id/zone_name."""
    out, seen = [], set()
    for x in cfg.get("locations") or []:
        try:
            lid = int(x["id"])
        except (KeyError, TypeError, ValueError):
            continue
        if lid not in seen:
            seen.add(lid)
            out.append({"id": lid, "name": str(x.get("name") or ""), **({"national": True, "province": x.get("province"), "stratum": x.get("stratum")} if x.get("national") else {})})
    if not out and cfg.get("location_id"):
        out.append({"id": int(cfg["location_id"]), "name": str(cfg.get("zone_name") or "")})
    return out[:max(1, int(cfg.get("max_locations") or MAX_LOCATIONS))]  # the agency account of flow B searches the zones of all its agents


def config_for(account: Account) -> dict:
    cfg = dict(DEFAULTS)
    cfg.update((account.settings or {}).get("prospecting") or {})
    return cfg


def spanish_phone(raw) -> str | None:
    """E.164 if it is a valid Spanish mobile (6, 7) or landline (8, 9); None for anything else, foreign numbers included."""
    p = normalize_phone(raw, "34")
    if not p or not p.startswith("+34") or len(p) != 12 or p[3] not in "6789":
        return None
    return p


def clean_name(raw) -> str:
    n = tidy_name(raw)
    return "" if n.strip().lower() in GENERIC_NAMES else n


def _num(v):
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def cross_portal_key(price, area, location_id):
    """The same flat on two portals has the same price, area and place. Without price or area we can't tell: no key."""
    p, a = _num(price), _num(area)
    if not p or not a or not location_id:
        return None
    return (round(p), round(a), int(location_id))


def mask_phone(p: str | None) -> str:
    """+34600100001 -> +34 6** *** *01 (for logs and the yield script: never print a full number)."""
    if not p:
        return "-"
    return f"{p[:3]} {p[3]}** *** *{p[-2:]}" if len(p) >= 6 else "***"


def _managed():
    from . import managed  # late: managed imports the engine, which imports this module
    return managed


def filter_listings(listings: list[dict], cfg: dict, since: date, *, seen: dict | None = None) -> tuple[list[dict], Counter]:
    """Returns (kept, skipped_by_reason). `kept` items are {"listing", "phone", "xkey"}. Filters first, then duplicates,
    so a copy without a phone never hides the copy that has one. `seen` (phones, urls, refs, xkeys) adds what we
    already have; it is updated in place."""
    seen = seen if seen is not None else {}
    for k in ("phones", "urls", "refs", "xkeys"):
        seen.setdefault(k, set())
    types = {t.lower() for t in (cfg.get("property_types") or [])}
    op = cfg.get("operation")
    lo, hi = _num(cfg.get("min_price")), _num(cfg.get("max_price"))
    kept, skipped = [], Counter()
    for x in listings:
        raw = (x.get("contact") or {}).get("phone")
        if not raw:
            skipped["no_phone"] += 1
            continue
        phone = spanish_phone(raw)
        if not phone:
            skipped["foreign_phone" if normalize_phone(raw, "34") else "invalid_phone"] += 1
            continue
        if op and x.get("operation") and x["operation"] != op:
            skipped["operation"] += 1
            continue
        if types and str(x.get("property_type") or "").lower() not in types:
            skipped["property_type"] += 1
            continue
        price = _num(x.get("price"))
        if (lo is not None or hi is not None) and price is not None and ((lo is not None and price < lo) or (hi is not None and price > hi)):
            skipped["price"] += 1
            continue
        if x.get("first_seen") and str(x["first_seen"])[:10] < since.isoformat():
            skipped["too_old"] += 1
            continue
        url, ref = x.get("url") or "", x.get("id") or ""
        xkey = cross_portal_key(x.get("price"), x.get("area"), x.get("location_id"))
        if phone in seen["phones"]:
            skipped["dup_phone"] += 1
            continue
        if (url and url in seen["urls"]) or (ref and ref in seen["refs"]):
            skipped["dup_url"] += 1
            continue
        if xkey and xkey in seen["xkeys"]:
            skipped["dup_cross_portal"] += 1
            continue
        seen["phones"].add(phone)
        if url:
            seen["urls"].add(url)
        if ref:
            seen["refs"].add(ref)
        if xkey:
            seen["xkeys"].add(xkey)
        kept.append({"listing": x, "phone": phone, "xkey": xkey})
    return kept, skipped


def expiry_date(today: date) -> date:
    """When a CASAFARI lead must be gone: the retention period, or 30 days after our CASAFARI account closed."""
    st = get_settings()
    exp = today + timedelta(days=st.prospecting_retention_days)
    if st.casafari_closed_on:
        exp = min(exp, date.fromisoformat(st.casafari_closed_on) + timedelta(days=30))
    return exp


def _pretty_zone(z: str) -> str:
    from .zones import pretty
    return ", ".join(pretty(p) for p in z.split(",")) if z else ""


def to_lead(item: dict, cfg: dict, today: date, zone: str = "") -> dict:
    """The standard lead dict for engine.ingest_lead, plus the `_source` facts (only what the lead needs)."""
    x = item["listing"]
    ptype = str(x.get("property_type") or "")
    return {
        "name": clean_name((x.get("contact") or {}).get("name")),
        "phone": item["phone"],
        "lead_type": "seller",
        "source": SOURCE,
        "source_ref": str(x.get("id") or ""),
        "listing_url": str(x.get("url") or ""),
        "zone": _pretty_zone(zone or cfg.get("zone_name") or ""),
        "price": _num(x.get("price")),
        "property_type": PROPERTY_TYPE_ES.get(ptype, ptype),
        "_source": {
            "provider": SOURCE,
            "listing_id": str(x.get("id") or ""),
            "portal": str(x.get("portal") or ""),
            "area": _num(x.get("area")),
            "location_id": x.get("location_id"),
            "lat": _num((x.get("coordinates") or {}).get("lat")) if isinstance(x.get("coordinates"), dict) else None,  # rounded by CASAFARI; code-only
            "lon": _num((x.get("coordinates") or {}).get("lon")) if isinstance(x.get("coordinates"), dict) else None,
            "first_seen": str(x.get("first_seen") or "")[:10],
            "expires": expiry_date(today).isoformat(),
        },
    }


def suppress_hash(phone: str) -> str:
    return hashlib.sha256(f"sparrow-suppress:{phone}".encode()).hexdigest()


# ---------------------------------------------------------------- DB side

def _local_today(account: Account) -> date:
    return to_local(utcnow(), account.timezone).date()


def _local_midnight_utc(account: Account, d: date) -> datetime:
    return to_utc_naive(datetime.combine(d, datetime.min.time(), tzinfo=ZoneInfo(account.timezone)))


def created_today(s, account: Account) -> int:
    start = _local_midnight_utc(account, _local_today(account))
    return s.execute(select(func.count(Lead.id)).where(Lead.account_id == account.id, Lead.source == SOURCE, Lead.created_at >= start)).scalar() or 0


def _since(s, account: Account, cfg: dict, today: date) -> date:
    """From the day of the previous run (listings published later that day are not missed), else since_days back."""
    floor = today - timedelta(days=MAX_LOOKBACK_DAYS)
    last = s.execute(select(Event).where(Event.account_id == account.id, Event.name == "prospect_run")
                     .order_by(Event.at.desc(), Event.id.desc()).limit(1)).scalar_one_or_none()
    back = today - timedelta(days=max(0, int(cfg.get("since_days") or 7)))
    d = (last.data or {}) if last else {}
    if d.get("complete") and d.get("until"):
        start = date.fromisoformat(d["until"])
    elif d.get("since"):  # cap reached, page limit or error: listings were left behind, so look again (not too far back)
        start = max(date.fromisoformat(d["since"]), back)
    else:
        start = back
    return max(start, floor)


def _seen_for(s, account: Account) -> dict:
    """What this account already has from CASAFARI (URLs, listing ids, flats), so a re-run adds nothing twice."""
    seen = {"phones": set(), "urls": set(), "refs": set(), "xkeys": set()}
    rows = s.execute(select(Lead.listing_url, Lead.source_ref, Lead.price, Lead.facts).where(Lead.account_id == account.id, Lead.source == SOURCE))
    for url, ref, price, facts in rows:
        if url:
            seen["urls"].add(url)
        if ref:
            seen["refs"].add(ref)
        src = (facts or {}).get("_source") or {}
        k = cross_portal_key(price, src.get("area"), src.get("location_id"))
        if k:
            seen["xkeys"].add(k)
    return seen


def _blocked_phones(s, account: Account, phones: list[str]) -> tuple[set, set]:
    """(already a lead of this account, opted out anywhere or on the suppression list)."""
    if not phones:
        return set(), set()
    existing = set(s.execute(select(Lead.phone).where(Lead.account_id == account.id, Lead.phone.in_(phones))).scalars())
    dnc = set(s.execute(select(Lead.phone).where(Lead.phone.in_(phones), Lead.do_not_contact.is_(True))).scalars())
    hashes = {(d or {}).get("sha256") for d in s.execute(select(Event.data).where(Event.name == "phone_suppressed")).scalars()}
    dnc |= {p for p in phones if suppress_hash(p) in hashes}
    return existing, dnc


def why_not(account: Account, cfg: dict) -> str | None:
    if (account.settings or {}).get("buyer"):
        return "buyer_only"  # flow B agents only receive leads; the agency (pool) account does the searching for all of them
    if not get_settings().prospecting_enabled:
        return "kill_switch"
    if (account.settings or {}).get("pool"):  # the shared number: nothing is searched (so nothing is queued) until it works and Meta approved the first message
        mg = _managed()
        if not mg.ready():
            return "managed_not_ready"
        if not mg.template_ready(mg.T.MANAGED_COLD_NAME):
            return "template_pending"
    if get_settings().casafari_mode != "live" and get_settings().whatsapp_mode == "live":
        return "fake_source_with_live_whatsapp"  # fixture numbers must never get real WhatsApps
    if not cfg.get("enabled"):
        return "disabled"
    if not locations_for(cfg):
        return "no_location"
    if account.status != "live":
        return "account_not_live"
    if L.lead_lang(account) != "es":
        return "not_spain"
    if not cfg.get("cold_body"):
        return "no_message"  # the agent writes the first message; nothing is pulled until there is one
    if cfg.get("cold_template_status") != "approved":
        return "template_pending"  # the agent's own first message waits for Meta's approval
    return None


def effective_cap(cfg: dict, now: datetime | None = None) -> int:
    """The agent's daily cap (none = every seller found, up to MAX_DAILY_CAP). With cfg["ramp"] the number starts slowly:
    3 a day for the first 3 days after cfg["confirmed_at"], 5 a day until day 7."""
    cap = MAX_DAILY_CAP if cfg.get("daily_cap") in (None, "") else max(0, min(int(cfg.get("daily_cap") or 0), MAX_DAILY_CAP))
    raw = cfg.get("confirmed_at") if cfg.get("ramp") else None  # the slow start is opt-in now (founder decision: every FSBO of the zones)
    if raw:
        try:
            days = ((now or utcnow()) - datetime.fromisoformat(str(raw)).replace(tzinfo=None)).days
        except ValueError:
            days = 0
        for limit_days, ramp_cap in RAMP:
            if days < limit_days:
                return min(cap, ramp_cap)
    return cap


# ---------------------------------------------------------------- auto-pause (never resumes by itself)

PAUSE_TEXT_AGENT = {  # what the agent reads after "necesita que revises algo:" (agent alerts use the agent's language)
    "quality": {
        "es": "tu prospección automática está en pausa porque WhatsApp marca la calidad de tu número como baja. Revisa tu número y escríbenos",
        "fr": "votre prospection automatique est en pause car WhatsApp juge la qualité de votre numéro trop basse. Vérifiez votre numéro et écrivez-nous",
        "en": "your automatic prospecting is paused because WhatsApp rates your number's quality as low. Check your number and write to us",
    },
    "opt_outs": {
        "es": "tu prospección automática está en pausa porque muchos propietarios han pedido no recibir más mensajes. Revisa el texto del primer mensaje y escríbenos",
        "fr": "votre prospection automatique est en pause car beaucoup de propriétaires ont demandé à ne plus recevoir de messages. Revoyez le premier message et écrivez-nous",
        "en": "your automatic prospecting is paused because many owners asked not to receive more messages. Review your first message and write to us",
    },
}
PAUSE_TEXT_OPS = {
    "quality": "Prospecting pausado: la calidad del número de WhatsApp no es buena",
    "opt_outs": "Prospecting pausado: más del 15% de los últimos propietarios pidió la baja",
    "source_credit": "Prospecting pausado: CASAFARI sin tokens (402). Recarga y reanuda a mano",
}


def wa_quality(s, account: Account) -> str:
    """The Meta quality rating of the agent's number as stored on the meta integration (`external["quality_rating"]`:
    GREEN / YELLOW / RED / FLAGGED ...). Read only: this module never calls Meta. Empty = unknown = healthy."""
    if (account.settings or {}).get("managed"):  # the shared number: one rating for every managed agent
        last = s.execute(select(Event).where(Event.name == "managed_quality").order_by(Event.id.desc())).scalars().first()
        return str((last.data or {}).get("rating") or "").strip().upper() if last else ""
    integ = s.execute(select(Integration).where(Integration.account_id == account.id, Integration.provider == "meta")).scalar_one_or_none()
    return str(((integ.external or {}) if integ else {}).get("quality_rating") or "").strip().upper()


def opt_out_rate(s, account: Account) -> tuple[int, int]:
    """(opted out, total) among the last OPT_OUT_WINDOW prospecting leads of the account (test leads excluded)."""
    rows = s.execute(select(Lead.do_not_contact).where(Lead.account_id == account.id, Lead.source == SOURCE, Lead.is_test.is_(False))
                     .order_by(Lead.id.desc()).limit(OPT_OUT_WINDOW)).scalars().all()
    return sum(1 for r in rows if r), len(rows)


def health_problem(s, account: Account) -> str | None:
    if wa_quality(s, account) not in QUALITY_OK:
        return "quality"
    out, total = opt_out_rate(s, account)
    if total >= OPT_OUT_MIN_SAMPLE and out / total > OPT_OUT_MAX_RATE:
        return "opt_outs"
    return None


def pause(s, account: Account, reason: str, *, tell_agent: bool) -> None:
    """Switch prospecting off for this account and say why ("quality" | "opt_outs" | "source_credit" | "operator").
    The operator gets an alert; the agent too when it is their number or text that caused it. Never resumes by itself."""
    from . import engine
    from . import templates as T

    cfg = dict((account.settings or {}).get("prospecting") or {})
    cfg.update({"enabled": False, "paused_reason": reason, "paused_at": utcnow().isoformat()})
    account.settings = {**(account.settings or {}), "prospecting": cfg}
    engine.log_event(s, "prospect_paused", account.id, reason=reason)
    log.warning("prospecting for account %s paused: %s", account.id, reason)
    if reason in PAUSE_TEXT_OPS:
        engine.alert_ops(s, account, T.OPS_NEEDS_HELP, [account.agent_name or "Un agente", "prospecting", account.personal_whatsapp or account.email or "-", PAUSE_TEXT_OPS[reason]])
    if tell_agent and reason in PAUSE_TEXT_AGENT:
        lang = L.lead_lang(account)
        engine.alert_agent(s, account, T.AGENT_ACTION_REQUIRED, [L.agent_hi(account), PAUSE_TEXT_AGENT[reason][lang]])


def tokens_spent_today(s, account: Account) -> int:
    start = _local_midnight_utc(account, _local_today(account))
    rows = s.execute(select(Event.data).where(Event.account_id == account.id, Event.name == "prospect_run", Event.at >= start)).scalars()
    return sum(int((d or {}).get("tokens") or 0) for d in rows)


def tokens_spent_all_today(s, account: Account) -> int:
    """Tokens every account together spent since this account's local midnight (the global cap)."""
    start = _local_midnight_utc(account, _local_today(account))
    rows = s.execute(select(Event.data).where(Event.name == "prospect_run", Event.at >= start)).scalars()
    return sum(int((d or {}).get("tokens") or 0) for d in rows)


# ---- several agents on the same zone: one pull, each owner to ONE agent (the founder's rule, with CASAFARI's written OK to share)
_PAGE_CACHE: dict = {}  # (place, operation, day) -> {"since", "pages": {cursor: page}, "at"}: in memory only, never stored (CASAFARI: no raw payloads kept)
CACHE_TTL = timedelta(hours=3)


def peers_by_location(s) -> dict[int, list[int]]:
    """For each CASAFARI place, the ids (sorted) of the enabled agents who chose it."""
    out: dict[int, list[int]] = {}
    for a in enabled_accounts(s):
        for loc in locations_for(config_for(a)):
            out.setdefault(int(loc["id"]), []).append(a.id)
    return {k: sorted(set(v)) for k, v in out.items()}


def assigned_agent(phone: str, agents: list[int]) -> int:
    """Which agent contacts this owner. Decided by the owner's number alone, so every agent's run reaches the same answer
    whatever the order they run in, and the owners split about evenly. One agent: always that one."""
    if len(agents) == 1:
        return agents[0]
    return agents[int(hashlib.sha256(f"owner:{phone}".encode()).hexdigest(), 16) % len(agents)]


def _cache_get(loc_id: int, operation, until: date, since: date, cursor):
    now = utcnow()
    for k in [k for k, v in _PAGE_CACHE.items() if now - v["at"] > CACHE_TTL]:
        del _PAGE_CACHE[k]
    e = _PAGE_CACHE.get((int(loc_id), operation or "", until.isoformat()))
    if e and e["since"] <= since and cursor in e["pages"]:
        return e["pages"][cursor]
    return None


def _cache_fetch(cl, loc_id: int, operation, until: date, since: date, cursor):
    """Really asks CASAFARI. A cursor only means something for the search it came from, so a continuation uses the cached search's own `since`."""
    key = (int(loc_id), operation or "", until.isoformat())
    e = _PAGE_CACHE.get(key)
    use_since = e["since"] if e and e["since"] <= since and cursor is not None else since
    page = cl.search(loc_id, use_since, until=until, operation=operation, cursor=cursor)
    if e is None or use_since < e["since"]:
        e = _PAGE_CACHE[key] = {"since": use_since, "pages": {}, "at": utcnow()}
    if use_since == e["since"]:
        e["pages"][cursor] = page
    return page


def _taken_elsewhere(s, account: Account, phones: list[str]) -> set:
    """Owners another agent of ours already has as a real (non-test) cold lead: nobody gets a second agent's message."""
    if not phones:
        return set()
    return set(s.execute(select(Lead.phone).where(Lead.phone.in_(phones), Lead.source == SOURCE, Lead.account_id != account.id, Lead.is_test.is_(False))).scalars())


def _pace_first_message(s, account: Account, lead: Lead, slot: datetime) -> datetime:
    """Spread the first messages of a run: this lead's job goes to `slot` (inside the allowed hours); returns the next slot."""
    when = next_allowed_time(account, slot, cold=True)
    job = s.execute(select(Job).where(Job.dedupe_key == f"first:{lead.id}", Job.status == "pending")).scalar_one_or_none()
    if job is not None:
        job.run_at = when
    return when + timedelta(seconds=max(0, int(get_settings().prospecting_send_interval_seconds)))


def run_for_account(s, account: Account, *, client=None) -> dict:
    """One prospecting run: every zone of the agent, every page up to the limits. Returns the counts it also logs as a
    `prospect_run` event (no phones or names in it)."""
    import time as _time

    from . import engine  # engine imports a lot; keep this module importable on its own

    cfg = config_for(account)
    off = why_not(account, cfg)
    if off:
        return {"ran": False, "reason": off}
    problem = health_problem(s, account)  # before spending a token
    if problem:
        pause(s, account, problem, tell_agent=True)
        return {"ran": False, "reason": "paused", "paused_reason": problem}
    st = get_settings()
    today = _local_today(account)
    since = _since(s, account, cfg, today)
    cap = effective_cap(cfg)
    room = cap - created_today(s, account)
    locs = locations_for(cfg)
    resume = cfg.get("resume_location_id")  # a run that stopped early (budget, error, cap) goes on from the zone it did not reach
    if resume and any(l["id"] == resume for l in locs):
        k = next(i for i, l in enumerate(locs) if l["id"] == resume)
        locs = locs[k:] + locs[:k]
    counts = {"ran": True, "fetched": 0, "created": 0, "searches": 0, "zones": len(locs), "skipped": Counter(), "since": since.isoformat(), "until": today.isoformat()}
    if room <= 0:
        counts["skipped"]["daily_cap_reached_before_fetch"] += 1
        return _finish(s, account, counts)

    cl = client or casafari.client()
    max_pages = max(1, min(int(st.prospecting_max_pages_per_run), MAX_PAGES_HARD))
    budget = min(max(0, int(st.prospecting_daily_token_budget)) - tokens_spent_today(s, account),
                 max(0, int(st.prospecting_global_daily_token_budget)) - tokens_spent_all_today(s, account))
    peers = peers_by_location(s)
    seen = _seen_for(s, account)
    slot = utcnow() + timedelta(seconds=int(st.first_message_delay))
    gap = max(0, int(st.casafari_min_interval_seconds))
    left_behind, stop, reached = False, False, None  # `reached`: the zone where an early stop happened
    for loc in locs:
        if stop:
            break
        reached = loc["id"]
        cursor = None
        agents = peers.get(int(loc["id"])) or [account.id]
        if account.id not in agents:
            agents = sorted(set(agents) | {account.id})
        shared = len(agents) > 1  # another agent has this place too: share the pull through the in-memory cache
        for _ in range(max_pages):
            page = _cache_get(loc["id"], cfg.get("operation") or None, today, since, cursor) if shared else None
            if page is None and budget < casafari.TOKENS_PER_SEARCH:  # the day's budget is spent: stop here, tomorrow's run looks again from the same day
                counts["budget_stop"] = True
                left_behind = stop = True
                break
            if page is not None:
                counts["cache_hits"] = counts.get("cache_hits", 0) + 1
            else:
                if counts["searches"] and gap:
                    _time.sleep(gap)  # the Free plan allows 6 searches a minute
                try:
                    if shared:
                        page = _cache_fetch(cl, loc["id"], cfg.get("operation") or None, today, since, cursor)
                    else:
                        page = cl.search(loc["id"], since, until=today, operation=cfg.get("operation") or None, cursor=cursor)
                except casafari.CasafariError as e:  # never retried by the queue: a retry would spend tokens again
                    counts["error"] = type(e).__name__
                    counts["error_status"] = e.status
                    log.warning("prospecting for account %s stopped: %s", account.id, e)
                    if e.status == 402:  # out of CASAFARI tokens: stop until the operator tops up and resumes
                        pause(s, account, "source_credit", tell_agent=False)
                    left_behind = stop = True
                    break
                counts["searches"] += 1
                budget -= casafari.TOKENS_PER_SEARCH
            listings = page.get("listings") or []
            counts["fetched"] += len(listings)
            kept, skipped = filter_listings(listings, cfg, since, seen=seen)
            counts["skipped"].update(skipped)
            existing, dnc = _blocked_phones(s, account, [k["phone"] for k in kept])
            elsewhere = _taken_elsewhere(s, account, [k["phone"] for k in kept])
            for item in kept:
                if item["phone"] in dnc:
                    counts["skipped"]["do_not_contact"] += 1
                    continue
                if item["phone"] in existing:
                    counts["skipped"]["already_lead"] += 1
                    continue
                if item["phone"] in elsewhere:
                    counts["skipped"]["other_agent_has_owner"] += 1
                    continue
                if assigned_agent(item["phone"], agents) != account.id:
                    counts["skipped"]["assigned_to_other_agent"] += 1  # the other agent's run takes this owner (same pull, one message per owner)
                    continue
                if room <= 0:
                    counts["skipped"]["daily_cap"] += 1
                    continue
                data = to_lead(item, cfg, today, loc["name"])
                src = data.pop("_source")
                if loc.get("national"):
                    src["area"], src["stratum"] = loc.get("province"), loc.get("stratum")  # the random pilot: no agent needs to want the place
                elif (account.settings or {}).get("pool") and not _managed().wanted_by_anyone(s, loc["id"], src.get("lat"), src.get("lon")):
                    counts["skipped"]["outside_agent_zones"] += 1  # inside the searched place but outside every area an agent drew
                    continue
                src["place_id"] = loc["id"]  # the place we searched: flow B offers the lead to the agents who chose it
                lead, res = engine.ingest_lead(s, account, data)
                if lead is None or res == "duplicate":
                    counts["skipped"]["already_lead"] += 1
                    continue
                lead.facts = {**(lead.facts or {}), "_source": src}
                slot = _pace_first_message(s, account, lead, slot)
                counts["created"] += 1
                room -= 1
            cursor = page.get("next")
            if room <= 0:
                left_behind = stop = True
                break
            if not cursor:
                break
        else:
            left_behind = True  # the page limit stopped this zone before its last page
        if cursor and not stop:
            left_behind = True
    # complete = we saw everything published in the window in every zone, so the next run can start from today
    counts["complete"] = "error" not in counts and not left_behind and not counts["skipped"].get("daily_cap")
    raw = dict((account.settings or {}).get("prospecting") or {})
    if stop and reached:
        raw["resume_location_id"] = reached
    else:
        raw.pop("resume_location_id", None)
    account.settings = {**(account.settings or {}), "prospecting": raw}
    return _finish(s, account, counts)


def _finish(s, account: Account, counts: dict) -> dict:
    counts["skipped"] = dict(counts["skipped"])
    counts["tokens"] = counts.get("searches", 0) * casafari.TOKENS_PER_SEARCH
    s.add(Event(name="prospect_run", account_id=account.id, data=counts))
    log.info("prospecting account %s: %s", account.id, counts)
    return counts


# ---------------------------------------------------------------- jobs

def enabled_accounts(s) -> list[Account]:
    return [a for a in s.execute(select(Account).where(Account.status == "live")).scalars() if why_not(a, config_for(a)) is None]


SCAN_EVERY = timedelta(minutes=30)  # cheap (no CASAFARI call): it only looks at whose daily pull is due


def poll_interval() -> timedelta:
    return SCAN_EVERY


def _not_before_run_hour(account: Account, when_utc: datetime) -> datetime:
    """The daily pull is never earlier than PROSPECTING_RUN_HOUR (local) on the day it runs."""
    local = to_local(when_utc, account.timezone)
    target = local.replace(hour=int(get_settings().prospecting_run_hour), minute=0, second=0, microsecond=0)
    return to_utc_naive(target) if local < target else when_utc


def schedule_prospecting(s) -> int:
    """Queue ONE `prospect` job a day for each enabled account: at the run hour (09:00 local by default), or at the next
    allowed time if that has passed, only if the account has not pulled yet today. Returns how many were queued."""
    if not get_settings().prospecting_enabled:
        return 0
    n, now = 0, utcnow()
    for a in enabled_accounts(s):
        if s.execute(select(Job.id).where(Job.type == "prospect", Job.account_id == a.id, Job.status.in_(("pending", "running")))).first():
            continue
        local_now = to_local(now, a.timezone)
        if local_now.hour < int(get_settings().prospecting_run_hour):
            continue  # early morning: today's pull is due at the run hour
        last = s.execute(select(Event.at).where(Event.account_id == a.id, Event.name == "prospect_run").order_by(Event.at.desc(), Event.id.desc()).limit(1)).scalar_one_or_none()
        if last and to_local(last, a.timezone).date() == local_now.date():
            continue  # already pulled today
        run_at = _not_before_run_hour(a, next_allowed_time(a, now, cold=True))
        key = f"prospect:{a.id}:{run_at:%Y-%m-%dT%H}"
        if s.execute(select(Job.id).where(Job.dedupe_key == key)).first() is None:
            jobs.schedule(s, "prospect", run_at, account_id=a.id, dedupe_key=key)
            n += 1
    return n


def apply_setup(s, account: Account, *, locations: list[dict], cold_body: str | None = None, daily_cap=None, acknowledged: bool = False) -> dict:
    """Set prospecting up for an account from the ops console: the agent's zones (CASAFARI places) and her first message. The
    agent must have accepted the risks (the operator confirms it, and the date is recorded as `ack_by`: operator). On if the
    account is live, else it switches on at go-live. Never overrides a pause. Returns {"ok": True, ...} or {"ok": False, "error"}."""
    from . import coldmsg, onboarding
    from .web import ACK_TEXT_VERSION

    if not acknowledged:
        return {"ok": False, "error": "La agente tiene que aceptar los riesgos."}
    locs = locations_for({"locations": locations})
    if not locs:
        return {"ok": False, "error": "Elige al menos una zona."}
    old = dict((account.settings or {}).get("prospecting") or {})
    lang = L.lead_lang(account)
    body = (cold_body or old.get("cold_body") or coldmsg.default_body(lang)).strip()
    problems, _ = coldmsg.validate(body)
    if problems:
        return {"ok": False, "error": "El primer mensaje no es válido: " + ", ".join(problems)}
    now_iso = utcnow().isoformat()
    new = {**old, "locations": locs, "location_id": locs[0]["id"], "zone_name": ", ".join(l["name"] for l in locs if l["name"])[:200],
           "daily_cap": daily_cap, "cold_body": body, "decided_at": old.get("decided_at") or now_iso, "ack_at": now_iso,
           "ack_text_version": ACK_TEXT_VERSION, "ack_by": "operator"}
    if body != old.get("cold_body"):
        new["cold_version"] = max(int(old.get("cold_version") or 0), int((old.get("cold_next") or {}).get("version") or 0)) + 1
        new["cold_next"] = None
        new["cold_template_status"] = "pending"
    paused = bool(old.get("paused_reason"))
    if paused:
        new["enabled"] = False
    elif account.status == "live":
        new.update({"enabled": True, "enable_when_live": False, "confirmed_at": old.get("confirmed_at") or now_iso})
    else:
        new.update({"enabled": False, "enable_when_live": True})
    account.settings = {**(account.settings or {}), "prospecting": new}
    s.flush()
    s.add(Event(name="prospecting_setup", account_id=account.id, data={"by": "operator", "zones": len(locs)}))
    if new.get("cold_template_status") == "pending":
        onboarding.submit_cold_template(s, account)  # no-op until WhatsApp is connected; connect submits it then
    return {"ok": True, "enabled": bool(new.get("enabled")), "paused": paused, "zones": [l["name"] for l in locs]}


@jobs.handler("prospect_scan")
def job_prospect_scan(s, job):
    nxt = utcnow() + poll_interval()
    jobs.schedule(s, "prospect_scan", nxt, dedupe_key=f"prospect_scan:{nxt:%Y-%m-%dT%H:%M}")
    if get_settings().prospecting_enabled:
        from . import quality  # fresh Meta quality rating of each agent's number, so the auto-pause sees it
        quality.refresh_prospecting_accounts(s, enabled_accounts(s))
    from . import pilot

    pilot.daily_refresh(s)  # the national pilot's own stop rules, and today's places
    schedule_prospecting(s)


def activate_if_requested(s, account: Account) -> bool:
    """At go-live: switch prospecting on if the agent asked for it (and accepted the risks) during onboarding."""
    cfg = dict((account.settings or {}).get("prospecting") or {})
    if not cfg.get("enable_when_live") or cfg.get("paused_reason") or not cfg.get("ack_at") or not cfg.get("location_id") or not cfg.get("cold_body"):
        return False
    cfg.update({"enabled": True, "enable_when_live": False, "confirmed_at": utcnow().isoformat()})
    account.settings = {**(account.settings or {}), "prospecting": cfg}
    s.add(Event(name="prospecting_activated", account_id=account.id, data={"by": "go_live"}))
    return True


@jobs.handler("prospect")
def job_prospect(s, job):
    account = s.get(Account, job.account_id)
    if account is None:
        return
    if not in_allowed_hours(account, cold=True):  # fetch only when the first message can follow right away
        job.status = "pending"
        job.run_at = next_allowed_time(account, utcnow(), cold=True)
        return
    try:
        run_for_account(s, account)
    except Exception as e:  # a retry would pay CASAFARI again for the same pull: log it, the next scan tries again
        log.exception("prospect run failed for account %s", account.id)
        s.add(Event(name="prospect_error", account_id=account.id, data={"error": type(e).__name__}))


# ---------------------------------------------------------------- cleanup (CASAFARI storage limit)

def _expires(lead: Lead) -> date:
    src = (lead.facts or {}).get("_source") or {}
    try:
        exp = date.fromisoformat(src["expires"])
    except (KeyError, TypeError, ValueError):
        exp = lead.created_at.date() + timedelta(days=get_settings().prospecting_retention_days)
    closed = get_settings().casafari_closed_on
    if closed:
        exp = min(exp, date.fromisoformat(closed) + timedelta(days=30))
    return exp


def delete_lead(s, lead: Lead) -> None:
    """Remove a lead with its chat, jobs, AI turns and meeting (events keep their numbers but lose the link)."""
    for model in (Message, Job, LlmTurn, Meeting):
        s.execute(delete(model).where(model.lead_id == lead.id))
    s.execute(update(Event).where(Event.lead_id == lead.id).values(lead_id=None))
    s.delete(lead)


def cleanup_expired(s) -> dict:
    """CASAFARI leads past their date: deleted if they never answered (an opted-out number stays only as a hash, so
    nobody contacts it again). If the owner answered, the conversation is now the agent's own: we keep the lead but
    drop what came from CASAFARI (listing URL, listing id, source facts)."""
    today = utcnow().date()
    out = {"deleted": 0, "stripped": 0}
    for lead in s.execute(select(Lead).where(Lead.source == SOURCE)).scalars().all():
        if _expires(lead) >= today:
            continue
        booked = s.execute(select(Meeting.id).where(Meeting.lead_id == lead.id)).first() is not None
        if lead.has_replied or booked:
            if lead.listing_url or lead.source_ref or "_source" in (lead.facts or {}):
                lead.listing_url = ""
                lead.source_ref = ""
                lead.facts = {k: v for k, v in (lead.facts or {}).items() if k != "_source"}
                out["stripped"] += 1
            continue
        if lead.do_not_contact:
            s.add(Event(name="phone_suppressed", data={"sha256": suppress_hash(lead.phone)}))
        for model in (Message, Job, LlmTurn, Meeting):
            s.execute(delete(model).where(model.lead_id == lead.id))
        s.execute(update(Event).where(Event.lead_id == lead.id).values(lead_id=None))
        s.delete(lead)
        out["deleted"] += 1
    if out["deleted"] or out["stripped"]:
        s.add(Event(name="source_cleanup", data=out))
    return out


@jobs.handler("source_cleanup")
def job_source_cleanup(s, job):
    nxt = utcnow() + timedelta(days=1)
    jobs.schedule(s, "source_cleanup", nxt, dedupe_key=f"source_cleanup:{nxt:%Y-%m-%d}")
    cleanup_expired(s)
