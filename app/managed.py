"""Flow B, "Sparrow lo gestiona": Sparrow acts as an AI-native agency that works with local agents.

- ONE pool account (settings["pool"]) owns every conversation: it prospects the union of the zones the agents chose and talks to the owners from the
  shared Sparrow number (MANAGED_*), under the agency name MANAGED_BRAND_NAME. It says it is a virtual assistant (G13) and never names an agent.
- Each agent is a BUYER account (settings["buyer"]): name, agency, mobile and zones. Nothing to connect: no Meta, no Google, no card.
- When an owner agrees to a valuation and gives the hours that suit them, the assistant calls submit_lead: the lead is offered by WhatsApp (from the
  Sparrow alert number, with "Lo quiero" / "No, gracias" buttons) to every buyer of that zone. The first to accept gets the owner's details, is billed
  (Event "lead_sold"), and the AI steps out. Nobody else sees the owner. A lead nobody takes in MANAGED_OFFER_HOURS is reported to the operator.
Flow A (the agent's own number, `account.settings` without "managed") is untouched.
"""
from __future__ import annotations

import logging
import re
import threading
from datetime import timedelta

from sqlalchemy import select, update

from . import coldmsg, jobs, templates as T
from . import lang as L
from .config import get_settings
from .db import utcnow
from .engine import alert_ops, cold_privacy_url, first_name, is_buyer, is_pool, log_event, managed_wa, send_to_lead, sparrow_wa
from .guards import normalize_phone, tidy_name
from . import zones as zones_mod
from .models import Account, Event, Lead, Message
from .whatsapp import WhatsAppError

log = logging.getLogger("sparrow.managed")
LANG = "es"  # managed agents start in Spain, in Spanish
MAX_ZONES = 12  # per agent
_locks: dict[int, threading.Lock] = {}


_SAFE = re.compile(r"[^\w .,&'’\-ºª]", re.U)
_LINK = re.compile(r"(https?://|www\.)\S*", re.I)


def clean_text(text: str, n: int) -> str:
    """Free text typed by an agent that an owner will read: letters, digits and a few signs only (no links, no markup), one line."""
    return " ".join(_SAFE.sub(" ", _LINK.sub(" ", str(text or ""))).split())[:n]


OFFER_CHOICES = ("cert", "report")  # flow A: what an agent can promise the owners they write to (free energy certificate, written valuation report)


def clean_offers(offers) -> list[str]:
    return [o for o in OFFER_CHOICES if isinstance(offers, list) and o in offers]


def brand() -> str:
    return (get_settings().managed_brand_name or "").strip() or "Sparrow AI"


def ready() -> bool:
    st = get_settings()
    return bool(st.managed_enabled and (st.whatsapp_mode == "fake" or (st.managed_phone_number_id and st.managed_wa_token and st.managed_waba_id)))


# ---------------------------------------------------------------- accounts

def shared_cold_cfg(lang: str = LANG) -> dict:
    body = coldmsg.MANAGED_BODY[lang]
    return {"cold_body": body, "cold_version": 1, "cold_template_status": "approved", "cold_template_reason": "",
            "cold_submitted": {"version": 1, "lang": lang, "body": body, "privacy_url": cold_privacy_url(), "footer_v": 2}}


def _pilot_cap(pool: Account):
    """The pool's daily cap: the national pilot's while it is armed and inside its dates (ensure_pool runs on every admin page view: it must not undo it), else none."""
    from . import pilot

    return int(pilot.cfg(pool)["daily_cap"]) if pilot.is_active(pool) else None


