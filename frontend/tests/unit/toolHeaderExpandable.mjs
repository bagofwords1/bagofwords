// A tool row offers its expand chevron only when expanding shows something.
// Mounts the real cards (server render) with an empty and a detailed result.
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { parse, compileScript } from '@vue/compiler-sfc'
import * as Vue from 'vue'
import { renderToString } from 'vue/server-renderer'
import ts from 'typescript'

const nodeRequire = createRequire(import.meta.url)
const i18n = () => ({ t: key => key, locale: Vue.ref('en') })
// Nuxt auto-imports the cards rely on.
Object.assign(globalThis, {
  useI18n: i18n, useResponseI18n: i18n,
  useRelativeTime: () => ({ relativeTime: String }),
  useFormatDuration: () => ({ durationMs: String }),
  useToolConfirmations: () => ({ markConfirmationAnswered() {} }),
})
const stub = { render: () => null }
const cache = new Map()
function transpile(source) {
  const out = {}
  new Function('require', 'exports', ts.transpile(source, { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }))(load, out)
  return out
}
function load(spec) {
  if (spec === '~/composables/useResponseI18n') return { useResponseI18n: i18n }
  if (!spec.startsWith('~/')) return nodeRequire(spec)
  if (!cache.has(spec)) {
    const read = path => readFileSync(new URL(`../../${path}`, import.meta.url), 'utf8')
    if (/^~\/components\/tools\/(?!ToolWidgetPreview)/.test(spec)) {
      const { descriptor } = parse(read(spec.slice(2)))
      cache.set(spec, transpile(compileScript(descriptor, { id: spec, inlineTemplate: true }).content))
    } else if (spec.endsWith('.vue')) cache.set(spec, { default: stub })
    else cache.set(spec, transpile(read(`${spec.slice(2)}.ts`)))
  }
  return cache.get(spec)
}
async function render(card, toolExecution, props = {}) {
  const app = Vue.createSSRApp(load(`~/components/tools/${card}.vue`).default, {
    toolExecution: { id: 'tool', tool_name: card, status: 'success', arguments_json: {}, ...toolExecution }, ...props,
  })
  app.component('Icon', stub)
  return renderToString(app)
}
async function offersExpand(card, toolExecution) {
  const html = await render(card, toolExecution)
  const button = html.match(/<button[^>]*tool-call-control[^>]*>/)?.[0]
  assert(button, `${card} renders a header`)
  const expandable = button.includes('aria-expanded')
  assert.equal(/\sdisabled/.test(button), !expandable, `${card}: a header with nothing to expand is not clickable`)
  return expandable
}
const routed = { routed: true, model_name: 'Model B' }
// [card, what it shows, execution, chevron expected]
const cases = [
  ['RouteModelTool', 'picked by the agent', { result_json: routed }, false],
  ['RouteModelTool', 'kept the current model', { result_json: { routed: false } }, false],
  ['RouteModelTool', 'running', { status: 'running' }, false],
  ['RouteModelTool', 'automatic pick, no confidence', { result_json: { ...routed, cause: 'decision', from_model: 'Model A' } }, false],
  ['RouteModelTool', 'automatic pick with confidence', { result_json: { ...routed, cause: 'decision', confidence: 0 } }, true],
  ['RouteModelTool', 'fallback', { result_json: { ...routed, cause: 'fallback', from_model: 'Model A' } }, true],
  ['CancelScheduledTaskTool', 'cancelled', { result_json: { success: true } }, false],
  ['CancelScheduledTaskTool', 'failed', { status: 'error', result_json: { error: 'Not found' } }, true],
  ['WaitTool', 'no reason', {}, false],
  ['WaitTool', 'cancelled', { result_json: { status: 'cancelled', reason: 'Check the load' } }, false],
  ['WaitTool', 'with a reason', { result_json: { reason: 'Check the load' } }, true],
  ['ReadSubAgentTool', 'no calls yet', { result_json: { title: 'Research', latest_calls: [] } }, false],
  ['ReadSubAgentTool', 'with a latest call', { result_json: { title: 'Research', latest_calls: [{ title: 'Read orders' }] } }, true],
  ['SetReportAgentsTool', 'cleared', { result_json: { focused_agent_names: [] } }, false],
  ['SetReportAgentsTool', 'declined', { result_json: { approval: { approved: false } } }, false],
  ['SetReportAgentsTool', 'running', { status: 'in_progress' }, false],
  ['SetReportAgentsTool', 'focused', { result_json: { focused_agent_names: ['Sales'] } }, true],
  ['DelegateTool', 'refused', { result_json: { status: 'refused', refused: 'Limit reached' } }, false],
  ['DelegateTool', 'finished', { result_json: { status: 'done' } }, true],
  ['RunQueryTool', 'no data', { result_json: { success: true } }, false],
  ['RunQueryTool', 'with rows', { result_json: { success: true, data_preview: { rows: [{ a: 1 }] } } }, true],
  ['RunQueryTool', 'failed', { status: 'error', result_json: { success: false, error: 'Timed out' } }, true],
  ['RunQueryTool', 'needs values', { result_json: { success: false, missing_params: [{ name: 'region' }] } }, true],
  ['DescribeTablesTool', 'no matches', { result_json: { top_tables: [] } }, false],
  ['DescribeTablesTool', 'with matches', { result_json: { top_tables: [{ name: 'orders' }] } }, true],
  ['ReadResourcesTool', 'no matches', { result_json: { top_results: [] } }, false],
  ['ReadResourcesTool', 'with matches', { result_json: { top_results: [{ name: 'orders' }] } }, true],
]
// A question to the user stays open in every state and cannot be collapsed.
const question = { arguments_json: { questions: [{ text: 'Which year?', options: ['2024', '2025'] }] } }
const clarifyStates = [
  ['waiting', question, {}],
  ['answered', { ...question, result_json: { user_response: { selected_chips: ['2024'] } } }, {}],
  ['skipped', question, { alreadyAnswered: true }],
  ['shared transcript', question, { readonly: true }],
]
for (const [state, execution, props] of clarifyStates) {
  const html = await render('ClarifyTool', execution, props)
  assert.match(html, /Which year\?/, `clarify (${state}) shows its question`)
  const details = html.match(/<div[^>]*tool-call-details[^>]*>/)[0]
  assert.doesNotMatch(details, /display:\s*none/, `clarify (${state}) stays open`)
  assert.doesNotMatch(html, /aria-expanded/, `clarify (${state}) has no chevron`)
}
for (const [card, state, execution, expected] of cases) {
  assert.equal(await offersExpand(card, execution), expected, `${card} (${state}) chevron`)
}
console.log(`toolHeaderExpandable: ${cases.length + clarifyStates.length} card states passed`)

