// What the home page's "sign in to your connectors" strip shows, as pure data.
//
// The strip lists the person's connectors that need them before the AI can
// use them: `sign_in` (never signed in) and `offline` (signed in, but the last
// check failed). A connector they switched off for chat stays out: they chose
// not to use it. Mail and chat come first, then files, then the rest in the
// order the server sent them. The first `chips` get a chip each; the others
// fold into one control with up to `stacked` overlapping logos and "+N".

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

export function stripConnectors(list: any[], statusOf: (ds: any) => StripStatus): any[] {
  return (list || [])
    .map((ds, i) => ({ ds, i, rank: PRIORITY[connectorType(ds)] ?? OTHER }))
    .filter(({ ds }) => ds?.chat_enabled !== false && STRIP_STATUSES.includes(statusOf(ds)))
    .sort((a, b) => a.rank - b.rank || a.i - b.i)
    .map(({ ds }) => ds)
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
