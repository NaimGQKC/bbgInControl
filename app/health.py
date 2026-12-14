"""Extra production checks for the watchdog (engine.job_watchdog): things that fail silently and cost an agent money or trust.
Each check returns {problem_name: short detail}; the watchdog sends them to the operator's WhatsApp."""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select

from . import onboarding, prospecting
from .config import get_settings
from .models import Account, Event, Integration, WebhookEvent
from .whatsapp import WhatsAppError, list_phone_numbers


def _linked_wabas(s) -> set[str]:
    return {str((i.external or {}).get("waba_id", "")) for i in s.execute(select(Integration).where(Integration.provider == "meta")).scalars()}


def unlinked_wabas(s, now: datetime, hours: int = 48) -> set[str]:
    """WhatsApp accounts that talk to our webhook but belong to no agent here: Meta has them connected, we lost the signup."""
    st = get_settings()
    known = _linked_wabas(s) | {st.sparrow_waba_id, st.wa_waba_id, ""}
    seen: set[str] = set()
    for ev in s.execute(select(WebhookEvent).where(WebhookEvent.provider == "meta", WebhookEvent.received_at > now - timedelta(hours=hours))).scalars():
        for entry in (ev.payload or {}).get("entry") or []:
            seen.add(str(entry.get("id", "")))
    return seen - known


def _phones(waba_id: str) -> list[dict]:
    if get_settings().whatsapp_mode == "fake":
        return [{"id": f"fake-pn-{waba_id}", "display_phone_number": ""}]
    token = get_settings().wa_token or get_settings().sparrow_wa_token
    return list_phone_numbers(waba_id, token)


def _candidates(s, now: datetime, hours: int = 72) -> list[Account]:
    """Agents who could have just connected: Google done, at the WhatsApp step, nothing recorded from Meta yet."""
    with_meta = {i.account_id for i in s.execute(select(Integration).where(Integration.provider == "meta")).scalars()}
    recent = set(s.execute(select(Event.account_id).where(Event.name == "google_connected", Event.at > now - timedelta(hours=hours))).scalars())
    return [a for a in s.execute(select(Account).where(Account.onboarding_step == "whatsapp")).scalars() if a.id in recent and a.id not in with_meta]


def _first_time(s, name: str, key: str, now: datetime, hours: int = 24) -> bool:
    """True once per key per `hours`: a problem nobody fixed must not message the operator every 5 minutes."""
    if any((e or {}).get("key") == key for e in s.execute(select(Event.data).where(Event.name == name, Event.at > now - timedelta(hours=hours))).scalars()):
        return False
    s.add(Event(name=name, data={"key": key}))
    return True


def autolink(s, now: datetime) -> dict:
    """Link a connection Meta has but we lost, when it is certain whose it is. Returns {problem: detail} for what a person must do."""
    out: dict[str, str] = {}
    for waba in sorted(unlinked_wabas(s, now)):
        try:
            phones = _phones(waba)
        except WhatsAppError:
            if _first_time(s, "meta_unlinked_alerted", waba, now):
                out["meta_connection_not_linked"] = f"WhatsApp {waba}: Meta la tiene conectada, Sparrow no puede verla: asigna sparrow-server en Meta"
            continue
        if len(phones) != 1:
            if _first_time(s, "meta_unlinked_alerted", waba, now):
                out["meta_connection_not_linked"] = f"WhatsApp {waba}: {len(phones)} números, vincula a mano en /admin/meta_scan"
            continue
        digits = "".join(c for c in str(phones[0].get("display_phone_number", "")) if c.isdigit())
        cands = _candidates(s, now)
        by_phone = [a for a in cands if digits and "".join(c for c in (a.personal_whatsapp or "") if c.isdigit()) == digits]
        pick = by_phone if len(by_phone) == 1 else (cands if len(cands) == 1 else [])
        if len(pick) != 1:
            if _first_time(s, "meta_unlinked_alerted", waba, now):
                out["meta_connection_not_linked"] = f"WhatsApp {waba}: no sé de qué agente es, vincula en /admin/meta_scan"
            continue
        token = get_settings().wa_token or get_settings().sparrow_wa_token or "fake"
        res = onboarding.attach_existing(s, pick[0], waba_id=waba, phone_number_id=str(phones[0]["id"]), token=token)
        if res.get("ok"):
            s.add(Event(name="meta_autolinked", account_id=pick[0].id, data={"waba_id": waba}))
            out["meta_autolinked"] = f"cuenta {pick[0].id} vinculada sola con WhatsApp {waba}"
        elif _first_time(s, "meta_unlinked_alerted", waba, now):
            out["meta_connection_not_linked"] = f"WhatsApp {waba}: {res.get('error', '')[:80]}"
    return out


