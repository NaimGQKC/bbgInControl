"""Fixes after a real agent tried the onboarding on his phone: short help answers, one input area, no repeated questions."""
from fastapi.testclient import TestClient

from app import helpchat
from app.main import app


def test_help_answers_are_cut_at_a_whole_sentence_and_stay_short():
    long = " ".join(["Esto es una frase de ejemplo bastante larga que sigue y sigue."] * 20)
    out = helpchat.shorten(long, 30)
    assert len(out.split()) <= 30 and out.endswith(".")
    assert helpchat.shorten("Corta y clara.", 30) == "Corta y clara."


def test_numbered_steps_are_not_split_after_the_number():
    t = "1. Abre el enlace en un ordenador.\n2. Escanea el código con tu móvil.\n3. Termina con la tarjeta."
    out = helpchat.shorten(t, 12)
    assert "3." not in out.split()[-1:] and not out.rstrip().endswith(" 2.")


def test_help_prompt_asks_for_very_short_answers_and_knows_the_qr_needs_a_second_screen():
    assert "MUY BREVE" in helpchat.SYSTEM and "30 palabras" in helpchat.SYSTEM
    assert "OTRA pantalla" in helpchat.SYSTEM


def test_the_page_has_one_input_area_that_is_hidden_unless_a_typed_answer_is_expected():
    with TestClient(app) as c:
        token = c.post("/start", follow_redirects=False).headers["location"].split("/")[-1]
        html = c.get(f"/o/{token}").text
    assert 'id="comp" hidden' in html and 'id="complabel" hidden' in html  # hidden until a text answer is expected or "Preguntar algo" is chosen
    assert "function syncDock" in html and "askMode" in html
    assert "Pregunta a Lucía" in html or "complabel" in html


def test_the_page_never_asks_for_the_alert_number_again_when_it_is_known():
    with TestClient(app) as c:
        token = c.post("/start", follow_redirects=False).headers["location"].split("/")[-1]
        html = c.get(f"/o/{token}").text
    assert 'store.get("alertOk") !== "1" && !a.personal_whatsapp' in html


def test_every_step_offers_proactive_help_buttons():
    """Help must not hide behind "Preguntar algo": the likely doubts of each step are one tap away."""
    from pathlib import Path

    html = (Path(__file__).parent.parent / "app" / "web_templates" / "onboarding.html").read_text()
    for topic in ("google", "zones", "wacheck", "meta", "pc", "waiting"):
        assert f'helpChips("{topic}")' in html or f"helpChips(q.f" in html, topic
    assert "Otra duda" in html and "const FAQ" in html


def test_bold_words_stay_visible_and_the_orb_and_header_help_button_are_gone():
    """A second ".hl" rule once replaced the word-by-word fade of **bold** text and left those words invisible."""
    import re
    from pathlib import Path

    html = (Path(__file__).parent.parent / "app" / "web_templates" / "onboarding.html").read_text()
    assert len(re.findall(r"^\s*\.hl \{", html, re.M)) == 1  # the bold highlight; the button flash uses its own class
    assert 'class="avatar"' not in html and 'class="orb"' not in html
    assert 'id="helpbtn" type="button" hidden' in html
