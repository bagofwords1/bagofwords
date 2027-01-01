<template>
  <!-- Static width: switching the width class while the dialog is open
       re-mounts the headlessui panel mid-transition and strands it at
       opacity-0. 4xl gives the Custom API tool studio its two panes and the
       catalog grid just breathes a little more. -->
  <UModal v-model="isOpen" :ui="{ width: 'sm:max-w-4xl' }">
    <div class="p-5">
      <!-- Step 1: Select data source type -->
      <div v-if="step === 'select'">
        <div class="flex items-center justify-between mb-4">
          <h3 class="text-lg font-semibold">{{ $t('data.addConnection') }}</h3>
          <button :aria-label="$t('common.close')" @click="isOpen = false" class="text-ink-muted hover:text-gray-600 dark:hover:text-gray-400">
            <UIcon name="heroicons-x-mark" class="w-5 h-5" />
          </button>
        </div>
        <p class="text-sm text-gray-500 dark:text-gray-400 mb-4">{{ $t('data.selectTypeHint') }}</p>

        <!-- Search input -->
        <div class="mb-3">
          <UInput
            v-model="searchQuery"
            :placeholder="$t('data.searchSources')"
            icon="i-heroicons-magnifying-glass"
            size="sm"
          />
        </div>

        <!-- Category filter chips -->
        <div v-if="!loadingDataSources && categoryChips.length > 1" class="flex flex-wrap gap-1.5 mb-4">
          <button
            v-for="chip in categoryChips"
            :key="chip.key"
            type="button"
            @click="activeCategory = chip.key"
            :class="[
              'px-2.5 py-1 text-xs rounded-full border transition-colors',
              activeCategory === chip.key
                ? 'bg-blue-50 dark:bg-blue-950 border-blue-300 dark:border-blue-800 text-blue-700 dark:text-blue-300 font-medium'
                : 'bg-white dark:bg-gray-900 border-gray-200 dark:border-gray-700 text-gray-600 dark:text-gray-400 hover:bg-gray-50 dark:hover:bg-gray-800 hover:border-gray-300 dark:hover:border-gray-600'
            ]"
          >
            {{ chip.key === 'all' ? $t('data.catAll') : $t(chip.label) }}
          </button>
        </div>

        <!-- Loading state -->
        <div v-if="loadingDataSources" class="flex items-center justify-center py-12">
          <Spinner class="h-4 w-4 text-ink-muted" />
        </div>

        <!-- Scrollable region: data sources grouped by category. MCP-backed
             presets (Notion, Sentry…) live inside their domain category with an
             "MCP" badge rather than a transport-named section. -->
        <div v-else class="max-h-[320px] overflow-y-auto -mx-1 px-1">
          <div v-for="group in groupedCategories" :key="group.key" class="mb-5">
            <div v-if="activeCategory === 'all'" class="text-xs font-medium text-ink-muted mb-2">{{ $t(group.label) }}</div>
            <div class="grid grid-cols-3 sm:grid-cols-4 lg:grid-cols-5 gap-3">
              <button
                v-for="tile in group.tiles"
                :key="tile.id"
                type="button"
                :disabled="tile.locked"
                @click="onTileClick(tile)"
                :class="[
                  'group rounded-lg p-3 bg-white dark:bg-gray-900 border transition-all w-full',
                  tile.locked
                    ? 'opacity-60 cursor-not-allowed border-gray-200 dark:border-gray-700'
                    : 'hover:bg-gray-50 dark:hover:bg-gray-800 border-gray-100 dark:border-gray-800 hover:border-blue-200'
                ]"
              >
                <div class="flex flex-col items-center text-center">
                  <div class="p-1 relative">
                    <DataSourceIcon class="h-6" :type="tile.iconType" :connector-key="tile.connectorKey" />
                    <div v-if="tile.locked" class="absolute -top-1 -end-1">
                      <svg class="h-3 w-3 text-ink-muted" fill="currentColor" viewBox="0 0 20 20">
                        <path fill-rule="evenodd" d="M5 9V7a5 5 0 0110 0v2a2 2 0 012 2v5a2 2 0 01-2 2H5a2 2 0 01-2-2v-5a2 2 0 012-2zm8-2v2H7V7a3 3 0 016 0z" clip-rule="evenodd" />
                      </svg>
                    </div>
                  </div>
                  <div class="text-xs text-gray-500 dark:text-gray-400 mt-1">{{ tile.title }}</div>
                  <div v-if="tile.isMcp || tile.locked" class="mt-1 flex items-center justify-center gap-1">
                    <span v-if="tile.isMcp" class="text-2xs font-medium uppercase tracking-wide text-blue-600 dark:text-blue-300 bg-blue-100 dark:bg-blue-950 px-1.5 py-0.5 rounded">
                      {{ $t('data.mcpBadge') }}
                    </span>
                    <span v-if="tile.locked" class="text-2xs font-medium uppercase tracking-wide text-purple-600 dark:text-purple-300 bg-purple-100 dark:bg-purple-950 px-1.5 py-0.5 rounded">
                      {{ $t('data.enterprise') }}
                    </span>
                  </div>
                </div>
              </button>
            </div>
          </div>

          <!-- No results -->
          <div v-if="groupedCategories.length === 0" class="text-center py-8 text-gray-500 dark:text-gray-400 text-sm">
            {{ $t('data.noSourcesFound', { query: searchQuery }) }}
          </div>
        </div>

        <!-- Frozen footer: two titled columns — Custom Connectors (raw MCP /
             Custom API escape hatches) on the left, Sample databases on the
             right. Stays pinned below the scroll. -->
        <div
          v-if="!loadingDataSources && (uninstalledDemos.length > 0 || customEntries.length > 0)"
          class="border-t border-gray-100 dark:border-gray-800 mt-3 pt-3 flex items-start justify-between gap-x-6 gap-y-3 flex-wrap"
        >
          <!-- Custom Connectors (left) -->
          <div v-if="customEntries.length > 0">
            <div class="text-xs font-medium text-ink-muted mb-2">{{ $t('data.customSection') }}</div>
            <div class="flex flex-wrap gap-2">
              <button
                v-for="entry in customEntries"
                :key="`custom-${entry.type}`"
                type="button"
                @click="selectType(entry)"
                class="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs text-gray-600 dark:text-gray-300 rounded-lg border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 hover:bg-gray-50 dark:hover:bg-gray-800 hover:border-blue-200 transition-colors"
              >
                <DataSourceIcon class="h-4" :type="entry.type" />
                {{ entry.title }}
              </button>
            </div>
          </div>
          <div v-else></div>

          <!-- Sample databases (right) -->
          <div v-if="uninstalledDemos.length > 0" class="ms-auto text-end">
            <div class="text-xs font-medium text-ink-muted mb-2">{{ $t('data.sampleSection') }}</div>
            <div class="flex flex-wrap gap-2 justify-end">
              <button
                v-for="demo in uninstalledDemos"
                :key="`demo-${demo.id}`"
                @click="handleInstallDemo(demo.id)"
                :data-testid="`add-connection-demo-${demo.id}`"
                :disabled="installingDemo === demo.id"
                class="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs text-gray-600 dark:text-gray-400 rounded-full border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 hover:bg-gray-50 dark:hover:bg-gray-800 hover:border-gray-300 dark:hover:border-gray-600 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
              >
                <Spinner v-if="installingDemo === demo.id" class="h-3 w-3" />
                <DataSourceIcon v-else class="h-4" :type="demo.type" />
                {{ demo.name }}
                <span class="text-2xs font-medium uppercase tracking-wide text-purple-600 dark:text-purple-300 bg-purple-100 dark:bg-purple-950 px-1 py-0.5 rounded">{{ $t('data.sampleTag') }}</span>
              </button>
            </div>
          </div>
        </div>
      </div>

      <!-- Step 2: Connection form. Capture-phase input/change listeners mark
           the form dirty so closing the modal asks for confirmation. -->
      <div
        v-else-if="step !== 'select'"
        class="flex flex-col max-h-[calc(100dvh-5rem)]"
        @input.capture="formDirty = true"
        @change.capture="formDirty = true"
      >
        <div class="flex items-center gap-2 mb-4 shrink-0">
          <button :aria-label="$t('common.back')" v-if="!createdConnection" :disabled="formState.busy" type="button" @click="backToSelect" class="text-gray-500 dark:text-gray-400 hover:text-gray-700 dark:hover:text-gray-300">
            <UIcon name="heroicons-chevron-left" class="w-5 h-5" />
          </button>
          <DataSourceIcon :type="selectedDataSource?.type" :connector-key="selectedDataSource?.connector_key" class="h-5" />
          <h3 class="text-lg font-semibold">{{ selectedDataSource?.title }}</h3>
          <button :aria-label="$t('common.close')" @click="isOpen = false" class="ms-auto text-ink-muted hover:text-gray-600 dark:hover:text-gray-400">
            <UIcon name="heroicons-x-mark" class="w-5 h-5" />
          </button>
        </div>

        <!-- Tool-provider forms scroll inside the modal; without this a tall
             form (e.g. MCP with Advanced open) spills past the bottom. -->
        <div v-if="isToolProviderForm" class="min-h-0 overflow-y-auto -mx-1 px-1" data-test="tool-form-scroll">
          <MCPConnectionForm
            v-if="selectedDataSource?.type === 'mcp'"
            :prefill="mcpPrefill"
            @saved="handleToolProviderSaved"
            @cancel="backToSelect"
          />
          <CustomAPIConnectionForm
            v-else-if="selectedDataSource?.type === 'custom_api'"
            :prefill="customApiPrefill"
            @saved="handleToolProviderSaved"
            @cancel="backToSelect"
          />
          <BrowserConnectionForm
            v-else-if="selectedDataSource?.type === 'browser'"
            @saved="handleToolProviderSaved"
            @cancel="backToSelect"
          />
          <IntegrationConnectionForm
            v-else-if="isGenericIntegration(selectedDataSource?.type)"
            :integration-type="selectedDataSource?.type"
            :integration-title="selectedDataSource?.title"
            @saved="handleToolProviderSaved"
            @cancel="backToSelect"
          />
        </div>
        <template v-else>
          <div class="md:grid min-h-0 overflow-y-auto md:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)] -mx-5 border-t border-gray-100 dark:border-gray-800">
            <div class="min-w-0 px-6 py-6 md:px-8 md:max-h-[65vh] md:overflow-y-auto">
              <fieldset :disabled="formState.busy || retrying || (!!createdConnection && indexingState?.status !== 'failed')" class="min-w-0">
                <ConnectForm
                  ref="connectionForm"
                  embedded
                  :read-only="!!createdConnection && indexingState?.status !== 'failed'"
                  @state="formState = $event"
                  @success="handleConnectionSuccess"
                  :initialType="selectedDataSource?.type"
                  :initialName="selectedDataSource?.title"
                  :connectionId="createdConnection?.id"
                  :mode="createdConnection ? 'edit' : 'create_connection_only'"
                  :allowNameEdit="true"
                  :forceShowSystemCredentials="true"
                  :showRequireUserAuthToggle="true"
                  :initialRequireUserAuth="false"
                  :showLLMToggle="false"
                  :hideHeader="true"
                />
              </fieldset>
            </div>
            <aside class="min-w-0 border-t md:border-t-0 md:border-s border-gray-100 dark:border-gray-800 px-6 py-6 md:px-8 bg-gray-50/50 dark:bg-gray-950/30" aria-live="polite" aria-atomic="false">
              <h4 class="text-sm font-medium text-gray-900 dark:text-gray-100 mb-2">{{ $t('data.setupStatus') }}</h4>
              <p v-if="!createdConnection && !formState.busy && !formState.error" class="text-sm leading-6 text-gray-500 dark:text-gray-400 mb-7">{{ $t('data.setupReadyHint') }}</p>
              <ol class="space-y-5 my-6">
                <li class="flex items-center gap-3 text-sm">
                  <UIcon :name="createdConnection ? 'i-heroicons-check-circle' : formState.busy ? 'i-heroicons-arrow-path' : 'i-heroicons-circle-stack'" class="w-5 h-5 flex-none" :class="createdConnection ? 'text-green-600' : formState.busy ? 'animate-spin text-ink-muted' : 'text-ink-muted'" />
                  <span>{{ createdConnection ? $t('data.setupSaved') : $t('data.setupConnection') }}</span>
                </li>
                <li class="flex items-center gap-3 text-sm" :class="!createdConnection ? 'text-ink-muted' : ''">
                  <UIcon :name="indexingState?.status === 'completed' ? 'i-heroicons-check-circle' : indexingState?.status === 'failed' ? 'i-heroicons-exclamation-circle' : 'i-heroicons-table-cells'" class="w-5 h-5 flex-none" :class="indexingState?.status === 'completed' ? 'text-green-600' : indexingState?.status === 'failed' ? 'text-red-600' : 'text-ink-muted'" />
                  <span>{{ selectedDataSource?.data_shape === 'tools' ? $t('data.toolsLabel') : $t('data.schemaDiscovery') }}</span>
                </li>
              </ol>
              <!-- A source that is each person's own once they sign in themselves
                   (a mailbox): offer it as a connector for everyone, like the
                   sign-in integrations do. Not shown for a shared account. -->
              <CreatePublicAgentToggle
                v-if="offersPersonalConnector && !createdConnection"
                v-model:enabled="createConnector"
                v-model:name="connectorName"
                :title="selectedDataSource?.title"
                noun="connection"
                class="mb-5"
                data-test="personal-connector-toggle"
              />
              <p v-if="formState.busy" class="text-sm text-ink-muted mb-4">{{ $t('data.setupConnecting') }}</p>
              <!-- The sentence to read; a provider's raw answer stays behind "Details". -->
              <div v-if="formState.error" role="alert" class="text-sm text-red-600 dark:text-red-400 break-words mb-4" data-testid="connection-error">
                <p class="whitespace-pre-wrap">{{ shownError.summary }}</p>
                <details v-if="shownError.details" class="mt-2 text-xs text-ink-muted">
                  <summary class="cursor-pointer select-none hover:text-ink-2">{{ $t('agentsPage.details') }}</summary>
                  <pre class="mt-1.5 max-h-40 overflow-auto whitespace-pre-wrap break-all rounded-md bg-surface-muted p-2 text-2xs">{{ shownError.details }}</pre>
                </details>
              </div>
              <p v-if="createdConnection && indexingState?.status === 'failed'" class="text-sm text-ink-muted mb-3">{{ $t('data.setupSavedDiscoveryFailed') }}</p>
              <div v-if="formState.warning" role="status" class="text-sm text-amber-700 dark:text-amber-400 break-words whitespace-pre-wrap mb-4">{{ formState.warning }}</div>
              <p v-if="retestResult" role="status" class="text-sm whitespace-pre-wrap break-words mb-4" :class="retestResult.success ? 'text-green-600' : 'text-red-600'">{{ retestResult.message }}</p>
              <ConnectionIndexingProgress v-if="createdConnection" :indexing="indexingState" :show-logs="true" allow-cancel :cancelling="stoppingIndexing" @cancel="stopIndexing" />
              <ConnectionScheduleSettings v-if="createdConnection" :connection="createdConnection" />
          <ConnectionMonitoringSettings v-if="createdConnection" :connection="createdConnection" />
            </aside>
          </div>
          <div class="flex shrink-0 justify-end gap-3 border-t border-gray-100 dark:border-gray-800 pt-4">
            <button v-if="createdConnection && indexingState?.status === 'completed'" type="button" class="border border-gray-300 dark:border-gray-600 text-gray-600 dark:text-gray-300 text-xs font-medium py-1.5 px-3 rounded hover:bg-gray-50 dark:hover:bg-gray-800 disabled:opacity-50 flex items-center gap-2" :disabled="retesting" @click="testAgain">
              <Spinner v-if="retesting" class="w-4 h-4" />
              {{ retesting ? $t('data.testing') : $t('data.testAgain') }}
            </button>
            <button type="button" class="bg-blue-600 hover:bg-blue-700 text-white text-xs font-medium py-1.5 px-3 rounded disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-2" :disabled="formState.busy || retrying || (!!createdConnection && !isIndexingTerminal)" @click="primaryAction">
              <Spinner v-if="formState.busy || retrying || (!!createdConnection && !isIndexingTerminal)" class="w-4 h-4" />
              {{ formState.busy ? $t('data.setupConnecting') : createdConnection && !isIndexingTerminal ? $t('data.indexing') : indexingState?.status === 'failed' ? $t('data.retry') : createdConnection ? $t('data.setupDone') : $t('data.connect') }}
            </button>
          </div>
        </template>
      </div>

    </div>
  </UModal>

  <!-- Unsaved-changes confirmation, shown when the user closes the modal
       (outside click, Esc, or X) while the connection form has input. -->
  <UModal v-model="showDiscardConfirm" :ui="{ width: 'sm:max-w-sm' }">
    <UCard>
      <template #header>
        <h3 class="text-lg font-semibold">{{ $t('data.discardTitle') }}</h3>
      </template>

      <p class="text-sm text-gray-600 dark:text-gray-400">
        {{ $t('data.discardBody') }}
      </p>

      <template #footer>
        <div class="flex justify-end gap-2">
          <UButton color="gray" variant="ghost" @click="showDiscardConfirm = false">{{ $t('data.discardCancel') }}</UButton>
          <UButton color="red" @click="closeModal">{{ $t('data.discardConfirm') }}</UButton>
        </div>
      </template>
    </UCard>
  </UModal>
