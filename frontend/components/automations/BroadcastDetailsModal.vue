<template>
  <!-- What a broadcast is set up to do, read from the Automations list without
       leaving it. Changing or approving it happens in its conversation, where
       the messages can be read first. -->
  <UModal v-model="isOpen" :ui="{ width: 'sm:max-w-2xl' }">
    <UCard :ui="{ body: { padding: 'px-5 py-4 sm:p-5' }, header: { padding: 'px-5 py-3 sm:px-5 sm:py-3' }, footer: { padding: 'px-5 py-3 sm:px-5 sm:py-3' } }">
      <template #header>
        <div class="flex items-start justify-between gap-3">
          <div class="min-w-0">
            <div class="flex items-center gap-2">
              <Icon name="heroicons:megaphone" class="w-4 h-4 text-blue-500 flex-shrink-0" />
              <h3 class="text-sm font-semibold text-gray-900 dark:text-white truncate" dir="auto" data-testid="broadcast-details-title">{{ bc?.title || '' }}</h3>
              <span v-if="bc" class="text-2xs px-1.5 py-0.5 rounded-full flex-shrink-0" :class="statusClass(bc.status)" data-testid="broadcast-details-status">{{ $t(`broadcasts.status.${bc.status}`) }}</span>
            </div>
            <div v-if="bc" class="mt-0.5 text-2xs text-ink-muted">
              {{ $t('broadcasts.panel.owner', { name: bc.owner?.name || bc.owner?.email || '' }) }} · v{{ bc.version }}
            </div>
          </div>
          <UButton color="gray" variant="ghost" icon="i-heroicons-x-mark-20-solid" size="xs" @click="isOpen = false" />
        </div>
      </template>

      <div v-if="loading" class="flex justify-center py-8"><Spinner class="w-4 h-4" /></div>
      <div v-else-if="error" class="text-xs text-red-600 dark:text-red-400 py-4" data-testid="broadcast-details-error">{{ error }}</div>
      <dl v-else-if="bc" class="space-y-3 text-xs">
        <div class="grid grid-cols-[7.5rem_1fr] gap-2" data-testid="broadcast-details-recipients">
          <dt class="text-ink-muted">{{ $t('broadcasts.panel.recipients') }}</dt>
          <dd class="text-ink-2 min-w-0" dir="auto">
            <div>{{ recipientsLine }}</div>
            <div v-if="run?.to_send || run?.total" class="text-ink-muted">{{ $t('broadcasts.details.lastCount', { n: run.to_send || 0, total: run.total || 0 }) }}</div>
          </dd>
        </div>

        <div class="grid grid-cols-[7.5rem_1fr] gap-2" data-testid="broadcast-details-channels">
          <dt class="text-ink-muted">{{ $t('broadcasts.panel.channels') }}</dt>
          <dd class="text-ink-2">{{ (bc.channels || []).map(channelLabel).join(', ') }}</dd>
        </div>

        <div class="grid grid-cols-[7.5rem_1fr] gap-2" data-testid="broadcast-details-message">
          <dt class="text-ink-muted">{{ $t('broadcasts.panel.message') }}</dt>
          <dd class="min-w-0 space-y-1">
            <div v-if="bc.message?.subject" class="text-ink-2 font-medium" dir="auto">{{ bc.message.subject }}</div>
            <div v-if="bc.message?.template" class="whitespace-pre-wrap break-words rounded-md bg-gray-50 dark:bg-gray-900/50 border border-gray-100 dark:border-gray-800 px-2 py-1.5 text-ink-2 max-h-40 overflow-y-auto" dir="auto">{{ bc.message.template }}</div>
            <div v-if="bc.message?.ai_prompt" class="text-ink-muted" dir="auto">
              <span class="text-ink-2">{{ $t('broadcasts.panel.aiPrompt') }}:</span> {{ bc.message.ai_prompt }}
            </div>
          </dd>
        </div>

        <div class="grid grid-cols-[7.5rem_1fr] gap-2" data-testid="broadcast-details-schedule">
          <dt class="text-ink-muted">{{ $t('broadcasts.panel.schedule') }}</dt>
          <dd class="text-ink-2">
            <template v-if="bc.schedule?.cron">
              <div>{{ getCronLabel(bc.schedule.cron) }}</div>
              <div class="text-ink-muted">{{ bc.schedule.mode === 'agent' ? $t('broadcasts.panel.modeAgent') : $t('broadcasts.panel.modeSaved') }}</div>
            </template>
            <span v-else class="text-ink-muted">{{ $t('broadcasts.panel.noSchedule') }}</span>
          </dd>
        </div>

        <div class="grid grid-cols-[7.5rem_1fr] gap-2" data-testid="broadcast-details-run">
          <dt class="text-ink-muted">{{ $t('broadcasts.details.latestRun') }}</dt>
          <dd class="text-ink-2">
            <template v-if="run">
              <span>{{ $t(`broadcasts.runStatus.${run.status}`) }}</span>
              <span v-if="run.sent" class="text-ink-muted"> · {{ $t('broadcasts.details.sentOf', { sent: run.sent, n: run.to_send }) }}</span>
              <span v-if="runWhen" class="text-ink-muted"> · {{ runWhen }}</span>
              <span v-if="needsApproval" class="ms-1 text-2xs px-1.5 py-0.5 rounded-full bg-amber-50 dark:bg-amber-950/40 text-amber-700 dark:text-amber-300" data-testid="broadcast-details-needs-approval">{{ $t('broadcasts.list.needsApproval') }}</span>
            </template>
            <span v-else class="text-ink-muted">{{ $t('broadcasts.details.noRuns') }}</span>
          </dd>
        </div>

        <div class="grid grid-cols-[7.5rem_1fr] gap-2" data-testid="broadcast-details-people">
          <dt class="text-ink-muted">{{ $t('broadcasts.panel.collaborators') }}</dt>
          <dd class="text-ink-2 space-y-0.5">
            <div>{{ bc.owner?.name || bc.owner?.email }} <span class="text-ink-muted">· {{ $t('broadcasts.roles.owner') }}</span></div>
            <div v-for="s in (bc.shares || [])" :key="s.id">
              {{ s.user?.name || s.user?.email || s.group?.name }} <span class="text-ink-muted">· {{ $t(`broadcasts.roles.${s.role}`) }}</span>
            </div>
          </dd>
        </div>

        <div class="pt-1" data-testid="broadcast-details-runs">
          <div class="text-ink-muted mb-1.5">{{ $t('broadcasts.details.runs') }}</div>
          <BroadcastRunHistory :broadcast-id="bc.id" />
        </div>

        <!-- The conversation is owner-only: say so rather than link to a 403. -->
        <div v-if="bc.report && !bc.report.can_open" class="rounded-md bg-amber-50 dark:bg-amber-950/30 text-amber-800 dark:text-amber-300 px-3 py-2" dir="auto" data-testid="broadcast-details-no-access">
          {{ $t('broadcasts.details.noAccess', { name: bc.report.owner?.name || bc.report.owner?.email || '' }) }}
        </div>
      </dl>

      <template #footer>
        <div class="flex flex-wrap items-center gap-2">
          <NuxtLink v-if="bc?.report?.can_open" :to="`/sessions/${bc.report.id}?broadcast=${bc.id}`"
            class="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-blue-600 text-white text-xs hover:bg-blue-700"
            data-testid="broadcast-details-open" @click="isOpen = false">
            <Icon name="heroicons:chat-bubble-left-right" class="w-3.5 h-3.5" />
            {{ runOpen ? $t('broadcasts.details.reviewInConversation') : $t('broadcasts.details.openConversation') }}
          </NuxtLink>
          <button v-if="canEdit" type="button" class="px-3 py-1.5 rounded-md border border-gray-200 dark:border-gray-700 text-xs hover:bg-gray-50 dark:hover:bg-gray-800 disabled:opacity-50"
            :disabled="busy" data-testid="broadcast-details-pause" @click="togglePause">
            {{ bc?.status === 'paused' ? $t('broadcasts.panel.resume') : $t('broadcasts.panel.pause') }}
          </button>
          <span v-if="bc?.report?.can_open" class="ms-auto text-2xs text-ink-muted truncate max-w-[14rem]" dir="auto">{{ bc.report.title }}</span>
        </div>
      </template>
    </UCard>
  </UModal>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import Spinner from '~/components/Spinner.vue'
