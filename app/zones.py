"""Zones an agent can pick when signing up (flow B): Zaragoza's neighbourhoods and the towns around it. The list is only names; each choice is turned
into a CASAFARI place (and remembered) when the agent signs up, so nothing is looked up while they are typing."""
from __future__ import annotations

import unicodedata

from sqlalchemy import select

from .models import Event

BARRIOS = [
    "Actur", "Almozara", "Arcosur", "Arrabal", "Casablanca", "Casco Histórico", "Centro", "Delicias", "El Gancho", "El Rabal", "Las Fuentes", "Jesús",
    "La Jota", "La Cartuja", "La Paz", "Miralbueno", "Montecanal", "Oliver", "Parque Goya", "Parque Venecia", "Picarral", "Romareda", "San José", "San Pablo",
    "Santa Isabel", "Sur", "Torrero", "Universidad", "Valdefierro", "Valdespartera", "Vadorrey", "Las Delicias", "Rosales del Canal", "Parque Roma", "Tenerías",
]
PUEBLOS = [
    "Alagón", "Alfajarín", "Cadrete", "Casetas", "Cuarte de Huerva", "Épila", "Garrapinillos", "Juslibol", "La Muela", "María de Huerva", "Montañana",
    "Monzalbarba", "Movera", "Pedrola", "Peñaflor", "San Gregorio", "San Juan de Mozarrifar", "San Mateo de Gállego", "Utebo", "Villamayor de Gállego",
    "Villanueva de Gállego", "Zuera",
]


def _norm(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", (text or "").lower()) if unicodedata.category(c) != "Mn").strip()


def catalog() -> dict:
    return {"barrios": sorted(set(BARRIOS), key=_norm), "pueblos": sorted(set(PUEBLOS), key=_norm)}


def resolve(s, name: str, city: str = "Zaragoza") -> dict | None:
    """The CASAFARI place for a zone name ({"id", "name"}) or None. Remembered, because the Free plan allows only a few distinct places a day."""
    from . import casafari
    from .web import _place

    key = _norm(name)
    if not key:
        return None
    for e in s.execute(select(Event).where(Event.name == "place_resolved").order_by(Event.id.desc()).limit(400)).scalars():
        if (e.data or {}).get("key") == key:
            return {"id": int(e.data["id"]), "name": e.data["name"]} if e.data.get("id") else None
    try:
        found = casafari.client().find_location(f"{name}, {city}")
    except casafari.CasafariError:
        return None  # not remembered: try again next time
    places = [p for p in (_place(x) for x in found) if p]
    inside = [p for p in places if _norm(city) in _norm(p.get("detail", "")) or _norm(city) in _norm(p["name"])]  # never a namesake in another province
    exact = [p for p in inside if _norm(p["name"]) == key or _norm(p["name"]).endswith(key)]
    pick = (exact or inside or [None])[0]
    s.add(Event(name="place_resolved", data={"key": key, "id": pick["id"] if pick else 0, "name": pick["name"] if pick else name}))
    return {"id": pick["id"], "name": pick["name"]} if pick else None