</template>

<script setup lang="ts">
import { readableConnectionError } from '~/utils/connectionError'
import Spinner from '~/components/Spinner.vue'
import ConnectForm from '~/components/datasources/ConnectForm.vue'
import ConnectionIndexingProgress from '~/components/ConnectionIndexingProgress.vue'
import MCPConnectionForm from '~/components/MCPConnectionForm.vue'
import CustomAPIConnectionForm from '~/components/CustomAPIConnectionForm.vue'
import IntegrationConnectionForm from '~/components/IntegrationConnectionForm.vue'
import BrowserConnectionForm from '~/components/BrowserConnectionForm.vue'
import { useEnterprise } from '~/ee/composables/useEnterprise'
import { isIndexingActive, stopConnectionIndexing, type ConnectionIndexing } from '~/composables/useConnectionStatus'
import { searchAliases } from '~/composables/useDataSourcePicker'

const props = defineProps<{
  modelValue: boolean
  initialSelectedType?: string
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', value: boolean): void
  (e: 'created', connection: any): void
}>()

// Every close path (outside click, Esc, X buttons) funnels through this
// setter. If the connection form has unsaved input, hold the modal open and
// ask for confirmation instead; `closeModal()` bypasses the check.
const isOpen = computed({
  get: () => props.modelValue,
  set: (value) => {
    if (!value && step.value !== 'select' && formDirty.value) {
      showDiscardConfirm.value = true
      return
    }
    emit('update:modelValue', value)
  }
})

