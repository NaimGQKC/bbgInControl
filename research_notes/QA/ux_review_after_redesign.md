# UX review after the onboarding redesign (fresh eyes, non-technical 55-year-old agent)

Reviewer: Claude (UX pass). Fake mode, nothing sent to anyone. Playwright: iPhone 13 (390x664), iPhone SE, desktop 1280x800.
Screenshots and logs: /tmp/claude-0/-home-user-bbgInControl/e8a652eb-ebd9-5b91-b658-8fc81518a408/scratchpad/uxreview/ (w1_*, w2_*, w3_*, w4en_*, w4fr_*, w5a/b/c_*, ab1..ab5_*, f1_*, kb_*).

IMPORTANT about what was reviewed: the working copy changed three times while I was reviewing.
- Commit 14fb6e9 (hash 143cc44): the "Prefiero seguir desde este móvil" gate NO LONGER EXISTS. On a phone the Meta step now shows "Conectar WhatsApp" (primary) + "Enviarme el enlace" (secondary). Walkthroughs 1 and 2 were adapted to that.
- Uncommitted FAQ chips ("?" dashed buttons under each question; hash 5180a4e) were added later; I re-ran the phone flow on that version. Items below say "(FAQ version)" where it matters.
- Real Meta popup, real LLM answers and real Google screens cannot run in fake mode. Help-chat answer length is judged from the prompt/backstop only (see P1-9).

---------------------------------------------------------------------------------------------------

## FULL FLOW (iPhone 13, Spanish, fake Google + fake "Conectar WhatsApp", no Stripe, no prospecting)

Bot words in parentheses. "Block" = bot bubble or card.

1. HERO "Hola, soy Lucía" (3) - header already says "LUCÍA 1/4 / ASISTENTE IA DE SPARROW"
2. BOT "Soy la IA de Sparrow. Escribo a tus propietarios por WhatsApp y agendo las valoraciones en tu calendario. Son unos 10 minutos." (22)
3. BOT "Primero, tu Google Calendar: ahí verás las citas." (8)  -> TAP 1 "Continuar con Google" (+ about 3 taps inside Google)
4. ME "✅ Calendario conectado"; BOT "Veo tu agenda perfectamente: estás libre el miércoles, 2 de diciembre, 11:00 o el jueves, 3 de diciembre, 10:00." (19)
5. BOT "¿En qué inmobiliaria trabajas?" (4) -> INPUT 1 (type + send). A pill "Example" (email-domain hint) appears with no explanation.
6. BOT "¿En qué zonas o barrios captas? Sepáralos con comas." (9) -> INPUT 2 (city pills, then barrio pills, then send)
7. BOT "¿Cuál es tu número de WhatsApp Business? Desde él escribiré a tus propietarios y a él te avisaré." (18) -> INPUT 3
8. BOT "Así vería Marta mi primer mensaje. Es una demostración: aún no he escrito a nadie." (15)
   + WhatsApp-style card with a 4-bubble fake chat (about 108 words) + green card "✅ Valoración agendada en tu Google Calendar: miércoles, 2 de diciembre, 11:00" (12)
