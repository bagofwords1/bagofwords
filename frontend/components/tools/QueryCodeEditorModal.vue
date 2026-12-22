<template>
  <UModal v-model="open" :ui="{ width: 'sm:max-w-6xl', height: 'sm:h-[90vh]' }" :prevent-close="false">
    <div class="h-full flex flex-col" @click.stop>
      <div class="px-4 py-3 flex items-center justify-between flex-shrink-0">
        <div class="text-sm font-medium text-gray-800 dark:text-gray-200">Edit query — {{ title }}</div>
        <div v-if="currentStepId" class="ms-4 text-2xs text-gray-500 dark:text-gray-400">Query ID: {{ queryId }}</div>
        <button class="px-3 py-1.5 text-xs rounded border border-gray-300 dark:border-gray-600 text-gray-700 dark:text-gray-300 hover:bg-gray-50 dark:hover:bg-gray-800" @click.stop="open = false">Close</button>
      </div>
      <div class="flex-1 flex flex-col overflow-hidden min-h-0">
        <!-- Top tabs -->
        <nav class="px-4 flex items-center space-x-4 border-b flex-shrink-0">
          <button
            v-if="canViewCode"
            class="py-2 text-xs transition-colors border-b-2 -mb-px"
            :class="activeTab === 'code' ? 'text-blue-600 border-blue-600 font-medium' : 'text-gray-500 dark:text-gray-400 border-transparent hover:text-gray-700 dark:hover:text-gray-300'"
            @click="activeTab = 'code'"
          >Query</button>
          <button
            v-if="!previewOnly"
            class="py-2 text-xs transition-colors border-b-2 -mb-px"
            :class="activeTab === 'visuals' ? 'text-blue-600 border-blue-600 font-medium' : 'text-gray-500 dark:text-gray-400 border-transparent hover:text-gray-700 dark:hover:text-gray-300'"
            @click="activeTab = 'visuals'"
          >Visuals</button>

          <!-- Params live in a persistent sidebar next to the code (they ARE
               part of the query — declarations + code must stay consistent);
               this button only shows/hides the sidebar. -->
          <button
            v-if="canRunCustomCode && activeTab === 'code'"
            class="ms-auto my-1.5 px-2.5 py-1 text-2xs rounded border transition-colors"
            data-testid="params-tab"
            :class="paramsSidebarOpen ? 'bg-blue-600 text-white border-blue-600' : 'text-gray-600 dark:text-gray-300 border-gray-200 dark:border-gray-700 hover:bg-gray-50 dark:hover:bg-gray-800'"
            @click="paramsSidebarOpen = !paramsSidebarOpen"
          >Params<span v-if="paramSpecs.length" class="ms-1">({{ paramSpecs.length }})</span></button>
        </nav>

        <!-- Content -->
        <section class="flex-1 flex flex-col overflow-hidden min-h-0">
          <div v-if="canViewCode && activeTab === 'code'" class="h-full flex overflow-hidden">
           <div class="flex-1 min-w-0 h-full flex flex-col">
            <!-- Editor section - exactly half height, fixed and non-scrollable -->
            <div class="h-1/2 p-4 flex flex-col border-b">
              <ClientOnly>
                <div class="flex-1 min-h-0">
                  <MonacoEditor
                    v-model="editorCode"
                    lang="python"
                    :options="{ theme: 'vs', automaticLayout: false, minimap: { enabled: false }, wordWrap: 'on', readOnly: !canRunCustomCode }"
                    style="height: 100%"
                  />
                </div>
              </ClientOnly>
              <div v-if="errorMsg" class="mt-2 text-xs text-red-600">{{ errorMsg }}</div>
              <div v-if="canRunCustomCode" class="mt-3 flex items-center justify-end gap-2">
                <!-- Run-only: the code can be tried but not saved. -->
                <div v-if="previewOnly" class="me-auto flex items-center gap-1.5 text-xs text-ink-muted" data-testid="query-editor-preview-only">
                  <UIcon name="i-heroicons-information-circle" class="w-3.5 h-3.5 shrink-0" />
                  {{ t('queryRun.previewOnlyNotice') }}
                </div>
                <!-- In the button row: directly under the editor, Monaco's
                     layers paint over a line of text. -->
                <div v-if="run.stopped.value && !running && !errorMsg" class="me-auto flex items-center gap-1.5 text-xs text-ink-muted" data-testid="query-editor-stopped">
                  <UIcon name="i-heroicons-stop-circle" class="w-3.5 h-3.5" />
                  {{ t('queryRun.stopped') }}
                </div>
                <!-- A run (or a save, which runs the code) can wait minutes
                     on the source: Stop cancels it there. -->
                <UButton
                  v-if="run.active.value"
                  size="xs"
                  color="red"
                  variant="soft"
                  icon="i-heroicons-stop"
                  :loading="run.stopping.value"
                  :title="t('queryRun.stopTitle')"
                  data-testid="query-editor-stop"
                  @click="run.stop()"
                >
                  {{ run.stopping.value ? t('queryRun.stopping') : t('queryRun.stop') }}
                </UButton>
                <button v-if="!previewOnly" class="px-3 py-1.5 text-xs rounded bg-gray-800 text-white hover:bg-gray-700" :disabled="running" data-testid="query-editor-save" @click="runNewStep">
                  <span v-if="running && runMode === 'save'">{{ t('queryRun.saving') }}</span>
                  <span v-else>{{ t('queryRun.save') }}</span>
                </button>
                <button class="px-3 py-1.5 text-xs rounded border border-gray-300 dark:border-gray-600 text-gray-700 dark:text-gray-300 hover:bg-gray-50 dark:hover:bg-gray-800 flex items-center" :disabled="running" data-testid="query-editor-run" @click="previewRun">
                  <span v-if="running && runMode === 'preview'">{{ t('queryRun.running') }}</span>
                  <span v-else class="flex items-center">
                    <Icon name="heroicons-play" class="w-3 h-3 me-1.5" />
                    {{ t('queryRun.run') }}</span>
                </button>
              </div>
            </div>
            <!-- Results section - exactly half height, scrollable -->
            <div class="h-1/2 p-4 flex flex-col min-h-0">
              <div class="text-xs text-gray-600 dark:text-gray-400 mb-2 flex-shrink-0" v-if="preview?.info">Rows: {{ preview.info.total_rows?.toLocaleString?.() || preview.info.total_rows }}</div>
              <!-- The saved queries this code read (load_entity), as the last Run/Save resolved them -->
              <SavedQueryLine v-if="savedQueries.length" :items="savedQueries" variant="panel" testid="query-editor-saved-query"
                              class="mb-2 flex-shrink-0 text-2xs" />
              <div class="flex-1 overflow-auto min-h-0">
                <div v-if="preview && preview.columns && preview.rows" class="border rounded">
                  <table class="min-w-full text-xs">
                    <thead class="bg-gray-50 dark:bg-gray-900 sticky top-0">
                      <tr>
                        <th v-for="col in preview.columns" :key="col.field" class="px-2 py-1 text-start font-medium text-gray-600 dark:text-gray-400">{{ col.headerName || col.field }}</th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr v-for="(row, rIdx) in preview.rows" :key="rIdx" class="border-t">
                        <td v-for="col in preview.columns" :key="col.field" class="px-2 py-1 text-gray-800 dark:text-gray-200">
                          {{ row[col.field] }}
                        </td>
                      </tr>
                    </tbody>
                  </table>
                </div>
                <div v-else class="text-xs" :class="errorMsg ? 'text-red-600' : 'text-ink-muted'">{{ errorMsg || t('queryRun.noPreview') }}</div>
              </div>
              <!-- A strict-equality param that resolved to NULL explains a
                   0-row result better than the empty table does. -->
              <div v-if="zeroRowsHint" class="mt-2 text-2xs text-amber-700 bg-amber-50 dark:bg-amber-900/30 dark:text-amber-200 border border-amber-200 dark:border-amber-700 rounded px-2 py-1" data-testid="zero-rows-hint">{{ zeroRowsHint }}</div>
            </div>
           </div>

           <!-- Params sidebar: declarations + test values live NEXT TO the
                code (they are one consistency unit — Save validates that the
                code reads every declared param). -->
           <QueryParamsPanel
             v-if="paramsSidebarOpen"
             class="w-[330px] flex-shrink-0 border-s"
             :specs="paramSpecs"
             :test-values="paramTestValues"
             :code="editorCode"
             :applied-params="appliedParams"
             :option-queries="optionQueries"
             :running="running"
             :run-mode="runMode"
             :error-msg="errorMsg"
             :show-save="!previewOnly"
             @run="previewRun"
             @save="runNewStep"
           />
          </div>

          <div v-else class="flex-1 overflow-auto">
            <div v-if="visualizations.length > 0" class="h-full">
              <!-- Visualization Cards -->
              <div class="space-y-4 p-4">
                <div v-for="viz in visualizations" :key="viz.id" class="border border-gray-200 dark:border-gray-700 rounded-lg bg-white dark:bg-gray-900 overflow-hidden">
                  <!-- Header -->
                  <div class="px-3 py-2 border-b border-gray-100 dark:border-gray-800 bg-gray-50 dark:bg-gray-900">
                    <div class="flex items-center justify-between">
                      <div class="flex items-center space-x-2">
                        <h4 class="text-sm font-medium text-gray-800 dark:text-gray-200">{{ viz.title || 'Untitled' }}</h4>
                      </div>
                    </div>
                  </div>

                  <!-- Content: Visualization (60%) + Config (40%) -->
                  <div class="flex h-[32rem]">
                    <!-- Left: Visualization Rendering (60%) -->
                    <div class="w-[65%] border-e border-gray-100 dark:border-gray-800">
                      <div v-if="shouldShowVisual(viz)" class="h-full bg-gray-50 dark:bg-gray-900 p-2">
                        <!-- Dynamic component rendering -->
                        <div v-if="getResolvedCompEl(viz) && shouldShowVisual(viz)" class="h-full">
                          <component
                            :is="getResolvedCompEl(viz)"
                            :key="getChartKey(viz)"
                            :widget="{ id: viz.id, title: viz.title } as any"
                            :data="viz.step?.data"
                            :data_model="getDataModelWithView(viz)"
                            :step="viz.step"
                            :view="wrapView(viz.view)"
                            :reportThemeName="reportThemeName"
                            :reportOverrides="reportOverrides"
                          />
                        </div>
                        <!-- Fallback rendering -->
                        <div v-else-if="chartVisualTypes.has(viz.view?.type || viz.step?.data_model?.type)" class="h-full">
                          <RenderVisual
                            :key="getChartKey(viz)"
                            :widget="{ id: viz.id, title: viz.title } as any"
                            :data="viz.step?.data"
                            :data_model="getDataModelWithView(viz)"
                            :view="wrapView(viz.view)"
                          />
                        </div>
                        <div v-else-if="(viz.view?.type || viz.step?.data_model?.type) === 'count'" class="h-full flex items-center justify-center">
                          <RenderCount
                            :widget="{ id: viz.id, title: viz.title } as any"
                            :data="viz.step?.data"
                            :data_model="getDataModelWithView(viz)"
                          />
                        </div>
                        <div v-else class="h-full flex items-center justify-center text-ink-muted text-sm">No preview available</div>
                      </div>
                      <div v-else class="h-full bg-gray-50 dark:bg-gray-900 p-2">
                        <div v-if="String(viz.view?.type || viz.step?.data_model?.type).toLowerCase() === 'table'" class="h-full">
                          <RenderTable
                            :widget="{ id: viz.id, title: viz.title } as any"
                            :step="{ ...(viz.step || {}), data_model: getDataModelWithView(viz) } as any"
                          />
                        </div>
                        <div v-else class="h-full flex items-center justify-center text-ink-muted text-sm">No visual representation</div>
                      </div>
                    </div>

                    <!-- Right: Configuration (40%) -->
                    <div class="w-[35%] p-3 flex flex-col overflow-x-hidden">
                      <VisualizationConfigEditor
                        :viz="viz"
                        :step="viz.step"
                        @apply="onVizApply(viz, $event)"
                        @saved="onVizSaved"
                      />
                    </div>
                  </div>
                </div>
              </div>
            </div>

            <div v-else class="flex-1 flex items-center justify-center">
              <div class="text-center py-8">
                <div v-if="loadingVisualizations" class="flex flex-col items-center">
                  <Spinner class="w-4 h-4 mb-2" />
                  <div class="text-ink-muted text-sm">Loading visualizations...</div>
                </div>
                <div v-else>
                  <div class="text-ink-muted text-sm">No visualizations found for this query</div>
                  <div v-if="!queryId" class="text-xs text-ink-muted mt-1">Query ID not available</div>
                </div>
              </div>
            </div>
          </div>
        </section>
      </div>
    </div>
  </UModal>
