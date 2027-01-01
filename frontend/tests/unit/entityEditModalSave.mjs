import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

import ts from 'typescript'
import { ref } from 'vue'
import { createI18n } from 'vue-i18n'

// Run: node --experimental-strip-types tests/unit/entityEditModalSave.mjs
// The saved-query editor runs the query after Save (to fill its snapshot).
// useMyFetch answers a refused or failed run as { error }, so it used to vanish
// behind the success path: the editor closed with no word that the run failed.
// Save stays successful, and the run's reason is shown as a warning. The same
// holds when the run call throws instead (no organization, an aborted
// request): the entity is already saved, so the editor never reports the save
// as failed and never stays open for a second Save that would duplicate it.
// Any failure the editor shows reads as text, never as a validation array
// printed as JSON.

const read = (path) => readFileSync(new URL(path, import.meta.url), 'utf8')
const scriptOf = (sfc) => sfc.match(/<script[^>]*\bsetup\b[^>]*>([\s\S]*?)<\/script>/)[1]
const declarations = (script) => {
  const ast = ts.createSourceFile('c.ts', script, ts.ScriptTarget.Latest, true)
  const out = new Map()
  for (const s of ast.statements) {
    if (ts.isFunctionDeclaration(s) && s.name) out.set(s.name.text, s.getText(ast))
  }
  return out
}
const js = (parts) => ts.transpileModule(parts.join('\n'), { compilerOptions: { target: ts.ScriptTarget.ES2022 } }).outputText

const en = JSON.parse(read('../../../locales/en.json'))
const { global: i18n } = createI18n({ legacy: false, locale: 'en', missingWarn: false, fallbackWarn: false,
  messages: { en } })
const { t } = i18n
// The real composable, with the i18n it would get from Nuxt.
globalThis.useI18n = () => i18n
const { useErrorMessage } = await import('../../composables/useErrorMessage.ts')
const { getErrorMessage } = useErrorMessage()

const modal = read('../../components/entity/EntityEditModal.vue')
const fns = declarations(scriptOf(modal))

const refusal = { statusCode: 403, data: { detail: 'Query refused: writes are not allowed' } }
const validation = { statusCode: 422, data: { detail: [
  { loc: ['body', 'title'], msg: 'Field required', type: 'missing', input: 'typed title' },
] } }

async function save({ create, saveFailure = null, runFailure = null, runThrows = null, live = {}, warning = null, detail = undefined, edit = null }) {
  const calls = []
  const toasts = []
  const emitted = []
  const scope = {
    saving: ref(false), errorMsg: ref(''), open: ref(true),
    isCreate: ref(create), canCreateEntities: ref(true),
    form: ref({ type: 'model', title: 'Orders', description: null, status: 'published', data_source_ids: ['ds-1'], ...live }),
    code: ref('def generate_df(ds_clients, excel_files, params): ...'), savedCode: ref(''),
    paramSpecs: ref([]), cleanParamSpecs: () => [], selectedIds: ref(['ds-1']),
    props: { entityId: create ? null : 'e-1', detail },
    // The dashboards warning: null (not mounted) skips it; otherwise it answers ask().
    dashWarning: ref(warning),
    emit: (name, value) => emitted.push(name), t, toast: { add: (n) => toasts.push(n) }, getErrorMessage,
    // A failed request comes back as { error }; a call that cannot be made
    // at all (runThrows) rejects.
    useMyFetch: async (url, opts) => {
      calls.push([url, opts.method, opts.body])
      if (runThrows && url.endsWith('/run')) throw runThrows
      const failure = url.endsWith('/run') ? runFailure : saveFailure
      return { data: ref(failure ? null : { id: 'e-1', status: 'published', global_status: 'approved' }), error: ref(failure) }
    },
  }
  assert.ok(fns.has('onSave'), 'the editor saves with onSave')
  if (edit) edit(scope)
  const helpers = ['changesWhatDashboardsRead', 'definitionChanged', 'warnIfRunFailed', 'runAfterSave', 'liveFields'].filter((name) => fns.has(name)).map((name) => fns.get(name))
  const onSave = new Function(...Object.keys(scope), `${js([...helpers, fns.get('onSave')])}\nreturn onSave`)(...Object.values(scope))
  await onSave()
  return { calls, toasts, emitted, errorMsg: scope.errorMsg.value, open: scope.open.value }
}

