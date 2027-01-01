<template>
	<!-- Draft report: the chrome of a report with nothing behind it. No row is
	     written until the first prompt — PromptBoxV2 creates the report and
	     navigates to it (see its createReport), the same path the home page
	     has always used. The body is the report view's own empty state and the
	     composer sits in the same place, so the hand-off changes nothing on
	     screen except the conversation appearing. -->
	<SplitScreenLayout
		:is-split-screen="panelOpen"
		:left-panel-width="leftPanelWidth"
		:is-resizing="isResizing"
		@start-resize="startResize"
	>
	<template #left>
	<div class="flex flex-col h-app overflow-y-hidden bg-white dark:bg-gray-900 relative">
		<ReportHeader
			:report="null"
			:is-split-screen="panelOpen"
			:is-streaming="false"
			:draft-sidebar="true"
			@toggle-split-screen="togglePanel"
		/>

		<!-- Where the conversation will go. Same scroll container and column as
		     the report view, so the empty state lands in the same spot. -->
		<div class="flex-1 overflow-y-auto mt-4 pb-4">
			<div class="ps-3 pe-3 sm:ps-4 sm:pe-2 pb-[3px] max-w-chat w-full mx-auto">
				<!-- The prompt just sent, shown while the report is created and
				     opened, so the send lands on screen at once instead of after
				     the round-trips. Same bubble and dots the report view renders,
				     which takes over from here. -->
				<div v-if="pendingPrompt" class="p-1">
					<div class="flex justify-end mb-3">
						<div class="user-bubble inline-block max-w-xl rounded-xl px-3 py-2 bg-gray-50 dark:bg-gray-900 text-gray-900 dark:text-white text-start whitespace-pre-wrap [overflow-wrap:anywhere] text-sm" dir="auto">{{ pendingPrompt.text }}</div>
					</div>
					<div class="simple-dots"></div>
				</div>
				<ReportEmptyState
					v-else
					:mode="currentMode"
					 :available-folders="availableFolders" :folder-ids="folderIds" @toggle-folder="promptBoxRef?.chooseFolder($event)" @auto="promptBoxRef?.chooseAuto()"
                    :available-agents="availableAgents"
					:current-agents="currentAgents"
					:agents-are-auto="agentsAreAuto"
					@toggle-agent="toggleAgentSelection"
					@starter="handleExampleClick"
				/>
			</div>
		</div>

		<!-- Asked about this broadcast before: offer the earlier conversation. -->
		<div v-if="broadcastDelivery?.previous_report_ids?.length" class="shrink-0">
			<div class="mx-auto w-full max-w-chat px-4 pb-1.5 text-xs text-ink-muted flex items-center gap-1.5" data-testid="broadcast-asked-before">
				<Icon name="heroicons:chat-bubble-left-right" class="w-3.5 h-3.5" />
				{{ $t('broadcasts.chip.askedBefore') }}
				<NuxtLink :to="`/reports/${broadcastDelivery.previous_report_ids[0]}`" class="text-blue-600 dark:text-blue-400 hover:underline">{{ $t('broadcasts.chip.openConversation') }}</NuxtLink>
			</div>
		</div>
		<!-- Composer: same container as the report view. -->
		<div class="shrink-0 bg-white dark:bg-gray-900">
			<div :class="['mx-auto w-full', isExcel ? 'px-0' : 'px-0 max-w-none sm:px-4 sm:max-w-chat']">
				<PromptBoxV2 allow-folder-scope
                    @update:available-folders="availableFolders = $event" @update:folder-ids="folderIds = $event"
					ref="promptBoxRef"
					:project="draftProject"
					:projectSelectable="true"
					:initialSelectedDataSources="initialAgents"
					:initialMode="initialMode"
                    :initial-folder-ids="initialFolders"
					:initialModel="queryId('model')"
					:initialHarness="queryId('harness')"
					:textareaContent="prefill"
					:compact="isExcel"
					:broadcast-delivery="broadcastDelivery"
					@clearBroadcast="clearBroadcast"
					@update:modelValue="(v: string) => prefill = v"
					@update:selectedDataSources="(val: any[]) => currentAgents = val"
					@update:availableDataSources="(val: any[]) => availableAgents = val"
					@update:autoMode="(val: boolean) => agentsAreAuto = val"
					@update:mode="(m: any) => currentMode = m"
					@openInstructions="showInstructionsModal = true"
					@reportCreating="(p: any) => pendingPrompt = p"
					@reportCreateFailed="pendingPrompt = null"
				/>
			</div>
		</div>

		<!-- Instructions panel, same affordance as the report view's agent tab. -->
		<UModal v-model="showInstructionsModal" :ui="{ width: 'sm:max-w-3xl' }">
			<div class="h-[78vh] flex flex-col">
				<ReportAgentPanel
					:agents="instructionPanelAgents"
					:show-close="true"
					@close="showInstructionsModal = false"
					@starter-click="handleExampleClick"
				/>
			</div>
		</UModal>
	</div>
	</template>
	<template #right-header>
		<div class="flex items-center gap-1">
			<ReportPanelTabs v-model:view="panelView" :agents="currentAgents" />
		</div>
		<button
			type="button"
			class="p-1 rounded hover:bg-gray-100 dark:hover:bg-gray-700 text-ink-muted hover:text-ink-2 transition-colors"
			:aria-label="$t('reportView.closeSidebar')"
			@click="togglePanel"
		>
			<Icon name="heroicons:x-mark" class="w-4 h-4" />
		</button>
	</template>
	<template #right>
		<ChatSummary
			v-if="panelView === 'summary'"
			:scheduled-prompts="[]" :artifact-list="[]" :query-list="[]" :query-executions="[]" :training-instructions="[]"
			:show-close="true"
			@close="togglePanel"
		/>
		<ReportAgentPanel
			v-else-if="panelView === 'agent'"
			:agents="instructionPanelAgents"
			:show-close="true"
			@close="togglePanel"
			@starter-click="handleExampleClick"
		/>
		<DraftDashboardPane v-else :ensure-report="ensureReport" @close="togglePanel" @brought="openBrought" />
	</template>
	</SplitScreenLayout>
