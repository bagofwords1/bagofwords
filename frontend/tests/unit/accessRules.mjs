import assert from 'node:assert/strict'
import { test } from 'node:test'

import {
  columnMode, emptyPolicy, isDirty, isEmptyPolicy, limitedColumns, memberOptions, newRule, normalizePolicy, pendingChanges,
  policyProblems, rowMode, rowStatus, ruleProblems, setTableHidden, stable, tableStatus, withColumnAccess,
  withDefaultRule, withExemption, withRowMode,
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
    { email: null, user: { id: 'u-b', email: 'b@example.com', name: 'Bea' } },
    { email: 'pending@example.com', user: null },
    { email: null, user: { id: 'u-a', email: 'a@example.com', name: 'Ann' } },
    { email: null, user: { id: 'u-a2', email: 'A@example.com', name: 'Ann again' } },
  ]
  assert.deepEqual(memberOptions(rows), [{ id: 'u-a', email: 'a@example.com', name: 'Ann' }, { id: 'u-b', email: 'b@example.com', name: 'Bea' }])
  assert.deepEqual(memberOptions({ items: [] }), [])
})


test('the default rule starts from the grant value column and round-trips', () => {
  const p = withDefaultRule(grantPolicy([]), true)
  assert.deepEqual(p.default_rule, { filter_columns: ['company'], without_column: 'hidden', hidden: [] })
  assert.equal(withDefaultRule(p, true), p, 'turning it on again keeps the current rule')
  assert.equal(withDefaultRule(p, false).default_rule, null)
  const back = normalizePolicy(JSON.parse(JSON.stringify(p)))
  assert.equal(stable(back), stable(p))
  // Older policies have no default rule.
  assert.equal(normalizePolicy({ ...emptyPolicy(), default_rule: undefined }).default_rule, null)
  assert.ok(!isEmptyPolicy(p) && isEmptyPolicy(grantPolicy([])))
})

test('hiding a table from the default rule keeps the list sorted and unique', () => {
  let p = withDefaultRule(grantPolicy([]), true)
  p = setTableHidden(p, 'payroll', true)
  p = setTableHidden(p, 'audit', true)
  p = setTableHidden(p, 'payroll', true)
  assert.deepEqual(p.default_rule.hidden, ['audit', 'payroll'])
  p = setTableHidden(p, 'audit', false)
  assert.deepEqual(p.default_rule.hidden, ['payroll'])
  // Without a default rule there is nothing to hide from.
  assert.equal(setTableHidden(grantPolicy([]), 'x', true).default_rule, null)
})

test('a default rule change is a change to publish, separate from matching settings', () => {
  const live = withDefaultRule(grantPolicy([]), true)
  assert.ok(!isDirty(live, live))
  const changed = { ...live, default_rule: { ...live.default_rule, without_column: 'all_rows' } }
  assert.deepEqual(pendingChanges(changed, live), { tables: [], settings: false, defaultRule: true, exemptions: false })
  assert.ok(isDirty(changed, live))
  assert.ok(isDirty(withDefaultRule(grantPolicy([]), true), null))
})

test('the default rule needs valid filter columns and a complete grant table', () => {
  const p = withDefaultRule(grantPolicy([]), true)
  assert.deepEqual(policyProblems(p), [])
  const keys = (policy) => policyProblems(policy).map(entry => entry.problem.key)
  assert.ok(keys({ ...p, default_rule: { ...p.default_rule, filter_columns: [] } }).includes('accessRules.problems.defaultColumn'))
  assert.ok(keys({ ...p, default_rule: { ...p.default_rule, filter_columns: ['bad name'] } }).includes('accessRules.problems.defaultColumnName'))
  assert.ok(keys({ ...p, default_rule: { ...p.default_rule, filter_columns: ['id', 'ID'] } }).includes('accessRules.problems.defaultColumnTwice'))
  // No grant rule but a default rule: the grant table is still required.
  const noGrant = withDefaultRule(policy(), true)
  assert.ok(keys({ ...noGrant, default_rule: { ...noGrant.default_rule, filter_columns: ['company_id'] } })
    .includes('accessRules.problems.grantTable'))
})

