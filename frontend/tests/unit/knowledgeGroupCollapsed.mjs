// The Knowledge card opens by itself only when the run changed something.
// Mounts the real component (server render) with and without changes.
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { parse, compileScript } from '@vue/compiler-sfc'
import * as Vue from 'vue'
import { renderToString } from 'vue/server-renderer'
import ts from 'typescript'

const nodeRequire = createRequire(import.meta.url)
globalThis.useToast = () => ({ add() {} })
const stub = { render: () => null }
const load = (spec) => {
  if (spec.endsWith('.vue')) return { default: stub }
  if (spec === '~/composables/useTrackedChanges') {
    return { dispatchInstructionResolved() {}, INSTRUCTION_RESOLVED_EVENT: 'resolved' }
  }
  return nodeRequire(spec)
}
const source = readFileSync(new URL('../../components/KnowledgeGroup.vue', import.meta.url), 'utf8')
const { content } = compileScript(parse(source).descriptor, { id: 'knowledge-group', inlineTemplate: true })
const out = {}
new Function('require', 'exports', ts.transpile(content, { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }))(load, out)

const block = (tool_name, arguments_json, result_json = {}) => ({
  id: tool_name, status: 'completed', tool_execution: { id: tool_name, tool_name, status: 'success', arguments_json, result_json },
})
async function render(blocks) {
  const app = Vue.createSSRApp(out.default, { blocks, readonly: true })
  app.component('Icon', { props: ['name'], render() { return Vue.h('i', { 'data-icon': this.name }) } })
  app.component('UCheckbox', stub)
  app.directive('text-dir', {})
  return renderToString(app)
}

const search = block('search_instructions', { query: 'refunds' })
const cases = [
  ['search only', [search], false],
  ['refused create', [search, block('create_instruction', { text: 'Refund rule' }, { success: false })], false],
  ['new instruction', [search, block('create_instruction', { text: 'Refund rule' }, { success: true })], true],
  ['edited instruction', [search, block('edit_instruction', {}, { success: true, previous_text: 'a', new_text: 'ab' })], true],
]
for (const [state, blocks, open] of cases) {
  const html = await render(blocks)
  assert.match(html, /Knowledge/, `${state}: the header always shows`)
  assert.equal(html.includes('heroicons-chevron-down'), open, `${state}: header chevron`)
  assert.equal(html.includes('Searched'), open, `${state}: steps`)
}
console.log(`knowledgeGroupCollapsed: ${cases.length} states passed`)
