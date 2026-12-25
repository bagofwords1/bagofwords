import assert from 'node:assert/strict'
import { createRequire, stripTypeScriptTypes } from 'node:module'
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

// Run: node tests/unit/scheduledTaskRunNowKeepsAgents.mjs
// The scheduled task window has a Run now button in its read-only summary and
// in its edit form. Both save the task first. The summary has no agent picker,
// so its save must leave the task's agents alone: an empty list means "use the
// report's agents" to the server, and the run would use the wrong agent.
//
// This runs the window's own script with the app's composables stubbed. The
// only thing played is the API (useMyFetch), which records what is sent.

const frontend = resolve(dirname(fileURLToPath(import.meta.url)), '../..')
const require = createRequire(join(frontend, 'package.json'))
const { parse, compileScript } = require('@vue/compiler-sfc')
const { computed, nextTick, ref, shallowReactive, watch } = require('vue')

Object.assign(globalThis, { computed, nextTick, ref, watch })

const scratch = mkdtempSync(join(tmpdir(), 'scheduled-task-run-now-'))
process.on('exit', () => rmSync(scratch, { recursive: true, force: true }))

const filename = join(frontend, 'components/ScheduledPromptModal.vue')
const { descriptor } = parse(readFileSync(filename, 'utf8'), { filename })
const builder = pathToFileURL(join(frontend, 'composables/useScheduleBuilder.ts')).href
const source = stripTypeScriptTypes(compileScript(descriptor, { id: 'modal', inlineTemplate: false }).content)
  .replace(/import \{[^}]*\} from ['"]vue['"]/, `const _defineComponent = c => c
const _mergeModels = a => a
const _useModel = () => globalThis.modalOpen`)
  .replace(/import (\w+) from '[^']+\.vue'/g, 'const $1 = null')
  .replace(/import \{ MarkdownRender \} from 'markstream-vue'/, 'const MarkdownRender = null')
  .replace(/from '@\/composables\/useScheduleBuilder'/, `from '${builder}'`)
const file = join(scratch, 'modal.mjs')
writeFileSync(file, source)
const { setup } = (await import(pathToFileURL(file).href)).default

const flush = () => new Promise(done => setImmediate(done))

const TASK = {
  id: 'task-1',
  user_id: 'me',
  title: 'Daily check',
  prompt: { content: 'Check the numbers', mode: 'chat' },
  cron_schedule: '0 8 * * *',
  is_active: true,
  spawn_new_report: true,
  data_source_ids: ['agent-b'],
  agent_folder_ids: [],
}

async function openWindow({ task = TASK, sharedTask } = {}) {
  const writes = []
  const toasts = []
  Object.assign(globalThis, {
    modalOpen: ref(true),
    useI18n: () => ({ t: key => key }),
    useToast: () => ({ add: toast => toasts.push(toast) }),
    useAppSettings: () => ({ smtpEnabled: ref(false) }),
    useAuth: () => ({ data: ref({ id: 'me' }) }),
    useCronLabel: () => ({ getCronLabel: () => '' }),
    useFormatDate: () => ({ formatDateTime: String, toDate: value => new Date(value) }),
    useReportActivity: () => ({ fetchActivity: () => {} }),
    usePermissions: () => ref(['full_admin_access']),
    loadAgentFolderOptions: async () => [],
    navigateTo: async () => {},
    useMyFetch: async (url, { method = 'GET', body } = {}) => {
      if (method !== 'GET') writes.push({ url, method, body })
      return { data: ref(method === 'GET' ? null : { id: task.id }), error: ref(null) }
    },
  })
  const props = shallowReactive({ reportId: 'report-1', scheduledPrompt: task, sharedTask })
  const vm = setup(props, { expose: () => {}, emit: () => {} })
  await flush()
  return {
    vm,
    writes,
    toasts,
    // Edit mounts the prompt box, which carries the agent picker.
    edit(agentIds) {
      vm.viewMode.value = false
      vm.promptBoxRef.value = {
        getText: () => task.prompt.content,
        getDataSources: () => agentIds.map(id => ({ id })),
        getFolderIds: () => [],
      }
    },
  }
}

const saves = writes => writes.filter(w => !w.url.endsWith('/trigger') && !w.url.endsWith('/enrollment'))
const triggers = writes => writes.filter(w => w.url.endsWith('/trigger'))

// Summary, a task with its own agent: the save says nothing about agents.
{
  const { vm, writes, toasts } = await openWindow()
  assert.equal(vm.viewMode.value, true, 'an existing task opens on its summary')
  await vm.runNow()
  assert.equal(saves(writes).length, 1)
  const { url, method, body } = saves(writes)[0]
  assert.equal(`${method} ${url}`, 'PUT /api/reports/report-1/scheduled-prompts/task-1')
  assert.ok(!('data_source_ids' in body) || body.data_source_ids === undefined,
    `Run now in the summary must not touch the task's agents, sent ${JSON.stringify(body.data_source_ids)}`)
  assert.equal(body.agent_folder_ids, undefined, 'nor its folders')
  assert.equal(triggers(writes).length, 1, 'and the task runs')
  assert.deepEqual(toasts.map(t => t.color), ['green'])
}

// The same for a task I share: this save would change it for everyone.
{
  const task = { ...TASK, template_id: 'shared-1' }
  const sharedTask = { id: 'shared-1', visibility: 'internal', user_ids: [], group_ids: [] }
  const { vm, writes } = await openWindow({ task, sharedTask })
  await vm.runNow()
  assert.equal(saves(writes).length, 1)
  const { url, method, body } = saves(writes)[0]
  assert.equal(`${method} ${url}`, 'PUT /shared-scheduled-tasks/shared-1')
  assert.equal(body.data_source_ids, undefined, 'Run now must not touch the shared task\'s agents')
  assert.equal(body.agent_folder_ids, undefined, 'nor its folders')
  assert.equal(triggers(writes).length, 1)
}

// Edit form: the pick is saved, before the run.
{
  const { vm, writes, edit } = await openWindow()
  edit(['agent-c'])
  await vm.runNow()
  assert.deepEqual(saves(writes)[0].body.data_source_ids, ['agent-c'], 'the form saves the agent picked in it')
  assert.ok(writes.indexOf(saves(writes)[0]) < writes.indexOf(triggers(writes)[0]), 'the run uses the saved pick')
}

// Edit form, pick cleared: back to the report's agents, on purpose.
{
  const { vm, writes, edit } = await openWindow()
  edit([])
  await vm.runNow()
  assert.deepEqual(saves(writes)[0].body.data_source_ids, [], 'clearing the pick in the form still clears it')
}

console.log('scheduledTaskRunNowKeepsAgents: ok')
