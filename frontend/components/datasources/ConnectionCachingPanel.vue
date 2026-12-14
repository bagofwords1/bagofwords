<template>
  <div class="connection-caching min-w-0" data-testid="connection-caching">
    <div v-if="!loaded && !loadError" class="flex justify-center py-10" data-testid="caching-loading">
      <Spinner class="h-5 w-5" />
    </div>
    <div v-else-if="!loaded" role="alert" class="flex flex-col items-center gap-2 rounded-lg border border-dashed border-line px-6 py-10 text-center" data-testid="caching-unavailable">
      <UIcon name="i-heroicons-exclamation-triangle" class="h-6 w-6 text-amber-500" aria-hidden="true" />
      <p class="max-w-md text-xs text-ink-muted">{{ loadError }}</p>
      <UButton size="xs" color="gray" variant="soft" icon="i-heroicons-arrow-path" class="mt-1" @click="start">{{ $t('common.retry') }}</UButton>
    </div>
    <template v-else>
      <div class="flex flex-wrap items-start gap-x-4 gap-y-3">
        <div class="min-w-0 flex-1">
          <p class="text-sm font-medium text-ink" data-testid="caching-headline">{{ $t('connectionCaching.headline', { n: tables.length }, tables.length) }}</p>
          <p class="mt-1 max-w-xl text-xs text-ink-muted">{{ $t('connectionCaching.intro') }}</p>
        </div>
        <UButton v-if="supported" size="sm" color="gray" icon="i-heroicons-plus" data-testid="caching-new" @click="openNew">
          {{ $t('connectionCaching.newTable') }}
        </UButton>
      </div>
      <p v-if="actionError" role="alert" class="mt-2 text-xs text-red-600" data-testid="caching-action-error">{{ actionError }}</p>
      <p v-if="loadError" role="alert" class="mt-2 text-xs text-red-600">{{ loadError }}</p>

      <div v-if="!tables.length" class="mt-4 rounded-lg border border-dashed border-line px-4 py-8 text-center text-sm text-ink-muted" data-testid="caching-empty">
        {{ supported ? $t('connectionCaching.empty') : $t('connectionCaching.unsupported') }}
      </div>
      <div v-else class="mt-4 overflow-x-auto rounded-lg border border-line">
        <table class="w-full table-fixed text-xs" data-testid="caching-tables">
          <thead class="bg-surface-subtle text-ink-muted">
            <tr>
              <th class="w-6 px-0 py-2" />
              <th class="w-[26%] px-3 py-2 text-start font-medium">{{ $t('connectionCaching.colTable') }}</th>
              <th class="px-3 py-2 text-start font-medium">{{ $t('connectionQueries.colStatus') }}</th>
              <th class="w-24 px-3 py-2 text-end font-medium">{{ $t('connectionCaching.colRows') }}</th>
              <th class="w-28 px-3 py-2 text-start font-medium">{{ $t('connectionCaching.colLastRefresh') }}</th>
              <th class="w-40 px-3 py-2 text-end font-medium" />
            </tr>
          </thead>
          <tbody class="divide-y divide-line">
            <template v-for="table in tables" :key="table.id">
              <tr class="cursor-pointer hover:bg-surface-subtle" :data-testid="`caching-table-${table.name}`" :data-status="stateOf(table)" :aria-expanded="openTable === table.id" tabindex="0" @click="toggleTable(table.id)" @keydown.enter.prevent="toggleTable(table.id)">
                <td class="ps-2 pe-0 py-2 align-top text-ink-muted">
                  <UIcon :name="openTable === table.id ? 'i-heroicons-chevron-down' : 'i-heroicons-chevron-right'" class="h-3.5 w-3.5 rtl:-scale-x-100" :class="{ 'rtl:scale-x-100': openTable === table.id }" aria-hidden="true" />
                </td>
                <td class="px-3 py-2 align-top">
                  <span class="block truncate font-medium text-ink" dir="ltr" :title="table.name">{{ table.name }}</span>
                  <span class="block truncate text-2xs text-ink-muted">{{ scheduleLine(table) }}</span>
                </td>
                <td class="px-3 py-2 align-top">
                  <StatusChip :state="stateOf(table)" />
                  <span v-if="statusLine(table)" dir="auto" class="mt-0.5 block truncate text-2xs" :class="stateOf(table) === 'error' ? 'text-red-600' : 'text-ink-muted'" :title="statusLine(table)" data-testid="caching-status-line">{{ statusLine(table) }}</span>
                </td>
                <td class="px-3 py-2 align-top text-end nums text-ink-2 whitespace-nowrap">
                  {{ Number(table.no_rows || 0).toLocaleString() }}
                  <span v-if="table.artifact_bytes" class="block text-2xs text-ink-muted">{{ bytes(table.artifact_bytes) }}</span>
                </td>
                <td class="px-3 py-2 align-top whitespace-nowrap text-ink-2">{{ table.last_refreshed_at ? relativeTime(table.last_refreshed_at) : '—' }}</td>
                <td class="px-3 py-2 align-top text-end whitespace-nowrap" @click.stop>
                  <UButton v-if="table.active_run || table.next_retry" size="2xs" color="red" variant="soft" icon="i-heroicons-stop-circle" :loading="busy === table.id" :data-testid="`caching-stop-${table.name}`" @click="stopRefresh(table)">
                    {{ table.active_run ? $t('data.stop') : $t('connectionCaching.cancelRetry') }}
                  </UButton>
                  <UButton v-else size="2xs" color="gray" variant="soft" icon="i-heroicons-arrow-path" :loading="busy === table.id" :data-testid="`caching-refresh-${table.name}`" @click="refreshTable(table)">
                    {{ $t('connectionCaching.refresh') }}
                  </UButton>
                  <UButton size="2xs" color="gray" variant="ghost" icon="i-heroicons-pencil-square" class="ms-1" :aria-label="$t('connectionCaching.edit')" :data-testid="`caching-edit-${table.name}`" @click="openEdit(table)" />
                </td>
              </tr>
              <tr v-if="openTable === table.id">
                <td colspan="6" class="bg-surface-subtle px-3 pb-3 pt-2" data-testid="caching-runs">
                  <p v-if="runsError" role="alert" class="py-2 text-xs text-red-600">{{ runsError }}</p>
                  <div v-else-if="runsFor !== table.id" class="flex justify-center py-4"><Spinner class="h-4 w-4" /></div>
                  <p v-else-if="!runs.length" class="py-3 text-center text-2xs text-ink-muted">{{ $t('connectionCaching.noRuns') }}</p>
                  <div v-else class="space-y-1">
                    <div v-for="run in runs" :key="run.id" class="rounded-md border border-line bg-surface" :data-testid="`caching-run-${run.status}`">
                      <button type="button" class="flex w-full items-center gap-3 px-2 py-1.5 text-start text-2xs" :aria-expanded="openRun === run.id" @click="toggleRun(table, run.id)">
                        <UIcon :name="openRun === run.id ? 'i-heroicons-chevron-down' : 'i-heroicons-chevron-right'" class="h-3 w-3 shrink-0 text-ink-muted rtl:-scale-x-100" :class="{ 'rtl:scale-x-100': openRun === run.id }" aria-hidden="true" />
                        <StatusChip :state="runState(run)" />
                        <span class="whitespace-nowrap text-ink-2">{{ when(run.started_at) }}</span>
                        <span class="whitespace-nowrap text-ink-muted">{{ triggerLabel(run) }}</span>
                        <span class="min-w-0 flex-1 truncate" :class="run.status === 'failed' ? 'text-red-600' : 'text-ink-2'" :title="resultLine(run)">{{ resultLine(run) }}</span>
                        <span class="nums whitespace-nowrap text-ink-muted">{{ duration(liveSeconds(run)) }}</span>
                      </button>
                      <div v-if="openRun === run.id" class="border-t border-line px-2 pb-2 pt-1.5">
                        <RunDetail :run="detail && detail.id === run.id ? detail : null" :table-name="table.name" />
                      </div>
                    </div>
                  </div>
                </td>
              </tr>
            </template>
          </tbody>
        </table>
      </div>
      <p class="mt-3 text-2xs text-ink-muted">{{ $t('connectionCaching.retentionNote') }}</p>
    </template>

    <CustomQueryModal
      v-model="modalOpen"
      :connection-id="connectionId"
      :connection-name="connectionName || ''"
      :connection-type="connectionType || ''"
      :cq="editing"
      @saved="start"
      @deleted="start"
    />
  </div>
