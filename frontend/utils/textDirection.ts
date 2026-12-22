// Text-direction helpers shared by chat markdown (useMarkdownAutoDir), user
// prompt bubbles (InstructionText / reports page) and the instruction
// editor/viewer.
//
// Two strategies live here:
//   - firstStrongDir: what the browser's `dir="auto"` does (first strong
//     character wins). Used where the text is short and typed by the user.
//   - word voting (countDirWords / decideDir): count words by their first
//     strong character and let the majority win. Hebrew/Arabic analysis
//     answers routinely open with a Latin token — a metric name, a table, a
//     bolded English term — which flips a first-strong resolver to LTR even
//     when the rest of the sentence is RTL prose.

export type TextDir = 'rtl' | 'ltr'

const RTL_CHAR = /[֐-ࣿיִ-﷿ﹰ-ﻼ]/
const LTR_CHAR = /[A-Za-zÀ-ɏ]/
// A word that opens with a digit, sign or currency symbol is a quantity
// ("1.2M", "$118", "-5%", "2024", "(5%)"), not prose. Its unit letters must
// not vote, or a Hebrew list of amounts reads as English. Opening brackets and
// quotes are skipped first: "(אלטרנטיבי)" is a Hebrew word, "(5%)" a quantity.
const QUANTITY_START = /^[\p{N}\p{Sc}+\-−±~≈<>]/u
const LEADING_OPENERS = /^[(\[{"'«“„‘‚]+/u

// RTL wins below 50%: RTL prose embeds far more Latin identifiers, acronyms
// and URLs than the reverse, so mostly-Latin text with a stray RTL word stays
// LTR while Hebrew text with several English terms stays RTL.
export const RTL_WORD_THRESHOLD = 0.4
// A list or table aggregates many short items (names, units,
// statuses) whose script says little about the block, so it keeps the
// answer's direction and only leaves it when its text is almost entirely the
// other script: less than 15% RTL words in an RTL answer, more than 85% in an
// LTR one.
export const CONTAINER_MINORITY_SHARE = 0.15
// Blocks this short carry too little text to vote ("Summary", "Active",
// "**MRR**" mid-stream): they follow the surrounding direction.
export const SHORT_BLOCK_WORDS = 3
// A list or table needs more text before it may leave the surrounding
// direction — a table's English header row, or a list's first two Latin
// items, arrive before the Hebrew rows while streaming.
export const SHORT_CONTAINER_WORDS = 8

export function firstStrongDir(text: string): TextDir | null {
  if (!text) return null
  for (const ch of text) {
    if (RTL_CHAR.test(ch)) return 'rtl'
    if (LTR_CHAR.test(ch)) return 'ltr'
  }
  return null
}

export function wordDir(word: string): TextDir | null {
  const core = (word || '').replace(LEADING_OPENERS, '')
  if (!core || QUANTITY_START.test(core)) return null
  return firstStrongDir(core)
}

export interface DirCounts { rtl: number; ltr: number }

export function countDirWords(text: string, into: DirCounts = { rtl: 0, ltr: 0 }): DirCounts {
  if (!text) return into
  for (const word of text.split(/\s+/)) {
    const d = wordDir(word)
    if (d === 'rtl') into.rtl++
    else if (d === 'ltr') into.ltr++
  }
  return into
}

export interface DecideOptions {
  /** Direction of the surrounding content, if any. */
  context?: TextDir | null
  /** List / table: keeps the context unless almost all the other script. */
  container?: boolean
  /** Word count at or below which the block follows the context. */
  minWords?: number
}

// The direction a block should take given its word counts. Returns null only
// when there is neither text to vote nor a context to inherit.
export function decideDir(counts: DirCounts, opts: DecideOptions = {}): TextDir | null {
  const { context = null, container = false } = opts
  const minWords = opts.minWords ?? (container ? SHORT_CONTAINER_WORDS : SHORT_BLOCK_WORDS)
  const total = counts.rtl + counts.ltr
  if (total === 0) return context
  if (context && total <= minWords) return context
  const share = counts.rtl / total
  if (container && context === 'rtl') return share >= CONTAINER_MINORITY_SHARE ? 'rtl' : 'ltr'
  if (container && context === 'ltr') return share > 1 - CONTAINER_MINORITY_SHARE ? 'rtl' : 'ltr'
  return share >= RTL_WORD_THRESHOLD ? 'rtl' : 'ltr'
}

// A value that is only a signed number ("+12%", "-2.1%", "−5", "+1.2M").
// In an RTL paragraph the bidi algorithm resolves the sign by its RTL
// surroundings and draws it after the digits ("12%+"), so these must be laid
// out LTR even inside RTL tables.
const SIGNED_NUMBER = /^[+\-\u2212\u00B1]\s?\p{Sc}?\d[\d.,]*\s?[%\u2030A-Za-z]{0,3}$/u

export function isSignedNumber(text: string | null | undefined): boolean {
  return SIGNED_NUMBER.test((text || '').trim())
}

/** Dominant direction of a plain string (no context). */
export function dominantTextDir(text: string | null | undefined): TextDir | null {
  return decideDir(countDirWords(text || ''))
}

// ─── Direction for a whole rendered document ─────────────────────────────────
// One algorithm for every surface that renders blocks of user/model text: the
// chat markdown observer (DOM), the instruction read view (markdown-it tokens)
// and the instruction editor (ProseMirror nodes). Each builds this small tree
// of its blocks and applies the result its own way, so the three can never
// disagree about which way a block reads.

export type DirNodeKind = 'list' | 'item' | 'table' | 'row' | 'cell' | 'quote' | 'block'

export interface DirNode<R = unknown> {
  kind: DirNodeKind
  /** Word counts of the node's prose, code excluded, nested blocks included. */
  counts: DirCounts
  /** Plain text, needed for cells only (signed-number check). */
  text?: string
  children: DirNode<R>[]
  /** The caller's handle (an element, a token, a node position). */
  ref: R
  /** Set by resolveDirTree. */
  dir?: TextDir | null
  /** Set by resolveDirTree: a cell holding only "+12%" laid out LTR in an RTL table. */
  signedNumber?: boolean
}

// Below this many voting words a document has no reliable direction yet.
export const ROOT_MIN_WORDS = 4

export interface ResolveOptions {
  /** Saved response language: authoritative for the document and containers. */
  direction?: TextDir | null
  /** A strong prior, e.g. the direction of the question a reply answers. The
   *  document keeps it unless its text is almost entirely the other script. */
  hint?: TextDir | null
  /** A weak prior (the UI direction), used only while the text is too short. */
  fallback?: TextDir | null
  /** The content is complete (an instruction, a note, a finished render), not
   *  a reply still streaming in. Lists and tables then decide from 4 words
   *  instead of 8: the higher bar only exists so a table's header row, which
   *  arrives before its rows, doesn't flip the table mid-stream. */
  settled?: boolean
}

/**
 * Decide a direction for every node, top-down:
 *  - the document votes once (with the hint as a sticky prior);
 *  - paragraphs, headings and quotes vote on their own words, and blocks of
 *    three words or fewer follow the surrounding direction ("Summary");
 *  - a list or table keeps the surrounding direction unless almost entirely
 *    the other script;
 *  - every item follows its list; an item's own paragraph follows the item;
 *  - rows and cells follow their table; a signed number in an RTL table is
 *    laid out LTR (flagged so the caller keeps it right-aligned).
 * Returns the document direction.
 */
export function resolveDirTree<R>(roots: DirNode<R>[], docCounts: DirCounts, opts: ResolveOptions = {}): TextDir | null {
  const total = docCounts.rtl + docCounts.ltr
  const docDir = opts.direction ?? (opts.hint
    ? decideDir(docCounts, { context: opts.hint, container: true })
    : total < ROOT_MIN_WORDS
      ? (opts.fallback ?? decideDir(docCounts))
      : decideDir(docCounts))

  const visit = (node: DirNode<R>, parent: DirNode<R> | null, context: TextDir | null, tableDir: TextDir | null) => {
    let dir: TextDir | null
    node.signedNumber = false
    switch (node.kind) {
      case 'item':
        // One list has one marker edge. Names or quoted English in a Hebrew
        // item must not move just that bullet to the opposite side.
        dir = context
        break
      case 'row':
        dir = tableDir ?? context
        break
      case 'cell':
        dir = tableDir ?? context
        if (dir === 'rtl' && isSignedNumber(node.text)) {
          dir = 'ltr'
          node.signedNumber = true
        }
        break
      case 'list':
      case 'table':
        dir = opts.direction ? context : decideDir(node.counts, { context, container: true, minWords: opts.settled ? SHORT_BLOCK_WORDS : undefined })
        break
      default: // block, quote
        dir = parent?.kind === 'item' && node.kind === 'block'
          ? context
          : decideDir(node.counts, { context, container: !!opts.direction, minWords: SHORT_BLOCK_WORDS })
    }
    node.dir = dir
    const nextTable = node.kind === 'table' ? dir : tableDir
    for (const child of node.children) visit(child, node, dir ?? context, nextTable)
  }
  for (const root of roots) visit(root, null, docDir, null)
  return docDir
}

// ─── Direction for a whole chat message ──────────────────────────────────────
// A reply is one message even when tool calls split it into several rendered
// blocks. Deciding per block let a block holding only a table of English
// names (or SQL column headers) flip LTR inside a Hebrew answer, and let the
// saved response language override text that was plainly the other script.
// The message decides once, from its prose, and every block, table, list and
// tool card in it takes that direction.

export interface MarkdownDirCounts {
  /** Paragraphs, headings and quotes: the sentences the model wrote. */
  prose: DirCounts
  /** List items: often names and short labels. */
  lists: DirCounts
  /** Table rows: data (names, column headers), the weakest signal. */
  tables: DirCounts
}

const FENCE_LINE = /^\s{0,3}(```|~~~)/
const LIST_LINE = /^\s*(?:[-*+]|\d+[.)])\s+/
const TABLE_LINE = /^\s*\|/

function addCounts(into: DirCounts, from: DirCounts): DirCounts {
  into.rtl += from.rtl
  into.ltr += from.ltr
  return into
}

/**
 * Word counts of markdown source, split by the kind of line they sit on. Code
 * (fenced blocks — an unclosed fence while streaming — and inline spans), link
 * targets, URLs and HTML tags don't vote: they are identifiers, not prose.
 */
export function markdownDirCounts(markdown: string | null | undefined): MarkdownDirCounts {
  const out: MarkdownDirCounts = {
    prose: { rtl: 0, ltr: 0 },
    lists: { rtl: 0, ltr: 0 },
    tables: { rtl: 0, ltr: 0 },
  }
  let inFence = false
  for (const raw of (markdown || '').split('\n')) {
    if (FENCE_LINE.test(raw)) { inFence = !inFence; continue }
    if (inFence) continue
    const line = raw
      .replace(/`[^`\n]*`?/g, ' ')
      .replace(/!?\[([^\]]*)\]\([^)]*\)?/g, '$1')
      .replace(/\bhttps?:\/\/\S+/g, ' ')
      .replace(/<[^>]*>/g, ' ')
    const bucket = TABLE_LINE.test(line) || (line.match(/\|/g) || []).length >= 2
      ? out.tables
      : LIST_LINE.test(line) ? out.lists : out.prose
    countDirWords(line, bucket)
  }
  return out
}

/**
 * The counts a message votes with: its prose when there is enough of it,
 * otherwise prose and lists, and only as a last resort the tables too.
 */
export function messageDirCounts(texts: Array<string | null | undefined>): MarkdownDirCounts {
  const out: MarkdownDirCounts = { prose: { rtl: 0, ltr: 0 }, lists: { rtl: 0, ltr: 0 }, tables: { rtl: 0, ltr: 0 } }
  for (const text of texts) {
    const c = markdownDirCounts(text)
    addCounts(out.prose, c.prose)
    addCounts(out.lists, c.lists)
    addCounts(out.tables, c.tables)
  }
  return out
}

export function messageVoteCounts(texts: Array<string | null | undefined>): DirCounts {
  const { prose, lists, tables } = messageDirCounts(texts)
  const total = (c: DirCounts) => c.rtl + c.ltr
  if (total(prose) >= ROOT_MIN_WORDS) return prose
  const withLists = addCounts({ ...prose }, lists)
  if (total(withLists) >= ROOT_MIN_WORDS) return withLists
  return addCounts(withLists, tables)
}

export interface MessageDirInput {
  /** Markdown of every visible answer block in the message (not reasoning). */
  texts: Array<string | null | undefined>
  /** Direction of the saved response language, once the server announced it. */
  saved?: TextDir | null
  /** Direction of the question the message answers. */
  question?: TextDir | null
  /** The UI direction: used only when there is neither a prior nor text. */
  fallback?: TextDir | null
}

// An LTR prior gives way once RTL words are the majority of the prose. LTR
// prose rarely carries RTL words, so a majority means the model wrote RTL.
export const MESSAGE_RTL_MAJORITY = 0.5

/**
 * One direction for a chat message.
 *  - The prior is the saved response language, else the question's direction.
 *    It holds until the prose has more than a sentence's worth of words
 *    (SHORT_CONTAINER_WORDS), so a Hebrew answer neither opens LTR on
 *    "**Revenue**" nor flips while its first English stretch streams in.
 *  - After that the prose (never lists or tables: names and data say nothing
 *    about the answer's language) can overrule it, leaning RTL both ways because RTL
 *    prose embeds Latin identifiers and the reverse is rare: an RTL prior
 *    turns LTR only when the prose is almost entirely Latin; an LTR prior
 *    turns RTL once RTL words are the majority. So a saved language that
 *    disagrees with plainly Hebrew prose loses.
 *  - Without a prior, the prose votes once it has a few words; before that
 *    the UI direction stands in.
 */
export function decideMessageDir(input: MessageDirInput): TextDir {
  const prior = input.saved ?? input.question ?? null
  if (prior) {
    // Only sentences can overrule a prior: a list of names or a table of data
    // says nothing about the language the answer is written in.
    const prose = messageDirCounts(input.texts).prose
    const total = prose.rtl + prose.ltr
    if (total <= SHORT_CONTAINER_WORDS) return prior
    const share = prose.rtl / total
    if (prior === 'rtl') return share < CONTAINER_MINORITY_SHARE ? 'ltr' : 'rtl'
    return share >= MESSAGE_RTL_MAJORITY ? 'rtl' : 'ltr'
  }
  const counts = messageVoteCounts(input.texts)
  if (counts.rtl + counts.ltr < ROOT_MIN_WORDS) return input.fallback ?? decideDir(counts) ?? 'ltr'
  return decideDir(counts) ?? input.fallback ?? 'ltr'
}

/**
 * The direction most replies of a transcript read in; null with no replies.
 * A tie goes to the newest reply.
 */
export function transcriptDir(replies: MessageDirInput[]): TextDir | null {
  if (!replies.length) return null
  const dirs = replies.map(decideMessageDir)
  const rtl = dirs.filter(d => d === 'rtl').length
  if (rtl * 2 === dirs.length) return dirs[dirs.length - 1]
  return rtl * 2 > dirs.length ? 'rtl' : 'ltr'
}

/** The text a chat message's direction is voted by: every answer block the
    reader sees as markdown (reasoning excluded). */
export function answerBlockTexts(blocks: any[] | null | undefined): string[] {
  return (blocks || [])
    .filter(b => b && b.phase !== 'knowledge_harness' && b.status !== 'error' && b.tool_execution?.tool_name !== 'clarify')
    .map(b => b.content || b.plan_decision?.final_answer || b.plan_decision?.assistant || '')
}

// Locales whose UI direction is RTL — used as the direction fallback for empty
// inputs, where there is no content to derive a direction from (same set as
// PromptBoxV2's MentionInput).
export const RTL_LOCALES = new Set(['he', 'ar', 'fa', 'ur'])

/** Resolve language direction independently of available translation catalogs. */
export function localeTextDir(locale: string): TextDir {
  try {
    const language = new Intl.Locale(locale) as Intl.Locale & {
      textInfo?: { direction: string }
      getTextInfo?: () => { direction: string }
    }
    const direction = language.getTextInfo?.().direction || language.textInfo?.direction
    if (direction === 'rtl' || direction === 'ltr') return direction
  } catch { /* Fall back for older browsers and malformed locale tags. */ }
  return /^(he|iw|ar|fa|ur|yi|ps|sd|ug|ckb|dv|syr|nqo)(-|$)/i.test(locale) ? 'rtl' : 'ltr'
}