function closeModal() {
  showDiscardConfirm.value = false
  emit('update:modelValue', false)
}

const { isLicensed } = useEnterprise()
const { t } = useI18n()
const toast = useToast()

// State
const step = ref<'select' | 'form' | 'indexing'>('select')
const searchQuery = ref('')
const dataSources = ref<any[]>([])
const demos = ref<any[]>([])
const loadingDataSources = ref(true)
const selectedDataSource = ref<any>(null)
// Curated connector catalog (Notion, Linear, …) — named one-click tiles that
// prefill the MCP form. Populated from GET /connectors/catalog.
const catalog = ref<any[]>([])
// Curated Custom API presets (X Write, …) from GET /connectors/custom-api-presets.
const customApiCatalog = ref<any[]>([])
// Prefill passed to MCPConnectionForm when a catalog tile is chosen.
const mcpPrefill = ref<any | null>(null)
// Prefill passed to CustomAPIConnectionForm when a Custom API preset is chosen.
const customApiPrefill = ref<any | null>(null)
const installingDemo = ref<string | null>(null)
const createdConnection = ref<any | null>(null)
const createdEmitted = ref(false)
function notifyCreated() {
  if (createdConnection.value && !createdEmitted.value) {
    createdEmitted.value = true
    emit('created', createdConnection.value)
  }
}
const indexingState = ref<ConnectionIndexing | null>(null)
// The creator of a connection manages it, so they may stop its first index.
const stoppingIndexing = ref(false)
async function stopIndexing() {
  const id = createdConnection.value?.id
  if (!id || stoppingIndexing.value) return
  stoppingIndexing.value = true
  try {
    const row = await stopConnectionIndexing(String(id), 'org')
    if (row) indexingState.value = row
  } catch (e: any) {
    toast.add({ title: t('data.stopFailed'), description: e?.data?.detail || String(e), color: 'red' })
  } finally {
    stoppingIndexing.value = false
  }
}
const retrying = ref(false)
const retesting = ref(false)
const retestResult = ref<{ success: boolean; message: string } | null>(null)
let retestSession = 0
async function testAgain() {
  const id = createdConnection.value?.id
  if (!id || retesting.value) return
  const session = ++retestSession
  retesting.value = true
  retestResult.value = null
  try {
    const { data, error } = await useMyFetch(`/connections/${id}/test`, { method: 'POST' })
    if (session !== retestSession) return
    const result = data.value as any
    retestResult.value = {
      success: !error.value && !!result?.success,
      message: result?.message || t(error.value ? 'data.requestFailed' : result?.success ? 'data.connectionSuccessful' : 'data.connectionFailed'),
    }
  } catch {
    if (session === retestSession) retestResult.value = { success: false, message: t('data.requestFailed') }
  } finally {
    if (session === retestSession) retesting.value = false
  }
}
const connectionForm = ref<InstanceType<typeof ConnectForm> | null>(null)
const formState = ref<{ busy: boolean; error: string; warning: string; requireUserAuth?: boolean }>({ busy: false, error: '', warning: '' })
const shownError = computed(() => readableConnectionError(formState.value.error))
// Personal-connector types (registry `personal_connector`) with "each user
// signs in" switched on: also create the org-wide connector for it.
const createConnector = ref(true)
const connectorName = ref('')
const offersPersonalConnector = computed(() =>
  !!selectedDataSource.value?.personal_connector && !!formState.value.requireUserAuth)