</template>

<script setup lang="ts">
import { copyText } from '~/utils/clipboard'
import { computed, defineComponent, h, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import Spinner from '~/components/Spinner.vue'
import CustomQueryModal from '@/components/datasources/CustomQueryModal.vue'

// The Caching tab of a connection: every table BOW keeps a local copy of
// (custom tables), whether each copy is current, and the refresh jobs behind
// them — start one, stop one, read its log.

interface RunEvent { at?: string | null; level?: string; message: string; omitted?: number }
interface CacheRun {
  id: string
  status: string
  trigger?: string | null
  mode?: string | null
  started_at?: string | null
  finished_at?: string | null
  elapsed_ms?: number | null
  rows_read?: number | null
  row_count?: number | null
  error?: string | null
  phase?: string | null
  attempt: number
  next_retry_at?: string | null
  stop_requested?: boolean
  worker?: string | null
  triggered_by?: { id: string; name?: string | null } | null
  events?: RunEvent[] | null
}
interface CachedTable {
  id: string
  name: string
  no_rows?: number | null
  artifact_bytes?: number | null
  last_refreshed_at?: string | null
  last_refresh_status?: string | null
  last_refresh_error?: string | null
  refresh_schedule_mode?: string | null
  refresh_interval_minutes?: number | null
  refresh_at_time?: string | null
  active_run?: CacheRun | null
  next_retry?: { at: string; attempt: number } | null
}

const props = defineProps<{
  connectionId: string
  connectionName?: string
  connectionType?: string
  active?: boolean
}>()

const { t, te } = useI18n()
const { relativeTime } = useRelativeTime()
const { format, formatDateTime, toDate } = useFormatDate()
const { getErrorMessage } = useErrorMessage()

const tables = ref<CachedTable[]>([])
const supported = ref(false)
const loaded = ref(false)
const loadError = ref('')
const actionError = ref('')
const busy = ref<string | null>(null)
const openTable = ref<string | null>(null)
const runs = ref<CacheRun[]>([])
const runsFor = ref<string | null>(null)
const runsError = ref('')
const openRun = ref<string | null>(null)
const detail = ref<CacheRun | null>(null)
const now = ref(Date.now())
const modalOpen = ref(false)
const editing = ref<CachedTable | null>(null)

const base = computed(() => `/connections/${props.connectionId}/custom-queries`)

function isActive(run?: CacheRun | null): boolean {
  return !!run && (run.status === 'pending' || run.status === 'running')
}
// One word for where a table stands, for its chip.
function stateOf(table: CachedTable): string {
  const run = table.active_run
  if (run) return run.stop_requested ? 'stopping' : run.status
  if (table.next_retry) return 'retrying'
  if (table.last_refresh_status === 'ok') return 'ok'
  if (table.last_refresh_status === 'error') return 'error'
  if (table.last_refresh_status === 'cancelled') return 'cancelled'
  return table.last_refreshed_at ? 'ok' : 'never'
}
function runState(run: CacheRun): string {
  if (run.status === 'running' && run.stop_requested) return 'stopping'
  if (run.status === 'success') return 'ok'
  if (run.status === 'failed' || run.status === 'interrupted') return 'error'
  return run.status
}
function phaseLabel(phase?: string | null): string {
  const key = `connectionCaching.phases.${phase}`
  return phase && te(key) ? t(key) : t('connectionCaching.status.running')
}
function oneLine(text?: string | null): string {
  return (text || '').replace(/\s+/g, ' ').trim()
}
function progressLine(run: CacheRun): string {
  const rows = run.rows_read ? ` · ${t('connectionCaching.rowsSoFar', { n: Number(run.rows_read).toLocaleString() })}` : ''
  const attempt = run.attempt > 1 ? ` · ${t('connectionCaching.attempt', { n: run.attempt })}` : ''
  return `${phaseLabel(run.status === 'pending' ? (run.phase || 'queued') : run.phase)}${rows}${attempt}`
}
function statusLine(table: CachedTable): string {
  if (table.active_run) return progressLine(table.active_run)
  if (table.next_retry) return t('connectionCaching.retryAt', { time: clock(table.next_retry.at), n: table.next_retry.attempt })
  if (table.last_refresh_status === 'error' || table.last_refresh_status === 'cancelled') return oneLine(table.last_refresh_error)
  return ''
}
function scheduleLine(table: CachedTable): string {
  if (table.refresh_schedule_mode === 'time' && table.refresh_at_time) return t('connectionCaching.dailyAt', { time: table.refresh_at_time })
  const m = Number(table.refresh_interval_minutes || 0)
  if (!m) return ''
  return m % 60 === 0 ? t('connectionCaching.everyHours', { n: m / 60 }, m / 60) : t('connectionCaching.everyMinutes', { n: m }, m)
}
function bytes(b: number): string {
  if (b >= 1024 ** 3) return `${(b / 1024 ** 3).toFixed(1)} GB`
  if (b >= 1024 ** 2) return `${(b / 1024 ** 2).toFixed(1)} MB`
  return `${Math.max(1, Math.round(b / 1024))} KB`
}
function duration(seconds: number | null | undefined): string {
  if (seconds == null) return '—'
  if (seconds < 60) return t('connectionIndexing.seconds', { n: seconds < 10 ? Math.round(seconds * 10) / 10 : Math.round(seconds) })
  const m = Math.floor(seconds / 60)
  if (m < 60) return t('connectionIndexing.minutes', { m, s: Math.round(seconds - m * 60) })
  return t('connectionIndexing.hours', { h: Math.floor(m / 60), m: m % 60 })
}
function liveSeconds(run: CacheRun): number | null {
  if (isActive(run) && run.started_at) {
    const started = toDate(run.started_at)
    if (!isNaN(started.getTime())) return Math.max(0, (now.value - started.getTime()) / 1000)
  }
  return run.elapsed_ms != null ? run.elapsed_ms / 1000 : null
}
function when(iso?: string | null): string {
  return iso ? formatDateTime(iso, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }) : '—'
}
function clock(iso?: string | null): string {
  return iso ? format(iso, { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false }) : ''
}
function triggerLabel(run: CacheRun): string {
  const key = `connectionCaching.trigger.${run.trigger}`
  const label = run.trigger && te(key) ? t(key) : (run.trigger || '—')
  return run.attempt > 1 ? `${label} · ${t('connectionCaching.attempt', { n: run.attempt })}` : label
}
function resultLine(run: CacheRun): string {
  if (isActive(run)) return progressLine(run)
  if (run.status === 'success') return t('connectionCaching.rowsCached', { n: Number(run.row_count ?? run.rows_read ?? 0).toLocaleString() })
  return oneLine(run.error)
}

