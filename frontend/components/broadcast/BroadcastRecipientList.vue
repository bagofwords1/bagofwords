<template>
  <!-- One person's message at a time. The menu above it holds everyone in the
       run (searched, filtered and paged), so a run of thousands stays
       browsable; ‹ › and j/k step through it. Messages not written yet are
       written when opened; "Write all" writes the rest. -->
  <div ref="rootEl" class="min-w-0 outline-none" tabindex="-1" data-testid="broadcast-recipients" @keydown="onKeydown">
    <div class="relative flex flex-wrap items-center gap-2 px-4 pb-3">
      <!-- Person menu -->
      <div ref="menuEl" class="flex-1 min-w-[14rem]">
        <button
          type="button"
          class="w-full flex items-center gap-2 px-2.5 py-1.5 rounded-md border border-gray-200 dark:border-gray-700 hover:bg-gray-50 dark:hover:bg-gray-800 text-start"
          :aria-expanded="menuOpen"
          :aria-label="$t('broadcasts.review.choose')"
          data-testid="broadcast-recipient-menu"
          @click="toggleMenu"
        >
          <template v-if="current">
            <Icon :name="statusIcon(current)" class="w-3.5 h-3.5 flex-shrink-0" :class="statusColor(current)" />
            <bdi class="text-xs font-medium text-ink truncate shrink-0 max-w-[55%]">{{ current.display_name || current.recipient_key }}</bdi>
            <bdi v-if="current.email && current.email !== current.display_name" class="text-2xs text-ink-muted truncate min-w-0">{{ current.email }}</bdi>
          </template>
          <span v-else class="text-xs text-ink-muted">{{ $t('broadcasts.review.select') }}</span>
          <Icon name="heroicons-chevron-up-down" class="w-3.5 h-3.5 text-ink-muted ms-auto flex-shrink-0" />
        </button>

        <div
          v-if="menuOpen"
          class="absolute z-dropdown start-4 end-4 top-full -mt-2 rounded-lg border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 shadow-lg overflow-hidden"
          data-testid="broadcast-recipient-popover"
        >
          <div class="p-2 space-y-2 border-b border-gray-100 dark:border-gray-800">
            <div class="flex items-center gap-1.5 px-2 py-1.5 rounded-md bg-gray-50 dark:bg-gray-800/60">
              <Icon name="heroicons-magnifying-glass" class="w-3.5 h-3.5 text-ink-muted flex-shrink-0" />
              <input
                ref="searchEl"
                v-model="query"
                type="search"
                class="flex-1 min-w-0 bg-transparent text-xs outline-none placeholder:text-ink-muted"
                :placeholder="$t('broadcasts.review.search')"
                data-testid="broadcast-recipient-search"
                @keydown.down.prevent="moveActive(1)"
                @keydown.up.prevent="moveActive(-1)"
                @keydown.enter.prevent="chooseActive"
              />
            </div>
            <div class="flex items-center gap-1 overflow-x-auto" role="tablist" data-testid="broadcast-recipient-filters">
              <button
                v-for="f in visibleFilters" :key="f"
                role="tab"
                :aria-selected="filter === f"
                class="flex-shrink-0 text-xs px-2 py-0.5 rounded-full border inline-flex items-center gap-1"
                :class="filter === f
                  ? 'border-gray-900 dark:border-gray-100 bg-gray-900 dark:bg-gray-100 text-white dark:text-gray-900'
                  : 'border-gray-200 dark:border-gray-700 text-gray-600 dark:text-gray-300 hover:bg-gray-50 dark:hover:bg-gray-800'"
                :data-testid="`broadcast-filter-${f}`"
                @click="filter = f"
              >
                {{ $t(`broadcasts.review.filters.${f}`) }}<span class="tabular-nums opacity-70">{{ fmtNum(counts[f] || 0) }}</span>
              </button>
            </div>
          </div>
          <div
            ref="scrollEl"
            class="relative overflow-y-auto"
            :style="{ height: listHeight + 'px' }"
            role="listbox"
            data-testid="broadcast-recipient-list"
            @scroll="onScroll"
          >
            <div v-if="!total && !loadingFirst" class="absolute inset-0 flex items-center justify-center text-xs text-ink-muted px-6 text-center">
              {{ $t('broadcasts.review.noMatches') }}
            </div>
            <div :style="{ height: total * ROW + 'px' }" class="relative">
              <template v-for="i in visibleIndexes" :key="i">
                <button
                  v-if="rows[i]"
                  type="button"
                  role="option"
                  :aria-selected="rows[i].id === selectedId"
                  class="absolute inset-x-0 px-3 flex items-start gap-2 text-start"
                  :class="[rows[i].id === selectedId ? 'bg-blue-50/70 dark:bg-blue-950/30' : (i === activeIndex ? 'bg-gray-50 dark:bg-gray-800/60' : 'hover:bg-gray-50 dark:hover:bg-gray-800/40')]"
                  :style="{ top: i * ROW + 'px', height: ROW + 'px' }"
                  data-testid="broadcast-recipient-row"
                  :data-status="rows[i].status"
                  @click="choose(i)"
                >
                  <Icon :name="statusIcon(rows[i])" class="w-3.5 h-3.5 mt-[9px] flex-shrink-0" :class="statusColor(rows[i])" />
                  <span class="min-w-0 flex-1 pt-1.5">
                    <span class="flex items-baseline gap-1.5 min-w-0">
                      <bdi class="text-xs font-medium text-ink truncate shrink-0 max-w-[60%]">{{ rows[i].display_name || rows[i].recipient_key }}</bdi>
                      <bdi v-if="rows[i].email && rows[i].email !== rows[i].display_name" class="text-2xs text-ink-muted truncate min-w-0">{{ rows[i].email }}</bdi>
                      <Icon v-if="rows[i].edited" name="heroicons-pencil" class="w-3 h-3 text-ink-muted flex-shrink-0" />
                    </span>
                    <span class="block text-2xs truncate" :class="rows[i].status === 'failed' ? 'text-red-600 dark:text-red-400' : 'text-ink-muted'" dir="auto">{{ rowLine(rows[i]) }}</span>
                  </span>
                </button>
                <div v-else class="absolute inset-x-0 px-3 flex items-center gap-2" :style="{ top: i * ROW + 'px', height: ROW + 'px' }">
                  <span class="w-3.5 h-3.5 rounded-full bg-gray-100 dark:bg-gray-800" />
                  <span class="flex-1 space-y-1.5"><span class="block h-2.5 w-1/2 rounded bg-gray-100 dark:bg-gray-800" /><span class="block h-2 w-4/5 rounded bg-gray-50 dark:bg-gray-800/60" /></span>
                </div>
              </template>
            </div>
          </div>
        </div>
      </div>

      <!-- Step through -->
      <div class="flex items-center gap-1 text-xs text-ink-muted flex-shrink-0">
        <button class="p-1 rounded hover:bg-gray-100 dark:hover:bg-gray-800 disabled:opacity-40" :disabled="selectedIndex <= 0" :aria-label="$t('broadcasts.review.prev')" data-testid="broadcast-recipient-prev" @click="step(-1)">
          <Icon name="heroicons-chevron-left" class="w-4 h-4 rtl-flip" />
        </button>
        <span class="tabular-nums whitespace-nowrap" data-testid="broadcast-recipient-position">
          {{ selectedIndex >= 0 ? $t('broadcasts.review.position', { n: fmtNum(selectedIndex + 1), total: fmtNum(total) }) : fmtNum(total) }}
        </span>
        <button class="p-1 rounded hover:bg-gray-100 dark:hover:bg-gray-800 disabled:opacity-40" :disabled="selectedIndex < 0 || selectedIndex >= total - 1" :aria-label="$t('broadcasts.review.next')" data-testid="broadcast-recipient-next" @click="step(1)">
          <Icon name="heroicons-chevron-right" class="w-4 h-4 rtl-flip" />
        </button>
      </div>

      <button
        v-if="canWrite && counts.pending > 0"
        class="flex-shrink-0 text-xs px-2.5 py-1.5 rounded-md border border-gray-200 dark:border-gray-700 hover:bg-gray-50 dark:hover:bg-gray-800 disabled:opacity-60 inline-flex items-center gap-1.5"
        :disabled="writingAll"
        :title="estimateText"
        data-testid="broadcast-write-all"
        @click="writeAll"
      >
        <Spinner v-if="writingAll" class="w-3 h-3" />
        <Icon v-else name="heroicons-pencil-square" class="w-3.5 h-3.5" />
        <template v-if="writingAll">{{ $t('broadcasts.review.writingAll', { n: fmtNum(counts.pending) }, counts.pending) }}</template>
        <template v-else>{{ $t('broadcasts.review.writeAll', { n: fmtNum(counts.pending) }, counts.pending) }}<span v-if="estimateText" class="text-ink-muted"> · {{ estimateText }}</span></template>
      </button>
    </div>

    <!-- The selected person's message -->
    <div class="px-4 pb-4" data-testid="broadcast-recipient-detail">
      <div v-if="!current" class="py-10 text-xs text-ink-muted text-center">{{ loadingFirst ? '' : $t('broadcasts.review.noMatches') }}</div>
      <div v-else class="space-y-3">
        <div class="flex items-center gap-2 text-xs text-ink-muted">
          <span class="truncate"><template v-if="current.channel">{{ channelLabels(current.channel) }}</template></span>
          <span v-if="current.is_sample" class="text-2xs px-1.5 py-0.5 rounded-full bg-gray-100 dark:bg-gray-800 flex-shrink-0">{{ $t('broadcasts.review.sample') }}</span>
          <div v-if="hasSlack && isWritten(current)" class="ms-auto flex-shrink-0 inline-flex rounded-md border border-gray-200 dark:border-gray-700 text-2xs overflow-hidden">
            <button class="px-1.5 py-0.5" :class="variant === 'email' ? 'bg-gray-100 dark:bg-gray-800 text-ink' : 'text-ink-muted'" @click="variant = 'email'">{{ $t('broadcasts.channels.email') }}</button>
            <button class="px-1.5 py-0.5" :class="variant === 'slack' ? 'bg-gray-100 dark:bg-gray-800 text-ink' : 'text-ink-muted'" @click="variant = 'slack'">{{ $t('broadcasts.channels.slack') }}</button>
          </div>
        </div>

        <div v-if="current.status === 'left_out'" class="rounded-lg bg-gray-50 dark:bg-gray-800/50 px-3 py-2 text-xs text-ink-2 flex items-center gap-2" data-testid="broadcast-recipient-left-out">
          <Icon name="heroicons-user-minus" class="w-4 h-4 text-ink-muted flex-shrink-0" />
          <span class="flex-1">{{ $t('broadcasts.review.leftOutNote', { reason: current.skip_reason || '' }) }}</span>
          <button v-if="canWrite" class="text-blue-600 dark:text-blue-400 hover:underline flex-shrink-0 disabled:opacity-50" :disabled="!!busy" data-testid="broadcast-put-back" @click="setLeftOut(false)">{{ $t('broadcasts.review.putBack') }}</button>
        </div>
        <div v-if="['skipped', 'unreachable'].includes(current.status)" class="rounded-lg bg-gray-50 dark:bg-gray-800/50 px-3 py-2 text-xs text-ink-2" data-testid="broadcast-recipient-not-sent">
          {{ $t('broadcasts.review.notSent', { reason: current.skip_reason || current.status }) }}
        </div>
        <div v-else-if="writingIds.has(current.id)" class="rounded-lg border border-dashed border-gray-200 dark:border-gray-700 px-3 py-10 text-xs text-ink-muted flex items-center justify-center gap-2" data-testid="broadcast-recipient-writing">
          <Spinner class="w-3.5 h-3.5" />{{ $t('broadcasts.review.writing') }}
        </div>
        <div v-else-if="current.status === 'pending' || (current.status === 'left_out' && !current.body)" class="rounded-lg border border-dashed border-gray-200 dark:border-gray-700 px-3 py-10 text-xs text-ink-muted text-center" data-testid="broadcast-recipient-pending">
          {{ canWrite && current.status === 'pending' ? $t('broadcasts.failed.notWritten') : $t('broadcasts.review.writtenAtSend') }}
        </div>
        <div v-else-if="!sampleUsable(current) && current.status !== 'left_out'" class="rounded-lg border border-red-200 dark:border-red-900 bg-red-50/60 dark:bg-red-950/30 p-2.5 text-xs space-y-1.5" data-testid="broadcast-sample-failed">
          <div class="flex items-start gap-1.5 text-red-700 dark:text-red-400">
            <Icon name="heroicons-x-circle" class="w-4 h-4 flex-shrink-0" />
            <span dir="auto">{{ $t('broadcasts.failed.sample', { reason: sampleFailReason(current, t) }) }}</span>
          </div>
          <div class="text-ink-muted">{{ $t('broadcasts.failed.hint') }}</div>
        </div>
        <template v-else-if="editing">
          <div class="space-y-1.5 text-xs">
            <input v-model="editDraft.subject" class="w-full rounded-md border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 px-2 py-1" dir="auto" data-testid="broadcast-edit-subject" />
            <textarea v-model="editDraft.body" rows="12" class="w-full rounded-md border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 px-2 py-1 resize-y" dir="auto" data-testid="broadcast-edit-body"></textarea>
            <div class="flex justify-end gap-2">
              <button class="px-2 py-1 text-ink-muted" @click="editing = false">{{ $t('tools.createBroadcast.cancel') }}</button>
              <button class="px-2.5 py-1 rounded-md bg-gray-900 dark:bg-gray-100 text-white dark:text-gray-900 disabled:opacity-50" :disabled="!!busy" data-testid="broadcast-edit-save" @click="saveEdit">{{ $t('broadcasts.panel.saveEdit') }}</button>
            </div>
          </div>
        </template>
        <BroadcastMessagePreview
          v-else
          :class="current.status === 'left_out' ? 'opacity-60' : ''"
          :subject="current.subject" :body="current.body" :to="current.email"
          :checks="current.checks" :attachments="current.attachments" :variant="variant"
        />

        <!-- Above the buttons: below them it falls under the panel's fold, unseen. -->
        <div v-if="actionError" class="text-xs text-red-500" dir="auto" role="alert" data-testid="broadcast-action-error">{{ actionError }}</div>
        <div v-if="actionNotice" class="text-xs text-emerald-700 dark:text-emerald-400" dir="auto" role="status" data-testid="broadcast-action-notice">{{ actionNotice }}</div>
        <div v-if="canWrite && !editing && !['skipped', 'unreachable', 'left_out'].includes(current.status) && !writingIds.has(current.id)" class="flex flex-wrap items-center gap-3 text-xs">
          <button v-if="isWritten(current) && sampleUsable(current)" class="text-ink-muted hover:text-ink-2 inline-flex items-center gap-1" data-testid="broadcast-sample-edit" @click="startEdit">
            <Icon name="heroicons-pencil-square" class="w-3.5 h-3.5" />{{ $t('broadcasts.panel.edit') }}
          </button>
          <button class="text-ink-muted hover:text-ink-2 inline-flex items-center gap-1 disabled:opacity-50" :disabled="!!busy" data-testid="broadcast-sample-regenerate" @click="rewrite">
            <Spinner v-if="busy === 'regen'" class="w-3 h-3" /><Icon v-else name="heroicons-arrow-path" class="w-3.5 h-3.5" />
            {{ current.status === 'pending' ? $t('broadcasts.review.writeNow') : (sampleUsable(current) ? $t('broadcasts.panel.regenerate') : $t('broadcasts.failed.retry')) }}
          </button>
          <button v-if="isWritten(current) && sampleUsable(current)" class="text-ink-muted hover:text-ink-2 inline-flex items-center gap-1 disabled:opacity-50" :disabled="!!busy" data-testid="broadcast-sample-test" @click="sendTest">
            <Spinner v-if="busy === 'test'" class="w-3 h-3" /><Icon v-else name="heroicons-paper-airplane" class="w-3.5 h-3.5" />{{ $t('broadcasts.panel.test') }}
          </button>
          <button
            v-if="current.status !== 'sent' && current.status !== 'queued'"
            class="ms-auto text-ink-muted hover:text-red-600 inline-flex items-center gap-1 disabled:opacity-50"
            :disabled="!!busy"
            :title="$t('broadcasts.review.leaveOutHint')"
            data-testid="broadcast-leave-out"
            @click="setLeftOut(true)"
          >
            <Icon name="heroicons-user-minus" class="w-3.5 h-3.5" />{{ $t('broadcasts.review.leaveOut') }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch, onMounted, onBeforeUnmount, nextTick } from 'vue'
