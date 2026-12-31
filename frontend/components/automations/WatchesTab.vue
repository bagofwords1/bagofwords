<template>
  <div data-testid="watches-tab">
    <div v-if="!loaded" class="inline-flex items-center text-xs text-ink-muted"><Spinner class="me-1" /> {{ $t('scheduled.loading') }}</div>
    <div v-else-if="failed" class="py-12 text-center text-xs text-ink-muted">
      {{ $t('watches.loadFailed') }} <button type="button" class="text-blue-600 underline dark:text-blue-400" @click="reload">{{ $t('notifications.tryAgain') }}</button>
    </div>
    <WatchDetails v-else-if="current" :key="current.id" :watch="current" :run-trip="runTrip" @back="select(null)" @removed="onRemoved" @duplicated="onDuplicated" />

    <template v-else>
      <p v-if="missing" class="mb-3 rounded-md bg-surface-muted px-3 py-2 text-xs text-ink-2" data-testid="watch-gone">{{ $t('watches.gone') }}</p>
      <div v-if="!enabled" class="py-12 text-center text-xs text-ink-muted">{{ $t('watches.offByAdmin') }}</div>
      <div v-else-if="!watches.length && !invites.length && scope === 'mine' && !settings?.can_share" class="flex flex-col items-center px-4 py-20 text-center">
        <img src="/assets/empty-states/empty-pond.png" alt="" class="w-full max-w-sm select-none opacity-90" />
        <h3 class="mt-2 text-sm font-medium text-ink">{{ $t('watches.empty') }}</h3>
        <p class="mt-1 max-w-xs text-xs leading-relaxed text-ink-muted">{{ $t('watches.emptyDescription') }}</p>
        <UButton class="mt-5" size="xs" color="blue" icon="i-heroicons-plus" data-testid="new-watch" @click="openNew">{{ $t('watches.new') }}</UButton>
      </div>
      <template v-else>
        <div class="flex items-center justify-between gap-3">
          <p class="text-xs text-ink-muted">{{ $t(scope === 'mine' ? 'watches.description' : 'watches.everyoneHint') }}</p>
          <UButton size="xs" color="blue" icon="i-heroicons-plus" data-testid="new-watch" @click="openNew">{{ $t('watches.new') }}</UButton>
        </div>
        <div class="mb-5 mt-3 flex items-center gap-2">
          <UInput v-model="search" size="sm" class="flex-1" :placeholder="$t('watches.search')" :aria-label="$t('watches.search')" data-testid="watch-search" />
          <div v-if="settings?.can_share" class="flex gap-1">
            <button v-for="s in (['mine', 'everyone'] as const)" :key="s" type="button" class="rounded-full border px-2.5 py-1 text-xs transition-colors"
                    :class="scope === s ? 'border-blue-500 bg-blue-50 text-blue-700 dark:bg-blue-950/40 dark:text-blue-300' : 'border-line text-ink-muted hover:text-ink-2'"
                    :aria-pressed="scope === s" :data-testid="`watch-scope-${s}`" @click="setScope(s)">{{ $t(`watches.${s}`) }}</button>
          </div>
        </div>

        <div class="space-y-3">
          <template v-if="scope === 'mine'">
            <!-- Shared with me and not on: off until I turn it on -->
            <div v-for="inv in shownInvites" :key="inv.id" class="rounded-lg border border-line bg-surface p-4" :data-testid="`watch-invite-${inv.id}`">
              <div class="flex items-start justify-between gap-3">
                <div class="min-w-0 flex-1">
                  <div class="flex flex-wrap items-center gap-2 text-sm font-medium text-ink"><bdi>{{ inv.title }}</bdi><span class="watch-pill">{{ $t('watches.offForYou') }}</span></div>
                  <p class="mt-1 text-xs text-ink-2"><span>{{ ruleText(inv.rule, t) }}</span> · {{ scheduleText(inv) }}</p>
                  <p class="mt-1 text-2xs text-ink-muted">{{ inv.has_access ? $t('watches.sharedBy', { name: inv.owner_name || '' }) : $t('watches.noAccess') }}</p>
                </div>
                <UButton size="2xs" color="blue" :disabled="!inv.has_access" :loading="busyId === inv.id" :data-testid="`watch-turn-on-${inv.id}`" @click="turnOn(inv)">{{ $t('watches.turnOn') }}</UButton>
              </div>
            </div>
          </template>

          <div
            v-for="w in shown" :key="w.id"
            class="rounded-lg border border-line bg-surface p-4 transition-colors" :class="w.mine ? 'cursor-pointer hover:border-line-strong' : ''"
            :data-testid="`watch-row-${w.id}`" @click="w.mine && select(w.id)"
          >
            <div class="flex items-start justify-between gap-4">
              <div class="min-w-0 flex-1">
                <div class="flex flex-wrap items-center gap-2">
                  <component :is="w.mine ? 'button' : 'span'" class="min-w-0 truncate text-start text-sm font-medium text-ink" :class="{ 'opacity-60': !w.is_active }"><bdi>{{ w.title }}</bdi></component>
                  <WatchStatus :status="w.status" />
                  <span v-if="w.shared" class="watch-pill !bg-violet-50 !text-violet-700 dark:!bg-violet-950/40 dark:!text-violet-300">{{ $t('watches.shared') }}</span>
                  <span v-if="w.shared?.updated" class="watch-pill !bg-amber-50 !text-amber-800 dark:!bg-amber-950/40 dark:!text-amber-200" data-testid="watch-updated">{{ $t('watches.updatedBadge') }}</span>
                </div>
                <p class="mt-1 text-xs text-ink-2"><span>{{ ruleText(w.rule, t) }}</span> · {{ scheduleText(w) }}</p>
                <p class="mt-1 text-2xs text-ink-muted">
                  <template v-if="!w.mine">{{ $t('watches.by', { name: w.user_name || '' }) }}</template>
                  <template v-else-if="w.shared && !w.shared.is_owner">{{ $t('watches.sharedBy', { name: w.shared.owner_name || '' }) }}</template>
                  <template v-else-if="w.shared">{{ $t('watches.peopleCount', { n: w.shared.people_count }) }}</template>
                  <template v-else>{{ $t(w.action === 'prompt' ? 'watches.runPrompt' : 'watches.notifyMe') }}</template>
                  <template v-if="w.last_checked_at"> · {{ $t('watches.lastChecked', { time: relativeTime(w.last_checked_at) }) }}</template>
                </p>
                <!-- Each person decides whether a trip runs the prompt for them -->
                <div v-if="w.mine && w.action === 'prompt'" class="mt-2 flex flex-wrap items-center gap-3" @click.stop>
                  <span class="inline-flex items-center gap-1.5 text-2xs text-ink-2">
                    <WatchToggle :on="w.auto_run" :disabled="busyId === w.id" :label="$t('watches.autoRun')" :data-testid="`watch-auto-run-${w.id}`" @toggle="patch(w, { auto_run: $event })" />
                    {{ $t('watches.autoRun') }}
                  </span>
                  <WatchRunPrompt v-if="w.status === 'tripped'" :watch="w" @started="reload" />
                </div>
              </div>
              <div class="flex shrink-0 items-center gap-3">
                <span v-if="w.mine && w.is_active" class="max-w-[10rem] truncate text-lg font-semibold text-ink nums"><bdi>{{ headlineValue(w.rule, w.last_value, t) }}</bdi></span>
                <WatchToggle v-if="w.mine" :on="w.is_active" :disabled="busyId === w.id" :label="$t(w.is_active ? 'watches.pause' : 'watches.resume')" :data-testid="`watch-toggle-${w.id}`" @toggle="patch(w, { is_active: $event })" />
                <UButton v-else-if="w.is_active" size="2xs" color="gray" variant="soft" :loading="busyId === w.id" :data-testid="`watch-admin-pause-${w.id}`" @click="adminPause(w)">{{ $t('watches.pause') }}</UButton>
              </div>
            </div>
          </div>
          <p v-if="!shown.length && !(scope === 'mine' && shownInvites.length)" class="py-12 text-center text-xs text-ink-muted">{{ $t(search ? 'watches.noMatch' : 'watches.empty') }}</p>
        </div>
      </template>
    </template>
  </div>
