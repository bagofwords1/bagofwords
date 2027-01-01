// What the home page's "sign in to your connectors" strip shows, as pure data.
//
// The strip lists what needs the person's own sign-in before the AI can use
// it: `sign_in` (never signed in) and `offline` (signed in, but the last check
// failed). Two kinds of entry, never an agent itself:
//   - their connectors, except one they switched off for chat;
//   - a per-user connection behind agents they can use (a Snowflake or
//     BigQuery that each person signs in to), named after the connection.
// Sign-ins are stored per connection, so one sign-in unlocks every agent on
// that connection. Entries that unlock the most agents come first; ties keep
// mail and chat first, then files, then the rest in the server's order. The
// first `chips` get a chip each; the others fold into one control with up to
// `stacked` overlapping logos and "+N".

export type StripStatus = 'connected' | 'shared' | 'service_account' | 'sign_in' | 'offline'

export const STRIP_STATUSES: readonly StripStatus[] = ['sign_in', 'offline']

// Lower comes first. A type not listed here keeps its server order after them.
const PRIORITY: Record<string, number> = {
  outlook_mail: 0,
  exchange_onprem: 0,
  gmail_mail: 0,
  teams_messages: 1,
  slack_messages: 1,
  onedrive: 2,
  google_drive: 2,
  sharepoint: 2,
}
const OTHER = 99

export function connectorType(ds: any): string {
  return String(ds?.type || ds?.connections?.[0]?.type || '')
}

export interface StripAgent { id: string; name: string }

export interface StripItem {
  key: string
  name: string
  type: string
  connector_key?: string | null
  icon_token?: string | null
  icon?: string | null
  status: 'sign_in' | 'offline'
  // Agents this sign-in unlocks.
  agents: StripAgent[]
  // What the sign-in flow and the credentials modal act on: the connector, or
  // for a connection, the first agent on it with that connection first.
  target: any
}

// Same rule as isAdminMappedIdentity (composables/useConnectionStatus.ts): an
// admin-mapped identity has nothing for the person to sign in to. Kept here so
// this file stays free of imports and runs under plain node in the unit test.
const isAdminMapped = (conn: any) => ['member_mapped', 'member_email'].includes(conn?.user_status?.auth_mode)

const isConnectorDs = (ds: any) => ds?.kind === 'connector'

const personalConnections = (ds: any): any[] =>
  (ds?.connections || []).filter((c: any) => c?.auth_policy === 'user_required' && !isAdminMapped(c))

// One connection's state for this person, or null when nothing is needed.
function connectionStatus(conn: any): StripItem['status'] | null {
  const st = conn?.user_status || {}
  if (st.has_user_credentials) return st.connection === 'offline' ? 'offline' : null
  return st.effective_auth === 'system' ? null : 'sign_in'
}

const rankOf = (type: string) => PRIORITY[type] ?? OTHER

export function stripItems(all: any[], statusOf: (ds: any) => StripStatus): StripItem[] {
  const list = all || []
  const agents = list.filter((ds) => ds && !isConnectorDs(ds))
  const agentsOn = (connIds: Set<string>): StripAgent[] =>
    agents
      .filter((a) => (a.connections || []).some((c: any) => connIds.has(c?.id)))
      .map((a) => ({ id: a.id, name: a.name }))

  const items: (StripItem & { i: number })[] = []
  const covered = new Set<string>()
  list.forEach((ds, i) => {
    if (!isConnectorDs(ds) || ds.chat_enabled === false) return
    const status = statusOf(ds)
    if (!STRIP_STATUSES.includes(status)) return
    const ids = new Set<string>(personalConnections(ds).map((c: any) => c.id).filter(Boolean))
    ids.forEach((id) => covered.add(id))
    items.push({
      key: `ds:${ds.id}`, name: ds.name, type: connectorType(ds),
      connector_key: ds.connector_key, icon_token: ds.icon_token, icon: ds.icon,
      status: status as StripItem['status'], agents: agentsOn(ids), target: ds, i,
    })
  })

  // Per-user connections behind agents that no connector above already covers.
  const byConn = new Map<string, StripItem & { i: number }>()
  agents.forEach((agent, ai) => {
    for (const conn of personalConnections(agent)) {
      if (!conn.id || covered.has(conn.id)) continue
      const status = connectionStatus(conn)
      if (!status) continue
      const found = byConn.get(conn.id)
      if (found) {
        if (!found.agents.some((a) => a.id === agent.id)) found.agents.push({ id: agent.id, name: agent.name })
        continue
      }
      const others = (agent.connections || []).filter((c: any) => c !== conn)
      byConn.set(conn.id, {
        key: `conn:${conn.id}`, name: conn.name, type: String(conn.type || ''),
        connector_key: conn.connector_key, icon_token: null, icon: null, status,
        agents: [{ id: agent.id, name: agent.name }],
        // Named after the connection, so the sign-in form says "Connect Snowflake".
        target: { ...agent, name: conn.name, type: conn.type, connections: [conn, ...others] },
        i: list.length + ai,
      })
    }
  })
  items.push(...byConn.values())

  return items
    .sort((a, b) => b.agents.length - a.agents.length || rankOf(a.type) - rankOf(b.type) || a.i - b.i)
    .map(({ i, ...item }) => item)
}

export function splitStrip(pending: any[], chips = 4, stacked = 3) {
  const rest = pending.slice(chips)
  return {
    chips: pending.slice(0, chips),
    rest,
    stacked: rest.slice(0, stacked),
    more: Math.max(0, rest.length - stacked),
  }
}

// The × on the strip is remembered per person and workspace in this browser.
export function stripDismissKey(orgId?: string | null, userId?: string | null): string | null {
  return orgId && userId ? `bow.connectorStrip.dismissed:${orgId}:${userId}` : null
}

// × means "not now", not "never": it lasts a week, and only for the entries
// that were listed when it was pressed.
export const STRIP_DISMISS_MS = 7 * 24 * 60 * 60 * 1000

export interface StripDismissal { at: number; keys: string[] }

// Anything unreadable counts as not dismissed. That includes the bare "1" that
// older versions stored: it has no date, so it would otherwise never expire.
export function parseStripDismissal(raw?: string | null): StripDismissal | null {
  try {
    const v = JSON.parse(raw || 'null')
    return typeof v?.at === 'number' && Array.isArray(v.keys) ? { at: v.at, keys: v.keys } : null
  } catch {
    return null
  }
}

export function isStripDismissed(d: StripDismissal | null, pending: Pick<StripItem, 'key'>[], now = Date.now()): boolean {
  return !!d && now - d.at < STRIP_DISMISS_MS && pending.every((it) => d.keys.includes(it.key))
}
