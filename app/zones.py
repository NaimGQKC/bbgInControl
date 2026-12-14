"""Zones an agent can pick when signing up (flow B): Zaragoza's neighbourhoods and the towns around it. The list is only names; each choice is turned
into a CASAFARI place (and remembered) when the agent signs up, so nothing is looked up while they are typing."""
from __future__ import annotations

import re
import unicodedata

from sqlalchemy import select

from .models import Event

BARRIOS = [
    "Actur", "Almozara", "Arcosur", "Arrabal", "Casablanca", "Casco Histórico", "Centro", "Delicias", "El Gancho", "El Rabal", "Las Fuentes", "Jesús",
    "La Jota", "La Cartuja", "La Paz", "Miralbueno", "Montecanal", "Oliver", "Parque Goya", "Parque Venecia", "Picarral", "Romareda", "San José", "San Pablo",
    "Santa Isabel", "Sur", "Torrero", "Universidad", "Valdefierro", "Valdespartera", "Vadorrey", "Rosales del Canal", "Parque Roma", "Tenerías",
]
PUEBLOS = [
    "Alagón", "Alfajarín", "Cadrete", "Casetas", "Cuarte de Huerva", "Épila", "Garrapinillos", "Juslibol", "La Muela", "María de Huerva", "Montañana",
    "Monzalbarba", "Movera", "Pedrola", "Peñaflor", "San Gregorio", "San Juan de Mozarrifar", "San Mateo de Gállego", "Utebo", "Villamayor de Gállego",
    "Villanueva de Gállego", "Zuera",
]


def _norm(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", (text or "").lower()) if unicodedata.category(c) != "Mn").strip()


def catalog() -> dict:
    return {"ciudad": [WHOLE_CITY], "barrios": sorted(set(BARRIOS), key=_norm), "pueblos": sorted(set(PUEBLOS), key=_norm)}


WHOLE_CITY = "Toda Zaragoza"
_WHOLE_OLD = "Toda Zaragoza capital"  # what accounts saved before the label was shortened


def pretty(name: str) -> str:
    """How a CASAFARI place name reads to people: "Zaragoza capital" -> "Zaragoza", "Área de Utebo" -> "Utebo"."""
    n = " ".join(str(name or "").split())
    n = re.sub(r"\s+capital$", "", n, flags=re.I)
    n = re.sub(r"^(área|area)\s+de\s+", "", n, flags=re.I)
    return n or str(name or "")


def resolve(s, name: str, city: str = "Zaragoza") -> dict | None:
    """The CASAFARI place for a zone name ({"id", "name"}) or None. Only an exact name inside the city's province counts (never a namesake, never the
    whole city or province unless the agent picked "Toda Zaragoza"). Catalog answers are remembered, because the Free plan allows only a few
    distinct places a day; a free-text zone is not remembered when it is not found."""
    from . import casafari
    from .web import _place

    name = " ".join(str(name or "").split())[:80]
    key = _norm(name)
    if not key:
        return None
    whole = key in {_norm(WHOLE_CITY), _norm(_WHOLE_OLD)}
    query = f"{city} capital" if whole else f"{name}, {city}"
    for e in s.execute(select(Event).where(Event.name == "place_resolved").order_by(Event.id.desc()).limit(2000)).scalars():
        if (e.data or {}).get("key") == key:
            return {"id": int(e.data["id"]), "name": e.data["name"]} if e.data.get("id") else None
    try:
        found = casafari.client().find_location(query)
    except casafari.CasafariError:
        return None  # not remembered: try again next time
    places = [p for p in (_place(x) for x in found) if p]
    inside = [p for p in places if _norm(city) in _norm(p.get("detail", "")) or _norm(city) in _norm(p["name"])]  # never a namesake in another province
    city_level = {_norm(city), _norm(city + " capital")}
    want = _norm(f"{city} capital") if whole else key
    exact = [p for p in inside if (_norm(p["name"]) == want or (not whole and _norm(p["name"]).endswith(key))) and (whole or _norm(p["name"]) not in city_level)]
    pick = exact[0] if exact else None
    if pick or key in {_norm(n) for n in BARRIOS + PUEBLOS + [WHOLE_CITY, _WHOLE_OLD]}:
        s.add(Event(name="place_resolved", data={"key": key, "id": pick["id"] if pick else 0, "name": pick["name"] if pick else name}))
    return {"id": pick["id"], "name": WHOLE_CITY if whole else pick["name"]} if pick else None


# ---------------------------------------------------------------- drawn areas (like Idealista's "zona personalizada")
# The agent draws a polygon on a map. CASAFARI only searches by place, so the polygon is turned into the SMALLEST CASAFARI place that has it
# (neighbourhood, then district, then city) and every listing found there is kept only if its own coordinates fall inside the polygon.
MAX_AREAS = 8
MAX_POINTS = 60
MAX_SPAN_DEG = 0.6  # about 50 km: a province-sized scribble is not a zone
SPAIN_BOX = (27.0, 44.5, -19.0, 5.5)  # lat min/max, lon min/max (includes the islands)


def clean_polygon(raw) -> list[list[float]] | None:
    """[[lat, lon], ...] with 3 to MAX_POINTS points, inside Spain and not huge; None if it is not a usable polygon. Rounded to ~1 m."""
    if not isinstance(raw, list) or not 3 <= len(raw) <= MAX_POINTS:
        return None
    pts = []
    for p in raw:
        if not isinstance(p, (list, tuple)) or len(p) != 2 or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in p):
            return None
        lat, lon = float(p[0]), float(p[1])
        if not (SPAIN_BOX[0] <= lat <= SPAIN_BOX[1] and SPAIN_BOX[2] <= lon <= SPAIN_BOX[3]):
            return None
        pts.append([round(lat, 5), round(lon, 5)])
    lats, lons = [p[0] for p in pts], [p[1] for p in pts]
    if max(lats) - min(lats) > MAX_SPAN_DEG or max(lons) - min(lons) > MAX_SPAN_DEG:
        return None
    if max(lats) - min(lats) < 0.0003 and max(lons) - min(lons) < 0.0003:
        return None  # a dot
    return pts


