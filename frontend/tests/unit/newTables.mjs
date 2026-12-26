import assert from 'node:assert/strict'

import { FOUND_MAX_AGE_DAYS, describeRules, freshFinds } from '../../utils/newTables.ts'

const t = (key, params = {}) => `${key} ${JSON.stringify(params)}`.replace(/[\u2068\u2069]/g, '')
const rule = (over = {}) => ({
  connection_id: 'c1', connection_name: 'Warehouse', connection_type: 'postgresql', personal_sign_in: false,
  auto_activate: true, include: [], exclude: [], last_found: null, ...over,
})

assert.equal(describeRules([rule({ auto_activate: false })], t), null, 'nothing to say while the rule is off')
assert.match(describeRules([rule()], t), /^newTables\.summaryAll .*Warehouse/)
assert.match(describeRules([rule({ include: ['a.*'] })], t), /^newTables\.summaryInclude /)
assert.match(describeRules([rule({ exclude: ['*_tmp'] })], t), /^newTables\.summaryExclude /)
assert.match(describeRules([rule({ include: ['a', 'b', 'c', 'd', 'e'], exclude: ['x'] })], t),
  /^newTables\.summaryBoth .*"a, b, c, \+2"/, 'a long list is shortened')
assert.equal(describeRules([rule(), rule({ connection_id: 'c2' }), rule({ auto_activate: false })], t),
  'newTables.summaryMany {"n":2}', 'only connections with the rule on are counted')

const at = '2026-01-10T00:00:00+00:00'
const now = Date.parse(at)
const found = rule({ last_found: { at, activated: ['a'], inactive: [], activated_count: 1, inactive_count: 0 } })
assert.deepEqual(freshFinds([found, rule()], {}, now), [found])
assert.deepEqual(freshFinds([found], { c1: at }, now), [], 'a dismissed find stays hidden')
assert.deepEqual(freshFinds([found], { c1: '2026-01-01T00:00:00+00:00' }, now), [found], 'dismissing one find does not hide the next')
assert.deepEqual(freshFinds([found], {}, now + FOUND_MAX_AGE_DAYS * 86_400_000), [], 'old finds expire')
