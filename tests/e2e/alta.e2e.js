// Browser check of the flow B sign-up page (/alta): phone-size screen, the whole path, no sideways scroll, no JavaScript errors.
const { chromium, devices } = require('playwright');
const cfg = JSON.parse(process.argv[2]);
const rec = (name, ok, detail = '') => console.log('RESULT ' + JSON.stringify({ name, ok: !!ok, detail: String(detail).slice(0, 300) }));
(async () => {
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ ...devices['iPhone 13'], deviceScaleFactor: 1, locale: 'es-ES' });
  const p = await ctx.newPage();
  const errors = [];
  p.on('pageerror', (e) => errors.push(e.message));
  try {
    await p.goto(cfg.base + '/alta');
    const next = () => p.click('#next');
    rec('alta: first screen asks the name and has no sideways scroll', (await p.textContent('label.q')).includes('¿Cómo te llamas?') && (await p.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)));
    await p.fill('#f', 'Diego Ruiz'); await next();
    await p.waitForSelector('text=¿En qué inmobiliaria trabajas?'); await p.fill('#f', 'MundoCasa'); await next();
    await p.waitForSelector('text=¿Cuál es tu móvil?'); await p.fill('#f', '12'); await next();
    rec('alta: a too-short mobile is refused on the spot', (await p.textContent('#err')).includes('móvil'));
    await p.fill('#f', '611 000 222'); await next();
    await p.waitForSelector('text=¿En qué zonas trabajas?');
    await p.fill('#q', 'picar');
    const visible = await p.$$eval('[data-z]', (els) => els.filter((e) => e.style.display !== 'none').map((e) => e.textContent));
    rec('alta: searching "picar" leaves Picarral (neighbourhood picker, not a code dump)', visible.length === 1 && visible[0] === 'Picarral', JSON.stringify(visible));
    rec('alta: the next button is off until a zone is chosen', await p.$eval('#next', (b) => b.disabled));
    await p.click('[data-z="Picarral"]'); await p.fill('#q', ''); await p.click('[data-z="Utebo"]');
    await p.fill('#other', 'Zona Inventada'); await p.click('#add');
    await p.waitForSelector('text=Elegidas:');
    rec('alta: chosen zones are listed, the free-text one too', (await p.textContent('#sel')).includes('Picarral') && (await p.textContent('#sel')).includes('Zona Inventada'));
    await next();
    await p.waitForSelector('text=Revisa y empezamos');
    await p.click('#next');
    rec('alta: terms must be accepted', (await p.textContent('#err')).includes('términos'));
    await p.check('#acc'); await p.click('#next');
    await p.waitForSelector('text=Revisamos tu alta', { timeout: 15000 });
    const done = await p.evaluate(() => document.body.innerText);
    rec('alta: done screen names the zones found and the ones that were not', /Picarral/.test(done) && /Utebo/.test(done) && /Zona Inventada/.test(done) && /Lo quiero/.test(done), done.slice(0, 200));
    rec('alta: the offer to use their own number is on the page', (await p.content()).includes('/?flow=a'));
    await p.screenshot({ path: cfg.shot });
  } catch (e) { rec('alta: ' + (e.message || e).split('\n')[0], false, e.stack); }
  rec('alta: no JavaScript errors', errors.length === 0, errors.join(' | '));
  await browser.close();
})();