9. BOT "Mira tu Google Calendar: he creado una cita de prueba de verdad." (12)
10. BOT "El primer mensaje es siempre este. El resto de la conversación lo adapto a ti." (15) -> TAP 2 "Me gusta, seguimos"
11. BOT "Escribiré desde tu número, solo a tus leads. Si escribes tú, me aparto; quien pida BAJA no recibe nada más." (20)
12. BOT "¿Usas WhatsApp Business (el icono con una B)? Tiene que serlo: con el WhatsApp normal, Meta lo bloquea." (18) -> TAP 3 "Uso WhatsApp Business" (also "Uso el WhatsApp normal", "No lo sé")
13. BOT "Paso final: conectar tu WhatsApp. Se abre una ventana de Meta: ten a mano tu móvil y una tarjeta." (19)
14. BOT (phones only) "Si Meta te pide escanear un código QR, hazlo desde un ordenador: te envío el enlace." (16)
15. BOT "Antes, haz una copia de seguridad de tus chats (WhatsApp → Ajustes → Chats → Copia de seguridad)." (18)
16. CARD 5-step list: Facebook→Continuar / Revisa tus datos→Siguiente / Elige «Ingresar un nuevo número de teléfono»… / Escanea el código QR… / Tarjeta→Finalizar (36)
17. BOT "Meta te pedirá un método de pago: son sus céntimos por mensaje (los pagas a Meta, no a nosotros). Sin él no puedo escribir a tus propietarios." (27)
18. CARD "Si Meta te pide algo, cópialo de aquí:" Nombre / Email / Móvil + 3 "Copiar" (12)
19. BUTTONS "Conectar WhatsApp" / "📩 Enviarme el enlace" / "Me ha salido otra cosa" (+5 dashed FAQ chips in the FAQ version) -> TAP 4 "Conectar WhatsApp" (then Meta's own window, about 8-10 more taps: login, Continuar, Siguiente, new number, number, QR, card, Finalizar)
20. ME "Conectando…"/spinner "Conectando tu WhatsApp… unos segundos."; then BOT "Paso final: conectar tu WhatsApp." (5) + ME "✅ WhatsApp conectado"
21. BOT "Por tu parte, ya está. WhatsApp tiene que aprobar mis mensajes: unas horas, a veces un día. Te escribo en cuanto esté lista." (23) + checklist card (21) + "Afinar cómo trabajo (opcional)"

Totals (happy path, Spanish, phone): 17 bot messages (16 on desktop), about 268 bot words, plus 3 cards (36 + 12 + 21 words) and the 108-word fake chat.
Taps and inputs inside Sparrow's chat: 4 button taps + 3 typed answers (3 sends) = 10 actions (about 13 if you tap city/barrio pills). With Google (about 3) and Meta (about 9) the person does about 22 interactions.
Longest run of bot blocks before any button/input: the Meta step = 7 blocks (13, 14, 15, 16, 17, 18) before "Conectar WhatsApp" = about 3.2 phone screens (page height 2110px at 664px viewport). The demo is the second worst: 5 blocks.
Messages over 25 words: 17 (27), the checklist (36), "Ya casi…" payment (31, only if Stripe is on), the fake chat (108). The previous version's problem (too long answers to questions) is largely fixed by the FAQ chips (every canned answer is 17-27 words).

---------------------------------------------------------------------------------------------------

## P0 - would make a customer give up or fail

### P0-1  Meta step on a phone: the chat does not tell you WHICH device to use; it contradicts itself
Screen: step 13-19 (phone).
Saw: "Se abre una ventana de Meta: ten a mano tu móvil" (I am on my mobile) -> "Si Meta te pide escanear un código QR, hazlo desde un ordenador: te envío el enlace" -> list item 4 "Escanea el código QR con WhatsApp Business" -> big primary button "Conectar WhatsApp" -> small button "Enviarme el enlace".
Why it confuses: the primary button says "go on, on this phone", but one line says the QR step can't be done on this phone. The person does not know if they will hit a dead end halfway (Facebook login done, then stuck), what happens to the half-finished Meta session, or if "el enlace" continues where they left. "ten a mano tu móvil" is meaningless when the phone is in your hand. This is the stage the real agent called "easy but ended up confusing".
Fix: make the fork explicit, before any instructions, with consequences in one line each:
  BOT: "Meta te va a enseñar un código QR y hay que escanearlo con el móvil. Por eso lo más fácil es hacerlo desde un ordenador."
  Buttons (phone): "📩 Seguir en el ordenador" (primary, sends/copies the link) / "Prefiero hacerlo aquí, desde el móvil" (secondary).
  On desktop skip the fork. Replace "ten a mano tu móvil" by "ten el móvil a mano (para escanear)" on desktop and delete it on phone.
  If the QR really can work on the same phone, say so in one sentence instead; either way one clear instruction, not two. NEEDS a real-device test with Meta's real flow (fake mode can't prove it).

### P0-2  Meta step is a wall of text with the button at the bottom
Saw: 6 blocks, about 140 words + a 5-step list, then the card with copy chips, then the buttons (3.2 screens on iPhone). The primary button is below the third screen; the FAQ version adds 5 more dashed chips below it (screenshot f1_meta_ready.png: 3 big buttons + 5 chips = 8 choices).
Why: a 55-year-old stops reading; the part that matters (what to tap in Meta) is mixed with background (backup, payment, copy chips).
Fix: split into two taps.
  Screen A (2 short lines + 1 button): "Ahora conectamos tu WhatsApp con Meta (la empresa de Facebook y WhatsApp). Son 5 pasos y unos 3 minutos." / "Antes, haz una copia de seguridad de tus chats." Button: "Ya la he hecho, abrir Meta".
  Screen B (only after the tap, while Meta is open or when they come back): the 5-step list, shortened to 4 lines, and the pay-card line moved INTO step 5: "5. Tarjeta (la cobra Meta, céntimos por mensaje) → Finalizar".
  Move the copy chips behind a link "¿Meta me pide mis datos? Cópialos aquí" (collapsed).

