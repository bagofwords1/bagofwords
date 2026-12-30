// The trace modal shows how fast the planner model wrote each step's reply:
// output tokens per second of generating, the wait for the first token left out.
// Run: node tests/unit/tokensPerSecond.mjs
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { formatTokensPerSecond, tokensPerSecond } from '../../utils/tokensPerSecond.ts'

// Tokens over the time spent generating: the whole call minus the wait.
assert.equal(tokensPerSecond({ outTokens: 300, totalMs: 4000, firstTokenMs: 1000 }), 100)
assert.equal(tokensPerSecond({ outTokens: 90, totalMs: 2500, firstTokenMs: 500 }), 45)
// A longer wait for the first token does not make the model look slower.
assert.equal(
  tokensPerSecond({ outTokens: 300, totalMs: 9000, firstTokenMs: 6000 }),
  tokensPerSecond({ outTokens: 300, totalMs: 4000, firstTokenMs: 1000 }),
)

// The provider client's own measure of the writing time wins. It is there when
// the first visible token came out later than the endpoint's first one (the
// opening of an answer is held back on OpenAI-compatible endpoints), which
// made a held answer look instant and a long one several times too fast.
assert.equal(tokensPerSecond({ outTokens: 300, totalMs: 4000, firstTokenMs: 3900, generationMs: 3000 }), 100)
assert.equal(tokensPerSecond({ outTokens: 300, totalMs: 4000, firstTokenMs: 1000, generationMs: 2000 }), 150)
assert.equal(tokensPerSecond({ outTokens: 300, generationMs: 3000 }), 100, 'enough on its own')
assert.equal(tokensPerSecond({ outTokens: 300, totalMs: 4000, firstTokenMs: 1000, generationMs: 100 }), null, 'a burst is a burst')
assert.equal(tokensPerSecond({ outTokens: 300, totalMs: 4000, firstTokenMs: 1000, generationMs: null }), 100)

// No rate without every part of it.
for (const missing of [
  { outTokens: null, totalMs: 4000, firstTokenMs: 1000 },
  { outTokens: 300, totalMs: null, firstTokenMs: 1000 },
  // No first-token time (the reply did not stream): the wait cannot be told
  // from the writing, so there is no honest rate.
  { outTokens: 300, totalMs: 4000, firstTokenMs: null },
  { outTokens: 300, totalMs: 4000 },
  { outTokens: NaN, totalMs: 4000, firstTokenMs: 1000 },
  {},
]) assert.equal(tokensPerSecond(missing), null, JSON.stringify(missing))

// Too little to measure: a handful of tokens, or a reply that arrived in one burst.
assert.equal(tokensPerSecond({ outTokens: 19, totalMs: 4000, firstTokenMs: 1000 }), null, 'under 20 tokens')
assert.notEqual(tokensPerSecond({ outTokens: 20, totalMs: 4000, firstTokenMs: 1000 }), null, '20 tokens is enough')
assert.equal(tokensPerSecond({ outTokens: 300, totalMs: 1100, firstTokenMs: 1000 }), null, 'a 100 ms window')
assert.notEqual(tokensPerSecond({ outTokens: 300, totalMs: 1250, firstTokenMs: 1000 }), null, 'a 250 ms window is enough')
// Clocks that disagree never give a negative or infinite rate.
assert.equal(tokensPerSecond({ outTokens: 300, totalMs: 1000, firstTokenMs: 1000 }), null)
assert.equal(tokensPerSecond({ outTokens: 300, totalMs: 900, firstTokenMs: 1000 }), null)

// Whole numbers from 10 up, one decimal below, grouped the reader's way.
assert.equal(formatTokensPerSecond(100, 'en'), '100')
assert.equal(formatTokensPerSecond(82.4, 'en'), '82')
assert.equal(formatTokensPerSecond(9.96, 'en'), '10')
assert.equal(formatTokensPerSecond(7.25, 'en'), '7.3')
assert.equal(formatTokensPerSecond(1234.5, 'en'), '1,235')
assert.equal(formatTokensPerSecond(7.25, 'de'), '7,3')
for (const nothing of [null, undefined, NaN, Infinity]) assert.equal(formatTokensPerSecond(nothing, 'en'), '')

// The trace modal shows it per step, in the list and in the step's detail.
const trace = readFileSync(new URL('../../components/console/TraceModal.vue', import.meta.url), 'utf8')
assert.match(trace, /from '~\/utils\/tokensPerSecond'/, 'the trace uses the shared rate')
assert.match(trace, /tokensPerSecond\(\{\s*outTokens:[^}]*totalMs:\s*plannerMs[^}]*firstTokenMs:[^}]*generationMs:/, 'the rate comes from the planner call')
assert.match(trace, /data-testid="step-speed"/, 'the step detail shows the rate')
assert.match(trace, /data-testid="step-speed-short"/, 'the step list shows the rate')

// Every locale names it.
for (const locale of ['en', 'es', 'he', 'fr', 'sv', 'ar', 'ru', 'de', 'pt', 'it']) {
  const t = JSON.parse(readFileSync(new URL(`../../../locales/${locale}.json`, import.meta.url), 'utf8')).traceModal
  for (const key of ['outputSpeed', 'outputSpeedTooltip']) assert.ok(t[key], `${locale}: ${key}`)
  assert.match(t.tokensPerSecond || '', /\{rate\}/, `${locale}: tokensPerSecond`)
}
console.log('tokensPerSecond: ok')
