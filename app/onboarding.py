"""Onboarding actions: Google Calendar, Meta Embedded Signup, templates, activation."""
import logging
from datetime import datetime, timedelta

from sqlalchemy import select

from . import coldmsg, gcal, jobs, lang as L, templates as T
from .config import get_settings
from .crypto import decrypt, encrypt
from .db import utcnow
from .engine import alert_agent, alert_ops, first_name, log_event, set_prospecting
from .guards import normalize_phone, tidy_name
from .models import Account, Integration
from .whatsapp import (
    FakeWhatsApp,
    WhatsAppClient,
    WhatsAppError,
    exchange_code_for_token,
    get_phone_number,
    list_phone_numbers,
    subscribe_app_to_waba,
    sync_smb_app_data,
    waba_ids_from_token,
)

log = logging.getLogger("sparrow.onboarding")

REQUIRED_ANSWERS = ["agent_name", "agency", "zones"]
INDEPENDENT_WORDS = {"independiente", "independent", "indépendant", "independant", "autónomo", "autonomo", "autónoma", "autonoma", "freelance", "particular",
                     "por mi cuenta", "ninguna", "ninguno", "no tengo", "sin inmobiliaria", "sin agencia", "-", "no", "none", "aucune", "agent indépendant", "agente independiente"}


def is_independent_word(v: str) -> bool:
    return " ".join(str(v).lower().strip(" .!").split()) in INDEPENDENT_WORDS


def answers_complete(account: Account) -> bool:
    """Name and zones, and an agency OR the independent choice (an independent has no agency to show)."""
    return bool(account.agent_name and account.zones and (account.agency or (account.settings or {}).get("independent")))  # the mobile for alerts comes from Meta (or one extra question after it)
STEPS = ["google", "questions", "payment", "wa_check", "whatsapp", "waiting_templates", "done"]


def upsert_integration(s, account_id: int, provider: str, **fields) -> Integration:
    integ = s.execute(select(Integration).where(Integration.account_id == account_id, Integration.provider == provider)).scalar_one_or_none()
    if not integ:
        integ = Integration(account_id=account_id, provider=provider)
        s.add(integ)
    for k, v in fields.items():
        setattr(integ, k, v)
    integ.status = fields.get("status", "active")
    s.flush()
    return integ


def integrations_status(s, account: Account) -> dict:
    rows = s.execute(select(Integration).where(Integration.account_id == account.id)).scalars().all()
    return {r.provider: {"status": r.status, **{k: v for k, v in (r.external or {}).items() if k != "token"}} for r in rows}


def _connected(integ: dict, provider: str) -> bool:
    return integ.get(provider, {}).get("status") == "active"


def payment_required() -> bool:
    return bool(get_settings().stripe_payment_link)


def after_questions(s, account: Account) -> str:
    return "payment" if payment_required() and not _connected(integrations_status(s, account), "stripe") else "wa_check"


def normalize_step(s, account: Account) -> None:
    """Puts accounts created by older versions of the flow (or skipped steps) back on the right step."""
    integ = integrations_status(s, account)
    step = "payment" if account.onboarding_step == "lystos" else account.onboarding_step
    if step in ("questions", "payment") and not _connected(integ, "google"):
        step = "google"
    if step == "questions" and answers_complete(account):
        step = after_questions(s, account)
    if step == "payment" and not (payment_required() and not _connected(integ, "stripe")):
        step = "wa_check"
    account.onboarding_step = step


def mark_paid(s, account: Account, session_id: str) -> bool:
    """Stripe says the integration fee is paid. Idempotent: Stripe retries webhooks."""
    current = s.execute(select(Integration).where(Integration.account_id == account.id, Integration.provider == "stripe")).scalar_one_or_none()
    if current and current.status == "active":
        return False
    upsert_integration(s, account.id, "stripe", external={"session_id": session_id})
    log_event(s, "payment_received", account.id, session_id=session_id)
    if account.onboarding_step == "payment":
        advance(account, "wa_check")
    return True


HELP_KINDS = {"call": "QUIERE QUE LE LLAMEN", "chat": "Quiere que le escriban"}


def request_help(s, account: Account, *, message: str, contact: str, kind: str = "chat") -> None:
    """The agent asked to talk to a person (call or message): log it (shows in /admin) and WhatsApp the operator."""
    kind = kind if kind in HELP_KINDS else "chat"
    log_event(s, "onboarding_help_requested", account.id, step=account.onboarding_step, message=message, contact=contact, kind=kind)
    alert_ops(s, account, T.OPS_NEEDS_HELP, [account.agent_name or "Un agente", account.onboarding_step, contact, f"{HELP_KINDS[kind]}. {message}".strip()])


