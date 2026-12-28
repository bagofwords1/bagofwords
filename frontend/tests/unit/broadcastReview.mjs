// A broadcast card stays open until someone answers it, so it must know when
// its samples are no longer the ones that would be sent.
//
//   cd frontend && node --test tests/unit/broadcastReview.mjs
import assert from 'node:assert/strict'
import { readFileSync, readdirSync } from 'node:fs'
import { test } from 'node:test'

import { broadcastReviewPhase } from '../../utils/broadcastReview.ts'

const run = (status) => ({ id: 'r1', version: 2, status })

test('the newest samples of the current version can be approved', () => {
  assert.equal(broadcastReviewPhase(run('sampled'), 'r1', 2), 'review')
})

test('a card with replaced or outdated samples is closed', () => {
  assert.equal(broadcastReviewPhase(run('sampled'), 'r2', 2), 'closed')
  assert.equal(broadcastReviewPhase(run('sampled'), 'r1', 3), 'closed')
  assert.equal(broadcastReviewPhase(run('sampled')), 'closed')
  for (const status of ['cancelled', 'expired', 'something_new']) assert.equal(broadcastReviewPhase(run(status), 'r1', 2), 'closed')
})

test('after approval the card follows its own run, also when newer samples exist', () => {
  const after = { waiting_approval: 'waiting', approved: 'scheduled', writing: 'sending', sending: 'sending',
    sent: 'sent', partially_sent: 'sent', failed: 'failed' }
  for (const [status, phase] of Object.entries(after)) assert.equal(broadcastReviewPhase(run(status), 'r2', 3), phase)
})

test('nothing is offered before the state is known', () => {
  assert.equal(broadcastReviewPhase(null, 'r1', 2), 'loading')
})

test('every language has the card texts, and the prompt keeps its parts', () => {
  const dir = new URL('../../../locales/', import.meta.url)
  for (const file of readdirSync(dir).filter((f) => f.endsWith('.json'))) {
    const texts = JSON.parse(readFileSync(new URL(file, dir), 'utf8')).tools.createBroadcast
    for (const key of ['review', 'waitingReview', 'reviewNote', 'prepared', 'closed', 'closedNote']) assert.ok(texts[key], `${file} ${key}`)
    for (const part of ['{title}', '{feedback}']) assert.ok(texts.changesPrompt.includes(part), `${file} ${part}`)
  }
})
