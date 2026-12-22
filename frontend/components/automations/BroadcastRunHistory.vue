<template>
  <!-- Every run of a broadcast, newest first; a run opens to who it went to
       and how each one stands. Read-only: approving and leaving people out
       happen on the open run, in the conversation. -->
  <div data-testid="broadcast-runs">
    <div v-if="loading" class="py-3 flex justify-center"><Spinner class="w-3.5 h-3.5" /></div>
    <div v-else-if="!runs.length" class="text-ink-muted">{{ $t('broadcasts.details.noRuns') }}</div>
    <ul v-else class="divide-y divide-gray-100 dark:divide-gray-800 rounded-md border border-gray-100 dark:border-gray-800">
      <li v-for="r in runs" :key="r.id" data-testid="broadcast-run-row">
        <button type="button" class="w-full flex items-center gap-2 px-2.5 py-2 text-start hover:bg-gray-50 dark:hover:bg-gray-800/50"
          :aria-expanded="openId === r.id" :data-testid="`broadcast-run-${r.id}`" @click="toggle(r.id)">
          <Icon :name="openId === r.id ? 'heroicons:chevron-down' : 'heroicons:chevron-right'" class="w-3 h-3 text-ink-muted flex-shrink-0 rtl:-scale-x-100" />
          <span class="text-ink-2 tabular-nums">{{ when(r) }}</span>
          <span class="text-ink-muted">· {{ triggerLabel(r.trigger) }}</span>
          <span class="ms-auto flex items-center gap-2 flex-shrink-0">
            <span v-if="r.sent || r.failed" class="text-ink-muted tabular-nums">{{ $t('broadcasts.details.sentOf', { sent: r.sent || 0, n: r.to_send || 0 }) }}</span>
            <span v-if="r.failed" class="text-red-600 dark:text-red-400 tabular-nums">{{ $t('broadcasts.details.failedN', { n: r.failed }) }}</span>
            <span class="text-2xs px-1.5 py-0.5 rounded-full" :class="runClass(r.status)">{{ $t(`broadcasts.runStatus.${r.status}`) }}</span>
          </span>
        </button>

        <div v-if="openId === r.id" class="px-2.5 pb-2.5 space-y-2" data-testid="broadcast-run-recipients">
          <div class="flex flex-wrap items-center gap-1">
            <button v-for="f in visibleFilters" :key="f" type="button"
              class="px-2 py-0.5 rounded-full border text-2xs inline-flex items-center gap-1"
              :class="filter === f ? 'border-blue-500 bg-blue-50 dark:bg-blue-950/40 text-blue-700 dark:text-blue-300' : 'border-gray-200 dark:border-gray-700 text-ink-muted hover:text-ink-2'"
              :data-testid="`broadcast-run-filter-${f}`" @click="setFilter(f)">
              {{ $t(`broadcasts.review.filters.${f}`) }}<span class="tabular-nums opacity-70">{{ counts[f] || 0 }}</span>
            </button>
            <input v-model="query" type="search" :placeholder="$t('broadcasts.review.search')"
              class="ms-auto w-36 rounded border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 px-1.5 py-0.5 text-2xs" @input="onSearch" />
          </div>

          <div v-if="rowsLoading && !rows.length" class="py-2 flex justify-center"><Spinner class="w-3.5 h-3.5" /></div>
          <div v-else-if="!rows.length" class="text-ink-muted py-1">{{ $t('broadcasts.review.noMatches') }}</div>
          <ul v-else class="max-h-64 overflow-y-auto space-y-0.5">
            <li v-for="d in rows" :key="d.id" class="flex items-start gap-2 py-1" data-testid="broadcast-run-recipient">
              <Icon :name="statusIcon(d.status)" class="w-3.5 h-3.5 mt-0.5 flex-shrink-0" :class="statusColor(d.status)" />
              <div class="min-w-0 flex-1">
                <div class="flex items-baseline gap-2">
                  <span class="text-ink-2 truncate" dir="auto">{{ d.display_name || d.email || d.recipient_key }}</span>
                  <span v-if="d.display_name && d.email && d.display_name !== d.email" class="text-ink-muted truncate">{{ d.email }}</span>
                </div>
                <div v-if="reason(d)" class="text-ink-muted truncate" dir="auto">{{ reason(d) }}</div>
              </div>
              <div class="flex-shrink-0 text-end">
                <div :class="statusColor(d.status)">{{ $t(`broadcasts.deliveryStatus.${d.status}`) }}</div>
                <div v-if="d.channel" class="text-2xs text-ink-muted">{{ channels(d.channel) }}</div>
              </div>
            </li>
          </ul>
          <button v-if="rows.length < total" type="button" class="text-blue-600 dark:text-blue-400 hover:underline disabled:opacity-50" :disabled="rowsLoading" @click="loadRows(false)">
            {{ $t('broadcasts.details.more', { n: total - rows.length }) }}
          </button>
        </div>
      </li>
    </ul>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import Spinner from '~/components/Spinner.vue'
