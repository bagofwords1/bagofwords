/**
 * Splits a long field description into the sentence a form shows under the
 * field and the rest, which it keeps behind "More".
 *
 * Connector schemas describe some settings in a paragraph (glob syntax,
 * indexing trade-offs). That text is worth keeping, but not at full length
 * above every input. A description that is already short is returned whole.
 */
const ABBREVIATIONS = ['e.g', 'i.e', 'etc', 'vs', 'approx', 'incl', 'no']

export function splitFieldHint(text: string | null | undefined, maxLength = 120): { lead: string; rest: string } {
  const full = String(text || '').trim()
  if (full.length <= maxLength) return { lead: full, rest: '' }
  const boundary = /[.!?](?=\s)/g
  let match: RegExpExecArray | null
  while ((match = boundary.exec(full))) {
    const end = match.index + 1
    const lead = full.slice(0, end)
    const lastWord = (lead.slice(0, -1).split(/[\s(]/).pop() || '').toLowerCase()
    // "e.g. 'Reports/2025'" and "v1.2 ..." are not sentence ends.
    if (ABBREVIATIONS.includes(lastWord) || /^[a-z]$/.test(lastWord) || /\d$/.test(lead.slice(0, -1)) && /^\s\d/.test(full.slice(end))) continue
    if (lead.length < 20) continue
    const rest = full.slice(end).trim()
    return rest ? { lead, rest } : { lead: full, rest: '' }
  }
  return { lead: full, rest: '' }
}
