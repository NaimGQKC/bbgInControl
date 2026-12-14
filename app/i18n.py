"""Agent-facing languages: Spanish (default), English and French. Leads in Spain always get Spanish."""
from fastapi import Request

LANGS = ("es", "en", "fr")
DEFAULT = "es"


def pick_lang(request: Request) -> str:
    """?lang=xx wins, then the cookie, then a French browser, then Spanish."""
    q = request.query_params.get("lang", "")
    if q in LANGS:
        return q
    c = request.cookies.get("lang", "")
    if c in LANGS:
        return c
    # Spain first: a Zaragoza agent's browser is often set to English, and nobody wants a Spanish product in English. Only a French browser switches
    # the language by itself; English is one tap away (EN in the corner).
    first = ((request.headers.get("accept-language") or "").split(",")[0].split(";")[0].strip().lower())[:2]
    if first == "fr":
        return "fr"
    return DEFAULT


def remember(response, request: Request, lang: str) -> None:
    if request.query_params.get("lang") == lang or request.cookies.get("lang") != lang:
        response.set_cookie("lang", lang, max_age=31536000, samesite="lax")


LANDING = {
    "es": {"title": "Sparrow AI · Asistente de WhatsApp para inmobiliarias",
           "text": "Un asistente de IA escribe por WhatsApp a cada propietario nuevo en 30 segundos y te agenda la valoración en tu Google Calendar. 30 € + IVA solo por cita agendada.",
           "cta": "Configurar mi asistente", "preparing": "Preparando tu asistente…",
           "privacy": "Privacidad", "terms": "Términos", "deletion": "Eliminación de datos",
           "text_b": "Una IA habla por WhatsApp con propietarios de tu zona y te pasa los que quieren una valoración, con sus horarios. Pagas {promo} € por cada uno de tus {promo_n} primeros propietarios y, después, desde {price} € según la vivienda (IVA incluido), solo por los que aceptes. Sin cuota mensual.",
           "cta_b": "Elegir mi zona", "alt_b": "¿Prefieres que escribamos desde tu propio WhatsApp y agendemos en tu Google Calendar?", "alt_cta": "Usa esta otra opción",
           "who": "Servicio de Zaragoza · Dudas:"},
    "en": {"title": "Sparrow AI · WhatsApp assistant for real estate agencies",
           "text": "An AI assistant messages every new owner on WhatsApp within 30 seconds and books the valuation in your Google Calendar. €30 + VAT only per booked appointment.",
           "cta": "Set up my assistant", "preparing": "Preparing your assistant…",
           "privacy": "Privacy", "terms": "Terms", "deletion": "Data deletion",
           "text_b": "An AI talks on WhatsApp with property owners in your area and passes you the ones who want a valuation, with their available times. You pay €{price} only for each owner you accept. No monthly fee.",
           "cta_b": "Choose my area", "alt_b": "Would you rather we write from your own WhatsApp and book into your Google Calendar?", "alt_cta": "Use this other option",
           "who": "A service from Zaragoza · Questions:"},
    "fr": {"title": "Sparrow AI · Assistant WhatsApp pour les agences immobilières",
           "text": "Un assistant IA écrit sur WhatsApp à chaque nouveau propriétaire en 30 secondes et planifie l'estimation dans votre Google Agenda. 30 € + TVA seulement par rendez-vous planifié.",
           "cta": "Configurer mon assistant", "preparing": "Préparation de votre assistant…",
           "privacy": "Confidentialité", "terms": "Conditions", "deletion": "Suppression des données",
           "text_b": "Une IA discute sur WhatsApp avec les propriétaires de votre zone et vous transmet ceux qui veulent une estimation, avec leurs disponibilités. Vous ne payez {price} € que pour chaque propriétaire que vous acceptez. Sans abonnement.",
           "cta_b": "Choisir ma zone", "alt_b": "Vous préférez que nous écrivions depuis votre propre WhatsApp et planifiions dans votre Google Agenda ?", "alt_cta": "Utiliser cette autre option",
           "who": "Un service de Saragosse · Questions :"},
}
ONB_TITLE = {"es": "Configura tu asistente · Sparrow AI", "en": "Set up your assistant · Sparrow AI", "fr": "Configurez votre assistant · Sparrow AI"}
