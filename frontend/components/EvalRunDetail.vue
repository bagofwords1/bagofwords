<template>
  <div :class="embedded ? 'text-sm' : 'flex justify-center ps-2 md:ps-4 text-sm'">
    <div :class="embedded ? 'w-full' : 'w-full max-w-4xl px-4 ps-0 py-2'">
      <div :class="embedded ? 'space-y-4' : 'mt-6 space-y-4'">

        <!-- Back: embedded (inside the Agents explorer) emits so the panel
             swaps views in place; standalone navigates to backTo -->
        <button v-if="embedded" type="button" class="inline-flex items-center gap-1 text-xs text-gray-500 dark:text-gray-400 hover:text-gray-700 dark:hover:text-gray-200" @click="emit('back')">
          <Icon name="heroicons-arrow-left" class="w-3.5 h-3.5" />
          {{ $t('common.back') }}
        </button>
        <NuxtLink v-else :to="backTo || evalsHome" class="inline-flex items-center gap-1 text-xs text-gray-500 dark:text-gray-400 hover:text-gray-700 dark:hover:text-gray-200">
          <Icon name="heroicons-arrow-left" class="w-3.5 h-3.5" />
          {{ $t('evals.run.back') }}
        </NuxtLink>

        <div v-if="notFound" class="py-16 text-center text-sm text-ink-muted" data-testid="eval-run-not-found">
          {{ $t('tools.getEvalRun.notFound') }}
        </div>

        <template v-else>
        <!-- Header -->
        <div class="flex flex-wrap items-start gap-3">
          <div class="min-w-0 flex-1">
            <div class="flex items-center gap-2 min-w-0">
              <h1 class="text-base font-semibold text-gray-900 dark:text-white truncate">
                {{ run?.title || $t('evals.runs.fallbackTitle') }}
              </h1>
              <span class="inline-flex items-center gap-1 px-2 py-0.5 text-2xs font-medium rounded-full shrink-0" :class="runStatusClass(derivedRunStatus)">
                <Spinner v-if="derivedRunStatus === 'in_progress'" class="w-3 h-3" />
                {{ prettyStatus(derivedRunStatus) }}
              </span>
            </div>
            <div class="mt-1 text-xs text-gray-500 dark:text-gray-400 flex flex-wrap items-center gap-x-2 gap-y-0.5">
              <span v-if="suiteName">{{ suiteName }}</span>
              <span v-if="suiteName" class="text-gray-300 dark:text-gray-600">·</span>
              <span>{{ $t('evals.run.triggered', { when: timeAgo(run?.started_at), adverb: triggerLabel(run?.trigger_reason) }) }}</span>
              <span class="text-gray-300 dark:text-gray-600">·</span>
              <span>{{ formatDuration(run?.started_at, run?.finished_at) }}</span>
              <template v-if="run?.build_id">
                <span class="text-gray-300 dark:text-gray-600">·</span>
                <button type="button" class="inline-flex items-center gap-1 hover:text-gray-700 dark:hover:text-gray-200" @click="openBuild">
                  <Icon name="heroicons:cube" class="w-3 h-3" />
                  {{ $t('evals.run.build', { n: run?.build_number || '—' }) }}
                </button>
              </template>
            </div>
          </div>
          <UButton v-if="run?.status === 'in_progress'" color="red" size="2xs" variant="ghost" icon="i-heroicons-stop" :loading="stopping" @click="stopRun">{{ $t('evals.run.stop') }}</UButton>
        </div>

        <!-- Run summary -->
        <div class="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm font-semibold">
          <span :class="passCount > 0 ? 'text-green-600 dark:text-green-500' : 'text-ink-muted'">{{ $t('evals.run.pass', { n: passCount }) }}</span>
          <span :class="failCount > 0 ? 'text-red-500' : 'text-ink-muted'">{{ $t('evals.run.fail', { n: failCount }) }}</span>
          <span :class="errorCount > 0 ? 'text-red-500' : 'text-ink-muted'">{{ $t('evals.run.error', { n: errorCount }) }}</span>
          <span v-if="uncheckedCount" class="text-ink-muted">{{ $t('evals.run.noChecksCount', { n: uncheckedCount }) }}</span>
          <span v-if="stoppedCount" class="text-ink-muted">{{ $t('evals.run.stoppedCount', { n: stoppedCount }) }}</span>
        </div>

        <!-- Cases: one flat list, collapsed by default -->
        <div class="border border-gray-100 dark:border-gray-800 rounded-lg divide-y divide-gray-100 dark:divide-gray-800">
          <div v-for="row in caseRows" :key="row.result.id">
            <!-- Collapsed row -->
            <button type="button" class="w-full flex items-center gap-2 px-3 py-2.5 text-start hover:bg-gray-50/70 dark:hover:bg-gray-800/40" @click="toggleRow(row.result.id)">
              <span class="shrink-0 w-4 flex justify-center">
                <Spinner v-if="row.result.status === 'in_progress'" class="w-3.5 h-3.5 text-ink-muted" />
                <Icon v-else-if="row.result.status === 'pass'" :name="isUnchecked(row) ? 'heroicons-minus-circle' : 'heroicons-check'" :class="['w-4 h-4', isUnchecked(row) ? 'text-ink-muted' : 'text-green-600']" />
                <Icon v-else-if="row.result.status === 'fail'" name="heroicons-x-mark" class="w-4 h-4 text-red-500" />
                <Icon v-else-if="row.result.status === 'error'" name="heroicons-exclamation-triangle" class="w-4 h-4 text-red-500" :title="row.result.failure_reason || ''" />
                <Icon v-else :name="row.result.status === 'stopped' ? 'heroicons-stop-circle' : 'heroicons-clock'" class="w-4 h-4 text-gray-300 dark:text-gray-600" />
              </span>
              <span v-text-dir class="text-sm text-gray-900 dark:text-white truncate">{{ row.case?.name || row.result.case_name || '—' }}</span>
              <span v-if="row.result.status === 'error' && row.result.failure_reason" v-text-dir data-testid="case-error-reason" class="min-w-0 truncate text-2xs text-red-500" :title="row.result.failure_reason">{{ row.result.failure_reason }}</span>
              <span class="ms-auto flex items-center gap-3 shrink-0 text-2xs text-ink-muted">
                <span v-if="assertionCount(row) && !isUnchecked(row)">{{ passedAssertions(row) }}/{{ assertionCount(row) }}</span>
                <span v-else data-testid="case-no-checks" :title="assertionCount(row) ? undefined : $t('evals.run.noChecksHint')">{{ $t('evals.run.noChecks') }}</span>
                <span>{{ caseDuration(row) }}</span>
                <Icon name="heroicons-chevron-down" :class="['w-3.5 h-3.5 transition-transform', isRowExpanded(row.result.id) ? 'rotate-180' : '']" />
              </span>
            </button>

            <!-- Expanded: conversation | checks, side by side -->
            <div v-if="isRowExpanded(row.result.id)" class="pb-1">
              <div class="grid grid-cols-1 md:grid-cols-2 md:divide-x md:divide-gray-100 dark:md:divide-gray-800 border-t border-gray-100 dark:border-gray-800">

              <!-- Conversation (report-style, compact) -->
              <div class="space-y-3 px-4 py-3 min-w-0">
                <template v-for="(entry, i) in timelineFor(row)" :key="i">
                  <!-- User turn -->
                  <div v-if="entry.kind === 'user'" class="flex justify-end">
                    <div class="max-w-[85%] rounded-xl px-3 py-1.5 bg-gray-50 dark:bg-gray-800 text-xs text-gray-900 dark:text-white whitespace-pre-wrap break-words" dir="auto">{{ entry.text }}</div>
                  </div>
                  <!-- Thinking -->
                  <div v-else-if="entry.kind === 'thinking'" class="text-2xs text-ink-muted italic leading-relaxed" :class="expandedThinking[`${row.result.id}:${i}`] ? '' : 'line-clamp-2'" role="button" @click="expandedThinking[`${row.result.id}:${i}`] = !expandedThinking[`${row.result.id}:${i}`]" dir="auto">{{ entry.text }}</div>
                  <!-- Tool call -->
                  <div v-else-if="entry.kind === 'tool'" class="flex items-start gap-1.5 text-2xs text-gray-500 dark:text-gray-400">
                    <Icon :name="entry.status === 'error' ? 'heroicons-exclamation-circle' : 'heroicons-wrench-screwdriver'" :class="['w-3 h-3 mt-0.5 shrink-0', entry.status === 'error' ? 'text-red-400' : 'text-ink-muted']" />
                    <!-- A tool's result_summary is the observation the MODEL read: for
                         search_agents that is every matched agent's full schema. Show its
                         first line; the rest opens on click, like a thinking block. -->
                    <span v-if="toolSummaryHasMore(entry.summary)" class="min-w-0 flex-1" role="button" :aria-expanded="!!expandedTool[`${row.result.id}:${i}`]" @click="expandedTool[`${row.result.id}:${i}`] = !expandedTool[`${row.result.id}:${i}`]">
                      <span class="flex items-start gap-1">
                        <span class="min-w-0 line-clamp-1 break-all" dir="auto">
                          <span class="font-medium text-gray-600 dark:text-gray-300">{{ entry.name }}</span>
                          <span class="text-ink-muted"> — {{ toolSummaryHead(entry.summary) }}</span>
                        </span>
                        <Icon :name="expandedTool[`${row.result.id}:${i}`] ? 'heroicons-chevron-up' : 'heroicons-chevron-down'" class="w-3 h-3 mt-0.5 shrink-0 text-ink-muted" />
                      </span>
                      <span v-if="expandedTool[`${row.result.id}:${i}`]" class="mt-1 block max-h-64 overflow-auto whitespace-pre-wrap break-words text-ink-muted" dir="auto" @click.stop>{{ entry.summary }}</span>
                    </span>
                    <span v-else class="min-w-0">
                      <span class="font-medium text-gray-600 dark:text-gray-300">{{ entry.name }}</span>
                      <span v-if="entry.summary" class="text-ink-muted"> — {{ entry.summary }}</span>
                    </span>
                  </div>
                  <!-- Error -->
                  <div v-else-if="entry.kind === 'error'" class="flex items-start gap-1.5 text-2xs text-red-500">
                    <Icon name="heroicons-exclamation-triangle" class="w-3 h-3 mt-0.5 shrink-0" />
                    <span v-text-dir.align class="min-w-0 whitespace-pre-wrap break-words">{{ entry.text }}</span>
                  </div>
                  <!-- Assistant message -->
                  <div v-else class="eval-md text-xs text-gray-800 dark:text-gray-200">
                    <MarkdownRender :content="stripCitations(entry.text)" :final="true" :typewriter="false" :render-code-blocks-as-pre="true" class="markdown-content" />
                  </div>
                </template>
                <div v-if="timelineFor(row).length === 0" class="text-xs text-ink-muted">—</div>
                <div v-if="row.result.failure_reason" v-text-dir.align class="text-2xs text-red-500">{{ row.result.failure_reason }}</div>
              </div>

              <!-- Checks -->
              <div class="px-4 py-3 min-w-0">
                <div v-if="displayRules(row).length" class="space-y-2">
                  <div v-for="it in displayRules(row)" :key="it.originalIdx" class="flex items-start gap-2 text-xs">
                    <span class="shrink-0 w-4 flex justify-center mt-0.5">
                      <Spinner v-if="ruleStatus(row, it.originalIdx) === 'pending'" class="w-3 h-3 text-ink-muted" />
                      <Icon v-else-if="ruleStatus(row, it.originalIdx) === 'pass'" name="heroicons-check" class="w-3.5 h-3.5 text-green-600" />
                      <Icon v-else-if="ruleStatus(row, it.originalIdx) === 'skipped'" name="heroicons-minus-circle" class="w-3.5 h-3.5 text-gray-300 dark:text-gray-600" />
                      <Icon v-else name="heroicons-x-mark" class="w-3.5 h-3.5 text-red-500" />
                    </span>
                    <div class="min-w-0 flex-1">
                      <div class="text-gray-800 dark:text-gray-200">
                        <span class="text-ink-muted">{{ categoryName(ruleCategoryKey(it.rule)) }} · </span>{{ ruleSummaryText(it.rule) }}
                      </div>
                      <div v-if="ruleSecondaryText(row, it)" v-text-dir.align class="mt-0.5 text-2xs text-ink-muted leading-relaxed">{{ ruleSecondaryText(row, it) }}</div>
                    </div>
                  </div>
                </div>
                <div v-else class="text-xs text-ink-muted">{{ $t('evals.run.noRules') }} {{ $t('evals.run.noChecksHint') }}</div>
              </div>

              </div>
              <!-- Meta footer -->
              <div class="px-4 py-2 border-t border-gray-100 dark:border-gray-800 flex flex-wrap items-center gap-x-4 gap-y-1 text-2xs text-ink-muted">
                <span v-if="row.case" class="inline-flex items-center gap-1.5">
                  <LLMProviderIcon :provider="modelProviderType(row.case?.prompt_json?.model_id, row.case)" :icon="true" class="w-3.5 h-3.5" />
                  {{ modelDisplayName(row.case?.prompt_json?.model_id, row.case) }}
                </span>
                <span v-for="dsId in (row.case?.data_source_ids_json || [])" :key="dsId" class="inline-flex items-center gap-1" v-show="dataSourceById[dsId]">
                  <DataSourceIcon v-if="dataSourceById[dsId]" :type="dataSourceById[dsId].type" :icon-token="dataSourceById[dsId].icon_token" :icon="dataSourceById[dsId].icon" class="h-3" />
                  {{ dataSourceById[dsId]?.name }}
                </span>
                <!-- Back to the test case that produced this result (embedded only:
                     the hosting evals panel owns the case editor) -->
                <button v-if="embedded && row.case" type="button" data-testid="open-test-case" class="ms-auto inline-flex items-center gap-1 text-blue-500 hover:underline" @click="emit('open-case', row.result.case_id)">
                  <Icon name="heroicons-beaker" class="w-3 h-3" />
                  {{ $t('evals.run.openTestCase') }}
                </button>
                <NuxtLink v-if="row.result.report_id" :to="`/reports/${row.result.report_id}`" target="_blank" :class="[embedded && row.case ? '' : 'ms-auto', 'inline-flex items-center gap-1 text-blue-500 hover:underline']">
                  {{ $t('evals.run.openReport') }}
                  <Icon name="heroicons-arrow-top-right-on-square" class="w-3 h-3" />
                </NuxtLink>
              </div>
            </div>
          </div>
          <div v-if="caseRows.length === 0" class="px-3 py-6 text-center text-xs text-ink-muted">—</div>
        </div>
        </template>
      </div>
    </div>
    <BuildExplorerModal v-model="showBuildModal" :build-id="buildModalId" />
  </div>
