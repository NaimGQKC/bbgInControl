# Starting prospecting for an agent (runbook, 4 Dec 2026)

What it does once on: every day at 09:00 (the agent's time) Sparrow reads **every private seller (FSBO) of the zones the agent chose** from CASAFARI, creates a lead for each one (no daily cap, never twice), and writes the first message from the agent's own number, **one every 90 seconds** inside 08:00-22:00. Cost: 10 CASAFARI tokens (0,40 €) per page of 25 listings, per zone; at most 100 tokens a day per agent (setting `PROSPECTING_DAILY_TOKEN_BUDGET`).

## What has to be true first (in this order)
1. **The agent is connected on OUR side.** `/admin/accounts/<id>` must say `meta: active`. If Meta shows her connected but we say `meta: no`: use the card "Conectar a mano" (needs the WhatsApp account id and the phone number id from Meta's WhatsApp Manager, and `WA_TOKEN` in Railway); if Meta refuses, she has to redo the connection.
2. **WhatsApp approves the templates** (hours to a day). The account turns `live` by itself.
3. **Railway variables** (only the founder changes them): `PROSPECTING_ENABLED=true`, `CASAFARI_MODE=live`, and `CASAFARI_API_KEY=<the real key>`. Nothing runs without all three.
4. **Zones and her acceptance**: `/admin/accounts/<id>/prospecting_setup` → city → Buscar → tick the right CASAFARI place for each zone → tick that she accepted the risks → "Guardar y encender". This sends her first message to Meta; prospecting starts when WhatsApp approves it.

## Watching it
- `/admin/prospecting`: on/off, last run (seen, new, searches), pause reason, message status.
- `/admin/accounts/<id>`, "Últimos eventos": `prospect_run` rows (counts only, no names or phones).
- It pauses itself (never resumes alone) if WhatsApp rates her number low, if more than 15 % of the last 50 owners opt out, or if CASAFARI has no tokens.

## Risks to keep in mind (founder decided: no daily cap)
- Writing to many strangers fast can lower the number's quality; WhatsApp then limits the agent's own number. The spacing and the auto-pause are the protection; watch the first days.
- Cold WhatsApp to private owners still has the open legal point (LSSI art. 21); lawyer review pending.
- CASAFARI terms: the data stays with Sparrow; agents only receive booked meetings.