async function fetchTables() {
  const { data, error } = await useMyFetch(base.value, { method: 'GET' })
  if (error.value) {
    loadError.value = getErrorMessage(error.value, t('connectionCaching.loadFailed'))
    return
  }
  loadError.value = ''
  tables.value = ((data.value as any) || []) as CachedTable[]
  loaded.value = true
}
async function fetchCapability() {
  const { data, error } = await useMyFetch(`${base.value}/capability`, { method: 'GET' })
  supported.value = !error.value && !!(data.value as any)?.supported
}
async function fetchRuns(tableId: string) {
  const { data, error } = await useMyFetch(`${base.value}/${tableId}/runs`, { method: 'GET', query: { limit: 20 } })
  if (openTable.value !== tableId) return
  if (error.value) {
    runsError.value = getErrorMessage(error.value, t('connectionCaching.loadFailed'))
    return
  }
  runsError.value = ''
  runs.value = ((data.value as any)?.runs || []) as CacheRun[]
  runsFor.value = tableId
}
async function fetchDetail(tableId: string, runId: string) {
  const { data, error } = await useMyFetch(`${base.value}/${tableId}/runs/${runId}`, { method: 'GET' })
  if (openRun.value !== runId || error.value) return
  detail.value = data.value as CacheRun
}
function toggleTable(id: string) {
  openRun.value = null
  detail.value = null
  if (openTable.value === id) {
    openTable.value = null
    return
  }
  openTable.value = id
  runsFor.value = null
  runsError.value = ''
  runs.value = []
  fetchRuns(id)
}
function toggleRun(table: CachedTable, runId: string) {
  if (openRun.value === runId) {
    openRun.value = null
    return
  }
  openRun.value = runId
  detail.value = null
  fetchDetail(table.id, runId)
}