async function createPersonalConnector(connection: any) {
  const title = selectedDataSource.value?.title
  try {
    const { error } = await createPublicAgent(connection.id, {
      name: connectorName.value || connection.name || title,
      type: connection.type,
      authModes: connection.allowed_user_auth_modes,
    })
    if (error.value) throw error.value
    toast.add({
      title: t('data.integrationReady'),
      description: t('data.integrationReadyDesc', { name: connection.name || title }),
      color: 'green',
    })
  } catch (e: any) {
    // The connection itself was saved; only the connector failed (e.g. a duplicate name).
    toast.add({ title: t('data.integrationAgentFailed'), description: e?.data?.detail || String(e), color: 'yellow' })
  }
}
function primaryAction() {
  if (createdConnection.value && indexingState.value?.status !== 'failed') finishConnect()
  else connectionForm.value?.connect()
}
// True once the user typed/changed anything in the step-2 connection form.
// Prefills alone don't mark dirty — only real user input does.
const formDirty = ref(false)
const showDiscardConfirm = ref(false)
// The question "discard what you typed?" is only true while there is
// something unsaved. If the save lands while it is being asked (the user
// pressed Escape mid-connect), it no longer applies: take it away.
watch(() => formDirty.value, (dirty) => { if (!dirty) showDiscardConfirm.value = false })
let pollTimer: ReturnType<typeof setTimeout> | null = null
const POLL_INTERVAL_MS = 2000

