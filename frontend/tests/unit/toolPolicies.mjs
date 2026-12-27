import assert from 'node:assert/strict'

import { canAlwaysAllow, legacyPolicyOptions, policyOptionsFor, policyOptionsForAll } from '../../utils/toolPolicies.ts'
import { hasConnectionTools, hasNativeActions } from '../../utils/toolConnections.ts'

// The backend's list wins: the UI no longer encodes which effect allows what.
assert.deepEqual(
  policyOptionsFor({ name: 'send_email', effect: 'external', allowed_policies: ['allow', 'ask', 'auto', 'deny'] }),
  ['allow', 'ask', 'auto', 'deny'],
  'an external tool offers auto when the backend says so',
)
assert.deepEqual(
  policyOptionsFor({ name: 'delete_board', effect: 'destructive', allowed_policies: ['ask', 'deny'] }),
  ['ask', 'deny'],
  'a narrower backend list is not widened by the local rule',
)

// The admin's choices and the user's own are separate lists.
const row = { name: 'post_message', allowed_policies: ['allow', 'ask', 'auto', 'deny'], my_allowed_policies: ['ask', 'deny'] }
assert.deepEqual(policyOptionsFor(row, { mine: true }), ['ask', 'deny'])
assert.deepEqual(policyOptionsFor(row), ['allow', 'ask', 'auto', 'deny'])
assert.deepEqual(
  policyOptionsFor({ allowed_policies: ['ask', 'deny'] }, { mine: true }),
  ['ask', 'deny'],
  'without a list of the user\'s own, the admin list is the ceiling',
)

// Rows from a server that sends no list (or an empty one) keep a local rule.
assert.deepEqual(policyOptionsFor({ name: 'find_artist' }), ['allow', 'ask', 'auto', 'deny'])
assert.deepEqual(policyOptionsFor({ name: 'find_artist', allowed_policies: [] }), ['allow', 'ask', 'auto', 'deny'])
assert.deepEqual(policyOptionsFor(null), ['allow', 'ask', 'auto', 'deny'])
assert.deepEqual(policyOptionsFor({ name: 'delete_item', effect: 'destructive' }), ['ask', 'auto', 'deny'], 'destructive never offers allow')
assert.deepEqual(
  policyOptionsFor({ name: 'execute_shell' }, { connectionType: 'remote_ssh' }),
  ['allow', 'ask', 'deny'],
  'a remote shell has no automatic review',
)
assert.deepEqual(legacyPolicyOptions({ name: 'execute_shell' }, 'mcp'), ['allow', 'ask', 'auto', 'deny'], 'only on a remote SSH server')

// A bulk menu offers what at least one selected tool may take, in a fixed order.
assert.deepEqual(
  policyOptionsForAll([{ allowed_policies: ['ask', 'deny'] }, { allowed_policies: ['deny', 'auto', 'allow'] }]),
  ['allow', 'ask', 'auto', 'deny'],
)
assert.deepEqual(policyOptionsForAll([{ allowed_policies: ['ask', 'deny'] }, { allowed_policies: ['ask', 'auto', 'deny'] }]), ['ask', 'auto', 'deny'])
assert.deepEqual(policyOptionsForAll([]), [])

// "Always allow" on an approval card: the card's list decides; the old rule
// only when the card carries none.
assert.equal(canAlwaysAllow(['ask', 'auto', 'deny'], true), false, 'no allow in the list: not offered')
assert.equal(canAlwaysAllow(['allow', 'ask', 'deny'], false), true)
assert.equal(canAlwaysAllow(undefined, true), true, 'no list: the old rule')
assert.equal(canAlwaysAllow(undefined, false), false)
assert.equal(canAlwaysAllow([], false), false, 'an empty list is no list')

// GitLab is a built-in connector with actions: it has a Tools tab and panel.
for (const type of ['mcp', 'custom_api', 'remote_ssh', 'remote_smb', 'outlook_mail', 'teams_messages', 'exchange_onprem', 'gitlab']) {
  assert.equal(hasConnectionTools(type), true, type)
}
assert.equal(hasConnectionTools('postgresql'), false)
assert.equal(hasConnectionTools(undefined), false)
assert.equal(hasNativeActions('gitlab'), true)
assert.equal(hasNativeActions('mcp'), false)

console.log('toolPolicies: ok')