import { useBroadcasts } from '~/composables/useBroadcasts'

const props = defineProps<{ broadcastId: string }>()
const { t } = useI18n()
const api = useBroadcasts()
const { formatDateTime } = useFormatDate()

const PAGE = 50
const FILTERS = ['all', 'sent', 'failed', 'queued', 'not_sent', 'left_out', 'ready', 'pending']
const runs = ref<any[]>([])
const loading = ref(false)
const openId = ref<string | null>(null)
const filter = ref('all')
const query = ref('')
const rows = ref<any[]>([])
const total = ref(0)
const counts = ref<Record<string, number>>({})
const rowsLoading = ref(false)

async function loadRuns() {
  loading.value = true
  try {
    const { data } = await api.runs(props.broadcastId)
    runs.value = data?.items || []
  } finally { loading.value = false }
}
watch(() => props.broadcastId, () => { openId.value = null; if (props.broadcastId) loadRuns() }, { immediate: true })

// Only the filters someone is in (and the one picked), as in the review list.
const visibleFilters = computed(() => FILTERS.filter(f => f === 'all' || f === filter.value || (counts.value[f] || 0) > 0))

async function loadRows(reset: boolean) {
  if (!openId.value) return
  const runId = openId.value
  rowsLoading.value = true
  try {
    const { data } = await api.deliveries(runId, { filter: filter.value, q: query.value.trim(), offset: reset ? 0 : rows.value.length, limit: PAGE })
    if (openId.value !== runId) return
    rows.value = reset ? (data?.items || []) : [...rows.value, ...(data?.items || [])]
    total.value = data?.total || 0
    counts.value = data?.counts || {}
  } finally { rowsLoading.value = false }
}
function toggle(id: string) {
  if (openId.value === id) { openId.value = null; return }
  openId.value = id; filter.value = 'all'; query.value = ''; rows.value = []; counts.value = {}
  loadRows(true)
}
function setFilter(f: string) { filter.value = f; loadRows(true) }
let searchTimer: any = null
function onSearch() { clearTimeout(searchTimer); searchTimer = setTimeout(() => loadRows(true), 250) }

function when(r: any) { return formatDateTime(r.finished_at || r.started_at || r.created_at) }
function triggerLabel(tr: string) {
  const key = `broadcasts.details.trigger.${tr}`
  const v = t(key)
  return v === key ? tr : v
}
function channels(c: string) {
  return String(c).split('+').filter(Boolean).map((x) => {
    const key = `broadcasts.channels.${x}`
    const v = t(key)
    return v === key ? x : v
  }).join(' + ')
}
function reason(d: any) {
  if (['skipped', 'unreachable', 'left_out'].includes(d.status)) return d.skip_reason || ''
  if (d.status === 'failed') return d.error || ''
  if (d.queued_until) return t('broadcasts.details.waitingWhatsApp')
  return ''
}
function runClass(s: string) {
  if (s === 'sent') return 'bg-emerald-50 dark:bg-emerald-950/40 text-emerald-700 dark:text-emerald-400'
  if (s === 'partially_sent' || s === 'waiting_approval' || s === 'sampled') return 'bg-amber-50 dark:bg-amber-950/40 text-amber-700 dark:text-amber-300'
  if (s === 'failed') return 'bg-red-50 dark:bg-red-950/40 text-red-700 dark:text-red-300'
  return 'bg-gray-100 dark:bg-gray-800 text-ink-muted'
}
function statusIcon(s: string) {
  return ({
    drafted: 'heroicons-check-circle', failed: 'heroicons-x-circle', pending: 'heroicons-ellipsis-horizontal-circle',
    sent: 'heroicons-paper-airplane', skipped: 'heroicons-minus-circle', unreachable: 'heroicons-minus-circle',
    left_out: 'heroicons-user-minus', queued: 'heroicons-clock',
  } as Record<string, string>)[s] || 'heroicons-ellipsis-horizontal-circle'
}
function statusColor(s: string) {
  return ({ drafted: 'text-emerald-600', failed: 'text-red-500', sent: 'text-blue-500', queued: 'text-amber-500' } as Record<string, string>)[s]
    || 'text-gray-400 dark:text-gray-500'
}
</script>
