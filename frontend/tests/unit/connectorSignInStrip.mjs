import assert from 'node:assert/strict'

import { ref } from 'vue'

import { splitStrip, stripConnectors, stripDismissKey } from '../../utils/connectorSignInStrip.ts'

// The real status rule the connectors menu uses; its module needs Nuxt's ref.
globalThis.ref = ref
const { connectorStatus } = await import('../../composables/useConnectors.ts')

// Run: node tests/unit/connectorSignInStrip.mjs
// The home page's strip under the prompt box: the person's connectors that
// need them (never signed in, or signed out since), mail and chat first. Four
// get a chip; the rest fold into stacked logos with "+N".

const conn = (type, status) => ({ type, auth_policy: 'user_required', user_status: status })
const ds = (id, type, status) => ({
  id, type, auth_policy: 'user_required', connections: [conn(type, status)],
})
const SIGN_IN = { has_user_credentials: false }
const CONNECTED = { has_user_credentials: true }
const OFFLINE = { has_user_credentials: true, connection: 'offline' }
const FALLBACK = { has_user_credentials: false, effective_auth: 'system' }

const list = [
  ds('notion', 'mcp', SIGN_IN),
  ds('drive', 'onedrive', SIGN_IN),
  ds('teams', 'teams_messages', SIGN_IN),
  ds('linked', 'slack_messages', CONNECTED),
  ds('admin', 'gmail_mail', FALLBACK),
  ds('mail', 'outlook_mail', SIGN_IN),
  ds('exchange', 'exchange_onprem', OFFLINE),
  ds('jira', 'mcp', SIGN_IN),
  { ...ds('muted', 'outlook_mail', SIGN_IN), chat_enabled: false },
  { id: 'shared', type: 'mcp', auth_policy: 'system_only', connections: [{ type: 'mcp', auth_policy: 'system_only' }] },
]

const pending = stripConnectors(list, connectorStatus)
assert.deepEqual(pending.map((d) => d.id), ['mail', 'exchange', 'teams', 'drive', 'notion', 'jira'],
  'only sign-in and offline connectors not switched off, mail and chat first, then files, then server order')

const few = splitStrip(pending.slice(0, 3))
assert.equal(few.chips.length, 3)
assert.equal(few.rest.length, 0, 'four or fewer: no stack')

const split = splitStrip(pending)
assert.deepEqual(split.chips.map((d) => d.id), ['mail', 'exchange', 'teams', 'drive'])
assert.deepEqual(split.rest.map((d) => d.id), ['notion', 'jira'])
assert.equal(split.more, 0, 'up to three stacked logos need no +N')

const many = splitStrip([...pending, ...['a', 'b', 'c'].map((id) => ds(id, 'mcp', SIGN_IN))])
assert.equal(many.stacked.length, 3)
assert.equal(many.more, 2, 'past three stacked logos, the count shows the rest')

assert.equal(stripConnectors([], connectorStatus).length, 0)
assert.equal(stripDismissKey('org', 'user'), 'bow.connectorStrip.dismissed:org:user')
assert.equal(stripDismissKey(null, 'user'), null, 'no key until the org and user are known')

console.log('connectorSignInStrip: ok')
