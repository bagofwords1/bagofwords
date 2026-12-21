<template>
  <!-- A sub-agent's whole run in the report's side pane: what it was asked,
       every reasoning step, assistant message and tool call (rendered by the
       same cards the chat uses), then its record. Opened from the delegate
       card's "View full run". Loaded on demand from
       GET /reports/{id}/sub-agents/{sub_agent_id}/transcript. -->
  <div class="h-full min-h-0 p-3 flex flex-col">
    <div class="flex-1 min-h-0 flex flex-col bg-white dark:bg-gray-900 rounded-xl border border-black/[0.08] dark:border-gray-800 overflow-hidden" data-testid="sub-agent-run-panel">
      <!-- Header -->
      <div class="px-4 pt-3 pb-2.5 flex items-start gap-2.5 border-b border-gray-100 dark:border-gray-800">
        <span class="w-8 h-8 rounded-lg bg-indigo-50 dark:bg-indigo-950/50 text-indigo-600 dark:text-indigo-400 flex items-center justify-center flex-shrink-0">
          <Icon name="heroicons-user-group" class="w-4 h-4" />
        </span>
        <div class="min-w-0 flex-1">
          <div class="text-chat-3 text-ink-muted">{{ t('tools.delegate.runPanel.kicker') }}</div>
          <div class="text-sm font-semibold text-gray-900 dark:text-gray-100 truncate" dir="auto" data-testid="sub-agent-run-title">{{ sa?.title || t('tools.delegate.label') }}</div>
          <div class="mt-0.5 text-xs text-ink-muted flex flex-wrap items-center gap-x-1.5 gap-y-0.5">
            <span v-if="sa?.outcome" class="px-1.5 rounded text-chat-3 font-medium" :class="outcomeClass">{{ t(`tools.delegate.outcomes.${sa.outcome}`, sa.outcome) }}<span v-if="typeof sa.confidence === 'number'"> · {{ Math.round(sa.confidence * 100) }}%</span></span>
            <span v-else-if="sa?.status">{{ t(`tools.delegate.status.${sa.status}`, sa.status) }}</span>
            <span v-if="stepsLabel" dir="ltr" class="tabular-nums">· {{ stepsLabel }}</span>
            <span v-if="durationLabel" dir="ltr" class="tabular-nums">· {{ durationLabel }}</span>
            <span v-if="tokensLabel" dir="ltr" class="tabular-nums">· {{ tokensLabel }}</span>
            <span v-if="sa?.model" dir="ltr">· {{ sa.model }}</span>
          </div>
        </div>
        <button v-if="canViewTrace && sa?.child_completion_id" type="button" class="p-1 rounded hover:bg-gray-100 dark:hover:bg-gray-800 text-ink-muted" :title="t('tools.delegate.runPanel.openTrace')" data-testid="sub-agent-run-open-trace" @click="emit('openTrace', sa.child_completion_id)">
          <Icon name="heroicons-bug-ant" class="w-4 h-4" />
        </button>
        <button type="button" class="p-1 rounded hover:bg-gray-100 dark:hover:bg-gray-800 text-ink-muted" :aria-label="t('tools.delegate.runPanel.close')" data-testid="sub-agent-run-close" @click="emit('close')">
          <Icon name="heroicons-x-mark" class="w-4 h-4" />
        </button>
      </div>

      <div v-if="loading && !data" class="flex-1 flex items-center justify-center"><Spinner class="w-4 h-4" /></div>
      <div v-else-if="!data" class="flex-1 flex items-center justify-center text-xs text-ink-muted px-6 text-center" data-testid="sub-agent-run-empty">{{ t('tools.delegate.runPanel.unavailable') }}</div>

      <ul v-else class="flex-1 min-h-0 overflow-y-auto list-none m-0 p-0">
      <!-- The run's own language and direction, as the chat renders it: an
           English answer reads left-to-right under a Hebrew UI. -->
      <ResponseLanguageScope :locale="systemCompletion?.prompt?.response_locale" :blocks="blocks" v-slot="{ t: rt, dir }">
      <div class="px-4 py-3 space-y-4 text-chat-2" :dir="dir">
        <!-- What the parent asked -->
        <section class="rounded-lg bg-indigo-50/60 dark:bg-indigo-500/10 px-3 py-2" data-testid="sub-agent-run-goal">
          <div class="text-chat-3 uppercase tracking-wide text-indigo-700/80 dark:text-indigo-300 mb-0.5">{{ rt('tools.delegate.runPanel.goal') }}</div>
          <p class="whitespace-pre-wrap break-words text-gray-800 dark:text-gray-200" dir="auto">{{ sa?.goal }}</p>
          <template v-if="sa?.context">
            <button type="button" class="mt-1 text-chat-3 text-indigo-700/80 dark:text-indigo-300 hover:underline inline-flex items-center gap-0.5" @click="showContext = !showContext">
              <Icon :name="showContext ? 'heroicons-chevron-down' : 'heroicons-chevron-right'" class="w-3 h-3 rtl-flip" />{{ rt('tools.delegate.runPanel.context') }}
            </button>
            <p v-if="showContext" class="mt-1 whitespace-pre-wrap break-words text-ink-2" dir="auto">{{ sa.context }}</p>
          </template>
        </section>

        <!-- The run: reasoning, assistant text and tool cards, in order -->
        <section class="space-y-3" data-testid="sub-agent-run-blocks">
          <p v-if="!blocks.length" class="text-ink-muted">{{ isLive ? rt('tools.delegate.noCallsYet') : rt('tools.delegate.runPanel.noSteps') }}</p>
          <div v-for="block in blocks" :key="block.id" class="sub-agent-block" :data-block-id="block.id">
            <div v-if="reasoningOf(block)" class="rounded-md border border-gray-100 dark:border-gray-800">
              <button type="button" class="w-full flex items-center gap-1 px-2 py-1 text-chat-3 text-ink-muted hover:text-ink-2" :aria-expanded="openReasoning.has(block.id)" @click="toggleReasoning(block.id)">
                <Icon :name="openReasoning.has(block.id) ? 'heroicons-chevron-down' : 'heroicons-chevron-right'" class="w-3.5 h-3.5 rtl-flip" />
                <span>{{ rt('tools.delegate.runPanel.thinking') }}</span>
              </button>
              <div v-if="openReasoning.has(block.id)" class="px-3 pb-2 text-chat-3 text-ink-muted">
                <MarkdownRender :content="reasoningOf(block)" :final="true" :typewriter="false" :render-code-blocks-as-pre="true" class="markdown-content" />
              </div>
            </div>
            <div v-if="textOf(block)" class="mt-1 markdown-wrapper text-ink dark:text-gray-100">
              <MarkdownRender :content="textOf(block)" :final="true" :typewriter="false" :render-code-blocks-as-pre="true" class="markdown-content" />
            </div>
            <div v-if="block.tool_execution" class="mt-1 text-start">
              <component
                :is="getToolComponent(block.tool_execution.tool_name)"
                :tool-execution="block.tool_execution"
                :report-id="reportId"
                :system-completion-id="sa?.child_completion_id"
                :run-status="systemCompletion?.status"
                :can-expand="true"
              />
              <ToolWidgetPreview v-if="showsPreview(block.tool_execution)" :tool-execution="block.tool_execution" :can-expand="false" />
            </div>
          </div>
          <div v-if="isLive" class="flex items-center gap-1.5 text-chat-3 text-ink-muted"><Spinner class="w-3 h-3" /><span>{{ rt(`tools.delegate.status.${sa?.status}`, sa?.status || '') }}</span></div>
        </section>

        <!-- Messages between parent and child -->
        <section v-if="messages.length" class="space-y-2" data-testid="sub-agent-run-messages">
          <div class="text-chat-3 uppercase tracking-wide text-ink-muted">{{ rt('tools.messageSubAgent.messages') }}</div>
          <div v-for="message in messages" :key="message.message_id" class="rounded-md border border-gray-200 dark:border-gray-700 p-2">
            <div class="flex flex-wrap items-center gap-1 text-chat-3 text-ink-muted">
              <span>{{ message.sender === 'parent' ? rt('tools.messageSubAgent.parent') : sa?.title }}</span>
              <span aria-hidden="true" class="inline-block rtl:rotate-180">→</span>
              <span>{{ message.recipient === 'parent' ? rt('tools.messageSubAgent.parent') : sa?.title }}</span>
              <span class="ms-auto">{{ rt(`tools.messageSubAgent.states.${message.status}`) }}</span>
            </div>
            <p class="mt-1 whitespace-pre-wrap break-words" dir="auto">{{ message.body }}</p>
          </div>
        </section>

        <!-- The record it returned -->
        <section v-if="sa?.record" class="rounded-lg border border-gray-200 dark:border-gray-800 px-3 py-2" data-testid="sub-agent-run-record">
          <div class="text-chat-3 uppercase tracking-wide text-ink-muted mb-1">{{ rt('tools.delegate.runPanel.result') }}</div>
          <SubAgentRecord :record="sa.record" />
          <div class="mt-2 text-chat-3 text-ink-muted flex flex-wrap gap-x-2">
            <span v-if="sa.exit_reason">{{ rt('tools.delegate.exit') }}: {{ sa.exit_reason }}</span>
          </div>
        </section>
      </div>
      </ResponseLanguageScope>
      </ul>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { MarkdownRender } from 'markstream-vue'
