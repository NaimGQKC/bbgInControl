// Browser check of the flow B sign-up page (/alta): phone-size screen, the whole path including drawing a zone on the map, no sideways scroll,
// no JavaScript errors. Map tiles and the address search are stubbed (no network needed).
const { chromium, devices } = require('playwright');
const cfg = JSON.parse(process.argv[2]);
const rec = (name, ok, detail = '') => console.log('RESULT ' + JSON.stringify({ name, ok: !!ok, detail: String(detail).slice(0, 1200) }));
const PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=', 'base64');
(async () => {
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ ...devices['iPhone 13'], deviceScaleFactor: 1, locale: 'es-ES' });
  const p = await ctx.newPage();
  const errors = [];
  p.on('pageerror', (e) => errors.push(e.message));
  await p.route('**/tile.openstreetmap.org/**', (r) => r.fulfill({ status: 200, contentType: 'image/png', body: PNG }));
  await p.route('**/nominatim.openstreetmap.org/search**', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([
    { name: 'Picarral', display_name: 'Picarral, El Rabal, Zaragoza, Aragón, España', boundingbox: ['41.66', '41.69', '-0.89', '-0.85'], address: { suburb: 'Picarral', city_district: 'El Rabal', city: 'Zaragoza', county: 'Zaragoza' } }]) }));
  await p.route('**/nominatim.openstreetmap.org/reverse**', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ address: { suburb: 'Picarral', city_district: 'El Rabal', city: 'Zaragoza', county: 'Zaragoza' } }) }));
  try {
    await p.goto(cfg.base + '/alta');
    const hasText = async (t) => (await p.evaluate(() => document.body.innerText)).includes(t);
    rec('alta: first screen explains the offer and has no sideways scroll', (await hasText('Propietarios que quieren vender')) && (await hasText('por cada propietario que aceptes')) && (await hasText('es un servicio de Zaragoza')) && (await p.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)));
    await p.screenshot({ path: cfg.shot.replace('.png', '-1.png') });
    await p.fill('#name', 'Diego Ruiz'); await p.fill('#phone', '12'); await p.click('#next');
    rec('alta: a too-short mobile is refused on the spot', (await p.textContent('#err')).includes('móvil'));
    await p.fill('#phone', '611 000 222'); await p.fill('#agency', 'MundoCasa'); await p.click('#next');
    await p.waitForSelector('#map .leaflet-pane', { state: 'attached' });
    rec('alta: step 2 shows a map, a search box and no way forward yet', (await p.$eval('#next', (b) => b.disabled)) && !!(await p.$('#q')));
    await p.fill('#q', 'Picarral'); await p.click('#sbtn');
    await p.waitForSelector('#results button');
    await p.click('#results button');
    await p.waitForTimeout(600);
    await p.click('#start');
    rec('alta: drawing shows an instruction and a finish button', (await hasText('Toca el mapa')) && !!(await p.$('#finish')));
    const box = await p.$eval('#map', (e) => { const r = e.getBoundingClientRect(); return { x: r.x, y: r.y, w: r.width, h: r.height }; });
    for (const [fx, fy] of [[0.3, 0.35], [0.7, 0.35], [0.7, 0.65], [0.3, 0.65]]) { await p.mouse.click(box.x + box.w * fx, box.y + box.h * fy); await p.waitForTimeout(120); }
    await p.click('#finish');
    await p.waitForSelector('.z input[data-name]');
    await p.waitForSelector('.z .st.ok');
    const nm = await p.$eval('.z input[data-name]', (i) => i.value);
    rec('alta: the drawn zone appears as a card named after the neighbourhood the map gave', nm === 'Picarral', nm);
    rec('alta: the next button works once a zone exists', !(await p.$eval('#next', (b) => b.disabled)));
    await p.fill('.z input[data-name]', 'Zona oficina'); await p.dispatchEvent('.z input[data-name]', 'change');
    await p.click('[data-z="Utebo"]');
    await p.waitForFunction(() => /no disponible/.test(document.querySelector('#zlist').innerText));
    rec('alta: a whole zone we cannot serve is flagged at once and blocks the next step until removed', (await p.$eval('#next', (b) => b.disabled)) && (await hasText('No encuentro alguna zona')));
    await p.evaluate(() => document.querySelector('[data-delz="Utebo"]').click()); await p.click('[data-z="Actur"]');
    await p.waitForFunction(() => /✓ zona entera/.test(document.querySelector('#zlist').innerText));
    rec('alta: whole-zone chips can be added too', (await p.$$eval('.z', (z) => z.length)) === 2 && !(await p.$eval('#next', (b) => b.disabled)));
    const dark = await p.$eval('.z input[data-name]', (i) => getComputedStyle(i).color);
    rec('alta: zone names use the theme text colour (readable in dark mode)', dark !== 'rgb(0, 0, 0)' || !(await p.evaluate(() => matchMedia('(prefers-color-scheme: dark)').matches)), dark);
    rec('alta: the delete button is at least 44 px', (await p.$eval('.z .x', (b) => Math.min(b.getBoundingClientRect().width, b.getBoundingClientRect().height))) >= 44);
    await p.screenshot({ path: cfg.shot.replace('.png', '-2.png') });
    await p.click('#next');
    await p.waitForSelector('text=Revisa y empezamos');
    rec('alta: the review shows the flat price per accepted owner', (await hasText('30 € por cada propietario')) && (await hasText('Zona oficina')));
    await p.click('#next');
    rec('alta: terms must be accepted', (await p.textContent('#err')).includes('términos'));
    await p.screenshot({ path: cfg.shot.replace('.png', '-3.png') });
    await p.check('#acc'); await p.click('#next');
    await p.waitForSelector('text=Qué pasa ahora', { timeout: 15000 });
    const done = await p.evaluate(() => document.body.innerText);
    rec('alta: done screen greets, names the zone, explains what happens and says what was not found', /Listo, Diego/.test(done) && /Zona oficina/.test(done) && /Lo quiero/.test(done) && /Actur/.test(done), done.slice(0, 300));
    rec('alta: the offer to use their own number is on the page', (await p.content()).includes('/?flow=a'));
    rec('alta: no sideways scroll on the done screen', await p.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
    await p.screenshot({ path: cfg.shot.replace('.png', '-4.png'), fullPage: true });
  } catch (e) { try { await p.screenshot({ path: cfg.shot.replace('.png', '-err.png') }); console.log('DBG ' + JSON.stringify(await p.evaluate(() => [document.documentElement.scrollWidth, innerWidth, [...document.querySelectorAll('*')].filter((e) => e.getBoundingClientRect().right > 391 && !/leaflet/.test(e.className)).slice(0, 6).map((e) => e.tagName + '.' + e.className + '#' + e.id + ' ' + Math.round(e.getBoundingClientRect().right))]))); } catch (x) {} rec('alta: ' + (e.message || e).split('\n')[0], false, e.stack); }
  rec('alta: no JavaScript errors', errors.length === 0, errors.join(' | '));
  await browser.close();
})();