### P0-3  Two input areas at the same time (the exact complaint "chat confused with the input area")
Saw, reproduced 3 ways:
 (a) Tap "Hablar con una persona" while a typed question is showing: the "Pedir llamada" form (2 text boxes + 2 buttons) opens INSIDE the chat, while the composer dock at the bottom still shows "Tus zonas / Delicias, Actur, Centro" (w5a_7_call_form.png). Two text boxes, two send paths, same screen.
 (b) Tap "Mis datos" while the zones question is open: the card says "Toca Cambiar en lo que quieras, o dímelo aquí abajo" but the composer at the bottom still belongs to the zones question (ab3_03_mis_datos_mid_question.png). Typing there answers zones, not "dímelo". After "Seguir donde estaba" the half-typed zones text is lost (draft not kept).
 (c) "Preguntar algo" leaves the original question and its pill ("Example" / city pills) visible right above the help composer.
Why: the redesign promise was "one input area"; these three paths break it.
Fix: when any helper opens (person form, Mis datos, Preguntar algo) hide the dock composer and the pending pills (setExpect(null) but remember it) and restore it, with its draft, on close. Change the Mis datos text to "Esto es lo que tengo. Toca Cambiar en lo que quieras." (no "dímelo aquí abajo", there is no box).

---------------------------------------------------------------------------------------------------

## P1 - confusing

### P1-1  After a help answer, the person is lost: the question/CTA is far above
Saw: "Preguntar algo" at the Meta step -> answer -> "Volver": the composer closes and the screen shows the Q&A; "Conectar WhatsApp" is several screens up (w5c_4_after_volver.png). Same at the wa_check buttons.
Fix: on Volver (and after a FAQ answer), re-post the last question and its buttons at the bottom: BOT "Seguimos. ¿Conectamos tu WhatsApp?" + the same buttons.

### P1-2  Too many ways to ask for help (10 choices at the Meta step)
At the Meta step (FAQ version): header "Hablar con una persona", "Preguntar algo", "Mis datos", then "Me ha salido otra cosa", 4 FAQ chips, "Otra duda". "Otra duda" and "Me ha salido otra cosa" and "Preguntar algo" open the same box (helpChat).
Fix: keep 3 things: the FAQ chips (they are good: instant, 17-27 words), ONE "Otra duda" (delete "Me ha salido otra cosa" and, on screens where chips exist, the header "Preguntar algo"), and "Hablar con una persona". Show max 3 chips per step (the Meta one has 4 + "Otra duda").

### P1-3  Header eats the screen; hero cut off; breaks in French
Saw: fixed header = 129px (ES), 149px (FR), 169px (FR on iPhone SE) of a 548-664px viewport; the subtitle "ASISTENTE IA DE SPARROW" wraps to 3 lines in a monospace font; the orb/"Hola, soy Lucía" is half hidden under it on the first screen (msgs padding is a fixed 112px; first_se.png: the heading is fully hidden in FR/SE). In FR "Mes données"/"Poser une question" wrap into circles.
Simulated on-screen keyboard (viewport 340px, kb_kb_agency.png): header 129 + composer 104 leaves about 107px; the question "¿En qué inmobiliaria trabajas?" is hidden behind the composer while typing. LIKELY P0 on a real iPhone: please verify on a real device.
Fix: one-line header on phones: "Lucía · IA de Sparrow   1/4" and a single "Ayuda ▾" menu (Hablar con una persona / Mis datos / Preguntar algo); move ES|EN|FR into that menu. Compute .msgs padding-top from the real header height. While the composer is focused, collapse the header (or make it non-fixed).

### P1-4  "Enviarme el enlace" does not send anything, and its result looks like an error
Saw (headless, no navigator.share): it copies the URL and shows "Enlace copiado. Pégalo en el ordenador (por ejemplo, envíatelo por email o WhatsApp)." in RED error styling inside the dock, away from the button (w2_after_sendlink.png). If the clipboard is refused, the raw URL appears in red, not selectable (w2b_noclip.png). On a real iPhone navigator.share opens the share sheet, which is fine.
Why: button says "Enviarme", gets "copiado"; red = error; "pégalo" is a task for someone who doesn't know where to paste.
Fix: rename "📩 Seguir en el ordenador"; show success as a normal bot bubble: "Enlace copiado. Ábrelo en tu ordenador y sigues justo donde lo dejaste." Fallback button "✉️ Enviármelo por email" = mailto: to the email we already got from Google, with the link in the body (1 tap, no clipboard).

