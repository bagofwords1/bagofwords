<template>
  <!-- One form for a new watch and for editing one, opened from a result, a
       citation, the Watches tab or a watch (useWatches().openForm). -->
  <UModal v-model="isOpen" :ui="{ width: 'sm:max-w-xl' }">
    <div class="flex max-h-[88vh] flex-col" data-testid="watch-form">
      <div class="flex items-center justify-between border-b border-line px-5 py-3">
        <h3 class="text-sm font-semibold text-ink">{{ $t(editing ? 'watches.edit' : 'watches.new') }}</h3>
        <UButton color="gray" variant="ghost" size="xs" icon="i-heroicons-x-mark" :aria-label="$t('common.close')" @click="isOpen = false" />
      </div>

      <div class="flex-1 space-y-4 overflow-y-auto px-5 py-4">
        <!-- Nothing chosen yet: a saved query -->
        <div v-if="!source">
          <label class="mb-1 block text-xs text-ink-muted">{{ $t('watches.pickSource') }}</label>
          <USelectMenu v-if="saved.length || !savedLoaded" v-model="savedId" :options="saved" searchable value-attribute="id" option-attribute="title"
                       size="sm" :loading="!savedLoaded" :placeholder="$t('watches.pickSourcePlaceholder')" data-testid="watch-source">
            <template #label><span class="truncate text-xs">{{ $t('watches.pickSourcePlaceholder') }}</span></template>
          </USelectMenu>
          <p class="mt-2 text-xs text-ink-muted">{{ $t(savedLoaded && !saved.length ? 'watches.noSaved' : 'watches.pickSourceHint') }}</p>
          <button type="button" class="mt-2 text-xs text-blue-600 hover:underline dark:text-blue-400" @click="toChat($t('watches.describeNew'))">{{ $t('watches.describeInChat') }}</button>
        </div>

        <template v-else>
          <div>
            <label class="mb-1 block text-xs text-ink-muted" for="watch-title">{{ $t('watches.title') }}</label>
            <UInput id="watch-title" v-model="title" size="sm" maxlength="120" :placeholder="$t('watches.titlePlaceholder')" data-testid="watch-title" />
          </div>

          <div v-if="previewing && !columns.length" class="flex items-center gap-2 py-6 text-xs text-ink-muted">
            <Spinner class="h-3.5 w-3.5" /> {{ $t('watches.running') }}
          </div>
          <div v-else-if="refusal" class="rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900 dark:border-amber-900/60 dark:bg-amber-950/30 dark:text-amber-200" data-testid="watch-refused">
            {{ refusal }}
          </div>

          <template v-if="columns.length">
            <div v-if="preview?.fixed_dates?.length" class="flex items-center gap-2 rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900 dark:border-amber-900/60 dark:bg-amber-950/30 dark:text-amber-200" data-testid="watch-fixed-dates">
              <span class="flex-1">{{ $t('watches.fixedDates') }}</span>
              <button type="button" class="shrink-0 font-medium underline" @click="toChat($t('watches.fixPrompt', { title: preview.title || title }))">{{ $t('watches.fixInChat') }}</button>
            </div>

            <!-- Rule -->
            <section>
              <div class="mb-1.5 text-xs text-ink-muted">{{ $t('watches.tellMeWhen') }}</div>
              <div v-if="!hasRows && conditions.length > 1" class="mb-2 text-xs text-ink-2">
                <i18n-t :keypath="rows === 'sum' || rows === 'avg' ? 'watches.sameTotals' : 'watches.sameRow'" tag="span">
                  <template #match>
                    <select v-model="match" class="watch-select" data-testid="watch-match">
                      <option value="all">{{ $t('watches.matchAll') }}</option>
                      <option value="any">{{ $t('watches.matchAny') }}</option>
                    </select>
                  </template>
                </i18n-t>
              </div>
              <div v-if="!hasRows" class="space-y-2">
                <div v-for="(c, i) in conditions" :key="i" class="flex flex-wrap items-center gap-2" :data-testid="`watch-condition-${i}`">
                  <select :value="c.column" class="watch-select max-w-[11rem]" :aria-label="$t('watches.column')" data-testid="watch-column" @change="setColumn(i, ($event.target as HTMLSelectElement).value)">
                    <option v-for="col in columnsFor(c)" :key="col.name" :value="col.name">{{ col.name }}</option>
                  </select>
                  <!-- No values yet, so nothing tells the type: the person does -->
                  <select v-if="isEmptyColumn(c)" :value="c.type" class="watch-select" :aria-label="$t('watches.columnType')" data-testid="watch-type" @change="setType(i, ($event.target as HTMLSelectElement).value)">
                    <option v-for="(_, k) in WATCH_OPERATORS" :key="k" :value="k">{{ $t(`watches.type.${k}`) }}</option>
                  </select>
                  <select v-model="c.op" class="watch-select" :aria-label="$t('watches.condition')" data-testid="watch-op" @change="onOp(c)">
                    <option v-for="op in WATCH_OPERATORS[c.type]" :key="op" :value="op">{{ $t(`watches.op.${op}`) }}</option>
                  </select>
                  <template v-if="c.type !== 'bool'">
                    <input v-if="c.type === 'number' || c.op === 'older_than'" v-model="c.value" type="number" step="any" class="watch-input nums w-28" :aria-label="$t('watches.value')" data-testid="watch-value" />
                    <input v-else-if="c.type === 'date'" v-model="c.value" type="date" class="watch-input" :aria-label="$t('watches.value')" data-testid="watch-value" />
                    <input v-else v-model="c.value" type="text" class="watch-input w-36" :aria-label="$t('watches.value')" data-testid="watch-value" />
                    <select v-if="c.op === 'older_than'" v-model="c.unit" class="watch-select" data-testid="watch-unit">
                      <option value="hours">{{ $t('watches.unit.hours') }}</option>
                      <option value="days">{{ $t('watches.unit.days') }}</option>
                    </select>
                  </template>
                  <UButton v-if="conditions.length > 1" color="gray" variant="ghost" size="2xs" icon="i-heroicons-x-mark" :aria-label="$t('watches.removeCondition')" @click="conditions.splice(i, 1)" />
                </div>
              </div>
              <div class="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1">
                <button v-if="!hasRows && conditions.length < 10" type="button" class="text-xs text-blue-600 hover:underline dark:text-blue-400" data-testid="watch-add-condition" @click="addCondition">+ {{ $t('watches.addCondition') }}</button>
                <label class="inline-flex items-center gap-1.5 text-xs text-ink-2">
                  <input v-model="hasRows" type="checkbox" class="rounded border-line-strong text-blue-600" data-testid="watch-has-rows" /> {{ $t('watches.anyRows') }}
                </label>
              </div>
              <p class="mt-2 text-xs text-ink-muted" data-testid="watch-latest" aria-live="polite">
                <template v-if="result">
                  {{ $t('watches.latestValue') }}: <span class="font-medium text-ink nums">{{ latest }}</span>
                  <span v-if="result.matched" class="block text-amber-700 dark:text-amber-300">{{ $t('watches.wouldTrip') }}</span>
                </template>
                <span v-else>&nbsp;</span>
              </p>
              <p class="text-xs text-ink-muted">
                {{ $t('watches.needElse') }}
                <button type="button" class="text-blue-600 hover:underline dark:text-blue-400" data-testid="watch-describe" @click="toChat($t(editing ? 'watches.editPrompt' : 'watches.describePrompt', { title: preview?.title || title }))">{{ $t('watches.describeInChat') }}</button>
              </p>
            </section>

            <!-- Schedule -->
            <section>
              <div class="mb-1.5 text-xs text-ink-muted">{{ $t('watches.check') }}</div>
              <div class="flex flex-wrap items-center gap-2 text-xs text-ink-2">
                <div class="flex w-fit gap-0.5 rounded bg-surface-muted p-0.5">
                  <button v-for="k in (['daily', 'interval'] as const)" :key="k" type="button" class="watch-seg" :class="{ 'is-on': schedule === k }" :aria-pressed="schedule === k" :data-testid="`watch-schedule-${k}`" @click="schedule = k">{{ $t(`watches.${k}`) }}</button>
                </div>
                <template v-if="schedule === 'daily'">
                  <select v-model="dayMode" class="watch-select" data-testid="watch-days">
                    <option value="*">{{ $t('watches.everyDay') }}</option>
                    <option value="1-5">{{ $t('watches.weekdays') }}</option>
                    <option value="set">{{ $t('watches.setDays') }}</option>
                    <option v-if="otherCron" value="keep">{{ scheduleText({ cron_schedule: otherCron }) }}</option>
                  </select>
                  <template v-if="dayMode !== 'keep'">
                    {{ $t('watches.at') }}
                    <input v-model="time" type="time" required class="watch-input nums" data-testid="watch-time" />
                  </template>
                </template>
                <template v-else>
                  {{ $t('watches.every') }}
                  <input v-model.number="every" type="number" min="1" class="watch-input nums w-16" data-testid="watch-every" />
                  <select v-model="everyUnit" class="watch-select" data-testid="watch-every-unit">
                    <option value="minutes">{{ $t('watches.minutes') }}</option>
                    <option value="hours">{{ $t('watches.hours') }}</option>
                  </select>
                </template>
              </div>
              <div v-if="schedule === 'daily' && dayMode === 'set'" class="mt-2 flex flex-wrap gap-1">
                <button v-for="(key, d) in DAY_KEYS" :key="key" type="button" class="rounded border px-2 py-0.5 text-2xs" :class="days.includes(d) ? 'border-blue-500 bg-blue-50 text-blue-700 dark:bg-blue-950/40 dark:text-blue-300' : 'border-line text-ink-muted'" :aria-pressed="days.includes(d)" @click="toggleDay(d)">{{ $t(`scheduled.${key}`) }}</button>
              </div>
              <p v-if="schedule === 'daily' && settings" class="mt-1 text-2xs text-ink-muted">{{ $t('watches.timezone', { tz: settings.timezone }) }}</p>
              <p v-else-if="tooShort && minInterval > 1" class="mt-1 text-2xs text-red-600 dark:text-red-400" data-testid="watch-too-short">{{ $t('watches.shortest', { n: minInterval }) }}</p>
            </section>

            <!-- Action -->
            <section>
              <div class="mb-1.5 text-xs text-ink-muted">{{ $t('watches.whenItTrips') }}</div>
              <div class="flex w-fit gap-0.5 rounded bg-surface-muted p-0.5">
                <button type="button" class="watch-seg" :class="{ 'is-on': action === 'notify' }" :aria-pressed="action === 'notify'" data-testid="watch-action-notify" @click="action = 'notify'">{{ $t('watches.notifyMe') }}</button>
                <button type="button" class="watch-seg" :class="{ 'is-on': action === 'prompt' }" :aria-pressed="action === 'prompt'" data-testid="watch-action-prompt" @click="action = 'prompt'">{{ $t('watches.runPrompt') }}</button>
              </div>
              <p class="mt-1.5 text-2xs text-ink-muted">{{ $t(action === 'notify' ? 'watches.notifyHint' : 'watches.promptHint') }}</p>
              <div v-show="action === 'prompt'" class="mt-2">
                <PromptBoxV2
                  v-if="promptMounted"
                  ref="promptBox"
                  :initialSelectedDataSources="agentObjects"
                  :initial-folder-ids="editing?.agent_folder_ids || []"
                  :initialModel="editing?.prompt?.model_id || ''"
                  :initialEffort="editing?.prompt?.reasoning_effort || ''"
                  :persistSelection="false"
                  :textareaContent="editing?.prompt?.content || ''"
                  :hideScheduleButton="true"
                  :hideSubmitButton="true"
                  :flush="true"
                  :rows="3"
                  data-testid="watch-prompt"
                />
                <div v-if="host" class="mt-2 text-xs text-ink-2">
                  <label class="flex flex-wrap items-center gap-2">
                    {{ $t('watches.runsIn') }}
                    <select v-model="runHere" class="watch-select max-w-[18rem]" data-testid="watch-runs-in">
                      <option :value="true">{{ $t('watches.runsHere', { title: host.title || $t('prompt.untitled') }) }}</option>
                      <option :value="false">{{ $t('watches.runsNew') }}</option>
                    </select>
                  </label>
                  <p v-if="runHere && host.shared" class="mt-1 text-2xs text-amber-700 dark:text-amber-300" data-testid="watch-runs-shared">{{ $t('watches.runsHereShared') }}</p>
                </div>
                <label v-if="promptMounted" class="mt-2 flex items-start gap-2 text-xs text-ink-2">
                  <WatchToggle :on="autoRun" :label="$t('watches.autoRun')" class="mt-0.5" data-testid="watch-auto-run" @toggle="autoRun = $event" />
                  <span>{{ $t('watches.autoRun') }}<span class="block text-2xs text-ink-muted">{{ $t(autoRun ? 'watches.autoRunOnHint' : 'watches.autoRunOffHint') }}</span></span>
                </label>
              </div>
            </section>

            <!-- More options -->
            <section>
              <button type="button" class="inline-flex items-center gap-1 text-xs text-ink-2 hover:text-ink" :aria-expanded="more" data-testid="watch-more" @click="more = !more">
                <Icon :name="more ? 'heroicons-chevron-down' : 'heroicons-chevron-right'" class="h-3 w-3 rtl-flip" /> {{ $t('watches.moreOptions') }}
              </button>
              <div v-if="more" class="mt-2 space-y-2.5 text-xs text-ink-2">
                <div v-if="!hasRows" class="flex flex-wrap items-center gap-2">
                  {{ $t('watches.rows') }}
                  <select v-model="rows" class="watch-select" data-testid="watch-rows">
                    <option value="latest">{{ $t('watches.rowsLatest') }}</option>
                    <option value="any">{{ $t('watches.rowsAny') }}</option>
                    <option v-if="allNumbers" value="sum">{{ $t('watches.rowsSum') }}</option>
                    <option v-if="allNumbers" value="avg">{{ $t('watches.rowsAvg') }}</option>
                  </select>
                </div>
                <div class="flex flex-wrap items-center gap-2">
                  {{ $t('watches.tripAfter') }}
                  <input v-model.number="tripAfter" type="number" min="1" max="20" class="watch-input nums w-16" data-testid="watch-trip-after" /> {{ $t('watches.checksInARow') }}
                </div>
                <label class="flex items-center gap-2"><input v-model="notifyNormal" type="checkbox" class="rounded border-line-strong text-blue-600" /> {{ $t('watches.tellNormal') }}</label>
                <label class="flex flex-wrap items-center gap-2">
                  <input v-model="remind" type="checkbox" class="rounded border-line-strong text-blue-600" data-testid="watch-remind" /> {{ $t('watches.remindEvery') }}
                  <input v-model.number="remindHours" type="number" min="1" max="720" :disabled="!remind" class="watch-input nums w-16 disabled:opacity-50" /> {{ $t('watches.whileTripped') }}
                </label>
              </div>
            </section>
            <p v-if="editing" class="text-2xs text-ink-muted">{{ $t('watches.restartNote') }}</p>
          </template>
        </template>
      </div>

      <div class="flex items-center justify-end gap-2 border-t border-line px-5 py-3">
        <p v-if="error" class="me-auto text-xs text-red-600 dark:text-red-400" role="alert" data-testid="watch-error">{{ error }}</p>
        <UButton color="gray" variant="ghost" size="xs" @click="isOpen = false">{{ $t('common.cancel') }}</UButton>
        <UButton color="blue" size="xs" :loading="saving" :disabled="!ready" data-testid="watch-save" @click="save">{{ $t(editing ? 'common.save' : 'watches.start') }}</UButton>
      </div>
    </div>
  </UModal>
