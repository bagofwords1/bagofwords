// The trace tells a run waiting for a person's approval from one that is
// working: both are "in_progress" on the server.
//
//   cd frontend && node --test tests/unit/traceStatus.mjs
import assert from 'node:assert/strict'
import { readFileSync, readdirSync } from 'node:fs'
import { test } from 'node:test'

import { AWAITING_APPROVAL, traceBlockStatus, traceTurnStatus } from '../../utils/traceStatus.ts'

const block = (status, review_state) => ({ status, tool_execution: { review_state } })

test('a running step is waiting only while its review is pending', () => {
  assert.equal(traceBlockStatus(block('in_progress', 'pending')), AWAITING_APPROVAL)
  for (const answered of ['approved', 'denied', 'expired', null, undefined]) {
    assert.equal(traceBlockStatus(block('in_progress', answered)), 'in_progress')
  }
  assert.equal(traceBlockStatus({ status: 'in_progress' }), 'in_progress')
})

test('a finished step keeps its own status', () => {
  for (const status of ['completed', 'success', 'error']) {
    assert.equal(traceBlockStatus(block(status, 'pending')), status)
  }
})

test('a turn is waiting when any of its steps is, and only while it runs', () => {
  const steps = [block('completed'), block('in_progress', 'pending')]
  assert.equal(traceTurnStatus({ status: 'in_progress', completion_blocks: steps }), AWAITING_APPROVAL)
  assert.equal(traceTurnStatus({ status: 'in_progress', completion_blocks: [block('in_progress')] }), 'in_progress')
  assert.equal(traceTurnStatus({ status: 'in_progress' }), 'in_progress')
  assert.equal(traceTurnStatus({ status: 'sigkill', completion_blocks: steps }), 'sigkill')
})

test('every language has the waiting labels', () => {
  const dir = new URL('../../../locales/', import.meta.url)
  for (const file of readdirSync(dir).filter((f) => f.endsWith('.json'))) {
    const messages = JSON.parse(readFileSync(new URL(file, dir), 'utf8'))
    assert.ok(messages.traceModal.awaitingApproval, file)
    for (const key of ['review', 'waitingReview', 'reviewNote']) assert.ok(messages.tools.createBroadcast[key], `${file} ${key}`)
  }
})