### P1-5  Phone number is asked before we know they use WhatsApp Business
Saw: step 7 "¿Cuál es tu número de WhatsApp Business?" (assumes yes) and then step 12 "¿Usas WhatsApp Business?" (can say no). A person with normal WhatsApp already answered a Business question. FAQ chip "No tengo WhatsApp Business" patches it.
Fix: ask "¿Usas WhatsApp Business (el icono con una B)?" first (steps 11-12), then the number: "¿Cuál es el número de ese WhatsApp?". Or change step 7 to "¿Cuál es tu móvil de WhatsApp?".

### P1-6  Jargon never explained
"leads" (step 11: "solo a tus leads"), "Meta" (never defined; the person sees Facebook), "código QR", "método de pago" (is it Sparrow's?), "WhatsApp Business (el icono con una B)" OK, "Dispositivos vinculados" (WhatsApp's own wording, OK).
Fix: step 11 -> "Escribiré desde tu número, solo a los propietarios que te llegan como contacto nuevo. Si escribes tú, me aparto." Say once: "Meta (la empresa dueña de Facebook y WhatsApp)". "BAJA" vs the demo message that says "respóndeme STOP": the explanation says BAJA, the example the agent just saw says STOP. Use the same word.

### P1-7  Continue-on-computer re-asks things at early steps
Opened the same link in a second browser (empty localStorage) when the first browser was past the phone question: B shows "Ya me has contado… ¿Sí, todo bien?" (tap), then "Te escribiré desde el +34…, ¿es tu móvil?" (tap), then the demo again + "Me gusta, seguimos" (tap), then the WhatsApp Business question again (ab4/ab5 logs). At the Meta step (the real hand-over case) B is fine: those answers are shown as already given and nothing is repeated or skipped (w2b_second_ctx_meta). Reload at 5 points in the same browser: nothing repeated or skipped. Back/forward: fine.
Fix: derive "already confirmed" from server state (step/answers), not only localStorage: if step is past questions/wa_check, show those as answered lines without buttons.

### P1-8  Demo/preview promises
"Mira tu Google Calendar: he creado una cita de prueba de verdad" - the event is deleted the moment they tap "Me gusta, seguimos" and nobody says so (the person may open Calendar later and find nothing). After a reload the same message becomes "Así de simple…" (no real event wording).
Fix: "Mira tu Google Calendar: he creado una cita de prueba. La borro cuando sigas." 

### P1-9  Help answers: length safety net is still 2x the stated target
helpchat.py asks for about 30 words but the backstop `MAX_WORDS = 60`. Real LLM replies were not testable (fake mode returns a fixed 23-word line, which also mentions Meta whatever you ask, fake-only). Fix: set MAX_WORDS = 40 and keep "reply first". The canned FAQ answers (17-27 words) are the right size.

### P1-10  Payment (only if Stripe link is set)
"Ya casi. La puesta en marcha cuesta 90 € una sola vez…" (31 words) comes right before the Meta step that says "Meta te pedirá un método de pago… (los pagas a Meta, no a nosotros)": two payments, two cards, one sentence apart. Also the FAQ/help prompt says "sin cuota de alta ni cuota mensual", which contradicts the 90 € setup fee when it is on. Fix before turning Stripe on: "Pago 1 de 2 (a Sparrow)" / "Pago 2 de 2 (a Meta, céntimos por mensaje)" and make the FAQ price answer read the fee from settings.

---------------------------------------------------------------------------------------------------

## P2 - polish