import Spinner from '~/components/Spinner.vue'
import ResponseLanguageScope from '~/components/report/ResponseLanguageScope.vue'
import ToolWidgetPreview from '~/components/tools/ToolWidgetPreview.vue'
import SubAgentRecord from '~/components/report/SubAgentRecord.vue'
import { getToolComponent } from '~/utils/toolComponentRegistry'
import { useResponseI18n } from '~/composables/useResponseI18n'

const props = defineProps<{ reportId: string; subAgentId: string; canViewTrace?: boolean }>()
const emit = defineEmits<{ (e: 'close'): void; (e: 'openTrace', completionId: string): void }>()
const { t } = useResponseI18n()

const data = ref<any>(null)
const detail = ref<any>(null)
const loading = ref(false)
const showContext = ref(false)
const openReasoning = ref<Set<string>>(new Set())
let timer: ReturnType<typeof setInterval> | null = null

const sa = computed<any>(() => data.value?.sub_agent || null)
const systemCompletion = computed<any>(() => (data.value?.completions || []).find((c: any) => c.role === 'system') || null)
const blocks = computed<any[]>(() => (systemCompletion.value?.completion_blocks || []).filter((b: any) => b.phase !== 'knowledge_harness')
  // finish_subtask carries the record (and its summary as text): the record is
  // shown in full below the run, so the block would only repeat it.
  .filter((b: any) => !(b.tool_execution?.tool_name === 'finish_subtask' && b.tool_execution?.status === 'success' && sa.value?.record)))