def ensure_pool(s) -> Account:
    """The agency account that owns every conversation (created on first use; the brand name follows MANAGED_BRAND_NAME)."""
    pool = next((a for a in s.execute(select(Account).order_by(Account.id)).scalars() if is_pool(a)), None)
    ops = normalize_phone(get_settings().ops_whatsapp) or ""
    if pool is None:
        pool = Account(status="live", onboarding_step="done", city="Zaragoza", settings={"managed": True, "pool": True, "lang": LANG})
        s.add(pool)
    pool.agent_name = pool.agency = brand()
    pool.personal_whatsapp = ops  # a handoff from an owner goes to the operator
    pr = dict((pool.settings or {}).get("prospecting") or {})
    pr = {**shared_cold_cfg(), **pr, "enabled": pr.get("enabled", True), "daily_cap": _pilot_cap(pool), "max_locations": 60, "ack_at": pr.get("ack_at") or utcnow().isoformat(),
          "ack_by": "operator", "decided_at": pr.get("decided_at") or utcnow().isoformat(), "confirmed_at": pr.get("confirmed_at") or utcnow().isoformat()}
    pool.settings = {**(pool.settings or {}), "prospecting": pr}
    s.flush()
    return pool


def sync_pool_locations(s) -> list[dict]:
    """The pool searches the union of the buyers' zones (one pull per place, shared by everyone)."""
    pool = ensure_pool(s)
    seen: dict[int, dict] = {}
    for a in s.execute(select(Account).order_by(Account.id)).scalars():
        if is_buyer(a) and a.status == "live":
            for z in (a.settings or {}).get("zones") or []:
                seen.setdefault(int(z["id"]), {"id": int(z["id"]), "name": str(z.get("name") or "")})
    from . import pilot  # the random national pilot adds today's places (only while it is armed and inside its dates)

    locs = list(seen.values())
    known = {l["id"] for l in locs}
    nat = [l for l in pilot.todays_locations(s, pool) if l["id"] not in known]
    locs += nat
    pr = dict((pool.settings or {}).get("prospecting") or {})
    pr.update({"locations": locs, "location_id": locs[0]["id"] if locs else None, "zone_name": ", ".join(l["name"] for l in locs)[:200],
               "daily_cap": int(pilot.cfg(pool)["daily_cap"]) if pilot.is_active(pool) else None})
    pool.settings = {**(pool.settings or {}), "prospecting": pr}
    return locs


class DuplicateBuyer(ValueError):
    """The mobile already belongs to an agent (the first sign-up is never edited by a second one)."""


def create_buyer(s, *, name: str, agency: str, phone: str, zones: list[dict], email: str = "", approved: bool = False, update_existing: bool = False,
                 areas: list[dict] | None = None, waitlist: list[str] | None = None) -> Account:
    """An agent. `zones` = [{"id": CASAFARI place id, "name": ...}]. Raises ValueError with a message for the agent.
    Not live until the operator approves (nobody gets owners' phones just by typing a number) unless `approved` (the operator creates them) or
    MANAGED_AUTO_APPROVE is on. A second sign-up with the same mobile never edits the first one."""
    p = normalize_phone(phone)
    if not p:
        raise ValueError("El móvil no es válido")
    name, agency = clean_text(name, 80), clean_text(agency, 80)
    if not name:
        raise ValueError("Falta tu nombre")
    clean = []
    for z in zones or []:
        try:
            clean.append({"id": int(z["id"]), "name": str(z.get("name") or "")[:120]})
        except (KeyError, TypeError, ValueError):
            continue
    clean = list({z["id"]: z for z in clean}.values())[:MAX_ZONES]
    drawn = []  # areas drawn on the map: {"name", "polygon", "place": {"id", "name"}}; the place is searched, the polygon decides who gets which lead
    for a in (areas or [])[:zones_mod.MAX_AREAS]:
        poly = zones_mod.clean_polygon(a.get("polygon")) if isinstance(a, dict) else None
        place = a.get("place") if isinstance(a, dict) else None
        if poly is None or not isinstance(place, dict) or not isinstance(place.get("id"), int):
            continue
        drawn.append({"name": clean_text(a.get("name") or "Mi zona", 60) or "Mi zona", "polygon": poly, "place_id": int(place["id"])})
        if not any(z["id"] == place["id"] for z in clean):
            clean.append({"id": int(place["id"]), "name": str(place.get("name") or "")[:120], "geo": True})  # only the polygon's part of this place
    clean = clean[:MAX_ZONES]
    wait = [clean_text(w, 80) for w in (waitlist or []) if clean_text(w, 80)][:MAX_ZONES]  # zones we cannot search yet: the agent is told when we open there
    if not clean and not wait:
        raise ValueError("Elige al menos una zona")
    existing = next((a for a in s.execute(select(Account).where(Account.personal_whatsapp == p)).scalars() if is_buyer(a)), None)
    if existing is not None:
        if update_existing:  # only the operator edits an existing agent
            existing.agent_name, existing.agency = name, agency
            existing.settings = {**(existing.settings or {}), "zones": clean, "areas": drawn}
            sync_pool_locations(s)
            return existing
        raise DuplicateBuyer("Ese móvil ya está registrado. Si quieres cambiar tus zonas, escríbenos.")
    live = approved or bool(get_settings().managed_auto_approve)
    acc = Account(agent_name=name, agency=agency, city="Zaragoza", email=(email or "").strip()[:200], personal_whatsapp=p,
                  status="live" if live else "onboarding", onboarding_step="done", settings={"managed": True, "buyer": True, "lang": LANG, "zones": clean, "areas": drawn, "waitlist": wait, "terms_at": utcnow().isoformat()})
    s.add(acc)
    s.flush()
    log_event(s, "buyer_created", acc.id, zones=len(clean), approved=live)
    sync_pool_locations(s)
    if not live:
        pool = ensure_pool(s)
        alert_ops(s, pool, T.OPS_NEEDS_HELP, [name, "alta de agente" + (f" (sin cubrir aún: {', '.join(wait)[:60]})" if wait else ""), p, "Aprueba en /admin/managed"])
    return acc


