/**
 * Citations in an answer: `{{cite:<visualization id>}}`.
 *
 * The planner marks a finding with the result it came from (grammar and
 * server-side handling: backend/app/ai/citations.py). Here the marker becomes
 * a numbered source chip: it is rewritten to a markdown link
 * `[n](#cite-<source key>)`, which the transcript styles as a chip and wires
 * for hover/focus (preview) and click (open the result).
 *
 * Pure functions — no Vue reactivity — unit-tested in
 * tests/unit/useCitations.mjs.
 *
 * Rules:
 * - A source is a successful data result: a `create_data` call, or a
 *   `describe_entity` call that materialized a saved query (should_create).
 *   Its key is the id of the
 *   block that produced it.
 * - A marker names a source by visualization id, in full or by its leading
 *   characters (8 or more). A marker that names no source — or more than one —
 *   is removed, never shown: a made-up citation must not read as a source.
 * - Sources are numbered per message, in order of first mention.
 * - Text inside a code fence is quoted, not cited.
 *
 * Figures: `{{show:<visualization id>}}` on a line of its own places the result
 * itself in the answer. With `figures` on, it becomes a `<bow-figure>` block
 * (a markstream custom node drawn by components/markdown/ChatFigure.vue) and
 * takes a number like a citation, so figure 1 is source 1. A single value is
 * never a figure: the sentence states it. Surfaces without figures drop the
 * marker (the server does the same for plain-text surfaces, citations.py).
 *
 * Files: a file the agent read (`read_file`) is a source too, named by the
 * file id it read (or the session copy / viewer file the read returned). Both
 * markers take `page="N"`: the chip opens the document at that page, and
 * `{{show:<file id> page="N"}}` places the page itself in the answer as a
 * `<bow-file-figure>` (components/markdown/ChatFileFigure.vue). A page beyond
 * the document, or on a source that is not a file, is ignored; the citation
 * stays. One file read several times is one source.
 *
 * A file a sandbox run saved (`run_in_sandbox`, its `artifacts`) is a source
 * too, one per file, named by its file id. The agent never read it, so a page
 * cited on it is not trusted until a `read_file` of the same file joins it.
 *
 * A browser screenshot (`browser_vision`) is an image source, named by its
 * `screenshot_file_id` and titled after the page it shows.
 */
import type { DataOutput } from './useRunActivity'

