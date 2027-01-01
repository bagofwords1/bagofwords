<template>
    <div v-if="forbidden" class="mt-16 px-6 text-center text-sm" data-testid="evals-no-access">
        <p class="font-medium text-gray-900 dark:text-white">{{ $t('dashboardCollab.accessRequest.noAccessTitle') }}</p>
        <p class="mt-1 text-ink-muted">{{ $t('evals.noAccessBody') }}</p>
    </div>
    <div v-else class="text-sm">
        <div class="px-6 py-5">
            <!-- Inline stat row (hidden while a run detail is open — the
                 run header carries its own context) -->
            <div v-if="!openRunId" class="flex flex-wrap items-center gap-x-5 gap-y-1 text-xs text-gray-500 dark:text-gray-400 mb-4">
                <span v-if="agentId" class="inline-flex items-center gap-1.5">
                    {{ $t('evals.panel.status') }}
                    <span :class="['inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-2xs font-medium', reliabilityBadgeClass]">
                        <UIcon :name="reliabilityIcon" class="w-3 h-3" />{{ reliabilityLabel }}
                    </span>
                </span>
                <span data-testid="evals-case-count"><span class="font-semibold text-gray-900 dark:text-white">{{ scopedCases.length }}</span> {{ $t('evals.panel.testCases', scopedCases.length) }}</span>
                <span><span class="font-semibold text-gray-900 dark:text-white">{{ agentRuns.length }}</span> {{ $t('evals.panel.runs', agentRuns.length) }}</span>
                <span class="inline-flex items-center gap-1.5">
                    {{ $t('evals.panel.lastResult') }}
                    <span v-if="lastRunStatus" :class="['inline-flex items-center px-2 py-0.5 rounded-full text-2xs font-medium', statusClass(lastRunStatus)]">
                        {{ localizedStatus(lastRunStatus) }}
                    </span>
                    <span v-else class="text-ink-muted">—</span>
                </span>
            </div>

            <!-- Sub-tabs + toolbar -->
            <div v-if="!openRunId" class="flex flex-wrap items-center gap-2 mb-4">
                <div class="flex items-center gap-1 whitespace-nowrap">
                    <button type="button" :class="tabClass('tests')" @click="activeTab = 'tests'">{{ $t('evals.tabs.tests') }}</button>
                    <button type="button" :class="tabClass('runs')" @click="activeTab = 'runs'">{{ $t('evals.tabs.runs') }}</button>
                </div>
                <div class="ms-auto flex flex-wrap items-center gap-2 whitespace-nowrap">
                    <slot name="actions" />
                    <button v-if="canManage && agentId" type="button" class="h-7 px-2.5 rounded-md border border-gray-200 dark:border-gray-800 text-gray-700 dark:text-gray-300 text-xs font-medium hover:bg-gray-50 dark:hover:bg-gray-800/50 inline-flex items-center gap-1" @click="showSelfLearning = true"><UIcon name="i-heroicons-sparkles" class="w-3.5 h-3.5 text-blue-500" />{{ $t('agentsPage.selfLearning') }}</button>
                    <input
                        v-if="activeTab === 'tests'"
                        v-model="searchTerm"
                        type="text"
                        :placeholder="$t('evals.tests.search')"
                        class="h-7 px-2 text-xs bg-gray-50 border border-gray-200 rounded-md outline-none focus:border-gray-400 focus:bg-white placeholder:text-ink-subtle w-32 dark:bg-gray-800 dark:border-gray-700 dark:text-gray-100 dark:placeholder-gray-500"
                    />
                    <template v-if="activeTab === 'tests'">
                        <UButton :disabled="!selectedRunnable.length || !!starting" :loading="starting === 'selected'" data-testid="run-selected" color="blue" size="xs" icon="i-heroicons-play" @click="runSelected">
                            {{ $t('evals.tests.runSelected') }}<template v-if="selectedRunnable.length"> ({{ selectedRunnable.length }})</template>
                        </UButton>
                        <UButton v-if="selectedDrafts.length" data-testid="promote-selected" :loading="promoting" color="green" size="xs" variant="soft" icon="i-heroicons-check-badge" @click="promoteCases(selectedDrafts)">
                            {{ $t('evals.tests.promoteSelected', { n: selectedDrafts.length }) }}
                        </UButton>
                        <UButton color="blue" size="xs" variant="soft" icon="i-heroicons-plus" @click="addNewTest">
                            {{ $t('evals.tests.addNew') }}
                        </UButton>
                    </template>
                </div>
            </div>

            <!-- Tests tab -->
            <div v-if="activeTab === 'tests'">
                <table class="min-w-full text-xs">
                    <thead>
                        <tr class="border-b border-gray-100 dark:border-gray-800 text-2xs font-semibold uppercase tracking-wider text-ink-muted">
                            <th class="py-2 pe-2 w-8 text-start">
                                <input type="checkbox" :checked="allVisibleSelected" @change="toggleAllVisible" />
                            </th>
                            <th class="py-2 pe-4 text-start">{{ $t('evals.tests.colTest') }}</th>
                            <th class="py-2 pe-4 text-start">{{ $t('evals.tests.colRules') }}</th>
                            <th class="py-2 pe-4 text-start">{{ $t('evals.tests.colSuite') }}</th>
                            <th class="py-2 text-start">{{ $t('evals.tests.colOptions') }}</th>
                        </tr>
                    </thead>
                    <tbody class="divide-y divide-gray-50 dark:divide-gray-800">
                        <tr v-if="loadingCases">
                            <td colspan="5" class="text-center text-ink-muted text-xs py-8">{{ $t('common.loading') }}</td>
                        </tr>
                        <tr v-for="c in pagedCases" :key="c.id" :data-case-id="c.id" :class="['hover:bg-gray-50 dark:hover:bg-gray-800/50 transition-colors', highlightCaseId === c.id ? 'bg-blue-50 dark:bg-blue-500/10' : '']">
                            <td class="py-2 pe-2 w-8 align-top">
                                <input type="checkbox" :checked="selectedIds.has(c.id)" @change="toggleOne(c.id)" />
                            </td>
                            <td class="py-2 pe-4">
                                <div class="flex items-center gap-1.5 max-w-[360px]">
                                    <span v-if="c.status === 'draft'" class="inline-flex items-center rounded-full bg-amber-100 text-amber-800 dark:bg-amber-500/10 dark:text-amber-400 text-2xs font-medium px-2 py-0.5 shrink-0">{{ $t('evals.panel.draft') }}</span>
                                    <span v-else-if="c.status === 'archived'" class="inline-flex items-center rounded-full bg-gray-200 text-gray-700 dark:bg-gray-800 dark:text-gray-300 text-2xs font-medium px-2 py-0.5 shrink-0">{{ $t('evals.panel.archived') }}</span>
                                    <span v-if="c.auto_generated" class="inline-flex items-center rounded-full bg-purple-100 text-purple-800 dark:bg-purple-500/10 dark:text-purple-400 text-2xs font-medium px-2 py-0.5 shrink-0">{{ $t('evals.panel.auto') }}</span>
                                    <span v-text-dir class="truncate flex-1" :title="c.prompt_json?.content || ''">{{ ownName(c) || c.prompt_json?.content || '—' }}</span>
                                </div>
                                <div v-if="ownName(c) && c.prompt_json?.content" v-text-dir class="truncate max-w-[360px] text-2xs text-ink-muted" :title="c.prompt_json.content">{{ c.prompt_json.content }}</div>
                            </td>
                            <td class="py-2 pe-4 text-gray-700 dark:text-gray-300">
                                <div class="flex flex-wrap gap-1 max-w-[200px]">
                                    <span
                                        v-for="cat in categoriesForCase(c)"
                                        :key="cat.key"
                                        :class="['inline-flex items-center rounded-full border text-2xs px-2 py-0.5', badgeClassesFor(cat.key)]"
                                    >{{ cat.label }}</span>
                                    <span v-if="!hasChecks(c)" data-testid="no-checks" class="inline-flex items-center rounded-full border border-dashed border-gray-300 dark:border-gray-700 text-ink-muted text-2xs px-2 py-0.5" :title="$t('evals.run.noChecksHint')">{{ $t('evals.run.noChecks') }}</span>
                                </div>
                            </td>
                            <td class="py-2 pe-4 text-gray-600 dark:text-gray-400">{{ c.suite_name }}</td>
                            <td class="py-2">
                                <div class="flex items-center gap-1">
                                    <UButton v-if="c.status === 'draft' && canEditCase(c)" color="green" size="2xs" variant="ghost" icon="i-heroicons-check-badge" :disabled="promoting" @click="promoteCases([c])">{{ $t('evals.tests.promote') }}</UButton>
                                    <UButton v-if="canEditCase(c)" color="gray" size="2xs" variant="ghost" icon="i-heroicons-pencil-square" @click="editCase(c)">{{ $t('evals.tests.actionEdit') }}</UButton>
                                    <UButton v-if="canRunCase(c)" color="blue" size="2xs" variant="ghost" icon="i-heroicons-play" :disabled="!!starting" :loading="starting === c.id" @click="runCase(c)">{{ $t('evals.tests.actionRunTest') }}</UButton>
                                    <UButton v-if="canEditCase(c)" color="red" size="2xs" variant="ghost" icon="i-heroicons-trash" @click="deleteCase(c)">{{ $t('evals.tests.actionDelete') }}</UButton>
                                </div>
                            </td>
                        </tr>
                        <tr v-if="!loadingCases && pagedCases.length === 0">
                            <td colspan="5" class="text-center text-ink-muted text-xs py-8">{{ loadFailed || (scopedCases.length ? $t('evals.tests.noMatch') : $t('evals.tests.empty')) }}</td>
                        </tr>
                    </tbody>
                </table>
                <div class="flex items-center justify-between pt-3">
                    <div class="text-xs text-gray-500 dark:text-gray-400">{{ $t('evals.pagination.showing', { page: casesPage, n: pagedCases.length }) }}</div>
                    <div class="flex items-center gap-1.5">
                        <UButton size="xs" variant="ghost" :disabled="casesPage <= 1" @click="casesPage--">{{ $t('evals.pagination.prev') }}</UButton>
                        <UButton size="xs" variant="ghost" :disabled="!casesHasNext" @click="casesPage++">{{ $t('evals.pagination.next') }}</UButton>
                    </div>
                </div>
            </div>

            <!-- Runs tab: nested run detail (stays inside the explorer) -->
            <div v-else-if="activeTab === 'runs' && openRunId">
                <EvalRunDetail :run-id="openRunId" embedded @back="closeRunDetail" @open-case="openCaseFromRun" @targets="leaveForeignRun" />
            </div>

            <!-- Runs tab (manual checks + automation, one list) -->
            <div v-else-if="activeTab === 'runs'">
                <div class="flex items-center justify-between mb-3">
                    <div class="text-xs text-gray-500 dark:text-gray-400">{{ $t('evals.panel.runsHint') }}</div>
                    <UButton v-if="suiteGroups.size > 0" data-testid="run-evals" color="blue" size="xs" variant="soft" icon="i-heroicons-bolt"
                        @click="openRunEvalsModal">
                        {{ $t('evals.panel.runEvals') }}
                    </UButton>
                </div>
                <div v-if="canManage && agentId && autoEnabled === false" class="mb-4 flex items-center justify-between gap-3 rounded-md border border-gray-200 dark:border-gray-800 bg-gray-50 dark:bg-gray-800/40 px-3 py-2">
                    <div class="flex items-center gap-2 text-xs text-gray-600 dark:text-gray-400">
                        <UIcon name="i-heroicons-sparkles" class="w-4 h-4 text-blue-500 shrink-0" />
                        {{ $t('evals.panel.selfLearningOff') }}
                    </div>
                    <button type="button" class="shrink-0 h-7 px-2.5 rounded-md bg-blue-600 text-white text-xs font-medium hover:bg-blue-700" @click="showSelfLearning = true">{{ $t('evals.panel.setUp') }}</button>
                </div>
                <table class="min-w-full text-xs">
                    <thead>
                        <tr class="border-b border-gray-100 dark:border-gray-800 text-2xs font-semibold uppercase tracking-wider text-ink-muted">
                            <th class="py-2 pe-4 text-start">{{ $t('evals.runs.colTitle') }}</th>
                            <th class="py-2 pe-4 text-start">{{ $t('evals.runs.colStarted') }}</th>
                            <th class="py-2 pe-4 text-start">{{ $t('evals.runs.colTrigger') }}</th>
                            <th class="py-2 pe-4 text-start">{{ $t('evals.runs.colStatus') }}</th>
                            <th class="py-2 pe-4 text-start">{{ $t('evals.runs.colResults') }}</th>
                            <th class="py-2 text-start">{{ $t('evals.runs.colDuration') }}</th>
                        </tr>
                    </thead>
                    <tbody class="divide-y divide-gray-50 dark:divide-gray-800">
                        <tr v-if="loadingRuns">
                            <td colspan="6" class="text-center text-ink-muted text-xs py-8">{{ $t('common.loading') }}</td>
                        </tr>
                        <tr v-for="r in agentRuns" :key="r.id" class="hover:bg-gray-50 dark:hover:bg-gray-800/50">
                            <td class="py-2 pe-4">
                                <button type="button" class="text-blue-600 dark:text-blue-400 hover:underline text-start" @click="openRunId = r.id">
                                    {{ r.title || $t('evals.runs.fallbackTitle') }}
                                </button>
                            </td>
                            <td class="py-2 pe-4 text-gray-600 dark:text-gray-400 whitespace-nowrap">{{ formatDate(r.started_at) }}</td>
                            <td class="py-2 pe-4">
                                <span class="text-gray-600 dark:text-gray-400 first-letter:uppercase inline-block">{{ triggerLabel(r.trigger_reason) }}</span>
                                <span v-if="runOutcome(r.id)" class="ms-1.5 inline-flex px-1.5 py-0.5 rounded text-2xs font-medium align-middle" :class="runOutcome(r.id).cls" :title="runOutcome(r.id).title">
                                    {{ runOutcome(r.id).label }}
                                </span>
                            </td>
                            <td class="py-2 pe-4">
                                <span class="inline-flex px-2 py-0.5 text-2xs font-medium rounded-full" :class="runStatusClass(r)">
                                    {{ localizedStatus(derivedRunStatus(r)) || '—' }}
                                </span>
                            </td>
                            <td class="py-2 pe-4">
                                <span :class="resultBadgeClass(r)">{{ resultSummary(r) }}</span>
                            </td>
                            <td class="py-2 text-gray-600 dark:text-gray-400">{{ formatDuration(r.started_at, r.finished_at) }}</td>
                        </tr>
                        <tr v-if="!loadingRuns && agentRuns.length === 0">
                            <td colspan="6" class="text-center text-ink-muted text-xs py-8">{{ $t('evals.runs.empty') }}</td>
                        </tr>
                    </tbody>
                </table>
            </div>

        </div>
        <AddTestCaseModal
            v-if="showAddCase"
            v-model="showAddCase"
            :suite-id="selectedSuiteId"
            :case-id="selectedCaseId"
            :agent-id="agentId"
            :folder-id="folderId"
            :folder-name="folderName"
            :folder-can-query="folderCanQuery"
            :folder-suites="folderSuites?.filter(s => s.owned)"
            @created="onCaseCreated"
            @updated="onCaseSaved"
            @promoted="onCasePromoted"
        />

        <!-- Run evals — pick a suite and run its cases -->
        <UModal v-model="showRunEvals" :ui="{ width: 'sm:max-w-md' }">
            <div class="p-5">
                <div class="flex items-center gap-2 mb-3">
                    <UIcon name="i-heroicons-bolt" class="w-4 h-4 text-blue-500" />
                    <div class="text-sm font-semibold text-gray-900 dark:text-white">{{ $t('evals.panel.runEvals') }}</div>
                </div>
                <label class="block text-sm font-medium text-gray-900 dark:text-white mb-1.5">{{ $t('evals.panel.suites') }}</label>
                <USelectMenu
                    v-model="runEvalsSuiteIds"
                    :options="runEvalsSuiteOptions"
                    value-attribute="value"
                    option-attribute="label"
                    multiple
                    size="md"
                    class="w-full"
                    :ui="{ width: 'w-full' }"
                >
                    <template #label>
                        <span v-if="runEvalsAllSelected">{{ $t('evals.panel.allSuites', { n: runEvalsCount }) }}</span>
                        <span v-else-if="runEvalsSuiteIds.length">{{ $t('evals.panel.suitesPicked', { n: runEvalsSuiteIds.length, cases: runEvalsCount }, runEvalsSuiteIds.length) }}</span>
                        <span v-else class="text-ink-muted">{{ $t('evals.panel.noSuitesPicked') }}</span>
                    </template>
                </USelectMenu>
                <p class="mt-1.5 text-2xs text-ink-muted">
                    {{ $t('evals.panel.runHint') }}
                </p>
                <p v-if="runEvalsSkipped > 0" class="mt-1 text-2xs text-amber-600 dark:text-amber-400">
                    {{ $t('evals.runEvals.notRun', { n: runEvalsSkipped }, runEvalsSkipped) }}
                </p>
                <div class="flex justify-end gap-2 mt-5">
                    <button class="px-3 py-1.5 text-xs border border-gray-300 dark:border-gray-700 text-gray-700 dark:text-gray-300 rounded-lg hover:bg-gray-50 dark:hover:bg-gray-800/50" @click="showRunEvals = false">{{ $t('common.cancel') }}</button>
                    <UButton color="blue" size="sm" :disabled="runEvalsCount === 0" :loading="starting === 'suites'" @click="runEvalsFromModal">
                        {{ $t('evals.panel.runCount', { n: runEvalsCount }, runEvalsCount) }}
                    </UButton>
                </div>
            </div>
        </UModal>

        <!-- Self Learning (per-agent automation policy) -->
        <UModal v-model="showSelfLearning" :ui="{ width: 'sm:max-w-lg' }">
            <div class="p-5">
                <div class="flex items-center gap-2 mb-1">
                    <UIcon name="i-heroicons-sparkles" class="w-4 h-4 text-blue-500" />
                    <div class="text-sm font-semibold text-gray-900 dark:text-white">{{ $t('agentsPage.selfLearning') }}</div>
                </div>
                <AgentAutomationSettings v-if="showSelfLearning && agentId" :agent-id="agentId" @saved="onSelfLearningSaved" />
                <div class="flex justify-end mt-4">
                    <button class="px-3 py-1.5 text-xs border border-gray-300 dark:border-gray-700 text-gray-700 dark:text-gray-300 rounded-lg hover:bg-gray-50 dark:hover:bg-gray-800/50" @click="showSelfLearning = false">{{ $t('common.close') }}</button>
                </div>
            </div>
        </UModal>
    </div>