def approve_buyer(s, account_id: int) -> bool:
    acc = s.get(Account, account_id)
    if acc is None or not is_buyer(acc):
        return False
    acc.status = "live"
    log_event(s, "buyer_approved", acc.id)
    sync_pool_locations(s)
    return True


# ---------------------------------------------------------------- templates (once, on the shared WABA)

def shared_templates() -> list:
    return [T.managed_cold(LANG, cold_privacy_url()), *T.MANAGED_NUDGES, T.MANAGED_WAITING]


_TPL_CACHE: dict = {"at": 0.0, "status": {}}


def template_ready(name: str) -> bool:
    """Is this shared template approved at Meta? (cached 10 minutes). A follow-up whose template is not approved is never sent: it would fail."""
    import time

    if get_settings().whatsapp_mode == "fake":
        return True
    if time.time() - _TPL_CACHE["at"] > 600:
        st = template_statuses()
        if st:  # a failed lookup keeps the last answer (and tries again at the next send)
            _TPL_CACHE.update(at=time.time(), status=st)
    return (_TPL_CACHE["status"].get(name) or "").upper() == "APPROVED"


def nudge(s, n: int, lead: Lead):
    """(template, values) for follow-up n (2 or 3) of the cold funnel, or None while Meta has not approved it. No money and no promises: the gift is
    education (advice on exclusives, then the list of papers needed to sell)."""
    st = get_settings()
    name = first_name(tidy_name(lead.name)) or L.text("greeting_fallback", LANG)
    zone = _zone_text(lead.zone) if lead.zone else "tu zona"
    if n == 2:
        tpl, values = T.MANAGED_NUDGE_2, [name, zone]
    else:
        tpl, values = T.MANAGED_NUDGE_3, [name, zone]
    return (tpl, values) if template_ready(tpl.name) else None


def subscribe_shared_number() -> str:
    """Makes Meta send the shared number's messages (owners' replies, delivery status) to our webhook. Safe to repeat."""
    from .whatsapp import subscribe_app_to_waba

    st = get_settings()
    if st.whatsapp_mode == "fake":
        return "ok (fake)"
    if not (st.managed_waba_id and st.managed_wa_token):
        return "faltan MANAGED_WABA_ID / MANAGED_WA_TOKEN"
    try:
        subscribe_app_to_waba(st.managed_waba_id, st.managed_wa_token)
        return "ok"
    except WhatsAppError as e:
        return f"Meta dice: {str(e)[:120]}"