</template>

<script setup lang="ts">
import PromptBoxV2 from '~/components/prompt/PromptBoxV2.vue'
import ReportHeader from '~/components/report/ReportHeader.vue'
import ReportAgentPanel from '~/components/report/ReportAgentPanel.vue'
import SplitScreenLayout from '~/components/report/SplitScreenLayout.vue'
import ReportPanelTabs from '~/components/report/ReportPanelTabs.vue'
import DraftDashboardPane from '~/components/report/DraftDashboardPane.vue'
import ChatSummary from '~/components/report/ChatSummary.vue'
import ReportEmptyState from '~/components/report/ReportEmptyState.vue'
import { useExcel } from '~/composables/useExcel'
import { projectDefaultSelection } from '~/utils/agentSelection'
import { setComposerPrefill } from '~/utils/composerPrefill'
import { RTL_LOCALES } from '~/utils/textDirection'

definePageMeta({
	layout: 'default',
	auth: true,
	permissions: ['create_reports']
})

const route = useRoute()
const router = useRouter()
const { isExcel } = useExcel()
const { agents, selectedAgentObjects, selectedFolders } = useAgent()
const { projects, fetchProjects } = useProjects()
const { isModelTrainingEnabled } = useOrgSettings()

// ── Draft context, all carried in the query string ──────────────────────
// A draft has no row to hang context on, so the entry point that opened it
// passes what it knows: ?project= (the folder it was started in), ?agents=
// (a comma-separated scope, e.g. "New report" on an agent), ?mode=training,
// and ?prompt= (prefilled, never auto-submitted).
const projectId = computed(() => {
	const q = route.query.project
	return typeof q === 'string' && q ? q : null
})
const agentIds = computed(() => {
	const q = route.query.agents
	return (typeof q === 'string' ? q : '').split(',').map(s => s.trim()).filter(Boolean)
})
// ?model= and ?harness= open the draft on a pick ("Test in chat" on a trained model).
const queryId = (key: string) => typeof route.query[key] === 'string' ? route.query[key] as string : ''
// A link may ask for training; someone who may not train these agents gets a
// chat they can use instead of one that refuses every message.
const initialMode = computed<'chat' | 'training'>(() => {
	if (route.query.mode !== 'training') return 'chat'
	const folder = typeof route.query.folder === 'string' && route.query.folder ? [route.query.folder] : []
	return canEnterTraining(folder.length ? [] : agentIds.value, folder, isModelTrainingEnabled.value) ? 'training' : 'chat'
})
const prefill = ref(typeof route.query.prompt === 'string' ? route.query.prompt : '')

// The project chip. Resolved from the loaded list for display only — the id
// that actually lands on the report comes from the route, so submitting
// before this resolves still files the report correctly.
const draftProject = computed(() => {
	if (!projectId.value) return null
	const p = (projects.value || []).find((x: any) => String(x.id) === String(projectId.value))
	return p ? { id: p.id, name: p.name, color: p.color } : null
})

