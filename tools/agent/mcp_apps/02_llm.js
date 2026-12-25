// Add Anthropic provider with ONLY Claude Haiku enabled, via /settings/models.
const { launch, shot } = require('./common');
const KEY = process.env.BOW_TEST_LLM_KEY;
(async () => {
  const { browser, page } = await launch();
  await page.goto('http://localhost:3000/settings/models', { waitUntil: 'commit', timeout: 180000 });
  await page.waitForTimeout(6000);
  await shot(page, '02a_models');
  await page.getByTestId('add-provider-button').click();
  await page.getByTestId('provider-tile-anthropic').click();
  await page.getByTestId('provider-name').fill('Anthropic-Haiku');
  await page.getByTestId('provider-api_key').fill(KEY);
  // Model checkboxes: keep only Haiku checked
  for (const row of await page.getByTestId('provider-model-row').all()) {
    const id = await row.getAttribute('data-model-id');
    const want = /^claude-haiku-5-5/.test(id);
    console.log(want ? '[x]' : '[ ]', id);
    await row.getByRole('checkbox').first().setChecked(want);
  }
  await shot(page, '02b_provider_form');
  const test = page.getByRole('button', { name: /Test Connection/i });
  if (await test.count()) { await test.first().click(); await page.waitForTimeout(8000); }
  await shot(page, '02c_tested');
  await page.getByTestId('provider-submit').click();
  await page.waitForTimeout(4000);
  await shot(page, '02d_saved');
  await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