</template>

<script setup lang="ts">
import LLMProviderIcon from '~/components/LLMProviderIcon.vue'
import DataSourceIcon from '~/components/DataSourceIcon.vue'
import Spinner from '~/components/Spinner.vue'
import BuildExplorerModal from '~/components/instructions/BuildExplorerModal.vue'
import { MarkdownRender } from 'markstream-vue'
import { stripCitations } from '~/composables/useCitations'
import { evalOutcome } from '~/utils/evalResults'

const { t } = useI18n()
const toast = useToast()
const { getErrorMessage } = useErrorMessage()

const props = defineProps<{ runId: string; backTo?: string; embedded?: boolean }>()
const emit = defineEmits<{ (e: 'back'): void; (e: 'open-case', caseId: string): void; (e: 'targets', agentIds: string[][]): void }>()
const runId = computed(() => String(props.runId || ''))


type TestRun = {
  id: string
  suite_ids?: string
  trigger_reason?: string
  status: 'in_progress' | 'success' | 'error' | 'stopped'
  started_at?: string
  finished_at?: string
  title?: string
  build_id?: string
  build_number?: number
}

type RuleResult = { ok: boolean, status?: string, message?: string, actual?: any, evidence?: any }
type ResultJson = { totals?: any, rule_results?: RuleResult[], spec?: { rules?: any[] } }
type TestResult = { id: string, run_id: string, case_id: string, case_name?: string | null, status: string, failure_reason?: string | null, result_json?: ResultJson, report_id?: string }
type TestCase = { id: string, name: string, prompt_json: any, expectations_json: { rules: any[] }, data_source_ids_json?: string[] }
// `case` is missing when the test was deleted after the run, or the reader may
// not open it. The result itself still carries the name.
type CaseRow = { result: TestResult, case?: TestCase }