</template>

<script setup lang="ts">
import PromptBoxV2 from '~/components/prompt/PromptBoxV2.vue'
import Spinner from '~/components/Spinner.vue'
import WatchToggle from '~/components/watches/WatchToggle.vue'
import { WATCH_OPERATORS, dailySchedule, headlineValue, valueText, type WatchCondition, type WatchRule } from '~/utils/watches'

const DAY_KEYS = ['daySun', 'dayMon', 'dayTue', 'dayWed', 'dayThu', 'dayFri', 'daySat']

const { form, settings, ensure, request, replace } = useWatches()
const { getErrorMessage } = useErrorMessage()
const toChatNow = useWatchChat()
const scheduleText = useWatchSchedule()
const toast = useToast()
const { t } = useI18n()

const isOpen = computed({ get: () => !!form.value, set: (v) => { if (!v) form.value = null } })
const editing = computed(() => form.value?.watch || null)

const source = ref<Record<string, string> | null>(null)
const saved = ref<{ id: string; title: string }[]>([])
const savedLoaded = ref(false)
const savedId = ref<string | null>(null)

const title = ref('')
const preview = ref<any>(null)
const previewing = ref(false)
const refusal = ref('')
const columns = computed<{ name: string; type: any; empty?: boolean }[]>(() => preview.value?.columns || [])
const result = computed(() => (complete.value ? preview.value?.result : null))
const latest = computed(() => {
  const v = result.value?.value
  if (!v) return ''
  return conditions.value.length > 1 ? valueText(v, t) : headlineValue(ruleBody(), v, t) || valueText(v, t) || t('watches.emptyValue')
})