def submit_shared_templates() -> list[dict]:
    wa = managed_wa()
    rows = []
    for tpl in shared_templates():
        try:
            r = wa.create_template(tpl, language=LANG)
            rows.append({"name": tpl.name, "ok": True, "status": r.get("status", "")})
        except WhatsAppError as e:
            rows.append({"name": tpl.name, "ok": False, "error": str(e)[:200]})
    return rows


def template_statuses() -> dict[str, str]:
    try:
        return {t["name"]: t.get("status", "") for t in managed_wa().list_templates()}
    except WhatsAppError:
        return {}


# ---------------------------------------------------------------- offers

def _covers(buyer: Account, place_ids: set[int], lat, lon) -> bool:
    """Does this agent want a lead found in one of these places at this point? A whole place (chosen by name) takes everything in it; a place that only
    came from a drawn area takes the listings whose coordinates fall inside one of the drawn polygons (no coordinates: the place decides)."""
    st = buyer.settings or {}
    for z in st.get("zones") or []:
        try:
            zid = int(z["id"])
        except (KeyError, TypeError, ValueError):
            continue
        if zid not in place_ids:
            continue
        if not z.get("geo") or lat is None or lon is None:
            return True
        if any(int(a.get("place_id") or 0) == zid and zones_mod.inside(lat, lon, a.get("polygon") or []) for a in st.get("areas") or []):
            return True
    return False


def buyers_for_place(s, *place_ids, lat=None, lon=None) -> list[Account]:
    """The agents who want a lead found in any of these places (the one we searched and the listing's own), at this point if we know it."""
    wanted = {int(p) for p in place_ids if p is not None}
    if not wanted:
        return []
    return [a for a in s.execute(select(Account).order_by(Account.id)).scalars() if is_buyer(a) and a.status == "live" and _covers(a, wanted, lat, lon)]


def wanted_by_anyone(s, place_id: int, lat, lon) -> bool:
    """Used while searching: is there an agent for this listing? (Nothing is messaged to an owner no agent wants.)"""
    return bool(buyers_for_place(s, place_id, lat=lat, lon=lon))


def zone_rate(s, lead: Lead) -> int | None:
    """An explicit rate the operator set for the lead's zone (pool settings["zone_prices"], {CASAFARI place id: euros}), else None."""
    src = (lead.facts or {}).get("_source") or {}
    pool = s.get(Account, lead.account_id)
    table = ((pool.settings or {}).get("zone_prices") or {}) if pool is not None else {}
    for key in (src.get("place_id"), src.get("location_id")):
        try:
            if key is not None and int(table.get(str(key)) or 0) > 0:
                return int(table[str(key)])
        except (TypeError, ValueError):
            continue
    return None


def zone_price(s, lead: Lead) -> int:  # kept for older callers and tests: the zone's rate, else the default price
    return zone_rate(s, lead) or int(get_settings().managed_lead_price_eur)


def formula_price(asking) -> int | None:
    """0.17% of the asking price, at least 50 EUR, to the nearest 10 EUR, no cap. None when the listing has no price."""
    try:
        asking = float(asking)
    except (TypeError, ValueError):
        return None
    if asking <= 0:
        return None
    st = get_settings()
    step = max(1, int(st.managed_price_round_eur))
    raw = asking * float(st.managed_price_rate)
    return max(int(st.managed_price_floor_eur), int(raw / step + 0.5) * step)


def price_breakdown(s, buyer: Account, lead: Lead) -> dict:
    """What this agent pays for this lead and WHY (kept on the offer and sale events: the data for dynamic pricing later). Order: the agent's own fixed
    price, the operator's rate for the zone, the formula on the asking price, the default price when the listing has no price."""
    st = get_settings()
    asking = float(lead.price) if lead.price else None
    computed = formula_price(asking)
    out = {"asking": asking, "rate": float(st.managed_price_rate), "computed": computed, "floor": int(st.managed_price_floor_eur)}
    custom = (buyer.settings or {}).get("lead_price")
    zone = zone_rate(s, lead)
    if custom:
        out.update(source="agent_override", price=int(custom))
    elif int(st.managed_promo_leads) > 0 and len(s.execute(select(Event.id).where(Event.name == "lead_sold", Event.account_id == buyer.id)).all()) < int(st.managed_promo_leads):
        out.update(source="promo", price=int(st.managed_promo_price_eur))
    elif zone:
        out.update(source="zone", price=zone)
    elif computed is not None:
        out.update(source="formula", price=computed)
    else:
        out.update(source="default", price=int(st.managed_lead_price_eur))
    return out


