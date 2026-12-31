<template>
  <div data-testid="watch-details">
    <button type="button" class="mb-3 inline-flex items-center gap-1 text-xs text-ink-muted hover:text-ink-2" data-testid="watch-back" @click="$emit('back')">
      <UIcon name="i-heroicons-chevron-left" class="h-3 w-3 rtl-flip" /> {{ $t('watches.back') }}
    </button>

    <div class="flex flex-wrap items-start gap-2">
      <div class="min-w-0 flex-1">
        <div class="flex flex-wrap items-center gap-2">
          <h2 class="text-base font-semibold text-ink"><bdi>{{ watch.title }}</bdi></h2>
          <WatchStatus :status="watch.status" />
          <span v-if="watch.shared" class="rounded bg-violet-50 px-1.5 py-0.5 text-2xs text-violet-700 dark:bg-violet-950/40 dark:text-violet-300">
            {{ watch.shared.is_owner ? `${$t('watches.shared')} · ${$t('watches.peopleCount', { n: watch.shared.people_count })}` : $t('watches.sharedBy', { name: watch.shared.owner_name || '' }) }}
          </span>
        </div>
        <p class="mt-1 text-xs text-ink-muted">
          <template v-if="watch.status === 'tripped' && watch.tripped_at">{{ $t('watches.trippedSince', { time: relativeTime(watch.tripped_at) }) }} · </template>
          {{ watch.last_checked_at ? $t('watches.lastChecked', { time: relativeTime(watch.last_checked_at) }) : $t('watches.neverChecked') }}
          <template v-if="watch.next_check_at"> · {{ $t('watches.nextCheck', { time: formatDateTime(watch.next_check_at) }) }}</template>
        </p>
      </div>
      <div class="flex flex-wrap items-center gap-1.5">
        <UButton size="2xs" color="gray" variant="soft" icon="i-heroicons-arrow-path" :loading="busy === 'check'" data-testid="watch-check-now" @click="checkNow">{{ $t('watches.checkNow') }}</UButton>
        <UButton v-if="canShare" size="2xs" color="gray" variant="soft" icon="i-heroicons-user-group" data-testid="watch-share" @click="shareOpen = true">{{ $t('watches.share') }}</UButton>
        <UButton v-if="canEdit" size="2xs" color="gray" variant="soft" icon="i-heroicons-pencil" data-testid="watch-edit" @click="openForm({ source: null, watch, onSaved: changed })">{{ $t('watches.editAction') }}</UButton>
        <UButton v-if="isCopy" size="2xs" color="gray" variant="soft" icon="i-heroicons-document-duplicate" data-testid="watch-duplicate" @click="duplicateOpen = true">{{ $t('watches.duplicate') }}</UButton>
        <UButton size="2xs" color="gray" variant="soft" :icon="watch.is_active ? 'i-heroicons-pause' : 'i-heroicons-play'" :loading="busy === 'active'" data-testid="watch-pause" @click="patch({ is_active: !watch.is_active }, 'active')">{{ $t(watch.is_active ? 'watches.pause' : 'watches.resume') }}</UButton>
        <UButton size="2xs" color="red" variant="ghost" icon="i-heroicons-trash" :aria-label="$t(isCopy ? 'watches.turnOff' : 'watches.delete')" data-testid="watch-delete" @click="remove" />
      </div>
    </div>

    <div v-if="problem" class="mt-4 rounded-md border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800 dark:border-red-900/60 dark:bg-red-950/30 dark:text-red-200" data-testid="watch-problem">
      {{ problem }}<span v-if="watch.error_message" class="mt-1 block break-words font-mono text-2xs" dir="ltr">{{ watch.error_message }}</span>
    </div>

    <section class="mt-5 rounded-lg border border-line p-4">
      <div class="flex flex-wrap items-end justify-between gap-3">
        <div>
          <div class="text-2xl font-semibold text-ink nums" data-testid="watch-value"><bdi>{{ headline || '—' }}</bdi></div>
          <div class="mt-0.5 text-xs text-ink-muted"><span>{{ ruleText(watch.rule, t) }}</span></div>
        </div>
        <WatchRunPrompt :key="watch.trip_check_id || 'none'" ref="runner" :watch="watch" @started="refresh" />
      </div>
      <WatchChart class="mt-5" :rule="watch.rule" :checks="checks" />
    </section>

    <section class="mt-5">
      <h3 class="mb-2 text-xs font-semibold text-ink">{{ $t('watches.trips') }}</h3>
      <p v-if="!trips.length" class="text-xs text-ink-muted">{{ $t('watches.noTrips') }}</p>
      <ul v-else class="divide-y divide-line rounded-lg border border-line">
        <li v-for="c in trips" :key="c.id" class="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2 text-xs" data-testid="watch-trip">
          <span class="text-ink-muted nums">{{ formatDateTime(c.checked_at) }}</span>
          <span class="min-w-0 flex-1 text-ink"><span>{{ valueText(c.value, t) }}</span></span>
          <NuxtLink v-if="c.report_id" :to="`/reports/${c.report_id}`" class="text-blue-600 hover:underline dark:text-blue-400">{{ $t('watches.openRun') }}</NuxtLink>
        </li>
      </ul>
    </section>

    <section class="mt-5">
      <h3 class="mb-2 text-xs font-semibold text-ink">{{ $t('watches.setup') }}</h3>
      <dl class="divide-y divide-line rounded-lg border border-line text-xs">
        <div class="watch-row"><dt>{{ $t('watches.ruleLabel') }}</dt><dd><span>{{ ruleText(watch.rule, t) }}</span></dd></div>
        <div class="watch-row">
          <dt>{{ $t('watches.check') }}</dt>
          <dd class="flex flex-wrap items-center gap-2">
            <span>{{ scheduleText(watch) }}</span>
            <template v-if="isCopy && watch.cron_schedule">
              <label class="inline-flex items-center gap-1.5 text-ink-muted">{{ $t('watches.runsAt') }}
                <input type="time" :value="watch.personal_time || sharedTime" class="rounded border border-line-strong bg-surface px-1.5 py-0.5 text-2xs text-ink" data-testid="watch-personal-time" @change="patch({ personal_time: ($event.target as HTMLInputElement).value || null })" />
              </label>
              <button v-if="watch.personal_time" type="button" class="text-2xs text-ink-muted underline" @click="patch({ personal_time: null })">{{ $t('watches.resetTime', { time: sharedTime }) }}</button>
            </template>
          </dd>
        </div>
        <div class="watch-row"><dt>{{ $t('watches.whenItTrips') }}</dt><dd>{{ $t(watch.action === 'prompt' ? 'watches.runPrompt' : 'watches.notifyMe') }}</dd></div>
        <template v-if="watch.action === 'prompt'">
          <div class="watch-row">
            <dt>{{ $t('watches.autoRun') }}</dt>
            <dd class="flex items-center gap-2">
              <WatchToggle :on="watch.auto_run" :disabled="busy === 'auto'" :label="$t('watches.autoRun')" data-testid="watch-auto-run" @toggle="patch({ auto_run: $event }, 'auto')" />
              <span class="text-ink-muted">{{ $t(watch.auto_run ? 'watches.autoRunOnHint' : 'watches.autoRunOffHint') }}</span>
            </dd>
          </div>
          <div class="watch-row" data-testid="watch-runs-in">
            <dt>{{ $t('watches.runsIn') }}</dt>
            <dd><NuxtLink v-if="watch.run_report" :to="`/reports/${watch.run_report.id}`" class="text-blue-600 hover:underline dark:text-blue-400"><bdi>{{ watch.run_report.title || $t('prompt.untitled') }}</bdi></NuxtLink><template v-else>{{ $t('watches.runsNew') }}</template></dd>
          </div>
          <div v-if="watch.agents?.length" class="watch-row"><dt>{{ $t('watches.agents') }}</dt><dd><bdi>{{ watch.agents.map((a: any) => a.name).filter(Boolean).join(', ') }}</bdi></dd></div>
          <div class="watch-row"><dt>{{ $t('watches.prompt') }}</dt><dd class="whitespace-pre-line" dir="auto">{{ watch.prompt?.content }}</dd></div>
        </template>
        <div v-if="watch.source?.report_id" class="watch-row"><dt>{{ $t('watches.query') }}</dt><dd><NuxtLink :to="`/reports/${watch.source.report_id}`" class="text-blue-600 hover:underline dark:text-blue-400">{{ $t('watches.openSource') }}</NuxtLink></dd></div>
      </dl>
      <p v-if="isCopy" class="mt-2 text-xs text-ink-muted">{{ $t('watches.ownerOnly', { name: watch.shared.owner_name || '' }) }}</p>
      <button v-if="canEdit" type="button" class="mt-2 text-xs text-blue-600 hover:underline dark:text-blue-400" @click="toChat($t('watches.editPrompt', { title: watch.title }), watch.source?.report_id)">{{ $t('watches.editInChat') }}</button>
    </section>

    <section v-if="checks.length" class="mt-5">
      <h3 class="mb-2 text-xs font-semibold text-ink">{{ $t('watches.checks') }}</h3>
      <table class="w-full text-xs">
        <thead><tr class="border-b border-line text-ink-muted"><th class="py-1.5 text-start font-medium">{{ $t('watches.checked') }}</th><th class="py-1.5 text-start font-medium">{{ $t('watches.result') }}</th><th /></tr></thead>
        <tbody>
          <tr v-for="c in checks.slice(0, 20)" :key="c.id" class="border-b border-line" data-testid="watch-check">
            <td class="py-1.5 pe-3 text-ink-muted nums">{{ formatDateTime(c.checked_at) }}</td>
            <td class="py-1.5 pe-3 text-ink"><span>{{ valueText(c.value, t) || '—' }}</span></td>
            <td class="py-1.5 text-end"><WatchStatus v-if="c.status !== 'normal'" :status="c.status" /></td>
          </tr>
        </tbody>
      </table>
    </section>

    <WatchShare v-if="canShare" v-model="shareOpen" :watch="watch" @saved="changed" />
    <WatchDuplicate v-if="isCopy" v-model="duplicateOpen" :watch="watch" @done="$emit('duplicated', $event)" />
  </div>
