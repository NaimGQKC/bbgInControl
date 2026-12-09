"""When Meta says an agent is connected but the page never told us: what the server keeps, how it finds the account, how the operator links it."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import db, onboarding
from app.config import get_settings
from app.main import app
from app.models import Account, Event, Integration
from app.whatsapp import FakeWhatsApp, WhatsAppError

ADMIN = ("admin", "pw")


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", "pw")
    get_settings.cache_clear()
    with TestClient(app) as c:
        yield c


def drop_meta(account):
    with db.session_scope() as s:
        s.query(Integration).filter_by(account_id=account, provider="meta").delete()
        a = s.get(Account, account)
        a.status, a.onboarding_step = "onboarding", "whatsapp"


def live(monkeypatch, **kw):
    monkeypatch.setenv("WHATSAPP_MODE", "live")
    for k, v in kw.items():
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()
    monkeypatch.setattr(onboarding, "exchange_code_for_token", lambda code: "tok")
    monkeypatch.setattr(onboarding, "subscribe_app_to_waba", lambda w, t: None)
    monkeypatch.setattr(onboarding, "sync_smb_app_data", lambda p, t, k: {})
    monkeypatch.setattr(onboarding, "get_phone_number", lambda p, t: {"display_phone_number": "+34611111111", "verified_name": "X"})
    monkeypatch.setattr(onboarding, "WhatsAppClient", lambda t, p, w: FakeWhatsApp(t, p, w))
    monkeypatch.setattr(onboarding, "check_meta_payment", lambda *a, **k: "ok")


# ---------------------------------------------------------------- a full-page login comes back with the code only

def test_a_code_without_the_account_id_finds_it_from_the_token(account, monkeypatch):
    drop_meta(account)
    live(monkeypatch)
    monkeypatch.setattr(onboarding, "waba_ids_from_token", lambda t: ["777"])
    monkeypatch.setattr(onboarding, "list_phone_numbers", lambda w, t: [{"id": "pn9", "display_phone_number": "+34 611 11 11 11"}])
    with db.session_scope() as s:
        res = onboarding.connect_meta(s, s.get(Account, account), code="c", waba_id="")
    assert res["ok"]
    with db.session_scope() as s:
        ext = s.execute(select(Integration).where(Integration.account_id == account, Integration.provider == "meta")).scalar_one().external
    assert ext["waba_id"] == "777" and ext["phone_number_id"] == "pn9"


@pytest.mark.parametrize("ids", [[], ["1", "2"]])
def test_no_guessing_when_the_token_sees_zero_or_several_accounts(account, monkeypatch, ids):
    drop_meta(account)
    live(monkeypatch)
    monkeypatch.setattr(onboarding, "waba_ids_from_token", lambda t: ids)
    with db.session_scope() as s:
        with pytest.raises(WhatsAppError):
            onboarding.connect_meta(s, s.get(Account, account), code="c", waba_id="")
    with db.session_scope() as s:
        assert "meta" not in onboarding.integrations_status(s, s.get(Account, account))


def test_the_endpoint_accepts_a_code_alone_but_not_nothing(client, account):
    drop_meta(account)
    with db.session_scope() as s:
        tok = s.get(Account, account).public_token
    assert client.post(f"/api/o/{tok}/meta", json={}).status_code == 400
    r = client.post(f"/api/o/{tok}/meta", json={"code": "abc"})  # fake mode: no account id needed
    assert r.status_code == 200 and r.json()["ok"]


# ---------------------------------------------------------------- what Meta tells us is kept

def webhook(client, body):
    return client.post("/webhooks/meta", json=body)


def test_account_notices_keep_the_account_ids_and_link_to_the_agent(client, account):
    body = {"object": "whatsapp_business_account", "entry": [{"id": "w1", "changes": [{"field": "account_update", "value": {"event": "PARTNER_ADDED"}}]}]}
    webhook(client, body)
    with db.session_scope() as s:
        ev = s.execute(select(Event).where(Event.name == "webhook_account_update")).scalar_one()
    assert ev.account_id == account and ev.data["waba_id"] == "w1" and ev.data["event"] == "PARTNER_ADDED"  # the fixture's account has waba "w1"


def test_notices_of_an_unknown_account_are_kept_without_an_agent(client, account):
    body = {"object": "whatsapp_business_account", "entry": [{"id": "999", "changes": [{"field": "history", "value": {"metadata": {"phone_number_id": "p"}}}]}]}
    webhook(client, body)
    with db.session_scope() as s:
        ev = s.execute(select(Event).where(Event.name == "webhook_history")).scalar_one()
    assert ev.account_id is None and ev.data["waba_id"] == "999"


def test_the_dashboard_lists_the_meta_notices(client, account):
    webhook(client, {"object": "whatsapp_business_account", "entry": [{"id": "999", "changes": [{"field": "account_update", "value": {"event": "FINISH"}}]}]})
    page = client.get("/admin", auth=ADMIN)
    assert page.status_code == 200 and "Últimos avisos de Meta" in page.text and "webhook_account_update" in page.text


# ---------------------------------------------------------------- operator: link by hand with only the account id

def test_attach_finds_the_only_phone_number_of_the_account(client, account, monkeypatch):
    drop_meta(account)
    live(monkeypatch, WA_TOKEN="system")
    from app import whatsapp

    monkeypatch.setattr(whatsapp, "list_phone_numbers", lambda w, t: [{"id": "5551"}])
    r = client.post(f"/admin/accounts/{account}/meta_attach", data={"waba_id": "123"}, auth=ADMIN, follow_redirects=False)
    assert "Conectado" in r.headers["location"]
    with db.session_scope() as s:
        assert onboarding.integrations_status(s, s.get(Account, account))["meta"]["status"] == "active"


def test_attach_asks_for_the_number_when_the_account_has_several(client, account, monkeypatch):
    drop_meta(account)
    live(monkeypatch, WA_TOKEN="system")
    from app import whatsapp

    monkeypatch.setattr(whatsapp, "list_phone_numbers", lambda w, t: [{"id": "1"}, {"id": "2"}])
    r = client.post(f"/admin/accounts/{account}/meta_attach", data={"waba_id": "123"}, auth=ADMIN, follow_redirects=False)
    assert "2" in r.headers["location"] and "meros" in r.headers["location"]
    with db.session_scope() as s:
        assert "meta" not in onboarding.integrations_status(s, s.get(Account, account))


# ---------------------------------------------------------------- ask Meta who is connected (read-only scan) and link them

def test_scan_page_lists_meta_accounts_and_links_one(client, account):
    drop_meta(account)
    page = client.get("/admin/meta_scan", auth=ADMIN)
    assert page.status_code == 200 and "123456789" in page.text and "Conectar a esta agente" in page.text
    r = client.post("/admin/meta_scan/attach", data={"account_id": account, "waba_id": "123456789", "phone_number_id": "555000111"}, auth=ADMIN, follow_redirects=False)
    assert r.status_code == 303 and "Conectado" in r.headers["location"]
    with db.session_scope() as s:
        assert onboarding.integrations_status(s, s.get(Account, account))["meta"]["status"] == "active"
    assert f"cuenta #{account}" in client.get("/admin/meta_scan", auth=ADMIN).text  # now shown as already linked


class _R:
    def __init__(self, data, status=200):
        self._d, self.status_code, self.text = data, status, ""

    def json(self):
        return self._d


def test_live_scan_asks_each_question_and_keeps_going_after_a_refusal(monkeypatch):
    from app import metascan

    monkeypatch.setenv("WHATSAPP_MODE", "live")
    monkeypatch.setenv("META_APP_ID", "app1")
    monkeypatch.setenv("META_APP_SECRET", "sec")
    monkeypatch.setenv("WA_TOKEN", "sys")
    get_settings.cache_clear()
    asked = []

    def fake_get(url, params=None, headers=None, timeout=None):
        path = url.split("/v23.0/")[1]
        asked.append(path)
        if path == "app1/connected_client_businesses":
            return _R({"error": {"message": "(#200) no permission", "code": 200}}, 403)  # one refusal must not stop the rest
        if path == "app1/subscriptions":
            return _R({"data": [{"object": "whatsapp_business_account", "callback_url": "https://x/webhooks/meta", "fields": [{"name": "messages"}]}]})
        if path == "debug_token":
            return _R({"data": {"is_valid": True, "scopes": ["whatsapp_business_management"], "granular_scopes": [{"scope": "business_management", "target_ids": ["b1"]}]}})
        if path == "b1/client_whatsapp_business_accounts":
            return _R({"data": [{"id": "777", "name": "Cliente", "account_review_status": "APPROVED", "ownership_type": "CLIENT_OWNED", "subscribed_apps": [{"id": "app1"}]}]})
        if path == "777/phone_numbers":
            return _R({"data": [{"id": "p1", "display_phone_number": "+34 600 000 000", "verified_name": "Cliente"}]})
        return _R({"error": {"message": "unexpected " + path}}, 400)

    monkeypatch.setattr(metascan.httpx, "get", fake_get)
    res = metascan.scan()
    assert [w["id"] for w in res["wabas"]] == ["777"] and res["wabas"][0]["subscribed"] is True and res["wabas"][0]["phones"][0]["id"] == "p1"
    assert res["webhook"]["fields"] == ["messages"]
    assert any(not st["ok"] and "no permission" in st["detail"] for st in res["steps"])
    assert "777/phone_numbers" in asked
    assert not any("sec" in str(st) for st in res["steps"])  # no secret in what the page shows


def test_scan_page_sums_up_stored_notices_per_whatsapp_account(client, account):
    from app.models import WebhookEvent

    with db.session_scope() as s:
        s.add(WebhookEvent(provider="meta", external_id="a", payload={"entry": [{"id": "888", "changes": [{"field": "account_update", "value": {"event": "PARTNER_ADDED"}}]}]}))
        s.add(WebhookEvent(provider="meta", external_id="c", payload={"entry": [{"id": "888", "changes": [{"field": "history", "value": {"metadata": {"phone_number_id": "pn77"}}}]}]}))
        s.add(WebhookEvent(provider="meta", external_id="b", payload={"entry": [{"id": "w1", "changes": [{"field": "messages", "value": {"messages": [{"id": "m", "text": {"body": "SECRETO"}}], "metadata": {"phone_number_id": "p"}}}]}]}))
    page = client.get("/admin/meta_scan", auth=ADMIN).text
    assert "888" in page and "PARTNER_ADDED" in page and "pn77" in page and "sin conectar" in page and "account_update ×1" in page
    assert "SECRETO" not in page