async function refreshTable(table: CachedTable) {
  if (busy.value) return
  busy.value = table.id
  actionError.value = ''
  try {
    const { error } = await useMyFetch(`${base.value}/${table.id}/refresh`, { method: 'POST' })
    if (error.value) {
      actionError.value = getErrorMessage(error.value, t('connectionCaching.refreshFailed'))
      return
    }
    start()
  } finally {
    busy.value = null
  }
}
async function stopRefresh(table: CachedTable) {
  if (busy.value) return
  busy.value = table.id
  actionError.value = ''
  try {
    const { error } = await useMyFetch(`${base.value}/${table.id}/refresh/stop`, { method: 'POST' })
    if (error.value) {
      actionError.value = getErrorMessage(error.value, t('data.stopFailed'))
      return
    }
    start()
  } finally {
    busy.value = null
  }
}
function openNew() {
  editing.value = null
  modalOpen.value = true
}
function openEdit(table: CachedTable) {
  editing.value = table
  modalOpen.value = true
}

// Live: every 2s while a refresh is in flight (the list, the open table's
// runs and the open run's log), every 5s while a retry is waiting, every 20s
// otherwise so a scheduled refresh shows up without a reload.
let pollTimer: ReturnType<typeof setTimeout> | null = null
let clockTimer: ReturnType<typeof setInterval> | null = null
let generation = 0
async function readAll() {
  await fetchTables()
  if (openTable.value) {
    await fetchRuns(openTable.value)
    if (openRun.value) await fetchDetail(openTable.value, openRun.value)
  }
}
function schedule(mine: number) {
  const delay = tables.value.some(tb => tb.active_run) ? 2000 : tables.value.some(tb => tb.next_retry) ? 5000 : 20000
  pollTimer = setTimeout(async () => {
    if (mine !== generation) return
    await readAll()
    if (mine === generation) schedule(mine)
  }, delay)
}
function start() {
  stop()
  const mine = generation
  fetchCapability()
  readAll().then(() => { if (mine === generation) schedule(mine) })
  clockTimer = setInterval(() => { now.value = Date.now() }, 1000)
}
function stop() {
  generation++
  if (pollTimer) clearTimeout(pollTimer)
  if (clockTimer) clearInterval(clockTimer)
  pollTimer = clockTimer = null
}
watch(() => [props.connectionId, props.active], () => {
  if (props.active === false) stop()
  else start()
})
onMounted(() => { if (props.active !== false) start() })
onBeforeUnmount(stop)