</template>

<script setup lang="ts">
import Spinner from '~/components/Spinner.vue'
import WatchDetails from '~/components/watches/WatchDetails.vue'
import WatchRunPrompt from '~/components/watches/WatchRunPrompt.vue'
import WatchStatus from '~/components/watches/WatchStatus.vue'
import WatchToggle from '~/components/watches/WatchToggle.vue'
import { headlineValue, ruleText } from '~/utils/watches'

const route = useRoute()
const router = useRouter()
const { t } = useI18n()
const { relativeTime } = useRelativeTime()
const scheduleText = useWatchSchedule()
const { watches, invites, settings, enabled, load, request, act, replace, openForm } = useWatches()

const { load: reloadInviteBar } = useSharedTaskInvites()
const loaded = ref(false)
const failed = ref(false)
const search = ref('')
const scope = ref<'mine' | 'everyone'>('mine')
const others = ref<any[]>([])
const busyId = ref('')

const selectedId = computed(() => (typeof route.query.watch === 'string' ? route.query.watch : ''))
const current = computed(() => watches.value.find((w) => w.id === selectedId.value) || null)
// "Run the prompt" in an email or chat message names its trip. Read once: a
// reload or a bookmark of the page starts nothing.
const runTrip = ref(typeof route.query.run === 'string' ? route.query.run : '')
const missing = computed(() => !!selectedId.value && !current.value)
const matches = (x: any) => !search.value.trim() || x.title.toLowerCase().includes(search.value.trim().toLowerCase())
const shown = computed(() => (scope.value === 'mine' ? watches.value : others.value).filter(matches))
const shownInvites = computed(() => invites.value.filter(matches))