</template>

<script setup lang="ts">
import AddTestCaseModal from '~/components/monitoring/AddTestCaseModal.vue'
import AgentAutomationSettings from '~/components/AgentAutomationSettings.vue'
import type { Ref } from 'vue'
import EvalRunDetail from '~/components/EvalRunDetail.vue'

const { t } = useI18n()
const toast = useToast()
const { getErrorMessage } = useErrorMessage()
const { toastSkipped, triggerLabel } = useEvalRunStart()

const props = defineProps<{ agentId?: string; folderId?: string; folderName?: string; folderCanQuery?: boolean; folderSuites?: {id:string,name:string,owned?:boolean}[]; initialSuiteId?: string; global?: boolean }>()
const emit = defineEmits<{createSuite:[]}>()
const agentId = computed(() => props.agentId || '')
// Global mode shows org-wide evals (cases not scoped to any data source/agent),
// which apply to ALL agents. Admin-gated via the `manage_evals` org permission.
const isGlobal = computed(() => !!props.global)

interface TestCaseRow {
    id: string
    name?: string
    suite_id: string
    suite_name: string
    prompt_json?: { content?: string }
    expectations_json?: { rules?: any[] }
    data_source_ids_json?: string[]
    status?: string
    auto_generated?: boolean
}
interface RunItem {
    id: string
    title?: string
    started_at?: string
    finished_at?: string
    trigger_reason?: string
    status?: string
}