def advance(account: Account, to: str | None = None) -> None:
    if to:
        account.onboarding_step = to
        return
    i = STEPS.index(account.onboarding_step) if account.onboarding_step in STEPS else 0
    account.onboarding_step = STEPS[min(i + 1, len(STEPS) - 1)]


def save_google(s, account: Account, token_data: dict) -> None:
    upsert_integration(
        s,
        account.id,
        "google",
        external={"calendar_id": "primary", "scope": token_data.get("scope", "")},
        token_enc=encrypt(token_data["access_token"]),
        refresh_token_enc=encrypt(token_data.get("refresh_token", "")) if token_data.get("refresh_token") else "",
        expires_at=utcnow() + timedelta(seconds=int(token_data.get("expires_in", 3600))),
    )
    log_event(s, "google_connected", account.id)
    info = gcal.userinfo(token_data["access_token"])  # we already know who they are: don't ask
    if info.get("name") and (not account.agent_name or " " not in account.agent_name.strip()):  # a first name from the website demo gives way to the full name from Google
        account.agent_name = tidy_name(str(info["name"]).strip()[:200])
    if not account.email and info.get("email"):
        account.email = str(info["email"]).strip()[:200]
    if account.onboarding_step == "google":
        advance(account, "questions")


def submit_templates(s, account: Account, wa: WhatsAppClient) -> list[dict]:
    results = []
    lang = L.lead_lang(account)  # this agent's leads speak this language: submit the templates in it
    for tpl in T.AGENT_TEMPLATES:
        try:
            r = wa.create_template(tpl, language=lang)
            results.append({"name": tpl.name, "language": lang, "ok": True, "status": r.get("status", "")})
        except WhatsAppError as e:
            # "already exists" is fine when re-running
            results.append({"name": tpl.name, "language": lang, "ok": False, "error": str(e)})
    log_event(s, "templates_submitted", account.id, results=results)
    cold = submit_cold_template(s, account, wa, schedule_check=False)  # the caller schedules the check; go-live never waits for it
    if cold:
        results.append(cold)
    warm = submit_warm_template(s, account, wa, schedule_check=False)
    if warm:
        results.append(warm)
    return results


def submit_warm_template(s, account: Account, wa: WhatsAppClient | None = None, *, schedule_check: bool = True) -> dict | None:
    """The agent's own text for owners who asked (settings["warm_first"]["body"] + the fixed closing line), submitted to Meta as
    its own template. Until Meta approves it the standard first message is used (engine.warm_first_message). A changed text gets a
    new version; the same text in a new language keeps its name."""
    from .engine import agent_wa, set_warm, warm_cfg

    cfg = warm_cfg(account)
    body = (cfg.get("body") or "").strip()
    if not body:
        return None
    lang = L.lead_lang(account)
    problems, _ = coldmsg.validate(body)
    if problems:
        log_event(s, "warm_template_invalid", account.id, problems=problems)
        return {"name": "warm", "language": lang, "ok": False, "error": "invalid:" + ",".join(problems)}
    if wa is None:
        integ = s.execute(select(Integration).where(Integration.account_id == account.id, Integration.provider == "meta")).scalar_one_or_none()
        if not (integ and integ.status == "active"):
            return None  # submitted at connect
        try:
            wa = agent_wa(s, account)
        except WhatsAppError:
            return None
        wa.waba_id = wa.waba_id or (integ.external or {}).get("waba_id", "")
    sub = cfg.get("submitted") or {}
    version, last = int(cfg.get("version") or 0), int(sub.get("version") or 0)
    if body != sub.get("body") or not last:
        version = version if version > last else last + 1
    elif sub.get("lang") == lang and cfg.get("status") in ("pending", "approved"):
        return {"name": T.warm_name(last), "language": lang, "ok": True, "status": "unchanged"}
    else:
        version = last
    tpl = T.warm_first_contact(version, lang, body)
    try:
        r = wa.create_template(tpl, language=lang)
        row = {"name": tpl.name, "language": lang, "ok": True, "status": r.get("status", "")}
    except WhatsAppError as e:
        row = {"name": tpl.name, "language": lang, "ok": False, "error": str(e)}
    set_warm(account, version=version, status="pending", reason="", submitted={"version": version, "lang": lang, "body": body})
    log_event(s, "warm_template_submitted", account.id, result=row)
    if schedule_check:
        jobs.schedule(s, "check_templates", utcnow() + timedelta(minutes=1), account_id=account.id,
                      dedupe_key=f"check_templates:{account.id}", reuse=True, payload={"since": utcnow().isoformat()})
    return row


