import assert from 'node:assert/strict'

import { createBlockSourceMemo } from '../../composables/useCitations.ts'
import { describeDataOutput } from '../../composables/useRunActivity.ts'

// Run: node tests/unit/citationSourceMemo.mjs
//
// A figure ({{show:…}}) and a citation chip read their result through the
// memoized source of its block: `source.toolExecution`. That must always be the
// tool execution the block holds NOW. A live run replaces it (block.upsert
// swaps in the server's copy; on PostgreSQL that copy lands after
// tool.finished) and then patches the copy it holds (visualization.refined
// clears `viz_pending`). A source still holding the replaced object kept the
// figure on its loading outline until its 12 s cap
// (docs/feedback-loops/figure-wait-stale-source.md).

const VIZ = '11111111-aaaa-bbbb-cccc-111111111111'
const rows = [{ country: 'USA', revenue: 523 }, { country: 'Canada', revenue: 303 }]

function te(overrides = {}) {
  return {
    id: 'te-1',
    tool_name: 'create_data',
    status: 'success',
    created_step_id: 'step-1',
    arguments_json: { title: 'Revenue by country' },
    result_json: { created_visualization_ids: [VIZ], data_model: { type: 'bar_chart' }, viz_pending: true, data: { rows } },
    ...overrides,
  }
}

let n = 0
for (const replace of [
  // The server's copy of the same execution, as block.upsert delivers it.
  (block) => { block.tool_execution = te() },
  // ... with the created step attached (what a reload serves).
  (block) => { block.tool_execution = te({ created_step: { id: 'step-1', data: { rows } } }) },
  // ... carrying a different status first, then settling on the same one.
  (block) => { block.tool_execution = te({ status: 'running' }) },
]) {
  n += 1
  const sourcesOf = createBlockSourceMemo(describeDataOutput)
  const block = { id: 'b1', tool_execution: te() }
  const [before] = sourcesOf(block)
  assert.equal(before.toolExecution, block.tool_execution, `case ${n}: the source holds the block's execution`)

  replace(block)
  if (block.tool_execution.status !== 'success') {
    sourcesOf(block)
    block.tool_execution.status = 'success'
  }
  // visualization.refined patches the execution the block holds now.
  const rj = { ...block.tool_execution.result_json }
  delete rj.viz_pending
  block.tool_execution.result_json = rj

  const [after] = sourcesOf(block)
  assert.equal(after.toolExecution, block.tool_execution, `case ${n}: the source follows a replaced execution`)
  assert.equal(after.toolExecution.result_json.viz_pending, undefined, `case ${n}: the figure sees the refinement`)
}

// Unchanged block: the same source object back (no re-describe per token).
{
  const sourcesOf = createBlockSourceMemo(describeDataOutput)
  const block = { id: 'b2', tool_execution: te({ id: 'te-2' }) }
  const [a] = sourcesOf(block)
  const [b] = sourcesOf(block)
  assert.equal(a, b, 'an unchanged block keeps its memoized source')
}

console.log('citationSourceMemo: ok')