export const CITATION_HREF_PREFIX = '#cite-'
// A file citation's page rides on the chip link: `#cite-<key>~p12`.
const PAGE_HREF_SEP = '~p'
const PAGE_HREF_RE = /~p(\d{1,5})$/
const MIN_ID_CHARS = 8
// Optional attributes: `page="12"` (quoted or not), `highlight="…"`.
const ATTRS = String.raw`((?:\s+[a-z]+\s*=\s*(?:"[^"{}]*"|[0-9A-Za-z-]+))*)`
const MARKER_RE = new RegExp(String.raw`[ \t]*\{\{\s*cite\s*:\s*([0-9A-Za-z-]{1,64})` + ATTRS + String.raw`\s*\}\}`, 'g')
// Older answers sometimes put citations in their own paragraph. Keep those
// markers with the preceding text, without rewriting the stored answer.
const ONE_CITE = String.raw`\{\{[ \t]*cite[ \t]*:[ \t]*[0-9A-Za-z-]{1,64}(?:[ \t]+[a-z]+[ \t]*=[ \t]*(?:"[^"{}\n]*"|[0-9A-Za-z-]+))*[ \t]*\}\}`
const STANDALONE_CITATIONS_RE = new RegExp(String.raw`(\S)[ \t]*(?:\r?\n[ \t]*)+(` + ONE_CITE + String.raw`(?:[ \t]*` + ONE_CITE + String.raw`)*)[ \t]*(?=\r?\n|$)`, 'g')
const CODE_FENCE_RE = /(```[\s\S]*?```)/
// Also absorbs the wrapping a model sometimes adds: `{{show:…}}`, ({{show:…}}).
// Optional `highlight="USA, Canada"`: the categories the sentence is about.
const FIGURE_RE = new RegExp(String.raw`[ \t]*(?:\(\s*)?` + '`' + String.raw`?\{\{\s*show\s*:\s*([0-9A-Za-z-]{1,64})` + ATTRS + String.raw`\s*\}\}` + '`' + String.raw`?(?:\s*\))?[ \t]*`, 'g')
const PAGE_ATTR_RE = /\bpage\s*=\s*"?\s*(\d{1,5})\s*"?/
// Ids a marker can carry: a file read by a connector path cannot be cited.
const CITABLE_ID_RE = /^[0-9A-Za-z-]{8,64}$/
const HIGHLIGHT_ATTR_RE = /\bhighlight\s*=\s*"([^"{}]*)"/
const MAX_HIGHLIGHT_CHARS = 120
const FIGURE_SLOT_RE = /\u0000F([^\u0000]*)\u0000/g
const EMPTY_LINES_RE = /\n{3,}/g
/** Custom tags the answer renderer must pass to markstream (`customHtmlTags`). */
export const FIGURE_TAGS = ['bow-figure', 'bow-file-figure'] as const
const ANY_MARKER_RE = new RegExp(`${MARKER_RE.source}|${FIGURE_RE.source}`, 'g')
// The start of a marker still being streamed: "{", "{{", "{{ci", "{{cite:3f9a",
// "{{cite:3f9a1c2e}" …
// The same for a figure marker: "{{s", "{{show:3f9a" …
const PARTIAL_MARKER_RE = /[ \t]*\{(?:\{(?:\s*(?:(?:c(?:i(?:t(?:e(?:\s*(?::[^{}]*\}?)?)?)?)?)?)|(?:s(?:h(?:o(?:w(?:\s*(?::[^{}]*\}?)?)?)?)?)?))?)?)?$/

/** A tool call whose result can be cited: `create_data`, or `describe_entity`
    in create mode. Mirrors isDataResultCall in useRunActivity (kept local so
    this module stays dependency-free for the bundler-less unit tests). */
function isDataResultCall(te: any): boolean {
  const name = String(te?.tool_name || '')
  if (name === 'create_data') return true
  if (name !== 'describe_entity') return false
  return te?.arguments_json?.should_create === true
    || !!(te?.created_step_id || te?.created_step || te?.created_widget)
}

/** A tool call whose result is a file the answer can cite: a file the agent
    read, the files a sandbox run saved, or a browser screenshot (server mirror:
    FILE_READ_TOOLS, SANDBOX_RUN_TOOLS and SCREENSHOT_TOOLS in
    app/ai/citations.py). */
export function isFileReadCall(te: any): boolean {
  const name = String(te?.tool_name || '')
  return name === 'read_file' || name === 'run_in_sandbox' || name === 'browser_vision'
}

/** What a cited file is and how the viewer opens it (read_file's `preview`). */
export interface FileSource {
  name: string
  /** `preview.kind`: only `pdf` and `image` have something to open or show. */
  kind: 'pdf' | 'image' | 'model' | 'table' | 'text' | 'none'
  /** The file the viewer opens (the original bytes), when there is one. */
  fileId: string | null
  imageFileIds: string[] | null
  /** The page the read opened at. */
  targetPage: number | null
  pagesTotal: number | null
  /** The agent read the file, so a page it cites is checked; false for a file
      a sandbox run saved and nothing read. */
  pagesKnown: boolean
}

export interface CitationSource {
  /** Id of the block whose tool call produced the result. */
  key: string
  /** Visualization ids of the result, or the ids of a file read. */
  ids: string[]
  output: DataOutput
  toolExecution: any
  /** Set when the source is a file the agent read. */
  file?: FileSource
}

export interface CitedText {
  /** The text with markers rewritten to chip links (or removed). */
  markdown: string
  /** Sources this text cites, in order of first mention. */
  cited: CitationSource[]
}

const compact = (v: string) => String(v || '').toLowerCase().replace(/[^0-9a-z]/g, '')

