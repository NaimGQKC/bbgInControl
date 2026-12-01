# Sparrow AI — instructions for Claude Code

WhatsApp AI assistant for independent real estate agents (RE/MAX first, leads from Lystos). New lead → WhatsApp from the agent's own number (Meta Coexistence) in 30s → Spanish seller conversation → valuation booked in the agent's Google Calendar. Pricing: €30 per booked meeting, no setup fee (the Stripe payment step is skipped unless `STRIPE_PAYMENT_LINK` is set). The full product design lives in the Claude project (`sparrow-ai-design.md`); follow it.

## Talking to Naim
English, short, simple language, explain any jargon. Push back when something is wrong. Lead-facing copy: Spanish from Spain.

## Code map
- `app/engine.py` — the flow and job handlers. `send_to_lead()` is the ONLY way to message a lead.
- `app/guards.py` — `can_contact()` (single gate), allowed hours, 24h window.
- `app/prompt.py` — seller script. `app/llm.py` — AI tool loop + tool schemas (`LLM_PROVIDER`: azure_openai default, openai, anthropic).
- `app/templates.py` — ALL template names/texts (bump the `_vN` suffix when a text changes).
- `app/webhooks.py` — Meta webhooks. `app/web.py` — onboarding, OAuth, intake, legal. `app/admin.py` — ops console.
- `app/jobs.py` — Postgres job queue; handlers registered with `@jobs.handler("type")`.
- `app/casafari.py` — CASAFARI Private Seller Leads client (real + fake). `app/prospecting.py` — turns private-seller listings for one zone into leads (filters, dedupe, daily cap) via `engine.ingest_lead`; jobs `prospect_scan`, `prospect`, `source_cleanup`. `scripts/casafari_yield.py` — yield/cost check per area (masked output, capped, no DB writes).
- `app/coldmsg.py` — the agent-written cold first message: validation, risk list for the onboarding chat, mandatory footer (names the assistant + agent, BAJA/STOP, source, privacy link). `app/quality.py` — reads the agent number's Meta quality rating (feeds prospecting's auto-pause).
- Real/fake clients: `WHATSAPP_MODE`, `CALENDAR_MODE`, `LLM_MODE`, `CASAFARI_MODE` = `live|fake` (CASAFARI defaults to fake).

## Onboarding (the product's promise: one hands-on conversation, then hands-off)
`app/web_templates/onboarding.html` is a guided chat with a named assistant (`ASSISTANT_NAME`) that is openly an AI (AI Act) but warm and human in voice. Steps live in `app/onboarding.py` (`STEPS`): Google (gives name + email, calendar is read once to prove it works) → agency + zones → mobile → preview of the exact first message an owner will get (same code path as the real message) → Stripe payment (skipped without `STRIPE_PAYMENT_LINK`) → WhatsApp Business check → Meta Embedded Signup → alert number → wait for Meta approval (the page flips to "listo" by itself). Free-text preferences ("cómo quieres que trabaje", saved in `extra_context`, goes into the AI prompt but never beats the hard rules) are optional and offered at the end ("Afinar cómo trabajo") and in "Mis datos", not in the main path. We never ask for a tax ID (autónomos don't need Meta business verification; only Sparrow does). Keep the chat short (bot messages under ~25 words, at most two in a row before a button), one thing at a time. ONE input area: the typed-answer box exists only while a typed answer is expected (it carries a visible label) or after the agent taps "Preguntar algo" (help mode, with a "Volver" button); with buttons on screen there is no text box, so nobody types into the wrong place. Help answers stay under ~30 words (`helpchat.shorten` is the safety net). Help is proactive, not hidden: every step shows "?" buttons with the usual doubts and instant canned answers (`FAQ`/`helpChips` in `onboarding.html`, EN/FR in `i18n_onb.py`); "Otra duda" opens the free-text AI help. When a step gets a new field or screen, add its likely doubts to `FAQ`. The Meta step on a phone offers "Enviarme el enlace" because a QR cannot be scanned on the same phone; never ask the same thing twice (a new browser has no memory: trust the server's answers). Keep "Hablar con una persona" always visible (they choose a call or a message; it alerts the operator). Quick-reply buttons must say exactly what the agent would say; no avatar or voice in the MVP. Lead-facing copy stays "el asistente virtual de {agente}" (G13): the named persona is only for agents.

## Languages
Two different things:
1. **Screen language** (agent-facing: landing, onboarding, legal pages, onboarding help chat): Spanish, English, French. In `onboarding.html` every text goes through `tr("texto en español", {vars})`; add its English and French to `app/i18n_onb.py` (a test fails otherwise; keep `{placeholders}`, `**bold**` and tags).
2. **Lead language** (what the agent's owners receive): `account.settings["lang"]` = `es` (default) | `fr` | `en`, chosen in the onboarding chat. Everything lead-facing goes through `app/lang.py` (dates, free texts, opt-out words, phone prefix, calendar texts) and `app/templates.py` (each WhatsApp template has es/fr/en; same name per language at Meta; submitted in the agent's language at connect; the account goes live when ITS language is approved). The AI prompt exists in the three languages (`app/prompt.py`); G13 (introduce as the virtual assistant) holds in each. Opt-out words: BAJA, STOP, ARRÊT and so on (`guards.OPT_OUT_WORDS`). Agent alerts from the Sparrow number use the agent's language; the operator's template stays Spanish.
Adding a language later: texts in `lang.py`, bodies in each template's `texts`, a prompt function, the demo texts in `onboarding.html`, and a test.

