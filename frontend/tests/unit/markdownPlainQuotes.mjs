// Chat text is shown as written: no curled quotes, no rewritten (c), ... or --.
//
// Run: cd frontend && node tests/unit/markdownPlainQuotes.mjs
import assert from 'node:assert/strict'
import { getMarkdown, parseMarkdownToStructure } from 'stream-markdown-parser'

import { currencyDollarPlugin } from '../../utils/markdownMathDollars.ts'
import { plainQuotesPlugin } from '../../utils/markdownPlainQuotes.ts'

const flat = (nodes) => nodes.flatMap((n) => [n, ...flat(n.children || []), ...flat(n.items || [])])
const text = (md, src) => flat(parseMarkdownToStructure(src, md, { final: true }))
  .filter((n) => n.type === 'text').map((n) => n.content).join('')

const WRITTEN = [
  '{"status": "ok", "note": "it\'s 5 o\'clock"}',
  'status = "open" and owner = \'me\'',
  'Run it with --dry-run ... (c) (tm) +-5',
  '- {"a": "b"}',
  'אמר "שלום" לכולם',
]

// What the renderer does on its own: this is the bug.
assert.notEqual(text(getMarkdown('stock'), WRITTEN[0]), WRITTEN[0])

// With the plugins the app registers, in the order it registers them.
const md = getMarkdown('app', { apply: [currencyDollarPlugin, plainQuotesPlugin] })
for (const src of WRITTEN) assert.equal(text(md, src), src.replace(/^- /, ''))

// The rest of Markdown still works.
const types = flat(parseMarkdownToStructure('**"Total"** is `"x"`', md, { final: true })).map((n) => n.type)
assert.ok(types.includes('strong') && types.includes('inline_code'))

console.log('markdownPlainQuotes ok')