function vizIds(te: any): string[] {
  const out: string[] = []
  const push = (v: any) => { const s = String(v || ''); if (s && !out.includes(s)) out.push(s) }
  for (const id of te?.result_json?.created_visualization_ids || []) push(id)
  for (const viz of te?.created_visualizations || []) push(viz?.id)
  return out
}

/** The ids a citation of one file read may use: the id the agent read, the
    session copy it was given, and the file the viewer opens. */
export function fileReadIds(te: any): string[] {
  const rj = te?.result_json || {}
  const out: string[] = []
  for (const v of [te?.arguments_json?.file_id, rj.session_file_id, rj.preview?.file_id]) {
    const s = String(v || '')
    if (CITABLE_ID_RE.test(s) && !out.includes(s)) out.push(s)
  }
  return out
}

function positiveInt(v: any): number | null {
  const n = Number(v)
  return Number.isInteger(n) && n > 0 ? n : null
}

function sandboxKind(file: any): FileSource['kind'] {
  const type = String(file?.type || '').toLowerCase()
  const name = String(file?.name || '').toLowerCase()
  if (type === 'application/pdf' || name.endsWith('.pdf')) return 'pdf'
  // SVG is markup, not a picture the image viewer should run.
  if ((type.startsWith('image/') && type !== 'image/svg+xml') || /\.(png|jpe?g|gif|webp)$/.test(name)) return 'image'
  return 'none'
}

/** One source per file a sandbox run saved. */
function sandboxSourcesOf(block: any): CitationSource[] {
  const te = block?.tool_execution
  if (te?.status !== 'success') return []
  const artifacts = Array.isArray(te?.result_json?.artifacts) ? te.result_json.artifacts : []
  const out: CitationSource[] = []
  for (const a of artifacts) {
    const fileId = String(a?.file_id || '')
    if (!CITABLE_ID_RE.test(fileId)) continue
    const name = String(a?.name || '').split('/').pop() || ''
    const kind = sandboxKind(a)
    out.push({
      // Unique per file, and made of characters a figure tag keeps as is.
      key: `${block.id}_${fileId}`,
      ids: [fileId],
      output: { kind: 'file', title: name, rowCount: null, value: '' },
      toolExecution: te,
      file: {
        name, kind, fileId,
        imageFileIds: kind === 'image' ? [fileId] : null,
        targetPage: null, pagesTotal: null, pagesKnown: false,
      },
    })
  }
  return out
}

function hostOf(url: any): string {
  try { return new URL(String(url || '')).hostname } catch { return '' }
}

/** The screenshot a browser_vision call saved. */
function screenshotSourceOf(block: any): CitationSource | null {
  const te = block?.tool_execution
  const rj = te?.result_json || {}
  const fileId = String(rj.screenshot_file_id || '')
  if (te?.status !== 'success' || !CITABLE_ID_RE.test(fileId)) return null
  const name = String(rj.title || '').trim() || hostOf(rj.url)
  return {
    key: String(block.id),
    ids: [fileId],
    output: { kind: 'file', title: name, rowCount: null, value: '' },
    toolExecution: te,
    file: {
      name, kind: 'image', fileId, imageFileIds: [fileId],
      targetPage: null, pagesTotal: null, pagesKnown: false,
    },
  }
}

function fileSourceOf(block: any): CitationSource | null {
  const te = block?.tool_execution
  if (String(te?.tool_name || '') !== 'read_file' || te.status !== 'success') return null
  const ids = fileReadIds(te)
  if (!ids.length) return null
  const rj = te.result_json || {}
  const preview = rj.preview || {}
  const name = String(rj.file_name || te.arguments_json?.file_id || '').split('/').pop() || ''
  const kind = ['pdf', 'image', 'model', 'table', 'text'].includes(preview.kind) ? preview.kind : 'none'
  return {
    key: String(block.id),
    ids,
    output: { kind: 'file', title: name, rowCount: null, value: '' },
    toolExecution: te,
    file: {
      name,
      kind,
      fileId: preview.file_id ? String(preview.file_id) : null,
      imageFileIds: Array.isArray(preview.image_file_ids) ? preview.image_file_ids.map(String) : null,
      targetPage: positiveInt(preview.target_page),
      pagesTotal: positiveInt(preview.pages_total ?? rj.pages_total),
      pagesKnown: true,
    },
  }
}

