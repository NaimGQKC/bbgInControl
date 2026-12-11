"""Browser check of /alta (flow B sign-up), phone-size, through Playwright. Skipped when node/Playwright/Chromium are missing (or SKIP_E2E is set)."""
import json
import subprocess
import sys

import pytest
from sqlalchemy import select

from tests.test_e2e_onboarding import ROOT, _node_env, _start_server

SCRIPT = ROOT / "tests" / "e2e" / "alta.e2e.js"
EXPECTED = [
    "alta: first screen explains the offer and has no sideways scroll", "alta: a too-short mobile is refused on the spot",
    "alta: step 2 shows a map, a search box and no way forward yet", "alta: drawing shows an instruction and a finish button",
    "alta: the drawn zone appears as a card named after the neighbourhood the map gave", "alta: the next button works once a zone exists",
    "alta: a whole zone we cannot serve is flagged at once and blocks the next step until removed", "alta: whole-zone chips can be added too",
    "alta: zone names use the theme text colour (readable in dark mode)", "alta: the delete button is at least 44 px", "alta: the review shows the flat price per accepted owner", "alta: terms must be accepted",
    "alta: done screen greets, names the zone, explains what happens and says what was not found", "alta: the offer to use their own number is on the page",
    "alta: no sideways scroll on the done screen", "alta: no JavaScript errors",
]


@pytest.fixture(scope="module")
def alta_results(tmp_path_factory):
    ne = _node_env()
    if ne is None:
        pytest.skip("node + Playwright not available (or SKIP_E2E set)")
    node, nenv = ne
    tmp = tmp_path_factory.mktemp("alta")
    proc, port, env = _start_server(tmp, "alta", MANAGED_BRAND_NAME="Casa Directa")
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