// Conversation entry, rebuilt from the run's completions — same data the
// report page renders, in a compact form.
type TimelineEntry =
  | { kind: 'user', text: string }
  | { kind: 'thinking', text: string }
  | { kind: 'message', text: string }
  | { kind: 'tool', name: string, summary: string, status?: string }
  | { kind: 'error', text: string }

const run = ref<TestRun | null>(null)
// The run was deleted, never existed, or is not the reader's to see.
const notFound = ref(false)
const results = ref<TestResult[]>([])
const suiteName = ref<string>('')
const caseRows = ref<CaseRow[]>([])
const openRows = ref<Record<string, boolean>>({})
const expandedThinking = reactive<Record<string, boolean>>({})
const expandedTool = reactive<Record<string, boolean>>({})

// Summaries longer than this (or spanning lines) collapse to their first line.
const TOOL_SUMMARY_INLINE_MAX = 200
function toolSummaryHead(summary: string): string {
  return (summary || '').trim().split('\n', 1)[0] || ''
}
function toolSummaryHasMore(summary: string): boolean {
  const s = (summary || '').trim()
  return s.includes('\n') || s.length > TOOL_SUMMARY_INLINE_MAX
}
const models = ref<any[]>([])
const modelById = computed<Record<string, any>>(() => Object.fromEntries((models.value || []).map((m: any) => [m.model_id || m.id, m])))
const dataSources = ref<any[]>([])
const dataSourceById = reactive<Record<string, any>>({})
const timelines = reactive<Record<string, TimelineEntry[]>>({})

