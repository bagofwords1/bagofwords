/**
 * Split a failed connection's message into the sentence a person needs and
 * the raw text to keep for support.
 *
 * Identity providers (Entra ID among them) answer with a JSON body, and a
 * client that passes it through produces a wall of trace ids. The part worth
 * reading is that body's description; everything else stays one click away.
 */
export function readableConnectionError(message: unknown): { summary: string; details: string } {
  const text = String(message ?? '')
  const start = text.indexOf('{')
  const end = text.lastIndexOf('}')
  if (start < 0 || end <= start) return { summary: text, details: '' }
  let body: any
  try {
    body = JSON.parse(text.slice(start, end + 1))
  } catch {
    return { summary: text, details: '' }
  }
  const described = [body?.error_description, body?.error?.message, body?.message, body?.detail].find(v => typeof v === 'string' && v.trim())
  if (!described) return { summary: text, details: '' }
  // Entra puts its code in front of the sentence and trace ids after it.
  const sentence = String(described).split(/\s+Trace ID:/)[0].replace(/^AADSTS\d+:\s*/, '').trim()
  const lead = text.slice(0, start).replace(/[:\s]+$/, '').trim()
  return { summary: lead ? `${lead}. ${sentence}` : sentence, details: text }
}