const hasRows = ref(false)
const match = ref<'all' | 'any'>('all')
const rows = ref<'latest' | 'any' | 'sum' | 'avg'>('any')
const conditions = ref<WatchCondition[]>([])
const allNumbers = computed(() => conditions.value.every((c) => c.type === 'number'))
watch(allNumbers, (v) => { if (!v && (rows.value === 'sum' || rows.value === 'avg')) rows.value = 'any' })

const schedule = ref<'daily' | 'interval'>('daily')
const dayMode = ref('*')
// A schedule set in chat that these controls can't show ("the 1st of the month"): kept as it is.
const otherCron = ref('')
const days = ref<number[]>([1])
const time = ref('08:00')
const every = ref(60)
const everyUnit = ref<'minutes' | 'hours'>('minutes')

const action = ref<'notify' | 'prompt'>('notify')
const promptMounted = ref(false)
watch(action, (v) => { if (v === 'prompt') promptMounted.value = true })
const promptBox = ref<any>(null)
const agentObjects = ref<any[]>([])
const autoRun = ref(true)
// The person's conversation the result is in: the prompt runs there unless they choose otherwise.
const host = computed<{ id: string; title: string; shared: boolean } | null>(() => editing.value?.run_report || preview.value?.report || null)
const runHere = ref(true)

