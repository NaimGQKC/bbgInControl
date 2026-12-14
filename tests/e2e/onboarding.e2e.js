// End-to-end cases for the onboarding chat, run in a real browser (Playwright). Driven by tests/test_e2e_onboarding.py.
// Usage: node onboarding.e2e.js '<json config>'   -> prints one line per case: RESULT {"name":..,"ok":..,"detail":..}
const { chromium, devices } = require('playwright');
const cfg = JSON.parse(process.argv[2]);
const results = [];
const rec = (name, ok, detail = '') => { results.push({ name, ok: !!ok, detail: String(detail).slice(0, 400) }); console.log('RESULT ' + JSON.stringify(results[results.length - 1])); };
const UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36';
const errors = [];

async function open(browser, kind, url, opts = {}) {
  const base = kind === 'phone' ? { ...devices['iPhone 13'], deviceScaleFactor: 1 } : { viewport: { width: opts.width || 1280, height: 900 }, userAgent: UA };
  const ctx = await browser.newContext({ ...base, locale: opts.locale || 'es-ES' });
  const p = await ctx.newPage();
  p.on('pageerror', (e) => errors.push(`${opts.tag || kind}: ${e.message}`));
  await p.goto(url);
  return p;
}
const compVisible = (p) => p.$eval('#comp', (e) => !e.hidden);
const texts = (p, sel) => p.$$eval(sel, (els) => els.map((e) => e.textContent.trim()));
const btn = (p, text, scope = '.opts') => p.locator(`${scope} .btn`, { hasText: text }).first();
async function answer(p, text) {
  await p.waitForTimeout(700);
  await p.waitForFunction(() => !document.getElementById('comp').hidden, null, { timeout: 20000 });
  await p.fill('#ci', text); await p.click('#send');
}
async function waitBtn(p, text, ms = 20000) { await p.locator('.opts .btn', { hasText: text }).first().waitFor({ timeout: ms }); }
const pageText = (p) => p.evaluate(() => document.body.innerText);

async function runToWaCheck(p, agency = 'RE/MAX Confort', zones = 'Delicias') {
  await answer(p, agency); await answer(p, zones);  // the fake Google account already gives a name
  await waitBtn(p, 'Dejarlo así'); await btn(p, 'Dejarlo así').click();
  await waitBtn(p, 'Uso WhatsApp Business');
}