def price_for(s, buyer: Account, lead: Lead) -> int:
    """What this agent pays for this lead. Fixed when the offer is sent (see offered_price), so the agent pays what the button showed."""
    return int(price_breakdown(s, buyer, lead)["price"])


def offered_breakdown(s, buyer: Account, lead: Lead) -> dict:
    """The breakdown in the offer this agent received (never a different one at the moment of accepting); computed now if there is no offer event."""
    for e in s.execute(select(Event).where(Event.name == "lead_offer", Event.account_id == buyer.id, Event.lead_id == lead.id).order_by(Event.id.desc())).scalars():
        d = dict(e.data or {})
        if "price" in d:
            return {k: d.get(k) for k in ("asking", "rate", "computed", "floor", "source", "price")}
    return price_breakdown(s, buyer, lead)


def offered_price(s, buyer: Account, lead: Lead) -> int:
    return int(offered_breakdown(s, buyer, lead)["price"])


def _zone_text(zone) -> str:
    from .zones import pretty
    return pretty(zone) if zone else "tu zona"


def _property_label(lead: Lead) -> str:
    bits = [L.property_word(lead.property_type, LANG) if lead.property_type else "vivienda"]
    if lead.price:
        bits.append(f"{lead.price:,.0f} €".replace(",", "."))
    return ", ".join(bits)


def dispatch_offers(s, lead: Lead) -> dict:
    """The owner agreed and gave their hours: offer the lead to every agent of the zone."""
    pool = s.get(Account, lead.account_id)
    src = (lead.facts or {}).get("_source") or {}
    place = src.get("place_id")
    buyers = buyers_for_place(s, place, src.get("location_id"), lat=src.get("lat"), lon=src.get("lon"))
    lead.status = "qualified"
    jobs.cancel(s, lead.id, ["followup", "mark_no_reply", "chase"])
    log_event(s, "lead_qualified", pool.id, lead.id, buyers=len(buyers))
    if lead.is_test:
        return {"offered": 0, "test": True}
    jobs.schedule(s, "owner_waiting", utcnow() + timedelta(hours=WAITING_NOTICE_HOURS), lead_id=lead.id, account_id=pool.id, dedupe_key=f"owner_waiting:{lead.id}")
    if not buyers:
        lead.status = "no_buyer"
        alert_ops(s, pool, T.OPS_NEEDS_HELP, [brand(), "lead sin agente", lead.phone, f"Nadie tiene la zona {lead.zone or place}"])
        return {"offered": 0}
    n = 0
    for b in buyers:
        if send_offer(s, b, lead):
            n += 1
    jobs.schedule(s, "offer_expire", utcnow() + timedelta(hours=int(get_settings().managed_offer_hours)), lead_id=lead.id, account_id=pool.id,
                  dedupe_key=f"offer_expire:{lead.id}")
    return {"offered": n}


WAITING_NOTICE_HOURS = 48  # the owner was told "24 to 48 hours": after that, a polite message (and you are told)