</template>

<script setup lang="ts">
import { ref, watch, onMounted, computed, defineAsyncComponent } from 'vue'
import { useMyFetch } from '~/composables/useMyFetch'
import RenderVisual from '../RenderVisual.vue'
import RenderCount from '../RenderCount.vue'
import RenderTable from '../RenderTable.vue'
import Spinner from '../Spinner.vue'
import { resolveEntryByType } from '@/components/dashboard/registry'
import VisualizationConfigEditor from './VisualizationConfigEditor.vue'
import QueryParamsPanel from './QueryParamsPanel.vue'
import SavedQueryLine from './SavedQueryLine.vue'
import {
  cleanParamSpecs, collectTestValues, zeroRowsHint as zeroRowsHintFor,
} from '~/composables/useQueryParams'

interface Props {
  visible: boolean
  queryId?: string | null
  initialCode: string
  title: string
  stepId?: string | null
  toolExecutionId?: string | null
  // Run without Save (and without the Visuals tab, which saves too): for
  // debugging a query where it must not change, e.g. in a run's trace.
  previewOnly?: boolean
}

const props = defineProps<Props>()
const route = useRoute()
const emit = defineEmits(['close', 'stepCreated'])
const { t } = useI18n()
// Saved queries the code read, from the last Run/Save (load_entity names them).
const savedQueries = ref<any[]>([])
// Run and Save can be stopped while they run (the code sandbox and the query
// at the source both stop; a stopped Save leaves no step).
const run = useStoppableRun()