const isIndexingTerminal = computed(() =>
    !!indexingState.value && !isIndexingActive(indexingState.value)
)

// Computed
const uninstalledDemos = computed(() => (demos.value || []).filter((demo: any) => !demo.installed))

// Check if data source requires enterprise license
const isLocked = (ds: any) => ds.requires_license === 'enterprise' && !isLicensed.value

// Ordered domain categories rendered as sections in the picker. `custom`
// (raw MCP / Custom API) is intentionally NOT here — those pin to the frozen
// footer instead of scrolling as a category.
const CATEGORY_ORDER: { key: string; label: string }[] = [
  { key: 'databases', label: 'data.catDatabases' },
  { key: 'bi', label: 'data.catBi' },
  { key: 'infra', label: 'data.catInfra' },
  { key: 'services', label: 'data.catServices' },
  { key: 'dev', label: 'data.catDev' },
  { key: 'files', label: 'data.catFiles' },
]

// Normalize both data streams (registry data sources + MCP catalog presets)
// into one tile shape so a category can hold both. `isMcp` drives the badge;
// presets always carry it, and any registry entry of type `mcp` would too.
const allTiles = computed(() => {
  const dsTiles = (dataSources.value || [])
    .filter((d: any) => (d.category || 'databases') !== 'custom')
    .map((d: any) => ({
      id: `ds-${d.type}`,
      kind: 'ds' as const,
      title: d.title,
      category: d.category || 'databases',
      iconType: d.type,
      connectorKey: d.connector_key,
      isMcp: d.type === 'mcp',
      locked: isLocked(d),
      searchText: `${d.title || ''} ${d.type || ''} ${searchAliases(d.type).join(' ')}`.toLowerCase(),
      raw: d,
    }))
  const presetTiles = (catalog.value || []).map((c: any) => ({
    id: `preset-${c.key}`,
    kind: 'preset' as const,
    title: c.title,
    category: c.category || 'services',
    iconType: 'mcp',
    connectorKey: c.key,
    isMcp: true,
    locked: false,
    searchText: `${c.title || ''} ${c.key || ''}`.toLowerCase(),
    raw: c,
  }))
  const customApiTiles = (customApiCatalog.value || []).map((c: any) => ({
    id: `capi-${c.key}`,
    kind: 'custom_api_preset' as const,
    title: c.title,
    category: c.category || 'services',
    iconType: 'custom_api',
    connectorKey: c.key,
    isMcp: false,
    locked: false,
    searchText: `${c.title || ''} ${c.key || ''}`.toLowerCase(),
    raw: c,
  }))
  return [...dsTiles, ...presetTiles, ...customApiTiles]
})