def refresh_warm_status(s, account: Account, status: dict, reasons: dict) -> str | None:
    """check_templates saw Meta's list: store the state of the agent's own first message. Rejected: the agent is told and the standard one stays."""
    from .engine import set_warm, warm_cfg

    cfg = warm_cfg(account)
    sub = cfg.get("submitted") or {}
    if not sub.get("version"):
        return None
    key = (T.warm_name(sub["version"]), sub.get("lang") or "es")
    if key not in status:
        return cfg.get("status")
    new = _COLD_STATUS.get(str(status[key] or "").upper(), "pending")
    old = cfg.get("status")
    if new == old:
        return new
    reason = str(reasons.get(key) or "")
    set_warm(account, status=new, reason=reason if new == "rejected" else "")
    log_event(s, f"warm_template_{new}", account.id, template=key[0], reason=reason)
    if new == "rejected":
        why = reason or str(status[key] or "").lower() or "?"
        alert_agent(s, account, T.AGENT_ACTION_REQUIRED, [L.agent_hi(account), L.text("alert_warm_template_rejected", L.lead_lang(account), reason=why)])
    return new


def submit_cold_template(s, account: Account, wa: WhatsAppClient | None = None, *, schedule_check: bool = True) -> dict | None:
    """Submit the agent's cold first message (settings["prospecting"]["cold_body"] + Sparrow's footer) to Meta as a
    MARKETING template in the lead language. Call it at connect (submit_templates does), when the agent saves a new
    cold_body, and when the lead language changes. A changed text gets a new version (a new template name); the
    same text in a new language keeps its name. Sets cold_template_status to "pending" until check_templates sees
    Meta's verdict. Returns the result row, or None when there is no text or WhatsApp isn't connected yet."""
    from .engine import agent_wa, cold_privacy_url, prospecting_cfg, set_prospecting

    cfg = prospecting_cfg(account)
    body = (cfg.get("cold_body") or "").strip()
    if not body:
        return None
    lang = L.lead_lang(account)
    problems, _ = coldmsg.validate(body)
    if problems:
        log_event(s, "cold_template_invalid", account.id, problems=problems)
        return {"name": "cold", "language": lang, "ok": False, "error": "invalid:" + ",".join(problems)}
    if wa is None:
        integ = s.execute(select(Integration).where(Integration.account_id == account.id, Integration.provider == "meta")).scalar_one_or_none()
        if not (integ and integ.status == "active"):
            return None  # submitted at connect
        try:
            wa = agent_wa(s, account)
        except WhatsAppError:
            return None
        wa.waba_id = wa.waba_id or (integ.external or {}).get("waba_id", "")
    sub = cfg.get("cold_submitted") or {}
    version, last = int(cfg.get("cold_version") or 0), int(sub.get("version") or 0)
    footer_v = coldmsg.COLD_FOOTER_V
    nxt = cfg.get("cold_next") or {}
    if nxt and nxt.get("body") == body and nxt.get("lang") == lang and int(nxt.get("footer_v") or 1) == footer_v:
        return {"name": T.cold_name(int(nxt["version"])), "language": lang, "ok": True, "status": "unchanged"}
    # Same text, newer footer, and the current template is approved and in use: submit the new one on the side and switch when Meta approves it,
    # so the agent's messages never stop while they wait (refresh_cold_status promotes it).
    upgrade_only = (body == sub.get("body") and sub.get("lang") == lang and int(sub.get("footer_v") or 1) < footer_v
                    and cfg.get("cold_template_status") == "approved")
    if upgrade_only:
        version = max(version, last) + 1
    elif body != sub.get("body") or not last:
        version = version if version > last else last + 1  # web may already have bumped it when the text was saved
    elif sub.get("lang") == lang and cfg.get("cold_template_status") in ("pending", "approved"):
        return {"name": T.cold_name(last), "language": lang, "ok": True, "status": "unchanged"}  # pending/approved text: Meta has it, never touch it
    else:
        version = last
    privacy = cold_privacy_url()
    tpl = T.cold_first_contact(version, lang, body, privacy, footer_v)
    try:
        r = wa.create_template(tpl, language=lang)
        row = {"name": tpl.name, "language": lang, "ok": True, "status": r.get("status", "")}
    except WhatsAppError as e:
        row = {"name": tpl.name, "language": lang, "ok": False, "error": str(e)}
    snapshot = {"version": version, "lang": lang, "body": body, "privacy_url": privacy,
                "footer_v": footer_v if row["ok"] else int(sub.get("footer_v") or 1)}  # a failed create must not claim the new footer
    if upgrade_only:
        if row["ok"]:
            set_prospecting(account, cold_next=snapshot)
    else:
        set_prospecting(account, cold_version=version, cold_template_status="pending", cold_template_reason="", cold_submitted=snapshot, cold_next=None)
    log_event(s, "cold_template_submitted", account.id, result=row)
    if schedule_check:
        jobs.schedule(s, "check_templates", utcnow() + timedelta(minutes=1), account_id=account.id,
                      dedupe_key=f"check_templates:{account.id}", reuse=True, payload={"since": utcnow().isoformat()})
    return row


