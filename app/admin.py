"""Internal ops console (/admin). Also what you record for Meta App Review:
video 1 = send a message from here and show it arriving in WhatsApp; video 2 = create a template from here."""
import html
import json
from datetime import timedelta
import secrets
from collections import Counter

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from sqlalchemy import func, select

from . import jobs as jobmod, onboarding, prospecting, templates as T
from .config import get_settings
from .db import session_scope, utcnow
from .engine import agent_wa, do_handoff, handle_inbound, ingest_lead, is_sandbox, log_event, sparrow_wa
from .guards import is_cold, normalize_phone
from .models import Account, Event, Integration, Job, Lead, LlmTurn, Meeting, Message
from . import casafari, coldmsg, engine, lang as L
from .web import templates as jinja
from .whatsapp import WhatsAppError

security = HTTPBasic()


def auth(creds: HTTPBasicCredentials = Depends(security)):
    st = get_settings()
    if st.whatsapp_mode == "live" and st.admin_password in ("", "change-me"):
        raise HTTPException(503, "Set ADMIN_PASSWORD (and ADMIN_USER) in the environment before using the admin console.")
    ok = secrets.compare_digest(creds.username, st.admin_user) and secrets.compare_digest(creds.password, st.admin_password)
    if not ok:
        raise HTTPException(401, headers={"WWW-Authenticate": "Basic"})
    return creds.username


router = APIRouter(prefix="/admin", dependencies=[Depends(auth)])

FUNNEL = ["lead_received", "first_message_sent", "nudge_2_sent", "nudge_3_sent", "replied", "guide_sent", "chase_sent", "lead_qualified", "lead_sold", "slots_offered", "meeting_booked", "handoff", "opted_out"]


def _back(url: str, msg: str = "") -> RedirectResponse:
    sep = "&" if "?" in url else "?"
    return RedirectResponse(f"{url}{sep}msg={msg}" if msg else url, status_code=303)


@router.get("", response_class=HTMLResponse)
def dashboard(request: Request, msg: str = "", all: int = 0):
    """Real agents only: simulator accounts and nameless auto-created accounts are hidden (and out of the funnel) unless ?all=1."""
    with session_scope() as s:
        every = s.execute(select(Account).order_by(Account.id.desc())).scalars().all()
        sandbox_ids = {a.id for a in every if is_sandbox(a)}
        empty = [a for a in every if a.id not in sandbox_ids and not (a.agent_name or "").strip()]
        accounts = every if all else [a for a in every if a.id not in sandbox_ids and (a.agent_name or "").strip()]
        leads_q = select(Lead).order_by(Lead.updated_at.desc()).limit(50)
        counts_q = select(Event.name, func.count()).group_by(Event.name)
        if sandbox_ids and not all:
            leads_q = select(Lead).where(Lead.account_id.notin_(sandbox_ids)).order_by(Lead.updated_at.desc()).limit(50)
            counts_q = select(Event.name, func.count()).where(Event.account_id.is_(None) | Event.account_id.notin_(sandbox_ids)).group_by(Event.name)
        counts_q = counts_q.where(Event.lead_id.is_(None) | Event.lead_id.notin_(select(Lead.id).where(Lead.is_test.is_(True))))  # test leads are not in the funnel
        leads = s.execute(leads_q).scalars().all()
        counts = Counter(dict(s.execute(counts_q).all()))
        meetings = s.execute(select(Meeting).where(Meeting.is_test.is_(False)).order_by(Meeting.start.desc()).limit(20)).scalars().all()
        meta_notices = s.execute(select(Event).where(Event.name.like("webhook_%"), Event.name != "webhook_history").order_by(Event.id.desc()).limit(25)).scalars().all()
        history_n = s.execute(select(func.count()).select_from(Event).where(Event.name == "webhook_history", Event.at > utcnow() - timedelta(hours=24))).scalar_one()
        failed_jobs = s.execute(select(Job).where(Job.status == "failed").order_by(Job.id.desc()).limit(10)).scalars().all()
        help_requests = s.execute(select(Event).where(Event.name == "onboarding_help_requested").order_by(Event.id.desc()).limit(10)).scalars().all()
        return jinja.TemplateResponse(request, "admin_dashboard.html", {
            "accounts": accounts, "leads": leads, "funnel": [(n, counts.get(n, 0)) for n in FUNNEL], "hidden": len(every) - len(accounts), "show_all": bool(all),
            "meetings": meetings, "meta_notices": meta_notices, "history_n": history_n, "failed_jobs": failed_jobs, "help_requests": help_requests, "msg": msg, "base_url": get_settings().base_url,
        })


def delete_account(s, account_id: int) -> dict:
    """Erase one account for good: its leads, chats, AI turns, meetings, jobs, events and connections. Not undoable."""
    from sqlalchemy import delete

    lead_ids = list(s.execute(select(Lead.id).where(Lead.account_id == account_id)).scalars())
    n = {"leads": len(lead_ids)}
    if lead_ids:
        for model in (Message, LlmTurn, Meeting):
            s.execute(delete(model).where(model.lead_id.in_(lead_ids)))
        s.execute(delete(Job).where(Job.lead_id.in_(lead_ids)))
        s.execute(delete(Event).where(Event.lead_id.in_(lead_ids)))
    s.execute(delete(Job).where(Job.account_id == account_id))
    s.execute(delete(Event).where(Event.account_id == account_id))
    s.execute(delete(Meeting).where(Meeting.account_id == account_id))
    s.execute(delete(Integration).where(Integration.account_id == account_id))
    s.execute(delete(Lead).where(Lead.account_id == account_id))
    s.execute(delete(Account).where(Account.id == account_id))
    return n


def _cleanup_rows(s) -> list[dict]:
    """Every account with what deleting it would erase. `keep` is the default choice: only accounts with a WhatsApp connection survive; everything else is ticked for deletion."""
    rows = []
    with_meta = {i.account_id for i in s.execute(select(Integration).where(Integration.provider == "meta")).scalars()}
    for a in s.execute(select(Account).order_by(Account.id)).scalars():
        leads = s.execute(select(func.count()).select_from(Lead).where(Lead.account_id == a.id)).scalar()
        rows.append({"a": a, "leads": leads, "meta": a.id in with_meta, "sandbox": is_sandbox(a), "keep": a.id in with_meta})
    return rows


@router.get("/cleanup", response_class=HTMLResponse)
def cleanup_page(request: Request, msg: str = ""):
    with session_scope() as s:
        return jinja.TemplateResponse(request, "admin_cleanup.html", {"rows": _cleanup_rows(s), "msg": msg})


@router.post("/cleanup")
async def cleanup_do(request: Request):
    """Deletes the ticked accounts. Needs the word BORRAR typed, and refuses to touch an account that is live or connected to WhatsApp unless it was ticked on purpose."""
    form = await request.form()
    if str(form.get("confirm", "")).strip() != "BORRAR":
        return _back("/admin/cleanup", "Escribe BORRAR para confirmar")
    ids = sorted({int(v) for k, v in form.multi_items() if k == "delete" and str(v).isdigit()})
    if not ids:
        return _back("/admin/cleanup", "No has marcado ninguna cuenta")
    with session_scope() as s:
        total = 0
        for i in ids:
            if s.get(Account, i) is not None:
                total += delete_account(s, i)["leads"]
                log_event(s, "account_deleted_by_operator", None, None, deleted_account=i)
    return _back("/admin/cleanup", f"Borradas {len(ids)} cuentas ({total} leads)")


