// Read-only guide verification against the disposable preview UI; no AWS calls.
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const root = path.resolve(__dirname, '..');
const output = path.join(root, 'test-results');
const token = fs.readFileSync(path.join(root, '.env'), 'utf8').match(/^LAB_ADMIN_TOKEN=(.+)$/m)[1];
const guide = JSON.parse(fs.readFileSync(path.join(root, 'labs/windows-standalone/guide.json'), 'utf8'));
const variables = JSON.parse(fs.readFileSync(path.join(root, 'labs/windows-standalone/aws/variables.tf.json'), 'utf8')).variable;
(async () => {
  const browser = await chromium.launch({headless: true, executablePath: process.env.BROWSER_EXECUTABLE || undefined, args: ['--no-sandbox']});
  try {
    const context = await browser.newContext({viewport: {width: 1440, height: 1050}, acceptDownloads: true});
    const page = await context.newPage();
    await require('./placement-browser-mock.cjs')(page);
    await page.route('https://api.ipify.org/**', route => route.fulfill({json: {ip:'203.0.113.4'}}));
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.goto('http://127.0.0.1:18088');
    await page.getByLabel('Administrator token').fill(token);
    await page.getByRole('button', {name: 'Unlock workspace'}).click();
    await page.getByRole('link', {name: 'Lab details', exact: true}).click();
    await page.getByRole('heading', {name: 'Windows endpoint · Standalone', exact: true, level: 1}).waitFor();
    assert(page.url().endsWith('#lab/windows-standalone-aws'));
    await page.screenshot({path: path.join(output, 'lab-guide-overview.png')});
    assert.equal(await page.locator('.guide-section').count(), 12);
    const clipping = [];
    for (const view of guide.architecture.views) {
      await page.getByRole('tab', {name: view.title, exact: true}).click();
      assert.equal(await page.getByRole('tab', {name: view.title, exact: true}).getAttribute('aria-selected'), 'true');
      for (const node of view.nodes) {
        await page.getByRole('button', {name: node.title, exact: true}).click();
        assert.equal(await page.getByLabel('Inspect a component').inputValue(), node.id);
        assert((await page.locator('.diagram-inspector').innerText()).includes(node.description));
      }
      const overflowing = await page.locator('.architecture-node').evaluateAll(nodes => nodes.flatMap(node => {
        const bounds = node.querySelector('rect').getBBox();
        return [...node.querySelectorAll('text')].filter(text => {
          const box = text.getBBox();
          return box.x < bounds.x || box.x + box.width > bounds.x + bounds.width || box.y + box.height > bounds.y + bounds.height;
        }).map(text => text.textContent);
      }));
      clipping.push(...overflowing.map(text => ({view: view.id, text})));
      await page.locator('.architecture').screenshot({path: path.join(output, `architecture-${view.id}.png`)});
      const downloadPromise = page.waitForEvent('download');
      await page.getByRole('button', {name: 'Download SVG', exact: true}).click();
      const download = await downloadPromise;
      const filename = path.join(output, download.suggestedFilename());
      await download.saveAs(filename);
      const svg = fs.readFileSync(filename, 'utf8');
      assert(svg.includes('<svg') && svg.includes(view.title) && !svg.includes('<script'));
    }
    assert.deepEqual(clipping, [], 'Diagram node text must fit within its box');
    await page.getByRole('tab', {name: 'AWS infrastructure', exact: true}).focus();
    await page.keyboard.press('ArrowRight');
    assert.equal(await page.getByRole('tab', {name: 'Event pipeline', exact: true}).getAttribute('aria-selected'), 'true');
    const logstash = page.getByRole('button', {name: 'Logstash', exact: true});
    await logstash.focus(); await page.keyboard.press('Enter');
    assert.equal(await page.getByLabel('Inspect a component').inputValue(), 'logstash');
    const sizing = await page.locator('#lab-sizing').innerText();
    for (const item of guide.sizing) assert(sizing.includes(String(variables[item.variable].default)));
    await page.getByText('Full Terraform input reference', {exact: false}).click();
    assert((await page.locator('#lab-sizing').innerText()).includes('Sensitive — supplied by you'));
    for (const name of guide.telemetry.slice(1).map(source => source.source)) {
      await page.locator('summary').filter({hasText: name}).click();
    }
    assert.equal(await page.locator('.telemetry-coverage details[open]').count(), guide.telemetry.length);
    await context.grantPermissions(['clipboard-read', 'clipboard-write'], {origin: 'http://127.0.0.1:18088'});
    await page.locator('.telemetry-coverage').getByRole('button', {name: 'Copy query', exact: true}).first().click();
    assert.equal(await page.evaluate(() => navigator.clipboard.readText()), guide.telemetry[0].query);
    await page.setViewportSize({width: 390, height: 844});
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({path: path.join(output, 'lab-guide-mobile.png')});
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await page.getByRole('tab', {name: 'AWS infrastructure', exact: true}).click();
    await page.getByLabel('Inspect a component').selectOption('collector');
    assert((await page.locator('.diagram-inspector').innerText()).includes('Linux ELK collector'));
    await page.locator('.architecture').screenshot({path: path.join(output, 'architecture-mobile.png')});
    await page.getByRole('link', {name: 'Configure this lab', exact: false}).first().click();
    await page.getByRole('heading', {name: 'Configure your lab.', exact: true}).waitFor();
    await page.getByRole('link', {name: 'View lab description & architecture'}).click();
    await page.getByRole('heading', {name: 'Windows endpoint · Standalone', exact: true, level: 1}).waitFor();
    assert.deepEqual(errors, []);
    fs.writeFileSync(path.join(output, 'browser-guide.json'), JSON.stringify({result:'passed', views:guide.architecture.views.map(v=>v.id), checks:['catalog and configure navigation','12 guide sections','component selection','keyboard controls','three SVG exports','diagram text bounds','Terraform-derived defaults','sensitive input masking','telemetry disclosures','query clipboard','mobile layout','no JavaScript errors']}, null, 2));
    console.log('PASS: detailed guide, interactive architecture, keyboard/mobile controls, SVG export and deployment navigation.');
  } finally { await browser.close(); }
})().catch(error => {console.error(error); process.exit(1);});