@jobs.handler("cold_footer_upgrade")
def job_cold_footer_upgrade(s, job):
    """Daily: an agent whose approved cold text still carries the old footer (it said "Te escribe el asistente virtual de…" twice) gets the new footer
    submitted on the side; the old one keeps sending until Meta approves the new one (refresh_cold_status promotes it)."""
    from . import coldmsg

    nxt = utcnow() + timedelta(days=1)
    jobs.schedule(s, "cold_footer_upgrade", nxt, dedupe_key=f"cold_footer_upgrade:{nxt:%Y-%m-%d}")
    for a in s.execute(select(Account)).scalars().all():
        cfg = dict((a.settings or {}).get("prospecting") or {})
        sub = cfg.get("cold_submitted") or {}
        if (a.settings or {}).get("managed") or (a.settings or {}).get("sandbox"):
            continue
        if cfg.get("cold_next"):  # waiting at Meta: make sure somebody keeps asking (the check stops after 3 days)
            jobs.schedule(s, "check_templates", utcnow() + timedelta(minutes=1), account_id=a.id, dedupe_key=f"check_templates:{a.id}", reuse=True,
                          payload={"since": utcnow().isoformat()})
            continue
        if cfg.get("cold_template_status") == "approved" and sub.get("body") and int(sub.get("footer_v") or 1) < coldmsg.COLD_FOOTER_V and not cfg.get("cold_upgrade_rejected"):
            lang, priv = sub.get("lang") or "es", sub.get("privacy_url") or ""
            old_text = coldmsg.to_template_body(sub["body"], lang, priv, "cold", int(sub.get("footer_v") or 1))[0]
            new_text = coldmsg.to_template_body(sub["body"], lang, priv, "cold", coldmsg.COLD_FOOTER_V)[0]
            if old_text == new_text:  # the text says it once already: nothing new to approve
                set_prospecting(a, cold_submitted={**sub, "footer_v": coldmsg.COLD_FOOTER_V})
                continue
            row = submit_cold_template(s, a)
            log_event(s, "cold_footer_upgrade", a.id, result=row)


_COLD_STATUS = {"APPROVED": "approved", "REJECTED": "rejected", "DISABLED": "rejected"}  # PENDING, IN_APPEAL, PAUSED... → pending