const editorCode = ref('')
const running = ref(false)
const errorMsg = ref('')
const preview = ref<any | null>(null)
const queryId = ref<string | null>(null)
const currentStepId = ref<string | null>(null)
const queryData = ref<any | null>(null)
const visualizations = ref<any[]>([])
const loadingVisualizations = ref(false)
const reportThemeName = ref<string | null>(null)
const reportOverrides = ref<Record<string, any> | null>(null)

const open = computed({
  get: () => props.visible,
  set: (v: boolean) => {
    if (!v) emit('close')
  }
})

// Two distinct gates: `view_code` shows the Query tab at all, `run_custom_code`
// allows editing and executing it. Both are enforced server-side (the code is
// redacted out of the payload, and the run/preview routes 403) — these only
// decide what to render.
const canViewCode = useCanViewCode()
const canRunCustomCode = useCanRunCustomCode()

const activeTab = ref<'code' | 'visuals'>(canViewCode.value ? 'code' : 'visuals')

// ── Query parameters ────────────────────────────────────────────────────────
// Declared ParamSpec rows (persisted on the Query via Save) + test values for
// preview runs. Identity params carry no test value — the server binds them.
// They render in a sidebar NEXT TO the code: declarations and code are one
// consistency unit, and a run's resolved values must be visible in place.
const paramSpecs = ref<any[]>([])
const paramTestValues = ref<Record<string, any>>({})
const paramsSidebarOpen = ref(true)
// The param values the last Run actually bound (from the backend response) —
// shown in the sidebar so `genre = NULL → 0 rows` explains itself.
const appliedParams = ref<Record<string, any> | null>(null)
// Report queries available as an options source (the filter-space pattern).
const reportQueriesList = ref<any[]>([])

