"""Flow B ("Sparrow lo gestiona"): the agent gives a name, agency, mobile and zones; Sparrow does the rest from ONE shared WhatsApp number.

- Owners are messaged from the shared number (MANAGED_*): never from the agent's phone, so there is no Meta signup, QR, WhatsApp Business app or card.
- Templates are common to every managed agent (parametrised with {agente}, {agencia}, {zona}) and approved once on the shared WABA: nobody waits for Meta.
- No Google Calendar: free slots come from the agent's weekly availability (slot_days / slot_windows) and the meetings already booked in Sparrow
  (gcal.LocalCalendar). The agent gets a WhatsApp from the Sparrow alert number with every booked meeting.
- The agent does not see the chat on their phone, so the AI is never interrupted before the meeting is booked.
Everything is behind `settings["managed"]` on the account: flow A (the agent's own number) is untouched.
"""
from __future__ import annotations

from . import coldmsg, templates as T
from .config import get_settings
from .engine import cold_privacy_url, log_event, managed_wa
from .guards import normalize_phone
from .models import Account
from .whatsapp import WhatsAppError

LANG = "es"  # managed agents start in Spain, in Spanish


def default_availability() -> dict:
    return {"slot_days": [0, 1, 2, 3, 4], "slot_windows": [["10:00", "14:00"], ["16:00", "19:00"]]}


def shared_cold_cfg(lang: str = LANG) -> dict:
    """The one cold first message every managed agent uses, as approved on the shared WABA."""
    body = coldmsg.default_body(lang)
    return {"cold_body": body, "cold_version": 1, "cold_template_status": "approved", "cold_template_reason": "",
            "cold_submitted": {"version": 1, "lang": lang, "body": body, "privacy_url": cold_privacy_url()}}


def create_account(s, *, name: str, agency: str, phone: str, email: str = "", city: str = "Zaragoza") -> Account:
    """A managed agent, live at once (nothing to connect). Zones and the acceptance of the risks come next (/admin/accounts/{id}/prospecting_setup)."""
    p = normalize_phone(phone)
    if not p:
        raise ValueError("El móvil no es válido")
    acc = Account(agent_name=name.strip()[:80], agency=agency.strip()[:120], city=city.strip()[:80], email=email.strip()[:200], personal_whatsapp=p,
                  status="live", onboarding_step="done", settings={"managed": True, "lang": LANG, **default_availability()})
    s.add(acc)
    s.flush()
    log_event(s, "managed_account_created", acc.id)
    return acc


def submit_shared_templates() -> list[dict]:
    """Once (and again after any change): the common templates, submitted to the shared WABA. Meta approves them for everyone at once."""
    wa = managed_wa()
    rows = []
    for tpl in list(T.AGENT_TEMPLATES) + [T.cold_first_contact(1, LANG, coldmsg.default_body(LANG), cold_privacy_url())]:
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


def ready() -> bool:
    st = get_settings()
    return bool(st.managed_enabled and (st.whatsapp_mode == "fake" or (st.managed_phone_number_id and st.managed_wa_token and st.managed_waba_id)))