</template>

<script setup lang="ts">
import WatchChart from '~/components/watches/WatchChart.vue'
import WatchDuplicate from '~/components/watches/WatchDuplicate.vue'
import WatchRunPrompt from '~/components/watches/WatchRunPrompt.vue'
import WatchShare from '~/components/watches/WatchShare.vue'
import WatchStatus from '~/components/watches/WatchStatus.vue'
import WatchToggle from '~/components/watches/WatchToggle.vue'
import { headlineValue, ruleText, valueText } from '~/utils/watches'

const props = defineProps<{ watch: any; runTrip?: string }>()
const emit = defineEmits<{ (e: 'back'): void; (e: 'removed'): void; (e: 'duplicated', watch: any): void }>()

const { settings, act, request, replace, openForm } = useWatches()
const scheduleText = useWatchSchedule()
const toChat = useWatchChat()
const { relativeTime } = useRelativeTime()
const { formatDateTime } = useFormatDate()
const { t } = useI18n()
const toast = useToast()

const checks = ref<any[]>([])
const busy = ref('')
const shareOpen = ref(false)
const duplicateOpen = ref(false)
const runner = ref<any>(null)

const isCopy = computed(() => !!props.watch.shared && !props.watch.shared.is_owner)
const canEdit = computed(() => !isCopy.value)
const canShare = computed(() => !isCopy.value && (!!settings.value?.can_share || !!props.watch.shared))
const trips = computed(() => checks.value.filter((c) => c.tripped).slice(0, 10))
const headline = computed(() => headlineValue(props.watch.rule, props.watch.last_value, t))
const sharedTime = computed(() => {
  const [m, h] = String(props.watch.shared?.cron_schedule || '').split(' ')
  return h ? `${h.padStart(2, '0')}:${m.padStart(2, '0')}` : ''
})
const problem = computed(() => (props.watch.status !== 'error' ? '' : t(`watches.problem.${PROBLEMS.includes(props.watch.error_code) ? props.watch.error_code : 'other'}`)))
const PROBLEMS = ['column_missing', 'column_type', 'access_lost', 'query_failed', 'timeout', 'share_ended']