const more = ref(false)
const tripAfter = ref(1)
const notifyNormal = ref(true)
const remind = ref(false)
const remindHours = ref(24)

const saving = ref(false)
const error = ref('')

const intervalMinutes = computed(() => Number(every.value || 0) * (everyUnit.value === 'hours' ? 60 : 1))
const minInterval = computed(() => (editing.value?.shared ? settings.value?.shared_min_interval_minutes : settings.value?.min_interval_minutes) || 1)
const tooShort = computed(() => schedule.value === 'interval' && intervalMinutes.value < minInterval.value)
const filled = (c: WatchCondition) => c.type === 'bool' || (c.value !== null && c.value !== undefined && String(c.value).trim() !== '')
const complete = computed(() => hasRows.value || (conditions.value.length > 0 && conditions.value.every(filled)))
const ready = computed(() => !!source.value && !!columns.value.length && complete.value && !!title.value.trim() && !tooShort.value
  && (schedule.value === 'interval' || (!!time.value && (dayMode.value !== 'set' || days.value.length > 0))))

function reset() {
  const w = editing.value
  source.value = w ? { watch_id: w.id } : (form.value?.source as any) || null
  title.value = w?.title || form.value?.title || ''
  preview.value = null; refusal.value = ''; error.value = ''; savedId.value = null
  hasRows.value = !!w?.rule?.has_rows
  match.value = w?.rule?.match || 'all'
  rows.value = w?.rule?.rows || 'any'
  conditions.value = (w?.rule?.conditions || []).map((c: any) => ({ ...c }))
  schedule.value = w?.interval_minutes ? 'interval' : 'daily'
  if (w?.interval_minutes) {
    everyUnit.value = w.interval_minutes % 60 === 0 ? 'hours' : 'minutes'
    every.value = everyUnit.value === 'hours' ? w.interval_minutes / 60 : w.interval_minutes
  } else { every.value = 60; everyUnit.value = 'minutes' }
  const daily = dailySchedule(w?.cron_schedule || '0 8 * * *')
  otherCron.value = daily ? '' : w.cron_schedule
  time.value = daily?.time || '08:00'
  dayMode.value = daily?.dayMode || 'keep'
  days.value = daily?.days || [1]
  promptMounted.value = false
  action.value = w?.action || 'notify'
  agentObjects.value = []
  autoRun.value = w?.auto_run ?? true
  runHere.value = w?.action === 'prompt' ? !!w.run_report : true
  tripAfter.value = w?.trip_after || 1
  notifyNormal.value = w?.notify_on_normal ?? true
  remind.value = !!w?.remind_every_hours
  remindHours.value = w?.remind_every_hours || 24
  more.value = !!(w && (w.trip_after > 1 || w.remind_every_hours || !w.notify_on_normal))
}