const showBuildModal = ref(false)
const buildModalId = ref<string | undefined>(undefined)
function openBuild() {
  if (!run.value?.build_id) return
  buildModalId.value = run.value.build_id
  showBuildModal.value = true
}

const suiteId = computed<string>(() => {
  const raw: any = (run.value as any)?.suite_id ?? (run.value as any)?.suite_ids ?? ''
  if (!raw) return ''
  return String(raw).split(',')[0].trim()
})

// Where "Back to Evals" lands when the caller passed no explicit backTo: the
// Evals view that owns this run's suite — the folder, the agent, or the
// org-wide (global) evals. The org-wide /evals page is gone, so a bare
// '/agents' dropped the reader at the explorer root with no Evals open.
const suiteHome = ref<{ folderId: string, agentId: string } | null>(null)
const evalsHome = computed<string>(() => {
  const h = suiteHome.value
  if (!h) return '/agents'
  if (h.folderId) return `/agents/folders/${h.folderId}`
  if (h.agentId) return `/agents/${h.agentId}/evals`
  return '/agents/global-evals'
})

const isRowExpanded = (resultId: string) => !!openRows.value[resultId]
const toggleRow = (resultId: string) => { openRows.value[resultId] = !openRows.value[resultId] }

// ---- Conversation timelines --------------------------------------------

function timelineFromCompletions(comps: any[], caseObj?: TestCase): TimelineEntry[] {
  const out: TimelineEntry[] = []
  const ordered = [...(comps || [])].sort((a, b) => new Date(a?.created_at || 0).getTime() - new Date(b?.created_at || 0).getTime())
  for (const c of ordered) {
    if ((c?.role || '') === 'user') {
      const text = c?.prompt?.content || ''
      if (text) out.push({ kind: 'user', text })
      continue
    }
    if ((c?.role || '') !== 'system') continue
    const blocks = Array.isArray(c?.completion_blocks) ? c.completion_blocks : []
    let emitted = 0
    for (const b of blocks) {
      const reasoning = b?.plan_decision?.reasoning || b?.reasoning || ''
      if (reasoning) { out.push({ kind: 'thinking', text: String(reasoning) }); emitted++ }
      const te = b?.tool_execution
      if (te?.tool_name) { out.push({ kind: 'tool', name: String(te.tool_name), summary: String(te.result_summary || ''), status: te.status }); emitted++ }
      const content = b?.content || b?.plan_decision?.final_answer || b?.plan_decision?.assistant || ''
      if (b?.status === 'error') {
        // Surface the failure itself — an errored block used to vanish,
        // leaving a run that "failed and i have no idea why".
        out.push({ kind: 'error', text: String(content || b?.title || 'The agent errored') })
        emitted++
      } else if (content) {
        out.push({ kind: 'message', text: String(content) })
        emitted++
      }
    }
    if ((c?.status || '') === 'error' && emitted === 0) {
      out.push({ kind: 'error', text: 'The agent run errored before producing output' })
    }
  }
  // Nothing ran yet — show the case prompt so the row isn't empty.
  if (!out.length && caseObj?.prompt_json?.content) out.push({ kind: 'user', text: caseObj.prompt_json.content })
  return out
}