1. Tap targets under 44px: "Copiar" 29px, "Cambiar" (Mis datos) 27px, header buttons and ES/EN/FR 42px, FAQ chips 40px, "Volver" 40px, main buttons 42-44px, send 42px. Raise to 44px.
2. "Example" suggestion pill (agency from the email domain) has no label. Show "¿«Example»?" or hide unless the domain is not generic and looks like a name.
3. Silent truncation: agency is cut at 120 characters and zones at 500 without a word (ab2: 700-char zones end at "Barrio50,"; the bubble then shows the cut text). Show a counter near the limit or reject with a message.
4. Whitespace-only/empty send does nothing (no feedback). Fine, but the send button could be disabled while empty.
5. English UI: placeholders are Spanish ("RE/MAX Confort", "Delicias, Actur, Centro", "600 000 000") and the owners' language defaults to English (the website may mean Spanish owners). Check the default.
6. Phone chip in the Meta copy card shows raw "623485133" while the rest shows "+34 623 485 133".
7. Highlight (**bold**) has visible gaps between words ("método de pago" underline broken) because each word is its own span.
8. When the zones composer grows (3-4 barrios) it overlaps the last pill row (ab2_02, ab3_02): scroll keeps working but pills hide behind the dock.
9. Progress "4/4" starts at the WhatsApp Business question and stays through the Meta step, "Paso final" and the final wait: it never reaches a clearly different end (header shows "listo" only when live). Fine but "Paso final" appears at step 13 and again as history at step 20.
10. Desktop with split-view: top bar's orange progress line runs to the full width while the content is shifted (w3_meta_ready.png). Cosmetic.
11. "Veo tu agenda perfectamente: estás libre el miércoles, 2 de diciembre, 11:00 o…" uses full dates twice; "el miércoles a las 11:00 o el jueves a las 10:00" is shorter.
12. i18n has a dead key "Prefiero seguir desde este móvil" (the gate was removed).

---------------------------------------------------------------------------------------------------

## What now works well (keep)
- One conversation, one obvious place to type; the composer only appears when a typed answer is expected (label "Tu inmobiliaria / Tus zonas / Tu móvil" is clear) and inputs rendered at 16-17px (no iOS zoom).
- Google gives name + email, so no name question; calendar proof ("Veo tu agenda…") builds trust.
- Reload at agency/zones/phone/demo/wa_check/Meta/final: no duplicate, no skip; triple-tap on "Conectar WhatsApp" connected once; abusive text (emoji, 300-char agency, 700-char zones, "abc", "12", emoji phone) never broke layout, no horizontal scroll (scrollWidth = 390 everywhere), the phone error is readable above the dock, no JS errors.
- FAQ chips under each step: instant, short, no AI wait (FAQ version).
- ES/EN/FR all translated (the new QR line too once the server is restarted); French has city/arrondissement pills.
- "Conectando tu WhatsApp… unos segundos." spinner and a "Reintentar" path on failure work (simulated failed /meta).

---------------------------------------------------------------------------------------------------

## 12-line summary
1. Happy path (ES, iPhone, fake): 17 bot messages, about 268 bot words, 4 button taps + 3 typed answers inside the chat (about 22 interactions with Google and Meta).
2. P0-1: Meta step on a phone says "ten a mano tu móvil", "escanea el QR", "si te pide QR hazlo desde un ordenador" and offers "Conectar WhatsApp" as primary: no clear which-device decision. Make an explicit fork first.
3. P0-2: Meta step = 6 blocks + 5-step list + copy card, CTA only after 3.2 screens (8 choices with FAQ chips). Split in two taps; move card/payment info into the checklist.
4. P0-3: two input areas at once: "Hablar con una persona" form + the pending composer; "Mis datos" says "dímelo aquí abajo" with a composer that answers the old question and loses the draft.
5. P1: after "Preguntar algo"/FAQ the question and CTA are far up and not repeated; there are about 10 help/choice entry points at the Meta step.
6. P1: fixed header takes 129-169px (30% of the phone), hides the hero (worse in FR/SE) and leaves about 107px for chat when the keyboard is open (verify on a real iPhone).
7. P1: "Enviarme el enlace" only copies; success is styled as a red error; raw URL fallback. Use mailto to their Google email + neutral wording.
8. P1: phone number asked as "WhatsApp Business" before asking if they use Business; "leads", "Meta", "QR" unexplained; STOP vs BAJA inconsistent.
9. P1: a second browser re-asks 3 confirmations at early steps (fine at the Meta step, the real hand-over). Derive "confirmed" from server state.
10. P1: test-calendar event is deleted on "Me gusta, seguimos" without saying so; help-reply backstop 60 words (target 30); payment copy collides with Meta's card if Stripe is turned on.
11. Solid: reload/back/double-tap/abuse inputs never broke anything, no horizontal scroll, no JS errors, EN/FR complete, FAQ chips are the right length.
12. Not testable here: the real Meta popup (QR on the same phone), real LLM replies, real Google screens, and the real on-screen keyboard: test those on a real iPhone before the next agent.
