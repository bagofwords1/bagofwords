import assert from 'node:assert/strict'

import {
  dateInputValue, withDateRangeBound, dateRangeToSend, collectTestValues,
  dateRangeReversed, dateRangeRunValue, valueFitsParamType, testValuePlaceholder,
} from '../../composables/useQueryParams.ts'

// A date_range param value is {from, to}. The viewer param bars and the
// editor's test values used to bind it to a plain text input, which showed
// "[object Object]" and sent a string the backend rejects. These helpers back
// the two date inputs that replace it.

// --- dateInputValue: what an <input type="date"> can show --------------------

assert.equal(dateInputValue('2025-11-01'), '2025-11-01')
// a timestamp bound shows its date part (the input accepts only YYYY-MM-DD)
assert.equal(dateInputValue('2025-11-01T08:30:00Z'), '2025-11-01')
assert.equal(dateInputValue(undefined), '')
assert.equal(dateInputValue(null), '')
assert.equal(dateInputValue({ from: '2025-11-01' }), '', 'an object is never rendered')
assert.equal(dateInputValue('last week'), '')

// --- withDateRangeBound: editing one bound -----------------------------------

const applied = { from: '2025-11-01T00:00:00Z', to: '2025-11-30' }
const edited = withDateRangeBound(applied, 'to', '2025-12-31')
assert.deepEqual(edited, { from: '2025-11-01', to: '2025-12-31' },
  'editing one bound cuts a timestamp other bound to its date: never a mixed range')
assert.deepEqual(withDateRangeBound({ from: '2025-11-01', to: '2025-11-30T23:59:59Z' }, 'from', '2025-11-05'),
  { from: '2025-11-05', to: '2025-11-30' }, 'same for a timestamp upper bound')
assert.deepEqual(withDateRangeBound({ from: '2025-11-01T00:00:00Z' }, 'to', ''), { from: '2025-11-01' },
  'clearing one bound also normalizes the other')
assert.deepEqual(applied, { from: '2025-11-01T00:00:00Z', to: '2025-11-30' },
  'the source object (a snapshot\'s applied_params) is never mutated')

assert.deepEqual(withDateRangeBound({ from: 'a', to: 'b' }, 'from', ''), { to: 'b' },
  'clearing a bound removes it')
assert.deepEqual(withDateRangeBound(undefined, 'from', '2025-01-01'), { from: '2025-01-01' })
assert.deepEqual(withDateRangeBound('[object Object]', 'to', '2025-01-31'), { to: '2025-01-31' },
  'a non-object starting value is replaced, not spread')

// --- dateRangeToSend: what goes on the wire ----------------------------------

assert.deepEqual(dateRangeToSend({ from: '2025-01-01', to: '2025-03-31' }), { from: '2025-01-01', to: '2025-03-31' })
assert.deepEqual(dateRangeToSend({ from: '2025-01-01', to: '' }), { from: '2025-01-01' }, 'either bound may be absent')
assert.equal(dateRangeToSend({ from: '', to: null }), null, 'no bounds = omit the param (default/All)')
assert.equal(dateRangeToSend({}), null)
assert.equal(dateRangeToSend(null), null)
assert.equal(dateRangeToSend('2025-01-01'), null, 'a stray string is never sent as a date_range')

// --- collectTestValues: the editor's "Run with values" body ------------------

const specs = [
  { name: 'window', type: 'date_range', source: 'input' },
  { name: 'country', type: 'string', source: 'input' },
]
assert.deepEqual(
  collectTestValues(specs, { window: { from: '2025-01-01', to: '2025-03-31' }, country: 'Canada' }),
  { window: { from: '2025-01-01', to: '2025-03-31' }, country: 'Canada' },
)
assert.deepEqual(collectTestValues(specs, { window: { from: '', to: '' } }), {},
  'an emptied range is left out so the backend resolves the default')
assert.deepEqual(collectTestValues(specs, { window: { to: '2025-03-31' } }), { window: { to: '2025-03-31' } })

// --- dateRangeReversed -------------------------------------------------------

assert.equal(dateRangeReversed({ from: '2025-03-31', to: '2025-01-01' }), true)
assert.equal(dateRangeReversed({ from: '2025-01-01', to: '2025-03-31' }), false)
assert.equal(dateRangeReversed({ from: '2025-03-31' }), false, 'an open range is never reversed')
assert.equal(dateRangeReversed(null), false)

// --- dateRangeRunValue: a viewer run's value for the control ------------------

const withDefault = { name: 'window', type: 'date_range', default: { from: '2025-01-01', to: '2025-03-31' } }
const noDefault = { name: 'window', type: 'date_range', default: null }
assert.deepEqual(dateRangeRunValue(withDefault, { from: '2025-02-01' }), { from: '2025-02-01' })
assert.equal(dateRangeRunValue(withDefault, {}), null,
  'cleared over a default = explicit null (All); omitting it would re-apply the default')
assert.equal(dateRangeRunValue(withDefault, null), null, 'an applied All stays All on the next run')
assert.equal(dateRangeRunValue(noDefault, {}), undefined, 'no default: omit (resolves to All anyway)')
assert.equal(dateRangeRunValue({ ...withDefault, required: true }, {}), undefined,
  'required: a null would be refused, so omit and let the default apply')

// --- valueFitsParamType: what survives a type switch in the editor -------------

assert.equal(valueFitsParamType('date_range', '2025-01-01'), false)
assert.equal(valueFitsParamType('date_range', { from: '2025-01-01' }), true)
assert.equal(valueFitsParamType('string', { from: '2025-01-01' }), false)
assert.equal(valueFitsParamType('list', ['a']), true)
assert.equal(valueFitsParamType('string', null), true)

// --- testValuePlaceholder: never "[object Object]" -----------------------------

assert.equal(testValuePlaceholder('', withDefault), 'default 2025-01-01 – 2025-03-31')
assert.equal(testValuePlaceholder('', noDefault), 'empty = no rows')
assert.equal(testValuePlaceholder('where :window is null', noDefault), '(All)')
assert.equal(testValuePlaceholder('', { name: 'c', type: 'string', default: 'Canada' }), 'Canada')

console.log('queryParamsDateRange: ok')