@router.get("/managed", response_class=HTMLResponse)
def managed_page(request: Request, msg: str = ""):
    """Flow B (Sparrow manages everything from one shared number): setup status, the shared template, the agents and the lead pipeline."""
    from . import managed

    st = get_settings()
    with session_scope() as s:
        pool = managed.ensure_pool(s)
        agents = [a for a in s.execute(select(Account).order_by(Account.id.desc())).scalars() if (a.settings or {}).get("buyer")]
        quality = s.execute(select(Event).where(Event.name == "managed_quality").order_by(Event.id.desc())).scalars().first()
        sold = Counter(e.account_id for e in s.execute(select(Event).where(Event.name == "lead_sold")).scalars())
        offered = Counter(e.account_id for e in s.execute(select(Event).where(Event.name == "lead_offer")).scalars())
        pipeline = dict(s.execute(select(Lead.status, func.count()).where(Lead.account_id == pool.id).group_by(Lead.status)).all())
        rows = [{"a": a, "zones": ", ".join(z["name"] for z in (a.settings or {}).get("zones") or []), "offered": offered.get(a.id, 0), "sold": sold.get(a.id, 0),
                 "pending": a.status != "live"} for a in agents]
        needed = [t.name for t in managed.shared_templates()] + [T.LEAD_OFFER.name + " (número de alertas de Sparrow)"]
        statuses = managed.template_statuses() if managed.ready() and st.whatsapp_mode != "fake" else {}
        pcfg = (pool.settings or {}).get("prospecting") or {}
        return jinja.TemplateResponse(request, "admin_managed.html", {
            "msg": msg, "ready": managed.ready(), "enabled": st.managed_enabled, "number": bool(st.managed_phone_number_id and st.managed_wa_token and st.managed_waba_id),
            "rows": rows, "needed": needed, "statuses": statuses, "quality": (quality.data or {}).get("rating") if quality else "", "brand": managed.brand(),
            "price": st.managed_lead_price_eur, "pool_on": bool(pcfg.get("enabled")), "n_zones": len(pcfg.get("locations") or []), "pipeline": pipeline,
            "prospecting_global": st.prospecting_enabled,
            "promo_n": st.managed_promo_leads, "promo_price": st.managed_promo_price_eur,
            "prices_text": "\n".join(f"{k} = {v}" for k, v in ((pool.settings or {}).get("zone_prices") or {}).items()),
            "zone_names": ", ".join(f"{l['name']} ({l['id']})" for l in pcfg.get("locations") or []),
        })


@router.post("/managed/prices")
def managed_prices(prices: str = Form("")):
    """Zone rates for flow B: one `place id = euros` per line (see managed.price_for)."""
    from . import managed

    table, bad = {}, []
    for line in (prices or "").splitlines():
        if not line.strip():
            continue
        try:
            k, v = [x.strip() for x in line.replace(":", "=").split("=", 1)]
            if not k.isdigit() or not 0 < int(v) <= 500:
                raise ValueError
            table[str(int(k))] = int(v)
        except ValueError:
            bad.append(line.strip()[:40])
    if bad:
        return _back("/admin/managed", "No entiendo: " + "; ".join(bad) + ". Usa «id = euros», máximo 500.")
    with session_scope() as s:
        pool = managed.ensure_pool(s)
        pool.settings = {**(pool.settings or {}), "zone_prices": table}
    return _back("/admin/managed", f"Precios guardados ({len(table)} zonas)")


@router.post("/managed/templates")
def managed_templates():
    from . import managed

    try:
        rows = managed.submit_shared_templates()
    except WhatsAppError as e:
        return _back("/admin/managed", f"No se pudo: {e}")
    ok = sum(1 for r in rows if r["ok"])
    hook = managed.subscribe_shared_number()
    return _back("/admin/managed", f"Plantillas enviadas a Meta: {ok} de {len(rows)}" + ("" if ok == len(rows) else " (las que ya existían no se repiten)") + f" · Avisos del número: {hook}")


@router.post("/managed/approve/{account_id}")
def managed_approve(account_id: int):
    from . import managed

    with session_scope() as s:
        ok = managed.approve_buyer(s, account_id)
    return _back("/admin/managed", "Agente aprobada: ya recibe ofertas" if ok else "No encontrada")


@router.post("/managed/accounts")
def managed_create(agent_name: str = Form(...), agency: str = Form(""), phone: str = Form(...), zones: str = Form(""), email: str = Form("")):
    """Creates an agent by hand (the public page is /alta). Zones: names separated by commas, turned into CASAFARI places."""
    from . import managed, zones as zmod

    with session_scope() as s:
        places, missing = [], []
        for n in [x.strip() for x in zones.split(",") if x.strip()][: managed.MAX_ZONES]:
            p = zmod.resolve(s, n)
            (places if p else missing).append(p or n)
        try:
            managed.create_buyer(s, name=agent_name, agency=agency, phone=phone, zones=places, email=email, approved=True)
        except ValueError as e:
            return _back("/admin/managed", str(e))
    return _back("/admin/managed", "Agente creada" + (f". No encontré: {', '.join(missing)}" if missing else ""))


@router.post("/accounts")
def create_account(agent_name: str = Form(...), agency: str = Form(""), zones: str = Form(""), personal_whatsapp: str = Form("")):
    with session_scope() as s:
        acc = Account(agent_name=agent_name, agency=agency, zones=zones, personal_whatsapp=normalize_phone(personal_whatsapp) or "")
        s.add(acc)
        s.flush()
        return _back(f"/admin/accounts/{acc.id}", "Cuenta creada")


@router.get("/accounts/{account_id}", response_class=HTMLResponse)
def account_page(request: Request, account_id: int, msg: str = ""):
    with session_scope() as s:
        acc = s.get(Account, account_id)
        if not acc:
            raise HTTPException(404)
        leads = s.execute(select(Lead).where(Lead.account_id == acc.id).order_by(Lead.updated_at.desc())).scalars().all()
        integ = onboarding.integrations_status(s, acc)
        tpl_status, tpl_error = [], ""
        if "meta" in integ:
            try:
                tpl_status = agent_wa(s, acc).list_templates()
            except Exception as e:  # the console must still open if Meta is down
                tpl_error = str(e)
        events = s.execute(select(Event).where(Event.account_id == acc.id).order_by(Event.id.desc()).limit(40)).scalars().all()
        return jinja.TemplateResponse(request, "admin_account.html", {
            "events": events, "a": acc, "leads": leads, "integ": integ, "tpl_status": tpl_status, "tpl_error": tpl_error, "msg": msg,
            "base_url": get_settings().base_url, "agent_templates": T.AGENT_TEMPLATES,
            "prospecting": prospecting_line(s, acc),
        })


@router.post("/accounts/{account_id}/action")
def account_action(account_id: int, action: str = Form(...)):
    with session_scope() as s:
        acc = s.get(Account, account_id)
        url = f"/admin/accounts/{account_id}"
        if action == "link_test_number":
            onboarding.link_test_number(s, acc)
            return _back(url, "Número de prueba vinculado")
        if action == "submit_templates":
            try:
                res = onboarding.submit_templates(s, acc, agent_wa(s, acc))
            except WhatsAppError as e:
                return _back(url, f"Error: {e}")
            jobmod.schedule(s, "check_templates", utcnow() + timedelta(minutes=1), account_id=acc.id, dedupe_key=f"check_templates:{acc.id}", reuse=True)
            ok = sum(1 for r in res if r["ok"])
            errs = "; ".join(f"{r['name']}: {r['error']}" for r in res if not r["ok"])[:300]
            return _back(url, f"Plantillas enviadas a Meta: {ok}/{len(res)} {errs}")
        if action == "go_live":
            acc.status = "live"
            log_event(s, "account_live", acc.id, manual=True)
            prospecting.activate_if_requested(s, acc)
            from .engine import rearm_queued_leads
            rearm_queued_leads(s, acc)
            return _back(url, "Cuenta activa")
        if action == "pause":
            acc.status = "paused"
            return _back(url, "Cuenta en pausa")
        return _back(url)


@router.post("/accounts/{account_id}/check_payment")
def check_payment(account_id: int):
    """Asks Meta now whether this agent's WhatsApp Business account has a payment method."""
    with session_scope() as s:
        acc = s.get(Account, account_id)
        if acc is None:
            raise HTTPException(404)
        state = onboarding.check_meta_payment(s, acc)
        detail = ((s.execute(select(Integration).where(Integration.account_id == account_id, Integration.provider == "meta")).scalar_one_or_none() or Integration()).external or {}).get("payment_detail", "")
    return _back(f"/admin/accounts/{account_id}", {"ok": "Pago de Meta: OK", "missing": "Pago de Meta: FALTA el método de pago",
                                                   "unknown": "Pago de Meta: no se pudo comprobar" + (f" ({detail})" if detail else "")}[state])


