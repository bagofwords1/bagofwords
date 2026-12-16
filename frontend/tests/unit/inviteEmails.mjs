import assert from 'node:assert/strict'
import { test } from 'node:test'

import { isValidEmail, mergeEmails, parseEmails, runPool } from '../../utils/inviteEmails.ts'

// Run: node --test tests/unit/inviteEmails.mjs
// The Invite member field takes many addresses at once, typed or pasted.

test('every common list shape yields the same normalized addresses', () => {
  const expected = ['dana@acme.com', 'avi.m@acme.co.il']
  for (const text of [
    'dana@acme.com, avi.m@acme.co.il',
    'dana@acme.com; avi.m@acme.co.il;',
    'dana@acme.com\navi.m@acme.co.il\n',            // spreadsheet column
    'dana@acme.com\tavi.m@acme.co.il',
    '  Dana@ACME.com   AVI.M@acme.co.il ',
    'Dana Levi <dana@acme.com>; "Mosh, Avi" <avi.m@acme.co.il>', // Outlook
    'mailto:dana@acme.com, <avi.m@acme.co.il>',
  ]) {
    assert.deepEqual(parseEmails(text), expected, text)
  }
})

test('a bare address next to a named one is kept', () => {
  assert.deepEqual(parseEmails('x@a.io Dana <d@a.io>'), ['x@a.io', 'd@a.io'])
})

test('repeats collapse regardless of case, invalid tokens are kept for flagging', () => {
  assert.deepEqual(parseEmails('a@b.co A@B.CO nope'), ['a@b.co', 'nope'])
  assert.equal(isValidEmail('nope'), false)
  assert.deepEqual(parseEmails(''), [])
  assert.deepEqual(parseEmails(' ,;\n '), [])
})

test('validity', () => {
  for (const ok of ['a@b.co', 'first.last+tag@sub.example.co.il', 'x_y@d-n.io']) assert.ok(isValidEmail(ok), ok)
  for (const bad of ['a@b', '@b.co', 'a@.co', 'a b@c.co', 'a@b.co.', 'a@@b.co', 'a@b.c,o']) assert.ok(!isValidEmail(bad), bad)
})

test('merging appends only addresses not already present, keeping order', () => {
  assert.deepEqual(mergeEmails(['a@b.co'], 'c@d.co, A@B.co'), ['a@b.co', 'c@d.co'])
  assert.deepEqual(mergeEmails([], ''), [])
})

test('the pool never exceeds its limit and visits every item', async () => {
  let inFlight = 0
  let peak = 0
  const seen = []
  const left = await runPool([1, 2, 3, 4, 5, 6, 7], 3, async (n) => {
    inFlight++
    peak = Math.max(peak, inFlight)
    await new Promise((r) => setTimeout(r, 1))
    seen.push(n)
    inFlight--
  })
  assert.equal(peak, 3)
  assert.deepEqual([...seen].sort(), [1, 2, 3, 4, 5, 6, 7])
  assert.deepEqual(left, [])
})

test('a worker that says stop leaves the unstarted items to the caller', async () => {
  const seen = []
  const left = await runPool(['a', 'b', 'c', 'd', 'e'], 1, async (x) => {
    seen.push(x)
    return x === 'b' ? 'stop' : undefined
  })
  assert.deepEqual(seen, ['a', 'b'])
  assert.deepEqual(left, ['c', 'd', 'e'])
})