watch(form, async (req) => {
  if (!req) return
  reset()
  await ensure()
  if (source.value) await start()
  else loadSaved()
}, { immediate: true })
watch(savedId, (id) => {
  if (!id) return
  source.value = { entity_id: id }
  title.value = saved.value.find((s) => s.id === id)?.title || ''
  start()
})

async function loadSaved() {
  savedLoaded.value = false
  try {
    saved.value = ((await request<any[]>('/entities')) || []).map((e) => ({ id: String(e.id), title: e.title || e.slug }))
  } catch { saved.value = [] } finally { savedLoaded.value = true }
}

// First run: the columns, and a sensible first condition on them.
async function start() {
  await runPreview(editing.value ? editing.value.rule : null)
  if (!preview.value) return
  if (!editing.value) {
    title.value = title.value || preview.value.title || ''
    rows.value = preview.value.default_rows || 'any'
    if (!conditions.value.length) addCondition()
  }
  const ids = editing.value?.agent_ids?.length ? editing.value.agent_ids : preview.value.data_source_ids || []
  agentObjects.value = await agentsById(ids)
  if (action.value === 'prompt') promptMounted.value = true
}

async function agentsById(ids: string[]): Promise<any[]> {
  if (!ids.length) return []
  try {
    const all = (await request<any[]>('/data_sources/active')) || []
    return all.filter((d) => ids.includes(String(d.id)))
  } catch { return [] }
}