import Spinner from '~/components/Spinner.vue'
import BroadcastMessagePreview from '~/components/broadcast/BroadcastMessagePreview.vue'
import { useBroadcasts, sampleUsable, sampleFailReason } from '~/composables/useBroadcasts'

const props = defineProps<{
  runId: string
  broadcastId: string
  // Editors can write, rewrite and edit while the run is open for review.
  canWrite: boolean
  hasSlack?: boolean
  // A model writes the messages (writing costs money and takes time).
  ai?: boolean
}>()
const emit = defineEmits<{
  (e: 'counts', v: Record<string, number>): void
  (e: 'changed'): void
}>()

const { t, locale } = useI18n()
const api = useBroadcasts()

const ROW = 52
const PAGE = 100
const MENU_HEIGHT = 360
const FILTERS = ['all', 'ready', 'failed', 'pending', 'edited', 'left_out', 'sent', 'queued', 'not_sent']

const rootEl = ref<HTMLElement | null>(null)
const menuEl = ref<HTMLElement | null>(null)
const scrollEl = ref<HTMLElement | null>(null)
const searchEl = ref<HTMLInputElement | null>(null)
const menuOpen = ref(false)
const activeIndex = ref(-1)

const filter = ref('all')
const query = ref('')
const total = ref(0)
const counts = ref<Record<string, number>>({ all: 0, pending: 0 })
const estimate = ref<any>(null)
const rows = ref<Record<number, any>>({})
const pagesLoaded = new Set<number>()
const pagesLoading = new Set<number>()
const loadingFirst = ref(true)
const scrollTop = ref(0)
const generation = ref(0)