@router.post("/accounts/{account_id}/test_lead")
def test_lead(account_id: int, name: str = Form(...), phone: str = Form(...), zone: str = Form(""), property_type: str = Form("piso"),
              test: str = Form(""), any_hour: str = Form("")):  # an unchecked checkbox sends nothing, so "" must mean "not a test"
    with session_scope() as s:
        acc = s.get(Account, account_id)
        if test:  # rehearsals must be repeatable: the old test lead with this number (and its chat, jobs, meeting) goes first
            p = normalize_phone(phone)
            old = s.execute(select(Lead).where(Lead.account_id == acc.id, Lead.phone == p, Lead.is_test.is_(True))).scalar_one_or_none() if p else None
            if old is not None:
                prospecting.delete_lead(s, old)
        lead, result = ingest_lead(s, acc, {"name": name, "phone": phone, "zone": zone, "property_type": property_type, "source": "admin"},
                                   is_test=bool(test), any_hour=bool(test and any_hour))
        return _back(f"/admin/accounts/{account_id}", f"Lead: {result}")


@router.post("/accounts/{account_id}/send")
def send_message(account_id: int, to: str = Form(...), kind: str = Form("hello_world"), text: str = Form("")):
    """App Review video 1: a message sent from our app, received in WhatsApp."""
    with session_scope() as s:
        acc = s.get(Account, account_id)
        phone = normalize_phone(to)
        if not phone:
            return _back(f"/admin/accounts/{account_id}", "Número no válido")
        if s.execute(select(Lead.id).where(Lead.account_id == acc.id, Lead.phone == phone)).first():
            # Leads are only ever messaged through send_to_lead (opt-out, hours, window checks)
            return _back(f"/admin/accounts/{account_id}", "Ese número es un lead: usa el flujo normal, no este envío manual")
        wa = agent_wa(s, acc)
        try:
            if kind == "hello_world":
                wid = wa.send_raw_template(phone, "hello_world", "en_US")
                body = "hello_world"
            else:
                wid = wa.send_text(phone, text)
                body = text
        except WhatsAppError as e:
            return _back(f"/admin/accounts/{account_id}", f"Error de WhatsApp: {e}")
        s.add(Message(account_id=acc.id, direction="out", sender="system", type="text" if kind != "hello_world" else "template",
                      text=body, wa_message_id=wid, status="sent"))
        return _back(f"/admin/accounts/{account_id}", f"Enviado ({wid})")


@router.post("/sparrow/templates")
def sparrow_templates():
    """Submit the Sparrow-number templates (needs-you alerts) to the Sparrow WABA."""
    st = get_settings()
    wa = sparrow_wa()
    if not wa or not st.sparrow_waba_id:
        return _back("/admin", "Configura SPARROW_PHONE_NUMBER_ID, SPARROW_WA_TOKEN y SPARROW_WABA_ID")
    wa.waba_id = st.sparrow_waba_id
    res = []
    for tpl in T.SPARROW_TEMPLATES:
        for lang in (("es",) if tpl is T.OPS_NEEDS_HELP else ("es", "fr", "en")):  # agents get their alerts in their own language
            try:
                wa.create_template(tpl, language=lang)
                res.append(f"{tpl.name}/{lang}: ok")
            except WhatsAppError as e:
                res.append(f"{tpl.name}/{lang}: {e}")
    return _back("/admin", "; ".join(res)[:400])


@router.get("/leads/{lead_id}", response_class=HTMLResponse)
def lead_page(request: Request, lead_id: int, msg: str = ""):
    with session_scope() as s:
        lead = s.get(Lead, lead_id)
        if not lead:
            raise HTTPException(404)
        acc = s.get(Account, lead.account_id)
        msgs = s.execute(select(Message).where(Message.lead_id == lead.id).order_by(Message.id)).scalars().all()
        meeting = s.execute(select(Meeting).where(Meeting.lead_id == lead.id)).scalar_one_or_none()
        turns = s.execute(select(LlmTurn).where(LlmTurn.lead_id == lead.id).order_by(LlmTurn.id.desc()).limit(5)).scalars().all()
        jobs_ = s.execute(select(Job).where(Job.lead_id == lead.id).order_by(Job.id.desc())).scalars().all()
        events = s.execute(select(Event).where(Event.lead_id == lead.id).order_by(Event.id)).scalars().all()
        return jinja.TemplateResponse(request, "admin_lead.html", {
            "lead": lead, "a": acc, "msgs": msgs, "meeting": meeting, "turns": turns, "jobs": jobs_, "events": events, "msg": msg,
        })


@router.post("/leads/{lead_id}/action")
def lead_action(lead_id: int, action: str = Form(...)):
    with session_scope() as s:
        lead = s.get(Lead, lead_id)
        acc = s.get(Account, lead.account_id)
        url = f"/admin/leads/{lead_id}"
        if action == "pause_ai":
            lead.human_owned = True
            jobmod.cancel(s, lead.id, ["ai_turn", "followup", "first_contact", "mark_no_reply"])
            return _back(url, "IA en pausa para este lead")
        if action == "resume_ai":
            lead.human_owned = False
            if lead.status == "handoff":
                lead.status = "in_conversation"
            jobmod.schedule(s, "ai_turn", utcnow(), lead_id=lead.id, account_id=acc.id, dedupe_key=f"ai_turn:{lead.id}", reuse=True, replace_run_at=True)
            return _back(url, "IA reanudada")
        if action == "handoff":
            do_handoff(s, acc, lead, "manual desde admin", notify_lead=False)
            return _back(url, "Handoff hecho")
        if action == "do_not_contact":
            lead.do_not_contact = True
            lead.status = "opted_out"
            jobmod.cancel(s, lead.id, ["ai_turn", "followup", "first_contact", "mark_no_reply", "reminder"])
            log_event(s, "opted_out", acc.id, lead.id, source="admin")
            return _back(url, "Marcado como no contactar")
        if action in ("held_yes", "held_no"):  # did the valuation meeting really happen? (the agent tells you; no schema change: a code-only key on the lead)
            lead.facts = {**(lead.facts or {}), "_meeting_held": "yes" if action == "held_yes" else "no"}
            log_event(s, "meeting_held", acc.id, lead.id, value="yes" if action == "held_yes" else "no")
            return _back(url, "Marcada: la reunión " + ("se hizo" if action == "held_yes" else "NO se hizo"))
        return _back(url)


# ---------------------------------------------------------------- prospecting (one line per account)

def prospecting_line(s, acc: Account) -> dict:
    """What the console shows per account: on/off, zone, leads today, last run, why it is paused, template status."""
    cfg = prospecting.config_for(acc)
    last = s.execute(select(Event).where(Event.account_id == acc.id, Event.name == "prospect_run").order_by(Event.at.desc(), Event.id.desc()).limit(1)).scalar_one_or_none()
    d = (last.data or {}) if last else {}
    return {
        "account_id": acc.id,
        "name": acc.agent_name,
        "enabled": bool(cfg.get("enabled")),
        "zone": cfg.get("zone_name") or "",
        "leads_today": prospecting.created_today(s, acc),
        "daily_cap": prospecting.effective_cap(cfg),
        "last_run": {"at": last.at.isoformat(timespec="minutes"), "fetched": d.get("fetched", 0), "created": d.get("created", 0),
                     "searches": d.get("searches", 0), "error": d.get("error", "")} if last else None,
        "paused_reason": cfg.get("paused_reason") or "",
        "cold_template_status": cfg.get("cold_template_status") or "",
    }


