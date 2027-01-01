// An approval card stays up while its call still waits, whatever older server
// copy of the transcript replaces it, and goes once the server has an answer.
//
//   cd frontend && node --test tests/unit/pendingApproval.mjs
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'

import { keepPendingApproval, keepPendingApprovals } from '../../utils/pendingApproval.ts'

const confirmation = { confirmation_id: 'c1' }
const waiting = (over = {}) => ({ id: 'te1', status: 'running', confirmation, progress_stage: 'awaiting_confirmation', ...over })
const transcript = (tool_execution, over = {}) => [{
  id: 'm1', status: 'in_progress', completion_blocks: [{ id: 'b1', status: 'in_progress', tool_execution, ...over }],
}]
const cardOf = (messages) => messages[0].completion_blocks[0].tool_execution?.confirmation

test('a server copy that does not mention the approval keeps it', () => {
  for (const prev of [waiting(), waiting({ id: 'temp-1' })]) {
    const next = { id: 'te1', status: 'in_progress' }
    keepPendingApproval(prev, next)
    assert.deepEqual(next.confirmation, confirmation)
    assert.equal(next.progress_stage, 'awaiting_confirmation')
  }
})

test('an answered, finished or different call does not inherit it', () => {
  for (const next of [
    { id: 'te1', status: 'in_progress', review_state: 'approved' },
    { id: 'te1', status: 'in_progress', review_state: 'expired' },
    { id: 'te1', status: 'success' },
    { id: 'te2', status: 'in_progress' },
  ]) {
    keepPendingApproval(waiting(), next)
    assert.equal(next.confirmation, undefined)
  }
})

test('a transcript read before the tool asked keeps the card', () => {
  const fresh = transcript(undefined)
  keepPendingApprovals(transcript(waiting()), fresh)
  assert.deepEqual(cardOf(fresh), confirmation)
})

test('a transcript where the step or the run has ended drops the card', () => {
  const ended = transcript(undefined, { status: 'error' })
  const stopped = transcript(undefined)
  stopped[0].status = 'stopped'
  for (const fresh of [ended, stopped]) {
    keepPendingApprovals(transcript(waiting()), fresh)
    assert.equal(cardOf(fresh), undefined)
  }
})

// Both transcript loaders copy tool executions field by field.
test('the report page loaders keep every field the approval card reads', () => {
  const page = readFileSync(new URL('../../pages/reports/[id]/index.vue', import.meta.url), 'utf8')
  const copies = page.match(/tool_execution: b\.tool_execution \? \{[\s\S]*?\} : undefined/g) || []
  assert.ok(copies.length >= 2)
  for (const copy of copies) {
    for (const field of ['confirmation', 'progress_stage', 'review_state']) {
      assert.match(copy, new RegExp(`\\b${field}: b\\.tool_execution\\.${field}\\b`))
    }
  }
})