async function fetchReportQueries() {
  // The query's own report_id is authoritative — the modal can open from
  // pages whose route param is not the report id (or none at all).
  const reportId = (queryData.value as any)?.report_id || (route.params as any)?.id
  if (!reportId) return
  try {
    const { data } = await useMyFetch(`/api/queries?report_id=${reportId}`)
    reportQueriesList.value = Array.isArray(data.value) ? (data.value as any[]) : []
  } catch { reportQueriesList.value = [] }
}

// Report queries a param may take its choices from (the filter-space
// pattern), with the columns of their current result.
const optionQueries = computed(() =>
  reportQueriesList.value
    .filter((q: any) => String(q.id) !== String(queryId.value || ''))
    .map((q: any) => ({
      id: String(q.id),
      title: q.title,
      columns: ((q?.default_step?.data?.columns || []) as any[])
        .map((c: any) => c.field || c.headerName).filter(Boolean),
    })))

const zeroRowsHint = computed(() =>
  zeroRowsHintFor(preview.value?.rows, appliedParams.value, paramSpecs.value, editorCode.value))

function cleanedParamSpecs(): any[] { return cleanParamSpecs(paramSpecs.value) }

function collectedTestValues(): Record<string, any> {
  return collectTestValues(paramSpecs.value, paramTestValues.value)
}

