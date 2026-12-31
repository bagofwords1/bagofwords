<template>
  <div class="min-w-0">
    <ToolCallHeader :tool-execution="toolExecution" icon="heroicons-eye" :label="label" :expanded="open" @toggle="open = !open" />
    <div v-if="open" class="mt-2 min-w-0 text-chat-2">
      <div v-if="errorMessage" class="break-words text-ink-muted">{{ errorMessage }}</div>
      <div v-else-if="ok" class="rounded-lg border border-line bg-surface p-3" :data-testid="`watch-card-${rj.watch_id}`">
        <div class="flex items-start justify-between gap-3">
          <div class="min-w-0">
            <div class="flex flex-wrap items-center gap-2">
              <span class="font-medium text-ink"><bdi>{{ view.title }}</bdi></span>
              <WatchStatus v-if="watch" :status="watch.is_draft ? 'draft' : watch.status" />
            </div>
            <div class="mt-0.5 text-chat-3 text-ink-2"><span>{{ ruleText(view.rule, t) }}</span></div>
          </div>
          <div v-if="headline" class="shrink-0 text-end">
            <div class="text-base font-semibold text-ink nums"><bdi>{{ headline }}</bdi></div>
            <div class="text-chat-3 text-ink-muted">{{ t('watches.latestValue') }}</div>
          </div>
        </div>
        <p v-if="draft && rj.matched" class="mt-1 text-chat-3 text-amber-700 dark:text-amber-300">{{ t('watches.wouldTrip') }}</p>
        <p v-if="draft && rj.fixed_dates?.length" class="mt-1 text-chat-3 text-amber-700 dark:text-amber-300">{{ t('watches.fixedDates') }}</p>
        <p class="mt-2 text-chat-3 text-ink-muted">
          {{ scheduleText(view) }} · {{ t(view.action === 'prompt' ? 'watches.runPrompt' : 'watches.notifyMe') }}
        </p>
        <p v-if="view.action === 'prompt' && watch" class="mt-1 text-chat-3 text-ink-muted" data-testid="watch-card-runs-in">{{ t('watches.runsIn') }}: <bdi>{{ watch.run_report ? watch.run_report.title || t('prompt.untitled') : t('watches.runsNew') }}</bdi></p>
        <p v-if="view.action === 'prompt'" class="mt-1 line-clamp-3 whitespace-pre-line text-chat-3 text-ink-2" dir="auto">{{ promptText }}</p>
        <div v-if="!readonly" class="mt-3 flex flex-wrap items-center gap-2">
          <template v-if="draft">
            <UButton size="2xs" color="blue" :loading="busy === 'start'" data-testid="watch-start" @click="start">{{ t('watches.start') }}</UButton>
            <UButton size="2xs" color="gray" variant="soft" data-testid="watch-card-edit" @click="openForm({ source: null, watch, onSaved: (w) => { watch = w } })">{{ t('watches.editAction') }}</UButton>
            <UButton size="2xs" color="gray" variant="ghost" :loading="busy === 'discard'" data-testid="watch-discard" @click="discard">{{ t('watches.discard') }}</UButton>
          </template>
          <NuxtLink v-else-if="watch" :to="`/automations?tab=watches&watch=${watch.id}`" class="text-chat-3 text-blue-600 hover:underline dark:text-blue-400" data-testid="watch-card-open">{{ t('watches.open') }}</NuxtLink>
          <span v-else-if="state === 'discarded'" class="text-chat-3 text-ink-muted">{{ t('watches.discarded') }}</span>
          <span v-else-if="state === 'gone'" class="text-chat-3 text-ink-muted">{{ t('watches.gone') }}</span>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import ToolCallHeader from '~/components/tools/ToolCallHeader.vue'
import WatchStatus from '~/components/watches/WatchStatus.vue'
import { headlineValue, ruleText } from '~/utils/watches'
import { useResponseI18n } from '~/composables/useResponseI18n'

const props = defineProps<{ toolExecution: any; readonly?: boolean }>()
const { t } = useResponseI18n()
const { watches, act, request, replace, openForm, ensure, follow } = useWatches()
if (!props.readonly) follow()
const scheduleText = useWatchSchedule()

const open = ref(true)
const busy = ref('')
const state = ref<'' | 'discarded' | 'gone'>('')
// The watch as it is now: the card outlives the moment it was proposed in.
const watch = ref<any>(null)

const rj = computed<any>(() => props.toolExecution?.result_json || {})
const args = computed<any>(() => props.toolExecution?.arguments_json || {})
const ok = computed(() => props.toolExecution?.status === 'success' && rj.value.success === true)
const errorMessage = computed(() => (props.toolExecution?.status === 'error' ? rj.value.error || rj.value.message || '' : rj.value.success === false ? rj.value.error || '' : ''))
const view = computed<any>(() => watch.value || rj.value)
const draft = computed(() => !!watch.value?.is_draft)
const promptText = computed(() => watch.value?.prompt?.content || rj.value.prompt || '')
const headline = computed(() => headlineValue(view.value.rule, watch.value?.last_value || rj.value.value, t))
const label = computed(() => {
  if (!ok.value) return rj.value.success === false || !args.value.title ? t('watches.settingUp') : String(args.value.title)
  return state.value ? String(view.value.title) : t(watch.value && !watch.value.is_draft ? 'watches.started' : 'watches.proposed', { title: view.value.title })
})

async function load() {
  if (!ok.value || props.readonly || state.value || watch.value) return
  ensure()
  try { watch.value = await request<any>(`/watches/${rj.value.watch_id}`) } catch { state.value = 'gone' }
}
onMounted(load)
watchEffect(() => { if (ok.value) load() })
// Once started, it follows the shared list.
watchEffect(() => {
  const now = watches.value.find((w) => w.id === rj.value.watch_id)
  if (now) watch.value = now
})

async function start() {
  busy.value = 'start'
  const w = await act<any>(`/watches/${watch.value.id}/start`, 'POST', {})
  busy.value = ''
  if (w) { watch.value = w; replace(w) }
}
async function discard() {
  busy.value = 'discard'
  try { await request(`/watches/${watch.value.id}`, 'DELETE'); state.value = 'discarded'; watch.value = null } catch { /* still there */ }
  busy.value = ''
}
</script>