const selectedId = ref<string | null>(null)
const selectedIndex = ref(-1)
const current = ref<any>(null)
const writingIds = ref<Set<string>>(new Set())
const writingAll = ref(false)
const busy = ref<string | null>(null)
const editing = ref(false)
const editDraft = ref({ subject: '', body: '' })
const variant = ref<'email' | 'slack'>('email')
const actionError = ref('')
const actionNotice = ref('')

// Filters with nothing in them are hidden, except "All" and the active one.
const visibleFilters = computed(() => FILTERS.filter(f => f === 'all' || f === filter.value || (counts.value[f] || 0) > 0))

const listHeight = computed(() => Math.max(ROW * 2, Math.min(MENU_HEIGHT, total.value * ROW)))
const visibleIndexes = computed<number[]>(() => {
  const start = Math.max(0, Math.floor(scrollTop.value / ROW) - 6)
  const end = Math.min(total.value, Math.ceil((scrollTop.value + listHeight.value) / ROW) + 6)
  const out: number[] = []
  for (let i = start; i < end; i++) out.push(i)
  return out
})

const estimateText = computed(() => {
  const e = estimate.value
  if (!props.ai || !e || e.total_usd == null) return ''
  const v = e.total_usd
  return '≈ ' + (v < 0.01 ? '<$0.01' : new Intl.NumberFormat(locale.value, { style: 'currency', currency: 'USD', maximumFractionDigits: 2 }).format(v))
})

