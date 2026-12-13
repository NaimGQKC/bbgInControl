// Browser check of the flow B sign-up page (/alta): intro → zones → data → done, at phone size and on desktop, in light and dark mode.
// Map tiles and the address search are stubbed (no network needed). Screenshots go next to cfg.shot.
const { chromium, devices } = require('playwright');
const cfg = JSON.parse(process.argv[2]);
const rec = (name, ok, detail = '') => console.log('RESULT ' + JSON.stringify({ name, ok: !!ok, detail: String(detail).slice(0, 1200) }));
const PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=', 'base64');
const shot = (n) => cfg.shot.replace('.png', `-${n}.png`);
async function stub(p) {
  await p.route('**/tile.openstreetmap.org/**', (r) => r.fulfill({ status: 200, contentType: 'image/png', body: PNG }));
  await p.route('**/nominatim.openstreetmap.org/search**', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([
    { name: 'Picarral', display_name: 'Picarral, El Rabal, Zaragoza, Aragón, España', boundingbox: ['41.66', '41.69', '-0.89', '-0.85'], address: { suburb: 'Picarral', city_district: 'El Rabal', city: 'Zaragoza', county: 'Zaragoza' } }]) }));
  await p.route('**/nominatim.openstreetmap.org/reverse**', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ address: { suburb: 'Picarral', city_district: 'El Rabal', city: 'Zaragoza', county: 'Zaragoza' } }) }));
}
const noScroll = (p) => p.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1);
(async () => {
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ ...devices['iPhone 13'], deviceScaleFactor: 1, locale: 'es-ES', colorScheme: 'light' });
  const p = await ctx.newPage();
  const errors = [];
  p.on('pageerror', (e) => errors.push(e.message + ' @ ' + String(e.stack).split('\n').slice(1, 14).join(' | '))); p.on('console', (m) => { if (m.type() === 'error' && !/Failed to load resource/.test(m.text())) errors.push(m.text()); });
  await stub(p);
  try {
    await p.goto(cfg.base + '/alta');
    const text = () => p.evaluate(() => document.body.innerText);
    const hasText = async (t) => (await text()).includes(t);
    rec('alta: the first screen sells the offer, shows the WhatsApp offer preview, the price and a way to contact a person', (await hasText('Propietarios que quieren vender')) && (await hasText('Lo quiero')) && (await hasText('30 € + IVA')) && (await hasText('hola@sparrowai.eu')) && (await hasText('Escríbenos por WhatsApp')));
    rec('alta: the first screen has the main action above the fold and no sideways scroll', (await p.$eval('#next', (b) => { const r = b.getBoundingClientRect(); return r.bottom <= innerHeight && r.height >= 44; })) && (await noScroll(p)));
    rec('alta: the page has real landmarks (main, header, footer) and a skip link', !!(await p.$('main#app')) && !!(await p.$('header')) && !!(await p.$('footer')) && !!(await p.$('a.skip')));
    await p.screenshot({ path: shot(1) });
    await p.click('#next');
    await p.waitForSelector('#chips .chip');
    rec('alta: zones start as a short grouped list with a filter, and the map is not 1400 px down', (await p.$$eval('#chips .grp', (g) => g.length)) === 3 && (await p.$eval('#zfilter', (i) => i.getBoundingClientRect().top < innerHeight)) && !!(await p.$('.tabs')));
    rec('alta: the next button says what is missing', (await p.$eval('#next', (b) => b.disabled)) && /Elige al menos una zona/.test(await p.textContent('#next')));
    await p.fill('#zfilter', 'picar');
    rec('alta: filtering "picar" leaves Picarral', (await p.$$eval('#chips .chip', (c) => c.map((x) => x.textContent))).join() === 'Picarral');
    await p.fill('#zfilter', '');
    await p.click('[data-z="Utebo"]');
    await p.waitForFunction(() => /Aún no llegamos/.test(document.querySelector('#zlist').innerText));
    rec('alta: a zone we cannot serve yet is flagged as such but never blocks the agent', !(await p.$eval('#next', (b) => b.disabled)) && /Continuar con 1 zona/.test(await p.textContent('#next')));
    await p.click('[data-z="Actur"]');
    await p.waitForFunction(() => /✓ Barrio entero/.test(document.querySelector('#zlist').innerText));
    rec('alta: chips have pressed state and the tray counts the zones', (await p.$eval('[data-z="Actur"]', (c) => c.getAttribute('aria-pressed'))) === 'true' && /Tus zonas \(2\)/.test(await p.textContent('#zcount')));
    await p.evaluate(() => document.querySelector('[data-delz="Utebo"]').click());
    await p.click('#tab-map');
    await p.waitForSelector('#map .leaflet-pane', { state: 'attached' });
    await p.fill('#q', 'Picarral'); await p.click('#sbtn');
    await p.waitForSelector('#results button'); await p.click('#results button'); await p.waitForTimeout(500);
    await p.click('#start');
    rec('alta: drawing shows an instruction and a finish button, and the next button waits', !!(await p.$('#finish')) && (await hasText('Toca el mapa para marcar')) && (await p.$eval('#next', (b) => b.disabled)));
    const box = await p.$eval('#map', (e) => { const r = e.getBoundingClientRect(); return { x: r.x, y: r.y, w: r.width, h: r.height }; });
    await p.evaluate(() => document.getElementById('map').scrollIntoView({ block: 'center' }));
    const b2 = await p.$eval('#map', (e) => { const r = e.getBoundingClientRect(); return { x: r.x, y: r.y, w: r.width, h: r.height }; });
    for (const [fx, fy] of [[0.3, 0.45], [0.7, 0.45], [0.7, 0.8], [0.3, 0.8]]) { await p.mouse.click(b2.x + b2.w * fx, b2.y + b2.h * fy); await p.waitForTimeout(120); }
    await p.click('#finish');
    await p.waitForSelector('.z input[data-name]'); await p.waitForSelector('.z .st.ok:has-text("Cubierta")');
    rec('alta: the drawn zone is named after the neighbourhood and confirmed as covered', (await p.$eval('.z input[data-name]', (i) => i.value)) === 'Picarral' && !(await p.$eval('#next', (b) => b.disabled)));
    await p.fill('.z input[data-name]', 'Zona oficina'); await p.dispatchEvent('.z input[data-name]', 'change');
    const colour = await p.$eval('.z input[data-name]', (i) => getComputedStyle(i).color);
    rec('alta: zone names use the theme colour and the remove button is at least 44 px', colour !== 'rgb(0, 0, 0)' && (await p.$eval('.z .x', (b) => Math.min(b.getBoundingClientRect().width, b.getBoundingClientRect().height))) >= 44, colour);
    await p.screenshot({ path: shot(2) });
    // reload and back: the sign-up survives
    await p.reload();
    await p.waitForSelector('.z');
    rec('alta: reloading in the middle keeps the chosen zones', (await p.$$eval('.z', (z) => z.length)) === 2);
    await p.click('#next');
    await p.waitForSelector('#f');
    rec('alta: step 2 is one short form with the price promise and no card', (await hasText('Hoy no pagas nada')) && (await hasText('Zona oficina')) && (await hasText('Paso 2 de 2')));
    await p.goBack(); await p.waitForSelector('#zlist');
    rec('alta: the browser Back button goes to the previous step, not out of the page', /\/alta/.test(p.url()) && (await hasText('¿Dónde quieres recibir propietarios?')));
    await p.goForward(); await p.waitForSelector('#f');
    await p.fill('#name', 'Diego Ruiz'); await p.fill('#phone', '12'); await p.click('#next');
    rec('alta: a too-short mobile is explained next to the field, focused and announced', (await p.textContent('#err-phone')).includes('9 cifras') && (await p.evaluate(() => document.activeElement.id)) === 'phone' && (await p.$eval('#phone', (i) => i.getAttribute('aria-invalid'))) === 'true' && (await p.$eval('#err-phone', (e) => e.getBoundingClientRect().bottom < innerHeight - 70)));
    await p.fill('#phone', '611000222');
    rec('alta: the mobile is formatted as it is typed', (await p.$eval('#phone', (i) => i.value)) === '611 000 222');
    await p.fill('#agency', 'MundoCasa');
    await p.press('#agency', 'Enter');
    rec('alta: terms must be accepted, and the message is next to the box', (await p.textContent('#err-acc')).includes('casilla'));
    await p.screenshot({ path: shot(3) });
    await p.check('#acc'); await p.press('#agency', 'Enter');
    await p.waitForSelector('text=Qué pasa ahora', { timeout: 15000 });
    const done = await text();
    rec('alta: the done screen greets, lists the zones, says who writes and what happens', /¡Listo, Diego!/.test(done) && /Zona oficina/.test(done) && /Lo quiero/.test(done) && /Guardar el contacto/.test(done), done.slice(0, 400));
    rec('alta: the done screen no longer pushes the heavier option', !(await p.$('main a[href="/?flow=a"]')));
    rec('alta: no sideways scroll on the done screen', await noScroll(p));
    await p.screenshot({ path: shot(4), fullPage: true });
    // desktop and dark
    const dctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, colorScheme: 'dark', locale: 'es-ES' });
    const d = await dctx.newPage(); await stub(d);
    await d.goto(cfg.base + '/alta');
    const bg = await d.evaluate(() => getComputedStyle(document.body).backgroundColor);
    const link = await d.$eval('.sitefoot a', (a) => getComputedStyle(a).color);
    rec('alta: dark mode has a dark page and readable links', /rgb\(21, 24, 29\)/.test(bg) && link !== 'rgb(0, 0, 238)', bg + ' ' + link);
    await d.screenshot({ path: shot('desk-1') });
    await d.click('#next'); await d.waitForSelector('#map .leaflet-pane', { state: 'attached' });
    rec('alta: on desktop the zone step shows the list and a big map side by side', (await d.$eval('#map', (m) => m.getBoundingClientRect().height)) >= 460 && (await d.$eval('#chips', (c) => c.getBoundingClientRect().left)) < (await d.$eval('#map', (m) => m.getBoundingClientRect().left)));
    await d.screenshot({ path: shot('desk-2') });
    await dctx.close();
    // a narrow phone
    const nctx = await browser.newContext({ viewport: { width: 320, height: 568 }, hasTouch: true, locale: 'es-ES' });
    const n = await nctx.newPage(); await stub(n);
    await n.goto(cfg.base + '/alta'); const ok1 = await noScroll(n);
    await n.click('#next'); await n.waitForSelector('#chips .chip'); const ok2 = await noScroll(n);
    await n.click('[data-z="Actur"]'); await n.click('#next'); await n.waitForSelector('#f'); const ok3 = await noScroll(n);
    rec('alta: no sideways scroll on a 320 px phone in any step', ok1 && ok2 && ok3);
    await n.screenshot({ path: shot('320') });
    await nctx.close();
  } catch (e) { try { await p.screenshot({ path: shot('err') }); } catch (x) {} rec('alta: ' + (e.message || e).split('\n')[0], false, e.stack); }
  rec('alta: no JavaScript errors', errors.length === 0, errors.join(' | '));
  await browser.close();
})();