def refresh_cold_status(s, account: Account, status: dict, reasons: dict) -> str | None:
    """check_templates saw Meta's list: store the cold template's state. Approved → the waiting cold leads go out;
    rejected → the agent and the operator are told (with Meta's reason when it gives one). Returns the status."""
    from .engine import prospecting_cfg, release_cold_queue, set_prospecting

    cfg = prospecting_cfg(account)
    sub = cfg.get("cold_submitted") or {}
    if not sub.get("version"):
        return None
    nxt = cfg.get("cold_next") or {}
    if nxt.get("version"):  # a newer footer is waiting at Meta while the current text keeps working
        nkey = (T.cold_name(nxt["version"]), nxt.get("lang") or "es")
        nstate = _COLD_STATUS.get(str(status.get(nkey) or "").upper(), "pending") if nkey in status else "pending"
        if nstate == "approved":
            set_prospecting(account, cold_version=int(nxt["version"]), cold_submitted=nxt, cold_template_status="approved", cold_template_reason="", cold_next=None)
            log_event(s, "cold_template_promoted", account.id, template=nkey[0])
            return "approved"
        if nstate == "rejected":
            set_prospecting(account, cold_next=None, cold_upgrade_rejected=True)  # never resubmitted by the daily job
            log_event(s, "cold_template_upgrade_rejected", account.id, template=nkey[0], reason=str(reasons.get(nkey) or ""))
            alert_ops(s, account, T.OPS_NEEDS_HELP, [account.agent_name or "Un agente", "cold_template", account.email or "-", f"Meta rechazó el texto nuevo {nkey[0]}; sigue el anterior"])
    key = (T.cold_name(sub["version"]), sub.get("lang") or "es")
    if key not in status:
        return "pending" if (prospecting_cfg(account).get("cold_next") or {}).get("version") else cfg.get("cold_template_status")
    new = _COLD_STATUS.get(str(status[key] or "").upper(), "pending")
    old = cfg.get("cold_template_status")
    if new == old:
        return "pending" if (prospecting_cfg(account).get("cold_next") or {}).get("version") else new  # keep checking while the newer text waits
    reason = str(reasons.get(key) or "")
    set_prospecting(account, cold_template_status=new, cold_template_reason=reason if new == "rejected" else "")
    log_event(s, f"cold_template_{new}", account.id, template=key[0], reason=reason)
    if new == "approved":
        release_cold_queue(s, account)
    elif new == "rejected":
        lang = L.lead_lang(account)
        why = reason or str(status[key] or "").lower() or "?"
        alert_agent(s, account, T.AGENT_ACTION_REQUIRED, [L.agent_hi(account), L.text("alert_cold_template_rejected", lang, reason=why)])
        alert_ops(s, account, T.OPS_NEEDS_HELP, [account.agent_name or "Un agente", "cold_template", account.email or "-",
                                                 f"Meta rechazó {key[0]} ({key[1]}): {why}"])
    return new


def change_lead_lang(s, account: Account, lang: str) -> None:
    """The agent's leads speak another language. Their WhatsApp templates must exist (and be approved) in it:
    if WhatsApp is already connected, submit them now and let the daily check notice the approval."""
    if lang not in L.LANGS:
        return
    L.set_lead_lang(account, lang)
    settings = {**(account.settings or {}), "lang": lang}
    if settings.pop("warm_first", None):  # the agent's own first-message text is written in the old language: back to the standard text
        log_event(s, "warm_first_dropped", account.id, lang=lang)
    account.settings = settings
    log_event(s, "lead_lang_changed", account.id, lang=lang)
    integ = s.execute(select(Integration).where(Integration.account_id == account.id, Integration.provider == "meta")).scalar_one_or_none()
    if integ and integ.status == "active" and integ.token_enc:
        from .engine import agent_wa

        wa = agent_wa(s, account)
        wa.waba_id = wa.waba_id or (integ.external or {}).get("waba_id", "")
        submit_templates(s, account, wa)
        jobs.schedule(s, "check_templates", utcnow() + timedelta(minutes=1), account_id=account.id, dedupe_key=f"check_templates:{account.id}",
                      reuse=True, payload={"since": utcnow().isoformat()})


def _pick_phone_number(numbers: list[dict], account: Account) -> str:
    """Coexistence signup only tells us the WABA: find its phone number (prefer the agent's own)."""
    if not numbers:
        raise WhatsAppError("No phone number found in the WhatsApp account")
    mine = "".join(ch for ch in (account.personal_whatsapp or "") if ch.isdigit())
    for n in numbers:
        digits = "".join(ch for ch in n.get("display_phone_number", "") if ch.isdigit())
        if mine and digits and (digits.endswith(mine[-9:]) or mine.endswith(digits[-9:])):
            return n["id"]
    return numbers[0]["id"]


COEXISTENCE_SYNCS = ("smb_app_state_sync",)  # never "history"