function fmtNum(n: number) { return new Intl.NumberFormat(locale.value).format(n) }
// When a WhatsApp copy stops waiting (server times are UTC without a zone).
function waitEnd(iso: string) {
  const d = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : iso + 'Z')
  return new Intl.DateTimeFormat(locale.value, { day: 'numeric', month: 'short' }).format(d)
}
function isWritten(d: any) { return d && !['pending', 'skipped', 'unreachable'].includes(d.status) }
function statusIcon(d: any) {
  return {
    drafted: 'heroicons-check-circle', failed: 'heroicons-x-circle',
    pending: 'heroicons-ellipsis-horizontal-circle', sent: 'heroicons-paper-airplane',
    skipped: 'heroicons-minus-circle', unreachable: 'heroicons-minus-circle', left_out: 'heroicons-user-minus',
    queued: 'heroicons-clock',
  }[d.status as string] || 'heroicons-ellipsis-horizontal-circle'
}
function statusColor(d: any) {
  return {
    drafted: 'text-emerald-600', failed: 'text-red-500', sent: 'text-blue-500', queued: 'text-amber-500',
  }[d.status as string] || 'text-gray-300 dark:text-gray-600'
}
function rowLine(d: any) {
  if (d.status === 'failed') return sampleFailReason(d, t)
  if (d.status === 'pending') return writingIds.value.has(d.id) ? t('broadcasts.review.writing') : t('broadcasts.failed.notWritten')
  if (['skipped', 'unreachable', 'left_out'].includes(d.status)) return d.skip_reason || ''
  if (d.queued_until) return t('broadcasts.review.waitingWhatsApp', { date: waitEnd(d.queued_until) })
  return d.preview || d.subject || ''
}
function channelLabels(c: string) {
  return String(c || '').split('+').filter(Boolean).map((x) => {
    const k = `broadcasts.channels.${x}`
    const v = t(k)
    return v === k ? x : v
  }).join(', ')
}

