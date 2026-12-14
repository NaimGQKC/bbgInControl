"""The agent-written cold first message (private owners found through prospecting).

The agent edits the body; Sparrow ALWAYS appends the footer (assistant disclosure, opt-out word, where the number
came from). The footer cannot be removed: it is what Meta, the GDPR information duty and the opt-out rule need.
Pure functions only: no database, no network.
"""
import re

MAX_BODY = 600
ALLOWED_FIELDS = ("nombre", "tipo", "zona", "agente", "agencia")  # {nombre} is the owner's first name or a neutral greeting

# {{n}} order used when the text goes to Meta as a template (fixed, so the example list is stable).
FIELD_ORDER = ALLOWED_FIELDS

DEFAULT_BODY = {
    "es": "Hola {nombre}, soy el asistente virtual de {agente} ({agencia}). Hemos visto tu anuncio de {tipo} en {zona}. ¿Sigues vendiéndolo por tu cuenta?",
    "fr": "Bonjour {nombre}, je suis l'assistant virtuel de {agente} ({agencia}). Nous avons vu votre annonce de {tipo} à {zona}. Vendez-vous toujours par vous-même ?",
    "en": "Hi {nombre}, I'm the virtual assistant of {agente} ({agencia}). We saw your listing for a {tipo} in {zona}. Are you still selling it yourself?",
}

# Appended after the agent's text. {privacy} is the public privacy-policy URL. It always names the assistant and the
# agent (G13), even if the agent's own text doesn't.
FOOTER = {
    "es": "Te escribe el asistente virtual de {agente}. Vi tu anuncio publicado en un portal inmobiliario. Si no quieres que te escriba más, responde BAJA. Más información: {privacy}",
    "fr": "C'est l'assistant virtuel de {agente} qui vous écrit. J'ai vu votre annonce publiée sur un portail immobilier. Pour ne plus recevoir de messages, répondez STOP. Plus d'informations : {privacy}",
    "en": "This is the virtual assistant of {agente}. I saw your listing published on a property portal. If you don't want me to write again, reply STOP. More information: {privacy}",
}

# Footer v2 (the text Meta approves from now on): ONE short line, no link, no domain (a long footer with a web address reads like a scam to a private
# seller). It still says it is an AI (G13) and gives the opt-out word. When the agent's own text already says "asistente virtual de {agente}" the footer
# must not say it again; without that phrase the disclosure stays in the footer. The privacy information (GDPR art. 14) goes in the second message
# (see engine: privacy line appended to the AI's first reply). v1 stays above because templates already approved at Meta keep the text they were approved with.
COLD_FOOTER_V = 2
FOOTER_V2 = {
    "es": "Vi tu anuncio en un portal inmobiliario. Soy una IA: si prefieres que no te escriba más, responde BAJA.",
    "fr": "J'ai vu votre annonce sur un portail immobilier. Je suis une IA : si vous préférez que je ne vous écrive plus, répondez STOP.",
    "en": "I saw your listing on a property portal. I'm an AI: if you'd rather I didn't write again, reply STOP.",
}
FOOTER_V2_INTRO = {  # when the agent's text does not introduce the assistant itself
    "es": "Te escribe el asistente virtual de {agente}. ",
    "fr": "C'est l'assistant virtuel de {agente} qui vous écrit. ",
    "en": "This is the virtual assistant of {agente}. ",
}
_INTRO_IN_BODY = {"es": r"asistente virtual de \{agente\}", "fr": r"assistant virtuel de \{agente\}", "en": r"virtual assistant of \{agente\}"}

# Flow B closing line (founder, 14 Dec): short, the AI disclosure and the opt-out word; the body itself already says where the number comes from (the listing).
FOOTER_MANAGED = {
    "es": "Si prefieres que no te escriba más, responde BAJA. Soy una IA.",
    "fr": "Si vous préférez que je ne vous écrive plus, répondez STOP. Je suis une IA.",
    "en": "If you'd rather I didn't write again, reply STOP. I'm an AI.",
}

