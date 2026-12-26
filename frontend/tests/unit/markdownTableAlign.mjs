// Alignment of markdown table cells, from the real parser's output.
//
// Run: cd frontend && node tests/unit/markdownTableAlign.mjs
import assert from 'node:assert/strict'
import { getMarkdown, parseMarkdownToStructure } from 'stream-markdown-parser'
import { markdownCellAlign } from '../../utils/markdownTableAlign.ts'

const nodes = parseMarkdownToStructure('| מוצר | יחידות | סטטוס | הכנסות |\n|---|:---|:-:|---:|\n| מחברת | 1,240 | פעיל | 18.6 |\n\n', getMarkdown('align'))
const table = nodes.find((n) => n.type === 'table')
assert(table, 'table parsed')
// A column with no alignment follows the table's direction instead of being
// pinned left, numbers included; explicit center / right are kept.
const want = ['start', 'start', 'center', 'right']
assert.deepEqual(table.header.cells.map((c) => markdownCellAlign(c.align)), want)
assert.deepEqual(table.rows[0].cells.map((c) => markdownCellAlign(c.align)), want)
assert.equal(markdownCellAlign(undefined), 'start')

console.log('markdownTableAlign: ok')