// The run whose detail is open. Shared with the host, which keeps it in the
// page's address and opens runs started from the tree here.
const openRunId = defineModel<string>('runId', { default: '' })

// Test cases are the panel's main view; runs are opened from it.
const activeTab = ref<'tests' | 'runs' | 'automation'>('tests')
const loadingCases = ref(false)
const loadFailed = ref('')
const loadingRuns = ref(false)
const allCases = ref<TestCaseRow[]>([])
const allRuns = ref<RunItem[]>([])
// The server refused the listing: say so instead of showing an empty table.
const forbidden = ref(false)
const runResults = computed<Record<string, { total: number; passed: number; failed: number; error: number; stopped: number; unchecked: boolean }>>(() => {
    // Per-case statuses come embedded in the listing (case_results).
    const noChecks = new Set(allCases.value.filter(c => !hasChecks(c)).map(c => c.id))
    return Object.fromEntries(allRuns.value.map((r) => {
        const rows: any[] = (r as any).case_results || []
        const count = (status: string) => rows.filter(it => it.status === status).length
        return [r.id, {
            total: rows.length, passed: count('pass'), failed: count('fail'), error: count('error'), stopped: count('stopped'),
            unchecked: rows.length > 0 && rows.every(it => noChecks.has(String(it.case_id))),
        }]
    }))
})
const suitesById = ref<Record<string, string>>({})
// The subset of suitesById homed on this scope — the only valid default
// destination when authoring a new case here.
const ownSuiteIds = ref<Set<string>>(new Set())
const searchTerm = ref('')
const selectedIds = ref<Set<string>>(new Set())
const casesPage = ref(1)
const starting = ref('')
const casesLimit = 20
const showAddCase = ref(false)
const selectedSuiteId = ref('')
const selectedCaseId = ref('')