// Which agents the composer opens with:
// - ?agents= — an entry point that named a scope (the agent page). Explicit,
//   so it overrides project defaults server-side.
// - inside a project — the project's default agents, shown checked so the
//   picker says what the report will run against (see projectSeedAgents
//   below). A project with no defaults stays on Auto.
// - otherwise — the agents the user pinned workspace-wide, empty under Auto.
// Picks made here ride on the created report only; unlike the home page this
// never writes back to the user's saved selection, since a draft opened for
// one agent shouldn't repin their whole workspace.
//
// An id the cached agent list doesn't know yet stays as a bare { id }: that
// list is loaded once per page load, so it is still in flight on a fresh load
// and misses agents created since. Dropping the id would leave the selection
// empty — which is Auto — and a prompt sent then would create an Auto report.
// The selector fills in the full object from its own fetch (alignSelection).
const initialFolders = computed(() => {
    if (typeof route.query.folder === 'string' && route.query.folder) return [route.query.folder]
    return projectId.value || agentIds.value.length ? [] : [...selectedFolders.value]
})
const initialAgents = computed(() => {
	if (route.query.folder) return []
	if (agentIds.value.length) {
		const byId = new Map((agents.value || []).map((a: any) => [String(a.id), a]))
		return agentIds.value.map(id => byId.get(String(id)) || { id })
	}
	if (projectId.value) return projectSeedAgents.value
	if (broadcastAgentIds.value.length) {
		const byId = new Map((agents.value || []).map((a: any) => [String(a.id), a]))
		return broadcastAgentIds.value.map(id => byId.get(String(id)) || { id })
	}
	return selectedAgentObjects.value
})

// ?broadcast=<delivery id>: a recipient asking about a message they received.
// The chip shows it; the report is created with broadcast_delivery_id so the
// agent sees the message and the recipient's own data. The source report's
// agents this reader may use are preselected.
const broadcastDelivery = ref<any>(null)
const broadcastAgentIds = ref<string[]>([])
async function loadBroadcastDelivery() {
	const id = route.query.broadcast
	if (typeof id !== 'string' || !id) return
	const { data } = await useMyFetch(`/broadcasts/deliveries/${id}`, { method: 'GET' })
	const d: any = data.value
	if (!d || !d.is_recipient) return
	broadcastDelivery.value = d
	if (!agentIds.value.length && !projectId.value && !route.query.folder) broadcastAgentIds.value = d.data_source_ids || []
}
function clearBroadcast() {
	broadcastDelivery.value = null
	broadcastAgentIds.value = []
	const q: any = { ...route.query }
	delete q.broadcast
	router.replace({ query: q })
}
onMounted(loadBroadcastDelivery)
const projectSeedAgents = ref<any[]>([])

// Live state published by the prompt box, exactly as the report view consumes
// it — the empty state renders the selection, the box owns it.
const promptBoxRef = ref<any>(null)
const currentAgents = ref<any[]>([])
const availableFolders = ref<import('~/composables/useAgentFolderOptions').AgentFolderOption[]>([])
const folderIds = ref<string[]>([])
const availableAgents = ref<any[]>([])
const agentsAreAuto = ref(false)
const currentMode = ref<'chat' | 'training'>(initialMode.value)

// Project default agents for a draft opened inside a project. Applied once,
// and only while the user hasn't picked anything yet — a pick made before the
// fetch lands must not be overwritten. Intersected with the agents this user
// can see (availableAgents), so a default never puts an agent they can't use
// into an explicit selection. Seeding only sets the box's starting selection:
// the draft has no report, so nothing is persisted, and the user's saved
// default is written only by a real toggle inside the opened report.
const projectDefaultIds = ref<string[]>([])
const projectSeedApplied = ref(false)
watch(projectId, async (pid) => {
	projectDefaultIds.value = []
	projectSeedAgents.value = []
	projectSeedApplied.value = false
	if (!pid || agentIds.value.length || route.query.folder) return
	try {
		const resp: any = await useMyFetch(`/projects/${pid}`, { method: 'GET' })
		if (projectId.value !== pid) return
		const ds = (resp.data?.value as any)?.data_sources || []
		projectDefaultIds.value = ds.map((d: any) => String(d.id))
	} catch { projectDefaultIds.value = [] }
}, { immediate: true })
watch([projectDefaultIds, availableAgents], () => {
	if (projectSeedApplied.value) return
	if (!projectDefaultIds.value.length || !availableAgents.value.length) return
	projectSeedApplied.value = true
	if (currentAgents.value.length || folderIds.value.length) return
	projectSeedAgents.value = projectDefaultSelection(projectDefaultIds.value, availableAgents.value)
})