const filteredTiles = computed(() => {
  const q = searchQuery.value.trim().toLowerCase()
  if (!q) return allTiles.value
  return allTiles.value.filter((t: any) => t.searchText.includes(q))
})

// Active category filter chip. 'all' shows every section; a specific key
// narrows to one category. Typing in search resets to 'all' (search is global).
const activeCategory = ref('all')
watch(searchQuery, () => { activeCategory.value = 'all' })

// Chips = "All" + each category that has at least one (search-filtered) tile.
const categoryChips = computed(() => {
  const present = new Set(filteredTiles.value.map((t: any) => t.category))
  return [
    { key: 'all', label: 'data.catAll' },
    ...CATEGORY_ORDER.filter((c) => present.has(c.key)),
  ]
})

// Non-empty category groups in display order, narrowed by the active chip.
const groupedCategories = computed(() =>
  CATEGORY_ORDER
    .filter((c) => activeCategory.value === 'all' || c.key === activeCategory.value)
    .map((c) => ({ ...c, tiles: filteredTiles.value.filter((t: any) => t.category === c.key) }))
    .filter((g) => g.tiles.length > 0)
)

// Generic escape hatches for the frozen footer (raw MCP + Custom API).
const customEntries = computed(() =>
  (dataSources.value || []).filter((d: any) => (d.category || '') === 'custom')
)

function onTileClick(tile: any) {
  if (tile.locked) return
  if (tile.kind === 'preset') selectCatalogEntry(tile.raw)
  else if (tile.kind === 'custom_api_preset') selectCustomApiPreset(tile.raw)
  else selectType(tile.raw)
}

// Fetch available data sources and demos
async function fetchDataSources() {
  loadingDataSources.value = true
  try {
    const [availableRes, demosRes, catalogRes, customApiRes] = await Promise.all([
      useMyFetch('/available_data_sources', { method: 'GET' }),
      useMyFetch('/data_sources/demos', { method: 'GET' }),
      useMyFetch('/connectors/catalog', { method: 'GET' }),
      useMyFetch('/connectors/custom-api-presets', { method: 'GET' })
    ])
    if (availableRes.data.value) {
      dataSources.value = availableRes.data.value as any[]
    }
    if (demosRes.data.value) {
      demos.value = demosRes.data.value as any[]
    }
    if (catalogRes.data.value) {
      catalog.value = catalogRes.data.value as any[]
    }
    if (customApiRes.data.value) {
      customApiCatalog.value = customApiRes.data.value as any[]
    }
  } finally {
    loadingDataSources.value = false
  }
}

