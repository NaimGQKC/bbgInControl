"""Browser check of /alta (flow B sign-up), phone-size, through Playwright. Skipped when node/Playwright/Chromium are missing (or SKIP_E2E is set)."""
import json
import subprocess
import sys

import pytest
from sqlalchemy import select

from tests.test_e2e_onboarding import ROOT, _node_env, _start_server

SCRIPT = ROOT / "tests" / "e2e" / "alta.e2e.js"
EXPECTED = [
    "alta: the first screen sells the offer, shows the WhatsApp offer preview, the price and a way to contact a person",
    "alta: the offer preview is the real message (zone, price in the text, buttons), and the price is on the first screen",
    "alta: the first screen has the main action above the fold and no sideways scroll",
    "alta: the page has real landmarks (main, header, footer) and a skip link",
    "alta: zones start as a short grouped list with a filter, and the map is not 1400 px down",
    "alta: the next button says what is missing",
    'alta: filtering "picar" leaves Picarral', 'alta: the filter understands "la almozara" and "casco antiguo"',
    "alta: a zone we cannot serve yet is flagged as such but never blocks the agent",
    "alta: chips have pressed state and the tray counts the zones",
    "alta: the search is off until the map has loaded, then works",
    "alta: drawing shows an instruction and a finish button, and the next button waits", "alta: Escape leaves drawing mode cleanly",
    "alta: the drawn zone is named after the place the agent searched (not after the map centre) and confirmed as covered",
    "alta: zone names use the theme colour and the remove button is at least 44 px",
    "alta: reloading in the middle keeps the chosen zones",
    "alta: step 2 is one short form with the price promise and no card",
    "alta: the browser Back button goes to the previous step, not out of the page",
    "alta: typing the mobile with +34 and dashes gives 611 000 222, not a wrong number", "alta: a landline is refused with the reason, next to the field",
    "alta: a too-short mobile is explained next to the field, focused and announced",
    "alta: the mobile is formatted as it is typed",
    "alta: terms must be accepted, and the message is next to the box",
    "alta: when our server fails the agent sees why, in view, and keeps what they typed",
    "alta: the done screen greets, lists the zones, says who writes and what happens",
    "alta: the done screen no longer pushes the heavier option",
    "alta: no sideways scroll on the done screen",
    "alta: dark mode has a dark page and readable links",
    "alta: on desktop the zone step shows the list and a big map side by side",
    "alta: no sideways scroll on a 320 px phone in any step",
    "alta: no JavaScript errors",
]


@pytest.fixture(scope="module")
def alta_results(tmp_path_factory):
    ne = _node_env()
    if ne is None:
        pytest.skip("node + Playwright not available (or SKIP_E2E set)")
    node, nenv = ne
    tmp = tmp_path_factory.mktemp("alta")
    proc, port, env = _start_server(tmp, "alta", MANAGED_BRAND_NAME="Sparrow AI", CONTACT_EMAIL="hola@sparrowai.eu", PUBLIC_WHATSAPP="34600000000")
    try:
        run = subprocess.run([node, str(SCRIPT), json.dumps({"base": f"http://127.0.0.1:{port}", "shot": str(tmp / "alta.png")})], env=nenv, capture_output=True, text=True, timeout=120)
        out = {}
        for line in run.stdout.splitlines():
            if line.startswith("RESULT "):
                r = json.loads(line[7:])
                out[r["name"]] = r
        if not out:
            pytest.skip("Chromium could not run here: " + (run.stderr or run.stdout)[-300:])
        out["_db"] = (env, tmp)
        yield out
    finally:
        proc.terminate()


@pytest.mark.parametrize("case", EXPECTED)
def test_alta_case(alta_results, case):
    r = alta_results.get(case)
    assert r is not None, f"did not run: {[k for k, v in alta_results.items() if k != '_db' and not v['ok']]}"
    assert r["ok"], r["detail"]


def test_the_agent_really_exists_afterwards(alta_results):
    env, _ = alta_results["_db"]
    code = ("from sqlalchemy import select\nfrom app import db\nfrom app.models import Account\n"
            "with db.session_scope() as s:\n    a = [x for x in s.execute(select(Account)).scalars() if (x.settings or {}).get('buyer')]\n"
            "    print(len(a), a[0].agent_name, a[0].agency, sorted(z['name'] for z in a[0].settings['zones']), [(x['name'], len(x['polygon']), x['place_id']) for x in a[0].settings['areas']], [z.get('geo') for z in a[0].settings['zones']])\n")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True).stdout.strip()
    assert out.startswith("1 Diego Ruiz MundoCasa") and "Picarral" in out and "Actur" in out and "Utebo" not in out, out
    assert "('Zona oficina', 4, 544490)" in out and "True" in out, out  # the drawn polygon is kept, and its place is searched only for that polygon