// Route the click back through the prompt box's selector so the empty-state
// picker and the dropdown stay one selection.
function toggleAgentSelection(agent: any) {
	promptBoxRef.value?.toggleDataSource?.(agent)
}

// A starter is a prompt, so it sends — which on a draft is what creates the
// report. Same behaviour as clicking a starter on an empty report.
function handleExampleClick(starter: string) {
	if (!starter) return
	showInstructionsModal.value = false
	promptBoxRef.value?.submitPrompt?.(starter)
}

const showInstructionsModal = ref(false)
// Set by the prompt box when a send starts creating the report; cleared if
// the create fails (the box toasts and keeps the text for a retry).
const pendingPrompt = ref<{ text: string } | null>(null)
const instructionPanelAgents = computed(() => [
	...agentsInSelection(availableAgents.value, currentAgents.value.map(a => a.id), folderIds.value, availableFolders.value),
	{ id: '__global__', name: 'Global', isGlobal: true },
])

onMounted(() => { if (projectId.value) fetchProjects() })

// ── Side panel: the one a report has, before there is a report ──────────
const toast = useToast()
const { t } = useI18n()
const panelView = ref<'summary' | 'artifact' | 'agent'>('artifact')
// Picking an existing dashboard needs a conversation to bring it into. Kept
// when bringing it fails, so another try does not leave a second empty one.
let draftReportId: string | null = null
async function ensureReport() {
	if (draftReportId) return draftReportId
	try {
		draftReportId = String((await promptBoxRef.value.createEmptyReport()).id)
	} catch (error: any) {
		toast.add({ title: error?.message || t('prompt.createReportFailed'), color: 'red' })
	}
	return draftReportId
}
function openBrought(_versionId: string | null, reportId: string, dashboardId: string) {
	const query: Record<string, string> = { dashboard: dashboardId }
	const text = promptBoxRef.value?.getText?.() || ''
	if (text.trim()) {
		setComposerPrefill(reportId, text)
		query.prefill = '1'
	}
	return navigateTo({ path: `/reports/${reportId}`, query })
}

const { collapse: collapseSidebar } = useSidebar()
const { locale } = useI18n({ useScope: 'global' })
const isRtl = computed(() => RTL_LOCALES.has(locale.value))
const panelRequested = ref(false)
const isNarrow = ref(false)
const panelOpen = computed(() => panelRequested.value && !isNarrow.value)
const leftPanelWidth = ref(450)
const isResizing = ref(false)
let dragStart = { x: 0, width: 0 }

function togglePanel() {
	panelRequested.value = !panelRequested.value
	if (!panelRequested.value) return
	fitPanel()
}
// The report page's proportions for each view.
function fitPanel() {
	const ratio = { summary: 0.55, agent: 0.45, artifact: 0.37 }[panelView.value]
	leftPanelWidth.value = Math.max(280, Math.round(window.innerWidth * ratio))
	if (panelView.value !== 'summary') collapseSidebar()
}
watch(panelView, fitPanel)
function startResize(e: MouseEvent) {
	isResizing.value = true
	dragStart = { x: e.clientX, width: leftPanelWidth.value }
	document.addEventListener('mousemove', handleResize)
	document.addEventListener('mouseup', stopResize)
	document.body.style.userSelect = 'none'
}
function handleResize(e: MouseEvent) {
	// The chat sits on the right under RTL, so a rightward drag shrinks it.
	const dx = (e.clientX - dragStart.x) * (isRtl.value ? -1 : 1)
	leftPanelWidth.value = Math.min(Math.max(dragStart.width + dx, 280), window.innerWidth * 0.8)
}
function stopResize() {
	isResizing.value = false
	document.removeEventListener('mousemove', handleResize)
	document.removeEventListener('mouseup', stopResize)
	document.body.style.userSelect = 'auto'
}
const checkNarrow = () => { isNarrow.value = window.innerWidth < 768 }
onMounted(() => { checkNarrow(); window.addEventListener('resize', checkNarrow) })
onBeforeUnmount(() => { window.removeEventListener('resize', checkNarrow); stopResize() })
</script>

<style scoped>
@keyframes simple-ellipsis { 0% { content: '.'; } 33% { content: '..'; } 66% { content: '...'; } }
.simple-dots::after { content: '.'; display: inline-block; margin-top: 5px; animation: simple-ellipsis 1.5s infinite; font-weight: 400; font-size: 14px; color: #888; }
</style>