watch(canViewCode, (v) => {
  if (!v) activeTab.value = 'visuals'
})

// Keep internal queryId in sync with prop while modal is open
watch(() => props.queryId, (v) => {
  if (props.visible && v) {
    queryId.value = v
  }
})

// Reload query data when queryId changes
watch(() => queryId.value, async (newQueryId) => {
  if (newQueryId && props.visible) {
    await loadQueryData()
  }
})

async function syncQueryIdOnOpen() {
  queryId.value = props.queryId || null
  if (!queryId.value && props.stepId) {
    try {
      const s: any = await useMyFetch(`/api/steps/${props.stepId}`)
      const step = s?.data?.value
      if (step?.query_id) queryId.value = step.query_id
    } catch {
      // ignore
    }
  }
}

async function loadQueryData() {
  if (!queryId.value) return

  loadingVisualizations.value = true
  try {
    const { data, error } = await useMyFetch(`/api/queries/${queryId.value}`)
    if (error.value) throw error.value

    queryData.value = data.value
    // Hydrate declared parameters from the Query
    try {
      const declared = (data.value as any)?.parameters
      paramSpecs.value = Array.isArray(declared)
        ? declared.map((p: any) => ({ ...p }))
        : []
    } catch { paramSpecs.value = [] }
    // Load theme from owning report (queries themselves do not carry theme)
    try {
      const rid = (data.value as any)?.report_id
      if (rid) {
        const { data: rdata, error: rerr } = await useMyFetch(`/api/reports/${rid}`)
        if (!rerr.value) {
          const rpt: any = rdata.value
          reportThemeName.value = rpt?.report_theme_name || rpt?.theme_name || null
          reportOverrides.value = rpt?.theme_overrides || null
        }
      }
    } catch {}
    const vizList = (data.value as any)?.visualizations || []
    const defaultStep = (data.value as any)?.default_step

    // Attach the default step to each visualization
    const vizWithSteps = vizList.map((viz: any) => ({
      ...viz,
      step: defaultStep
    }))

    visualizations.value = vizWithSteps
  } catch (e) {
    console.error('Failed to load query data:', e)
    queryData.value = null
    visualizations.value = []
  } finally {
    loadingVisualizations.value = false
  }
}

// Ensure we have a query id; create one if missing
async function ensureQueryId() {
  if (queryId.value) return
  // Try to sync from props/step first
  await syncQueryIdOnOpen()
  if (queryId.value) return
  // Create a new query with the provided title
  const resp: any = await useMyFetch('/api/queries', {
    method: 'POST',
    body: { title: props.title, report_id: (route?.params as any)?.id || null }
  })
  const q = resp?.data?.value
  if (!q?.id) {
    throw new Error('Failed to create query.')
  }
  queryId.value = q.id
}

watch(() => props.visible, async (v) => {
  // Closed mid-run: nobody waits for the result, so the source stops too.
  if (!v) run.stop()
  if (v) {
    run.reset()
    editorCode.value = props.initialCode || ''
    errorMsg.value = ''
    preview.value = null
    savedQueries.value = []
    currentStepId.value = props.stepId || null
    if (!canViewCode.value) activeTab.value = 'visuals'
    appliedParams.value = null
    await syncQueryIdOnOpen()
    await loadQueryData()
    await loadInitialStepOrDefault()
    await fetchReportQueries()
    // Listen for theme changes to update editor visuals
    try {
      const handler = (ev: any) => {
        const d = (ev && ev.detail) || {}
        if (!d) return
        reportThemeName.value = d.themeName || reportThemeName.value
        reportOverrides.value = d.overrides || reportOverrides.value
      }
      window.addEventListener('dashboard:theme_changed', handler as any, { once: true })
    } catch {}
  }
})

onMounted(async () => {
  if (props.visible) {
    editorCode.value = props.initialCode || ''
    currentStepId.value = props.stepId || null
    await syncQueryIdOnOpen()
    await loadQueryData()
    await loadInitialStepOrDefault()
    await fetchReportQueries()
  }
})