/** Kinds FilePreview can draw. */
export const isViewableFileKind = (kind?: string | null): kind is 'pdf' | 'image' | 'model' =>
  kind === 'pdf' || kind === 'image' || kind === 'model'

/** Only explicit requests in this turn qualify. A citation chip still needs
    the preview, while a figure in the answer already displays the file. */
export function requestedFilePreviews(blocks: any[], shownFileIds?: ReadonlySet<string>) {
  const seen = new Set(shownFileIds)
  const files = []
  for (const block of blocks) {
    const te = block.tool_execution
    if (te?.arguments_json?.show_in_answer !== true || te.result_json?.success === false) continue
    const source = fileSourceOf(block)
    const file = source?.file
    if (!source || !file?.fileId || !isViewableFileKind(file.kind)) continue
    if (source.ids.some(id => seen.has(id))) continue
    for (const id of source.ids) seen.add(id)
    const { kind, fileId, name, imageFileIds, targetPage, pagesTotal } = file
    files.push({ kind, fileId, name, imageFileIds, targetPage, pagesTotal, truncated: te.result_json.preview.truncated })
  }
  return files
}

/** One source per file: a later read of a file already listed (any shared id)
    joins the first one — its ids, and a document view if the first had none.
    Mutates and keeps the first source, so its identity is stable across calls. */
export function mergeFileSources(sources: CitationSource[]): CitationSource[] {
  const out: CitationSource[] = []
  for (const s of sources) {
    const first = s.file ? out.find((o) => o.file && o.ids.some((id) => s.ids.includes(id))) : undefined
    if (!first || !first.file || !s.file) { out.push(s); continue }
    for (const id of s.ids) if (!first.ids.includes(id)) first.ids.push(id)
    if (first.file.kind !== 'pdf' && s.file.kind === 'pdf') {
      Object.assign(first.file, { kind: 'pdf', fileId: s.file.fileId, imageFileIds: null, targetPage: s.file.targetPage })
    }
    first.file.pagesTotal = first.file.pagesTotal || s.file.pagesTotal
    // A read of a file a sandbox run saved: its pages can now be cited.
    if (s.file.pagesKnown && !first.file.pagesKnown) {
      first.file.pagesKnown = true
      first.file.targetPage = first.file.targetPage || s.file.targetPage
    }
  }
  return out
}

/** The sources of one block (`describe` as for collectSources): a data
    result, a file read or a screenshot is one, a sandbox run one per file it
    saved. */
export function sourcesOfBlock(block: any, describe: (te: any) => DataOutput): CitationSource[] {
  const te = block?.tool_execution
  if (String(te?.tool_name || '') === 'run_in_sandbox') return sandboxSourcesOf(block)
  if (String(te?.tool_name || '') === 'browser_vision') { const s = screenshotSourceOf(block); return s ? [s] : [] }
  if (isFileReadCall(te)) { const f = fileSourceOf(block); return f ? [f] : [] }
  if (!isDataResultCall(te) || te.status !== 'success') return []
  const ids = vizIds(te)
  if (!ids.length) return []
  const output = describe(te)
  if (output.kind === 'none') return []
  return [{ key: String(block.id), ids, output, toolExecution: te }]
}

/**
 * `sourcesOfBlock`, memoized per block: a streamed token re-runs the source
 * list for every block, and no result should be re-described for it.
 *
 * A source carries the block's tool execution (`toolExecution`), which a
 * figure and a citation preview read live. A block can be handed a new copy
 * of the same execution (block.upsert replaces it: same id, status and step),
 * and later patches land on that copy (visualization.refined clears
 * `viz_pending`). So the memo is rebuilt when the block holds a different
 * object, not only when the key changes — a source left on the replaced copy
 * kept its figure waiting for a refinement that had already arrived.
 */