function timelineFor(row: CaseRow): TimelineEntry[] {
  const tl = timelines[String(row.result.id)]
  if (tl && tl.length) return tl
  const text = row.case?.prompt_json?.content || ''
  return text ? [{ kind: 'user', text }] : []
}

async function refreshTimelines() {
  try {
    const statusRes: any = await useMyFetch(`/api/tests/runs/${runId.value}/status?limit=20`)
    const payload = (statusRes?.data?.value || {}) as any
    const items = Array.isArray(payload?.results) ? payload.results : []
    for (const it of items) {
      const rid = String(it?.result?.id || '')
      if (!rid) continue
      timelines[rid] = timelineFromCompletions(it?.completions || [])
    }
  } catch {}
}

// ---- Load ---------------------------------------------------------------

let runLoaded = () => {}
const runKnown = new Promise<void>(resolve => { runLoaded = resolve })

const load = async () => {
  try {
    const [runRes, resRes, modelsRes, dsRes] = await Promise.all([
      useMyFetch<TestRun>(`/api/tests/runs/${runId.value}`),
      useMyFetch<TestResult[]>(`/api/tests/runs/${runId.value}/results`),
      useMyFetch<any[]>(`/api/llm/models?is_enabled=true&kind=all`),
      useMyFetch<any[]>(`/data_sources/active`),
    ])
    run.value = runRes.data.value as any
    notFound.value = [403, 404].includes(Number((runRes.error.value as any)?.statusCode))
    runLoaded()
    if (notFound.value) return
    results.value = (resRes.data.value as any[]) || []
    models.value = (modelsRes.data.value as any[]) || []
    dataSources.value = (dsRes.data.value as any[]) || []
    for (const ds of dataSources.value) dataSourceById[String(ds.id)] = ds

    const sid = suiteId.value
    if (sid) {
      const suiteRes: any = await useMyFetch(`/api/tests/suites/${sid}`)
      const suite = suiteRes?.data?.value
      suiteName.value = suite?.name || ''
      if (suite) suiteHome.value = { folderId: String(suite.owner_folder_id || ''), agentId: String(suite.data_source_id || '') }
    }
    const caseFetches = results.value.map(r => useMyFetch<TestCase>(`/api/tests/cases/${r.case_id}`))
    const caseResponses = await Promise.all(caseFetches)
    const casesById: Record<string, TestCase> = {}
    for (const cr of caseResponses) {
      const c = cr.data.value as any
      if (c?.id) casesById[c.id] = c
    }
    caseRows.value = results.value.map(r => ({ result: r, case: casesById[r.case_id] }))
    emit('targets', caseRows.value.map(row => row.case?.data_source_ids_json || []))
    // A single-case run has nothing to scan — open it right away.
    if (results.value.length === 1) openRows.value[String(results.value[0].id)] = true
    await refreshTimelines()
  } catch (e) {
    console.error('Failed to load run', e)
  } finally {
    runLoaded()
  }
}

// ---- Status helpers -----------------------------------------------------

const runStatusClass = (status?: string) => {
  if (status === 'success' || status === 'pass') return 'bg-green-100 text-green-800'
  if (status === 'error' || status === 'fail') return 'bg-red-100 text-red-800'
  return 'bg-gray-100 text-gray-800 dark:bg-gray-800 dark:text-gray-300'
}

const prettyStatus = (status?: string) => {
  if (!status) return '—'
  if (status === 'in_progress') return t('evals.run.statusInProgress')
  if (status === 'success') return t('evals.run.statusSuccess')
  if (status === 'fail') return t('evals.run.statusFailed')
  if (status === 'error') return t('evals.run.statusError')
  if (status === 'stopped') return t('evals.run.statusStopped')
  if (status === 'no_checks') return t('evals.run.noChecks')
  return status.replace('_', ' ')
}

// A case without rules, or whose rules were all skipped, ends as 'pass', but nothing was checked.
const isUnchecked = (row: CaseRow) => evalOutcome(row.result) === 'no_checks'
const uncheckedCount = computed(() => caseRows.value.filter(isUnchecked).length)
const passCount = computed(() => results.value.filter(r => r.status === 'pass').length - uncheckedCount.value)
const failCount = computed(() => results.value.filter(r => r.status === 'fail').length)
const errorCount = computed(() => results.value.filter(r => r.status === 'error').length)
const stoppedCount = computed(() => results.value.filter(r => r.status === 'stopped').length)