// The agent narrowing now happens in SQL (see agent_scope_clause) — both lists
// arrive already scoped, so all that is left here is the free-text search.
//
// It used to be done here, over a page of ORG-WIDE rows: the newest 100 runs in
// the organization, kept if they touched one of the newest 500 cases. Three
// things fell out of that and all three go away with the fetch being scoped:
// an agent whose runs sat past the org's 100 newest showed "no runs"; deleting
// a test case erased every past run of it from the agent's history, because
// runs were found only *via* the case list; and typing in the Tests search box
// emptied the Runs tab, since the search fed the same case set.
const scopedCases = computed(() => {
    if (!props.folderId && !isGlobal.value && !agentId.value) return []
    return props.initialSuiteId ? allCases.value.filter(c => c.suite_id === props.initialSuiteId) : allCases.value
})
const agentCases = computed(() => {
    const term = searchTerm.value.trim().toLowerCase()
    if (!term) return scopedCases.value
    return scopedCases.value.filter(c => `${c.name || ''}\n${c.prompt_json?.content || ''}`.toLowerCase().includes(term))
})
// A name someone chose. Tests saved without one are named after their prompt.
function ownName(c: TestCaseRow) {
    const name = (c.name || '').trim()
    return name && !(c.prompt_json?.content || '').trim().startsWith(name) ? name : ''
}
const hasChecks = (c: TestCaseRow) => !!c.expectations_json?.rules?.length

const agentRuns = computed(() => {
    if (!props.folderId && !isGlobal.value && !agentId.value) return []
    return allRuns.value
})

const pagedCases = computed(() => {
    const start = (casesPage.value - 1) * casesLimit
    return agentCases.value.slice(start, start + casesLimit)
})
const casesHasNext = computed(() => agentCases.value.length > casesPage.value * casesLimit)
const allVisibleSelected = computed(() => pagedCases.value.length > 0 && pagedCases.value.every(c => selectedIds.value.has(c.id)))

const lastRunStatus = computed(() => {
    const runs = agentRuns.value
    if (!runs.length) return null
    const latest = runs[0]
    return derivedRunStatus(latest)
})

watch(searchTerm, () => { casesPage.value = 1 })

function tabClass(tab: string) {
    const isActive = activeTab.value === tab
    return [
        'h-7 px-3 rounded-md text-xs font-medium transition-colors',
        isActive ? 'bg-gray-100 dark:bg-gray-800 text-gray-900 dark:text-white' : 'text-gray-500 dark:text-gray-400 hover:bg-gray-50 dark:hover:bg-gray-800/50',
    ]
}