// A decision row keeps its own icon in every place it renders: alone (the page
// offers the generic agent icon) and inside a group (it offers none). Cleaning
// the context is scissors, whether results or instructions went.
{
  const { toolAgentIconKey } = load('~/utils/toolAgentIcon')
  for (const [decision, icon] of [['trim_context', 'heroicons-scissors'], ['clear_instructions', 'heroicons-scissors'], ['pick_instructions', 'heroicons-book-open']]) {
    for (const offered of [null, undefined, { id: 'a', type: 'sqlite' }]) {
      const app = Vue.createSSRApp(load('~/components/tools/DecisionTool.vue').default, {
        toolExecution: { status: 'success', tool_action: decision, result_json: { decision, changed: true, summarized: 1, items: [{}] } },
      })
      app.component('Icon', { props: ['name'], render() { return Vue.h('i', { 'data-icon': this.name }) } })
      app.provide(toolAgentIconKey, Vue.computed(() => offered))
      assert.equal((await renderToString(app)).match(/data-icon="([^"]+)"/)?.[1], icon, `${decision}: ${offered}`)
    }
  }
  console.log('Decision rows keep their own icon passed')
}

// A rejected eval run never started: no "running" label and nothing to stop.
{
  const rejected = { result_json: { success: false, status: null, run_id: null, rejected_reason: 'run_not_started', message: 'Promote these first' } }
  const html = await render('RunEvalTool', rejected, { systemCompletionId: 'sys' })
  assert.match(html, /tools\.runEval\.notStarted/)
  assert.match(html, /Promote these first/)
  assert.doesNotMatch(html, /tools\.runEval\.(running|stop)\b/)
  const live = await render('RunEvalTool', { status: 'running' }, { systemCompletionId: 'sys' })
  assert.match(live, /tools\.runEval\.running/)
  assert.match(live, /tools\.runEval\.stop\b/)
  console.log('Rejected eval run is not shown as running passed')
}
