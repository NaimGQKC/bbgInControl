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

from sqlalchemy import select

from . import coldmsg, jobs, templates as T
from . import lang as L
from .config import get_settings
from .db import utcnow
from .engine import alert_ops, cold_privacy_url, first_name, is_buyer, is_pool, log_event, managed_wa, send_to_lead, sparrow_wa
from .guards import normalize_phone, tidy_name
from .models import Account, Event, Lead, Message
from .whatsapp import WhatsAppError

log = logging.getLogger("sparrow.managed")
LANG = "es"  # managed agents start in Spain, in Spanish
MAX_ZONES = 12  # per agent
_locks: dict[int, threading.Lock] = {}


def brand() -> str:
    return (get_settings().managed_brand_name or "").strip() or "Inmobiliaria Directa"


def ready() -> bool:
    st = get_settings()
    return bool(st.managed_enabled and (st.whatsapp_mode == "fake" or (st.managed_phone_number_id and st.managed_wa_token and st.managed_waba_id)))


# ---------------------------------------------------------------- accounts

def shared_cold_cfg(lang: str = LANG) -> dict:
    body = coldmsg.MANAGED_BODY[lang]
    return {"cold_body": body, "cold_version": 1, "cold_template_status": "approved", "cold_template_reason": "",
            "cold_submitted": {"version": 1, "lang": lang, "body": body, "privacy_url": cold_privacy_url(), "footer_v": 2}}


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
    pr = {**shared_cold_cfg(), **pr, "enabled": pr.get("enabled", True), "daily_cap": None, "max_locations": 60, "ack_at": pr.get("ack_at") or utcnow().isoformat(),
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
    locs = list(seen.values())
    pr = dict((pool.settings or {}).get("prospecting") or {})
    pr.update({"locations": locs, "location_id": locs[0]["id"] if locs else None, "zone_name": ", ".join(l["name"] for l in locs)[:200]})
    pool.settings = {**(pool.settings or {}), "prospecting": pr}
    return locs


def create_buyer(s, *, name: str, agency: str, phone: str, zones: list[dict], email: str = "") -> Account:
    """An agent, live at once. `zones` = [{"id": CASAFARI place id, "name": ...}]. Raises ValueError with a message for the agent."""
    p = normalize_phone(phone)
    if not p:
        raise ValueError("El móvil no es válido")
    if not (name or "").strip():
        raise ValueError("Falta tu nombre")
    clean = []
    for z in zones or []:
        try:
            clean.append({"id": int(z["id"]), "name": str(z.get("name") or "")[:120]})
        except (KeyError, TypeError, ValueError):
            continue
    clean = list({z["id"]: z for z in clean}.values())[:MAX_ZONES]
    if not clean:
        raise ValueError("Elige al menos una zona")
    existing = next((a for a in s.execute(select(Account).where(Account.personal_whatsapp == p)).scalars() if is_buyer(a)), None)
    if existing is not None:  # the same mobile signing up again just updates their zones
        existing.agent_name, existing.agency = name.strip()[:80], (agency or "").strip()[:120]
        existing.settings = {**(existing.settings or {}), "zones": clean}
        sync_pool_locations(s)
        return existing
    acc = Account(agent_name=name.strip()[:80], agency=(agency or "").strip()[:120], city="Zaragoza", email=(email or "").strip()[:200], personal_whatsapp=p,
                  status="live", onboarding_step="done", settings={"managed": True, "buyer": True, "lang": LANG, "zones": clean, "terms_at": utcnow().isoformat()})
    s.add(acc)
    s.flush()
    log_event(s, "buyer_created", acc.id, zones=len(clean))
    sync_pool_locations(s)
    return acc


# ---------------------------------------------------------------- templates (once, on the shared WABA)

def shared_templates() -> list:
    return [T.managed_cold(LANG, cold_privacy_url())]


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

def buyers_for_place(s, place_id) -> list[Account]:
    if place_id is None:
        return []
    out = []
    for a in s.execute(select(Account).order_by(Account.id)).scalars():
        if is_buyer(a) and a.status == "live" and any(int(z["id"]) == int(place_id) for z in (a.settings or {}).get("zones") or []):
            out.append(a)
    return out


def price_for(buyer: Account, lead: Lead) -> int:
    custom = (buyer.settings or {}).get("lead_price")
    return int(custom) if custom else int(get_settings().managed_lead_price_eur)


def _property_label(lead: Lead) -> str:
    bits = [L.property_word(lead.property_type, LANG) if lead.property_type else "vivienda"]
    if lead.price:
        bits.append(f"{lead.price:,.0f} €".replace(",", "."))
    return ", ".join(bits)


def dispatch_offers(s, lead: Lead) -> dict:
    """The owner agreed and gave their hours: offer the lead to every agent of the zone."""
    pool = s.get(Account, lead.account_id)
    place = ((lead.facts or {}).get("_source") or {}).get("place_id")
    buyers = buyers_for_place(s, place)
    lead.status = "qualified"
    jobs.cancel(s, lead.id, ["followup", "mark_no_reply"])
    log_event(s, "lead_qualified", pool.id, lead.id, buyers=len(buyers))
    if lead.is_test:
        return {"offered": 0, "test": True}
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


def send_offer(s, buyer: Account, lead: Lead) -> bool:
    wa = sparrow_wa()
    if wa is None or not buyer.personal_whatsapp:
        log_event(s, "offer_not_sent", buyer.id, lead.id, reason="no_number")
        return False
    price = price_for(buyer, lead)
    values = [first_name(tidy_name(buyer.agent_name)) or "hola", lead.zone or "tu zona", _property_label(lead), str(price)]
    try:
        wid = wa.send_template(buyer.personal_whatsapp, T.LEAD_OFFER, values, language=LANG)
    except WhatsAppError as e:
        log_event(s, "offer_not_sent", buyer.id, lead.id, reason=str(e)[:150])
        return False
    s.add(Message(account_id=buyer.id, direction="out", sender="system", type="template", text=T.LEAD_OFFER.render(values, LANG),
                  template_name=T.LEAD_OFFER.name, wa_message_id=wid, status="sent"))
    log_event(s, "lead_offer", buyer.id, lead.id, wamid=wid, price=price)
    return True


_ACCEPT = re.compile(r"^\s*(lo quiero|quiero|acepto|me lo quedo)\b", re.I)  # explicit words only: a plain "sí" to something else must never buy a lead
_DECLINE = re.compile(r"^\s*(no|no,? gracias|paso|no me interesa)\b", re.I)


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
    offer = next((e for e in offers if context_id and (e.data or {}).get("wamid") == context_id), None) or (offers[0] if offers else None)
    if offer is None:
        if wants:
            reply("Ahora mismo no tienes ningún lead pendiente de aceptar. Te avisamos en cuanto haya uno en tu zona.")
            return "no_offer"
        return None
    lead = s.get(Lead, offer.lead_id)
    if refuses:
        log_event(s, "lead_declined", buyer.id, lead.id)
        reply("Vale, sin problema. Te escribiremos cuando haya otro en tu zona.")
        return "declined"
    return accept_offer(s, buyer, lead, reply)


def accept_offer(s, buyer: Account, lead: Lead, reply) -> str:
    lock = _locks.setdefault(lead.id, threading.Lock())
    with lock:  # first come, first served
        s.refresh(lead)
        taken = s.execute(select(Event).where(Event.name == "lead_sold", Event.lead_id == lead.id)).scalars().first()
        if lead.status != "qualified" or taken is not None:
            reply("Ese lead ya lo ha cogido otro agente. Te avisamos con el siguiente de tu zona.")
            return "late"
        price = price_for(buyer, lead)
        lead.status = "sold"
        lead.human_owned = True  # the AI is out: the agent takes it by phone
        jobs.cancel(s, lead.id, ["ai_turn", "followup", "mark_no_reply", "offer_expire"])
        log_event(s, "lead_sold", buyer.id, lead.id, price=price, zone=lead.zone, owner_account=lead.account_id)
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
    reply("\n".join(lines))
    who = first_name(tidy_name(buyer.agent_name)) or "un agente"
    notice = f"Perfecto{', ' + first_name(tidy_name(lead.name)) if first_name(tidy_name(lead.name)) else ''}: {who}" + (f" de {buyer.agency}" if buyer.agency else "") \
            + " ya tiene tu caso y te contactará en los horarios que me has dado. ¡Gracias!"
    pool = s.get(Account, lead.account_id)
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