## Rules (never break)
- Never hardcode Meta IDs, tokens, phone numbers or agency data: env vars or DB. Per-agent tokens are encrypted (`app/crypto.py`).
- Every outbound message goes through `send_to_lead` → `can_contact`. Check `do_not_contact` everywhere.
- The LLM never writes lead state; only tools and code do. LLM/tool error → handoff (fail closed).
- Webhooks and intake are idempotent (unique `wa_message_id`, `dedupe_key`, unique (account, phone)).
- Never read or answer chats with contacts that aren't leads (G1). Once the agent writes after the lead replied, the AI stops for that lead until resumed (G8).
- The AI always says it is an AI and never claims to be human (G13): the first message carries a one-line footer ("Soy IA. ... STOP"; Sparrow's, never removable even when agents can edit the rest of the message); when the agent writes first, the AI's first reply says "Soy el asistente de inteligencia artificial de {agente}" (added by code if the model forgets). The agent decides everything else (text, hours, prospecting): Lucía recommends and explains the risks.
- Log every message and every LLM turn.
- AI usage is capped (`ai_max_*` settings in `app/config.py`): at the per-lead cap the chat is handed to the agent and the model is not called; long lead messages are cut before the model. Never remove these caps.
- Keep the pilot lean: no dashboards, settings pages, Google Ads intake or new CRMs until the core loop is proven.
- Prospecting (CASAFARI) is opt-in twice: global `PROSPECTING_ENABLED` (default false) and `account.settings["prospecting"]["enabled"]` (default false). Spain only, live accounts only. It never messages anyone: listings go through `engine.ingest_lead` and the normal first_contact → `can_contact` → `send_to_lead`. Keep the caps: pages per run (`PROSPECTING_MAX_PAGES_PER_RUN`, hard max 4, 10 tokens each), `daily_cap` (hard max 50), errors (402/429) stop the run without a retry. Skip numbers opted out on any account or on the suppression hash list.
- Every CASAFARI lead records its source in `lead.facts["_source"]` (provider, listing id, portal, `expires`). Keys starting with `_` are code-only: they never reach the AI prompt and `save_facts` can't write them. CASAFARI terms: store results only while our CASAFARI account is open + 30 days (`CASAFARI_CLOSED_ON` shortens `expires`), never resell, never keep raw API payloads, never print phones or names from it (mask them).
- The AGENT writes the cold first message and accepts the risks in the onboarding chat (`ack_at`); Sparrow only warns and always appends the footer (never removable). It goes to Meta as the agent's own template `cold_first_contact_v{n}`; nothing is pulled or sent until Meta approves it. Cold leads: no follow-ups; hard stops (BAJA/STOP, data requests, threats) end the chat in code (data requests and clear threats against us also stop every other lead and alert the agent: `guards.warm_hard_stop`; a failed first message alerts the agent except for cold leads); one soft-no reply (the agent's own `success_pitch`, never invented numbers), a second no ends it. Prospecting pauses itself (never auto-resumes) on bad number quality, opt-outs >15% of the last 50 leads, or CASAFARI out of tokens. Pull cadence `PROSPECTING_POLL_HOURS` (default 3, 10 tokens = EUR 0.40 per page).
- Terms/privacy (`legal.html`): agent = controller and responsible for contacts, messages and lawful basis; Sparrow = processor (DPA in the terms) and own controller only for aggregated analytics. Draft pending a Spanish lawyer's review (LSSI art. 21 on cold WhatsApp is the main open point).
- No schema changes without a migration path: `create_all` does not alter existing tables, so new data goes into existing columns/JSON (e.g. the `stripe` row in `integrations`).

- Hours and billing (founder decisions, 26 Nov 2026): messages (owners who asked AND prospecting) go out 08:00-22:00 every day in the account's timezone; the agent can only narrow that window (`guards._window`). The agent pays €30 when a meeting is SCHEDULED by our assistant (`/admin/billing`, by booking date, test meetings excluded); deleting or moving the calendar event does not undo it; owners who asked to cancel in chat are flagged for a manual credit decision.

## Tests
`pytest -q` must stay green. Every guardrail G1–G14 has a test in `tests/test_flow.py`; add one for every new rule. Use the frozen clock (`db.FROZEN_NOW`) and fakes.

## Pending
0. Before real prospecting: lawyer review of terms/privacy; ask CASAFARI in writing whether one Sparrow key serving several agents is allowed (their terms ban passing results to third parties; the safe default is one CASAFARI key per agent); record a real click-accept of the terms at sign-up.
1. Lystos adapter (`app/intake.py:from_lystos`) once their API/payload is known.
2. End-to-end Coexistence test (echoes) after Tech Provider approval.
3. Allowed hours from Google Calendar working hours.
4. Monthly billing summary per agent (€30 per booked meeting).
5. Booking summary WhatsApp to the agent (today they only get alerts when a lead needs them). Needs a Sparrow template.
6. Looped clips for each Meta screen in the onboarding chat (need real screen recordings).
7. (done) Google OAuth verification approved: the "unverified app" warning is gone.
8. Data retention: Google tokens are now deleted automatically when an agent revokes access (daily `google_check` job, `gcal.mark_revoked`) and by hand on request/closure within 30 days. Still manual: deleting an agent's data 12 months after they stop (the policy promises it). Do that cleanup before the first agents reach that date.
9. CASAFARI data retention: the daily `source_cleanup` job deletes CASAFARI leads past `facts._source.expires` (default 365 days, or `CASAFARI_CLOSED_ON` + 30) that never answered (an opted-out number survives only as a hash so it is never contacted again); leads that answered are kept but lose the listing URL/id. Check before the first expiry that this matches the privacy policy, and set `CASAFARI_CLOSED_ON` the day the CASAFARI account closes. Prospecting is not yet in the onboarding: set `settings["prospecting"]` by hand (location id from `scripts/casafari_yield.py`).