const derivedRunStatus = computed<'in_progress' | 'success' | 'fail' | 'error' | 'stopped' | 'no_checks'>(() => {
  try {
    if (run.value?.status === 'stopped') return 'stopped'
    const list = results.value || []
    if (list.some(r => r.status === 'in_progress')) return 'in_progress'
    if (list.some(r => r.status === 'error')) return 'error'
    if (list.some(r => r.status === 'fail')) return 'fail'
    if (list.length > 0 && list.every(r => r.status === 'pass')) {
      // Nothing was checked, so nothing passed: not a green run.
      return caseRows.value.length && caseRows.value.every(isUnchecked) ? 'no_checks' : 'success'
    }
    return (run.value?.status as any) || 'in_progress'
  } catch {
    return (run.value?.status as any) || 'in_progress'
  }
})

// ---- Time formatting ----------------------------------------------------

const { relativeTime } = useRelativeTime()
const timeAgo = (iso?: string | null) => relativeTime(iso) || '—'

const { triggerLabel } = useEvalRunStart()

const { durationMs, elapsed } = useFormatDuration()
const formatDuration = (start?: string | null, end?: string | null) => elapsed(start, end) || '—'

const caseDuration = (row: CaseRow) => {
  const ms = row.result.result_json?.totals && typeof row.result.result_json.totals.duration_ms === 'number'
    ? Number(row.result.result_json.totals.duration_ms)
    : null
  return typeof ms === 'number' ? durationMs(ms) : '—'
}

// ---- Rules --------------------------------------------------------------

const specRulesForRow = (row: CaseRow): any[] => {
  const specRules = row.result.result_json?.spec?.rules
  if (Array.isArray(specRules)) return specRules
  return row.case?.expectations_json?.rules || []
}

const displayRules = (row: CaseRow): Array<{ rule: any, originalIdx: number }> => {
  const rules = specRulesForRow(row)
  const out: Array<{ rule: any, originalIdx: number }> = []
  for (let i = 0; i < rules.length; i++) {
    const r = rules[i]
    // Judge model_id is configuration, not an assertion.
    if (r?.target?.category === 'judge' && r?.target?.field === 'model_id') continue
    out.push({ rule: r, originalIdx: i })
  }
  return out
}

const assertionCount = (row: CaseRow) => displayRules(row).length

const passedAssertions = (row: CaseRow): number => {
  const rr = row.result.result_json?.rule_results || []
  if (!Array.isArray(rr)) return 0
  let cnt = 0
  for (const it of displayRules(row)) {
    const entry = rr[it.originalIdx]
    if (entry && entry.ok === true) cnt++
  }
  return cnt
}

const CATEGORY_LABELS = computed<Record<string, string>>(() => ({
  'tool:create_data': t('evals.category.createData'),
  'tool:clarify': t('evals.category.clarify'),
  'tool:describe_table': t('evals.category.describeTable'),
  'metadata': t('evals.category.metadata'),
  'completion': t('evals.category.completion'),
  'judge': t('evals.category.judge'),
}))
const humanize = (s?: string) => String(s || '').replace(/_/g, ' ').replace(/\b\w/g, (m) => m.toUpperCase())
const categoryName = (cat?: string) => {
  const c = String(cat || '')
  if (!c) return ''
  if (CATEGORY_LABELS.value[c]) return CATEGORY_LABELS.value[c]
  if (c.startsWith('tool:')) return humanize(c.split(':')[1] || '')
  return humanize(c)
}
const ruleCategoryKey = (rule: any): string => {
  const legacy = String(rule?.target?.category || '')
  if (legacy) return legacy
  const type = String(rule?.type || '')
  if (type === 'judge') return 'judge'
  if (type === 'tool.calls') return `tool:${rule?.tool || ''}`
  if (type === 'ordering') return 'ordering'
  if (type === 'phase') return 'phase'
  return type
}
const isJudgeRule = (rule: any): boolean => rule?.type === 'judge' || String(rule?.target?.category || '') === 'judge'

const opLabel = (op?: string) => {
  switch (op) {
    case 'text.contains': return t('evals.op.textContains')
    case 'text.not_contains': return t('evals.op.textNotContains')
    case 'text.equals': return t('evals.op.textEquals')
    case 'text.regex': return t('evals.op.textRegex')
    case 'number.cmp': return t('evals.op.numberCmp')
    case 'length.cmp': return t('evals.op.lengthCmp')
    case 'list.contains': return t('evals.op.listContains')
    case 'list.contains_any': return t('evals.op.listContainsAny')
    case 'list.contains_all': return t('evals.op.listContainsAll')
    default: return String(op || '')
  }
}
const cmpSymbol = (op?: string) => {
  switch (op) {
    case 'gt': return '>'
    case 'gte': return '≥'
    case 'lt': return '<'
    case 'lte': return '≤'
    case 'eq': return '='
    case 'ne': return '≠'
    default: return String(op || '')
  }
}

