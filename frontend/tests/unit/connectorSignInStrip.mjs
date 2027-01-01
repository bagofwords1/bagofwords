import assert from 'node:assert/strict'

import { ref } from 'vue'

import {
  isStripDismissed, parseStripDismissal, splitStrip, stripItems, stripDismissKey, STRIP_DISMISS_MS,
} from '../../utils/connectorSignInStrip.ts'

// The real status rule the connectors menu uses; its module needs Nuxt's ref.
globalThis.ref = ref
const { connectorStatus } = await import('../../composables/useConnectors.ts')

// Run: node tests/unit/connectorSignInStrip.mjs
// The home page's strip under the prompt box: what needs this person's own
// sign-in (never signed in, or signed out since). Entries that unlock the most
// agents come first, then mail and chat, then files. Four get a chip; the rest
// fold into stacked logos with "+N".

const conn = (id, type, status) => ({ id: `c-${id}`, name: id, type, auth_policy: 'user_required', user_status: status })
const ds = (id, type, status) => ({
  id, name: id, kind: 'connector', type, auth_policy: 'user_required', connections: [conn(id, type, status)],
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
  { id: 'shared', kind: 'connector', type: 'mcp', auth_policy: 'system_only', connections: [{ type: 'mcp', auth_policy: 'system_only' }] },
]

const ids = (items) => items.map((it) => it.key.replace(/^(ds|conn):/, ''))

const pending = stripItems(list, connectorStatus)
assert.deepEqual(ids(pending), ['mail', 'exchange', 'teams', 'drive', 'notion', 'jira'],
  'with no agents: only sign-in and offline connectors not switched off, mail and chat first, then files, then server order')
assert.equal(pending[1].status, 'offline')
assert.equal(pending[0].target, list.find((d) => d.id === 'mail'), 'a connector signs in through itself')

// Agents: a per-user Snowflake behind three agents, one of which also uses
// Jira's connection; an agent whose warehouse falls back to the service
// account; an admin-mapped identity. Agents themselves never get an entry.
const snow = conn('snowflake', 'snowflake', SIGN_IN)
const jiraConn = list.find((d) => d.id === 'jira').connections[0]
const agent = (id, ...connections) => ({ id, name: `Agent ${id}`, kind: 'agent', connections })
const withAgents = [
  ...list,
  agent('revenue', snow),
  agent('churn', snow, jiraConn),
  agent('finance', snow),
  agent('ops', conn('warehouse', 'postgresql', FALLBACK)),
  agent('mapped', conn('mapped', 'bigquery', { has_user_credentials: false, auth_mode: 'member_mapped' })),
  agent('signed', conn('bq', 'bigquery', CONNECTED)),
]
const ranked = stripItems(withAgents, connectorStatus)
assert.deepEqual(ids(ranked), ['c-snowflake', 'jira', 'mail', 'exchange', 'teams', 'drive', 'notion'],
  'most agents unlocked first; ties keep mail, chat, files, then server order; no entry per agent')
const snowItem = ranked[0]
assert.equal(snowItem.name, 'snowflake', 'named after the connection')
assert.deepEqual(snowItem.agents.map((a) => a.id), ['revenue', 'churn', 'finance'])
assert.equal(snowItem.target.id, 'revenue', 'signs in through the first agent on it')
assert.equal(snowItem.target.connections[0], snow, 'with that connection first, for the sign-in flow and the modal')
assert.equal(snowItem.target.type, 'snowflake')
assert.equal(snowItem.target.name, 'snowflake', 'the sign-in form names the connection, not the agent')
assert.deepEqual(ranked[1].agents.map((a) => a.id), ['churn'], "a connector's count includes agents on its connection")
assert.equal(ranked.filter((it) => it.key === 'conn:c-jira').length, 0, 'a connection a connector covers is listed once, as the connector')

const few = splitStrip(pending.slice(0, 3))
assert.equal(few.chips.length, 3)
assert.equal(few.rest.length, 0, 'four or fewer: no stack')

const split = splitStrip(pending)
assert.deepEqual(ids(split.chips), ['mail', 'exchange', 'teams', 'drive'])
assert.deepEqual(ids(split.rest), ['notion', 'jira'])
assert.equal(split.more, 0, 'up to three stacked logos need no +N')

const many = splitStrip([...pending, ...['a', 'b', 'c'].map((id) => ds(id, 'mcp', SIGN_IN))])
assert.equal(many.stacked.length, 3)
assert.equal(many.more, 2, 'past three stacked logos, the count shows the rest')

assert.equal(stripItems([], connectorStatus).length, 0)
assert.equal(stripItems(null, connectorStatus).length, 0)
assert.equal(stripDismissKey('org', 'user'), 'bow.connectorStrip.dismissed:org:user')
assert.equal(stripDismissKey(null, 'user'), null, 'no key until the org and user are known')

// × lasts a week, and only for what was listed when it was pressed.
const at = 1_000_000
const dismissal = parseStripDismissal(JSON.stringify({ at, keys: ['ds:mail', 'conn:pbi'] }))
const listed = [{ key: 'ds:mail' }, { key: 'conn:pbi' }]
assert.equal(isStripDismissed(dismissal, listed, at), true)
assert.equal(isStripDismissed(dismissal, [listed[0]], at), true, 'signing in to one elsewhere does not bring it back')
assert.equal(isStripDismissed(dismissal, listed, at + STRIP_DISMISS_MS - 1), true)
assert.equal(isStripDismissed(dismissal, listed, at + STRIP_DISMISS_MS), false, 'back after a week')
assert.equal(isStripDismissed(dismissal, [...listed, { key: 'ds:drive' }], at), false, 'back when something new needs a sign-in')
for (const raw of [null, '', '1', 'not json', '{"at":1}']) {
  assert.equal(isStripDismissed(parseStripDismissal(raw), listed, at), false, `not dismissed by ${raw}`)
}

console.log('connectorSignInStrip: ok')
