<template>
  <!-- The dialog panel itself is transparent and a fixed 4xl wide; the visible
       card inside it sets the width per step. Switching the panel's own width
       class while the dialog is open re-mounts the headlessui panel
       mid-transition and strands it at opacity-0. -->
  <UModal v-model="isOpen" :ui="modalUi">
    <div
      class="add-connection-card pointer-events-auto mx-auto flex max-h-[calc(100dvh-5rem)] w-full flex-col overflow-hidden rounded-xl bg-surface text-start shadow-xl ring-1 ring-line"
      :class="cardWidth"
      :data-step="step"
      data-testid="add-connection-card"
    >
      <!-- Step 1: pick a connection type -->
      <div v-if="step === 'select'" class="add-connection-view flex min-h-0 flex-col p-5">
        <div class="mb-4 flex shrink-0 items-center justify-between">
          <h3 class="text-lg font-semibold text-ink">{{ $t('data.addConnection') }}</h3>
          <button type="button" :aria-label="$t('common.close')" class="-me-1 flex h-8 w-8 items-center justify-center rounded-md text-ink-muted hover:bg-surface-subtle hover:text-ink" @click="isOpen = false">
            <UIcon name="heroicons-x-mark" class="h-5 w-5" />
          </button>
        </div>
        <p class="mb-4 shrink-0 text-sm text-ink-muted">{{ $t('data.selectTypeHint') }}</p>

        <div class="mb-3 shrink-0">
          <UInput
            v-model="searchQuery"
            :placeholder="$t('data.searchSources')"
            icon="i-heroicons-magnifying-glass"
            size="sm"
            autofocus
          />
        </div>

        <!-- Category filter chips -->
        <div v-if="!loadingDataSources && categoryChips.length > 1" class="mb-4 flex shrink-0 flex-wrap gap-1.5">
          <button
            v-for="chip in categoryChips"
            :key="chip.key"
            type="button"
            :aria-pressed="activeCategory === chip.key"
            @click="activeCategory = chip.key"
            :class="[
              'rounded-full border px-2.5 py-1 text-xs transition-colors',
              activeCategory === chip.key
                ? 'border-blue-300 bg-blue-50 font-medium text-blue-700 dark:border-blue-800 dark:bg-blue-950 dark:text-blue-300'
                : 'border-line bg-surface text-ink-muted hover:border-line-strong hover:bg-surface-subtle hover:text-ink'
            ]"
          >
            {{ chip.key === 'all' ? $t('data.catAll') : $t(chip.label) }}
          </button>
        </div>

        <div v-if="loadingDataSources" class="flex items-center justify-center py-12">
          <Spinner class="h-4 w-4 text-ink-muted" />
        </div>

        <!-- Scrollable region: connections grouped by category. MCP-backed
             presets (Notion, Sentry…) live inside their domain category with an
             "MCP" badge rather than a transport-named section. -->
        <div v-else class="-mx-1 min-h-0 flex-1 overflow-y-auto px-1 sm:max-h-[340px]">
          <div v-for="group in groupedCategories" :key="group.key" class="mb-5">
            <div v-if="activeCategory === 'all'" class="mb-2 text-xs font-medium text-ink-muted">{{ $t(group.label) }}</div>
            <div class="grid grid-cols-3 gap-2 sm:grid-cols-4 sm:gap-3 lg:grid-cols-5">
              <button
                v-for="tile in group.tiles"
                :key="tile.id"
                type="button"
                :disabled="tile.locked"
                :data-testid="`add-connection-tile-${tile.id}`"
                @click="onTileClick(tile)"
                :class="[
                  'group w-full rounded-lg border bg-surface p-3 transition-colors',
                  tile.locked
                    ? 'cursor-not-allowed border-line opacity-60'
                    : 'border-line hover:border-blue-300 hover:bg-surface-subtle dark:hover:border-blue-800'
                ]"
              >
                <div class="flex flex-col items-center text-center">
                  <div class="relative p-1">
                    <DataSourceIcon class="h-6" :type="tile.iconType" :connector-key="tile.connectorKey" />
                    <div v-if="tile.locked" class="absolute -end-1 -top-1">
                      <UIcon name="i-heroicons-lock-closed-solid" class="h-3 w-3 text-ink-muted" />
                    </div>
                  </div>
                  <div class="mt-1 break-words text-xs text-ink-2">{{ tile.title }}</div>
                  <div v-if="tile.isMcp || tile.locked" class="mt-1 flex items-center justify-center gap-1">
                    <span v-if="tile.isMcp" class="rounded bg-blue-100 px-1.5 py-0.5 text-2xs font-medium uppercase tracking-wide text-blue-600 dark:bg-blue-950 dark:text-blue-300">
                      {{ $t('data.mcpBadge') }}
                    </span>
                    <span v-if="tile.locked" class="rounded bg-purple-100 px-1.5 py-0.5 text-2xs font-medium uppercase tracking-wide text-purple-600 dark:bg-purple-950 dark:text-purple-300">
                      {{ $t('data.enterprise') }}
                    </span>
                  </div>
                </div>
              </button>
            </div>
          </div>

          <div v-if="groupedCategories.length === 0" class="py-8 text-center text-sm text-ink-muted">
            {{ $t('data.noSourcesFound', { query: searchQuery }) }}
          </div>
        </div>

        <!-- Frozen footer: Custom Connectors (raw MCP / Custom API escape
             hatches) on the left, Sample databases on the right. -->
        <div
          v-if="!loadingDataSources && (uninstalledDemos.length > 0 || customEntries.length > 0)"
          class="mt-3 flex shrink-0 flex-wrap items-start justify-between gap-x-6 gap-y-3 border-t border-line pt-3"
        >
          <div v-if="customEntries.length > 0">
            <div class="mb-2 text-xs font-medium text-ink-muted">{{ $t('data.customSection') }}</div>
            <div class="flex flex-wrap gap-2">
              <button
                v-for="entry in customEntries"
                :key="`custom-${entry.type}`"
                type="button"
                :data-testid="`add-connection-custom-${entry.type}`"
                @click="selectType(entry)"
                class="inline-flex items-center gap-1.5 rounded-lg border border-line bg-surface px-2.5 py-1 text-xs text-ink-2 transition-colors hover:border-blue-300 hover:bg-surface-subtle dark:hover:border-blue-800"
              >
                <DataSourceIcon class="h-4" :type="entry.type" />
                {{ entry.title }}
              </button>
            </div>
          </div>
          <div v-else></div>

          <div v-if="uninstalledDemos.length > 0" class="ms-auto text-end">
            <div class="mb-2 text-xs font-medium text-ink-muted">{{ $t('data.sampleSection') }}</div>
            <div class="flex flex-wrap justify-end gap-2">
              <button
                v-for="demo in uninstalledDemos"
                :key="`demo-${demo.id}`"
                @click="handleInstallDemo(demo.id)"
                :data-testid="`add-connection-demo-${demo.id}`"
                :disabled="installingDemo === demo.id"
                class="inline-flex items-center gap-1.5 rounded-full border border-line bg-surface px-2.5 py-1 text-xs text-ink-2 transition-colors hover:border-line-strong hover:bg-surface-subtle disabled:cursor-not-allowed disabled:opacity-50"
              >
                <Spinner v-if="installingDemo === demo.id" class="h-3 w-3" />
                <DataSourceIcon v-else class="h-4" :type="demo.type" />
                {{ demo.name }}
                <span class="rounded bg-purple-100 px-1 py-0.5 text-2xs font-medium uppercase tracking-wide text-purple-600 dark:bg-purple-950 dark:text-purple-300">{{ $t('data.sampleTag') }}</span>
              </button>
            </div>
          </div>
        </div>
      </div>

      <!-- Step 2: what this connection is, before its form -->
      <ConnectionAbout
        v-else-if="step === 'about' && aboutEntry"
        class="add-connection-view"
        :entry="aboutEntry"
        :registry="registryByType"
        @connect="openForm"
        @back="backToSelect"
        @close="isOpen = false"
      />

      <!-- Step 3: the form. Stays mounted while step 4 shows, so a failed
           discovery can come back to the same values. Capture-phase
           input/change listeners mark it dirty so closing asks first. -->
      <div
        v-if="step === 'form' || step === 'setup'"
        v-show="step === 'form'"
        class="add-connection-view flex min-h-0 flex-1 flex-col"
        data-testid="add-connection-form"
        @input.capture="formDirty = true"
        @change.capture="formDirty = true"
      >
        <div class="flex shrink-0 items-center gap-2.5 border-b border-line px-4 py-3 sm:px-5">
          <button type="button" :aria-label="$t('common.back')" :disabled="formState.busy" class="-ms-1 flex h-8 w-8 flex-none items-center justify-center rounded-md text-ink-muted hover:bg-surface-subtle hover:text-ink disabled:opacity-50" data-testid="add-connection-form-back" @click="backFromForm">
            <UIcon name="heroicons-chevron-left" class="h-5 w-5 rtl:rotate-180" />
          </button>
          <div class="flex h-7 w-7 flex-none items-center justify-center rounded-md border border-line bg-surface">
            <DataSourceIcon :type="selectedDataSource?.type" :connector-key="selectedDataSource?.connector_key" class="h-4 max-w-4" />
          </div>
          <h3 class="min-w-0 truncate text-base font-semibold text-ink">{{ selectedDataSource?.title }}</h3>
          <span class="hidden flex-none text-sm text-ink-muted sm:inline">{{ createdConnection ? $t('data.editSettings') : $t('data.formNewConnection') }}</span>
          <button type="button" :aria-label="$t('common.close')" class="-me-1 ms-auto flex h-8 w-8 flex-none items-center justify-center rounded-md text-ink-muted hover:bg-surface-subtle hover:text-ink" @click="isOpen = false">
            <UIcon name="heroicons-x-mark" class="h-5 w-5" />
          </button>
        </div>

        <div ref="formBody" class="add-connection-body min-h-0 flex-1 overflow-y-auto px-5 pt-5 sm:px-10 sm:pt-6" :class="isToolProviderForm ? 'pb-0' : 'pb-5 sm:pb-6'" data-test="tool-form-scroll">
          <!-- What the check said. The message is the source's own text: there
               is no field or cause to point at, so it is shown as it came. -->
          <div
            v-if="formState.error"
            role="alert"
            class="mb-5 rounded-lg border border-red-200 bg-red-50 px-4 py-3 dark:border-red-900 dark:bg-red-950/40"
            data-testid="add-connection-error"
          >
            <div class="flex items-center justify-between gap-3">
              <div class="text-sm font-semibold text-red-700 dark:text-red-300">{{ $t('data.connectionFailed') }}</div>
              <UButton color="white" size="2xs" class="flex-none" @click="copyError">{{ errorCopied ? $t('data.setupGuideCopied') : $t('data.setupGuideCopy') }}</UButton>
            </div>
            <!-- The source's own words. Where a provider answered with a JSON
                 body, its sentence shows and the full answer stays one click away. -->
            <div class="mt-1.5 max-h-40 overflow-y-auto whitespace-pre-wrap break-words font-mono text-xs leading-5 text-red-800 dark:text-red-200" data-testid="connection-error">{{ shownError.summary }}</div>
            <details v-if="shownError.details" class="mt-1.5 text-xs text-red-700 dark:text-red-300">
              <summary class="cursor-pointer select-none">{{ $t('agentsPage.details') }}</summary>
              <pre class="mt-1.5 max-h-40 overflow-auto whitespace-pre-wrap break-all font-mono text-2xs leading-4 text-red-800 dark:text-red-200">{{ shownError.details }}</pre>
            </details>
            <div v-if="!createdConnection" class="mt-1.5 text-xs text-red-700 dark:text-red-300">{{ $t('data.formNothingSaved') }}</div>
          </div>
          <div v-else-if="formState.warning" role="status" class="mb-5 whitespace-pre-wrap break-words rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm leading-6 text-amber-800 dark:border-amber-900 dark:bg-amber-950/40 dark:text-amber-200" data-testid="add-connection-warning">{{ formState.warning }}</div>
          <div v-else-if="formState.message && !formState.busy" role="status" class="mb-5 flex items-start gap-2 whitespace-pre-wrap break-words rounded-lg border border-green-200 bg-green-50 px-4 py-3 text-sm leading-6 text-green-800 dark:border-green-900 dark:bg-green-950/40 dark:text-green-200" data-testid="add-connection-test-ok">
            <UIcon name="i-heroicons-check" class="mt-1 h-4 w-4 flex-none" />
            <span class="min-w-0">{{ formState.message }}</span>
          </div>

          <div v-if="isToolProviderForm" class="connection-tool-form">
            <MCPConnectionForm
              v-if="selectedDataSource?.type === 'mcp'"
              :prefill="mcpPrefill"
              @saved="handleFormSaved"
              @cancel="backFromForm"
            />
            <CustomAPIConnectionForm
              v-else-if="selectedDataSource?.type === 'custom_api'"
              :prefill="customApiPrefill"
              @saved="handleFormSaved"
              @cancel="backFromForm"
            />
            <BrowserConnectionForm
              v-else-if="selectedDataSource?.type === 'browser'"
              @saved="handleFormSaved"
              @cancel="backFromForm"
            />
            <IntegrationConnectionForm
              v-else-if="isGenericIntegration(selectedDataSource?.type)"
              :integration-type="selectedDataSource?.type"
              :integration-title="selectedDataSource?.title"
              @saved="handleFormSaved"
              @cancel="backFromForm"
            />
          </div>
          <template v-else>
            <fieldset :disabled="formState.busy || retrying" class="min-w-0">
              <ConnectForm
                ref="connectionForm"
                embedded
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
            <!-- A source that is each person's own once they sign in themselves
                 (a mailbox): offer it as a connector for everyone, like the
                 sign-in integrations do. Not shown for a shared account. -->
            <CreatePublicAgentToggle
              v-if="offersPersonalConnector && !createdConnection"
              v-model:enabled="createConnector"
              v-model:name="connectorName"
              :title="selectedDataSource?.title"
              noun="connection"
              class="mt-6"
              data-test="personal-connector-toggle"
            />
          </template>
        </div>

        <div v-if="!isToolProviderForm" class="flex shrink-0 flex-wrap items-center justify-end gap-x-3 gap-y-2 border-t border-line px-4 py-3 sm:px-5">
          <span class="me-auto hidden min-w-0 text-xs text-ink-muted sm:block">{{ createdConnection ? '' : $t('data.formSavedAfterCheck') }}</span>
          <UButton color="white" :loading="testing" :disabled="formState.busy" data-testid="add-connection-test" @click="testNow">{{ $t('data.testConnection') }}</UButton>
          <UButton :loading="formState.busy && !testing" :disabled="formState.busy" data-testid="add-connection-connect" @click="primaryAction">
            {{ formState.busy && !testing ? $t('data.setupConnecting') : createdConnection ? $t('data.retry') : $t('data.connect') }}
          </UButton>
        </div>
      </div>

      <!-- Step 4: what happened: it connected, what it found, its tools -->
      <div v-if="step === 'setup'" class="add-connection-view flex min-h-0 flex-1 flex-col" data-testid="add-connection-setup">
        <div class="flex shrink-0 items-center gap-2.5 border-b border-line px-4 py-3 sm:px-5">
          <div class="flex h-7 w-7 flex-none items-center justify-center rounded-md border border-line bg-surface">
            <DataSourceIcon :type="selectedDataSource?.type" :connector-key="selectedDataSource?.connector_key" class="h-4 max-w-4" />
          </div>
          <h3 class="min-w-0 truncate text-base font-semibold text-ink">{{ selectedDataSource?.title }}</h3>
          <span class="flex-none text-sm text-ink-muted" :data-outcome="setupOutcome" data-testid="add-connection-setup-state">{{ setupHeadline }}</span>
          <button type="button" :aria-label="$t('common.close')" class="-me-1 ms-auto flex h-8 w-8 flex-none items-center justify-center rounded-md text-ink-muted hover:bg-surface-subtle hover:text-ink" @click="isOpen = false">
            <UIcon name="heroicons-x-mark" class="h-5 w-5" />
          </button>
        </div>

        <div class="min-h-0 flex-1 overflow-y-auto px-5 py-5 sm:px-8">
          <ConnectionSetupStatus
            :name="createdConnection?.name"
            :summary-parts="setupSummary"
            :connected-detail="connectedDetail"
            :connected-warning="connectedWarning"
            :retest-result="retestResult"
            :show-catalog="setupShowsCatalog"
            :indexing="indexingState"
            :noun-plural="catalogNounPlural"
            :stopping="stoppingIndexing"
            :retrying="retrying"
            :retry-error="retryError"
            :can-edit="setupShowsCatalog && indexingState?.status === 'failed' && !isToolProviderForm"
            :show-tools="setupShowsTools"
            :tools="setupTools"
            @stop="stopIndexing"
            @retry="retryIndexing"
            @retry-tools="loadTools"
            @edit="step = 'form'"
          >
            <div v-if="setupShowsCatalog && createdConnection" data-testid="add-connection-settings">
              <ConnectionScheduleSettings :connection="createdConnection" />
              <ConnectionMonitoringSettings :connection="createdConnection" />
            </div>
          </ConnectionSetupStatus>
        </div>

        <div class="flex shrink-0 flex-wrap items-center justify-end gap-x-3 gap-y-2 border-t border-line px-4 py-3 sm:px-5">
          <span class="me-auto min-w-0 basis-full text-xs text-ink-muted sm:basis-0 sm:flex-1">{{ setupActive ? $t('data.setupKeepsGoing') : '' }}</span>
          <UButton v-if="setupShowsCatalog && indexingState?.status === 'completed'" color="white" :loading="retesting" data-testid="add-connection-test-again" @click="testAgain">{{ retesting ? $t('data.testing') : $t('data.testAgain') }}</UButton>
          <UButton :color="canCreateAgent ? 'white' : 'primary'" data-testid="add-connection-done" @click="finishConnect">{{ $t('data.setupDone') }}</UButton>
          <!-- Only once setup finished well: an agent built on a connection
               whose discovery failed or was stopped would have nothing to use. -->
          <UButton v-if="canCreateAgent" data-testid="add-connection-create-agent" @click="createAgentFromConnection">{{ $t('data.setupCreateAgent') }}</UButton>
        </div>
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

      <p class="text-sm text-ink-2">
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
import MCPConnectionForm from '~/components/MCPConnectionForm.vue'
import CustomAPIConnectionForm from '~/components/CustomAPIConnectionForm.vue'
import IntegrationConnectionForm from '~/components/IntegrationConnectionForm.vue'
import BrowserConnectionForm from '~/components/BrowserConnectionForm.vue'
import ConnectionAbout, { type AboutEntry } from '~/components/connections/ConnectionAbout.vue'
import ConnectionSetupStatus, { type SetupTools } from '~/components/connections/ConnectionSetupStatus.vue'
import { connectionCatalogOwnership, connectionHasTools } from '~/composables/useConnectionCapabilities'
import { tryCopyText } from '~/utils/clipboard'
import { useEnterprise } from '~/ee/composables/useEnterprise'
import { isIndexingActive, stopConnectionIndexing, type ConnectionIndexing } from '~/composables/useConnectionStatus'
import { searchAliases } from '~/composables/useDataSourcePicker'