test('list rows show where access comes from once a default rule is on', () => {
  const live = withDefaultRule(grantPolicy([{ table: 'sales', company_column: null, source: null, row_attribute: null, columns: null }]), true)
  const draft = live
  assert.equal(rowStatus('costs', draft, live, { status: 'default' }), 'default')
  assert.equal(rowStatus('countries', draft, live, { status: 'all_rows' }), 'allRows')
  assert.equal(rowStatus('payroll', draft, live, { status: 'excluded' }), 'excluded')
  assert.equal(rowStatus('notes', draft, live, { status: 'hidden' }), 'hidden')
  assert.equal(rowStatus('dbo.sales', draft, live, { status: 'conflict' }), 'attention')
  assert.equal(rowStatus('grants', draft, live, { status: 'lookup' }), 'lookup')
  assert.equal(rowStatus('sales', draft, live, { status: 'rule' }), 'own')
  assert.equal(rowStatus('costs', draft, live, { status: 'default', pending: true }), 'unpublished')
  // Without a default rule the original statuses apply.
  const plain = grantPolicy([])
  assert.equal(rowStatus('costs', plain, null, { status: 'none' }), tableStatus('costs', plain, null))
})

test('row-filter exceptions are a change of their own and never mark tables unpublished', () => {
  const live = grantPolicy([{ table: 'sales', company_column: 'company_id', source: null, row_attribute: null, columns: null }])
  assert.equal(isDirty(live, live), false)
  const group = { principal_type: 'group', principal_id: 'g-1' }
  const user = { principal_type: 'user', principal_id: 'u-1' }
  let draft = withExemption(live, group, true)
  const changes = pendingChanges(draft, live)
  assert.equal(changes.exemptions, true)
  assert.deepEqual([changes.tables, changes.settings], [[], false])
  assert.equal(isDirty(draft, live), true)
  assert.equal(tableStatus('sales', draft, live), 'protected')
  // Adding in another order, or twice, is the same list.
  draft = withExemption(withExemption(draft, user, true), group, true)
  const other = withExemption(withExemption(live, user, true), group, true)
  assert.equal(stable(draft.row_exemptions), stable(other.row_exemptions))
  assert.deepEqual(draft.row_exemptions.map(e => e.principal_type), ['user', 'group'])
  // Removing every exception returns to the live policy.
  draft = withExemption(withExemption(draft, user, false), group, false)
  assert.equal(isDirty(draft, live), false)
  // A live policy saved before exceptions existed has none.
  assert.deepEqual(normalizePolicy({ ...live, row_exemptions: undefined }).row_exemptions, [])
})

test('listed values: a rule that names each person\'s values needs no grant table', () => {
  const p = policy()
  let rule = withRowMode(newRule('orders', p), 'listed', p, 'id')
  assert.equal(rowMode(rule), 'listed')
  assert.equal(rule.company_column, 'id')
  assert.deepEqual(rule.row_values, [{ readers: { source: 'user.email', values: [] }, values: [] }])
  // An unfinished line is a problem on the rule, never on the grant table.
  assert.deepEqual(ruleProblems(rule, p).map(x => x.key), ['accessRules.problems.listedReaders'])
  rule = { ...rule, row_values: [{ readers: { source: 'user.email', values: ['x@x.com'] }, values: [] }] }
  assert.deepEqual(ruleProblems(rule, p).map(x => x.key), ['accessRules.problems.listedValues'])
  rule = { ...rule, row_values: [{ readers: { source: 'user.email', values: ['x@x.com'] }, values: ['2'] }] }
  const draft = policy({ tables: [rule] })
  assert.deepEqual(policyProblems(draft), [])
  // Survives the backend round trip, and leaving the mode drops the list.
  assert.equal(rowMode(normalizePolicy(JSON.parse(JSON.stringify(draft))).tables[0]), 'listed')
  const back = withRowMode(rule, 'property', p)
  assert.equal(rowMode(back), 'property')
  assert.ok(!('row_values' in back))
  // Switching back keeps nothing stale; an empty list asks for a line.
  assert.deepEqual(ruleProblems({ ...rule, row_values: [] }, p).map(x => x.key), ['accessRules.problems.listedEmpty'])
})