@router.get("/billing", response_class=HTMLResponse)
def billing_page(month: str = ""):
    """What each agent owes for one month. The agent pays when the meeting is SCHEDULED: every meeting our assistant books in their
    calendar counts (test meetings left out, one per lead), even if they later delete or move the event. The other columns are
    information: whether the event is still in their calendar, and owners who asked to cancel in chat (a person decides about a credit)."""
    from datetime import datetime as _dt

    e = html.escape
    try:
        first = _dt.strptime(month, "%Y-%m")
    except ValueError:
        first = utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    last = (first.replace(year=first.year + (first.month == 12), month=first.month % 12 + 1))
    fee = get_settings().meeting_fee_eur
    rows, total = [], 0
    with session_scope() as s:
        changed_ids = {lid for (lid,) in s.execute(select(Event.lead_id).where(Event.name == "meeting_change_requested")).all()}
        for acc in s.execute(select(Account).order_by(Account.id)).scalars():
            ms = s.execute(select(Meeting).where(Meeting.account_id == acc.id, Meeting.is_test.is_(False),
                                                 Meeting.created_at >= first, Meeting.created_at < last)).scalars().all()
            if not ms:
                continue
            deleted = [m for m in ms if m.status == "cancelled"]
            review = [m for m in ms if m.lead_id in changed_ids]
            total += len(ms) * fee
            rows.append(f"<tr><td><a href='/admin/accounts/{acc.id}'>{e(acc.agent_name or str(acc.id))}</a></td><td><b>{len(ms)}</b></td>"
                        f"<td>{len(deleted)}</td><td>{len(review)}</td><td><b>{len(ms) * fee} €</b></td></tr>")
    lead_rows, lead_total = [], 0
    with session_scope() as s2:
        for acc in s2.execute(select(Account).order_by(Account.id)).scalars():
            sold = [x for x in s2.execute(select(Event).where(Event.name == "lead_sold", Event.account_id == acc.id, Event.at >= first, Event.at < last)).scalars()]
            if sold:
                amount = sum(int((x.data or {}).get("price") or 0) for x in sold)
                lead_total += amount
                lead_rows.append(f"<tr><td><a href='/admin/accounts/{acc.id}'>{e(acc.agent_name or str(acc.id))}</a></td><td><b>{len(sold)}</b></td><td><b>{amount} €</b></td></tr>")
    with session_scope() as s3:  # of the leads sold this month: how many ended in a real meeting? (marked by hand on the lead page)
        sold_ids = [x.lead_id for x in s3.execute(select(Event).where(Event.name == "lead_sold", Event.at >= first, Event.at < last)).scalars()]
        marks = [((s3.get(Lead, i).facts or {}).get("_meeting_held") or "") for i in sold_ids if s3.get(Lead, i) is not None]
    held_line = (f"<p>De {len(marks)} leads vendidos, reunión realizada: <b>{marks.count('yes')} sí</b>, {marks.count('no')} no, {marks.count('') } sin marcar "
                 f"(se marca en la ficha de cada lead).</p>") if marks else ""
    leads_html = (f"<h2>Leads aceptados por agentes (flujo B)</h2><p>Cada lead que un agente acepta se cobra al precio con el que lo aceptó.</p>{held_line}"
                  f"<table border='1' cellpadding='6' cellspacing='0'><tr><th>Agente</th><th>Leads aceptados</th><th>Importe</th></tr>"
                  f"{''.join(lead_rows) or '<tr><td colspan=3>Ninguno este mes</td></tr>'}</table><p><b>Total leads: {lead_total} €</b></p>")
    head = "<tr><th>Agente</th><th>Reservadas (se cobran)</th><th>Evento borrado por el agente</th><th>Revisar: el lead pidió cancelar/cambiar</th><th>Importe</th></tr>"
    return HTMLResponse(f"<!doctype html><meta charset='utf-8'><title>Facturación · Sparrow Ops</title><p><a href='/admin'>← Ops</a></p>"
                        f"<h1>Facturación {first:%Y-%m}</h1><p>El agente paga cuando la cita se agenda: {fee} € por cada cita reservada en nuestros chats, "
                        f"aunque luego borre o mueva el evento. Citas de prueba excluidas. Mes por fecha de reserva. Otro mes: <code>?month=AAAA-MM</code></p>"
                        f"<table border='1' cellpadding='6' cellspacing='0'>{head}{''.join(rows) or '<tr><td colspan=5>Ninguna cita este mes</td></tr>'}</table><p><b>Total: {total} €</b></p>{leads_html}")


@router.get("/prospecting", response_class=HTMLResponse)
def prospecting_page(msg: str = ""):
    """Minimal console: one line per account that has prospecting set up, with pause / resume."""
    e = html.escape
    rows = []
    with session_scope() as s:
        for acc in s.execute(select(Account).order_by(Account.id.desc())).scalars():
            if not (acc.settings or {}).get("prospecting"):
                continue
            ln = prospecting_line(s, acc)
            lr = ln["last_run"]
            last = f"{lr['at']} · {lr['fetched']} vistos, {lr['created']} nuevos, {lr['searches']} búsquedas" + (f" · error {lr['error']}" if lr["error"] else "") if lr else "—"
            btn = ("pause", "Pausar") if ln["enabled"] else ("resume", "Reanudar")
            rows.append(
                f"<tr><td><a href='/admin/accounts/{ln['account_id']}'>{e(ln['name'] or str(ln['account_id']))}</a></td>"
                f"<td>{'ON' if ln['enabled'] else 'off'}</td><td>{e(ln['zone'])}</td><td>{ln['leads_today']}/{ln['daily_cap']}</td>"
                f"<td>{e(last)}</td><td>{e(ln['paused_reason'] or '—')}</td><td>{e(ln['cold_template_status'] or '—')}</td>"
                f"<td><form method='post' action='/admin/accounts/{ln['account_id']}/prospecting'><button name='action' value='{btn[0]}'>{btn[1]}</button></form></td></tr>")
    head = "<tr><th>Agente</th><th>Estado</th><th>Zona</th><th>Hoy</th><th>Última búsqueda</th><th>Pausa</th><th>Plantilla</th><th></th></tr>"
    flash = f"<p><b>{e(msg)}</b></p>" if msg else ""
    return HTMLResponse(f"<!doctype html><meta charset='utf-8'><title>Prospecting · Sparrow Ops</title><p><a href='/admin'>← Ops</a></p><h1>Prospecting</h1>{flash}"
                        f"<table border='1' cellpadding='6' cellspacing='0'>{head}{''.join(rows) or '<tr><td colspan=8>Ninguna cuenta</td></tr>'}</table>")


@router.post("/accounts/{account_id}/meta_attach")
def meta_attach(account_id: int, waba_id: str = Form(...), phone_number_id: str = Form("")):
    """Meta shows the agent as connected but we never got the signup code: link the existing connection with the app's own token."""
    return _attach(account_id, waba_id.strip(), phone_number_id.strip(), f"/admin/accounts/{account_id}")


def _attach(account_id: int, waba: str, pn: str, back: str):
    if not waba.isdigit() or (pn and not pn.isdigit()):
        return _back(back, "Los identificadores de Meta son solo números")
    token = get_settings().wa_token or get_settings().sparrow_wa_token
    if not token and get_settings().whatsapp_mode != "fake":
        return _back(back, "Falta WA_TOKEN en Railway (el token del sistema de la app)")
    if not pn:  # only the account id is known: ask Meta for its phone number
        if get_settings().whatsapp_mode == "fake":
            pn = "999000111"
        else:
            from .whatsapp import WhatsAppError, list_phone_numbers

            try:
                numbers = list_phone_numbers(waba, token)
            except WhatsAppError as e:
                return _back(back, f"Meta no deja ver esa cuenta con este token: {e}")
            if len(numbers) != 1:
                return _back(back, f"Esa cuenta tiene {len(numbers)} números: indica el ID del número")
            pn = str(numbers[0]["id"])
    with session_scope() as s:
        acc = s.get(Account, account_id)
        if not acc:
            raise HTTPException(404)
        res = onboarding.attach_existing(s, acc, waba_id=waba, phone_number_id=pn, token=token or "fake")
        if not res.get("ok"):
            return _back(back, res["error"])
        log_event(s, "meta_attached_by_operator", acc.id, waba_id=waba, phone_number_id=pn)
        return _back(back, "Conectado: plantillas enviadas a Meta")


@router.get("/meta_scan", response_class=HTMLResponse)
def meta_scan_page(request: Request, msg: str = ""):
    """Read-only: ask Meta who is connected to Sparrow, and match each WhatsApp account with our agents."""
    from . import metascan

    result = metascan.scan()
    with session_scope() as s:
        linked = {}
        for integ in s.execute(select(Integration).where(Integration.provider == "meta")).scalars():
            linked[str((integ.external or {}).get("waba_id", ""))] = integ.account_id
        free = [a for a in s.execute(select(Account).order_by(Account.id.desc())).scalars() if a.id not in set(linked.values()) and a.agent_name]
        candidates = [{"id": a.id, "label": f"#{a.id} {a.agent_name} · {a.agency or ''} · {a.status}/{a.onboarding_step}"} for a in free[:40]]
        stored = _stored_meta_notices(s)
    return jinja.TemplateResponse(request, "admin_meta_scan.html", {"r": result, "linked": linked, "candidates": candidates, "msg": msg, "stored": stored})