// Install a demo data source
async function handleInstallDemo(demoId: string) {
  installingDemo.value = demoId
  try {
    const response = await useMyFetch(`/data_sources/demos/${demoId}`, { method: 'POST' })
    const result = response.data.value as any
    const demoName = demos.value.find(d => d.id === demoId)?.name || t('data.sampleDataFallback')
    if (result?.success) {
      toast.add({
        title: t('data.sampleAdded'),
        description: t('data.sampleAddedNamed', { name: demoName }),
        icon: 'i-heroicons-check-circle',
        color: 'green'
      })
      emit('created', { id: result.data_source_id, isDemo: true })
      closeModal()
    } else {
      toast.add({
        title: t('data.sampleFailed'),
        description: t('data.sampleFailedNamed', { name: demoName }),
        color: 'red'
      })
    }
  } finally {
    installingDemo.value = null
  }
}

// Form routing is driven by the registry's `ui_form` field. Independent of
// is_connection — e.g., OneDrive is a data-source-shape connection
// (catalog_ownership=per_user) but uses the lean integration form.
function uiFormFor(type: string | undefined): string {
  if (!type) return 'data_source'
  const entry = dataSources.value.find((d: any) => d.type === type)
  return entry?.ui_form || 'data_source'
}
function isGenericIntegration(type: string | undefined): boolean {
  return uiFormFor(type) === 'integration'
}
const isToolProviderForm = computed(() => {
  const t = selectedDataSource.value?.type
  return t === 'mcp' || t === 'custom_api' || t === 'browser' || isGenericIntegration(t)
})

// Connections that should skip the schema-indexing step on save. Anything
// without an admin-side catalog (tool providers + per-user catalogs).
const SKIP_INDEXING_TYPES = computed(() =>
  dataSources.value.filter((d: any) =>
    d.catalog_ownership === 'none' || d.catalog_ownership === 'per_user'
  )
)

function selectType(ds: any) {
  selectedDataSource.value = ds
  mcpPrefill.value = null
  customApiPrefill.value = null
  formDirty.value = false
  step.value = 'form'
}

// A catalog tile opens the MCP form prefilled (server URL + DCR/OAuth) so the
// user just clicks Connect. Rendered as the "mcp" form with provider branding.
function selectCatalogEntry(entry: any) {
  // Catalog auth → MCP form auth_type. In the catalog, auth="oauth" means
  // per-user OAuth via Dynamic Client Registration (no admin setup) — the form
  // calls that "dcr". oauth_app needs an admin-registered client; bearer is a
  // token; basic is an email/username + API token (e.g. Bitbucket).
  const isDcr = entry.auth === 'oauth'
  const authType = isDcr ? 'dcr' : (['oauth_app', 'basic', 'none'].includes(entry.auth) ? entry.auth : 'bearer')
  selectedDataSource.value = {
    type: 'mcp',
    title: entry.title,
    connector_key: entry.key,
    is_dcr: isDcr,
  }
  mcpPrefill.value = {
    name: entry.title,
    server_url: entry.server_url,
    transport: entry.transport === 'sse' ? 'sse' : 'streamable_http',
    auth_type: authType,
    // Preset form spec: gate the auth dropdown, pre-fill provider OAuth constants,
    // and show the connector overview (description + sample tools).
    allowed_auth: entry.allowed_auth || null,
    oauth_defaults: entry.oauth_defaults || null,
    description: entry.description || '',
    sample_tools: entry.sample_tools || null,
    key: entry.key,
    setup_guide: entry.setup_guide || null,
  }
  formDirty.value = false
  step.value = 'form'
}

// A Custom API preset (X Write, …) opens the Custom API form prefilled with the
// base URL, endpoints, and OAuth constants — the admin only adds client id/secret.
function selectCustomApiPreset(entry: any) {
  selectedDataSource.value = {
    type: 'custom_api',
    title: entry.title,
    connector_key: entry.key,
  }
  customApiPrefill.value = {
    name: entry.title,
    base_url: entry.base_url,
    auth: entry.auth || 'oauth_app',
    headers: entry.headers || {},
    endpoints: entry.endpoints || [],
    oauth_defaults: entry.oauth_defaults || null,
    description: entry.description || '',
  }
  formDirty.value = false
  step.value = 'form'
}

