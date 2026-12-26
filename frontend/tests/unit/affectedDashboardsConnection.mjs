import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

import ts from 'typescript'
import { createI18n } from 'vue-i18n'

// Run: node tests/unit/affectedDashboardsConnection.mjs
// A dashboard owner's notice about a connection removed from the dashboard's
// agent, or deleted (backend connection_dependencies): one line per removed
// connection naming the queries that use it, and a Fix request that says how
// the code reaches it, what the agent has left, and how to fix. With nothing
// left, the request does not ask to move to another connection. Never the
// schema-change or saved-query wording.

const read = (path) => readFileSync(new URL(path, import.meta.url), 'utf8')
const scriptOf = (sfc) => sfc.match(/<script[^>]*\bsetup\b[^>]*>([\s\S]*?)<\/script>/)[1]

// Top-level functions and `const x = (...) =>` helpers of the component, by name.
function declarations(script) {
  const ast = ts.createSourceFile('c.ts', script, ts.ScriptTarget.Latest, true)
  const out = new Map()
  for (const s of ast.statements) {
    if (ts.isFunctionDeclaration(s) && s.name) out.set(s.name.text, s.getText(ast))
    if (ts.isVariableStatement(s)) {
      for (const d of s.declarationList.declarations) {
        if (ts.isIdentifier(d.name) && d.initializer && ts.isArrowFunction(d.initializer)) out.set(d.name.text, s.getText(ast))
      }
    }
  }
  return out
}
const js = (parts) => ts.transpileModule(parts.join('\n'), { compilerOptions: { target: ts.ScriptTarget.ES2022 } }).outputText

const fns = declarations(scriptOf(read('../../components/notifications/AffectedDashboards.vue')))
const NAMES = ['iso', 'issueText', 'removals', 'isEntity', 'isStale', 'entityWhat', 'entityGroups', 'entityLines',
  'entityFixPrompt', 'isConnection', 'connectionGroups', 'connectionWhat', 'connectionLines', 'connectionFixPrompt',
  'problemLines', 'addedLines', 'fixPrompt']

function load(lang) {
  const messages = { [lang]: JSON.parse(read(`../../../locales/${lang}.json`)) }
  const { global: i18n } = createI18n({ legacy: false, locale: lang, missingWarn: false, fallbackWarn: false, messages })
  const scope = { t: i18n.t, locale: { value: lang }, ISSUE_KEYS: {} }
  const body = NAMES.filter((n) => fns.has(n)).map((n) => fns.get(n))
  const out = new Function(...Object.keys(scope),
    `${js(body)}\nreturn { problemLines, addedLines, fixPrompt }`)(...Object.values(scope))
  return { ...out, en: messages[lang] }
}

const problem = (kind, extra = {}) => ({ kind, agent: 'Sales', connection: 'Warehouse', ref: 'Sales:Warehouse',
  remaining: ['Lake'], ...extra })
const dashboard = (problems) => ({ id: 'd1', title: 'Monthly sales', link: '/d/d1', can_fix: true,
  status: 'will_fail', problems, detected_at: '2026-12-20T10:00:00Z' })

const plain = (s) => s.replace(/[\u2068\u2069]/g, '')

for (const lang of ['en', 'he']) {
  const { problemLines, addedLines, fixPrompt, en } = load(lang)
  const C = en.notifications.dashboards.connectionPrompt

  // Unlinked: one line for the two queries that use the connection.
  const d = dashboard([problem('connection_unlinked', { query: 'Revenue' }),
                       problem('connection_unlinked', { query: 'Orders' })])
  const lines = problemLines(d).map(plain)
  assert.equal(lines.length, 1, `${lang}: one line per removed connection`)
  assert.ok(lines[0].includes('Revenue, Orders') && lines[0].includes('Warehouse') && lines[0].includes('Sales'),
    `${lang}: the line names the queries, the connection and the agent`)
  assert.deepEqual(addedLines(d), [], `${lang}: no "nothing added" line from the schema notice`)

  let prompt = fixPrompt(d)
  assert.ok(prompt.includes('"Revenue", "Orders"') && prompt.includes('Monthly sales'), `${lang}: names the dashboard and queries`)
  assert.ok(prompt.includes('ds_clients["Sales:Warehouse"]'), `${lang}: says how the code reaches it`)
  assert.ok(prompt.includes('Lake'), `${lang}: lists what the agent has left`)
  assert.ok(prompt.includes(C.stepOther.slice(3, 30)), `${lang}: asks to move to another connection`)
  assert.ok(/^1\. /m.test(prompt) && /^2\. /m.test(prompt), `${lang}: the steps are numbered`)
  assert.ok(!prompt.includes('#. '), `${lang}: no unnumbered step left`)
  assert.ok(!prompt.includes(en.notifications.dashboards.prompt.removedHeading), `${lang}: not the schema wording`)

  // Deleted, nothing left on the agent: no step to move to another connection.
  const gone = dashboard([problem('connection_deleted', { query: 'Revenue', ref: 'Sales', remaining: [] })])
  assert.ok(plain(problemLines(gone)[0]).includes('Warehouse'))
  prompt = fixPrompt(gone)
  assert.ok(prompt.includes(C.noneLeft), `${lang}: says the agent has no other connection`)
  assert.ok(!prompt.includes(C.stepOther.slice(3, 30)), `${lang}: does not ask to move when nothing is left`)
  assert.ok(prompt.includes('ds_clients["Sales"]'), `${lang}: the bare key too`)
}
console.log('PASS: a removed connection reads as its own notice, with its own Fix request')
