// utils/formatNumber is the one plain-number format (decision D11). It
// replaced five local formatters; two of them ignored the app's language.
import assert from 'node:assert/strict'
import { formatNumber } from '../../utils/formatNumber.ts'

assert.equal(formatNumber(0), '0')
assert.equal(formatNumber(12345), '12,345')
assert.equal(formatNumber(1234567.891), '1,234,567.891')
assert.equal(formatNumber(0.5), '0.5')
assert.equal(formatNumber(-42), '-42')
assert.equal(formatNumber('1500'), '1,500', 'a numeric string is read as a number')
for (const nothing of [null, undefined, NaN, Infinity, 'abc']) assert.equal(formatNumber(nothing), '', String(nothing))
assert.equal(formatNumber(12345, 'de'), '12.345')
assert.notEqual(formatNumber(12345, 'fr'), '12,345', 'French does not group with a comma')
console.log('formatNumber:', formatNumber(1234567.891), '|', formatNumber(12345, 'de'), '|', formatNumber(12345, 'fr'))
