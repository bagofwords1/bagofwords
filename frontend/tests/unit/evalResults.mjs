import assert from 'node:assert/strict'
import { readFileSync, readdirSync } from 'node:fs'

import { buildTestStatus, countEvalResults, evalOutcome, evalRunEventOutcome, evalRunFinishedLabel } from '../../utils/evalResults.ts'

// A case whose rules were never judged ends as 'pass', and must not be counted as one.
const bare = { status: 'pass', result_json: { totals: { passed: 0, failed: 0 } } }
const judged = { status: 'pass', result_json: { totals: { passed: 1, failed: 0 } } }

assert.deepEqual(countEvalResults([bare, judged, { status: 'fail', result_json: null }, { status: 'in_progress' }]), {
  passed: 1, failed: 1, errors: 0, stopped: 0, unchecked: 1, total: 4, inProgress: 1, finished: 3,
})
assert.equal(evalOutcome({ status: 'pass', result_json: null }), 'no_checks')
assert.equal(evalOutcome({ status: 'pass', unchecked: true }), 'no_checks')
assert.equal(evalOutcome({ status: 'pass', unchecked: false }), 'pass')
assert.equal(evalOutcome({ status: 'pass' }), 'pass', 'a card saved before the field existed is left as it was')

const stopped = { status: 'stopped' }, running = { status: 'in_progress' }, failed = { status: 'fail' }
for (const [results, badge] of [
  [[judged, bare], 'passed'], [[bare], undefined], [[judged, stopped], undefined],
  [[failed, stopped], 'failed'], [[judged, running], 'pending'],
]) assert.equal(buildTestStatus(countEvalResults(results)), badge)

assert.equal(evalRunEventOutcome({ status: 'success', total: 2, unchecked: 2 }), 'no_checks')
assert.equal(evalRunEventOutcome({ status: 'success', total: 2, unchecked: 1 }), 'success')
assert.equal(evalRunEventOutcome({ status: 'error', total: 2, unchecked: 1 }), 'error')
assert.equal(evalRunEventOutcome({ status: 'success', total: 2 }), 'success')

// The strip in the chat, in every catalog.
const dir = new URL('../../../locales/', import.meta.url)
for (const file of readdirSync(dir).filter(f => f.endsWith('.json'))) {
  const catalog = JSON.parse(readFileSync(new URL(file, dir), 'utf8'))
  const t = (key, params = {}) => key.split('.').reduce((o, k) => o[k], catalog)
    .replace(/\{(\w+)\}/g, (_, name) => params[name])
  const label = counts => evalRunFinishedLabel({ title: 'Nightly', status: 'success', ...counts }, t)
  const { noChecks, noChecksCount } = catalog.evals.run

  const all = label({ passed: 0, total: 2, unchecked: 2 })
  assert.ok(all.includes('0/2') && all.includes(noChecks) && !all.includes('success'), `${file}: ${all}`)
  const mixed = label({ passed: 1, total: 2, unchecked: 1 })
  assert.ok(mixed.includes('1/2') && mixed.includes(noChecksCount.replace('{n}', '1')), `${file}: ${mixed}`)
  const clean = label({ passed: 2, total: 2, unchecked: 0 })
  assert.ok(clean.includes('2/2') && clean.includes('success') && !clean.includes(noChecks), `${file}: ${clean}`)
}