def connect_meta(s, account: Account, *, code: str, waba_id: str, phone_number_id: str | None = None) -> dict:
    """Called right after Embedded Signup finishes. The code expires in ~30s."""
    st = get_settings()
    if st.whatsapp_mode == "fake":
        token = "fake-token"
        waba_id = waba_id or "fake-waba"
        phone_number_id = phone_number_id or f"fake-phone-{account.id}"
        wa = FakeWhatsApp(phone_number_id=phone_number_id, waba_id=waba_id)
    else:
        token = exchange_code_for_token(code)
        if not waba_id:  # the page came back from a full-page login: only the code arrives, Meta's window never told us which account
            ids = waba_ids_from_token(token)
            if len(ids) != 1:
                raise WhatsAppError("No he podido saber qué cuenta de WhatsApp Business has conectado.")
            waba_id = ids[0]
        if not phone_number_id:
            phone_number_id = _pick_phone_number(list_phone_numbers(waba_id, token), account)
        wa = WhatsAppClient(token, phone_number_id, waba_id)
    return _finish_connect(s, account, token=token, waba_id=waba_id, phone_number_id=phone_number_id, wa=wa)


def attach_existing(s, account: Account, *, waba_id: str, phone_number_id: str, token: str) -> dict:
    """Recovery from the ops console: Meta already shows the agent as connected but our server never got the signup code (the
    page lost its link with Meta's window). Uses a token that can see that WhatsApp account (the app's system-user token);
    nothing is saved unless Meta answers for that phone number first. Returns {"ok": True, ...} or {"ok": False, "error"}."""
    st = get_settings()
    if st.whatsapp_mode == "fake":
        wa = FakeWhatsApp(phone_number_id=phone_number_id, waba_id=waba_id)
    else:
        try:
            info = get_phone_number(phone_number_id, token)
        except WhatsAppError as e:
            return {"ok": False, "error": f"Meta no deja ver ese número con este token: {e}"}
        if not info:
            return {"ok": False, "error": "Meta no ha devuelto datos de ese número."}
        wa = WhatsAppClient(token, phone_number_id, waba_id)
    return _finish_connect(s, account, token=token, waba_id=waba_id, phone_number_id=phone_number_id, wa=wa)


def _finish_connect(s, account: Account, *, token: str, waba_id: str, phone_number_id: str, wa) -> dict:
    st = get_settings()
    upsert_integration(s, account.id, "meta", external={"waba_id": waba_id, "phone_number_id": phone_number_id}, token_enc=encrypt(token))
    info = {}
    if st.whatsapp_mode != "fake":
        subscribe_app_to_waba(waba_id, token)
        # Coexistence: we never ask Meta for the agent's chat history (founder decision: it takes long and we do not need it; the agent is
        # told to choose "No compartir" on the phone). Only the contact sync is requested (within 24h of onboarding).
        for sync_type in COEXISTENCE_SYNCS:
            try:
                sync_smb_app_data(phone_number_id, token, sync_type)
            except WhatsAppError as e:
                log.warning("smb sync %s failed: %s", sync_type, e)
        try:
            info = get_phone_number(phone_number_id, token)
        except WhatsAppError:
            pass
    integ = s.execute(select(Integration).where(Integration.account_id == account.id, Integration.provider == "meta")).scalar_one()
    integ.external = {**integ.external, "display_phone_number": info.get("display_phone_number", ""), "verified_name": info.get("verified_name", "")}
    if not account.personal_whatsapp:  # alerts default to the number they just connected; the chat lets them change it
        account.personal_whatsapp = normalize_phone(info.get("display_phone_number")) or ""
    account.last_agent_activity_at = utcnow()
    check_meta_payment(s, account, token=token, waba_id=waba_id)
    results = submit_templates(s, account, wa)
    advance(account, "waiting_templates")
    jobs.schedule(s, "check_templates", utcnow() + timedelta(minutes=1), account_id=account.id, dedupe_key=f"check_templates:{account.id}", reuse=True)
    log_event(s, "meta_connected", account.id, waba_id=waba_id, phone_number_id=phone_number_id)
    return {"ok": True, "templates": results}


def check_meta_payment(s, account: Account, *, token: str | None = None, waba_id: str | None = None) -> str:
    """Asks Meta whether the agent's WhatsApp Business account has a payment method and remembers the answer next to the connection.
    A warning only (it never holds the account back): the onboarding shows what to do, /admin shows the state, and the operator is told once."""
    from .whatsapp import waba_payment_state

    integ = s.execute(select(Integration).where(Integration.account_id == account.id, Integration.provider == "meta")).scalar_one_or_none()
    if integ is None:
        return "unknown"
    ext = dict(integ.external or {})
    if get_settings().whatsapp_mode == "fake":
        from .whatsapp import FakeWhatsApp
        state, detail = FakeWhatsApp.payment_state, ""
    else:
        tok = token if token is not None else (decrypt(integ.token_enc) if integ.token_enc else "")
        state, detail = waba_payment_state(waba_id or ext.get("waba_id") or "", tok) if tok else ("unknown", "no token")
    before = ext.get("payment_state")
    integ.external = {**ext, "payment_state": state, "payment_detail": detail, "payment_checked_at": utcnow().isoformat()}
    log_event(s, "meta_payment_checked", account.id, state=state)
    if state == "missing" and before != "missing":
        alert_ops(s, account, T.OPS_NEEDS_HELP, [account.agent_name or f"cuenta {account.id}", "pago de Meta", account.personal_whatsapp or "-",
                                                 "su cuenta de WhatsApp Business no tiene método de pago: Meta no entregará mensajes"])
    return state