@jobs.handler("owner_waiting")
def job_owner_waiting(s, job):
    """48 h after the owner said yes: still no agent -> one polite message to the owner and an alert to the operator. Never twice, never to a sold lead."""
    from .guards import next_allowed_time

    lead = s.get(Lead, job.lead_id)
    if lead is None or lead.status not in ("no_buyer", "qualified", "unsold") or lead.do_not_contact or lead.human_owned or (lead.facts or {}).get("_waiting_notice"):
        return
    pool = s.get(Account, lead.account_id)
    if not template_ready(T.MANAGED_WAITING.name):
        log_event(s, "owner_waiting_skipped", pool.id, lead.id, reason="template_not_approved")
        return
    ok, why = can_contact_followup(pool, lead)
    if why == "outside_hours":
        job.status = "pending"
        job.run_at = next_allowed_time(pool, utcnow(), cold=True)
        return
    name = first_name(tidy_name(lead.name)) or L.text("greeting_fallback", LANG)
    if ok and send_to_lead(s, pool, lead, kind="followup", template=T.MANAGED_WAITING, values=[name]):
        lead.facts = {**(lead.facts or {}), "_waiting_notice": True}  # code-only: once
        log_event(s, "owner_waiting_notice", pool.id, lead.id)
    alert_ops(s, pool, T.OPS_NEEDS_HELP, [brand(), "lead sin agente 48 h", lead.phone, f"Nadie cogió el lead de {_zone_text(lead.zone)}: ver /admin/nobuyer"])


def can_contact_followup(pool: Account, lead: Lead) -> tuple[bool, str]:
    from .guards import can_contact

    return can_contact(pool, lead, kind="followup")


def send_offer(s, buyer: Account, lead: Lead) -> bool:
    wa = sparrow_wa()
    if wa is None or not buyer.personal_whatsapp:
        log_event(s, "offer_not_sent", buyer.id, lead.id, reason="no_number")
        return False
    bd = price_breakdown(s, buyer, lead)
    price = bd["price"]
    values = [first_name(tidy_name(buyer.agent_name)) or "hola", _zone_text(lead.zone), _property_label(lead), str(price)]
    try:
        wid = wa.send_template(buyer.personal_whatsapp, T.LEAD_OFFER, values, language=LANG)
    except WhatsAppError as e:
        log_event(s, "offer_not_sent", buyer.id, lead.id, reason=str(e)[:150])
        return False
    s.add(Message(account_id=buyer.id, direction="out", sender="system", type="template", text=T.LEAD_OFFER.render(values, LANG),
                  template_name=T.LEAD_OFFER.name, wa_message_id=wid, status="sent"))
    log_event(s, "lead_offer", buyer.id, lead.id, wamid=wid, **bd)
    return True


_ACCEPT = re.compile(r"^\s*(lo quiero|quiero|acepto|me lo quedo)\s*[.!]*\s*$", re.I)  # the whole message, explicit words: a loose phrase must never buy a lead
_DECLINE = re.compile(r"^\s*(no|no,? gracias|paso)\s*[.!]*\s*$", re.I)


def _open_offers(s, buyer: Account) -> list[Event]:
    rows = s.execute(select(Event).where(Event.name == "lead_offer", Event.account_id == buyer.id).order_by(Event.id.desc())).scalars().all()
    closed = {e.lead_id for e in s.execute(select(Event).where(Event.name.in_(("lead_sold", "lead_declined")), Event.account_id == buyer.id)).scalars()}
    return [e for e in rows if e.lead_id not in closed]


def handle_agent_reply(s, buyer: Account, text: str, context_id: str | None, reply) -> str | None:
    """An agent answered the Sparrow number. Returns what happened, or None when this is not about a lead offer. `reply(text)` sends free text back."""
    if not is_buyer(buyer):
        return None
    t = (text or "").strip()
    wants, refuses = bool(_ACCEPT.match(t)), bool(_DECLINE.match(t))
    if not (wants or refuses):
        return None
    offers = _open_offers(s, buyer)
    if context_id:  # a button answers ONE specific offer; if that one is closed, nothing else is touched
        offer = next((e for e in offers if (e.data or {}).get("wamid") == context_id), None)
        if offer is None:
            known = any((e.data or {}).get("wamid") == context_id for e in s.execute(select(Event).where(Event.name == "lead_offer", Event.account_id == buyer.id)).scalars())
            if known:
                reply("Ese lead ya está cerrado. Te avisamos con el siguiente de tu zona.")
                return "closed"
            return None  # an answer to some other message
    else:
        offer = offers[0] if offers else None
    if offer is None:
        if wants:
            reply("Ahora mismo no tienes ningún lead pendiente de aceptar. Te avisamos en cuanto haya uno en tu zona.")
            return "no_offer"
        return None
    lead = s.get(Lead, offer.lead_id)
    if refuses:
        log_event(s, "lead_declined", buyer.id, lead.id, **offered_breakdown(s, buyer, lead))
        reply("Vale, sin problema. Te escribiremos cuando haya otro en tu zona.")
        return "declined"
    return accept_offer(s, buyer, lead, reply)


