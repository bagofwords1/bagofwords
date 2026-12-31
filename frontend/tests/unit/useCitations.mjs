import assert from 'node:assert/strict'

import {
  citationKeyFromHref,
  citeText,
  collectSources,
  matchSource,
  stripCitations,
} from '../../composables/useCitations.ts'
import { describeDataOutput } from '../../composables/useRunActivity.ts'

// Run: node tests/unit/useCitations.mjs

const uuid = (n) => `${String(n).repeat(8)}-aaaa-bbbb-cccc-${String(n).repeat(12)}`
let seq = 0
function result(vizId, rows, extra = {}) {
  seq += 1
  return {
    id: `b${seq}`,
    status: 'completed',
    tool_execution: {
      tool_name: 'create_data',
      status: 'success',
      arguments_json: { title: `Result ${seq}` },
      created_step: { data: { rows } },
      result_json: { created_visualization_ids: [vizId], data_model: { type: 'table' } },
      ...extra,
    },
  }
}
const rows = [{ a: 1, b: 2 }, { a: 3, b: 4 }]
const blocks = [
  { id: 'p1', content: 'Checking.' },
  { id: 'i1', tool_execution: { tool_name: 'inspect_data', status: 'success' } },
  result(uuid(1), rows),
  result(uuid(2), [{ total: 7 }]),
  result(uuid(3), rows, { status: 'error' }),
]
const sources = collectSources(blocks, describeDataOutput)
const [s1, s2] = sources

// --- sources -----------------------------------------------------------------

// Only successful create_data results can be cited: not inspections, not failures.
assert.deepEqual(sources.map((s) => s.key), [blocks[2].id, blocks[3].id])
assert.deepEqual(sources.map((s) => s.output.kind), ['table', 'number'])

// A source is named by its full id or its leading characters, any spelling.
assert.equal(matchSource(uuid(1), sources), s1)
assert.equal(matchSource(uuid(1).slice(0, 8), sources), s1)
assert.equal(matchSource(uuid(2).toUpperCase(), sources), s2)
// Too short to identify anything; an id of nothing in the conversation.
assert.equal(matchSource(uuid(1).slice(0, 5), sources), null)
assert.equal(matchSource(uuid(9), sources), null)
// Two results share the cited prefix: no guess between them.
{
  const twins = collectSources([result(uuid(4), rows), result(`${'4'.repeat(8)}-ffff-bbbb-cccc-${'5'.repeat(12)}`, rows)], describeDataOutput)
  assert.equal(matchSource('44444444', twins), null)
  assert.equal(matchSource(uuid(4), twins), twins[0])
}

// --- rendering ---------------------------------------------------------------

const cite = (id) => `{{cite:${id}}}`