// ── Small presentational pieces ─────────────────────────────────────────────
const STATE_STYLES: Record<string, string> = {
  running: 'bg-blue-50 text-blue-700 dark:bg-blue-950 dark:text-blue-300',
  stopping: 'bg-blue-50 text-blue-700 dark:bg-blue-950 dark:text-blue-300',
  pending: 'bg-amber-50 text-amber-800 dark:bg-amber-950 dark:text-amber-300',
  retrying: 'bg-amber-50 text-amber-800 dark:bg-amber-950 dark:text-amber-300',
  partial: 'bg-amber-50 text-amber-800 dark:bg-amber-950 dark:text-amber-300',
  ok: 'bg-green-50 text-green-700 dark:bg-green-950 dark:text-green-300',
  error: 'bg-red-50 text-red-700 dark:bg-red-950 dark:text-red-300',
  cancelled: 'bg-surface-muted text-ink-2',
  never: 'bg-surface-muted text-ink-2',
}
const StatusChip = defineComponent({
  props: { state: { type: String, required: true } },
  setup(p) {
    return () => h('span', {
      class: ['inline-flex shrink-0 items-center gap-1 rounded-md px-1.5 py-0.5 text-2xs font-medium', STATE_STYLES[p.state] || STATE_STYLES.never],
      'data-state': p.state,
    }, [
      p.state === 'running' ? h('span', { class: 'h-1.5 w-1.5 rounded-full bg-blue-500 motion-safe:animate-pulse' }) : null,
      te(`connectionCaching.status.${p.state}`) ? t(`connectionCaching.status.${p.state}`) : p.state,
    ])
  },
})

// The log as text: what gets copied into a ticket or downloaded.
function logText(run: CacheRun, tableName: string): string {
  const head = [
    `${props.connectionName || props.connectionId} / ${tableName} — ${t('connectionIndexing.runLabel')} ${run.id}`,
    `${t('connectionQueries.colStatus')}: ${run.status}`,
    `${t('connectionIndexing.colTrigger')}: ${triggerLabel(run)}`,
    `${t('connectionQueries.started')}: ${run.started_at || ''}`,
    `${t('connectionQueries.ended')}: ${run.finished_at || ''}`,
  ]
  if (run.worker) head.push(`${t('connectionCaching.ranOn')}: ${run.worker}`)
  if (run.error) head.push(`${t('connectionIndexing.error')}: ${run.error}`)
  const lines = (run.events || []).map(ev => `${ev.at || ''}\t${(ev.level || 'info').toUpperCase()}\t${ev.message}`)
  return [...head, '', ...lines, ''].join('\n')
}

