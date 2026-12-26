import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'

import { DECISION_TEMPLATES, customerAppHarness, decisionFromTemplate } from '../../utils/harnessTemplates.ts'

// Run: node --test tests/unit/harnessTemplates.mjs
// Templates are only starting points, but what they fill in must be accepted
// by the server (app/ai/custom_decisions.py limits) in every language.

const LOCALES = ['en', 'es', 'he', 'fr', 'sv', 'ar', 'ru', 'de', 'pt', 'it']
const translate = (locale) => {
  const catalog = JSON.parse(readFileSync(new URL(`../../../locales/${locale}.json`, import.meta.url), 'utf8'))
  return key => key.split('.').reduce((node, part) => node?.[part], catalog)
}

for (const locale of LOCALES) {
  const t = translate(locale)
  test(`${locale}: every template is a check the server accepts`, () => {
    for (const key of DECISION_TEMPLATES) {
      const d = decisionFromTemplate(key, t)
      assert.ok(d.question.length >= 3 && d.question.length <= 300)
      assert.ok(d.yes_when.length <= 1000)
      assert.ok(d.note.length <= 500)
      if (d.action === 'block') assert.ok(d.note.trim(), 'the message people see is translated')
      for (const field of ['name', 'description']) assert.ok(t(`harnesses.templates.${key}.${field}`))
    }
    const harness = customerAppHarness(t)
    assert.ok(harness.name.trim() && harness.name.length <= 120)
  })
}

test('the customer app harness blocks, is private and changes nothing else', () => {
  const harness = customerAppHarness(translate('en'))
  assert.equal(harness.is_public, false)
  assert.deepEqual(harness.config, {})
  assert.deepEqual(harness.decisions.map(d => [d.action, d.when, d.reads_instructions]), [['block', 'turn', false]])
})

test('cleaning what the user asks to drop is checked at every step, on every kind of result', () => {
  const d = decisionFromTemplate('dropWhenAsked', translate('en'))
  assert.deepEqual([d.action, d.when, d.sensitivity, 'clean_kinds' in d], ['clean_context', 'step', 'high', false])
})