def accept_offer(s, buyer: Account, lead: Lead, reply) -> str:
    lock = _locks.setdefault(lead.id, threading.Lock())
    with lock:  # first come, first served (the conditional UPDATE below also holds across several processes)
        s.refresh(lead)
        if lead.do_not_contact:
            reply("El propietario ha pedido que no le contacten, así que este lead ya no está disponible.")
            return "late"
        bd = offered_breakdown(s, buyer, lead)
        price = int(bd["price"])
        won = s.execute(update(Lead).where(Lead.id == lead.id, Lead.status == "qualified").values(status="sold", human_owned=True)).rowcount
        if not won:
            reply("Ese lead ya lo ha cogido otro agente. Te avisamos con el siguiente de tu zona.")
            return "late"
        s.refresh(lead)
        jobs.cancel(s, lead.id, ["ai_turn", "followup", "mark_no_reply", "offer_expire", "chase"])  # the AI is out: the agent takes it by phone
        log_event(s, "lead_sold", buyer.id, lead.id, zone=lead.zone, owner_account=lead.account_id, accepted=True, **{**bd, "price": price})
        s.commit()  # sold is sold: never lose (or repeat) it
    facts = {k: v for k, v in (lead.facts or {}).items() if not str(k).startswith("_")}
    extra = "; ".join(f"{k}: {v}" for k, v in facts.items() if k not in ("availability", "address") and v)
    lines = [f"✅ Es tuyo, {first_name(tidy_name(buyer.agent_name)) or ''}".strip(),
             f"{lead.name or 'Propietario'} · {lead.phone}",
             f"{_property_label(lead)} en {lead.zone or 'tu zona'}" + (f" · {facts['address']}" if facts.get("address") else ""),
             f"Horarios que ha dado: {facts.get('availability') or 'sin indicar: pregúntale'}"]
    if extra:
        lines.append(extra)
    lines.append(f"Llámale tú: ya sabe que le contactará un agente de la zona. Precio: {price} € (se factura a fin de mes).")
    pool = s.get(Account, lead.account_id)
    try:
        reply("\n".join(lines))
    except Exception as e:  # the sale stands: the operator passes the details on by hand
        log.warning("could not send the lead details to buyer %s: %r", buyer.id, e)
        alert_ops(s, pool, T.OPS_NEEDS_HELP, [buyer.agent_name or "Un agente", "lead vendido sin datos enviados", buyer.personal_whatsapp,
                                                f"Pásale a mano: {lead.name} {lead.phone} · horarios: {facts.get('availability') or '-'}"[:150]])
    who = clean_text(first_name(tidy_name(buyer.agent_name)), 30) or "un agente"
    notice = f"Perfecto{', ' + first_name(tidy_name(lead.name)) if first_name(tidy_name(lead.name)) else ''}: {who}" + (f" de {clean_text(buyer.agency, 60)}" if buyer.agency else "") \
            + " ya tiene tu caso y te contactará en los horarios que me has dado. ¡Gracias!"
    try:
        send_to_lead(s, pool, lead, kind="handoff_notice", text=notice)
    except WhatsAppError:
        pass
    return "accepted"


@jobs.handler("offer_expire")
def job_offer_expire(s, job):
    lead = s.get(Lead, job.lead_id)
    if lead is None or lead.status != "qualified":
        return
    pool = s.get(Account, lead.account_id)
    lead.status = "unsold"
    log_event(s, "lead_unsold", pool.id, lead.id, hours=int(get_settings().managed_offer_hours))
    alert_ops(s, pool, T.OPS_NEEDS_HELP, [brand(), "lead sin vender", lead.phone, f"Nadie aceptó el lead de {lead.zone} en {get_settings().managed_offer_hours} h"])
