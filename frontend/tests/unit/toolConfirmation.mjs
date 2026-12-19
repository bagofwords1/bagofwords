// A built-in tool reached through search shows its OWN confirmation card.
//
// With "Defer rarely used tools" on, the model calls
// call_tool({name: 'update_branding', arguments: {...}}). The block streams
// as call_tool; when the tool asks to confirm, the block must become that
// tool, or the user is shown a bare "Allow once / Always allow" prompt in
// place of the list of what would change (found live: an admin was asked to
// approve `update_branding()` without seeing a single change).
//
//   cd frontend && node --test tests/unit/toolConfirmation.mjs
import assert from 'node:assert/strict'
import { test } from 'node:test'

import { adoptBuiltinToolName } from '../../utils/toolConfirmation.ts'

const card = (over = {}) => ({ kind: 'builtin_tool', tool_name: 'update_branding', confirmation_id: 'c1', changes: [], ...over })

test('a call_tool block asked to confirm a built-in becomes that tool, with its own arguments', () => {
  const te = { id: 't1', tool_name: 'call_tool', status: 'running',
    arguments_json: { name: 'update_branding', arguments: { accent: '#0f766e', reason: 'teal' }, title: 'Updating branding' } }
  assert.equal(adoptBuiltinToolName(te, card()), true)
  assert.equal(te.tool_name, 'update_branding')
  assert.deepEqual(te.arguments_json, { accent: '#0f766e', reason: 'teal' })
  assert.equal(te.id, 't1')
})

test('it works for any built-in with a card, and without arguments', () => {
  const te = { tool_name: 'call_tool', arguments_json: { name: 'delete_list_rows' } }
  assert.equal(adoptBuiltinToolName(te, card({ tool_name: 'delete_list_rows' })), true)
  assert.equal(te.tool_name, 'delete_list_rows')
  assert.deepEqual(te.arguments_json, { name: 'delete_list_rows' })
})

test('an MCP approval keeps the generic prompt', () => {
  for (const c of [
    { kind: 'mcp_tool', tool_name: 'create_issue' },
    { kind: 'builtin_tool', tool_name: 'mcp__linear__create_issue' },
    { kind: 'builtin_tool', tool_name: 'execute_mcp' },
    { kind: 'builtin_tool', tool_name: 'call_tool' },
    { kind: 'builtin_tool', tool_name: '' },
    { kind: 'builtin_tool' },
    null,
  ]) {
    const te = { tool_name: 'call_tool', arguments_json: { name: 'x', arguments: { a: 1 } } }
    assert.equal(adoptBuiltinToolName(te, c), false, JSON.stringify(c))
    assert.equal(te.tool_name, 'call_tool')
    assert.deepEqual(te.arguments_json, { name: 'x', arguments: { a: 1 } })
  }
})

test('a block that is already a tool of its own is never renamed', () => {
  for (const name of ['update_branding', 'execute_mcp', 'mcp__linear__create_issue', 'create_artifact']) {
    const te = { tool_name: name, arguments_json: { arguments: { a: 1 } } }
    assert.equal(adoptBuiltinToolName(te, card({ tool_name: 'delete_list_rows' })), false)
    assert.equal(te.tool_name, name)
  }
  assert.equal(adoptBuiltinToolName(null, card()), false)
})