let turn = 0
async function runPreview(rule: WatchRule | null) {
  const mine = ++turn
  previewing.value = true
  try {
    const res = await request<any>('/watches/preview', 'POST', { ...source.value, rule })
    if (mine !== turn) return
    // An edited rule may name a column that is gone: keep the form usable.
    if (res.error && !res.columns?.length) refusal.value = `${t('watches.queryFailed')} ${problem(res.error)}`
    else refusal.value = res.columns?.length ? '' : t('watches.noColumns')
    preview.value = res
  } catch (e: any) {
    if (mine === turn) refusal.value = getErrorMessage(e, t('watches.queryFailed'))
  } finally {
    if (mine === turn) previewing.value = false
  }
}
const problem = (e: any) => e?.message || t(`watches.problem.${e?.code || 'other'}`)

// The latest value follows the rule as it is typed.
let timer: ReturnType<typeof setTimeout> | null = null
watch([conditions, hasRows, match, rows], () => {
  if (timer) clearTimeout(timer)
  if (!complete.value || !columns.value.length) return
  timer = setTimeout(() => runPreview(ruleBody()), 500)
}, { deep: true })
onBeforeUnmount(() => { if (timer) clearTimeout(timer) })

// A column the query stopped returning stays listed, so what is wrong shows.
const columnsFor = (c: WatchCondition) => (columns.value.some((x) => x.name === c.column) ? columns.value : [{ name: c.column, type: c.type }, ...columns.value])
function addCondition() {
  const c = defaultWatchCondition(columns.value)
  if (c) conditions.value.push(c as WatchCondition)
}
const isEmptyColumn = (c: WatchCondition) => !!columns.value.find((x) => x.name === c.column)?.empty
function setType(i: number, type: string) {
  conditions.value[i] = defaultWatchCondition([{ name: conditions.value[i].column, type }]) as WatchCondition
}
function setColumn(i: number, name: string) {
  const col = columns.value.find((c) => c.name === name)
  if (!col) return
  const old = conditions.value[i]
  if (old.type === col.type) { old.column = name; return }
  conditions.value[i] = { ...defaultWatchCondition([col])!, column: name } as WatchCondition
}
function onOp(c: WatchCondition) {
  if (c.type !== 'date') return
  c.unit = c.op === 'older_than' ? 'days' : null
  c.value = c.op === 'older_than' ? 1 : null
}
function toggleDay(d: number) {
  days.value = days.value.includes(d) ? days.value.filter((x) => x !== d) : [...days.value, d].sort()
}