// ── paging ────────────────────────────────────────────────────────────────

async function loadPage(page: number, gen = generation.value) {
  if (pagesLoading.has(page)) return
  pagesLoading.add(page)
  try {
    const { data } = await api.deliveries(props.runId, { filter: filter.value, q: query.value.trim(), offset: page * PAGE, limit: PAGE })
    if (gen !== generation.value || !data) return
    total.value = data.total || 0
    counts.value = data.counts || counts.value
    estimate.value = data.estimate
    writingAll.value = !!data.writing
    const next = { ...rows.value }
    ;(data.items || []).forEach((d: any, k: number) => { next[page * PAGE + k] = d })
    rows.value = next
    pagesLoaded.add(page)
    emit('counts', counts.value)
  } finally {
    pagesLoading.delete(page)
  }
}

function ensureVisible() {
  const idx = visibleIndexes.value
  if (!idx.length) return
  const first = Math.floor(idx[0] / PAGE)
  const last = Math.floor(idx[idx.length - 1] / PAGE)
  for (let p = first; p <= last; p++) if (!pagesLoaded.has(p)) loadPage(p)
}

async function reset() {
  generation.value++
  rows.value = {}
  pagesLoaded.clear()
  pagesLoading.clear()
  scrollTop.value = 0
  if (scrollEl.value) scrollEl.value.scrollTop = 0
  loadingFirst.value = true
  await loadPage(0)
  loadingFirst.value = false
  // Keep the open message; find where it sits in the new list (if it does).
  const at = Object.entries(rows.value).find(([, r]: any) => r.id === selectedId.value)
  selectedIndex.value = at ? Number(at[0]) : -1
  activeIndex.value = selectedIndex.value >= 0 ? selectedIndex.value : 0
  if (!current.value && rows.value[0]) select(0)
}

