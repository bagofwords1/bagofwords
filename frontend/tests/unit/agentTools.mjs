import assert from 'node:assert/strict'

import { commonPolicies, filterTools, groupByConnection, myPolicyOverridden, myPolicyShown, offOnConnection, policyOptions, saveExclusively } from '../../utils/agentTools.ts'

const tool = (name, over = {}) => ({
  id: name, connection_id: 'c1', name, description: '', is_enabled: true, default_is_enabled: true,
  policy: 'allow', user_policy: null,
  allowed_policies: ['allow', 'ask', 'auto', 'deny'], my_allowed_policies: ['allow', 'ask', 'auto', 'deny'], ...over,
})
const read = tool('read_page')
const send = tool('send_mail', { allowed_policies: ['allow', 'ask', 'deny'], my_allowed_policies: ['ask', 'deny'] })
const wipe = tool('wipe_disk', { policy: 'ask', allowed_policies: ['ask', 'deny'], my_allowed_policies: ['ask', 'deny'] })

// A bulk change offers only what every selected tool can take: one tool that
// refuses the policy used to fail the whole change.
assert.deepEqual(commonPolicies([read, send, wipe], 'agent'), ['ask', 'deny'])
assert.deepEqual(commonPolicies([read, send], 'agent'), ['allow', 'ask', 'deny'])
assert.deepEqual(commonPolicies([read, send], 'mine'), ['ask', 'deny'], 'the person\'s own limits are separate')
assert.deepEqual(commonPolicies([], 'agent'), [])

// A stored value the tool no longer allows still shows, instead of a blank select.
assert.deepEqual(policyOptions({ ...wipe, policy: 'auto' }, 'agent'), ['ask', 'deny', 'auto'])

// An "allow" saved before the connection locked the tool on "ask": the select
// shows what runs get, and the overruled choice is told apart from it.
const overruled = { ...send, policy: 'ask', user_policy: 'allow', effective_policy: 'ask' }
assert.equal(myPolicyOverridden(overruled), true)
assert.equal(myPolicyShown(overruled), '', 'as everyone')
assert.deepEqual(policyOptions(overruled, 'mine'), ['ask', 'deny'])
assert.equal(myPolicyShown({ ...overruled, policy: 'allow' }), 'ask')
const own = { ...send, user_policy: 'deny', effective_policy: 'deny' }
assert.equal(myPolicyOverridden(own), false)
assert.equal(myPolicyShown(own), 'deny')
assert.equal(myPolicyOverridden({ ...send, effective_policy: 'allow' }), false, 'no choice, nothing to overrule')
assert.deepEqual(policyOptions(read, 'mine'), ['allow', 'ask', 'auto', 'deny'], 'no personal rule adds nothing')

// The agent's own "off" can be switched back; the connection's cannot.
assert.equal(offOnConnection(tool('a', { is_enabled: false })), false)
assert.equal(offOnConnection(tool('a', { is_enabled: false, default_is_enabled: false })), true)

assert.deepEqual(filterTools([read, send], ' MAIL ').map(t => t.name), ['send_mail'])
assert.deepEqual(filterTools([read, tool('x', { description: 'Reads a page' })], 'page').length, 2)
assert.equal(filterTools([read, send], '  ').length, 2)

assert.deepEqual(Object.keys(groupByConnection([read, tool('z', { connection_id: 'c2' })])), ['c1', 'c2'])

// A bulk change must wait for a save of any tool in it. Both used to be sent;
// with the bulk answer first, the older one then replaced the newer row.
{
  const busy = {}
  const sent = []
  const deferred = () => { let resolve; const promise = new Promise(r => { resolve = r }); return { promise, resolve } }
  const off = deferred()
  const row = saveExclusively(busy, [read], () => { sent.push('off'); return off.promise })
  assert.equal(await saveExclusively(busy, [read, send], async () => { sent.push('bulk') }), null)
  assert.deepEqual(busy, { read_page: true }, 'a refused save leaves the other tools free')
  assert.equal(await saveExclusively(busy, [wipe], async () => { sent.push('other'); return 1 }), 1)
  off.resolve('saved')
  assert.equal(await row, 'saved')
  assert.deepEqual([sent, busy], [['off', 'other'], {}])
  await assert.rejects(saveExclusively(busy, [read], async () => { throw new Error('down') }))
  assert.deepEqual(busy, {}, 'a failure frees the tool')
}