function statusClass(status?: string) {
    if (status === 'success') return 'bg-green-100 text-green-800 dark:bg-green-500/10 dark:text-green-400'
    if (status === 'fail' || status === 'error') return 'bg-red-100 text-red-800 dark:bg-red-500/10 dark:text-red-400'
    return 'bg-gray-100 text-gray-800 dark:bg-gray-800 dark:text-gray-300'
}

function localizedStatus(status?: string) {
    if (!status) return ''
    const map: Record<string, string> = {
        success: 'evals.run.statusSuccess',
        fail: 'evals.run.statusFailed',
        error: 'evals.run.statusError',
        in_progress: 'evals.run.statusInProgress',
        pass: 'evals.run.rulePass',
        stopped: 'evals.run.statusStopped',
        no_checks: 'evals.run.noChecks',
    }
    const k = map[status]
    return k ? t(k) : status
}

function derivedRunStatus(r: RunItem) {
    // A user-initiated stop is not a failure — don't relabel it from the
    // (partial) per-case tallies.
    if (r.status === 'stopped') return 'stopped'
    const c = runResults.value[r.id] || { total: 0, passed: 0, failed: 0, error: 0 }
    if (r.status === 'in_progress') return 'in_progress'
    if (c.total > 0 && c.passed === c.total) return c.unchecked ? 'no_checks' : 'success'
    // Same reading as the run page: cases that gave no verdict are an error,
    // not a quality failure.
    if (c.error > 0) return 'error'
    if (c.total > 0 && c.passed < c.total) return 'fail'
    return r.status || 'in_progress'
}

function runStatusClass(r: RunItem) {
    const s = derivedRunStatus(r)
    if (s === 'success') return 'bg-green-100 text-green-800 dark:bg-green-500/10 dark:text-green-400'
    if (s === 'fail' || s === 'error') return 'bg-red-100 text-red-800 dark:bg-red-500/10 dark:text-red-400'
    return 'bg-gray-100 text-gray-800 dark:bg-gray-800 dark:text-gray-300'
}

function resultSummary(r: RunItem) {
    const c = runResults.value[r.id] || { total: 0, passed: 0, failed: 0, error: 0, stopped: 0 }
    return [
        `${c.passed}/${c.total}`,
        c.error ? t('evals.run.error', { n: c.error }) : '',
        c.stopped ? t('evals.run.stoppedCount', { n: c.stopped }) : '',
    ].filter(Boolean).join(' · ')
}

function resultBadgeClass(r: RunItem) {
    const s = derivedRunStatus(r)
    if (s === 'success') return 'inline-flex px-2 py-0.5 rounded-full bg-green-100 text-green-800 dark:bg-green-500/10 dark:text-green-400'
    if (s === 'fail' || s === 'error') return 'inline-flex px-2 py-0.5 rounded-full bg-red-100 text-red-800 dark:bg-red-500/10 dark:text-red-400'
    return 'inline-flex px-2 py-0.5 rounded-full bg-gray-100 text-gray-800 dark:bg-gray-800 dark:text-gray-300'
}

const _df = useFormatDate()
function formatDate(iso?: string | null) {
    if (!iso) return '—'
    try { return _df.formatDateTime(iso) } catch { return '—' }
}

const { elapsed } = useFormatDuration()
function formatDuration(start?: string | null, end?: string | null) {
    return elapsed(start, end) || '—'
}

const CATEGORY_LABELS = computed<Record<string, string>>(() => ({
    'tool:create_data': t('evals.category.createData'),
    'tool:clarify': t('evals.category.clarify'),
    'tool:describe_table': t('evals.category.describeTable'),
    'metadata': t('evals.category.metadata'),
    'completion': t('evals.category.completion'),
    'judge': t('evals.category.judge'),
}))

function categoryKeysForCase(c: TestCaseRow): string[] {
    const rules = (c as any)?.expectations_json?.rules || []
    if (!Array.isArray(rules) || !rules.length) return []
    const seen = new Set<string>()
    for (const r of rules) {
        if (r?.type === 'field' && r?.target?.category) seen.add(String(r.target.category))
        else if (r?.type === 'tool.calls' && r?.tool) seen.add(`tool:${r.tool}`)
        // Modern flat rule types carry no target.category — without this
        // they rendered no badge at all in the Rules column.
        else if (r?.type === 'judge' || r?.type === 'ordering' || r?.type === 'phase') seen.add(String(r.type))
    }
    return Array.from(seen)
}

function categoriesForCase(c: TestCaseRow) {
    return categoryKeysForCase(c).map(key => ({
        key,
        label: CATEGORY_LABELS.value[key] || key,
    }))
}

function badgeClassesFor(catKey: string) {
    const map: Record<string, string> = {
        'tool:create_data': 'bg-blue-50 text-blue-700 border-blue-100 dark:bg-blue-500/10 dark:text-blue-400 dark:border-blue-500/30',
        'tool:clarify': 'bg-amber-50 text-amber-700 border-amber-100 dark:bg-amber-500/10 dark:text-amber-400 dark:border-amber-500/30',
        'tool:describe_table': 'bg-teal-50 text-teal-700 border-teal-100 dark:bg-teal-500/10 dark:text-teal-400 dark:border-teal-500/30',
        'metadata': 'bg-slate-50 text-slate-700 border-slate-100 dark:bg-slate-500/10 dark:text-slate-400 dark:border-slate-500/30',
        'completion': 'bg-purple-50 text-purple-700 border-purple-100 dark:bg-purple-500/10 dark:text-purple-400 dark:border-purple-500/30',
        'judge': 'bg-gray-100 text-gray-700 border-gray-200 dark:bg-gray-800 dark:text-gray-300 dark:border-gray-700',
    }
    return map[catKey] || 'bg-zinc-50 text-zinc-700 border-zinc-100 dark:bg-zinc-500/10 dark:text-zinc-400 dark:border-zinc-500/30'
}

function toggleOne(id: string) {
    const s = new Set(selectedIds.value)
    s.has(id) ? s.delete(id) : s.add(id)
    selectedIds.value = s
}