def link_test_number(s, account: Account) -> None:
    """Dev/pilot: use the Meta test number from the environment for this account."""
    st = get_settings()
    upsert_integration(s, account.id, "meta", external={"waba_id": st.wa_waba_id, "phone_number_id": st.wa_phone_number_id, "test_number": True}, token_enc="")


@jobs.handler("check_templates")
def job_check_templates(s, job):
    """Activate the account automatically once the first-contact template is approved. Also tracks the agent's cold
    template (prospecting), which never holds the account back."""
    from .engine import agent_wa

    account = s.get(Account, job.account_id)
    if account.status == "paused":
        return
    try:
        wa = agent_wa(s, account)
        if not wa.waba_id:
            integ = s.execute(select(Integration).where(Integration.account_id == account.id, Integration.provider == "meta")).scalar_one_or_none()
            wa.waba_id = (integ.external or {}).get("waba_id", "") if integ else ""
        listed = wa.list_templates()
        status = {(t["name"], t.get("language", "es")[:2]): t.get("status") for t in listed}
        reasons = {(t["name"], t.get("language", "es")[:2]): t.get("rejected_reason") for t in listed if t.get("rejected_reason") not in (None, "", "NONE")}
    except WhatsAppError as e:
        status, reasons, err = {}, {}, str(e)
        log.warning("template check failed: %s", err)
    lang = L.lead_lang(account)
    integ_row = s.execute(select(Integration).where(Integration.account_id == account.id, Integration.provider == "meta")).scalar_one_or_none()
    if integ_row is not None and status:  # remembered so the first message can use the newest approved text (engine.first_contact_template)
        integ_row.external = {**(integ_row.external or {}), "tpl_status": {f"{n}:{lg}": st for (n, lg), st in status.items() if n.startswith("lead_first_contact")}}
    cold = refresh_cold_status(s, account, status, reasons)
    warm = refresh_warm_status(s, account, status, reasons)
    since = job.created_at
    try:
        since = max(since, datetime.fromisoformat((job.payload or {}).get("since", "")))
    except ValueError:
        pass
    keep_checking = utcnow() - since < timedelta(days=3)
    v3 = status.get((T.LEAD_FIRST_CONTACT_V3.name, lang))
    v2 = status.get((T.LEAD_FIRST_CONTACT.name, lang))
    known = [x for x in (v3, v2) if x]
    first = "APPROVED" if "APPROVED" in known else ("REJECTED" if known and all(x == "REJECTED" for x in known) else None)
    v3_waiting = v3 not in (None, "APPROVED", "REJECTED")  # still with Meta: keep checking so the newer text is used as soon as it is approved
    if first == "APPROVED":
        if account.status == "onboarding":
            account.status = "live"
            advance(account, "done")
            log_event(s, "account_live", account.id)
            alert_agent(s, account, T.AGENT_LIVE, [L.agent_hi(account)])
            from . import prospecting
            from .engine import rearm_queued_leads
            prospecting.activate_if_requested(s, account)
            rearm_queued_leads(s, account)
        again = cold == "pending" or warm == "pending" or v3_waiting  # only the newer first message or the agent's cold template is still waiting for Meta
    elif first == "REJECTED":
        log_event(s, "template_rejected", account.id, template=T.LEAD_FIRST_CONTACT.name)
        alert_agent(s, account, T.AGENT_ACTION_REQUIRED, [L.agent_hi(account), L.text("alert_template_rejected", L.lead_lang(account))])
        again = False  # the operator fixes it; checking again would repeat the alert
    else:
        again = True
    if again and keep_checking:
        job.status = "pending"
        job.run_at = utcnow() + timedelta(minutes=10)