def _stored_meta_notices(s, limit: int = 5000) -> list[dict]:
    """Every webhook Meta ever sent us is saved raw. Sum them up per WhatsApp account (ids and counts only, never message text): a connection
    Meta finished without our page knowing leaves its trace here, as an account that talks to us but is linked to no agent."""
    from collections import Counter

    from .models import WebhookEvent

    rows = s.execute(select(WebhookEvent).where(WebhookEvent.provider == "meta").order_by(WebhookEvent.id.desc()).limit(limit)).scalars().all()
    acc: dict[str, dict] = {}
    for ev in rows:
        for entry in (ev.payload or {}).get("entry") or []:
            for ch in entry.get("changes") or []:
                v = ch.get("value") or {}
                field = ch.get("field", "")
                key = str(entry.get("id", ""))
                d = acc.setdefault(key, {"waba_id": key, "first": ev.received_at, "last": ev.received_at, "fields": Counter(), "events": Counter(), "phones": set()})
                d["first"], d["last"] = min(d["first"], ev.received_at), max(d["last"], ev.received_at)
                d["fields"]["messages" if field == "messages" and v.get("messages") else field] += 1
                if v.get("event"):
                    d["events"][str(v["event"])[:40]] += 1
                pn = str((v.get("metadata") or {}).get("phone_number_id") or "")
                if pn:
                    d["phones"].add(pn[:30])
    out = []
    for d in acc.values():
        d["fields"] = ", ".join(f"{k} ×{n}" for k, n in d["fields"].most_common())
        d["events"] = ", ".join(f"{k} ×{n}" for k, n in d["events"].most_common())
        d["phones"] = ", ".join(sorted(d["phones"]))
        out.append(d)
    return sorted(out, key=lambda d: d["last"], reverse=True)[:40]


@router.post("/meta_scan/attach")
def meta_scan_attach(account_id: int = Form(...), waba_id: str = Form(...), phone_number_id: str = Form("")):
    return _attach(account_id, waba_id.strip(), phone_number_id.strip(), "/admin/meta_scan")


@router.get("/accounts/{account_id}/prospecting_setup", response_class=HTMLResponse)
def prospecting_setup_page(request: Request, account_id: int, city: str = "", look: str = "", msg: str = ""):
    """Prospecting for one agent: look up her zones in CASAFARI (free; the Free plan allows 10 different places a day), tick the right
    place for each, and confirm she accepted the risks."""
    with session_scope() as s:
        acc = s.get(Account, account_id)
        if not acc:
            raise HTTPException(404)
        cfg = prospecting.config_for(acc)
        zones = [z.strip() for z in (acc.zones or "").split(",") if z.strip()]
        found, error = [], ""
        if look:
            try:
                cl = casafari.client()
                for z in zones[:prospecting.MAX_LOCATIONS]:
                    places = [p for p in (_place_for_admin(x) for x in cl.find_location(f"{z}, {city}".strip(", "))) if p][:6]
                    found.append({"zone": z, "places": places})
            except casafari.CasafariError as e:
                error = str(e)
        return jinja.TemplateResponse(request, "admin_prospecting_setup.html", {
            "a": acc, "cfg": cfg, "zones": zones, "found": found, "error": error, "city": city or (acc.city or ""), "msg": msg,
            "chosen": prospecting.locations_for(cfg), "default_body": coldmsg.default_body(L.lead_lang(acc)),
            "enabled_global": get_settings().prospecting_enabled, "mode": get_settings().casafari_mode,
            "budget": get_settings().prospecting_daily_token_budget, "run_hour": get_settings().prospecting_run_hour,
        })


def _place_for_admin(loc: dict) -> dict | None:
    from .web import _place

    return _place(loc)


@router.post("/accounts/{account_id}/prospecting_setup")
async def prospecting_setup_save(request: Request, account_id: int):
    form = await request.form()
    picked = []
    for k, v in form.multi_items():
        if k == "place" and "|" in str(v):
            pid, name = str(v).split("|", 1)
            if pid.isdigit():
                picked.append({"id": int(pid), "name": name.strip()[:120]})
    with session_scope() as s:
        acc = s.get(Account, account_id)
        if not acc:
            raise HTTPException(404)
        res = prospecting.apply_setup(s, acc, locations=picked, cold_body=str(form.get("cold_body") or "").strip() or None,
                                      acknowledged=form.get("ack") == "on")
        if not res["ok"]:
            return _back(f"/admin/accounts/{account_id}/prospecting_setup", res["error"])
        state = "en marcha" if res["enabled"] else ("en pausa (reanúdalo a mano)" if res["paused"] else "se encenderá al estar conectada y aprobada")
        return _back("/admin/prospecting", f"Prospección guardada ({', '.join(res['zones'])}): {state}")


@router.post("/accounts/{account_id}/prospecting")
def prospecting_action(account_id: int, action: str = Form(...)):
    """pause: the operator stops it (the agent cannot turn it back on). resume: lifts any pause and restarts the ramp-up."""
    with session_scope() as s:
        acc = s.get(Account, account_id)
        if not acc:
            raise HTTPException(404)
        cfg = dict((acc.settings or {}).get("prospecting") or {})
        if action == "pause":
            prospecting.pause(s, acc, "operator", tell_agent=False)
            return _back("/admin/prospecting", "Prospecting en pausa")
        if action == "resume":
            if not cfg.get("location_id"):
                return _back("/admin/prospecting", "Falta la zona: no se puede reanudar")
            if not cfg.get("ack_at"):
                return _back("/admin/prospecting", "El agente no ha aceptado los riesgos: no se puede reanudar")
            cfg.update({"enabled": True, "paused_reason": "", "confirmed_at": utcnow().isoformat()})
            acc.settings = {**(acc.settings or {}), "prospecting": cfg}
            log_event(s, "prospect_resumed", acc.id, by="operator")
            return _back("/admin/prospecting", "Prospecting reanudado (vuelve a empezar con el límite bajo)")
        return _back("/admin/prospecting")


# ---------------------------------------------------------------- simulator ("play the owner yourself")
# A sandbox account: the real AI model and the real engine, but WhatsApp, Google Calendar and agent alerts are fake
# (engine.is_sandbox). Nothing reaches a real phone, so you can test from any browser, even with your own number.
# Two kinds of owner: one who asked the agent to contact them, and a cold one found on a portal (prospecting).

def _sim_account(s, *, agent_name: str, agency: str, zone: str, lang: str) -> Account:
    lang = lang if lang in ("es", "fr", "en") else "es"
    acc = next((a for a in s.execute(select(Account).order_by(Account.id)).scalars().all()
                if is_sandbox(a) and (a.settings or {}).get("lang") == lang), None)
    if acc is None:
        acc = Account(status="onboarding", onboarding_step="done", settings={"sandbox": True, "lang": lang})
        s.add(acc)
    acc.agent_name, acc.agency, acc.zones, acc.city = agent_name or "Laura", agency or "Inmobiliaria Demo", zone, zone
    acc.personal_whatsapp = ""  # never any real alert number
    # the cold first message exactly as an agent's approved template would be sent (never enabled: the account is not live)
    st = dict(acc.settings or {})
    pr = dict(st.get("prospecting") or {})
    pr.update({"cold_body": pr.get("cold_body") or coldmsg.default_body(lang), "cold_version": 1, "cold_template_status": "approved", "enabled": False})
    pr["cold_submitted"] = {"version": 1, "lang": lang, "body": pr["cold_body"], "privacy_url": engine.cold_privacy_url()}
    st["prospecting"] = pr
    acc.settings = st
    s.flush()
    return acc


def _sim_lead(s, lead_id: int) -> tuple[Lead, Account]:
    lead = s.get(Lead, lead_id)
    acc = s.get(Account, lead.account_id) if lead else None
    if not lead or not acc or not is_sandbox(acc):
        raise HTTPException(404)  # this page can never touch a real lead
    return lead, acc