async function loadChecks() {
  try { checks.value = (await request<any>(`/watches/${props.watch.id}/checks`))?.checks || [] } catch { checks.value = [] }
}
async function refresh() {
  try { replace(await request<any>(`/watches/${props.watch.id}`)) } catch { /* the list reload says so */ }
  await loadChecks()
}
function changed(w: any) { replace(w); loadChecks() }

async function patch(body: any, key = 'patch') {
  busy.value = key
  const w = await act<any>(`/watches/${props.watch.id}`, 'PATCH', body)
  busy.value = ''
  if (w) changed(w)
}
async function checkNow() {
  busy.value = 'check'
  const w = await act<any>(`/watches/${props.watch.id}/check`, 'POST', {})
  busy.value = ''
  if (w) changed(w)
}
async function remove() {
  const key = isCopy.value ? 'watches.removeCopyConfirm' : props.watch.shared ? 'watches.deleteSharedConfirm' : 'watches.deleteConfirm'
  if (!window.confirm(t(key))) return
  try {
    await request(`/watches/${props.watch.id}`, 'DELETE')
    toast.add({ title: t('watches.deleted') })
    emit('removed')
  } catch { toast.add({ title: t('watches.saveFailed'), color: 'red' }) }
}

onMounted(async () => {
  await loadChecks()
  // "Run the prompt" in an email or chat message lands here.
  if (props.runTrip && props.runTrip === props.watch.trip_check_id && props.watch.can_run_prompt) runner.value?.run()
  // Opening it is seeing what the owner changed.
  if (isCopy.value && props.watch.shared.updated) patch({ seen: true })
})
</script>

<style scoped>
.watch-row { @apply flex gap-3 px-3 py-2; }
.watch-row dt { @apply w-32 shrink-0 text-ink-muted; }
.watch-row dd { @apply min-w-0 flex-1 break-words text-ink; }
</style>