# Flow B (Sparrow-managed): the cold text of the agency that works with local agents. It never names an agent: the lead is offered to the agents of the
# zone only after the owner has agreed. "asistente virtual" is the AI disclosure (G13); {agencia} is the brand name.
MANAGED_BODY = {
    "es": "Hola {nombre}, hemos visto tu anuncio de {tipo} en {zona} y trabajamos con agentes de la zona que pueden hacerte una valoración de tu vivienda. ¿Sigues con la venta por tu cuenta?",
    "fr": "Bonjour {nombre}, nous avons vu votre annonce de {tipo} à {zona} et nous travaillons avec des agents de la zone qui peuvent estimer votre bien. Vendez-vous toujours par vous-même ?",
    "en": "Hi {nombre}, we saw your listing for a {tipo} in {zona} and we work with local agents who can value your home. Are you still selling it yourself?",
}

# Owners who ASKED for a valuation (leads): the agent may rewrite the text; this closing line stays (assistant disclosure + opt-out).
WARM_FOOTER = {
    "es": "Soy IA. Respeto tu tiempo: si prefieres que no te escriba, respóndeme STOP y no te molesto más.",
    "fr": "Je suis une IA. Je respecte votre temps : si vous préférez que je ne vous écrive pas, répondez STOP et je ne vous dérangerai plus.",
    "en": "I'm an AI. I respect your time: if you'd rather I didn't write, reply STOP and I won't bother you again.",
}
DEFAULT_WARM_BODY = {  # the same words as the standard template lead_first_contact_v3, so "no change" means no new template
    "es": "Hola {nombre}, te escribo de parte de {agente} ({agencia}), que te ofrece, sin coste ni compromiso, un estudio de mercado con los precios a los que se han vendido viviendas parecidas a la tuya en {zona}. ¿Sigues pensando en venderla?",
    "fr": "Bonjour {nombre}, je vous écris de la part de {agente} ({agencia}), qui vous propose, sans frais ni engagement, une étude de marché avec les prix auxquels des biens similaires au vôtre se sont vendus à {zona}. Envisagez-vous toujours de vendre ?",
    "en": "Hi {nombre}, I'm writing on behalf of {agente} ({agencia}), who offers you, at no cost and with no commitment, a market study with the prices similar homes to yours have sold for in {zona}. Are you still thinking of selling?",
}

SAMPLE = {
    "es": {"nombre": "Marta", "tipo": "piso", "zona": "Zaragoza", "agente": "Laura", "agencia": "Inmobiliaria Sur"},
    "fr": {"nombre": "Marie", "tipo": "appartement", "zona": "Lyon", "agente": "Laura", "agencia": "Agence Sud"},
    "en": {"nombre": "Emma", "tipo": "flat", "zona": "Madrid", "agente": "Laura", "agencia": "South Realty"},
}

# Risks the onboarding chat must tell the agent about before they accept (the agent decides; we only warn).
RISKS = {
    "es": [
        "Meta puede rechazar el texto o bajar la calidad de tu número de WhatsApp si muchos propietarios lo bloquean o lo denuncian; en el peor caso, Meta limita o suspende tu número.",
        "Escribir a propietarios que no te conocen exige una base legal (por ejemplo interés legítimo) y respetar la baja inmediata; eres el responsable de esos datos y de ese texto.",
        "Los portales tienen sus propias condiciones de uso; tú respondes de tu acuerdo con ellos.",
        "Evita promesas de precio, urgencias falsas y cifras que no puedas demostrar.",
    ],
    "fr": [
        "Meta peut refuser le texte ou dégrader la qualité de votre numéro WhatsApp si beaucoup de propriétaires le bloquent ou le signalent ; au pire, Meta limite ou suspend votre numéro.",
        "Écrire à des propriétaires qui ne vous connaissent pas exige une base légale (par exemple l'intérêt légitime) et le respect immédiat du refus ; vous êtes responsable de ces données et de ce texte.",
        "Les portails ont leurs propres conditions d'utilisation ; vous répondez de votre accord avec eux.",
        "Évitez les promesses de prix, les fausses urgences et les chiffres que vous ne pouvez pas prouver.",
    ],
    "en": [
        "Meta can reject the text or lower your WhatsApp number's quality if many owners block or report it; in the worst case Meta limits or suspends your number.",
        "Writing to owners who don't know you needs a legal basis (for example legitimate interest) and an immediate opt-out; you are responsible for that data and that text.",
        "Portals have their own terms of use; you answer for your agreement with them.",
        "Avoid price promises, false urgency and figures you can't prove.",
    ],
}

_FIELD_RE = re.compile(r"\{(\w+)\}")
_URL_RE = re.compile(r"(https?://|www\.)", re.I)
_PROMISE_RE = re.compile(r"\b(garantiz\w+|100\s?%|gratis|sin compromiso y sin coste|garanti\w+|gratuit\w*|guarantee\w*|free)\b", re.I)


