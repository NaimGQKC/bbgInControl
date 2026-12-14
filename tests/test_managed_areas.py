"""Flow B zones drawn on a map (like a portal's "zona personalizada"): a polygon becomes the smallest CASAFARI place that has it, and each listing is kept
and offered only if its own coordinates fall inside a drawn area. Fakes + frozen clock."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import db, managed, prospecting as P, zones
from app.casafari import FakeCasafari, _l
from app.main import app
from app.models import Account, Event, Lead
from tests.conftest import run_jobs, sent
from tests.test_managed import ACTUR, LAURA, NAIM, OWNER, PICARRAL, agent_says, env, offers_of, pool_id, say  # noqa: F401  (env is autouse there)
from tests.test_prospecting import fake_casafari  # noqa: F401

INSIDE = [[41.64, -0.89], [41.64, -0.87], [41.66, -0.87], [41.66, -0.89]]  # contains the fake listings' point (41.65, -0.88)
ELSEWHERE = [[41.60, -0.95], [41.60, -0.93], [41.62, -0.93], [41.62, -0.95]]


def area(name="Zona oficina", poly=INSIDE, place=PICARRAL):
    return {"name": name, "polygon": poly, "place": {"id": place, "name": "Picarral"}}


def drawn_buyer(name, phone, poly, place=PICARRAL):
    with db.session_scope() as s:
        return managed.create_buyer(s, name=name, agency="X", phone=phone, zones=[], areas=[area(poly=poly, place=place)], approved=True).id


def listing(i, lat=41.65, lon=-0.88, phone=None, place=PICARRAL):
    x = _l(i, "Idealista", "apartment", 150000 + i, 80, phone or f"+3460077{i:04d}", "Marta Gómez", loc=place, first_seen="2026-09-29")
    if lat is None:
        x.pop("coordinates")
    else:
        x["coordinates"] = {"lat": lat, "lon": lon}
    return x


def run_pool(*listings):
    FakeCasafari.listings = list(listings)
    with db.session_scope() as s:
        return P.run_for_account(s, s.get(Account, pool_id()))


def test_a_polygon_must_be_a_real_area_inside_spain():
    assert zones.clean_polygon(INSIDE) == INSIDE
    assert zones.clean_polygon(INSIDE[:2]) is None and zones.clean_polygon("x") is None and zones.clean_polygon(None) is None
    assert zones.clean_polygon([[0, 0], [0, 1], [1, 1]]) is None  # not in Spain
    assert zones.clean_polygon([[41.0, -1.0], [41.0, 0.5], [42.0, 0.5]]) is None  # province-sized
    assert zones.clean_polygon([[41.6500, -0.8800], [41.6500, -0.8800], [41.6500, -0.8800]]) is None  # a dot
    assert zones.clean_polygon([[41.6, "x"], [41.6, -0.8], [41.7, -0.8]]) is None and zones.clean_polygon([[True, False]] * 3) is None
    assert zones.clean_polygon([[41.6, -0.9]] * 100) is None  # too many points


def test_a_point_is_inside_or_outside_the_polygon():
    assert zones.inside(41.65, -0.88, INSIDE) and not zones.inside(41.70, -0.88, INSIDE) and not zones.inside(41.65, -0.80, INSIDE)
    assert not zones.inside(None, -0.88, INSIDE) and not zones.inside("x", "y", INSIDE)


def test_a_drawn_area_becomes_the_smallest_casafari_place_the_map_names():
    with db.session_scope() as s:
        assert zones.resolve_area(s, ["Calle inventada", "Picarral", "Zaragoza"], "Zaragoza")["id"] == PICARRAL  # first name CASAFARI knows
        assert zones.resolve_area(s, ["Barrio inventado", "Zaragoza"], "Zaragoza")["id"] == 312416  # falls back to the city ("Zaragoza capital")
        assert zones.resolve_area(s, ["Picarral"], "Huesca") is None  # never a namesake in another province
        assert zones.resolve_area(s, ["Picarral"], "") is None and zones.resolve_area(s, "Picarral", "Zaragoza") is None and zones.resolve_area(s, [], "Zaragoza") is None


def test_the_sign_up_saves_the_polygon_and_searches_only_its_place():
    with TestClient(app) as c:
        r = c.post("/api/alta", json={"name": "Diego Ruiz", "phone": "611 000 222", "zones": [], "accept": True,
                                      "areas": [{"name": "Zona oficina", "polygon": INSIDE, "hints": ["Picarral", "Zaragoza"], "province": "Zaragoza"},
                                                {"name": "Fuera", "polygon": [[0, 0], [0, 1], [1, 1]], "hints": ["Picarral"], "province": "Zaragoza"},
                                                {"name": "Sin sitio", "polygon": INSIDE, "hints": ["Nada"], "province": "Zaragoza"}, "basura"]}).json()
        assert r["ok"] and r["zones"] == ["Zona oficina"] and r["missing"] == ["Fuera", "Sin sitio"], r
        assert c.post("/api/alta", json={"name": "A", "phone": "611000444", "zones": [], "areas": "x", "accept": True}).status_code == 400
    with db.session_scope() as s:
        a = next(x for x in s.execute(select(Account)).scalars() if x.agent_name == "Diego Ruiz")
        assert a.settings["areas"] == [{"name": "Zona oficina", "polygon": INSIDE, "place_id": PICARRAL}]
        assert a.settings["zones"] == [{"id": PICARRAL, "name": "Picarral", "geo": True}]


def test_a_listing_outside_every_drawn_area_is_never_contacted_and_one_without_coordinates_follows_its_place():
    drawn_buyer("Diego", "+34611000222", INSIDE)
    r = run_pool(listing(1), listing(2, 41.70, -0.80), listing(3, None))
    assert r["created"] == 2 and r["skipped"]["outside_agent_zones"] == 1, r
    with db.session_scope() as s:
        leads = {l.source_ref: l for l in s.execute(select(Lead)).scalars()}
        assert len(leads) == 2 and (leads["psl_fake001"].facts["_source"]["lat"], leads["psl_fake001"].facts["_source"]["lon"]) == (41.65, -0.88)


def test_the_offer_goes_only_to_the_agents_whose_area_holds_the_listing(clock):
    mine = drawn_buyer("Diego", "+34611000222", INSIDE)
    other = drawn_buyer("Otra", "+34611000333", ELSEWHERE)
    with db.session_scope() as s:
        whole = managed.create_buyer(s, name="Laura", agency="X", phone=LAURA, zones=[{"id": PICARRAL, "name": "Picarral"}], approved=True).id
    run_pool(listing(1))
    clock.advance(seconds=31)
    run_jobs()
    from app.llm import FakeBackend
    FakeBackend.push({"tool": "submit_lead", "input": {"availability": "lunes por la tarde"}}, {"text": "Perfecto, te contactarán."})
    say(pool_id(), "Sí, me interesa. Lunes por la tarde", "in1", "+34600770001")
    clock.advance(seconds=120)
    run_jobs()
    assert offers_of(mine) and offers_of(whole) and not offers_of(other)  # the whole-place agent and the one whose polygon holds the point
    with db.session_scope() as s:
        offered = {e.account_id for e in s.execute(select(Event).where(Event.name == "lead_offer")).scalars()}
        assert offered == {mine, whole}


def test_a_listing_outside_the_polygon_is_still_taken_when_another_agent_has_the_whole_place():
    drawn_buyer("Diego", "+34611000222", INSIDE)
    with db.session_scope() as s:
        managed.create_buyer(s, name="Laura", agency="X", phone=LAURA, zones=[{"id": PICARRAL, "name": "Picarral"}], approved=True)
    assert run_pool(listing(2, 41.70, -0.80))["created"] == 1
    with db.session_scope() as s:
        lead = s.execute(select(Lead)).scalar_one()
        assert [a.agent_name for a in managed.buyers_for_place(s, PICARRAL, lat=41.70, lon=-0.80)] == ["Laura"]
        assert sorted(a.agent_name for a in managed.buyers_for_place(s, PICARRAL, lat=41.65, lon=-0.88)) == ["Diego", "Laura"]
        assert lead.facts["_source"]["place_id"] == PICARRAL


def test_the_operator_sets_zone_prices_and_bad_lines_are_refused():
    with TestClient(app) as c:
        auth = ("admin", "pw")
        r = c.post("/admin/managed/prices", data={"prices": "544490 = 45\n312416: 40\n"}, auth=auth, follow_redirects=False)
        assert r.status_code == 303 and "Precios" in r.headers["location"]
        bad = c.post("/admin/managed/prices", data={"prices": "abc = 5\n544490 = 9999"}, auth=auth, follow_redirects=False)
        assert "No%20entiendo" in bad.headers["location"] or "No+entiendo" in bad.headers["location"]
        assert "544490 = 45" in c.get("/admin/managed", auth=auth).text
    with db.session_scope() as s:
        assert managed.ensure_pool(s).settings["zone_prices"] == {"544490": 45, "312416": 40}


def test_the_sign_up_page_checks_a_zone_while_the_agent_draws_and_remembers_it():
    from app import web

    web._place_hits.clear()
    with TestClient(app) as c:
        ok = c.post("/api/alta/place", json={"hints": ["Calle inventada", "Picarral", "Zaragoza"], "province": "Zaragoza"}).json()
        assert ok == {"ok": True, "place": "Picarral"}
        assert c.post("/api/alta/place", json={"zone": "Actur"}).json() == {"ok": True, "place": "Actur"}
        assert c.post("/api/alta/place", json={"zone": "Zona Inventada"}).json() == {"ok": True, "place": None}
        assert c.post("/api/alta/place", json={"hints": ["Picarral"], "province": ""}).json()["place"] is None
        assert c.post("/api/alta/place", json=["x"]).status_code == 422
        for _ in range(web.PLACE_PER_HOUR):
            r = c.post("/api/alta/place", json={"zone": "Actur"})
        assert r.status_code == 429  # a visitor cannot burn CASAFARI's daily place quota
    web._place_hits.clear()


def test_static_files_are_cached_and_pages_are_compressed():
    with TestClient(app) as c:
        r = c.get("/static/vendor/leaflet/leaflet.js")
        assert r.status_code == 200 and "max-age=86400" in r.headers["cache-control"]
        page = c.get("/alta", headers={"accept-encoding": "gzip"})
        assert page.headers.get("content-encoding") == "gzip" and page.status_code == 200
        assert c.get("/sparrow.vcf").status_code == 404  # no public WhatsApp configured: no contact card


def test_pretty_place_names():
    from app.zones import pretty
    assert pretty("Zaragoza capital") == "Zaragoza"
    assert pretty("Área de Utebo") == "Utebo"
    assert pretty("Actur") == "Actur"
    assert pretty("") == ""


def test_the_tab_icon_is_the_sparrow_on_every_page_and_at_the_default_address():
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as c:
        ico = c.get("/favicon.ico")
        assert ico.status_code == 200 and ico.headers["content-type"] == "image/x-icon" and ico.content[:4] == b"\x00\x00\x01\x00"
        for page in ("/alta", "/info", "/privacidad"):
            html = c.get(page).text
            assert "/static/brand/favicon.svg?v=3" in html and "/favicon.ico?v=3" in html, page
        assert "polygon" in c.get("/static/brand/favicon.svg").text


def test_the_info_page_offers_both_ways_of_working_and_the_from_price():
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as c:
        html = c.get("/info").text
    assert "Recibir propietarios de tu zona" in html and "Usar tu propio WhatsApp" in html
    assert 'href="/alta"' in html and 'action="/start?lang=es"' in html
    assert "desde 50 € (IVA incluido)" in html and "30 € + IVA por cada cita agendada" in html