for (const create of [true, false]) {
  const kind = create ? 'a new query' : 'an edited query'
  let r = await save({ create, runFailure: refusal })
  assert.ok(r.calls.some(([url]) => url.endsWith('/run')), `${kind} is run after Save`)
  assert.deepEqual(r.emitted, ['saved'], `${kind}: Save still succeeds when its run fails`)
  assert.equal(r.open, false, `${kind}: the editor closes`)
  const warnings = r.toasts.filter((n) => n.color === 'amber')
  assert.equal(warnings.length, 1, `${kind}: one warning for the failed run`)
  assert.equal(warnings[0].title, en.entityCreate.savedRunFailed, `${kind}: the warning says the run failed`)
  assert.equal(warnings[0].description, refusal.data.detail, `${kind}: the warning gives the run's reason`)
  assert.ok(!r.toasts.some((n) => n.color === 'red'), `${kind}: no error toast, the save worked`)

  // What is thrown: an error of the client's own (shown as the plain "run
  // failed" line, never as raw error text), or a fetch error carrying the
  // server's reason.
  for (const [thrown, shown] of [
    [new Error('No organization selected'), en.queries.runFailed],
    [{ name: 'AbortError', message: 'The request was aborted' }, en.queries.runFailed],
    [Object.assign(new Error('403 Forbidden'), refusal), refusal.data.detail],
  ]) {
    r = await save({ create, runThrows: thrown })
    assert.equal(r.calls.filter(([url]) => url.endsWith('/run')).length, 1, `${kind}: the run was tried once`)
    assert.deepEqual(r.emitted, ['saved'], `${kind}: Save still succeeds when its run throws`)
    assert.equal(r.open, false, `${kind}: the editor closes, so Save cannot be pressed again`)
    assert.equal(r.errorMsg, '', `${kind}: no save error`)
    assert.ok(!r.toasts.some((n) => n.color === 'red'), `${kind}: no "save failed" toast, the save worked`)
    const thrownWarnings = r.toasts.filter((n) => n.color === 'amber')
    assert.equal(thrownWarnings.length, 1, `${kind}: one warning for the run that threw`)
    assert.equal(thrownWarnings[0].title, en.entityCreate.savedRunFailed)
    assert.equal(thrownWarnings[0].description, shown, `${kind}: the warning gives the reason when there is one`)
    if (create) assert.equal(r.toasts.filter((n) => n.color === 'green').length, 1, 'a new query is still announced')
  }

  r = await save({ create })
  assert.ok(!r.toasts.some((n) => n.color === 'amber'), `${kind}: a good run warns of nothing`)
  assert.deepEqual(r.emitted, ['saved'])

  r = await save({ create, saveFailure: validation })
  assert.equal(r.errorMsg, 'title: Field required', `${kind}: a validation failure reads as text`)
  assert.ok(!r.errorMsg.includes('typed title'), 'never the submitted value')
  assert.deepEqual(r.emitted, [], `${kind}: a failed save keeps the editor open`)
  assert.equal(r.toasts.filter((n) => n.color === 'red').length, 1)
  assert.equal(r.toasts[0].description, 'title: Field required')
}
console.log('PASS: Save stays successful and warns with the reason when its run fails')

// The live setting goes out with the save: a max age only as a pair, and
// turning it off clears it.
for (const create of [true, false]) {
  const kind = create ? 'a new query' : 'an edited query'
  const bodyOf = async (live) => (await save({ create, live })).calls.find(([url]) => !url.endsWith('/run'))[2]
  let body = await bodyOf({ auto_refresh_enabled: true, auto_refresh_interval: 5, auto_refresh_interval_unit: 'minutes' })
  assert.equal(body.auto_refresh_enabled, true, `${kind}: Live is saved`)
  assert.equal(body.auto_refresh_interval, 5)
  assert.equal(body.auto_refresh_interval_unit, 'minutes')
  body = await bodyOf({ auto_refresh_enabled: true, auto_refresh_interval: 5 })
  assert.equal(body.auto_refresh_interval, null, `${kind}: a max age without a unit is not sent`)
  assert.equal(body.auto_refresh_interval_unit, null)
  body = await bodyOf({})
  assert.equal(body.auto_refresh_enabled, false, `${kind}: Live off is saved as off`)
}
console.log('PASS: Save sends the live setting')

