// How fast a model wrote one reply: output tokens per second of generating.
// The wait for the first token (queueing, reading the prompt) is left out, so
// a long prompt does not make a fast model look slow.
//
// The time spent generating is the provider client's own measure when it sent
// one (generation_ms: OpenAI-compatible endpoints, whose first visible token
// can come out later than it arrived), else the call minus the wait for the
// first token.

// Below these the number is noise: a handful of tokens, or a reply that
// arrived in one burst (a provider that buffers its stream).
const MIN_OUTPUT_TOKENS = 20
const MIN_GENERATION_MS = 250

export interface GenerationTiming {
  outTokens?: number | null
  totalMs?: number | null
  firstTokenMs?: number | null
  generationMs?: number | null
}

/** Tokens per second, or null when the call cannot give an honest rate. */
export function tokensPerSecond({ outTokens, totalMs, firstTokenMs, generationMs }: GenerationTiming): number | null {
  const window = isNumber(generationMs) ? generationMs
    : isNumber(totalMs) && isNumber(firstTokenMs) ? totalMs - firstTokenMs : null
  if (!isNumber(outTokens) || window === null) return null
  if (outTokens < MIN_OUTPUT_TOKENS || window < MIN_GENERATION_MS) return null
  return outTokens / (window / 1000)
}

const isNumber = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v)

/** "82", "7.3", "1,235": whole numbers from 10 up, one decimal below. */
export function formatTokensPerSecond(rate: number | null | undefined, locale = 'en'): string {
  if (rate === null || rate === undefined || !Number.isFinite(rate)) return ''
  return new Intl.NumberFormat(locale, { maximumFractionDigits: rate < 9.95 ? 1 : 0 }).format(rate)
}