const quote = (s: string) => `"${s}"`
const joinedQuoted = (arr: any[]) => quote(arr.map((v) => String(v)).join('; '))
const ruleSummaryText = (rule: any): string => {
  try {
    if (isJudgeRule(rule)) {
      const val = rule?.prompt ?? rule?.matcher?.value ?? rule?.target?.value
      return typeof val === 'string' ? val : String(val ?? 'Prompt')
    }
    if (rule?.type === 'tool.calls') {
      const tool = rule?.tool || 'tool'
      const bounds: string[] = []
      if (typeof rule?.min_calls === 'number' && rule.min_calls > 0) bounds.push(`≥ ${rule.min_calls}`)
      if (typeof rule?.max_calls === 'number' && rule.max_calls != null) bounds.push(`≤ ${rule.max_calls}`)
      return bounds.length ? `${tool} called ${bounds.join(', ')}` : `${tool} called`
    }
    if (rule?.type === 'ordering') {
      const seq = Array.isArray(rule?.sequence) ? rule.sequence.map((s: any) => s?.tool_or_bind || '?') : []
      return seq.length ? `Order: ${seq.join(' → ')}` : 'Ordering'
    }
    if (rule?.type === 'phase') {
      return `Phase '${rule?.phase}' ${rule?.occurred === false ? 'did not run' : 'ran'}`
    }
    const field = humanize(rule?.target?.field || '')
    const op = opLabel(rule?.matcher?.type)
    const m = rule?.matcher || {}
    if (m?.type === 'list.contains_any' || m?.type === 'list.contains_all') {
      const vals = Array.isArray(m?.values) ? m.values : []
      return `${field} ${op} ${joinedQuoted(vals)}`
    }
    if (m?.type === 'text.regex') return `${field} ${op} /${String(m?.pattern || '')}/`
    if (m?.type === 'number.cmp' || m?.type === 'length.cmp') return `${field} ${op} ${cmpSymbol(m?.op)} ${m?.value}`
    return `${field} ${op} ${quote(String(m?.value ?? ''))}`
  } catch {
    return '—'
  }
}

const ruleResultAt = (row: CaseRow, idx: number) => {
  const rr = row.result.result_json?.rule_results || []
  if (!Array.isArray(rr) || idx < 0 || idx >= rr.length) return null
  return rr[idx] || null
}
const RESULT_TERMINAL = ['pass', 'fail', 'error', 'stopped']
const ruleStatus = (row: CaseRow, idx: number): 'pending' | 'pass' | 'fail' | 'skipped' => {
  const rr = ruleResultAt(row, idx)
  if (!rr || typeof rr.ok !== 'boolean') {
    // No persisted verdict. Pending only while the case can still produce
    // one — a stopped/errored case never evaluated its rules, and showing
    // a spinner forever there read as "still judging".
    return RESULT_TERMINAL.includes(String(row.result.status || '')) ? 'skipped' : 'pending'
  }
  if (rr.status === 'skipped') return 'skipped'
  return rr.ok ? 'pass' : 'fail'
}

// One compact secondary line per rule: judge reasoning, failure message, or
// the observed value — whichever says the most, without repeating itself.
const ruleSecondaryText = (row: CaseRow, it: { rule: any, originalIdx: number }): string => {
  const rr: any = ruleResultAt(row, it.originalIdx)
  if (!rr) return ''
  const reasoning = String(rr?.evidence?.reasoning || '')
  const message = String(rr?.message || '')
  if (isJudgeRule(it.rule)) return reasoning || message
  const parts: string[] = []
  const actual = rr?.actual
  if (actual != null && ruleStatus(row, it.originalIdx) !== 'pending') {
    const text = typeof actual === 'string' ? actual : Array.isArray(actual) ? actual.map(String).join('; ') : JSON.stringify(actual)
    if (text !== '' && text !== 'true') parts.push(`${t('evals.run.actual')} ${text}`)
  }
  if (message && message !== reasoning) parts.push(message)
  return parts.join(' · ')
}

// ---- Model / provider ---------------------------------------------------

// A case with no model ran on the runner's inherited default (group, else
// org), which the models list marks per caller.
const orgDefaultModel = computed<any | null>(() =>
  (models.value || []).find((m: any) => m?.is_inherited_default)
  || (models.value || []).find((m: any) => m?.is_default)
  || null
)
const resolveModel = (modelId?: string, caseObj?: TestCase): any | null => {
  const m = modelById.value[String(modelId || '')]
  if (m) return m
  const ms: any = (caseObj as any)?.model_summary
  if (ms) return ms
  if (!modelId) return orgDefaultModel.value
  return null
}
const modelProviderType = (modelId?: string, caseObj?: TestCase) => {
  const m = resolveModel(modelId, caseObj)
  return m?.provider?.provider_type || m?.provider_type || 'default'
}
const modelDisplayName = (modelId?: string, caseObj?: TestCase) => {
  const m = resolveModel(modelId, caseObj)
  return m?.name || m?.model_id || modelId || t('evals.run.defaultModel')
}

// ---- Stop / refresh -----------------------------------------------------

const stopping = ref(false)
const stopRun = async () => {
  if (stopping.value || !run.value?.id || run.value.status !== 'in_progress') return
  stopping.value = true
  try {
    const res: any = await useMyFetch(`/api/tests/runs/${run.value.id}/stop`, { method: 'POST' })
    if (res?.error?.value) throw res.error.value
    await load()
  } catch (e) {
    toast.add({ title: t('evals.run.stopFailed'), description: getErrorMessage(e), color: 'red' })
  } finally {
    stopping.value = false
  }
}

const refreshTimer = ref<any>(null)
const timelineTimer = ref<any>(null)
const isTerminalStatus = (s?: string | null) => ['pass', 'fail', 'error', 'success', 'stopped'].includes(String(s || ''))