import BroadcastRunHistory from '~/components/automations/BroadcastRunHistory.vue'
import { useBroadcasts } from '~/composables/useBroadcasts'

const props = defineProps<{ modelValue: boolean, broadcastId: string | null }>()
const emit = defineEmits<{ (e: 'update:modelValue', v: boolean): void, (e: 'changed', b: any): void }>()
const { t } = useI18n()
const api = useBroadcasts()
const { getCronLabel } = useCronLabel()
const { formatDateTime } = useFormatDate()

const isOpen = computed({ get: () => props.modelValue, set: (v: boolean) => emit('update:modelValue', v) })
const bc = ref<any>(null)
const run = ref<any>(null)
const loading = ref(false)
const busy = ref(false)
const error = ref('')

async function load(id: string) {
  loading.value = true; error.value = ''; bc.value = null; run.value = null
  try {
    const { data, error: e } = await api.get(id)
    if (e) { error.value = e; return }
    bc.value = data?.broadcast || null
    run.value = data?.run || data?.broadcast?.latest_run || null
  } finally { loading.value = false }
}
watch(() => [props.modelValue, props.broadcastId] as const, ([open, id]) => { if (open && id) load(id) }, { immediate: true })

const canEdit = computed(() => ['owner', 'manage', 'edit'].includes(bc.value?.role))
// Same rule as the list's badge; the button invites a review whenever a run is open.
const needsApproval = computed(() => run.value?.status === 'waiting_approval' && !!bc.value?.can_approve)
const runOpen = computed(() => !!run.value?.is_open)
const runWhen = computed(() => {
  const at = run.value?.finished_at || run.value?.started_at || run.value?.created_at
  return at ? formatDateTime(at) : ''
})
const recipientsLine = computed(() => {
  const b = bc.value
  if (!b) return ''
  if (b.recipients_step_id) {
    const table = b.step_titles?.[b.recipients_step_id] || t('broadcasts.panel.data')
    return t('broadcasts.details.fromTable', { table, column: b.key_column || 'email' })
  }
  const names = [...(b.audience_groups || []).map((g: any) => g.name), ...(b.audience_users || []).map((u: any) => u.name || u.email)].filter(Boolean)
  return names.join(', ')
})
function channelLabel(c: string) {
  const key = `broadcasts.channels.${c}`
  const v = t(key)
  return v === key ? c : v
}
function statusClass(s: string) {
  if (s === 'active') return 'bg-emerald-50 dark:bg-emerald-950/40 text-emerald-700 dark:text-emerald-400'
  if (s === 'draft') return 'bg-blue-50 dark:bg-blue-950/40 text-blue-700 dark:text-blue-300'
  return 'bg-gray-100 dark:bg-gray-800 text-ink-muted'
}
async function togglePause() {
  if (!bc.value || busy.value) return
  busy.value = true; error.value = ''
  try {
    const { data, error: e } = await (bc.value.status === 'paused' ? api.resume(bc.value.id) : api.pause(bc.value.id))
    if (e) { error.value = e; return }
    if (data?.broadcast) { bc.value = { ...bc.value, ...data.broadcast }; emit('changed', bc.value) }
  } finally { busy.value = false }
}
</script>