// Markers become chip links numbered by first mention; a repeat keeps its number.
{
  const text = `B first. ${cite(uuid(2).slice(0, 8))}\nThen A. ${cite(uuid(1))}\nB again.{{ cite : ${uuid(2)} }}`
  const { markdown, cited } = citeText(text, sources)
  assert.deepEqual(cited, [s2, s1])
  assert.ok(!markdown.includes('{{'))
  const links = [...markdown.matchAll(/\[(\d+)\]\((\S+)(?: "([^"]*)")?\)/g)].map((m) => [m[1], citationKeyFromHref(m[2]), m[3]])
  // Each chip links to its source and carries the source's name for its label.
  assert.deepEqual(links, [
    ['1', s2.key, s2.output.title], ['2', s1.key, s1.output.title], ['1', s2.key, s2.output.title],
  ])
  // The sentence itself is untouched.
  assert.equal(markdown.replace(/\u00A0\[\d+\]\([^)]+\)/g, ''), 'B first.\nThen A.\nB again.')
}

// Numbering is shared across the blocks of one message when the caller threads it.
{
  const numbering = []
  citeText(`One. ${cite(uuid(1))}`, sources, numbering)
  const second = citeText(`Two. ${cite(uuid(2))} One again. ${cite(uuid(1))}`, sources, numbering)
  assert.deepEqual(numbering, [s1, s2])
  assert.match(second.markdown, /Two\. \[2\]/)
  assert.match(second.markdown, /again\. \[1\]/)
}

// A citation of nothing in the conversation is removed, not shown.
{
  const { markdown, cited } = citeText(`A claim. ${cite(uuid(9))} Next.`, sources)
  assert.equal(markdown, 'A claim. Next.')
  assert.deepEqual(cited, [])
}

// Text with no markers, and non-citation braces, pass through untouched.
for (const text of ['', 'Plain answer.', 'A {{viz:abc}} embed and a {single} brace.']) {
  assert.equal(citeText(text, sources).markdown, text)
  assert.equal(stripCitations(text), text)
}

// A code fence is quoted text.
{
  const fence = '```\nappend ' + cite(uuid(1)) + ' after a sentence\n```'
  assert.equal(citeText(`Prose. ${cite(uuid(1))}\n${fence}`, sources).markdown.endsWith(fence), true)
  assert.equal(stripCitations(fence), fence)
}

// While streaming, a marker that has not finished arriving is hidden at every
// cut point; once the text is final nothing is hidden.
{
  const full = `Revenue grew. ${cite(uuid(1).slice(0, 8))}`
  const prefix = 'Revenue grew.'
  for (let i = prefix.length; i < full.length; i++) {
    const shown = citeText(full.slice(0, i), sources, [], { streaming: true }).markdown
    assert.equal(shown.trimEnd(), prefix, `cut at ${i}: ${JSON.stringify(shown)}`)
  }
  assert.match(citeText(full, sources, [], { streaming: true }).markdown, /\[1\]/)
  assert.equal(citeText('An open brace {', sources).markdown, 'An open brace {')
}

// Plain-text uses (clipboard) drop every marker and keep the prose.
assert.equal(stripCitations(`A. ${cite(uuid(1))} B.${cite(uuid(9))}`), 'A. B.')

// A title that would break the link syntax is neutralised, not dropped.
{
  const odd = collectSources([result(uuid(6), rows)], describeDataOutput)
  odd[0].output.title = 'Says "hi"\nthere'
  const { markdown } = citeText(`X. ${cite(uuid(6))}`, odd)
  assert.ok(markdown.endsWith('"Says  hi  there")'), markdown)
}

// Only chip links carry a source key.
assert.equal(citationKeyFromHref('https://example.com/x'), '')
assert.equal(citationKeyFromHref(`#cite-${s1.key}`), s1.key)
// An ordinary link that merely contains `#cite-` is not a chip (ChatLink uses startsWith too).
assert.equal(citationKeyFromHref(`http://localhost:3000/reports/1#cite-${s1.key}`), '')
assert.equal(citationKeyFromHref('https://docs.example.com/page#cite-ref-2'), '')
assert.equal(citationKeyFromHref('#cite-%E0%A4%A'), '%E0%A4%A')

// A saved query materialized by describe_entity (create mode) is a source like
// a create_data result: the answer can cite it, and the sources row lists it.
// A describe_entity lookup that created nothing is not a source.
{
  const materialized = {
    id: 'b-entity', status: 'completed',
    tool_execution: {
      tool_name: 'describe_entity', status: 'success',
      arguments_json: { name_or_id: 'Tracks wide', should_create: true },
      created_step_id: 's-tracks',
      result_json: { title: 'Tracks wide', data: { rows }, created_visualization_ids: [uuid(7)] },
    },
  }
  const lookup = {
    id: 'b-lookup', status: 'completed',
    tool_execution: {
      tool_name: 'describe_entity', status: 'success',
      arguments_json: { name_or_id: 'Tracks wide' },
      result_json: { title: 'Tracks wide', data: { rows }, created_visualization_ids: [uuid(8)] },
    },
  }
  const found = collectSources([lookup, materialized], describeDataOutput)
  assert.deepEqual(found.map((s) => [s.key, s.output.kind, s.output.title]), [['b-entity', 'table', 'Tracks wide']])
  const { markdown, cited } = citeText(`The tracks run 3 to 4.5 minutes. ${cite(uuid(7).slice(0, 8))}`, found)
  assert.deepEqual(cited.map((s) => s.key), ['b-entity'])
  assert.match(markdown, /\[1\]\(#cite-b-entity/)
}

// --- figures: {{show:<id>}} --------------------------------------------------

const show = (id) => `{{show:${id}}}`
// A figure is a <bow-figure> block numbered with the citations: figure 1 is
// source 1, and a later chip for the same result reuses its number.
{
  const text = `Revenue by store. ${cite(uuid(1).slice(0, 8))}\n\n${show(uuid(1).slice(0, 8))}\n\nAnd again. ${cite(uuid(1))}`
  const { markdown, cited } = citeText(text, sources, [], { figures: true })
  assert.deepEqual(cited, [s1])
  assert.match(markdown, new RegExp(`\n\n<bow-figure source="${s1.key}" number="1"></bow-figure>\n\n`))
  assert.equal((markdown.match(/\[1\]\(#cite-/g) || []).length, 2, 'chips before and after keep number 1')
  assert.doesNotMatch(markdown, /\n{3,}/)
}
// A figure first takes number 1; the chip that follows is 2.
{
  const shown = collectSources([result(uuid(5), rows), result(uuid(6), rows)], describeDataOutput)
  const { markdown } = citeText(`${show(uuid(5))}\n\nThen. ${cite(uuid(6))}`, shown, [], { figures: true })
  assert.match(markdown, /number="1"/)
  assert.match(markdown, /\[2\]\(#cite-/)
}
// Named mid-sentence, in backticks or parentheses: the sentence is tidied and
// the figure lands after its paragraph.
{
  const text = `The chart is above (\`${show(uuid(1).slice(0, 8))}\`).\n\nNext paragraph.`
  const { markdown } = citeText(text, sources, [], { figures: true })
  assert.equal(markdown, `The chart is above.\n\n<bow-figure source="${s1.key}" number="1"></bow-figure>\n\nNext paragraph.`)
  const inline = citeText(`See ${show(uuid(1))} for the split. ${cite(uuid(2))}`, sources, [], { figures: true }).markdown
  assert.match(inline, /^See for the split\.\u00A0\[2\]\(#cite-[^)]*\)\n\n<bow-figure source="[^"]+" number="1"><\/bow-figure>$/)
}
// highlight="…" travels to the figure as text (escaped, capped); other attributes are dropped.
{
  const { markdown } = citeText(`A.\n\n{{show:${uuid(1).slice(0, 8)} highlight="USA, Canada" color="red"}}`, sources, [], { figures: true })
  assert.match(markdown, new RegExp(`<bow-figure source="${s1.key}" number="1" highlight="USA, Canada"></bow-figure>`))
  assert.doesNotMatch(markdown, /color/)
  const evil = citeText(`{{show:${uuid(1)} highlight="<img src=x>"}}`, sources, [], { figures: true }).markdown
  assert.match(evil, /highlight="&lt;img src=x&gt;"/)
}
// Never a figure: a single value, a made-up id, or a surface without figures.
{
  const one = citeText(`Total. ${show(uuid(2))}`, sources, [], { figures: true })
  assert.doesNotMatch(one.markdown, /bow-figure|show/)
  assert.deepEqual(one.cited, [])
  assert.doesNotMatch(citeText(show(uuid(9)), sources, [], { figures: true }).markdown, /bow-figure|show/)
  const off = citeText(`A.\n\n${show(uuid(1))}\n\nB.`, sources)
  assert.equal(off.markdown, 'A.\n\nB.')
}
// Streaming: a half-received figure marker never flashes.
for (const partial of ['{{s', '{{sho', '{{show:', '{{show:1111', '{{show:11111111}']) {
  assert.equal(citeText(`Done.\n\n${partial}`, sources, [], { figures: true, streaming: true }).markdown, 'Done.\n\n')
}
// Inside a code fence it is quoted text; stripCitations removes it elsewhere.
{
  const fenced = '```\n{{show:11111111}}\n```'
  assert.equal(citeText(fenced, sources, [], { figures: true }).markdown, fenced)
  assert.equal(stripCitations(`A.\n\n${show(uuid(1))}\n\nB.`), 'A.\n\nB.')
}

console.log('useCitations: all assertions passed')

// --- files: {{cite:<file id> page="N"}} -------------------------------------
{
  const { citationPageFromHref } = await import('../../composables/useCitations.ts')
  const fileId = uuid(7)
  const pdfId = uuid(8)
  const read = (id, extra = {}) => ({
    id: `r${id}-${Math.random().toString(36).slice(2, 6)}`,
    tool_execution: {
      tool_name: 'read_file',
      status: 'success',
      arguments_json: { file_id: fileId, ...(extra.args || {}) },
      result_json: {
        file_name: 'board-deck.pdf',
        session_file_id: fileId,
        preview: { kind: 'pdf', file_id: pdfId, target_page: 1, pages_total: 20 },
        ...(extra.result || {}),
      },
    },
  })
  const data = result(uuid(6), rows)
  const fileBlocks = [data, read(1), read(2, { args: { page_range: '12' }, result: { preview: { kind: 'pdf', file_id: pdfId, target_page: 12, pages_total: 20 } } })]
  const fs = collectSources(fileBlocks, describeDataOutput)
  // A file read is a source, and one file read twice is ONE source.
  assert.equal(fs.length, 2)
  const file = fs[1]
  assert.equal(file.output.kind, 'file')
  assert.equal(file.file.name, 'board-deck.pdf')
  assert.equal(file.file.kind, 'pdf')
  assert.equal(file.file.fileId, pdfId)
  // Named by the id the agent read, or by the viewer file the read returned.
  assert.equal(matchSource(fileId.slice(0, 8), fs), file)
  assert.equal(matchSource(pdfId.slice(0, 8), fs), file)

  // A chip carries the page and names it; the source keeps one number.
  const text = `Churn was 4%. {{cite:${fileId.slice(0, 8)} page="12"}} Revenue grew. {{cite:${uuid(6).slice(0, 8)}}} Margins held. {{cite:${fileId.slice(0, 8)} page=3}}`
  const out = citeText(text, fs, [], { pageLabel: (p) => `page ${p}` })
  assert.deepEqual(out.cited, [file, fs[0]])
  assert.match(out.markdown, new RegExp(`\\[1 · page 12\\]\\(#cite-${file.key}~p12 "board-deck.pdf, page 12"\\)`))
  assert.match(out.markdown, new RegExp(`\\[1 · page 3\\]\\(#cite-${file.key}~p3 "board-deck.pdf, page 3"\\)`))
  assert.match(out.markdown, new RegExp(`\\[2\\]\\(#cite-${fs[0].key} "Result \\d+"\\)`))
  // The href resolves back to the source and its page.
  assert.equal(citationKeyFromHref(`#cite-${file.key}~p12`), file.key)
  assert.equal(citationPageFromHref(`#cite-${file.key}~p12`), 12)
  assert.equal(citationPageFromHref(`#cite-${file.key}`), null)

  // A page beyond the document, or on a result that is not a file, is ignored —
  // the citation stays.
  const beyond = citeText(`A. {{cite:${fileId.slice(0, 8)} page="99"}}`, fs).markdown
  assert.match(beyond, new RegExp(`\\(#cite-${file.key} "board-deck.pdf"\\)`))
  const notAFile = citeText(`A. {{cite:${uuid(6).slice(0, 8)} page="2"}}`, fs).markdown
  assert.ok(!notAFile.includes('~p'))

  // Showing a file places the page itself, numbered like its citation.
  const shown = citeText(`Q3 is on page 12. {{cite:${fileId.slice(0, 8)} page="12"}}\n\n{{show:${fileId.slice(0, 8)} page="12"}}`, fs, [], { figures: true }).markdown
  assert.match(shown, new RegExp(`<bow-file-figure source="${file.key}" number="1" page="12"></bow-file-figure>`))
  assert.equal(stripCitations(`A. {{cite:${fileId.slice(0, 8)} page="12"}}\n\n{{show:${fileId.slice(0, 8)} page=12}}`).trim(), 'A.')

  // A file with nothing to look at (plain text) is cited but never shown.
  const txt = collectSources([{ id: 't1', tool_execution: { tool_name: 'read_file', status: 'success', arguments_json: { file_id: uuid(9) }, result_json: { file_name: 'notes.txt', preview: { kind: 'text' } } } }], describeDataOutput)
  assert.equal(citeText(`{{show:${uuid(9).slice(0, 8)}}}`, txt, [], { figures: true }).markdown.trim(), '')
  assert.match(citeText(`A. {{cite:${uuid(9).slice(0, 8)}}}`, txt).markdown, /\[1\]\(#cite-t1 "notes.txt"\)/)

  // A connector path cannot be carried by a marker, and a failed read is no source.
  assert.equal(collectSources([{ id: 'x', tool_execution: { tool_name: 'read_file', status: 'success', arguments_json: { file_id: '/share/a b.pdf' }, result_json: {} } }], describeDataOutput).length, 0)
  assert.equal(collectSources([{ id: 'y', tool_execution: { tool_name: 'read_file', status: 'error', arguments_json: { file_id: uuid(5) } } }], describeDataOutput).length, 0)

  // A half-streamed page attribute never flashes.
  assert.equal(citeText(`Churn. {{cite:${fileId.slice(0, 8)} page="1`, fs, [], { streaming: true }).markdown, 'Churn.')
  console.log('useCitations (files): all assertions passed')
}

// --- files a sandbox run saved --------------------------------------------------
{
  const pdf = uuid(1).replace(/^1+/, 'abcdef12')
  const png = uuid(2).replace(/^2+/, 'fedcba98')
  const run = {
    id: 'run1',
    tool_execution: {
      tool_name: 'run_in_sandbox', status: 'success', arguments_json: {},
      result_json: { artifacts: [
        { file_id: pdf, name: 'outputs/summary.pdf', size: 10, type: 'application/pdf' },
        { file_id: png, name: 'chart.png', size: 10, type: 'image/png' },
        { file_id: null, name: 'skipped.bin', size: 10 },
      ] },
    },
  }
  const ss = collectSources([run], describeDataOutput)
  // One source per saved file, each named by its file id.
  assert.deepEqual(ss.map((s) => [s.file.name, s.file.kind]), [['summary.pdf', 'pdf'], ['chart.png', 'image']])
  assert.equal(new Set(ss.map((s) => s.key)).size, 2)
  assert.equal(matchSource(pdf.slice(0, 8), ss), ss[0])
  // Never read, so a page cited on it is not trusted; the citation stays.
  const md = citeText(`The summary is ready. {{cite:${pdf.slice(0, 8)} page="2"}}`, ss).markdown
  assert.match(md, new RegExp(`\\[1\\]\\(#cite-${ss[0].key} "summary.pdf"\\)`))
  // It can be shown, and the figure key survives the tag's character filter.
  const fig = citeText(`{{show:${png.slice(0, 8)}}}`, ss, [], { figures: true }).markdown
  assert.match(fig, new RegExp(`<bow-file-figure source="${ss[1].key}" number="1"></bow-file-figure>`))
  // Once the agent reads it, it is one source and its pages count.
  const read = { id: 'rd', tool_execution: { tool_name: 'read_file', status: 'success', arguments_json: { file_id: pdf }, result_json: { file_name: 'summary.pdf', preview: { kind: 'pdf', file_id: pdf, target_page: 1, pages_total: 4 } } } }
  const both = collectSources([run, read], describeDataOutput)
  assert.equal(both.length, 2)
  assert.match(citeText(`A. {{cite:${pdf.slice(0, 8)} page="2"}}`, both).markdown, /~p2 "summary.pdf, p. 2"/)
  // A failed run saves nothing citable.
  assert.equal(collectSources([{ ...run, tool_execution: { ...run.tool_execution, status: 'error' } }], describeDataOutput).length, 0)
  console.log('useCitations (sandbox files): all assertions passed')
}

// --- browser screenshots ---------------------------------------------------------
{
  const png = uuid(3).replace(/^3+/, 'abcd1234')
  const shot = (result, status = 'success') => ({
    id: 'shot1',
    tool_execution: { tool_name: 'browser_vision', status, arguments_json: { title: 'Showing the page' }, result_json: result },
  })
  const ok = shot({ success: true, screenshot_file_id: png, title: 'Daily News', url: 'https://news.example.com/home' })
  const ss = collectSources([ok], describeDataOutput)
  assert.deepEqual(ss.map((s) => [s.file.name, s.file.kind, s.file.fileId]), [['Daily News', 'image', png]])
  // Shown in the answer, or cited by a chip; a picture has no page to cite.
  assert.match(citeText('Here it is.\n\n{{show:abcd1234}}', ss, [], { figures: true }).markdown, /<bow-file-figure source="shot1" number="1"><\/bow-file-figure>/)
  assert.match(citeText('It rained. {{cite:abcd1234 page="2"}}', ss).markdown, /\[1\]\(#cite-shot1 "Daily News"\)/)
  // An untitled page is named by its host.
  assert.equal(collectSources([shot({ screenshot_file_id: png, title: '', url: 'https://news.example.com/home' })], describeDataOutput)[0].file.name, 'news.example.com')
  // Nothing captured, nothing to cite.
  assert.equal(collectSources([shot({ success: false, error_message: 'x' }), shot({ screenshot_file_id: png }, 'error')], describeDataOutput).length, 0)
  // Reading the same picture later does not make it a second source.
  const read = { id: 'rd', tool_execution: { tool_name: 'read_file', status: 'success', arguments_json: { file_id: png }, result_json: { file_name: 'browser-screenshot.png', preview: { kind: 'image', file_id: png } } } }
  assert.equal(collectSources([ok, read], describeDataOutput).length, 1)
  console.log('useCitations (browser screenshots): all assertions passed')
}

// Requesting the document itself is distinct from using it as evidence.
{
  const { requestedFilePreviews } = await import('../../composables/useCitations.ts')
  const read = (n, kind, show = true, status = 'success') => ({
    id: 'read-' + n,
    tool_execution: {
      tool_name: 'read_file', status,
      arguments_json: { file_id: uuid(n), show_in_answer: show },
      result_json: { preview: { file_id: uuid(n), kind, target_page: 4 } },
    },
  })
  const pdf = read(1, 'pdf')
  const reads = [read(2, 'pdf', false), read(3, 'text'), read(4, 'pdf', true, 'error'), pdf, pdf, read(5, 'image')]
  const shown = new Set()
  const sources = collectSources(reads, describeDataOutput)
  citeText('See the guide. {{cite:11111111}}', sources, [], { figures: true, shownFileIds: shown })
  const files = requestedFilePreviews(reads, shown)
  assert.deepEqual(files.map(f => f.fileId), [uuid(1), uuid(5)])
  assert.equal(files[0].targetPage, 4)
  citeText('{{show:11111111 page="4"}}', sources, [], { figures: true, shownFileIds: shown })
  assert.deepEqual(requestedFilePreviews(reads, shown).map(f => f.fileId), [uuid(5)])
  assert.deepEqual(requestedFilePreviews([read(6, 'pdf')], shown).map(f => f.fileId), [uuid(6)])
  console.log('useCitations (requested file previews): all assertions passed')
}