def _sim_begin(s, cfg: dict) -> Lead | None:
    """Start one simulated conversation from a scenario (`cfg`); the scenario is kept on the lead so it can be repeated."""
    cold = cfg.get("contact") == "cold"
    acc = _sim_account(s, agent_name=cfg["agent_name"], agency=cfg["agency"], zone=cfg["zone"], lang=cfg["lang"])
    phone = "+34699" + "".join(secrets.choice("0123456789") for _ in range(6))  # fake and unique: it is never messaged
    data = {"name": cfg["owner_name"], "phone": phone, "zone": cfg["zone"], "property_type": cfg["property_type"], "source": prospecting.SOURCE if cold else "simulador"}
    if cold and cfg.get("price"):
        data["price"] = cfg["price"]
    lead, _ = ingest_lead(s, acc, data, is_test=True, any_hour=True)
    if lead is None:
        return None
    facts = {**(lead.facts or {}), "_sim": cfg}
    if cold:
        facts["_source"] = {"provider": prospecting.SOURCE, "listing_id": "sim", "portal": "Idealista", "expires": prospecting.expiry_date(utcnow().date()).isoformat()}
    lead.facts = facts
    return lead


def _cfg_from_form(**f) -> dict:
    lang = f["lang"] if f["lang"] in ("es", "fr", "en") else "es"
    price = "".join(c for c in str(f.get("price") or "") if c.isdigit())
    return {"agent_name": f["agent_name"].strip()[:60], "agency": f["agency"].strip()[:80], "zone": f["zone"].strip()[:80], "owner_name": f["owner_name"].strip()[:60],
            "property_type": f["property_type"], "lang": lang, "contact": "cold" if f.get("contact") == "cold" else "asked", "price": price[:9]}


@router.get("/sim", response_class=HTMLResponse)
def sim_home(request: Request):
    with session_scope() as s:
        rows = []
        for l, a in s.execute(select(Lead, Account).join(Account, Lead.account_id == Account.id).order_by(Lead.id.desc()).limit(300)).all():
            if is_sandbox(a):
                turns = s.execute(select(func.count()).select_from(LlmTurn).where(LlmTurn.lead_id == l.id)).scalar()
                rows.append({"l": l, "cold": is_cold(l), "turns": turns, "note": bool((l.facts or {}).get("_note"))})
        return jinja.TemplateResponse(request, "sim_home.html", {"rows": rows[:60]})


@router.post("/sim/start")
def sim_start(agent_name: str = Form("Laura"), agency: str = Form("Inmobiliaria Demo"), zone: str = Form("Chamberí"), owner_name: str = Form("Marta"),
              property_type: str = Form("piso"), lang: str = Form("es"), contact: str = Form("asked"), price: str = Form("")):
    with session_scope() as s:
        lead = _sim_begin(s, _cfg_from_form(agent_name=agent_name, agency=agency, zone=zone, owner_name=owner_name, property_type=property_type, lang=lang, contact=contact, price=price))
        if lead is None:
            return _back("/admin/sim", "No se pudo crear el lead")
        return RedirectResponse(f"/admin/sim/{lead.id}", status_code=303)


def _sim_markdown(s, lead: Lead, acc: Account) -> str:
    """One conversation as plain text for review: the scenario, the chat, what the AI saved and did (tool calls), and your note."""
    cfg = (lead.facts or {}).get("_sim") or {}
    msgs = s.execute(select(Message).where(Message.lead_id == lead.id).order_by(Message.id)).scalars().all()
    turns = s.execute(select(LlmTurn).where(LlmTurn.lead_id == lead.id).order_by(LlmTurn.id)).scalars().all()
    meeting = s.execute(select(Meeting).where(Meeting.lead_id == lead.id)).scalar_one_or_none()
    out = [f"# Prueba #{lead.id} · {'propietario en frío (portal)' if is_cold(lead) else 'propietario que pidió contacto'} · {lead.created_at:%d/%m/%Y %H:%M} UTC",
           f"Agente: {acc.agent_name} ({acc.agency}) · zona: {lead.zone} · tipo: {lead.property_type} · idioma: {cfg.get('lang', '')}" + (f" · precio anunciado: {int(lead.price)} €" if lead.price else ""),
           f"Resultado: estado **{lead.status}**" + (" · no contactar" if lead.do_not_contact else "") + (" · lo lleva el agente" if lead.human_owned else "")
           + (f" · cita: {meeting.type} {meeting.start:%d/%m %H:%M} UTC" if meeting else ""), "", "## Conversación", ""]
    for m in msgs:
        who = "PROPIETARIO (tú)" if m.direction == "in" else f"IA ({m.sender}{', plantilla ' + m.template_name if m.template_name else ''})"
        out.append(f"**{who}:** {m.text}\n")
    facts = {k: v for k, v in (lead.facts or {}).items() if not k.startswith("_")}
    out += ["## Datos que la IA guardó", "", *(f"- {k}: {v}" for k, v in facts.items()), "" if facts else "(ninguno)", ""]
    out += ["## Lo que hizo la IA, turno a turno", ""]
    for i, t in enumerate(turns, 1):
        out.append(f"### Turno {i} ({t.latency_ms} ms{', ERROR: ' + t.error if t.error else ''})")
        for step in t.transcript or []:
            if "tool" in step:
                out.append(f"- herramienta `{step['tool']}` {json.dumps(step.get('input'), ensure_ascii=False)} → {json.dumps(step.get('result'), ensure_ascii=False)[:300]}")
        out += [f"Respuesta: {t.reply}", ""]
    note = (lead.facts or {}).get("_note")
    out += ["## Tu nota", "", note or "(sin nota)", ""]
    return "\n".join(out)


@router.get("/sim/export_all")
def sim_export_all():
    from fastapi.responses import PlainTextResponse

    with session_scope() as s:
        parts = []
        for l, a in s.execute(select(Lead, Account).join(Account, Lead.account_id == Account.id).order_by(Lead.id)).all():
            if is_sandbox(a):
                parts.append(_sim_markdown(s, l, a))
        return PlainTextResponse("\n\n---\n\n".join(parts) or "(no hay pruebas)", media_type="text/markdown; charset=utf-8",
                                 headers={"Content-Disposition": 'attachment; filename="pruebas-ia.md"'})


@router.get("/sim/{lead_id}", response_class=HTMLResponse)
def sim_page(request: Request, lead_id: int):
    with session_scope() as s:
        lead, acc = _sim_lead(s, lead_id)
        return jinja.TemplateResponse(request, "sim.html", {"lead": lead, "a": acc, "cold": is_cold(lead), "note": (lead.facts or {}).get("_note", "")})


@router.get("/sim/{lead_id}/export")
def sim_export(lead_id: int):
    from fastapi.responses import PlainTextResponse

    with session_scope() as s:
        lead, acc = _sim_lead(s, lead_id)
        return PlainTextResponse(_sim_markdown(s, lead, acc), media_type="text/markdown; charset=utf-8",
                                 headers={"Content-Disposition": f'attachment; filename="prueba-{lead.id}.md"'})


@router.get("/sim/{lead_id}/again")
def sim_again(lead_id: int):
    """Same scenario, fresh conversation: to see whether a change to the AI fixed what you saw."""
    with session_scope() as s:
        lead, _ = _sim_lead(s, lead_id)
        cfg = (lead.facts or {}).get("_sim")
        if not cfg:
            return _back("/admin/sim", "Esta prueba no guardó su escenario")
        new = _sim_begin(s, dict(cfg))
        return RedirectResponse(f"/admin/sim/{new.id}", status_code=303) if new else _back("/admin/sim", "No se pudo crear el lead")


@router.post("/sim/{lead_id}/note")
def sim_note(lead_id: int, note: str = Form("")):
    with session_scope() as s:
        lead, _ = _sim_lead(s, lead_id)
        lead.facts = {**(lead.facts or {}), "_note": note.strip()[:4000]}
        return JSONResponse({"ok": True})


@router.get("/sim/{lead_id}/turns")
def sim_turns(lead_id: int):
    """How the AI got to each answer (tools it called) and the instructions it receives for this lead right now."""
    from .prompt import build_system_prompt

    with session_scope() as s:
        lead, acc = _sim_lead(s, lead_id)
        rows = s.execute(select(LlmTurn).where(LlmTurn.lead_id == lead.id).order_by(LlmTurn.id)).scalars().all()
        turns = [{"reply": t.reply, "ms": t.latency_ms, "error": t.error,
                  "tools": [{"tool": x["tool"], "input": x.get("input"), "result": str(x.get("result"))[:300]} for x in (t.transcript or []) if "tool" in x]} for t in rows]
        return JSONResponse({"turns": turns, "prompt": build_system_prompt(acc, lead, must_introduce=not lead.introduced)})


