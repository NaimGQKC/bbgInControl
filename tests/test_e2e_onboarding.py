"""Browser end-to-end cases for the onboarding chat (real Chromium through Playwright, see tests/e2e/onboarding.e2e.js).

Skipped when node/Playwright/Chromium are not available. Two throw-away servers run on SQLite: one in fake mode (most cases)
and one flagged "live" so the page loads Facebook's SDK, which the script replaces with a stub (Meta's window cannot be automated).
Set SKIP_E2E=1 to skip them on a quick run.
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "tests" / "e2e" / "onboarding.e2e.js"


def _node_env():
    node = shutil.which("node")
    if not node or os.environ.get("SKIP_E2E"):
        return None
    try:
        root = subprocess.run(["npm", "root", "-g"], capture_output=True, text=True, timeout=30).stdout.strip()
    except Exception:
        return None
    env = {**os.environ, "NODE_PATH": root}
    ok = subprocess.run([node, "-e", "require('playwright')"], env=env, capture_output=True, timeout=30).returncode == 0
    return (node, env) if ok else None


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _start_server(tmp, name, **extra):
    port = _free_port()
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{tmp}/{name}.db", "WHATSAPP_MODE": "fake", "CALENDAR_MODE": "fake", "LLM_MODE": "fake",
           "RUN_WORKER_IN_WEB": "false", "SESSION_SECRET": "e2e", "META_APP_SECRET": "", "DEFAULT_FLOW": "a", **extra}
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port), "--log-level", "warning"], cwd=ROOT, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(80):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/info", timeout=1)
            return proc, port, env
        except Exception:
            time.sleep(0.25)
    proc.terminate()
    raise RuntimeError("server did not start")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def _new_account(port, env, google=True):
    """POST /start (what the site does), then connect Google in that server's database."""
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        opener.open(urllib.request.Request(f"http://127.0.0.1:{port}/start", data=b"", method="POST"))
    except urllib.error.HTTPError as e:
        token = re.search(r"/o/([\w-]+)", e.headers["location"]).group(1)
    if google:
        code = ("from sqlalchemy import select\nfrom app import db, onboarding\nfrom app.models import Account\ndb.init_db()\n"
                "with db.session_scope() as s:\n    a = s.execute(select(Account).where(Account.public_token == %r)).scalar_one()\n"
                "    onboarding.save_google(s, a, {'access_token': 'a', 'refresh_token': 'r', 'expires_in': 3600})\n") % token
        subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, check=True)
    return token


@pytest.fixture(scope="module")
def e2e_results(tmp_path_factory):
    ne = _node_env()
    if ne is None:
        pytest.skip("node + Playwright not available (or SKIP_E2E set)")
    node, nenv = ne
    tmp = tmp_path_factory.mktemp("e2e")
    fake, fport, fenv = _start_server(tmp, "fake")
    live, lport, lenv = _start_server(tmp, "live", WHATSAPP_MODE="live", META_APP_ID="111", META_CONFIG_ID="222")
    try:
        tokens = {k: _new_account(fport, fenv) for k in ("flow", "phone_meta", "paste")}
        tokens.update({"lang_en": _new_account(fport, fenv, google=False), "lang_fr": _new_account(fport, fenv, google=False)})
        tokens.update({k: _new_account(lport, lenv) for k in ("live1", "live2", "live3", "live4")})
        cfg = {"base": f"http://127.0.0.1:{fport}", "live": f"http://127.0.0.1:{lport}", "tokens": tokens}
        run = subprocess.run([node, str(SCRIPT), json.dumps(cfg)], env=nenv, capture_output=True, text=True, timeout=420)
        out = {}
        for line in run.stdout.splitlines():
            if line.startswith("RESULT "):
                r = json.loads(line[7:])
                out[r["name"]] = r
        if not out:
            pytest.skip("Chromium could not run here: " + (run.stderr or run.stdout)[-300:])
        yield out
    finally:
        fake.terminate()
        live.terminate()


EXPECTED = [
    "bold words are visible", "no orb, no header help button, compact header", "typing box glows and says what to write", "help chip answers at once",
    "help answer highlights \"Mis datos\"", "Zaragoza shows 12 areas + back + other", "area pill toggles on and off", "\"Otra zona\" puts the cursor in the typing box",
    "independent agent: no \"Independiente\" next to the name, \"agente inmobiliario\" in the message", "offer to change the text, with the cost",
    "invalid text cannot be saved", "preview shows the closing line (AI + STOP)", "custom first message saved as pending", "answer buttons are big and stacked",
    "Meta steps: 8, the first one is the button, \"No compartir\" before the card", "before Meta: tells them to ask in this chat if they get lost", "no copy-helper box, no \"cópialo de aquí\"", "bold words visible at the Meta step (\"copia de seguridad\")",
    "Meta button + the three help chips", "QR chip draws the 4 steps (the last one: do not share the history)", "proactive \"are you lost?\" appears", "lost menu: 6 screens + other",
    "lost menu answers, comes back, does not repeat its intro", "help mode: the way to a person sits next to \"Volver\"",
    "talking to a person leaves ONE input area (no typing box)", "\"Mis datos\" lists the first message and the independent choice",
    "home page is the chat (redirected)", "phone: no \"use a computer\" gate, straight to Google", "phone: no sideways scroll, header ≤ 100px",
    "phone at the Meta step: connect button, computer only as an option", "phone steps: access code, copy, Connect, No compartir, paste (no QR)", "phone: drawing of the access-code screen", "phone lost menu offers the access code, not the QR",
    "pasting text is left alone", "pasted screenshot shows a thumbnail and opens the question box", "\"Quitar\" removes the screenshot", "\"Volver\" returns to the pending question",
    "opening \"talk to a person\" hides the typing box", "\"Seguir aquí\" brings the question back",
    "en: screen is translated and bold words are visible", "fr: screen is translated and bold words are visible",
    "Meta opens: chat takes the left half, SDK called once", "no code: honest message (not \"window closed\"), lost button first, retry with warning",
    "breadcrumbs: the click and the empty callback reach the server", "split view is released afterwards", "Meta finishing after the callback: asks for one more tap",
    "QR step reported by Meta: tip, the drawings, and \"No compartir\" for the history", "Meta finished: waiting notice with the time", "connecting: waiting notice, nothing sent twice",
    "the code and the WhatsApp account are sent to the server once", "server error: plain message, no \"arriba\", help instead",
    "after 3 tries in a row, Meta is not opened again (it would block them)", "Meta coming back as a full page with ?code=: connects from it and cleans the address", "no JavaScript errors anywhere",
]


@pytest.mark.parametrize("case", EXPECTED)
def test_onboarding_case(e2e_results, case):
    r = e2e_results.get(case)
    assert r is not None, f"case did not run (an earlier step failed): {sorted(k for k, v in e2e_results.items() if not v['ok'])}"
    assert r["ok"], r["detail"]