function toggleAllVisible() {
    const s = new Set(selectedIds.value)
    const allSel = pagedCases.value.every(c => s.has(c.id))
    for (const c of pagedCases.value) allSel ? s.delete(c.id) : s.add(c.id)
    selectedIds.value = s
}

function editCase(c: TestCaseRow) {
    selectedSuiteId.value = c.suite_id
    selectedCaseId.value = c.id
    showAddCase.value = true
}

function addNewTest() {
    // The default destination must be one of THIS scope's shelves. This used to
    // take the first key of the org-wide name map, so "Add new test" on an agent
    // silently preselected whichever suite happened to sort first in the org —
    // usually another agent's. Empty is the honest answer when it has none; the
    // editor's picker then requires a choice (or "Create New Suite…").
    if (props.folderId && !ownSuiteIds.value.size) { emit('createSuite'); return }
    selectedSuiteId.value = (props.initialSuiteId && ownSuiteIds.value.has(props.initialSuiteId) ? props.initialSuiteId : [...ownSuiteIds.value][0]) || ''
    selectedCaseId.value = ''
    showAddCase.value = true
}

// Nested run detail — runs open in place inside the explorer instead of
// navigating away to /evals/runs/{id}.
// A run launched from outside the panel (the tree's "run suite") opens straight
// into its detail. Immediate, since the panel is mounted by the same click.
watch(openRunId, (id) => { if (id) activeTab.value = 'runs' }, { immediate: true })
// An address can name a run of another agent. Show that one on its own page,
// not under this agent's name.
function leaveForeignRun(targets: string[][]) {
    if (props.folderId || !targets.length) return
    const foreign = (ids: string[]) => ids.length > 0 && !(agentId.value && ids.includes(agentId.value))
    if (targets.every(foreign)) navigateTo(`/evals/runs/${openRunId.value}`, { replace: true })
}
// A run's case result links back to the test case that produced it: leave the
// run, land on the Tests tab with that case on screen and highlighted, and open
// its editor when the viewer may edit it.
const highlightCaseId = ref('')
async function openCaseFromRun(caseId: string) {
    openRunId.value = ''
    activeTab.value = 'tests'
    searchTerm.value = ''
    await loadCases()
    const idx = agentCases.value.findIndex(c => c.id === caseId)
    if (idx < 0) {
        toast.add({ title: t('evals.tests.caseNotFound'), color: 'amber' })
        return
    }
    casesPage.value = Math.floor(idx / casesLimit) + 1
    highlightCaseId.value = caseId
    await nextTick()
    document.querySelector(`tr[data-case-id="${CSS.escape(caseId)}"]`)?.scrollIntoView({ block: 'center', behavior: 'smooth' })
    const c = agentCases.value[idx]
    if (canEditCase(c)) editCase(c)
}

function closeRunDetail() {
    openRunId.value = ''
    // Statuses moved while the detail was open — refresh the table.
    loadRuns()
}

// One start at a time: a second click while the request is out is the same run.
async function startRun(key: string, case_ids: string[]) {
    if (starting.value || !case_ids.length) return
    starting.value = key
    try {
        const res: any = await useMyFetch('/api/tests/runs', { method: 'POST', body: {
            case_ids, folder_id: props.folderId, trigger_reason: 'manual', skip_unrunnable: case_ids.length > 1,
        } })
        if (res?.error?.value) throw res.error.value
        toastSkipped(res.data.value)
        showRunEvals.value = false
        activeTab.value = 'runs'
        openRunId.value = String(res.data.value.id)
    } catch (e) {
        toast.add({ title: t('evals.run.startFailed'), description: getErrorMessage(e), color: 'red' })
    } finally {
        starting.value = ''
    }
}
const runCase = (c: TestCaseRow) => startRun(c.id, [c.id])
// Only what the table shows: a row the search hides stays selected, not run.
const selectedRunnable = computed(() => agentCases.value.filter(c => selectedIds.value.has(c.id) && canRunCase(c)))
const runSelected = () => startRun('selected', selectedRunnable.value.map(c => c.id))

// The explorer's tree draws its own copy of these cases: each tells the other
// what it changed. Absent where the panel is shown without a tree.
const syncTreeStatus = inject<((caseId: string, status: string) => void) | null>('evalCaseStatusChanged', null)
const tree = inject<{ changed: () => void, revision: Ref<number> } | null>('evalTree', null)
watch(() => tree?.revision.value, () => { loadSuites().then(() => loadCases(true)) })
function onCasePromoted(c: { id: string; status: string }) {
    allCases.value = allCases.value.map(x => x.id === c.id ? { ...x, status: c.status } : x)
    syncTreeStatus?.(c.id, c.status)
}

const promoting = ref(false)
const selectedDrafts = computed(() => allCases.value.filter(c => selectedIds.value.has(c.id) && c.status === 'draft' && canEditCase(c)))
// One request per case: there is no bulk route. A refused case doesn't stop the
// rest, and what failed stays selected as a draft.
async function promoteCases(cases: TestCaseRow[]) {
    if (promoting.value) return
    promoting.value = true
    let done = 0
    const total = cases.length
    let refusal: any = null
    try {
        for (const { id } of [...cases]) {
            try {
                const res: any = await useMyFetch(`/api/tests/cases/${id}/status`, { method: 'PATCH', body: { status: 'active' } })
                if (res?.error?.value) throw res.error.value
                onCasePromoted({ id, status: res?.data?.value?.status || 'active' })
                done++
            } catch (e) {
                refusal = e
            }
        }
    } finally {
        promoting.value = false
    }
    if (done === total) toast.add({ title: total === 1 ? t('evals.tests.toastPromoted') : t('evals.tests.toastPromotedMany', { n: total }), color: 'green' })
    else toast.add({ title: done ? t('evals.tests.toastPromotePartial', { done, total }) : t('evals.tests.toastPromoteFailed'), description: getErrorMessage(refusal), color: 'red' })
}