// A failed read keeps the last good view: a dropped connection must not blank
// the page, and the next refresh catches up.
const reloadRun = async () => {
  const fresh = (await useMyFetch<TestRun>(`/api/tests/runs/${runId.value}`)).data.value as any
  if (fresh) run.value = fresh
}
const reloadResults = async () => {
  const fresh = (await useMyFetch<TestResult[]>(`/api/tests/runs/${runId.value}/results`)).data.value as any[] | null
  if (!fresh) return
  results.value = fresh
  const byCase: Record<string, TestCase> = Object.fromEntries(caseRows.value.flatMap(r => r.case ? [[r.case.id, r.case]] : []))
  caseRows.value = fresh.map(r => ({ result: r, case: byCase[r.case_id] }))
}
const refreshAll = async () => {
  try {
    await reloadRun()
    await reloadResults()
    await refreshTimelines()
  } catch (e) {
    console.error('Failed to refresh the run', e)
  }
}
const scheduleRefresh = (delayMs: number = 400) => {
  if (refreshTimer.value) clearTimeout(refreshTimer.value)
  refreshTimer.value = setTimeout(async () => {
    refreshTimer.value = null
    await refreshAll()
  }, delayMs)
}
// Debounced conversation refresh while agents stream.
const scheduleTimelineRefresh = (delayMs: number = 900) => {
  if (timelineTimer.value) return
  timelineTimer.value = setTimeout(async () => {
    try { await refreshTimelines() } finally { timelineTimer.value = null }
  }, delayMs)
}

// ---- Live updates -------------------------------------------------------
// Statuses arrive as events on the run's stream; conversation content is
// re-pulled (debounced) from /status, the same source the report page renders.
// The server executes the run by itself, so when the stream ends early the run
// goes on: poll until it is over.

let unmounted = false
let reader: ReadableStreamDefaultReader<Uint8Array> | null = null
const POLL_MS = 3000

function onStreamEvent(name: string, payload: any) {
  if (name === 'run.started') return
  if (name === 'result.update') {
    const i = results.value.findIndex(r => String(r.id) === String(payload?.result_id || ''))
    if (i >= 0) {
      const next = { ...results.value[i] }
      if (payload.status) next.status = payload.status
      if (payload.result_json) next.result_json = payload.result_json
      if (payload.failure_reason) next.failure_reason = payload.failure_reason
      results.value = results.value.map((r, at) => at === i ? next : r)
      caseRows.value = caseRows.value.map(row => row.result.id === next.id ? { ...row, result: next } : row)
    }
    if (isTerminalStatus(payload?.status)) scheduleRefresh()
    else scheduleTimelineRefresh()
  } else if (name === 'run.finished') {
    scheduleRefresh(0)
  } else if (name === 'completion.finished' || name === 'completion.error') {
    scheduleRefresh(600)
  } else {
    // run.progress, block.*, decision.*, tool.*: content changed somewhere.
    scheduleTimelineRefresh()
  }
}

async function followStream() {
  const raw: any = await useMyFetch(`/tests/runs/${runId.value}/stream`, { method: 'POST', stream: true } as any)
  const res = (raw?.data?.value ?? raw?.data) as Response | undefined
  reader = res?.ok ? (res.body?.getReader?.() || null) : null
  if (!reader) return
  const decoder = new TextDecoder()
  let buffer = ''
  while (!unmounted) {
    const { done, value } = await reader.read()
    if (done) return
    buffer += decoder.decode(value, { stream: true })
    let idx
    while ((idx = buffer.indexOf('\n\n')) !== -1) {
      const lines = buffer.slice(0, idx).split('\n')
      buffer = buffer.slice(idx + 2)
      const name = lines.find(l => l.startsWith('event:'))?.slice(6).trim() || 'message'
      const data = lines.filter(l => l.startsWith('data:')).map(l => l.slice(5).trim()).join('')
      if (!data) continue
      try {
        const parsed = JSON.parse(data)
        onStreamEvent(name, parsed && typeof parsed === 'object' && 'data' in parsed ? parsed.data : parsed)
      } catch { /* a malformed event: the refreshes carry the state */ }
    }
  }
}

onMounted(async () => {
  load()
  await runKnown
  if (notFound.value || unmounted) return
  try {
    await followStream()
  } catch { /* the connection dropped; polling takes over */ }
  while (!unmounted) {
    await refreshAll()
    if (run.value && run.value.status !== 'in_progress') return
    await new Promise(resolve => setTimeout(resolve, POLL_MS))
  }
})

onBeforeUnmount(() => {
  unmounted = true
  reader?.cancel().catch(() => {})
  if (refreshTimer.value) clearTimeout(refreshTimer.value)
  if (timelineTimer.value) clearTimeout(timelineTimer.value)
})
</script>

<style scoped>
.eval-md :deep(.markdown-content) {
  font-size: 12px;
  line-height: 1.55;
}
.eval-md :deep(.markdown-content p) {
  margin: 0.35em 0;
}
.eval-md :deep(.markdown-content table) {
  font-size: 11px;
}
.eval-md :deep(.markdown-content pre) {
  font-size: 11px;
}
.line-clamp-2 {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  cursor: pointer;
}
</style>