const RunDetail = defineComponent({
  props: {
    run: { type: Object as () => CacheRun | null, default: null },
    tableName: { type: String, default: '' },
  },
  setup(p) {
    const copied = ref(false)
    async function copy() {
      if (!p.run) return
      try {
        await copyText(logText(p.run, p.tableName))
        copied.value = true
        setTimeout(() => { copied.value = false }, 1500)
      } catch { /* clipboard unavailable */ }
    }
    function download() {
      if (!p.run) return
      const url = URL.createObjectURL(new Blob([logText(p.run, p.tableName)], { type: 'text/plain;charset=utf-8' }))
      const a = document.createElement('a')
      a.href = url
      a.download = `cache-refresh-${p.run.id}.log`
      document.body.appendChild(a)
      a.click()
      a.remove()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
    }
    return () => {
      const run = p.run
      if (!run) return h('div', { class: 'flex justify-center py-4' }, [h(Spinner, { class: 'h-4 w-4' })])
      const facts: Array<[string, string]> = []
      facts.push([t('connectionIndexing.colTrigger'), [triggerLabel(run), run.triggered_by?.name].filter(Boolean).join(' — ')])
      facts.push([t('connectionCaching.kind'), t(run.mode === 'incremental' ? 'connectionCaching.mode.incremental' : 'connectionCaching.mode.full')])
      if (run.started_at) facts.push([t('connectionQueries.started'), formatDateTime(run.started_at)])
      if (run.finished_at) facts.push([t('connectionQueries.ended'), formatDateTime(run.finished_at)])
      if (run.rows_read != null) facts.push([t('connectionCaching.rowsRead'), Number(run.rows_read).toLocaleString()])
      if (run.worker) facts.push([t('connectionCaching.ranOn'), run.worker])
      if (run.next_retry_at) facts.push([t('connectionCaching.nextTry'), formatDateTime(run.next_retry_at)])
      const events = run.events || []
      return h('div', { class: 'space-y-2', 'data-testid': 'caching-run-detail' }, [
        run.error ? h('p', { class: 'whitespace-pre-wrap break-words rounded-md bg-red-50 px-3 py-2 text-xs text-red-700 dark:bg-red-950 dark:text-red-300', dir: 'auto', 'data-testid': 'caching-run-error' }, run.error) : null,
        h('dl', { class: 'grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-2xs' }, facts.flatMap(([k, v]) => [
          h('dt', { class: 'text-ink-muted' }, k),
          h('dd', { class: 'break-words text-ink-2' }, v),
        ])),
        h('div', {}, [
          h('div', { class: 'flex items-center gap-2' }, [
            h('p', { class: 'me-auto text-2xs font-medium text-ink-2' }, t('connectionIndexing.logTitle', { n: events.length })),
            h('button', { type: 'button', class: 'rounded border border-line bg-surface px-2 py-0.5 text-2xs text-ink-2 hover:text-ink', 'data-testid': 'caching-log-copy', onClick: copy },
              copied.value ? t('connectionQueries.copied') : t('connectionQueries.copy')),
            h('button', { type: 'button', class: 'rounded border border-line bg-surface px-2 py-0.5 text-2xs text-ink-2 hover:text-ink', 'data-testid': 'caching-log-download', onClick: download },
              t('connectionIndexing.download')),
          ]),
          events.length
            ? h('div', { class: 'mt-1.5 max-h-72 space-y-0.5 overflow-y-auto rounded-md bg-surface-muted p-2 text-left font-mono text-2xs', dir: 'ltr', 'data-testid': 'caching-run-log' }, events.map(ev => h('div', { class: 'flex gap-2', 'data-level': ev.level || 'info' }, [
              h('span', { class: 'flex-none text-ink-muted' }, clock(ev.at)),
              h('span', {
                class: ['min-w-0 whitespace-pre-wrap break-words',
                  ev.level === 'error' ? 'text-red-600' : ev.level === 'warning' ? 'text-amber-700 dark:text-amber-400' : ev.omitted ? 'italic text-ink-muted' : 'text-ink-2'],
              }, ev.message),
            ])))
            : h('p', { class: 'mt-1 text-2xs text-ink-muted' }, t('connectionIndexing.noLog')),
        ]),
      ])
    }
  },
})
</script>