async function deleteCase(c: TestCaseRow) {
    if (!confirm(t('evals.tests.deleteConfirm'))) return
    try {
        const res: any = await useMyFetch(`/api/tests/cases/${c.id}`, { method: 'DELETE' })
        if (res?.error?.value) throw res.error.value
        allCases.value = allCases.value.filter(x => x.id !== c.id)
        const s = new Set(selectedIds.value); s.delete(c.id); selectedIds.value = s
        toast.add({ title: t('evals.tests.toastDeleted'), color: 'green' })
        tree?.changed()
    } catch (e) {
        toast.add({ title: t('evals.tests.toastDeleteFailed'), description: getErrorMessage(e), color: 'red' })
    }
}

// Reloaded rather than patched in, so a saved test sits where the next visit
// will show it.
function onCaseSaved() {
    selectedCaseId.value = ''
    loadCases(true)
    tree?.changed()
}
function onCaseCreated() {
    onCaseSaved()
    toast.add({ title: t('evals.tests.toastCreated'), color: 'green' })
}

// Deliberately org-wide: this is the id→name map for the Suite column, and a
// case shown here can legitimately live on an org-wide shelf. It is NOT a list
// of places to file into — see addNewTest.
async function loadSuites() {
    if (props.folderId) {
        const suites = props.folderSuites || []
        suitesById.value = Object.fromEntries(suites.map(s => [s.id,s.name]))
        ownSuiteIds.value = new Set(suites.filter(s => s.owned).map(s => s.id))
        return
    }
    try {
        const res = await useMyFetch<any[]>('/api/tests/suites?limit=100')
        const list = (res.data.value || []) as any[]
        suitesById.value = Object.fromEntries(list.map((s: any) => [s.id, s.name]))
        ownSuiteIds.value = new Set(list
            .filter((s: any) => isGlobal.value ? !s.data_source_id : String(s.data_source_id || '') === agentId.value)
            .map((s: any) => String(s.id)))
    } catch {}
}

// Both listings take the agent narrowing as a query param, so `limit` bounds
// this agent's history instead of the organization's.
const scopeQuery = computed(() =>
    props.folderId ? `folder_id=${encodeURIComponent(props.folderId)}` : isGlobal.value ? 'scope=global' : `data_source_id=${encodeURIComponent(agentId.value)}`)

async function loadScopedCases() {
    const res = await useMyFetch<any[]>(`/api/tests/cases?limit=500&${scopeQuery.value}`)
    forbidden.value = (res.error.value as any)?.statusCode === 403
    if (res.error.value && !forbidden.value) throw res.error.value
    return res.data.value || []
}

async function loadCases(quiet = false) {
    loadingCases.value = !quiet
    loadFailed.value = ''
    try {
        const items = props.folderId
            ? (await Promise.all((props.folderSuites || []).map(async suite => {
                const res = await useMyFetch<any[]>(`/folders/${props.folderId}/knowledge/evals/${suite.id}/cases`)
                if (res.error.value) throw res.error.value
                return (res.data.value || []).map(c => ({...c, suite_id:suite.id}))
            }))).flat()
            : await loadScopedCases()
        allCases.value = items.map((c: any) => ({
            id: c.id,
            name: c.name,
            suite_id: c.suite_id,
            suite_name: suitesById.value[c.suite_id] || '—',
            prompt_json: c.prompt_json,
            expectations_json: c.expectations_json,
            data_source_ids_json: c.data_source_ids_json || [],
            status: c.status,
            auto_generated: !!c.auto_generated,
        }))
    } catch (e) {
        allCases.value = []
        loadFailed.value = getErrorMessage(e)
    } finally {
        loadingCases.value = false
    }
}

async function loadRuns(quiet = false) {
    loadingRuns.value = !quiet
    try {
        const res = await useMyFetch<any[]>(`/api/tests/runs?limit=100&${scopeQuery.value}`)
        if (res.data.value) allRuns.value = res.data.value as any[]
    } finally {
        loadingRuns.value = false
    }
}
// Runs finish while the list is on screen, including the one just left.
const runsTimer = setInterval(() => {
    if (!openRunId.value && allRuns.value.some(r => r.status === 'in_progress')) loadRuns(true)
}, 4000)
onBeforeUnmount(() => clearInterval(runsTimer))

watch([agentId, () => props.folderSuites], () => {
    if (props.folderId || isGlobal.value || agentId.value) { loadSuites().then(loadCases); loadRuns() }
}, { immediate: true })

// ===== Reliability automation =====

const canManage = computed(() =>
    isGlobal.value
        ? useCan('manage_evals')
        : (agentId.value ? useCan('manage', { type: 'data_source', id: agentId.value }) : false),
)

// Client-side mirror of the server rule: authority over EVERY agent a case
// targets, org-level for an agent-less one. useCanAll encodes exactly that,
// empty-list branch included, so this cannot drift from
// `_require_case_authority`.
//
// Seeing and editing are the same bar now, so a listed case is normally
// editable and these guards rarely fire. They stay as defence in depth — if a
// listing ever returns more than it should, the row's actions stay off rather
// than 403ing on click.
function canEditCase(c: TestCaseRow) {
    if (props.folderId) return ownSuiteIds.value.has(c.suite_id)
    return useCanAll('manage_evals', 'data_source', c.data_source_ids_json || [])
}

// Running one: the same authority, and something that can run. A folder runs
// its active tests; an agent's draft can be tried before it is promoted.
function canRunCase(c: TestCaseRow) {
    if (props.folderId) return !!props.folderCanQuery && c.status === 'active'
    return c.status !== 'archived' && canEditCase(c)
}

const autoEnabled = ref<boolean | null>(null)
const reliabilityStatus = ref('training')
const publishStatus = ref('published')
const showSelfLearning = ref(false)
function onSelfLearningSaved() { toast.add({ title: t('agentsPage.toastSelfLearningSaved'), color: 'green' }) }