function ruleBody(): WatchRule {
  if (hasRows.value) return { has_rows: true, conditions: [] }
  return { match: match.value, rows: rows.value, conditions: conditions.value.map((c) => ({ ...c, value: c.type === 'number' || c.op === 'older_than' ? Number(c.value) : c.value })) }
}
const same = (a: any, b: any) => JSON.stringify(a) === JSON.stringify(b)
function ruleChanged(): boolean {
  const pick = (r: any) => (r?.has_rows ? { has_rows: true } : {
    match: r?.match || 'all', rows: r?.rows || 'any',
    conditions: (r?.conditions || []).map((c: any) => [c.column, c.type, c.op, c.type === 'bool' ? null : c.value, c.unit || null]),
  })
  return !same(pick(ruleBody()), pick(editing.value.rule))
}

function actionBody() {
  if (action.value === 'notify') return { action: 'notify', prompt: null }
  const box = promptBox.value
  return {
    action: 'prompt',
    prompt: { content: String(box?.getText?.() || '').trim(), mentions: box?.getMentions?.() || [], mode: box?.getMode?.() || 'chat', model_id: box?.getModel?.() || null, reasoning_effort: box?.getEffort?.() || null },
    agent_ids: (box?.getDataSources?.() || []).map((d: any) => String(d.id)),
    agent_folder_ids: box?.getFolderIds?.() || [],
    auto_run: autoRun.value,
    run_report_id: runHere.value && host.value ? host.value.id : null,
  }
}

async function save() {
  error.value = ''
  const act = actionBody()
  if (act.action === 'prompt' && !act.prompt!.content) { error.value = t('watches.promptMissing'); return }
  const [h, m] = time.value.split(':').map(Number)
  const when = schedule.value === 'interval'
    ? { interval_minutes: intervalMinutes.value }
    : { cron_schedule: dayMode.value === 'keep' ? otherCron.value : `${m} ${h} * * ${dayMode.value === 'set' ? days.value.join(',') : dayMode.value}` }
  const body: any = {
    title: title.value.trim(), trip_after: tripAfter.value || 1, notify_on_normal: notifyNormal.value,
    remind_every_hours: remind.value ? remindHours.value || 24 : null, ...when, ...act,
  }
  // An unchanged rule is left out: sending it would start the watch over.
  if (!editing.value || ruleChanged()) body.rule = ruleBody()
  saving.value = true
  try {
    const w = editing.value
      ? await request<any>(`/watches/${editing.value.id}`, 'PATCH', body)
      : await request<any>('/watches', 'POST', { ...source.value, ...body })
    replace(w)
    form.value?.onSaved?.(w)
    toast.add({
      title: t(editing.value ? 'watches.saved' : 'watches.started', { title: w.title }), icon: 'i-heroicons-eye',
      ...(editing.value || useRoute().path === '/automations' ? {} : { actions: [{ label: t('watches.open'), click: () => navigateTo(`/automations?tab=watches&watch=${w.id}`) }] }),
    })
    isOpen.value = false
  } catch (e: any) {
    error.value = getErrorMessage(e, t('watches.saveFailed'))
  } finally { saving.value = false }
}

function toChat(text: string) {
  const reportId = preview.value?.source?.report_id || editing.value?.source?.report_id
  isOpen.value = false
  toChatNow(text, reportId)
}
</script>

<style scoped>
.watch-select, .watch-input {
  @apply rounded-md border border-line-strong bg-surface py-1 text-xs text-ink focus:border-blue-500 focus:outline-none focus:ring-1 focus:ring-blue-500;
}
.watch-select { @apply ps-2 pe-7; }
.watch-input { @apply px-2; }
.watch-seg { @apply rounded px-2.5 py-1 text-xs text-ink-muted hover:text-ink-2; }
.watch-seg.is-on { @apply bg-surface font-medium text-ink shadow-sm; }
</style>