const props = defineProps<{
  modelValue: boolean
  initialSelectedType?: string
  // Offer "Create an agent" once the connection is set up. For callers that
  // can open the agent wizard; inside the wizard itself it would loop.
  offerCreateAgent?: boolean
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', value: boolean): void
  (e: 'created', connection: any): void
  (e: 'create-agent', connection: any): void
}>()

// Every close path (outside click, Esc, X buttons) funnels through this
// setter. If the connection form has unsaved input, hold the modal open and
// ask for confirmation instead; `closeModal()` bypasses the check.
const isOpen = computed({
  get: () => props.modelValue,
  set: (value) => {
    if (!value && step.value === 'form' && formDirty.value) {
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
// select → about → form → setup. `about` is skipped when the caller names the
// type to open (initialSelectedType): that caller already chose.
const step = ref<'select' | 'about' | 'form' | 'setup'>('select')
const aboutEntry = ref<AboutEntry | null>(null)
const cameFromAbout = ref(false)

// The dialog panel is an invisible 4xl box; the card inside carries the look
// and its own width (see the template note). Clicks on the transparent part
// fall through to the backdrop and close, like any click outside a dialog.
const modalUi = {
  width: 'sm:max-w-4xl',
  background: 'bg-transparent dark:bg-transparent',
  shadow: 'shadow-none',
  ring: '',
  rounded: '',
  base: 'relative text-start flex flex-col pointer-events-none',
}
// The catalog grid and the Custom API tool editor need the room; the rest
// read better as one narrow column.
const cardWidth = computed(() => {
  if (step.value === 'select') return 'sm:max-w-4xl'
  if (step.value === 'form' && selectedDataSource.value?.type === 'custom_api') return 'sm:max-w-4xl'
  return 'sm:max-w-[45rem]'
})
const registryByType = computed<Record<string, any>>(() =>
  Object.fromEntries((dataSources.value || []).map((d: any) => [d.type, d])))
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
    // Also as a window event, like `artifact:created`: other parts of the
    // page (and tests) can follow it without being this dialog's parent.
    if (import.meta.client) window.dispatchEvent(new CustomEvent('connection:created', { detail: { id: createdConnection.value?.id } }))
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
// Why the last Retry could not start a run. Shown beside the button: the
// form's own alert is hidden while the setup screen is up.
const retryError = ref('')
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
const formBody = ref<HTMLElement | null>(null)
// "Test connection" checks without saving; the result shows above the form.
const testing = ref(false)
async function testNow() {
  if (testing.value || formState.value.busy) return
  testing.value = true
  try {
    await (connectionForm.value as any)?.test?.()
  } finally {
    testing.value = false
  }
}
const errorCopied = ref(false)
async function copyError() {
  errorCopied.value = await tryCopyText(formState.value.error)
  if (errorCopied.value) setTimeout(() => { errorCopied.value = false }, 1500)
}
const formState = ref<{ busy: boolean; error: string; warning: string; message?: string; requireUserAuth?: boolean }>({ busy: false, error: '', warning: '' })
// A result arrives while the form may be scrolled well below it: bring it
// into view, it is the answer to the button that was just pressed.
watch(() => formState.value.error || formState.value.warning, (text) => {
  if (text) nextTick(() => formBody.value?.scrollTo({ top: 0, behavior: 'smooth' }))
})
// The success text of the check that preceded saving ("Connected as …").
const connectedDetail = ref('')
// A warning the same check gave while still letting the connection be saved.
const connectedWarning = ref('')
// The sentence to read; a provider's raw answer stays behind "Details".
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
  connectionForm.value?.connect()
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

// Whether a saved connection builds a catalog now, on the admin's side: a
// database does, a tool provider does not, and a drive does only on a shared
// sign-in method. A run the save itself returned is also one to follow.
function buildsSharedCatalog(connection: any): boolean {
  if (!connection?.type) return false
  return !!connection?.indexing || connectionCatalogOwnership(connection, registryByType.value) === 'shared'
}

// A check belongs to the connector it was run for. Leaving that connector
// (back to the catalog, another tile) takes its result along.
function clearCheck() {
  formState.value = { busy: false, error: '', warning: '' }
  connectedDetail.value = ''
  connectedWarning.value = ''
  retestResult.value = null
}

function selectType(ds: any, opts: { skipAbout?: boolean } = {}) {
  clearCheck()
  selectedDataSource.value = ds
  mcpPrefill.value = null
  customApiPrefill.value = null
  formDirty.value = false
  aboutEntry.value = {
    kind: 'ds',
    uiForm: ds.ui_form || 'data_source',
    type: ds.type,
    iconType: ds.type,
    connectorKey: ds.connector_key,
    title: ds.title,
    description: ds.description,
    category: ds.category || 'databases',
    version: ds.version,
    requiresLicense: ds.requires_license,
    sampleTools: ds.sample_tools || null,
    setupGuide: ds.setup_guide || null,
  }
  cameFromAbout.value = !opts.skipAbout
  step.value = opts.skipAbout ? 'form' : 'about'
}

function openForm() {
  step.value = 'form'
}

// A catalog tile opens the MCP form prefilled (server URL + DCR/OAuth) so the
// user just clicks Connect. Rendered as the "mcp" form with provider branding.
function selectCatalogEntry(entry: any) {
  // Catalog auth → MCP form auth_type. In the catalog, auth="oauth" means
  // per-user OAuth via Dynamic Client Registration (no admin setup) — the form
  // calls that "dcr". oauth_app needs an admin-registered client; bearer is a
  // token; basic is an email/username + API token (e.g. Bitbucket).
  clearCheck()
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
    // Preset form spec: gate the auth dropdown and pre-fill provider OAuth
    // constants. The description and example tools are on the About screen.
    allowed_auth: entry.allowed_auth || null,
    oauth_defaults: entry.oauth_defaults || null,
    key: entry.key,
    setup_guide: entry.setup_guide || null,
  }
  formDirty.value = false
  aboutEntry.value = {
    kind: 'preset',
    type: 'mcp',
    iconType: 'mcp',
    connectorKey: entry.key,
    title: entry.title,
    description: entry.description || '',
    category: entry.category || 'services',
    sampleTools: entry.sample_tools || null,
    setupGuide: entry.setup_guide || null,
    allowedAuth: entry.allowed_auth || null,
    defaultAuth: entry.auth || null,
  }
  cameFromAbout.value = true
  step.value = 'about'
}

// A Custom API preset (X Write, …) opens the Custom API form prefilled with the
// base URL, endpoints, and OAuth constants — the admin only adds client id/secret.
function selectCustomApiPreset(entry: any) {
  clearCheck()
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
  }
  formDirty.value = false
  aboutEntry.value = {
    kind: 'custom_api_preset',
    type: 'custom_api',
    iconType: 'custom_api',
    connectorKey: entry.key,
    title: entry.title,
    description: entry.description || '',
    category: entry.category || 'services',
    sampleTools: (entry.endpoints || []).map((e: any) => e?.name).filter(Boolean),
    allowedAuth: [entry.auth || 'oauth_app'],
    defaultAuth: entry.auth || 'oauth_app',
  }
  cameFromAbout.value = true
  step.value = 'about'
}

// Every save lands here, whichever form made it. The setup screen follows
// what this connection builds: a shared catalog is polled until its run ends,
// tools are listed, and a connection with neither is simply connected.
// `check`: the result of the check this form ran before saving. Forms that
// save without going through `formState` have none to carry.
function enterSetup(connection: any, check: { message?: string; warning?: string } = {}) {
  createdConnection.value = connection
  formDirty.value = false
  retryError.value = ''
  connectedDetail.value = check.message || ''
  connectedWarning.value = check.warning || ''
  // Some saves return their first run; otherwise the first poll fetches it.
  indexingState.value = (connection?.indexing as ConnectionIndexing) || null
  // `created` is emitted when the dialog closes (Done, X, Escape): a caller
  // that closes the dialog on `created` would otherwise skip this screen.
  step.value = 'setup'
  if (buildsSharedCatalog(connection)) startPolling()
  else stopPolling()
  loadTools()
}

// MCP, custom API, browser and sign-in integration forms: they save on their
// own and never write `formState`.
function handleFormSaved(connection: any) {
  enterSetup(connection)
}

function backToSelect() {
  clearCheck()
  selectedDataSource.value = null
  aboutEntry.value = null
  mcpPrefill.value = null
  customApiPrefill.value = null
  formDirty.value = false
  createConnector.value = true
  connectorName.value = ''
  step.value = 'select'
}

// Back from the form: to the About screen it came from; to the setup screen
// when the form was reopened to correct a saved connection.
function backFromForm() {
  if (formState.value.busy) return
  if (createdConnection.value) { step.value = 'setup'; return }
  if (cameFromAbout.value && aboutEntry.value) { step.value = 'about'; return }
  backToSelect()
}

// ── Setup screen ────────────────────────────────────────────────────────────
const setupShowsCatalog = computed(() =>
  !!createdConnection.value && (!!indexingState.value || buildsSharedCatalog(createdConnection.value)))
const setupShowsTools = computed(() => {
  const type = createdConnection.value?.type || selectedDataSource.value?.type
  if (!type) return false
  return connectionHasTools({ type }, registryByType.value) || !!registryByType.value[type]?.sample_tools?.length
})
const setupTools = ref<SetupTools>({ state: 'idle', names: [] })
const setupActive = computed(() =>
  (setupShowsCatalog.value && (!indexingState.value || isIndexingActive(indexingState.value)))
  || (setupShowsTools.value && setupTools.value.state === 'loading'))
// How setup ended, once nothing is running. A failed or stopped discovery,
// or tools that could not be read, is not "complete".
const setupOutcome = computed<'running' | 'complete' | 'incomplete'>(() => {
  if (setupActive.value) return 'running'
  const status = indexingState.value?.status
  if (setupShowsCatalog.value && (status === 'failed' || status === 'cancelled')) return 'incomplete'
  if (setupShowsTools.value && setupTools.value.state === 'error') return 'incomplete'
  return 'complete'
})
const setupHeadline = computed(() => t({
  running: 'data.setupSettingUp', complete: 'data.setupComplete', incomplete: 'data.setupIncomplete',
}[setupOutcome.value]))
const canCreateAgent = computed(() => !!props.offerCreateAgent && setupOutcome.value === 'complete')
const catalogNounPlural = computed(() => {
  const entry = registryByType.value[createdConnection.value?.type || selectedDataSource.value?.type || '']
  if (entry?.catalog_nouns?.[1]) return String(entry.catalog_nouns[1])
  return ({ files: t('data.nounFiles'), objects: t('data.nounCollections') } as Record<string, string>)[entry?.data_shape] || t('data.nounTables')
})
const setupSummary = computed(() => {
  const conn = createdConnection.value
  const config = conn?.config || {}
  const where = config.host || config.server_url || config.base_url || config.site_url || config.account || config.subdomain || config.repo || ''
  const title = selectedDataSource.value?.title
  return [title && title !== conn?.name ? title : '', String(where || '')].filter(Boolean)
})

// A tool provider's tools are listed right after it is saved. A server can
// take a moment to answer, so an empty list is asked for again a few times.
let toolsGeneration = 0
async function loadTools() {
  const id = createdConnection.value?.id
  if (!id || !setupShowsTools.value) return
  const generation = ++toolsGeneration
  const stale = () => generation !== toolsGeneration || !isOpen.value
  setupTools.value = { state: 'loading', names: [] }
  // Each member signs in for themselves: until one has, an empty list is
  // expected and asking again will not change it.
  const awaitingSignIn = createdConnection.value?.auth_policy === 'user_required'
  for (let attempt = 0; attempt < 5; attempt++) {
    let names: string[] = []
    let failure = ''
    try {
      // useMyFetch resolves on an HTTP error and reports it in `error`.
      const { data, error } = await useMyFetch(`/connections/${id}/tools`, { method: 'GET' })
      if (error.value) {
        const err: any = error.value
        failure = String(err?.data?.detail || err?.data?.message || err?.message || t('data.requestFailed'))
      } else {
        names = ((data.value as any[]) || []).map((tool: any) => tool?.name).filter(Boolean)
      }
    } catch (e: any) {
      failure = String(e?.data?.detail || e?.message || t('data.requestFailed'))
    }
    if (stale()) return
    if (failure) {
      setupTools.value = { state: 'error', names: [], error: failure }
      return
    }
    if (names.length || attempt === 4 || awaitingSignIn) {
      setupTools.value = { state: 'done', names, awaitingSignIn: awaitingSignIn && !names.length }
      return
    }
    await new Promise(resolve => setTimeout(resolve, 1200))
    if (stale()) return
  }
}

function createAgentFromConnection() {
  const connection = createdConnection.value
  notifyCreated()
  closeModal()
  if (connection) emit('create-agent', connection)
}

function handleConnectionSuccess(connection: any) {
  // First save of a personal-connector type with "each user signs in" on:
  // also create the org-wide connector. Before the branches below, because
  // live sources skip indexing and return early.
  if (!createdConnection.value && offersPersonalConnector.value && createConnector.value
      && (connection?.auth_policy ?? 'user_required') === 'user_required') {
    createPersonalConnector(connection)
  }
  const check = { message: formState.value.message, warning: formState.value.warning }
  // The form was reopened to correct a saved connection whose discovery
  // failed: keep the earlier check's words if this one gave none, and run
  // discovery again.
  if (createdConnection.value && buildsSharedCatalog(connection)) {
    formDirty.value = false
    createdConnection.value = connection
    connectedDetail.value = check.message || connectedDetail.value
    connectedWarning.value = check.warning || ''
    step.value = 'setup'
    retryIndexing()
    return
  }
  enterSetup(connection, check)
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
  retryError.value = ''
  stopPolling()
  try {
    const { data, error } = await useMyFetch(`/connections/${id}/reindex`, { method: 'POST' })
    if (error.value) throw error.value
    const result = (data as any).value
    if (result?.indexing) {
      indexingState.value = result.indexing as ConnectionIndexing
    }
    startPolling()
  } catch (error: any) {
    retryError.value = String(error?.data?.detail || error?.message || t('data.requestFailed'))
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
    if (!setupShowsCatalog.value || indexingState.value?.status === 'completed') {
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
  retryError.value = ''
  step.value = 'select'
  aboutEntry.value = null
  cameFromAbout.value = false
  connectedDetail.value = ''
  connectedWarning.value = ''
  toolsGeneration++
  setupTools.value = { state: 'idle', names: [] }
  testing.value = false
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
        selectType(ds, { skipAbout: true })
      }
    }
  }
})
</script>

<style scoped>
/* Each step settles in with a short fade and rise; the card's width follows
   the step. Both are skipped for people who ask for less motion. */
.add-connection-card { transition: max-width 280ms cubic-bezier(.2, 0, 0, 1); }
/* The scroll area's padding, as variables: a tool form pins its own action
   bar to the bottom edge and needs to reach past it (connection-forms.css). */
.add-connection-body { --connection-body-pad-x: 1.25rem; --connection-body-pad-y: 1.25rem; --connection-footer-pad-x: 1rem; }
@media (min-width: 640px) {
  .add-connection-body { --connection-body-pad-x: 2.5rem; --connection-body-pad-y: 1.5rem; --connection-footer-pad-x: 1.25rem; }
}
.add-connection-view { animation: add-connection-in 200ms cubic-bezier(.2, 0, 0, 1); }
@keyframes add-connection-in {
  from { opacity: 0; transform: translateY(6px); }
  to { opacity: 1; transform: none; }
}
@media (prefers-reduced-motion: reduce) {
  .add-connection-card { transition: none; }
  .add-connection-view { animation: none; }
}
</style>