const messages = computed<any[]>(() => detail.value?.messages || [])
const LIVE = new Set(['running', 'pending', 'waiting'])
const isLive = computed(() => LIVE.has(String(sa.value?.status || '')))

function reasoningOf(b: any): string { return b?.plan_decision?.reasoning || b?.reasoning || '' }
function textOf(b: any): string {
  if (b?.status === 'error') return ''
  return b?.content || b?.plan_decision?.final_answer || b?.plan_decision?.assistant || ''
}
function showsPreview(te: any): boolean {
  return ['create_and_execute_code', 'execute_code', 'execute_sql'].includes(te?.tool_name) && te?.status === 'success' && !!(te.created_widget || te.created_step)
}
function toggleReasoning(id: string) {
  const s = new Set(openReasoning.value)
  s.has(id) ? s.delete(id) : s.add(id)
  openReasoning.value = s
}

const stepsLabel = computed(() => {
  const used = sa.value?.steps_used
  if (typeof used !== 'number') return ''
  return isLive.value && sa.value?.max_steps ? `${used}/${sa.value.max_steps} ${t('tools.delegate.steps')}` : `${used} ${t('tools.delegate.steps')}`
})
const tokensLabel = computed(() => {
  const tk = sa.value?.tokens || sa.value?.envelope?.tokens
  const total = tk?.total_tokens ?? ((tk?.prompt_tokens || 0) + (tk?.completion_tokens || 0))
  if (!total) return ''
  return total >= 1000 ? `${(total / 1000).toFixed(total >= 10000 ? 0 : 1)}k tok` : `${total} tok`
})
function parseTs(v: any): number | null {
  if (!v) return null
  const s = String(v)
  const n = Date.parse(/Z|[+-]\d{2}:?\d{2}$/.test(s) ? s : s + 'Z')
  return Number.isNaN(n) ? null : n
}
const { durationMs } = useFormatDuration(useResponseI18n().locale)
const durationLabel = computed(() => {
  const a = parseTs(sa.value?.started_at)
  const b = parseTs(sa.value?.finished_at) || (isLive.value ? Date.now() : null)
  if (!a || !b) return ''
  const s = Math.max(0, Math.floor((b - a) / 1000))
  return durationMs(s * 1000)
})
const outcomeClass = computed(() => {
  switch (sa.value?.outcome) {
    case 'supported': case 'done': return 'bg-green-50 text-green-700 dark:bg-green-900/30 dark:text-green-300'
    case 'refuted': return 'bg-gray-100 text-gray-600 dark:bg-gray-800 dark:text-gray-300'
    case 'inconclusive': case 'partial': return 'bg-amber-50 text-amber-700 dark:bg-amber-900/30 dark:text-amber-300'
    case 'blocked': return 'bg-red-50 text-red-700 dark:bg-red-900/30 dark:text-red-300'
    default: return 'bg-gray-100 text-gray-600'
  }
})

async function load() {
  if (!props.reportId || !props.subAgentId) return
  loading.value = true
  try {
    const id = props.subAgentId
    const [tr, det] = await Promise.all([
      useMyFetch<any>(`/reports/${props.reportId}/sub-agents/${id}/transcript`),
      useMyFetch<any>(`/reports/${props.reportId}/sub-agents/${id}`),
    ])
    if (id !== props.subAgentId) return
    if (tr.data.value) data.value = tr.data.value
    if (det.data.value) detail.value = det.data.value
  } catch { /* keep the last snapshot */ } finally {
    loading.value = false
  }
}
// Refresh while the child is still working; stop once it is terminal.
function syncPolling() {
  if (timer) { clearInterval(timer); timer = null }
  if (isLive.value) timer = setInterval(load, 3000)
}
watch(() => props.subAgentId, () => { data.value = null; detail.value = null; openReasoning.value = new Set(); load() }, { immediate: true })
watch(isLive, syncPolling)
onBeforeUnmount(() => { if (timer) clearInterval(timer) })
</script>
