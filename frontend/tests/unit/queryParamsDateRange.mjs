import assert from 'node:assert/strict'

import {
  dateInputValue, withDateRangeBound, dateRangeToSend, collectTestValues,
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
assert.deepEqual(edited, { from: '2025-11-01T00:00:00Z', to: '2025-12-31' },
  'the untouched bound keeps its original wire value (no truncation to a date)')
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

console.log('queryParamsDateRange: ok')