async function loadInitialStepOrDefault() {
  try {
    let loadedStep: any = null
    // If a stepId is provided, load it first
    if (props.stepId) {
      const s: any = await useMyFetch(`/api/steps/${props.stepId}`)
      loadedStep = s?.data?.value || null
    }
    // If we have a queryId, fetch the current default step
    let defaultStep: any = null
    if (queryId.value) {
      const resp: any = await useMyFetch(`/api/queries/${queryId.value}/default_step`)
      defaultStep = resp?.data?.value?.step || null
    }
    const step = defaultStep || loadedStep
    if (step) {
      currentStepId.value = step.id
      if (step.query_id && !queryId.value) queryId.value = step.query_id
      if (step.data) preview.value = step.data
      // The modal edits the QUERY, so its CURRENT version wins: the default
      // step's code (which matches the query's declared parameters) replaces
      // the tool-execution snapshot the card passed in — that snapshot goes
      // stale the moment the query advances (params tab save, another edit).
      if (defaultStep?.code) editorCode.value = defaultStep.code
      else if (!editorCode.value && step.code) editorCode.value = step.code
    }
  } catch (e) {
    // swallow
  }
}

const runMode = ref<'preview' | 'save' | null>(null)

// Visualization rendering logic (similar to ToolWidgetPreview)
const chartVisualTypes = new Set<string>([
  'pie_chart',
  'line_chart',
  'bar_chart',
  'area_chart',
  'heatmap',
  'scatter_plot',
  'map',
  'candlestick',
  'treemap',
  'radar_chart'
])

// Dashboard registry-driven dynamic component
const compCache = new Map<string, any>()
function getCompForType(type?: string | null) {
  const t = (type || '').toLowerCase()
  if (!t) return null
  if (compCache.has(t)) return compCache.get(t)
  const entry = resolveEntryByType(t)
  if (!entry) return null
  const comp = defineAsyncComponent(entry.load)
  compCache.set(t, comp)
  return comp
}

// Get the resolved component for a visualization
function getResolvedCompEl(viz: any) {
  const vType = viz?.view?.type
  const dmType = viz?.step?.data_model?.type
  return getCompForType(String(vType || dmType || ''))
}

// Check if visualization should show visual rendering
function shouldShowVisual(viz: any) {
  const t = viz?.view?.type || viz?.step?.data_model?.type
  if (!t) return false
  const entry = resolveEntryByType(String(t).toLowerCase())
  if (entry) {
    // treat table as data-only; everything else is a visual
    return entry.componentKey !== 'table.aggrid'
  }
  return chartVisualTypes.has(String(t)) || String(t) === 'count'
}

// Helper to wrap flat view for RenderVisual which expects { view: {...} }
function wrapView(view: any) {
  if (!view) return null
  // If already wrapped (has .view property with type), return as-is
  if (view.view?.type) return view
  // Wrap flat view
  return { view, version: 'v2' }
}

// Helper to merge view type into data_model for rendering
function getDataModelWithView(viz: any) {
  const dm = viz.step?.data_model || {}
  const viewType = viz.view?.type
  if (viewType && viewType !== dm.type) {
    return { ...dm, type: viewType }
  }
  return dm
}

// Generate a key for the chart component that changes when view settings change
function getChartKey(viz: any): string {
  const v = viz.view || {}
  // Include all view fields that affect rendering to force re-render when they change
  return `${viz.id}-${v.type || ''}-${v.x || ''}-${JSON.stringify(v.y || '')}-${v.category || ''}-${v.value || ''}-${JSON.stringify(v.encoding || {})}-${JSON.stringify(v.legend || {})}-${JSON.stringify(v.axisX || {})}-${JSON.stringify(v.axisY || {})}-${v.showGrid}-${v.stacked}-${v.smooth}-${v.horizontal}-${v.donut}`
}

function onVizApply(viz: any, nextView: any) {
  // Replace the view entirely (not merge) to ensure all fields are from the new payload
  const updated = { ...(nextView || {}) }

  // Force reactivity update on the visualizations array by replacing the object
  const idx = visualizations.value.findIndex((v: any) => v.id === viz.id)
  if (idx >= 0) {
    // Create a completely new object to ensure Vue detects the change
    visualizations.value[idx] = {
      ...visualizations.value[idx],
      view: updated
    }
    // Also update the original viz reference (for v-for iteration)
    viz.view = updated
  }
}

