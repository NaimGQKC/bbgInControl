"""WhatsApp number quality (Meta's GREEN / YELLOW / RED) for each agent's number.

Prospecting reads `Integration(meta).external["quality_rating"]` and pauses itself when it is not healthy
(see prospecting.QUALITY_OK). This module is the only thing that writes it: it asks Meta for the rating of
the agent's number (refresh before every prospecting scan, and straight away when Meta sends a
`phone_number_quality_update` webhook). Fake WhatsApp mode never calls Meta.
"""
import logging

from sqlalchemy import select

from .config import get_settings
from .crypto import decrypt
from .models import Account, Event, Integration
from .whatsapp import WhatsAppError, get_phone_number

log = logging.getLogger("sparrow.quality")


def refresh_managed(s) -> str | None:
    """The shared number of the managed agents: one rating for all of them (stored as an event, read by prospecting.wa_quality)."""
    st = get_settings()
    if st.whatsapp_mode == "fake" or not (st.managed_phone_number_id and st.managed_wa_token):
        return None
    try:
        info = get_phone_number(st.managed_phone_number_id, st.managed_wa_token)
    except Exception as e:
        log.warning("quality refresh failed for the shared number: %s", e)
        return None
    rating = str(info.get("quality_rating") or "").upper()
    last = s.execute(select(Event).where(Event.name == "managed_quality").order_by(Event.id.desc())).scalars().first()
    if rating and (last is None or (last.data or {}).get("rating") != rating):
        s.add(Event(name="managed_quality", data={"rating": rating}))
    return rating or None


def refresh(s, account: Account) -> str | None:
    """Store and return the current quality rating of the account's number (None if it could not be read)."""
    if (account.settings or {}).get("managed"):
        return refresh_managed(s)
    if get_settings().whatsapp_mode == "fake":
        return None
    integ = s.execute(select(Integration).where(Integration.account_id == account.id, Integration.provider == "meta")).scalar_one_or_none()
    if integ is None or not integ.token_enc or not (integ.external or {}).get("phone_number_id"):
        return None
    try:
        info = get_phone_number(integ.external["phone_number_id"], decrypt(integ.token_enc))
    except Exception as e:  # any Meta/network problem: keep the old rating, never break the caller
        log.warning("quality refresh failed for account %s: %s", account.id, e)
        return None
    rating = str(info.get("quality_rating") or "").upper()
    if rating and rating != (integ.external or {}).get("quality_rating"):
        integ.external = {**integ.external, "quality_rating": rating}
        s.add(Event(name="quality_rating", account_id=account.id, data={"rating": rating}))
    return rating or None


def refresh_prospecting_accounts(s, accounts) -> None:
    for a in accounts:
        refresh(s, a)