def inside(lat, lon, poly: list[list[float]]) -> bool:
    """Is the point inside the polygon (ray casting)? The border counts as inside closely enough for rounded listing coordinates."""
    try:
        y, x = float(lat), float(lon)
    except (TypeError, ValueError):
        return False
    hit = False
    n = len(poly)
    for i in range(n):
        y1, x1 = poly[i]
        y2, x2 = poly[(i + 1) % n]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            hit = not hit
    return hit


def centroid(poly: list[list[float]]) -> tuple[float, float]:
    return sum(p[0] for p in poly) / len(poly), sum(p[1] for p in poly) / len(poly)


_KIND_RANK = {"neighbourhood": 0, "neighborhood": 0, "district": 1, "city": 2}


def _lookup(s, name: str, province: str) -> dict | None:
    """The CASAFARI place called `name` inside `province` (exact name, or "Área de X" / "X capital"), neighbourhood before district before city.
    Answers, including "there is none", are remembered: the Free plan allows only a few distinct places a day."""
    from . import casafari
    from .web import _crumb, _place

    key = f"area:{_norm(name)}|{_norm(province)}"
    for e in s.execute(select(Event).where(Event.name == "place_resolved").order_by(Event.id.desc()).limit(3000)).scalars():
        if (e.data or {}).get("key") == key:
            return {"id": int(e.data["id"]), "name": e.data["name"]} if e.data.get("id") else None
    try:
        found = casafari.client().find_location(f"{name}, {province}")
    except casafari.CasafariError:
        return None  # not remembered: try again next time
    want = {_norm(name), _norm(f"area de {name}"), _norm(f"{name} capital")}
    best = None
    for loc in found:
        p = _place(loc)
        kind = str(loc.get("kind") or "").lower()
        if not p or _norm(p["name"]) not in want or kind not in _KIND_RANK:
            continue
        inside_province = _norm(province) in _norm(p.get("detail", "")) or any(_norm(province) == _norm(_crumb(c)) for c in loc.get("breadcrumbs") or [])
        if not inside_province:
            continue  # never a namesake in another province
        rank = (_KIND_RANK[kind], _norm(p["name"]) != _norm(name))
        if best is None or rank < best[0]:
            best = (rank, p)
    s.add(Event(name="place_resolved", data={"key": key, "id": best[1]["id"] if best else 0, "name": best[1]["name"] if best else name}))
    return {"id": best[1]["id"], "name": best[1]["name"]} if best else None


def resolve_area(s, hints: list, province: str, budget: list | None = None) -> dict | None:
    """The smallest CASAFARI place for a drawn area. `hints` are the names the map gave for the area's centre, smallest first
    (neighbourhood, district, town): the first one CASAFARI knows wins."""
    province = " ".join(str(province or "").split())[:60]
    if not province:
        return None
    seen = set()
    for h in hints if isinstance(hints, list) else []:
        name = " ".join(str(h or "").split())[:80]
        if not name or _norm(name) in seen:
            continue
        seen.add(_norm(name))
        if len(seen) > 3:
            break
        if budget is not None:  # a sign-up may ask CASAFARI only so many times (the Free plan allows few distinct places a day)
            if budget[0] <= 0:
                return None
            budget[0] -= 1
        p = _lookup(s, name, province)
        if p:
            return p
    return None