function onVizSaved(updated: any) {
  if (!updated?.id) return
  const idx = visualizations.value.findIndex(v => v.id === updated.id)
  if (idx >= 0) {
    // Preserve attached step for preview while merging new view/title/status
    const prev = visualizations.value[idx]
    visualizations.value[idx] = { ...prev, ...updated, step: prev.step }
  }
  // Broadcast so dashboard can update the rendered tile immediately
  try {
    window.dispatchEvent(new CustomEvent('visualization:updated', { detail: { id: updated.id, visualization: updated } }))
  } catch {}
}

async function previewRun() {
  running.value = true
  runMode.value = 'preview'
  errorMsg.value = ''
  const handle = run.begin()
  try {
    // Ensure we have or create a query id
    await ensureQueryId()
    const resp: any = await useMyFetch(`/api/queries/${queryId.value}/preview`, {
      method: 'POST',
      ...handle.fetchOptions,
      body: {
        code: editorCode.value, title: props.title, type: 'table',
        tool_execution_id: props.toolExecutionId || null,
        parameters: cleanedParamSpecs(),
        params: collectedTestValues(),
      }
    })
    if (run.end(handle, resp?.error?.value)) return
    if (resp?.error?.value) {
      const err: any = resp.error.value
      errorMsg.value = err?.data?.detail || err?.message || 'Failed to run'
      preview.value = null
      return
    }
    const payload = resp?.data?.value
    if (payload?.error) {
      errorMsg.value = payload.error
      preview.value = null
      return
    }
    preview.value = payload?.preview || null
    savedQueries.value = Array.isArray(payload?.saved_queries) ? payload.saved_queries : []
    if (payload && 'applied_params' in payload) appliedParams.value = payload.applied_params || null
  } catch (e: any) {
    if (!run.end(handle, e)) errorMsg.value = e?.data?.detail || e?.message || 'Failed to run'
  } finally {
    // Ends a run that never reached its request (ensureQueryId failed).
    run.end(handle)
    running.value = false
    runMode.value = null
  }
}

async function runNewStep() {
  if (props.previewOnly) return
  running.value = true
  runMode.value = 'save'
  errorMsg.value = ''
  const handle = run.begin()
  try {
    // Ensure we have or create a query id
    await ensureQueryId()
    const resp: any = await useMyFetch(`/api/queries/${queryId.value}/run`, {
      method: 'POST',
      ...handle.fetchOptions,
      body: {
        code: editorCode.value,
        title: props.title,
        type: 'table',
        tool_execution_id: props.toolExecutionId || null,
        parameters: cleanedParamSpecs(),
        params: collectedTestValues(),
      }
    })
    // Stopped: the save left no step, and the previous result stays.
    if (run.end(handle, resp?.error?.value)) return
    if (resp?.error?.value) {
      const err: any = resp.error.value
      errorMsg.value = err?.data?.detail || err?.message || 'Failed to run'
      preview.value = null
      return
    }
    const payload = resp?.data?.value
    // Show backend error message if execution failed
    if (payload?.error) {
      errorMsg.value = payload.error
      preview.value = null
      return
    }
    preview.value = payload?.step?.data || null
    savedQueries.value = Array.isArray(payload?.saved_queries) ? payload.saved_queries : []
    if (payload?.step && 'applied_params' in payload.step) {
      appliedParams.value = payload.step.applied_params || null
    }
    if (payload?.step) {
      currentStepId.value = payload.step.id
      emit('stepCreated', payload.step)
      // Broadcast the new default step so dashboard can refresh the tile immediately
      try {
        const step: any = payload.step
        const qid = step?.query_id || queryId.value
        if (qid) {
          window.dispatchEvent(new CustomEvent('query:default_step_changed', { detail: { query_id: qid, step } }))
          // Also instruct the originating chat preview (if any) to rebind to this query id
          if (props.toolExecutionId) {
            window.dispatchEvent(new CustomEvent('tool_preview:rebind', { detail: { tool_execution_id: props.toolExecutionId, query_id: qid } }))
          }
        }
      } catch {}
    }
  } catch (e: any) {
    if (!run.end(handle, e)) errorMsg.value = e?.data?.detail || e?.message || 'Failed to run'
  } finally {
    // Ends a run that never reached its request (ensureQueryId failed).
    run.end(handle)
    running.value = false
    runMode.value = null
  }
}
</script>

<style scoped>
.fade-enter-active,
.fade-leave-active {
  transition: opacity 0.3s ease;
}
.fade-enter-from,
.fade-leave-to {
  opacity: 0;
}
</style>