async function reload() {
  try { await load(); failed.value = false } catch { failed.value = true }
  loaded.value = true
}
function select(id: string | null) {
  runTrip.value = ''
  const { watch: _w, run: _r, ...rest } = route.query
  router.push({ query: { ...rest, tab: 'watches', ...(id ? { watch: id } : {}) } })
}
const openNew = () => openForm({ source: null, onSaved: (w) => select(w.id) })

async function patch(w: any, body: any) {
  busyId.value = w.id
  const next = await act<any>(`/watches/${w.id}`, 'PATCH', body)
  busyId.value = ''
  if (next) replace(next)
}
async function turnOn(inv: any) {
  busyId.value = inv.id
  const w = await act<any>(`/watches/shared/${inv.id}/turn-on`, 'POST', {})
  busyId.value = ''
  if (!w) return
  await reload()
  reloadInviteBar()
}
async function setScope(s: 'mine' | 'everyone') {
  scope.value = s
  if (s === 'everyone') {
    try { others.value = (await request<any>('/watches?everyone=true')).watches } catch { others.value = [] }
  }
}
async function adminPause(w: any) {
  busyId.value = w.id
  const next = await act<any>(`/watches/${w.id}/pause`, 'POST', {})
  busyId.value = ''
  if (next) others.value = others.value.map((x) => (x.id === w.id ? { ...x, ...next } : x))
}
async function onRemoved() { select(null); await reload() }
async function onDuplicated(w: any) { await reload(); select(w.id) }

// Checks happen on the server: a page left open keeps up.
let timer: ReturnType<typeof setInterval> | null = null
onMounted(() => {
  if (runTrip.value) router.replace({ query: { ...route.query, run: undefined } })
  reload()
  timer = setInterval(() => { if (!document.hidden) reload() }, 60000)
})
onBeforeUnmount(() => { if (timer) clearInterval(timer) })
</script>

<style scoped>
.watch-pill { @apply rounded bg-surface-muted px-1.5 py-0.5 text-2xs font-normal text-ink-muted; }
</style>
