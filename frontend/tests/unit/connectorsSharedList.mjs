import assert from 'node:assert/strict'

import { ref } from 'vue'

// Run: node tests/unit/connectorsSharedList.mjs
// The prompt box's connectors popover is three components: ConnectorsMenu
// (the plug button, which loads), ConnectorsList (the rows) and
// BrowseConnectorsModal. Each calls useConnectors(). When the list lived
// inside the function, every caller got its own empty list and only the one
// that called load() was filled: the plug showed its red "sign in" dot while
// the popover under it listed no connectors, so a user who had not signed in
// never saw the quick Sign in button. All callers must read one list.

const active = [
  { id: 'mail', name: 'Mail', kind: 'connector', auth_policy: 'user_required',
    connections: [{ auth_policy: 'user_required', user_status: { has_user_credentials: false } }] },
  { id: 'sales', name: 'Sales', kind: 'agent' },
]
let fetches = 0
globalThis.ref = ref
globalThis.useActiveAgents = () => ({ fetchActiveAgents: async () => { fetches += 1; return active } })
globalThis.useToast = () => ({ add: () => {} })
globalThis.useI18n = () => ({ t: (k) => k })
globalThis.useMyFetch = async () => ({ error: ref(null) })

const { useConnectors } = await import('../../composables/useConnectors.ts')

const menu = useConnectors() // ConnectorsMenu: the caller that loads
const rows = useConnectors() // ConnectorsList: renders, never loads

await menu.load()
assert.equal(fetches, 1)
assert.deepEqual(rows.connectors.value.map((d) => d.id), ['mail'],
  'the rows see the connectors the menu loaded (agents stay out)')
assert.equal(rows.connectorStatus(rows.connectors.value[0]), 'sign_in',
  'an unsigned connector reaches the rows, which show its Sign in button')

// A third caller (the Browse modal) sees the same list, so a sign-out or
// removal there is reflected in the popover without extra wiring.
assert.equal(useConnectors().connectors.value, rows.connectors.value)

console.log('connectorsSharedList: ok')