// Re-read the loaded pages in place (while previews are being written).
async function refreshLoaded() {
  const gen = generation.value
  const pages = [...pagesLoaded]
  pagesLoaded.clear()
  await Promise.all((pages.length ? pages : [0]).map(p => loadPage(p, gen)))
  if (current.value) {
    const fresh = Object.values(rows.value).find((r: any) => r.id === current.value.id)
    if (fresh && fresh.status !== current.value.status) openCurrent(fresh)
  }
}

function onScroll(e: Event) {
  scrollTop.value = (e.target as HTMLElement).scrollTop
}
watch(visibleIndexes, ensureVisible)

let searchTimer: any = null
watch(query, () => { clearTimeout(searchTimer); searchTimer = setTimeout(reset, 250) })
watch(filter, reset)
watch(() => props.runId, () => { current.value = null; selectedId.value = null; reset() })

// ── selection and writing ────────────────────────────────────────────────

function patchRow(d: any) {
  for (const [k, r] of Object.entries(rows.value)) {
    if ((r as any).id === d.id) {
      rows.value = { ...rows.value, [k]: { ...(r as any), ...d, preview: d.short_body || (r as any).preview || (d.body || '').slice(0, 140) } }
      break
    }
  }
}

async function openCurrent(row: any) {
  editing.value = false
  actionError.value = ''
  actionNotice.value = ''
  current.value = { ...row }
  const { data } = await api.preview(row.id)
  if (data && selectedId.value === row.id) current.value = data
  if (current.value?.status === 'pending' && props.canWrite) {
    await writeOne(row.id, true)
  }
}

