// Parsing and batching for the multi-address "Invite member" field.
//
// Admins paste lists from all kinds of places: a column copied out of a
// spreadsheet (one per line), a comma/semicolon list, or an Outlook "To:" line
// (`Dana Levi <dana@acme.com>; "Avi" <avi@acme.com>`). Everything here is pure
// so it can be tested without a browser (tests/unit/inviteEmails.mjs).

/** Most addresses one batch may hold; keeps a paste of a whole directory sane. */
export const MAX_INVITE_EMAILS = 100

/** Invites sent at once. Each one awaits its own invitation email server-side. */
export const INVITE_CONCURRENCY = 3

// local@label.label[.label…]: no spaces, separators or empty domain labels.
const EMAIL_RE = /^[^\s@<>(),;:"']+@[^\s@<>(),;:"'.]+(?:\.[^\s@<>(),;:"'.]+)+$/

export function isValidEmail(value: string): boolean {
  return EMAIL_RE.test(value)
}

/** Lowercase, trimmed, without a mailto: prefix or wrapping quotes/brackets. */
export function normalizeEmail(raw: string): string {
  return raw
    .trim()
    .replace(/^mailto:/i, '')
    .replace(/^[<"'(\[]+|[>"')\].]+$/g, '')
    .trim()
    .toLowerCase()
}

/**
 * Split free text into normalized addresses, in order, without repeats.
 * `Name <addr>` keeps only the address; separators are whitespace, commas
 * and semicolons. Invalid tokens are kept (so the field can flag them).
 */
export function parseEmails(text: string): string[] {
  if (!text) return []
  // Address-book form ("Dana Levi <dana@acme.com>"): quoted display names
  // may hold commas, so drop them first, and treat words without an "@"
  // as display-name words rather than as addresses.
  const hasNamedAddresses = /<[^<>]*@[^<>]*>/.test(text)
  const cleaned = hasNamedAddresses
    ? text.replace(/"[^"]*"/g, ' ').replace(/<([^<>]+)>/g, ' $1 ')
    : text
  const out: string[] = []
  for (const token of cleaned.split(/[\s,;]+/)) {
    if (hasNamedAddresses && !token.includes('@')) continue
    const email = normalizeEmail(token)
    if (email && !out.includes(email)) out.push(email)
  }
  return out
}

/** `existing` followed by the new addresses from `text` that it lacks. */
export function mergeEmails(existing: string[], text: string): string[] {
  const out = [...existing]
  for (const email of parseEmails(text)) if (!out.includes(email)) out.push(email)
  return out
}

/**
 * Run `worker` over `items` with at most `limit` in flight. `worker` may
 * return `'stop'` to start no further items (the rest are left unvisited);
 * the returned list holds the items that were never started.
 */
export async function runPool<T>(
  items: T[],
  limit: number,
  worker: (item: T) => Promise<void | 'stop'>,
): Promise<T[]> {
  let next = 0
  let stopped = false
  const lane = async () => {
    while (!stopped && next < items.length) {
      const item = items[next++]
      if ((await worker(item)) === 'stop') stopped = true
    }
  }
  await Promise.all(Array.from({ length: Math.max(1, Math.min(limit, items.length)) }, lane))
  return items.slice(next)
}