export function createBlockSourceMemo(describe: (te: any) => DataOutput) {
  const cache = new Map<string, { te: any; key: string; sources: CitationSource[] }>()
  return (block: any): CitationSource[] => {
    const te = block?.tool_execution
    const key = `${te?.id}:${te?.status}:${te?.created_step_id ?? ''}:${te?.result_json ? 1 : 0}`
    let hit = cache.get(String(block?.id))
    if (!hit || hit.te !== te || hit.key !== key) {
      hit = { te, key, sources: sourcesOfBlock(block, describe) }
      cache.set(String(block?.id), hit)
    }
    return hit.sources
  }
}

/**
 * Every result in `blocks` that an answer can cite, in order: data results,
 * and the files the agent read (one source per file).
 *
 * `describe` is `describeDataOutput` from useRunActivity, passed in so this
 * module stays dependency-free for the bundler-less unit tests.
 */
export function collectSources(blocks: any[], describe: (te: any) => DataOutput): CitationSource[] {
  const out: CitationSource[] = []
  for (const b of blocks || []) out.push(...sourcesOfBlock(b, describe))
  return mergeFileSources(out)
}

/** The page a marker's attributes cite, when `source` is a file that has it. */
export function citedPage(source: CitationSource | null, attrs: string | undefined): number | null {
  if (!source?.file?.pagesKnown) return null
  const page = positiveInt(PAGE_ATTR_RE.exec(attrs || '')?.[1])
  if (!page) return null
  const total = source.file.pagesTotal
  return total && page > total ? null : page
}

/** The one source `raw` names, or null when it names none or several. */
export function matchSource(raw: string, sources: CitationSource[]): CitationSource | null {
  const wanted = compact(raw)
  if (wanted.length < MIN_ID_CHARS) return null
  const hits = sources.filter((s) => s.ids.some((id) => compact(id).startsWith(wanted)))
  return hits.length === 1 ? hits[0] : null
}

function eachProse(text: string, convert: (prose: string, last: boolean) => string): string {
  const parts = text.split(CODE_FENCE_RE)
  return parts.map((p, i) => (i % 2 ? p : convert(p, i === parts.length - 1))).join('')
}

/** `text` without any citation marker (clipboard, plain-text uses). */
export function stripCitations(text: string): string {
  if (!text || !text.includes('{{')) return text || ''
  return eachProse(text, (prose) => prose.replace(MARKER_RE, '').replace(FIGURE_RE, '').replace(EMPTY_LINES_RE, '\n\n'))
}

/** Figures are blocks: each one named inside a paragraph (even mid-sentence)
    is lifted out and placed right after that paragraph, and the sentence is
    tidied where the marker stood. */
function placeFigures(text: string): string {
  if (!text.includes('\u0000F')) return text
  return text.split(/\n{2,}/).map((para) => {
    const figures: string[] = []
    const prose = para.replace(FIGURE_SLOT_RE, (_m, tag: string) => { figures.push(tag); return '\u0001' })
    if (!figures.length) return para
    // Tidy only where a marker stood.
    const tidy = prose
      .replace(/[ \t]*\u0001[ \t]*(?=[.,;:!?])/g, '')
      .replace(/[ \t]*\u0001[ \t]*/g, ' ')
      .trim()
    return [tidy, ...figures].filter(Boolean).join('\n\n')
  }).join('\n\n')
}

/**
 * Rewrite the markers in `text` to numbered chip links.
 *
 * `numbering` carries the message's numbering across its blocks: pass the same
 * array for every block of one message, in order. `streaming` hides the start
 * of a marker that has not finished arriving, so the reader never sees
 * "{{cite:3f" flash by.
 */