@router.get("/sim/{lead_id}/state")
def sim_state(lead_id: int):
    with session_scope() as s:
        lead, acc = _sim_lead(s, lead_id)
        msgs = s.execute(select(Message).where(Message.lead_id == lead.id).order_by(Message.id)).scalars().all()
        meeting = s.execute(select(Meeting).where(Meeting.lead_id == lead.id)).scalar_one_or_none()
        alerts = s.execute(select(Event).where(Event.account_id == acc.id, Event.name == "alert_sandbox", Event.at >= lead.created_at).order_by(Event.id)).scalars().all()
        pending = s.execute(select(func.count()).select_from(Job).where(Job.lead_id == lead.id, Job.status.in_(["pending", "running"]), Job.type.in_(["first_contact", "ai_turn"]))).scalar()
        failed = s.execute(select(Job).where(Job.lead_id == lead.id, Job.status == "failed")).scalars().all()
        turns = s.execute(select(func.count()).select_from(LlmTurn).where(LlmTurn.lead_id == lead.id)).scalar()
        return JSONResponse({
            "messages": [{"id": m.id, "dir": m.direction, "sender": m.sender, "text": m.text, "template": m.template_name, "status": m.status, "error": m.error,
                          "at": m.created_at.isoformat() + "Z"} for m in msgs],
            "status": lead.status, "human_owned": lead.human_owned, "do_not_contact": lead.do_not_contact, "thinking": bool(pending),
            "facts": {k: v for k, v in (lead.facts or {}).items() if not k.startswith("_")},
            "meeting": {"start": meeting.start.isoformat() + "Z", "type": meeting.type, "address": meeting.address} if meeting else None,
            "alerts": [{"text": e.data.get("text", ""), "at": e.at.isoformat() + "Z"} for e in alerts],
            "failed": [{"type": j.type, "error": (j.last_error or "")[:300]} for j in failed], "ai_turns": turns,
        })


@router.post("/sim/{lead_id}/reply")
def sim_reply(lead_id: int, text: str = Form(...)):
    text = (text or "").strip()[:2000]
    if not text:
        raise HTTPException(400)
    with session_scope() as s:
        lead, acc = _sim_lead(s, lead_id)
        result = handle_inbound(s, acc, lead.phone, {"id": f"sim.{secrets.token_hex(8)}", "type": "text", "text": text})
        return JSONResponse({"result": result})


# ---------------------------------------------------------------- the random national pilot (W5) and the leads nobody wanted (W5.5)

def _pilot_page_html(msg: str = "") -> str:
    from . import managed, pilot

    e = html.escape
    st = get_settings()
    with session_scope() as s:
        pool = pilot.pool_account(s)
        if pool is None:
            return "<!doctype html><meta charset='utf-8'><p><a href='/admin'>← Ops</a></p><h1>Piloto nacional</h1><p>Todavía no existe la cuenta del flujo B (se crea con el primer agente o al abrir /admin/managed).</p>"
        c = pilot.cfg(pool)
        start, end = pilot.window(pool)
        n = pilot.stats(s, pool)
        out, total = pilot.rolling_optout(s, pool)
        state = ("🟢 ARMADO" if pilot.is_active(pool) else "🔴 PARADO" + (f" ({e(c['paused_reason'])})" if c["paused_reason"] else "") if c["armed"] or c["paused_reason"] else "⚪ SIN ARMAR")
        plan = pilot.planned_places(pool) if (pool.settings or {}).get("pilot", {}).get("order") else []
        drawn = bool((pool.settings or {}).get("pilot", {}).get("order"))
        ready = managed.ready()
        tpl_ok = managed.template_ready(managed.T.MANAGED_COLD_NAME) if ready else False
        area_rows = "".join(f"<tr><td>{e(a)}</td><td>{e(v['stratum'])}</td><td>{v['found']}</td><td>{v['contacted']}</td><td>{v['replied']}</td><td>{v['opted_out']}</td><td>{v['yes']}</td></tr>"
                            for a, v in sorted(n["areas"].items(), key=lambda kv: -kv[1]["found"]))
        chk = (pool.settings or {}).get("pilot", {}).get("last_check")
        check_html = (f"<p>Última prueba de zonas ({e(chk['at'])}): <b>CASAFARI conoce {chk['found']} de {chk['total']} lugares</b> de los 3 primeros días."
                      + (f" No encontrados: {e(', '.join(chk['missing'])[:600])}." if chk["missing"] else "") + "</p>") if chk else "<p>Zonas aún sin probar contra CASAFARI: pulsa «Probar zonas» (no envía nada) antes de armar.</p>"
        sample_rows = "".join(f"<li>{e(a)} ({e(b)}) · {e(k)}</li>" for a, b, k in plan)
    pct = lambda x: "—" if x is None else f"{x * 100:.1f} %"
    eur = lambda x: "—" if x is None else f"{x:.2f} €"
    return f"""<!doctype html><meta charset='utf-8'><title>Piloto nacional · Sparrow Ops</title>
<p><a href='/admin'>← Ops</a> · <a href='/admin/nobuyer'>Leads sin agente</a></p><h1>Piloto nacional aleatorio</h1>
{f"<p><b>{e(msg)}</b></p>" if msg else ""}
<p>Estado: <b>{state}</b> · Del {start} al {end} · tope {c['daily_cap']} contactos al día · tope de gasto {c['spend_cap_eur']:.0f} € · semilla: {c['seed'] or '—'}</p>
<p>Requisitos: muestra sorteada {'✅' if drawn else '❌'} · número compartido {'✅' if ready else '❌ (MANAGED_*)'} · plantilla del primer mensaje aprobada {'✅' if tpl_ok else '❌'} · PROSPECTING_ENABLED {'✅' if st.prospecting_enabled else '❌'}</p>
<form method='post' action='/admin/pilot/draw' style='display:inline'>Semilla (vacío = al azar): <input name='seed' size='10'> Inicio: <input name='start' value='{e(str(c['start']))}' size='10'> Días: <input name='days' value='{c['days']}' size='3'>
 Contactos/día: <input name='daily_cap' value='{c['daily_cap']}' size='4'> Gasto máx. €: <input name='spend_cap' value='{c['spend_cap_eur']:.0f}' size='5'> Lugares/día: <input name='places_per_day' value='{c['places_per_day']}' size='3'>
 <button>Sortear muestra</button></form>
<form method='post' action='/admin/pilot/check' style='display:inline'><button>Probar zonas</button></form>
<form method='post' action='/admin/pilot/arm' style='display:inline' onsubmit="return confirm('Esto empieza a escribir a propietarios reales de toda España. ¿Armar el piloto?')"><button>ARMAR</button></form>
<form method='post' action='/admin/pilot/kill' style='display:inline' onsubmit="return confirm('¿Parar el piloto y cancelar todos los envíos pendientes?')"><button style='background:#b0302a;color:#fff'>PARAR YA</button></form>
{check_html}<h2>Prueba real a tu móvil (antes de armar nada)</h2>
<p>Así lo verá un propietario (con datos de ejemplo):</p><pre style='white-space:pre-wrap;background:#fff;border:1px solid #ccc;padding:10px;max-width:520px'>{e(first_message_preview())}</pre>
<form method='post' action='/admin/pilot/test_send' onsubmit="return confirm('Esto envía UN WhatsApp real desde el número compartido al móvil que escribas. ¿Seguro?')">Tu móvil: <input name='phone' placeholder='6xx xxx xxx' size='14'> <button>Enviar prueba</button></form>
<h2>Hoy ({_pilot_today_label()})</h2><ul>{sample_rows or '<li>Aún no hay muestra</li>'}</ul>
<h2>Números (reales; el gasto es una estimación)</h2>
<table border='1' cellpadding='6' cellspacing='0'><tr><th>Encontrados</th><th>Contactados</th><th>Contestan</th><th>Bajas</th><th>Dicen que sí</th><th>Sin agente</th><th>Vendidos</th></tr>
<tr><td>{n['found']}</td><td>{n['contacted']}</td><td>{n['replied']}</td><td>{n['opted_out']}</td><td>{n['yes']}</td><td>{n['no_buyer']}</td><td>{n['sold']}</td></tr></table>
<table border='1' cellpadding='6' cellspacing='0' style='margin-top:8px'><tr><th>Gasto estimado</th><th>Coste por contacto</th><th>Coste por respuesta</th><th>Tasa de respuesta</th><th>Tasa de bajas</th><th>Bajas (últimos {st.pilot_optout_window})</th></tr>
<tr><td><b>{eur(n['spend'])}</b> de {c['spend_cap_eur']:.0f} €</td><td>{eur(n['cost_per_contact'])}</td><td>{eur(n['cost_per_reply'])}</td><td>{pct(n['reply_rate'])}</td><td>{pct(n['optout_rate'])}</td><td>{out} de {total} (para si &gt; {st.pilot_optout_max_rate * 100:.0f} %)</td></tr></table>
<p class='small'>Gasto = plantillas entregadas × {st.pilot_meta_rate_eur} € (Meta) + leads encontrados × {st.pilot_casafari_lead_rate_eur} € (CASAFARI). Los dos precios son ajustes (PILOT_META_RATE_EUR, PILOT_CASAFARI_LEAD_RATE_EUR).</p>
<h2>Por zona</h2><table border='1' cellpadding='6' cellspacing='0'><tr><th>Zona</th><th>Tipo</th><th>Encontrados</th><th>Contactados</th><th>Contestan</th><th>Bajas</th><th>Sí</th></tr>{area_rows or '<tr><td colspan=7>Sin datos todavía</td></tr>'}</table>"""


