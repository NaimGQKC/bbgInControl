"""We never ask Meta for the agent's chat history (founder decision): it takes long and Sparrow does not need it."""
from app import db, helpchat, onboarding
from app.config import get_settings
from app.models import Account
from app.whatsapp import FakeWhatsApp


def test_connecting_meta_requests_the_contact_sync_but_never_the_history(monkeypatch, account):
    monkeypatch.setenv("WHATSAPP_MODE", "live")
    get_settings.cache_clear()
    calls = []
    monkeypatch.setattr(onboarding, "exchange_code_for_token", lambda code: "tok")
    monkeypatch.setattr(onboarding, "list_phone_numbers", lambda waba, tok: [{"id": "pn1", "display_phone_number": "+34 611 11 11 11"}])
    monkeypatch.setattr(onboarding, "subscribe_app_to_waba", lambda waba, tok: None)
    monkeypatch.setattr(onboarding, "sync_smb_app_data", lambda pn, tok, kind: calls.append(kind) or {"request_id": "r"})
    monkeypatch.setattr(onboarding, "get_phone_number", lambda pn, tok: {"display_phone_number": "+34611111111", "verified_name": "X"})
    monkeypatch.setattr(onboarding, "WhatsAppClient", lambda token, pn, waba: FakeWhatsApp(token, pn, waba))
    monkeypatch.setattr(onboarding, "check_meta_payment", lambda *a, **k: "ok")
    with db.session_scope() as s:
        res = onboarding.connect_meta(s, s.get(Account, account), code="c", waba_id="w1", phone_number_id="pn1")
    assert res["ok"]
    assert calls == ["smb_app_state_sync"] and "history" not in calls
    assert "history" not in onboarding.COEXISTENCE_SYNCS


def test_the_help_chat_tells_agents_to_choose_not_to_share():
    assert "No compartir" in helpchat.SYSTEM and "NO lo compartan" in helpchat.SYSTEM


def test_the_chat_gives_the_history_instruction_in_three_languages():
    from pathlib import Path

    from app.i18n_onb import EN_FR

    html = (Path(__file__).parent.parent / "app" / "web_templates" / "onboarding.html").read_text()
    assert "elige <b>No compartir</b>" in html and "Me pregunta por el historial de chats" in html
    en, fr = EN_FR["Si el móvil pregunta por el historial de tus chats, elige <b>No compartir</b>: no hace falta y así acaba antes"]
    assert "Don't share" in en and "Ne pas partager" in fr