def stuck_at_whatsapp(s, now: datetime) -> dict:
    """An agent finished Google more than 45 minutes ago and Meta shows nothing: one alert per agent (not every 5 minutes)."""
    n = 0
    with_meta = {i.account_id for i in s.execute(select(Integration).where(Integration.provider == "meta")).scalars()}
    already = {e for e in s.execute(select(Event.account_id).where(Event.name == "stuck_alerted")).scalars()}
    for a in s.execute(select(Account).where(Account.onboarding_step == "whatsapp")).scalars():
        if a.id in with_meta or a.id in already:
            continue
        g = s.execute(select(Event.at).where(Event.account_id == a.id, Event.name == "google_connected").order_by(Event.id.desc()).limit(1)).scalar_one_or_none()
        if g and now - timedelta(days=3) < g < now - timedelta(minutes=45):
            s.add(Event(name="stuck_alerted", account_id=a.id, data={}))
            n += 1
    return {"agent_stuck_at_whatsapp": f"{n} agente(s) llevan +45 min sin conectar WhatsApp"} if n else {}


def prospecting_not_run(s, now: datetime) -> dict:
    """A live agent with prospecting on has had no pull (nor an error or a pause) by two hours after the run hour."""
    if not get_settings().prospecting_enabled:
        return {}
    late = []
    for a in prospecting.enabled_accounts(s):
        local = prospecting.to_local(now, a.timezone)
        if local.hour < int(get_settings().prospecting_run_hour) + 2:
            continue
        start = prospecting._local_midnight_utc(a, prospecting._local_today(a))
        if not s.execute(select(Event.id).where(Event.account_id == a.id, Event.at >= start, Event.name.in_(("prospect_run", "prospect_error", "prospect_paused"))).limit(1)).first():
            late.append(str(a.id))
    return {"prospecting_not_run": "sin búsqueda hoy: cuentas " + ", ".join(late)} if late else {}


def template_missing(s, now: datetime) -> dict:
    """First messages that did not go out because the template is not approved in the lead's language (silent before: it showed up as a failed job)."""
    n = 0
    langs: set[str] = set()
    for d in s.execute(select(Event.data).where(Event.name == "first_contact_blocked", Event.at > now - timedelta(hours=24))).scalars():
        r = str((d or {}).get("reason") or "")
        if r.startswith("template_missing:"):
            n += 1
            langs.add(r.split(":", 1)[1])
    return {"template_missing": f"{n} primer(os) mensaje(s) parados: falta la plantilla aprobada en {', '.join(sorted(langs))}"} if n else {}


def legal_identity_missing(s, now: datetime) -> dict:
    st = get_settings()
    if not st.base_url.startswith("https://"):
        return {}  # development and tests: nothing public to identify
    return {} if (st.legal_entity and st.legal_nif and st.legal_address) else {"legal_identity_missing": "faltan LEGAL_ENTITY / LEGAL_NIF / LEGAL_ADDRESS en Railway (identificación obligatoria en los términos)"}


def extra_problems(s, now: datetime) -> dict:
    out: dict[str, str] = {}
    for check in (autolink, stuck_at_whatsapp, prospecting_not_run, template_missing, legal_identity_missing):
        out.update(check(s, now))
    return out