async function writeOne(id: string, show: boolean) {
  if (writingIds.value.has(id)) return
  writingIds.value = new Set([...writingIds.value, id])
  try {
    const { data, error } = await api.writePreview(id)
    if (error) { if (show) actionError.value = error; return }
    if (data) {
      patchRow(data)
      if (selectedId.value === id) current.value = data
    }
  } finally {
    const s = new Set(writingIds.value); s.delete(id); writingIds.value = s
  }
  refreshCounts()
}

let countsTimer: any = null
// Counts only (one row), batched: approval depends on them.
function refreshCounts() {
  clearTimeout(countsTimer)
  countsTimer = setTimeout(async () => {
    const { data } = await api.deliveries(props.runId, { filter: 'all', limit: 1 })
    if (data?.counts) { counts.value = data.counts; estimate.value = data.estimate; emit('counts', data.counts) }
  }, 300)
}

// Write the next few not-yet-written messages ahead of the reader.
function prefetchAfter(i: number) {
  if (!props.canWrite) return
  let started = 0
  for (let k = i + 1; k < Math.min(total.value, i + 8) && started < 2; k++) {
    const r = rows.value[k]
    if (r && r.status === 'pending' && !writingIds.value.has(r.id)) { writeOne(r.id, false); started++ }
  }
}

async function select(i: number) {
  const row = rows.value[i]
  if (!row) return
  selectedIndex.value = i
  selectedId.value = row.id
  await openCurrent(row)
  prefetchAfter(i)
}

// ── the person menu ──────────────────────────────────────────────────────

function scrollToIndex(i: number, center = false) {
  const el = scrollEl.value
  if (!el || i < 0) return
  const top = i * ROW
  if (center) el.scrollTop = Math.max(0, top - listHeight.value / 2 + ROW / 2)
  else if (top < el.scrollTop) el.scrollTop = top
  else if (top + ROW > el.scrollTop + listHeight.value) el.scrollTop = top + ROW - listHeight.value
  scrollTop.value = el.scrollTop
}
async function toggleMenu() {
  menuOpen.value = !menuOpen.value
  if (!menuOpen.value) return
  activeIndex.value = Math.max(0, selectedIndex.value)
  await nextTick()
  scrollToIndex(selectedIndex.value, true)
  searchEl.value?.focus()
}
function closeMenu() { menuOpen.value = false }
function choose(i: number) {
  closeMenu()
  select(i)
}
function moveActive(d: number) {
  if (!total.value) return
  activeIndex.value = Math.max(0, Math.min(total.value - 1, activeIndex.value + d))
  scrollToIndex(activeIndex.value)
}
function chooseActive() {
  if (rows.value[activeIndex.value]) choose(activeIndex.value)
}
function onDocPointer(e: MouseEvent) {
  if (menuOpen.value && menuEl.value && !menuEl.value.contains(e.target as Node)) closeMenu()
}

// ‹ › and j/k: the previous or next person in the menu's order.
async function step(d: number) {
  const next = selectedIndex.value + d
  if (selectedIndex.value < 0 || next < 0 || next >= total.value) return
  if (!rows.value[next]) await loadPage(Math.floor(next / PAGE))
  if (rows.value[next]) select(next)
}
function onKeydown(e: KeyboardEvent) {
  if (e.key === 'Escape' && menuOpen.value) { e.preventDefault(); closeMenu(); return }
  const tag = (e.target as HTMLElement)?.tagName
  if (menuOpen.value || tag === 'INPUT' || tag === 'TEXTAREA' || e.metaKey || e.ctrlKey || e.altKey) return
  const fwd = e.key === 'j' || e.key === 'ArrowDown'
  const back = e.key === 'k' || e.key === 'ArrowUp'
  if (!fwd && !back) return
  e.preventDefault()
  step(fwd ? 1 : -1)
}