def default_body(lang: str = "es", kind: str = "cold") -> str:
    table = DEFAULT_WARM_BODY if kind == "warm" else DEFAULT_BODY
    return table.get(lang, table["es"])


# Section of the privacy policy written for owners (GDPR art. 14 notice): the footer link lands right there.
OWNERS_ANCHOR = {"es": "#propietarios", "fr": "#proprietaires", "en": "#owners"}


def footer(lang: str, privacy_url: str, kind: str = "cold", v: int = 1, body: str = "") -> str:
    if kind == "warm":
        return WARM_FOOTER.get(lang, WARM_FOOTER["es"])
    url = privacy_url if "#" in privacy_url else privacy_url + OWNERS_ANCHOR.get(lang, OWNERS_ANCHOR["es"])
    if kind == "managed":
        base = FOOTER_MANAGED.get(lang, FOOTER_MANAGED["es"])
    elif v >= 2:
        base = FOOTER_V2.get(lang, FOOTER_V2["es"])
        if not re.search(_INTRO_IN_BODY.get(lang, _INTRO_IN_BODY["es"]), body or "", re.I):
            base = FOOTER_V2_INTRO.get(lang, FOOTER_V2_INTRO["es"]) + base  # G13: say who writes, once
    else:
        base = FOOTER.get(lang, FOOTER["es"])
    return base.replace("{privacy}", url)  # {agente} is filled in later, with the other fields


def validate(body: str) -> tuple[list[str], list[str]]:
    """Return (problems, warnings). Problems block saving; warnings are shown to the agent, who decides."""
    body = (body or "").strip()
    problems: list[str] = []
    warnings: list[str] = []
    if len(body) < 20:
        problems.append("too_short")
    if len(body) > MAX_BODY:
        problems.append("too_long")
    bad = sorted({f for f in _FIELD_RE.findall(body) if f not in ALLOWED_FIELDS})
    if bad:
        problems.append("unknown_field:" + ",".join(bad))
    if _URL_RE.search(body):
        problems.append("link_not_allowed")  # our footer carries the only link; links in cold texts get templates rejected
    if body[:1] == "{" or body[-1:] == "}":
        problems.append("starts_or_ends_with_field")  # Meta rejects bodies that start or end with a variable
    if _PROMISE_RE.search(body):
        warnings.append("promise_words")
    letters = [c for c in body if c.isalpha()]
    if letters and sum(c.isupper() for c in letters) / len(letters) > 0.4:
        warnings.append("shouting")
    return problems, warnings


def full_text(body: str, lang: str, privacy_url: str, kind: str = "cold", v: int = 1) -> str:
    """Agent text + the mandatory footer (still with {fields})."""
    return f"{body.strip()}\n\n{footer(lang, privacy_url, kind, v, body)}"


def to_template_body(body: str, lang: str, privacy_url: str, kind: str = "cold", v: int = 1) -> tuple[str, list[str]]:
    """Turn the agent text + footer into a Meta template body with {{1}}.. in FIELD_ORDER, plus the example values.
    Only fields actually used get a number (Meta needs every variable to have an example)."""
    text = full_text(body, lang, privacy_url, kind, v)
    used = [f for f in FIELD_ORDER if "{%s}" % f in text]
    for i, f in enumerate(used, start=1):
        text = text.replace("{%s}" % f, "{{%d}}" % i)
    return text, [SAMPLE.get(lang, SAMPLE["es"])[f] for f in used]


def used_fields(body: str, kind: str = "cold", v: int = 1) -> list[str]:
    """Fields of the agent's text plus those of the footer ({agente}), in template order: the order of {{1}}, {{2}}..."""
    text = body + " " + (WARM_FOOTER["es"] if kind == "warm" else footer("es", "", kind, v, body))
    return [f for f in FIELD_ORDER if "{%s}" % f in text]


def render(body: str, lang: str, privacy_url: str, values: dict, kind: str = "cold", v: int = 1) -> str:
    """What the owner actually reads: agent text + footer with the real values (missing nombre -> neutral greeting)."""
    vals = dict(values)
    if not vals.get("nombre"):
        vals["nombre"] = {"es": "buenas", "fr": "bonjour", "en": "there"}.get(lang, "buenas")
    text = full_text(body, lang, privacy_url, kind, v)
    for k, val in vals.items():
        text = text.replace("{%s}" % k, str(val))
    return text