export function citeText(
  text: string,
  sources: CitationSource[],
  numbering: CitationSource[] = [],
  opts?: { streaming?: boolean; figures?: boolean; pageLabel?: (page: number) => string; shownFileIds?: Set<string> },
): CitedText {
  const cited: CitationSource[] = []
  if (!text || !text.includes('{')) return { markdown: text || '', cited }
  const pageLabel = opts?.pageLabel || ((page: number) => `p. ${page}`)
  const markdown = eachProse(text, (prose, last) => {
    // One pass in reading order, so chips and figures share one numbering.
    let out = prose.replace(STANDALONE_CITATIONS_RE, '$1 $2').replace(ANY_MARKER_RE, (_m, citeRaw: string | undefined, citeAttrs: string | undefined, showRaw: string | undefined, showAttrs: string | undefined) => {
      if (showRaw !== undefined) {
        const source = matchSource(showRaw, sources)
        if (!opts?.figures || !source || source.output.kind === 'number' || source.output.kind === 'none') return ''
        // A file is shown only where there is something to see: a document or a picture.
        if (source.file && !isViewableFileKind(source.file.kind)) return ''
        if (!numbering.includes(source)) numbering.push(source)
        if (!cited.includes(source)) cited.push(source)
        const key = source.key.replace(/[^0-9A-Za-z_-]/g, '')
        const number = numbering.indexOf(source) + 1
        if (source.file) {
          for (const id of source.ids) opts.shownFileIds?.add(id)
          const page = citedPage(source, showAttrs)
          return `\u0000F<bow-file-figure source="${key}" number="${number}"${page ? ` page="${page}"` : ''}></bow-file-figure>\u0000`
        }
        // Only the categories, as text: ChatFigure checks them against the data.
        const hl = (HIGHLIGHT_ATTR_RE.exec(showAttrs || '')?.[1] || '').slice(0, MAX_HIGHLIGHT_CHARS)
          .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').trim()
        // A slot for now: the figure goes after the paragraph it was named in.
        return `\u0000F<bow-figure source="${key}" number="${number}"${hl ? ` highlight="${hl}"` : ''}></bow-figure>\u0000`
      }
      const source = matchSource(citeRaw || '', sources)
      if (!source) return ''
      if (!numbering.includes(source)) numbering.push(source)
      if (!cited.includes(source)) cited.push(source)
      const page = citedPage(source, citeAttrs)
      // No-break space: the chip stays on the line of the sentence it follows.
      // The link title carries the source's name for the chip's accessible label.
      const name = source.output.title.replace(/["\\\n]/g, ' ').trim()
      const title = page && name ? `${name}, ${pageLabel(page)}` : name
      const link = `${CITATION_HREF_PREFIX}${source.key}${page ? `${PAGE_HREF_SEP}${page}` : ''}${title ? ` "${title.replace(/"/g, ' ')}"` : ''}`
      // A file chip shows its page: "2 · p. 12".
      const label = `${numbering.indexOf(source) + 1}${page ? ` · ${pageLabel(page)}` : ''}`
      return `\u00A0[${label}](${link})`
    })
    out = placeFigures(out).replace(EMPTY_LINES_RE, '\n\n')
    if (opts?.streaming && last) out = out.replace(PARTIAL_MARKER_RE, '')
    return out
  })
  return { markdown, cited }
}

/** The source key a chip link points at, or '' for any other href. */
export function citationKeyFromHref(href: string | null | undefined): string {
  // Only a chip's own href, which starts with the prefix (as ChatLink checks):
  // an ordinary link that merely contains `#cite-` must keep navigating.
  const h = String(href || '')
  if (!h.startsWith(CITATION_HREF_PREFIX)) return ''
  let raw = h.slice(CITATION_HREF_PREFIX.length)
  try { raw = decodeURIComponent(raw) } catch { /* keep as is */ }
  return raw.replace(PAGE_HREF_RE, '')
}

/** The page a chip link cites (a file citation with `page="N"`), or null. */
export function citationPageFromHref(href: string | null | undefined): number | null {
  const key = citationKeyFromHref(href)
  if (!key) return null
  let raw = String(href).slice(CITATION_HREF_PREFIX.length)
  try { raw = decodeURIComponent(raw) } catch { /* keep as is */ }
  return positiveInt(PAGE_HREF_RE.exec(raw)?.[1])
}