async function setLeftOut(out: boolean) {
  if (!current.value) return
  const id = current.value.id
  busy.value = 'leave'; actionError.value = ''
  try {
    const { data, error } = out ? await api.leaveOut(id) : await api.putBack(id)
    if (error) { actionError.value = error; return }
    if (data) { current.value = data; patchRow(data) }
    refreshCounts()
    emit('changed')
  } finally { busy.value = null }
}

let pollTimer: any = null
function pollWhileWriting() {
  clearInterval(pollTimer)
  pollTimer = setInterval(async () => {
    if (document.hidden) return
    await refreshLoaded()
    if (!writingAll.value) {
      clearInterval(pollTimer)
      emit('changed')
    }
  }, 2000)
}

async function writeAll() {
  if (writingAll.value) return
  actionError.value = ''
  writingAll.value = true
  const { error } = await api.writeAll(props.runId)
  if (error) { writingAll.value = false; actionError.value = error; return }
  pollWhileWriting()
}

async function rewrite() {
  if (!current.value) return
  const id = current.value.id
  busy.value = 'regen'; actionError.value = ''
  try {
    const { data, error } = current.value.status === 'pending' ? await api.writePreview(id) : await api.regenerate(id)
    if (error) { actionError.value = error; return }
    if (data) { current.value = data; patchRow(data) }
    await refreshLoaded()
    emit('changed')
  } finally { busy.value = null }
}
function startEdit() {
  editDraft.value = { subject: current.value.subject || '', body: current.value.body || '' }
  editing.value = true
}
async function saveEdit() {
  const id = current.value.id
  busy.value = 'edit'; actionError.value = ''
  try {
    const { data, error } = await api.editDelivery(id, editDraft.value)
    if (error) { actionError.value = error; return }
    current.value = { ...current.value, ...data }
    patchRow(current.value)
    editing.value = false
    await refreshLoaded()
    emit('changed')
  } finally { busy.value = null }
}
async function sendTest() {
  busy.value = 'test'; actionError.value = ''; actionNotice.value = ''
  try {
    const { data, error } = await api.test(props.broadcastId, current.value?.id)
    if (error) { actionError.value = error; return }
    // One line per channel: a channel that did not go out (WhatsApp not
    // linked, outside its 24h window, SMTP refused) is shown, not hidden
    // behind "Test sent".
    const results: Record<string, string> = data?.results || {}
    const errors: Record<string, string> = data?.errors || {}
    const parts = Object.entries(results).map(([ch, status]) => {
      const label = t(`broadcasts.channels.${ch}`)
      const known = ['sent', 'failed', 'not_linked', 'outside_window', 'no_address', 'no_smtp'].includes(status)
      const what = known ? t(`broadcasts.panel.testStatus.${status}`) : status
      return `${label}: ${what}${errors[ch] ? ` (${errors[ch]})` : ''}`
    })
    const ok = (s: string) => s === 'sent' || s === 'queued'
    const allSent = parts.length > 0 && Object.values(results).every(ok)
    if (allSent) actionNotice.value = `${t('broadcasts.panel.testSent')} ${parts.join(' · ')}`
    else actionError.value = parts.length ? `${t('broadcasts.panel.testPartial')} ${parts.join(' · ')}` : t('broadcasts.panel.testSent')
  } finally { busy.value = null }
}

onMounted(async () => {
  document.addEventListener('mousedown', onDocPointer)
  await reset()
  await nextTick()
  // A template costs nothing to write: show every preview straight away.
  if (props.canWrite && !props.ai && counts.value.pending > 0) writeAll()
  else if (writingAll.value) pollWhileWriting()
})
onBeforeUnmount(() => { document.removeEventListener('mousedown', onDocPointer); clearInterval(pollTimer); clearTimeout(searchTimer); clearTimeout(countsTimer) })

defineExpose({ refresh: refreshLoaded, reset, editing })
</script>
