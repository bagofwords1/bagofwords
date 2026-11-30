import assert from 'node:assert/strict'
import { test } from 'node:test'

import {
  columnMode, emptyPolicy, isDirty, limitedColumns, memberOptions, newRule, normalizePolicy, pendingChanges,
  policyProblems, rowMode, ruleProblems, stable, tableStatus, withColumnAccess, withRowMode,
} from '../../utils/accessRules.ts'

// Run: node --test tests/unit/accessRules.mjs
// The Access rules editor keeps unpublished changes in the browser and shows
// each table's state from the draft and the live policy.

const columns = ['id', 'company_id', 'amount', 'email']
const policy = (patch = {}) => normalizePolicy({ ...emptyPolicy(), ...patch })
const grantPolicy = (tables) => policy({
  grants_table: 'grants', employee_column: 'employee', company_column: 'company', tables,
})

test('the three row modes round-trip through the backend shape', () => {
  const p = grantPolicy([])
  let rule = newRule('sales', p)
  assert.equal(rowMode(rule), 'grant')
  rule = withRowMode(rule, 'property', p, 'company_id')
  assert.equal(rowMode(rule), 'property')
  assert.equal(rule.company_column, 'company_id')
  assert.ok(rule.row_attribute)
  rule = withRowMode(rule, 'all', p)
  assert.deepEqual([rowMode(rule), rule.company_column, rule.row_attribute, rule.source], ['all', null, null, null])
  // Without a grant table configured, a new rule starts by matching a property.
  assert.equal(rowMode(newRule('sales', policy())), 'property')
})

test('limiting columns keeps every other column visible and returns to "all" when nothing is limited', () => {
  let rule = { ...newRule('sales', policy()), columns: null }
  for (const name of columns) assert.equal(columnMode(rule, name), 'everyone')
  rule = withColumnAccess(rule, columns, 'email', 'hidden')
  assert.equal(columnMode(rule, 'email'), 'hidden')
  for (const name of ['id', 'company_id', 'amount']) assert.equal(columnMode(rule, name), 'everyone')
  rule = withColumnAccess(rule, columns, 'amount', 'match', { source: 'groups', values: ['Finance'] })
  assert.deepEqual(limitedColumns(rule, columns).sort(), ['amount', 'email'])
  rule = withColumnAccess(rule, columns, 'email', 'everyone')
  rule = withColumnAccess(rule, columns, 'amount', 'everyone')
  assert.equal(rule.columns, null)
})

test('table status follows the draft against the live policy', () => {
  const sales = { ...newRule('sales', grantPolicy([])), company_column: 'company_id' }
  const live = grantPolicy([sales])
  // Rules off: no rule is open, a drafted rule is unpublished.
  assert.equal(tableStatus('costs', grantPolicy([]), null), 'open')
  assert.equal(tableStatus('sales', grantPolicy([sales]), null), 'unpublished')
  // Rules on: published rule is protected, a table without one is hidden.
  assert.equal(tableStatus('sales', grantPolicy([sales]), live), 'protected')
  assert.equal(tableStatus('costs', grantPolicy([sales]), live), 'hidden')
  assert.equal(tableStatus('grants', grantPolicy([sales]), live), 'lookup')
  // Editing or removing a live rule is an unpublished change.
  assert.equal(tableStatus('sales', grantPolicy([{ ...sales, company_column: 'id' }]), live), 'unpublished')
  assert.equal(tableStatus('sales', grantPolicy([]), live), 'unpublished')
})

test('pending changes list each table once, in any key order', () => {
  const sales = { ...newRule('sales', grantPolicy([])), company_column: 'company_id' }
  const live = grantPolicy([sales])
  const reordered = JSON.parse(stable(live))
  assert.equal(isDirty(normalizePolicy(reordered), live), false)
  const draft = grantPolicy([{ ...sales, columns: { id: null } }, { ...sales, table: 'costs' }])
  assert.deepEqual(pendingChanges(draft, live).tables, [
    { table: 'costs', kind: 'added' }, { table: 'sales', kind: 'changed' },
  ])
  assert.deepEqual(pendingChanges(grantPolicy([]), live).tables, [{ table: 'sales', kind: 'removed' }])
  // Changing how people are matched counts once rules are live.
  assert.equal(isDirty(policy({ ...live, reader_source: 'entra', tenant_id: null }), live), true)
})

test('problems name the field to fix', () => {
  const p = policy({ tables: [newRule('sales', policy())] })
  assert.deepEqual(ruleProblems(p.tables[0], p).map(x => x.field), ['company_column'])
  const grant = withRowMode(newRule('sales', policy()), 'grant', policy(), 'company_id')
  assert.deepEqual(policyProblems(policy({ tables: [grant] })).map(x => x.problem.field),
    ['grants_table', 'employee_column', 'company_column'])
  const allHidden = { ...withRowMode(newRule('sales', policy()), 'all', policy()), columns: {} }
  assert.deepEqual(ruleProblems(allHidden, policy(), columns).map(x => x.field), ['columns'])
  const noValues = withColumnAccess(withRowMode(newRule('sales', policy()), 'all', policy()), columns, 'amount', 'match',
    { source: 'groups', values: [] })
  assert.deepEqual(ruleProblems(noValues, policy(), columns).map(x => x.field), ['column:amount'])
  assert.deepEqual(policyProblems(policy({ reader_source: 'entra', tenant_id: 'not-a-tenant' })).map(x => x.problem.field), ['tenant_id'])
})

test('members come from the user record, not the invitation email', () => {
  const rows = [
    { email: null, user: { email: 'b@example.com', name: 'Bea' } },
    { email: 'pending@example.com', user: null },
    { email: null, user: { email: 'a@example.com', name: 'Ann' } },
    { email: null, user: { email: 'A@example.com', name: 'Ann again' } },
  ]
  assert.deepEqual(memberOptions(rows), [{ email: 'a@example.com', name: 'Ann' }, { email: 'b@example.com', name: 'Bea' }])
  assert.deepEqual(memberOptions({ items: [] }), [])
})