// Before an edit that changes what published dashboards read, the editor asks
// through the dashboards warning; cancelling it saves nothing. A create, or an
// edit that changes nothing dashboards read, does not ask.
{
  const asked = []
  const warning = (answer) => ({ ask: async (id, kind) => { asked.push([id, kind]); return answer } })
  const detail = { status: 'published', data_sources: [{ id: 'ds-1' }], parameters: [] }
  const editCode = (scope) => { scope.savedCode.value = 'old code' }
  let r = await save({ create: false, warning: warning(false), detail, edit: editCode })
  assert.deepEqual(asked, [['e-1', 'edit']], 'a code edit asks with kind "edit"')
  assert.equal(r.calls.length, 0, 'cancelling the warning saves nothing')
  assert.deepEqual(r.emitted, [], 'and the editor stays open')
  asked.length = 0
  r = await save({ create: false, warning: warning(true), detail, edit: editCode })
  assert.equal(asked.length, 1)
  assert.deepEqual(r.emitted, ['saved'], 'confirming the warning saves')
  asked.length = 0
  r = await save({ create: false, warning: warning(false), detail, live: { status: 'draft' }, edit: (scope) => { scope.savedCode.value = scope.code.value } })
  assert.deepEqual(asked, [['e-1', 'unpublish']], 'leaving "published" asks with kind "unpublish"')
  asked.length = 0
  r = await save({ create: false, warning: warning(false), detail, edit: (scope) => { scope.savedCode.value = scope.code.value } })
  assert.equal(asked.length, 0, 'an edit that changes nothing dashboards read does not ask')
  assert.deepEqual(r.emitted, ['saved'])
  r = await save({ create: true, warning: warning(false), detail })
  assert.equal(asked.length, 0, 'a new query does not ask')
}
console.log('PASS: an edit that changes what dashboards read asks first, and cancelling saves nothing')

// The stored rows answer the code, parameters and agents they ran with: after
// a change to any of them the query runs again, or its readers get no rows.
{
  const detail = { status: 'published', data_sources: [{ id: 'ds-1' }], parameters: [{ name: 'region' }] }
  const ran = async (change) => (await save({ create: false, detail, edit: (scope) => {
    scope.savedCode.value = scope.code.value
    scope.cleanParamSpecs = (specs) => specs
    scope.paramSpecs.value = [{ name: 'region' }]
    change(scope)
  } })).calls.some(([url]) => url.endsWith('/run'))
  assert.equal(await ran((s) => { s.paramSpecs.value = [{ name: 'region', default: 'EU' }] }), true, 'a parameter edit runs the query')
  assert.equal(await ran((s) => { s.selectedIds.value = ['ds-1', 'ds-2'] }), true, 'an agent edit runs the query')
  assert.equal(await ran((s) => { s.form.value.title = 'Renamed' }), false, 'a rename does not')
}
console.log('PASS: Save runs the query again when its definition changed')

async function preview(failure) {
  const scope = {
    running: ref(false), runError: ref(''), result: ref({ rows: [1] }), appliedParams: ref(null),
    isCreate: ref(false), code: ref('code'), paramSpecs: ref([]), paramTestValues: ref({}),
    cleanParamSpecs: () => [], collectTestValues: () => ({}), selectedIds: ref([]),
    props: { entityId: 'e-1' }, stamp: () => {}, t, getErrorMessage,
    useMyFetch: async () => ({ data: ref(null), error: ref(failure) }),
  }
  const run = new Function(...Object.keys(scope), `${js([fns.get('run')])}\nreturn run`)(...Object.values(scope))
  await run()
  return { runError: scope.runError.value, result: scope.result.value }
}

let p = await preview(validation)
assert.equal(p.runError, 'title: Field required', 'a validation failure of a run reads as text')
assert.equal(p.result, null)
p = await preview(refusal)
assert.equal(p.runError, refusal.data.detail, 'a refused run shows its reason')
p = await preview({ statusCode: 500, data: {} })
assert.equal(p.runError, en.queries.runFailed, 'with no reason the run says it failed')
console.log('PASS: a failed run in the editor reads as text')