def first_message_preview() -> str:
    from . import managed
    from .engine import cold_privacy_url

    tpl = T.managed_cold(managed.LANG, cold_privacy_url())
    return tpl.render(list(tpl.example), managed.LANG)


@router.post("/pilot/test_send")
def pilot_test_send(phone: str = Form(...)):
    """ONE real first message from the shared number to a number the operator types (their own). Not a lead, not counted, only when the number works."""
    from . import managed
    from .engine import cold_privacy_url, managed_wa

    to = normalize_phone(phone)
    if not to:
        return _back("/admin/pilot", "Ese móvil no es válido")
    if not managed.ready():
        return _back("/admin/pilot", "El número compartido no está configurado en Railway (MANAGED_*)")
    if not managed.template_ready(T.MANAGED_COLD_NAME):
        return _back("/admin/pilot", "Meta todavía no ha aprobado cold_managed_v1")
    tpl = T.managed_cold(managed.LANG, cold_privacy_url())
    try:
        managed_wa().send_template(to, tpl, list(tpl.example), language=managed.LANG)
    except WhatsAppError as e:
        return _back("/admin/pilot", f"No se pudo enviar: {str(e)[:150]}")
    with session_scope() as s:
        log_event(s, "pilot_test_send", None, None, to_last4=to[-4:])
    return _back("/admin/pilot", "Prueba enviada: mira tu WhatsApp")


def _pilot_today_label() -> str:
    return f"{utcnow():%d/%m/%Y}"


@router.get("/pilot", response_class=HTMLResponse)
def pilot_page(msg: str = ""):
    return HTMLResponse(_pilot_page_html(msg))


@router.post("/pilot/draw")
def pilot_draw(seed: str = Form(""), start: str = Form(""), days: str = Form(""), daily_cap: str = Form(""), spend_cap: str = Form(""), places_per_day: str = Form("")):
    from . import pilot

    with session_scope() as s:
        from . import managed

        pool = managed.ensure_pool(s)
        try:
            r = pilot.draw(s, pool, seed=seed.strip() or None, start=start.strip() or None, days=days.strip() or None, daily_cap=daily_cap.strip() or None,
                           spend_cap=spend_cap.strip() or None, places_per_day=places_per_day.strip() or None)
        except ValueError:
            return _back("/admin/pilot", "Datos no válidos: revisa la fecha y los números")
    return _back("/admin/pilot", f"Muestra sorteada con la semilla {r['seed']} ({r['places']} lugares). Sigue SIN armar.")


@router.post("/pilot/check")
def pilot_check():
    from . import managed, pilot

    with session_scope() as s:
        pool = managed.ensure_pool(s)
        if not (pool.settings or {}).get("pilot", {}).get("order"):
            return _back("/admin/pilot", "Primero hay que sortear la muestra")
        r = pilot.check_sample(s, pool)
    return _back("/admin/pilot", f"CASAFARI conoce {r['found']} de {r['total']} lugares de los 3 primeros días. No se ha enviado nada.")


@router.post("/pilot/arm")
def pilot_arm():
    from . import managed, pilot

    with session_scope() as s:
        ok, why = pilot.arm(s, managed.ensure_pool(s))
    return _back("/admin/pilot", why)


@router.post("/pilot/kill")
def pilot_kill():
    from . import pilot

    with session_scope() as s:
        pool = pilot.pool_account(s)
        if pool is not None:
            pilot.kill(s, pool)
    return _back("/admin/pilot", "Piloto parado: envíos pendientes cancelados.")


def _nobuyer_rows(s) -> list[dict]:
    from . import managed

    rows = []
    for lead in s.execute(select(Lead).where(Lead.status == "no_buyer", Lead.is_test.is_(False)).order_by(Lead.updated_at.desc())).scalars():
        src = (lead.facts or {}).get("_source") or {}
        asking = float(lead.price) if lead.price else None
        price = managed.formula_price(asking) or int(get_settings().managed_lead_price_eur)
        rows.append({"id": lead.id, "zone": managed._zone_text(lead.zone), "area": src.get("area") or "", "type": lead.property_type or "vivienda", "asking": asking, "price": price,
                     "price_20": int(round(price * 0.8 / 10.0) * 10), "date": lead.updated_at.strftime("%Y-%m-%d")})
    return rows


def teaser_text(r: dict) -> str:
    """An ANONYMISED email draft for agents (never the owner's name or phone). Only a draft: the operator approves and sends it by hand."""
    asking = f" a {r['asking']:,.0f} €".replace(",", ".") if r["asking"] else ""
    base = get_settings().base_url.rstrip("/")
    return (f"Asunto: Un propietario quiere vender en {r['zone']}\n\n"
            f"Hola,\n\nHemos hablado con un propietario en {r['zone']} que quiere una valoración de su {r['type']}{asking}, y todavía no tiene agente asignado.\n"
            f"Si te das de alta en Sparrow AI para esa zona, te lo ofrecemos antes que a nadie. Precio por este propietario: {r['price']} € (IVA incluido); "
            f"con el alta esta semana, un 20 % menos: {r['price_20']} €.\n\nAlta (2 minutos, sin tarjeta): {base}/alta\n\nUn saludo")


@router.get("/nobuyer", response_class=HTMLResponse)
def nobuyer_page():
    e = html.escape
    with session_scope() as s:
        rows = _nobuyer_rows(s)
    body = "".join(f"<tr><td>{r['date']}</td><td>{e(r['zone'])}</td><td>{e(r['type'])}</td><td>{('%.0f €' % r['asking']) if r['asking'] else '—'}</td><td>{r['price']} €</td>"
                   f"<td><details><summary>Borrador</summary><textarea rows='11' cols='70' readonly>{e(teaser_text(r))}</textarea></details></td></tr>" for r in rows)
    return HTMLResponse(f"<!doctype html><meta charset='utf-8'><title>Leads sin agente · Sparrow Ops</title><p><a href='/admin'>← Ops</a> · <a href='/admin/pilot'>Piloto</a> · <a href='/admin/nobuyer.csv'>Descargar CSV</a></p>"
                        f"<h1>Propietarios que dijeron sí y no tienen agente</h1><p>No se muestra nombre ni teléfono. Los borradores son anónimos: los apruebas y los envías tú, nada sale solo.</p>"
                        f"<table border='1' cellpadding='6' cellspacing='0'><tr><th>Fecha</th><th>Zona</th><th>Tipo</th><th>Precio anunciado</th><th>Precio para el agente</th><th>Correo</th></tr>"
                        f"{body or '<tr><td colspan=6>Ninguno</td></tr>'}</table>")


@router.get("/nobuyer.csv")
def nobuyer_csv():
    import csv
    import io

    from fastapi.responses import Response

    with session_scope() as s:
        rows = _nobuyer_rows(s)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["fecha", "zona", "area", "tipo", "precio_anunciado", "precio_para_agente", "precio_con_20_descuento"])
    for r in rows:
        w.writerow([r["date"], r["zone"], r["area"], r["type"], int(r["asking"]) if r["asking"] else "", r["price"], r["price_20"]])
    return Response(buf.getvalue(), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=leads_sin_agente.csv"})