// --- Run-evals modal: pick a suite, run its cases as one test run ---
const showRunEvals = ref(false)
const runEvalsSuiteIds = ref<string[]>([])
// This agent's runnable cases grouped by suite → id list + resolved suite name.
// Built from allCases, not agentCases: the Tests-tab search box must not narrow
// what "Run evals" runs. Only active cases are runnable, matching run_suite /
// _get_cases(status='active'); drafts and archived cases are counted in
// `skipped` so the modal can say what was left out.
const suiteGroups = computed(() => {
    const m = new Map<string, { name: string; ids: string[]; skipped: number }>()
    for (const c of allCases.value) {
        const g = m.get(c.suite_id) || { name: suitesById.value[c.suite_id] || c.suite_name || '—', ids: [], skipped: 0 }
        if (c.status === 'active' && canRunCase(c)) g.ids.push(c.id)
        else g.skipped++
        m.set(c.suite_id, g)
    }
    // A suite with only drafts/archived cases has nothing to run — don't offer it.
    for (const [sid, g] of m) if (!g.ids.length) m.delete(sid)
    return m
})
const runEvalsSuiteOptions = computed(() =>
    [...suiteGroups.value.entries()].map(([sid, g]) => ({ value: sid, label: `${g.name} (${g.ids.length})` })))
const runEvalsAllSelected = computed(() => suiteGroups.value.size > 0 && runEvalsSuiteIds.value.length === suiteGroups.value.size)
const runEvalsCount = computed(() =>
    runEvalsSuiteIds.value.reduce((n, sid) => n + (suiteGroups.value.get(sid)?.ids.length || 0), 0))
const runEvalsSkipped = computed(() =>
    runEvalsSuiteIds.value.reduce((n, sid) => n + (suiteGroups.value.get(sid)?.skipped || 0), 0))
function openRunEvalsModal() {
    // Default: all suites selected.
    runEvalsSuiteIds.value = [...suiteGroups.value.keys()]
    showRunEvals.value = true
}
const runEvalsFromModal = () =>
    startRun('suites', [...new Set(runEvalsSuiteIds.value.flatMap(sid => suiteGroups.value.get(sid)?.ids || []))])

const autoRuns = ref<any[]>([])
const loadingAutoRuns = ref(false)

const reliabilityLabel = computed(() => {
    if (publishStatus.value === 'disabled') return t('agentsPage.disabledBadge')
    if (reliabilityStatus.value === 'development') return t('evals.panel.development')
    if (reliabilityStatus.value === 'training') return t('evals.panel.training')
    return t('evals.panel.healthy')
})
const reliabilityBadgeClass = computed(() => {
    if (publishStatus.value === 'disabled') return 'bg-red-100 text-red-800 dark:bg-red-500/10 dark:text-red-400'
    if (reliabilityStatus.value === 'development') return 'bg-amber-100 text-amber-800 dark:bg-amber-500/10 dark:text-amber-400'
    if (reliabilityStatus.value === 'training') return 'bg-blue-100 text-blue-800 dark:bg-blue-500/10 dark:text-blue-400'
    return 'bg-green-100 text-green-800 dark:bg-green-500/10 dark:text-green-400'
})
const reliabilityIcon = computed(() => {
    if (publishStatus.value === 'disabled') return 'i-heroicons-no-symbol'
    if (reliabilityStatus.value === 'development') return 'i-heroicons-wrench-screwdriver'
    if (reliabilityStatus.value === 'training') return 'i-heroicons-academic-cap'
    return 'i-heroicons-check-circle'
})

function autoStatusClass(s?: string) {
    if (s === 'passed') return 'bg-green-100 text-green-800 dark:bg-green-500/10 dark:text-green-400'
    if (s === 'passed_pending') return 'bg-blue-100 text-blue-800 dark:bg-blue-500/10 dark:text-blue-400'
    if (s === 'gave_up' || s === 'error') return 'bg-red-100 text-red-800 dark:bg-red-500/10 dark:text-red-400'
    if (s === 'running') return 'bg-gray-100 text-gray-700 dark:bg-gray-800 dark:text-gray-300'
    return 'bg-gray-100 text-gray-600 dark:bg-gray-800 dark:text-gray-400'
}
function autoStatusLabel(s?: string) {
    return ({
        passed: t('agentsPage.evalStatusPassed'), passed_pending: t('evals.panel.awaitingApproval'), gave_up: t('evals.panel.gaveUp'),
        no_evals: t('evals.panel.noEvals'), skipped: t('evals.run.ruleSkipped'), running: t('agentsPage.runningLabel'), error: t('evals.run.statusError'),
    } as Record<string, string>)[s || ''] || s || '—'
}
function autoDetailText(r: any) {
    const d = r?.detail || {}
    return d.reason || d.outcome_action || d.hint || ''
}

// Map each eval (test) run id -> the automation loop it belonged to, so the
// merged Runs tab can badge a run with the loop's outcome (e.g. "Gave up → Dev").
const runOutcomeMap = computed<Record<string, any>>(() => {
    const m: Record<string, any> = {}
    for (const ar of autoRuns.value) {
        for (const tid of (ar.test_run_ids || [])) m[String(tid)] = ar
    }
    return m
})
function runOutcome(runId: string) {
    const ar = runOutcomeMap.value[String(runId)]
    if (!ar) return null
    const action = ar.detail?.outcome_action
    const extra = ['development', 'training'].includes(action) ? ` → ${t(`evals.panel.${action}`)}` : ''
    return {
        label: autoStatusLabel(ar.status) + extra,
        cls: autoStatusClass(ar.status),
        title: autoDetailText(ar) || t('evals.panel.automationRun'),
    }
}

async function loadAutomation() {
    const id = agentId.value
    if (!id) return
    try {
        const res = await useMyFetch<any>(`/data_sources/${id}/automation`, { method: 'GET' })
        const data: any = res.data.value
        if (!data) return
        reliabilityStatus.value = data.reliability_status || 'training'
        publishStatus.value = data.publish_status || 'published'
        autoEnabled.value = !!(data.effective?.mode && data.effective.mode !== 'off')
    } catch (e) { /* noop */ }
}

async function loadAutoRuns() {
    const id = agentId.value
    if (!id) return
    loadingAutoRuns.value = true
    try {
        const res = await useMyFetch<any[]>(`/data_sources/${id}/automation/runs?limit=20`, { method: 'GET' })
        autoRuns.value = (res.data.value as any[]) || []
    } catch (e) { autoRuns.value = [] }
    finally { loadingAutoRuns.value = false }
}

watch(agentId, (id) => {
    if (id) { loadAutomation(); loadAutoRuns() }
}, { immediate: true })
</script>
