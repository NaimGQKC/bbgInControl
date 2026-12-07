"""Ask Meta itself who is connected to Sparrow (read-only). Used from /admin/meta_scan when an agent says they connected WhatsApp
but our database has no connection. Every question is a separate step, so one refusal never hides the other answers."""
from __future__ import annotations

import httpx

from .config import get_settings
from .whatsapp import WhatsAppError, _check, _graph, list_phone_numbers


def _get(path: str, token: str, **params) -> dict:
    return _check(httpx.get(_graph(path), params=params or None, headers={"Authorization": f"Bearer {token}"}, timeout=20))


def _pages(path: str, token: str, limit: int = 100, max_pages: int = 5, **params) -> list[dict]:
    out: list[dict] = []
    after = None
    for _ in range(max_pages):
        data = _get(path, token, limit=limit, **({"after": after} if after else {}), **params)
        out += data.get("data") or []
        after = ((data.get("paging") or {}).get("cursors") or {}).get("after")
        if not after or not (data.get("paging") or {}).get("next"):
            break
    return out


def _fake() -> dict:
    return {
        "steps": [{"name": "Modo de prueba", "ok": True, "detail": "WHATSAPP_MODE=fake: datos de ejemplo"}],
        "businesses": [{"id": "9001", "name": "Negocio de ejemplo"}],
        "wabas": [{"id": "123456789", "name": "Cuenta de ejemplo", "review": "APPROVED", "ownership": "CLIENT_OWNED", "subscribed": True,
                   "phones": [{"id": "555000111", "display": "+34 600 000 000", "name": "Agente Ejemplo"}]}],
        "webhook": {"url": "https://example.test/webhooks/meta", "fields": ["messages", "account_update"]},
    }


def scan() -> dict:
    """{"steps": [{name, ok, detail}], "businesses": [{id, name}], "wabas": [{id, name, review, ownership, subscribed, phones}], "webhook": {...}}"""
    s = get_settings()
    if s.whatsapp_mode == "fake":
        return _fake()
    steps: list[dict] = []
    res: dict = {"steps": steps, "businesses": [], "wabas": [], "webhook": None}

    def step(name: str, ok: bool, detail: str = ""):
        steps.append({"name": name, "ok": ok, "detail": detail[:400]})

    app_token = f"{s.meta_app_id}|{s.meta_app_secret}" if s.meta_app_id and s.meta_app_secret else ""
    tokens = [(n, t) for n, t in (("WA_TOKEN", s.wa_token), ("SPARROW_WA_TOKEN", s.sparrow_wa_token)) if t]
    step("Variables en Railway", bool(app_token and tokens), f"META_APP_ID/SECRET: {'sí' if app_token else 'FALTAN'}; tokens del sistema: {', '.join(n for n, _ in tokens) or 'NINGUNO'}")

    # 1. Which customer businesses are connected to our app (needs only the app's own token)
    if app_token:
        try:
            res["businesses"] = [{"id": str(b.get("id")), "name": b.get("name", "")} for b in _pages(f"{s.meta_app_id}/connected_client_businesses", app_token, fields="id,name")]
            step("Negocios conectados a la app (Meta)", True, f"{len(res['businesses'])} negocios")
        except WhatsAppError as e:
            step("Negocios conectados a la app (Meta)", False, f"{e} (code {e.code})")
        # 2. Where Meta sends our webhooks, and which kinds it sends
        try:
            subs = _get(f"{s.meta_app_id}/subscriptions", app_token).get("data") or []
            wa = [x for x in subs if x.get("object") == "whatsapp_business_account"]
            if wa:
                res["webhook"] = {"url": wa[0].get("callback_url", ""), "fields": [f.get("name") for f in wa[0].get("fields") or []]}
                step("Webhook de la app en Meta", True, f"{res['webhook']['url']} · campos: {', '.join(res['webhook']['fields']) or 'ninguno'}")
            else:
                step("Webhook de la app en Meta", False, "Meta no tiene ningún webhook de WhatsApp para la app")
        except WhatsAppError as e:
            step("Webhook de la app en Meta", False, f"{e} (code {e.code})")

    # 3. With each system token: what it is, which businesses it belongs to, and the WhatsApp accounts shared with Sparrow
    waba_rows: dict[str, dict] = {}
    for tname, token in tokens:
        business_ids: list[str] = []
        try:
            d = _check(httpx.get(_graph("debug_token"), params={"input_token": token, "access_token": app_token or token}, timeout=20)).get("data", {})
            for g in d.get("granular_scopes") or []:
                if g.get("scope") == "business_management":
                    business_ids += [str(x) for x in g.get("target_ids") or []]
            step(f"{tname}: qué es", bool(d.get("is_valid", True)), f"válido={d.get('is_valid')}, caduca={'nunca' if not d.get('expires_at') else d.get('expires_at')}, permisos={', '.join(d.get('scopes') or [])}, negocios={business_ids or 'ninguno'}")
        except WhatsAppError as e:
            step(f"{tname}: qué es", False, f"{e} (code {e.code})")
        for bid in business_ids or []:
            try:
                rows = _pages(f"{bid}/client_whatsapp_business_accounts", token, fields="id,name,account_review_status,ownership_type,subscribed_apps")
                step(f"{tname}: cuentas de WhatsApp compartidas con el negocio {bid}", True, f"{len(rows)} cuentas")
                for r in rows:
                    waba_rows[str(r["id"])] = {"id": str(r["id"]), "name": r.get("name", ""), "review": r.get("account_review_status", ""), "ownership": r.get("ownership_type", ""),
                                               "subscribed": any(str(a.get("id")) == s.meta_app_id for a in (r.get("subscribed_apps") or [])), "phones": [], "token": tname}
            except WhatsAppError as e:
                step(f"{tname}: cuentas de WhatsApp compartidas con el negocio {bid}", False, f"{e} (code {e.code})")
        # 4. The WABAs this token can touch directly (granular scopes) that the business list did not show
        try:
            d = _check(httpx.get(_graph("debug_token"), params={"input_token": token, "access_token": app_token or token}, timeout=20)).get("data", {})
            for g in d.get("granular_scopes") or []:
                if str(g.get("scope", "")).startswith("whatsapp_business"):
                    for wid in g.get("target_ids") or []:
                        waba_rows.setdefault(str(wid), {"id": str(wid), "name": "", "review": "", "ownership": "", "subscribed": None, "phones": [], "token": tname})
        except WhatsAppError:
            pass

    # 5. The phone numbers of each account found
    for wid, row in waba_rows.items():
        token = dict(tokens).get(row["token"], "")
        try:
            row["phones"] = [{"id": str(p.get("id")), "display": p.get("display_phone_number", ""), "name": p.get("verified_name", "")} for p in list_phone_numbers(wid, token)]
            if not row["name"]:
                row["name"] = str(_get(wid, token, fields="name").get("name", ""))
        except WhatsAppError as e:
            step(f"Números de la cuenta {wid}", False, f"{e} (code {e.code})")
    res["wabas"] = list(waba_rows.values())
    step("Cuentas de WhatsApp que Sparrow puede ver", bool(res["wabas"]), f"{len(res['wabas'])} cuentas")
    return res