(async () => {
  const browser = await chromium.launch();

  // ---------------------------------------------------------------- desktop, the whole path up to the Meta step
  try {
    const p = await open(browser, 'desktop', cfg.base + '/o/' + cfg.tokens.flow, { tag: 'flow' });
    await p.waitForTimeout(6000);
    const bold = await p.$$eval('.b.bot .hl', (els) => els.map((e) => [getComputedStyle(e).opacity, e.textContent.trim()]));
    rec('bold words are visible', bold.every(([o, t]) => o === '1' && t.length > 0), JSON.stringify(bold));
    const hdr = await p.evaluate(() => ({ orbs: document.querySelectorAll('.orb,.avatar').length, help: !!document.getElementById('helpbtn').offsetParent, top: Math.round(document.querySelector('.top').getBoundingClientRect().height) }));
    rec('no orb, no header help button, compact header', hdr.orbs === 0 && !hdr.help && hdr.top < 80, JSON.stringify(hdr));
    const aw = await p.evaluate(() => ({ glow: document.getElementById('actions').classList.contains('await'), label: document.getElementById('lbltxt').textContent }));
    rec('typing box glows and says what to write', aw.glow && /Escribe aquí/.test(aw.label), JSON.stringify(aw));

    await p.waitForTimeout(1500);
    await btn(p, '¿Y si trabajo por mi cuenta?', '.opts.help').click(); await p.waitForTimeout(600);
    rec('help chip answers at once', /Independiente/.test((await texts(p, '.b.bot')).slice(-1)[0]));
    await answer(p, 'Independiente');

    await p.waitForSelector('.opts.help .btn', { timeout: 20000 }); await p.waitForTimeout(1500);
    await btn(p, '¿Puedo cambiarlas luego?', '.opts.help').click(); await p.waitForTimeout(400);
    rec('help answer highlights "Mis datos"', await p.$eval('#mydata', (e) => e.classList.contains('nudgehl')));
    await btn(p, 'Zaragoza', '.opts.main').click(); await p.waitForTimeout(500);
    const hoods = await texts(p, '.opts.main .btn');
    rec('Zaragoza shows 12 areas + back + other', hoods.length === 14 && hoods.includes('Delicias') && hoods.some((x) => x.startsWith('+ Otra zona')), JSON.stringify(hoods));
    await btn(p, 'Delicias', '.opts.main').click();
    const on1 = await p.evaluate(() => [document.getElementById('ci').value, [...document.querySelectorAll('.opts.main .btn.on')].map((b) => b.textContent.trim())]);
    await btn(p, '✓ Delicias', '.opts.main').click();
    const off = await p.evaluate(() => document.getElementById('ci').value);
    rec('area pill toggles on and off', on1[0] === 'Delicias' && on1[1][0] === '✓ Delicias' && off === '', JSON.stringify([on1, off]));
    await btn(p, 'Delicias', '.opts.main').click();
    await btn(p, '+ Otra zona', '.opts.main').click();
    rec('"Otra zona" puts the cursor in the typing box', await p.evaluate(() => document.activeElement && document.activeElement.id === 'ci'));
    // junk zones are not saved without a second look; a real one passes
    const boxH = await p.$eval('#ci', (e) => e.getBoundingClientRect().height);
    rec('typing box opens at a normal height (not squashed)', boxH >= 40 && boxH <= 80, String(boxH));
    await p.fill('#ci', 'Delicias, asdfgh'); await p.click('#send');
    await waitBtn(p, 'Corregir');
    const doubt = (await texts(p, '.b.bot')).slice(-1)[0];
    rec('junk zone: "No encuentro «asdfgh»" with Corregir / Sí, está bien', /No encuentro/.test(doubt) && /asdfgh/.test(doubt) && (await texts(p, '.opts .btn')).includes('Sí, está bien'), doubt);
    rec('junk zone is not saved', !(await p.evaluate(async (t) => (await (await fetch(`/api/o/${t}`)).json()).answers.zones || '', cfg.tokens.flow)).includes('asdfgh'));
    await btn(p, 'Corregir').click(); await p.waitForSelector('#ci:visible');
    rec('Corregir keeps the good zones and drops only the unknown one', await p.$eval('#ci', (e) => e.value.startsWith('Delicias') && !e.value.includes('asdfgh')));
    await p.fill('#ci', 'Delicias, Picarral'); await p.click('#send');

    await waitBtn(p, 'Dejarlo así');
    const card = await p.$eval('.wa2', (e) => e.innerText);
    rec('independent agent: no "Independiente" next to the name, "agente inmobiliario" in the message', /Laura/.test(card) && !/Independiente/i.test(card) && /agente inmobiliario/.test(card), card.replace(/\n/g, ' ').slice(0, 200));
    rec('offer to change the text, with the cost', (await texts(p, '.opts .btn')).includes('Cambiar el texto') && /aprobarlo/.test((await texts(p, '.b.bot')).slice(-1)[0]));
    await btn(p, 'Cambiar el texto').click(); await p.waitForSelector('textarea.ed');
    await p.fill('textarea.ed', 'corto'); await p.waitForTimeout(900);
    rec('invalid text cannot be saved', await p.$eval('.use', (e) => e.disabled) && (await p.$$eval('.probs li', (l) => l.length)) > 0);
    const chips = await texts(p, '.fchips .btn');
    rec('editor shows readable fields, no curly brackets', chips.includes('[nombre del propietario]') && chips.includes('[zona]') && chips.every((c) => !/[{}]/.test(c)) && !/[{}]/.test(await p.$eval('textarea.ed', (e) => e.value)), JSON.stringify(chips));
    await p.fill('textarea.ed', 'Hola [nombre del propietario], soy el asistente de [tu nombre]. Vi que quieres vender en [zona] y te preparo una valoración. ¿Seguimos?'); await p.waitForTimeout(900);
    const prevName = await p.$eval('.pedit .prev', (e) => e.innerText);
    rec('preview fills the fields with the agent\'s own data (no {…} left)', !/[{}\[\]]/.test(prevName.split('Soy IA')[0]) && /Laura/.test(prevName), prevName.replace(/\n/g, ' ').slice(0, 200));
    const prev = await p.$eval('.pedit .prev', (e) => e.innerText);
    rec('preview shows the closing line (AI + STOP)', /Soy IA/.test(prev) && /STOP/.test(prev), prev.replace(/\n/g, ' ').slice(0, 160));
    await p.click('.use'); await waitBtn(p, 'Uso WhatsApp Business');
    rec('saved message says it was saved', /Mensaje guardado/.test((await texts(p, '.b.bot')).slice(-3).join(' ')));
    const fm = await p.evaluate(async (t) => (await (await fetch(`/api/o/${t}`)).json()).first_msg, cfg.tokens.flow);
    rec('custom first message saved as pending', fm.custom === true && fm.status === 'pending', JSON.stringify(fm));
    const big = await p.$$eval('.opts.main.choices .btn', (els) => els.map((e) => Math.round(e.getBoundingClientRect().height)));
    rec('answer buttons are big and stacked', big.length === 3 && big.every((h) => h >= 50), JSON.stringify(big));

    await btn(p, 'Uso WhatsApp Business').click(); await p.waitForSelector('.coach ol li', { timeout: 20000 }); await p.waitForTimeout(3500);
    const lis = await texts(p, '.coach ol li'); const body = await pageText(p);
    rec('Meta steps: 8, the first one is the button, "No compartir" before the card', lis.length === 8 && /Conectar WhatsApp/.test(lis[0]) && /porfolio/.test(lis[3]) && /No compartir/.test(lis[6]) && /tarjeta de débito o crédito/.test(lis[7]), JSON.stringify(lis).slice(0, 300));
    rec('before Meta: tells them to ask in this chat if they get lost', /pregúntame aquí con «Preguntar algo»/.test(body) && /sé cómo funciona/.test(body));
    rec('no copy-helper box, no "cópialo de aquí"', (await p.$$eval('.chip', (e) => e.length)) === 0 && !/cópialo de aquí/i.test(body));
    const bold2 = await p.$$eval('.b.bot .hl', (els) => els.map((e) => getComputedStyle(e).opacity));
    rec('bold words visible at the Meta step ("copia de seguridad")', bold2.length > 0 && bold2.every((o) => o === '1') && /copia de seguridad/.test(body));
    rec('Meta button + the three help chips', (await texts(p, '.opts .btn')).includes('Conectar WhatsApp') && ['¿Cómo escaneo el QR?', '¿Tengo que compartir mis chats?', 'No tengo Facebook'].every((x) => body.includes(x)));
    await btn(p, '¿Cómo escaneo el QR?', '.opts.help').click(); await p.waitForTimeout(600);
    rec('QR chip draws the 4 steps (the last one: do not share the history)', (await p.$$eval('.qrg .gmock', (e) => e.length)) === 4 && /No compartir/.test(await p.$eval('.qrg', (e) => e.innerText)));

    await p.evaluate(() => askLost(gen, 'p1')); await p.waitForTimeout(1200);
    rec('proactive "are you lost?" appears', (await texts(p, '.opts .btn')).includes('Estoy perdido, ayúdame'));
    await btn(p, 'Estoy perdido').click(); await p.waitForTimeout(600);
    const menu = await texts(p, '.opts.main .btn');
    rec('lost menu: 6 screens + other', menu.length === 7 && menu.includes('Me pide un porfolio empresarial') && menu.includes('Me pregunta por el historial de chats'), JSON.stringify(menu));
    await btn(p, 'Me pide un porfolio empresarial', '.opts.main').click(); await p.waitForTimeout(600);
    const after = await texts(p, '.b.bot');
    rec('lost menu answers, comes back, does not repeat its intro', after.some((x) => /porfolio/.test(x) && /Siguiente/.test(x)) && after.filter((x) => /Tranquilo/.test(x)).length === 1 && after.slice(-1)[0] === '¿Algo más que te pida Meta?' && (await texts(p, '.opts.main .btn')).length === 7);

    await p.click('#askbtn'); await p.waitForTimeout(500);
    rec('help mode: the way to a person sits next to "Volver"', await p.$eval('#lblhuman', (e) => !e.hidden && /persona/.test(e.textContent)));
    await p.click('#lblhuman'); await p.waitForTimeout(600);
    rec('talking to a person leaves ONE input area (no typing box)', !(await compVisible(p)) && /Que me llamen/.test((await texts(p, '.opts .btn')).join('|')));
    await p.click('#mydata'); await p.waitForTimeout(700);
    const rows = await texts(p, '.row-edit');
    rec('"Mis datos" lists the first message and the independent choice', rows.some((r) => /Primer mensaje.*Tu texto \(pendiente\)/.test(r)) && rows.some((r) => /Inmobiliaria.*Independiente/.test(r)), JSON.stringify(rows).slice(0, 300));
    await p.evaluate(() => offerPicker()); await p.waitForTimeout(500);
    rec('offers picker: two choices and Guardar', (await texts(p, '.opts .btn')).join('|').includes('Certificado energético gratis') && (await texts(p, '.opts .btn')).includes('Guardar'));
    await btn(p, 'Certificado energético gratis', '.opts.main').click(); await p.waitForTimeout(300);
    rec('offers picker: a tick shows', (await texts(p, '.opts .btn')).includes('✓ Certificado energético gratis'));
    await btn(p, 'Guardar', '.opts.main').click(); await p.waitForTimeout(900);
    const saved = await p.evaluate(async (t) => (await (await fetch(`/api/o/${t}`)).json()).offers, cfg.tokens.flow);
    rec('offers picker: saved on the account', JSON.stringify(saved) === '["cert"]', JSON.stringify(saved));
    await p.context().close();
  } catch (e) { rec('desktop flow', false, e.stack || e.message); }

  // ---------------------------------------------------------------- the home page and the phone
  try {
    const p = await open(browser, 'phone', cfg.base + '/', { tag: 'phone-home' });
    await p.waitForTimeout(5500);
    rec('home page is the chat (redirected)', /\/o\/[\w-]+/.test(p.url()));
    const b = await texts(p, '.opts .btn'), hero = await pageText(p);
    rec('phone: no "use a computer" gate, straight to Google', b.some((x) => /Continuar con Google/.test(x)) && !b.includes('Seguir en el móvil') && !/ordenador/.test(hero), JSON.stringify(b));
    const hdr = await p.evaluate(() => ({ sw: document.documentElement.scrollWidth, w: window.innerWidth, top: Math.round(document.querySelector('.top').getBoundingClientRect().height) }));
    rec('phone: no sideways scroll, header ≤ 100px', hdr.sw <= hdr.w && hdr.top <= 100, JSON.stringify(hdr));
    await p.context().close();
  } catch (e) { rec('phone home', false, e.stack || e.message); }

  try {
    const p = await open(browser, 'phone', cfg.base + '/o/' + cfg.tokens.phone_meta, { tag: 'phone-meta' });
    await runToWaCheck(p);
    await btn(p, 'Uso WhatsApp Business').click(); await p.waitForTimeout(8000);
    const b = await texts(p, '.opts .btn'), lis = await texts(p, '.coach ol li');
    rec('phone at the Meta step: connect button, computer only as an option', b.includes('Conectar WhatsApp') && b.includes('Prefiero un ordenador: enviarme el enlace') && !b.includes('Ya estoy en un ordenador'), JSON.stringify(b));
    rec('phone steps: access code, copy, Connect, No compartir, paste (no QR)', lis.length === 6 && /código de acceso/.test(lis[1]) && /Copiar/.test(lis[1]) && /Connect/.test(lis[2]) && /No compartir/.test(lis[3]) && /pégalo/.test(lis[4]) && !/QR/.test(lis.join(' ')), JSON.stringify(lis).slice(0, 300));
    rec('phone: drawing of the access-code screen', (await p.$$eval('.codeg .gmock', (e) => e.length)) === 2 && /devjnvhd/.test(await p.$eval('.codeg', (e) => e.innerText)));
    await p.evaluate(() => askLost(gen, 'p1')); await p.waitForTimeout(800); await btn(p, 'Estoy perdido').click(); await p.waitForTimeout(500);
    const menu = await texts(p, '.opts.main .btn');
    rec('phone lost menu offers the access code, not the QR', menu.includes('Me enseña un código de acceso') && !menu.includes('Me pide escanear un código QR'), JSON.stringify(menu));
    await p.context().close();
  } catch (e) { rec('phone meta', false, e.stack || e.message); }

  // ---------------------------------------------------------------- pasting screenshots, one input area
  try {
    const p = await open(browser, 'desktop', cfg.base + '/o/' + cfg.tokens.paste, { tag: 'paste' });
    await p.waitForTimeout(5000);
    const noImage = await p.evaluate(() => { const dt = new DataTransfer(); dt.setData('text/plain', 'hola'); const e = new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true }); document.dispatchEvent(e); return e.defaultPrevented; });
    rec('pasting text is left alone', noImage === false && (await p.$eval('.shotprev', (e) => e.hidden)));
    await p.evaluate(async () => {
      const c = document.createElement('canvas'); c.width = 120; c.height = 80; c.getContext('2d').fillRect(0, 0, 120, 80);
      const blob = await new Promise((r) => c.toBlob(r, 'image/png')); const dt = new DataTransfer(); dt.items.add(new File([blob], 's.png', { type: 'image/png' }));
      document.dispatchEvent(new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true }));
    });
    await p.waitForTimeout(1200);
    const s = await p.evaluate(() => ({ vis: !document.querySelector('.shotprev').hidden, label: document.getElementById('lbltxt').textContent, img: !!document.querySelector('.shotprev img').src }));
    rec('pasted screenshot shows a thumbnail and opens the question box', s.vis && s.img && /Escribe tu duda/.test(s.label), JSON.stringify(s));
    await p.click('.shotprev button'); await p.waitForTimeout(300);
    rec('"Quitar" removes the screenshot', await p.$eval('.shotprev', (e) => e.hidden));
    await p.click('#lblbtn'); await p.waitForTimeout(500);
    rec('"Volver" returns to the pending question', /Escribe aquí/.test(await p.$eval('#lbltxt', (e) => e.textContent)) && (await compVisible(p)));
    await p.evaluate(() => document.getElementById('helpbtn').click()); await p.waitForTimeout(600);
    rec('opening "talk to a person" hides the typing box', !(await compVisible(p)));
    await btn(p, 'Seguir aquí').click(); await p.waitForTimeout(5000);
    rec('"Seguir aquí" brings the question back', await compVisible(p));
    await p.context().close();
  } catch (e) { rec('paste/help', false, e.stack || e.message); }

  // ---------------------------------------------------------------- other languages
  for (const [lang, hero, bad] of [['en', /about 10 minutes/, /Paso final|Escribe aquí/], ['fr', /environ 10 minutes/, /Paso final|Escribe aquí/]]) {
    try {
      const p = await open(browser, 'desktop', cfg.base + '/o/' + cfg.tokens['lang_' + lang] + '?lang=' + lang, { locale: lang, tag: 'lang-' + lang });
      await p.waitForTimeout(5500);
      const t = await pageText(p);
      rec(`${lang}: screen is translated and bold words are visible`, hero.test(t) && !bad.test(t) && (await p.$$eval('.b.bot .hl', (e) => e.every((x) => getComputedStyle(x).opacity === '1'))), t.slice(0, 160).replace(/\n/g, ' '));
      await p.context().close();
    } catch (e) { rec('lang ' + lang, false, e.stack || e.message); }
  }

  // ---------------------------------------------------------------- Meta's window, with Facebook's SDK replaced by a stub
  if (cfg.live) {
    const stub = "window.FB={init(){},login(cb,o){window.__fb=(window.__fb||0)+1;window.__cb=cb;window.__opts=o;}};if(window.fbAsyncInit)window.fbAsyncInit();";
    const fbEvent = (ev, data) => `window.dispatchEvent(new MessageEvent('message',{origin:'https://www.facebook.com',data:JSON.stringify({type:'WA_EMBEDDED_SIGNUP',event:${JSON.stringify(ev)},data:${JSON.stringify(data)}})}))`;
    const crumbs = [];
    async function liveMeta(token, tag) {
      const p = await open(browser, 'desktop', cfg.live + '/o/' + token, { width: 1500, tag });
      await p.route('**/connect.facebook.net/**', (r) => r.fulfill({ contentType: 'application/javascript', body: stub }));
      await p.route('**/api/o/*/meta_event', (r) => r.fulfill({ json: { ok: true } }));
      p.on('request', (r) => { if (/client_event/.test(r.url())) { try { crumbs.push(JSON.parse(r.postData()).name + ':' + JSON.stringify(JSON.parse(r.postData()).data)); } catch (e) {} } });
      await p.reload(); await runToWaCheck(p);
      await btn(p, 'Uso WhatsApp Business').click(); await waitBtn(p, 'Conectar WhatsApp'); await p.waitForTimeout(3500);
      return p;
    }
    try {
      const p = await liveMeta(cfg.tokens.live1, 'live-nocode');
      await btn(p, 'Conectar WhatsApp').click(); await p.waitForTimeout(500);
      const sp = await p.evaluate(() => ({ split: document.body.classList.contains('split'), side: getComputedStyle(document.documentElement).getPropertyValue('--side').trim(), cfg: window.__opts && window.__opts.config_id, calls: window.__fb }));
      rec('Meta opens: chat takes the left half, SDK called once', sp.split && sp.side === '750px' && sp.calls === 1, JSON.stringify(sp));
      await p.evaluate(() => window.__cb({}));  // Meta's callback fires with no code (e.g. it swapped windows while creating an account)
      await p.waitForTimeout(600);
      const last = (await texts(p, '.b.bot')).slice(-1)[0], b = await texts(p, '.opts .btn');
      rec('no code: honest message (not "window closed"), lost button first, retry with warning', /No he recibido la confirmación/.test(last) && /bloquearte/.test(last) && b[0] === 'Estoy perdido, ayúdame' && b.includes('Conectar WhatsApp otra vez') && !/se cerró/.test(await pageText(p)), last.slice(0, 200));
      rec('breadcrumbs: the click and the empty callback reach the server', crumbs.some((c) => c.startsWith('meta_click')) && crumbs.some((c) => c.startsWith('fb_callback:') && /"code":false/.test(c)), crumbs.join(' | '));
      rec('split view is released afterwards', !(await p.evaluate(() => document.body.classList.contains('split'))));
      await p.evaluate(fbEvent('FINISH_WHATSAPP_BUSINESS_APP_ONBOARDING', { waba_id: 'w1', phone_number_id: 'p1' })); await p.waitForTimeout(600);
      rec('Meta finishing after the callback: asks for one more tap', /me falta una confirmación/.test((await texts(p, '.b.bot')).slice(-1)[0]));
      await p.context().close();
    } catch (e) { rec('live: no code', false, e.stack || e.message); }

    try {
      const p = await liveMeta(cfg.tokens.live2, 'live-code');
      let posted = null;
      await p.route('**/api/o/*/meta', async (r) => { posted = JSON.parse(r.request().postData() || '{}'); await new Promise((x) => setTimeout(x, 1500)); r.fulfill({ json: { ok: false, error: 'No hemos podido terminar la conexión con WhatsApp. Vuelve a intentarlo.' } }); });
      await btn(p, 'Conectar WhatsApp').click(); await p.waitForTimeout(300);
      await p.evaluate(fbEvent('PHONE_NUMBER_SETUP', { current_step: 'phone' })); await p.waitForTimeout(500);
      await p.evaluate(fbEvent('QR_CODE', { current_step: 'qr_code' })); await p.waitForTimeout(2500);
      const t = await pageText(p);
      rec('QR step reported by Meta: tip, the drawings, and "No compartir" for the history', (await p.$$eval('.qrg .gmock', (e) => e.length)) === 4 && /elige No compartir/.test(t) && /Dispositivos vinculados/.test(t));
      await p.evaluate(fbEvent('FINISH_WHATSAPP_BUSINESS_APP_ONBOARDING', { waba_id: 'w9', phone_number_id: 'p9' })); await p.waitForTimeout(400);
      rec('Meta finished: waiting notice with the time', /puede tardar unos minutos/.test(await p.$eval('#status', (e) => e.innerText)));
      await p.evaluate(() => window.__cb({ authResponse: { code: 'CODE123' } })); await p.waitForTimeout(500);
      rec('connecting: waiting notice, nothing sent twice', /No cierres esta página/.test(await p.$eval('#status', (e) => e.innerText)));
      await p.waitForTimeout(2500);
      rec('the code and the WhatsApp account are sent to the server once', posted && posted.code === 'CODE123' && posted.waba_id === 'w9' && posted.phone_number_id === 'p9', JSON.stringify(posted));
      const last = (await texts(p, '.b.bot')).slice(-1)[0];
      rec('server error: plain message, no "arriba", help instead', /Puedes reintentarlo/.test(last) && !/arriba/.test(last) && (await texts(p, '.opts .btn')).includes('Me ha salido otra cosa'), last);
      await p.context().close();
    } catch (e) { rec('live: with code', false, e.stack || e.message); }

    try {
      const p = await liveMeta(cfg.tokens.live4, 'live-redirect');
      let posted = null;
      await p.route('**/api/o/*/meta', (r) => { posted = JSON.parse(r.request().postData() || '{}'); r.fulfill({ json: { ok: false, error: 'No hemos podido terminar la conexión con WhatsApp. Vuelve a intentarlo.' } }); });
      await p.goto(cfg.live + '/o/' + cfg.tokens.live4 + '?code=abc123'); await p.waitForTimeout(3500);
      rec('Meta coming back as a full page with ?code=: connects from it and cleans the address', !!posted && posted.code === 'abc123' && !/code=/.test(p.url()), JSON.stringify(posted) + ' ' + p.url());
      await p.context().close();
    } catch (e) { rec('Meta coming back as a full page with ?code=: connects from it and cleans the address', false, e.stack || e.message); }

    try {
      const p = await liveMeta(cfg.tokens.live3, 'live-cooldown');
      for (let i = 0; i < 3; i++) {
        await btn(p, i === 0 ? 'Conectar WhatsApp' : 'Conectar WhatsApp otra vez').click(); await p.waitForTimeout(300);
        await p.evaluate(() => window.__cb({})); await p.waitForTimeout(500);
      }
      await btn(p, 'Conectar WhatsApp otra vez').click(); await p.waitForTimeout(500);
      const calls = await p.evaluate(() => window.__fb), last = (await texts(p, '.b.bot')).slice(-1)[0];
      rec('after 3 tries in a row, Meta is not opened again (it would block them)', calls === 3 && /Espera unos 30 minutos/.test(last), `calls=${calls} ${last}`);
      await p.context().close();
    } catch (e) { rec('live: cooldown', false, e.stack || e.message); }
  }

  rec('no JavaScript errors anywhere', errors.length === 0, errors.join(' | '));
  await browser.close();
})().catch((e) => { rec('runner', false, e.stack || e.message); process.exit(1); });
