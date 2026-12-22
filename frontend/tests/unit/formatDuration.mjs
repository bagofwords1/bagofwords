// utils/formatDuration is the one duration format (decision D11). It replaced
// some thirty local formatters that wrote the same length as "1.5s", "1500ms",
// "1.5 s", "0.0m" or "2m 05s" depending on the screen.
import assert from 'node:assert/strict'
import { formatDurationMs, formatDurationSeconds } from '../../utils/formatDuration.ts'

const en = (ms) => formatDurationMs(ms, 'en')
for (const [ms, want] of [
  [0, '0s'], [0.4, '0ms'], [350, '350ms'], [999, '999ms'], [999.6, '1,000ms'],
  [1000, '1s'], [1040, '1s'], [1050, '1.1s'], [1500, '1.5s'], [3000, '3s'], [9940, '9.9s'], [9960, '10s'],
  [10_000, '10s'], [12_345, '12s'], [59_999, '59s'],
  [60_000, '1m 0s'], [65_000, '1m 5s'], [125_400, '2m 5s'], [3_599_999, '59m 59s'],
  [3_600_000, '1h 0m'], [3_900_000, '1h 5m'], [90_061_000, '25h 1m'],
  [-5, '0s'],
]) assert.equal(en(ms), want, `${ms} ms`)

for (const nothing of [null, undefined, NaN, Infinity, 'abc']) assert.equal(en(nothing), '', String(nothing))
assert.equal(en('1500'), '1.5s', 'a numeric string is read as a number')

assert.equal(formatDurationSeconds(1.5, 'en'), '1.5s')
assert.equal(formatDurationSeconds(42, 'en'), '42s')
assert.equal(formatDurationSeconds(125, 'en'), '2m 5s')
assert.equal(formatDurationSeconds(7500, 'en'), '2h 5m')
assert.equal(formatDurationSeconds(0, 'en'), '0s')
assert.equal(formatDurationSeconds(null, 'en'), '')
assert.equal(formatDurationSeconds(undefined), '')

// The unit letters follow the locale; the numbers and the shape do not change.
for (const locale of ['en', 'es', 'he', 'fr', 'sv', 'ar', 'ru', 'de', 'pt', 'it']) {
  const out = formatDurationMs(125_000, locale)
  assert.ok(out.length > 0 && out.split(' ').length >= 2, `${locale}: ${out}`)
  assert.notEqual(formatDurationMs(1500, locale), '', locale)
}
assert.notEqual(formatDurationMs(125_000, 'ru'), formatDurationMs(125_000, 'en'), 'Russian uses its own unit letters')
console.log('formatDuration:', en(350), en(1500), en(45_000), en(125_000), en(3_900_000), '|', formatDurationMs(125_000, 'he'), '|', formatDurationMs(125_000, 'de'))