function handleToolProviderSaved(connection: any) {
  createdConnection.value = connection
  toast.add({
    title: t('data.connectionCreated'),
    description: t('data.connectionCreatedDesc', { name: connection?.name || t('data.connectionFallback') }),
    icon: 'i-heroicons-check-circle',
    color: 'green',
  })
  notifyCreated()
  closeModal()
}

function backToSelect() {
  selectedDataSource.value = null
  mcpPrefill.value = null
  customApiPrefill.value = null
  formDirty.value = false
  createConnector.value = true
  connectorName.value = ''
  step.value = 'select'
}

function handleConnectionSuccess(connection: any) {
  // First save of a personal-connector type with "each user signs in" on:
  // also create the org-wide connector. Before the branches below, because
  // live sources skip indexing and return early.
  if (!createdConnection.value && offersPersonalConnector.value && createConnector.value
      && (connection?.auth_policy ?? 'user_required') === 'user_required') {
    createPersonalConnector(connection)
  }
  // Tool-provider connections (OneDrive, Google Drive, etc.) have no schema
  // to index — close the modal as soon as the save succeeds, same as MCP.
  if (SKIP_INDEXING_TYPES.value.some((t: any) => t.type === connection?.type)) {
    handleToolProviderSaved(connection)
    return
  }
  if (createdConnection.value) {
    formDirty.value = false
    createdConnection.value = connection
    retryIndexing()
    return
  }
  formDirty.value = false
  // Stash the created connection and switch to the indexing step. We do NOT
  // close the modal — the form stays mounted while discovery runs.
  createdConnection.value = connection
  // Some create endpoints inline a starter `indexing` payload; otherwise
  // we fetch on first poll.
  indexingState.value = (connection?.indexing as ConnectionIndexing) || null
  step.value = 'indexing'
  startPolling()
}

let pollGeneration = 0
function startPolling() {
  stopPolling()
  const generation = pollGeneration
  const id = createdConnection.value?.id
  if (!id) return
  const poll = async () => {
    try {
      const { data } = await useMyFetch(`/connections/${id}/indexing`, { method: 'GET' })
      if (generation !== pollGeneration || !isOpen.value) return
      if (data.value) indexingState.value = data.value as ConnectionIndexing
    } catch { /* Keep the last known state and retry transient failures. */ }
    if (generation === pollGeneration && isOpen.value && (!indexingState.value || isIndexingActive(indexingState.value))) {
      pollTimer = setTimeout(poll, POLL_INTERVAL_MS)
    }
  }
  poll()
}

function stopPolling() {
  pollGeneration++
  if (pollTimer) clearTimeout(pollTimer)
  pollTimer = null
}

async function retryIndexing() {
  const id = createdConnection.value?.id
  if (!id || retrying.value) return
  retrying.value = true
  stopPolling()
  formState.value.error = ''
  try {
    const { data, error } = await useMyFetch(`/connections/${id}/reindex`, { method: 'POST' })
    if (error.value) throw error.value
    const result = (data as any).value
    if (result?.indexing) {
      indexingState.value = result.indexing as ConnectionIndexing
    }
    startPolling()
  } catch (error: any) {
    formState.value.error = error?.data?.detail || t('data.requestFailed')
  } finally {
    retrying.value = false
  }
}

function finishConnect() {
  // Done is enabled only at terminal state. Emit `created`
  // here (not on initial success) so the parent only refreshes once
  // schema is in place.
  if (createdConnection.value) {
    notifyCreated()
    if (indexingState.value?.status === 'completed') {
      toast.add({
        title: t('data.connectionCreated'),
        description: t('data.connectionCreatedDesc', { name: createdConnection.value?.name || t('data.connectionFallback') }),
        icon: 'i-heroicons-check-circle',
        color: 'green',
      })
    }
  }
  closeModal()
}

function reset() {
  retestSession++
  retesting.value = false
  retestResult.value = null
  formState.value = { busy: false, error: '', warning: '' }
  step.value = 'select'
  searchQuery.value = ''
  activeCategory.value = 'all'
  selectedDataSource.value = null
  mcpPrefill.value = null
  customApiPrefill.value = null
  createdConnection.value = null
  createdEmitted.value = false
  indexingState.value = null
  retrying.value = false
  formDirty.value = false
  showDiscardConfirm.value = false
  stopPolling()
}

onBeforeUnmount(() => stopPolling())
watch(isOpen, (val) => {
  if (!val) {
    stopPolling()
    // X/Escape can close a saved connection while discovery continues.
    // Refresh the caller once, just as Done does.
    notifyCreated()
  }
})

// Reset state when modal opens
watch(isOpen, async (val) => {
  if (val) {
    reset()
    await fetchDataSources()

    // If initial type provided, auto-select it
    if (props.initialSelectedType) {
      const ds = dataSources.value.find((d: any) => d.type === props.initialSelectedType)
      if (ds) {
        selectType(ds)
      }
    }
  }
})
</script>
