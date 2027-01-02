<template>
  <div class="min-h-screen bg-gray-50 dark:bg-gray-900 flex items-center justify-center py-6 px-4">
    <div class="w-full max-w-6xl">
      <OnboardingView forcedStepKey="data_source_created" :hideNextButton="true">
        <template #data>
          <div>
            <div v-if="!selectedDataSource">
              <!-- Search across the whole catalogue; the grid below shows only
                   the popular connectors until you search or expand. -->
              <div class="mt-3 relative">
                <input
                  v-model="query"
                  type="text"
                  data-testid="onboarding-ds-search"
                  :placeholder="$t('onboarding.data.searchPlaceholder')"
                  class="w-full ps-10 pe-4 py-2 text-sm rounded-lg border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 text-gray-700 dark:text-gray-200 placeholder-gray-400 dark:placeholder-gray-600 focus:outline-none focus:border-gray-300 dark:focus:border-gray-600"
                />
                <UIcon name="i-heroicons-magnifying-glass" class="absolute start-3 top-2.5 h-4 w-4 text-ink-muted" />
              </div>

              <!-- Category chips, same vocabulary as the add-connection modal.
                   "Popular" is the default; "All" is the whole catalogue. -->
              <div class="flex flex-wrap gap-1.5 mt-3">
                <button
                  v-for="chip in chips"
                  :key="chip.key"
                  type="button"
                  :data-testid="`onboarding-ds-chip-${chip.key}`"
                  @click="activeCategory = chip.key"
                  :class="[
                    'px-2.5 py-1 text-xs rounded-full border transition-colors',
                    activeCategory === chip.key
                      ? 'bg-blue-50 dark:bg-blue-950 border-blue-300 dark:border-blue-800 text-blue-700 dark:text-blue-300 font-medium'
                      : 'bg-white dark:bg-gray-900 border-gray-200 dark:border-gray-700 text-gray-600 dark:text-gray-400 hover:bg-gray-50 dark:hover:bg-gray-800 hover:border-gray-300 dark:hover:border-gray-600'
                  ]"
                >
                  {{ $t(chip.label) }}
                </button>
              </div>

              <div v-if="noResults" class="mt-6 text-center text-sm text-gray-500 dark:text-gray-400">
                {{ $t('onboarding.data.noResults', { query: query.trim() }) }}
              </div>

              <div v-else class="mt-3 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-3 max-h-[380px] overflow-y-auto -mx-1 px-1">
                <button
                  v-for="ds in visibleDataSources"
                  :key="ds.type"
                  type="button"
                  :disabled="isLocked(ds)"
                  @click="!isLocked(ds) && selectDataSource(ds)"
                  :class="[
                    'group rounded-lg p-3 bg-white dark:bg-gray-900 transition-colors w-full',
                    isLocked(ds) ? 'opacity-60 cursor-not-allowed' : 'hover:bg-gray-50 dark:hover:bg-gray-800'
                  ]"
                >
                  <div class="flex flex-col items-center text-center">
                    <div class="p-1 relative">
                      <DataSourceIcon class="h-5" :type="ds.type" />
                      <!-- Lock icon overlay for enterprise -->
                      <div v-if="isLocked(ds)" class="absolute -top-1 -end-1">
                        <svg class="h-3 w-3 text-ink-muted" fill="currentColor" viewBox="0 0 20 20">
                          <path fill-rule="evenodd" d="M5 9V7a5 5 0 0110 0v2a2 2 0 012 2v5a2 2 0 01-2 2H5a2 2 0 01-2-2v-5a2 2 0 012-2zm8-2v2H7V7a3 3 0 016 0z" clip-rule="evenodd" />
                        </svg>
                      </div>
                    </div>
                    <div class="text-xs text-gray-500 dark:text-gray-400">
                      {{ ds.title }}
                    </div>
                    <!-- Enterprise badge -->
                    <div v-if="isLocked(ds)" class="mt-1">
                      <span class="text-2xs font-medium uppercase tracking-wide text-purple-600 dark:text-purple-300 bg-purple-100 dark:bg-purple-950 px-1.5 py-0.5 rounded">
                        {{ $t('onboarding.data.enterprise') }}
                      </span>
                    </div>
                  </div>
                </button>
              </div>

              <!-- Sample databases -->
              <div v-if="!isSearching && uninstalledDemos.length > 0" class="mt-6">
                <div class="text-xs text-ink-muted mb-2">{{ $t('onboarding.data.orTry') }}</div>
                <div class="flex flex-wrap gap-2">
                  <button
                    v-for="demo in uninstalledDemos"
                    :key="`demo-${demo.id}`"
                    @click="installDemo(demo.id)"
                    :disabled="installingDemo === demo.id"
                    :data-testid="`onboarding-demo-${demo.id}`"
                    class="inline-flex items-center gap-2 px-3 py-1.5 text-xs text-gray-600 dark:text-gray-400 rounded-full border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 hover:bg-gray-50 dark:hover:bg-gray-800 hover:border-gray-300 dark:hover:border-gray-600 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                  >
                    <Spinner v-if="installingDemo === demo.id" class="h-3" />
                    <DataSourceIcon v-else class="h-4" :type="demo.type" />
                    {{ demo.name }}
                    <span class="text-2xs font-medium uppercase tracking-wide text-purple-600 dark:text-purple-300 bg-purple-100 dark:bg-purple-950 px-1.5 py-0.5 rounded">{{ $t('onboarding.data.sample') }}</span>
                  </button>
                </div>
              </div>
            </div>

            <!-- The same form the add-connection dialog shows, in the page:
                 sections, help under each field, one action that checks and
                 saves. -->
            <div
              v-else
              class="onboarding-connection flex w-full max-w-xl flex-col overflow-hidden rounded-xl border border-line bg-surface"
                            data-testid="onboarding-connection-form"
            >
              <div class="flex items-center gap-2.5 border-b border-line px-4 py-3">
                <button type="button" :aria-label="$t('common.back')" :disabled="formState.busy" class="-ms-1 flex h-8 w-8 flex-none items-center justify-center rounded-md text-ink-muted hover:bg-surface-subtle hover:text-ink disabled:opacity-50" data-testid="onboarding-connection-back" @click="backToList">
                  <UIcon name="heroicons-chevron-left" class="h-5 w-5 rtl:rotate-180" />
                </button>
                <div class="flex h-7 w-7 flex-none items-center justify-center rounded-md border border-line bg-surface">
                  <DataSourceIcon :type="selectedDataSource.type" :connector-key="selectedDataSource.connector_key" class="h-4 max-w-4" />
                </div>
                <h3 class="min-w-0 truncate text-sm font-semibold text-ink">{{ selectedDataSource.title || selectedDataSource.type }}</h3>
              </div>

              <div class="onboarding-connection-body px-4 pt-4" :class="isToolForm ? 'pb-0' : 'pb-4'">
                <!-- The connection was saved but its agent was not: say so and
                     offer the one step that is left, not the whole form again. -->
                <div v-if="savedConnection" class="pb-4" data-testid="onboarding-agent-retry">
                  <p class="text-xs leading-5 text-ink">{{ $t('data.connectionCreatedDesc', { name: savedConnection.name }) }}</p>
                  <p role="alert" class="mt-1 whitespace-pre-wrap break-words text-xs leading-5 text-red-600 dark:text-red-400">{{ agentError }}</p>
                  <UButton class="mt-3" :loading="creatingAgent" @click="createAgentFor(savedConnection)">{{ $t('data.retry') }}</UButton>
                </div>
                <template v-else>
                  <div v-if="formState.error" role="alert" class="mb-4 rounded-md border border-red-200 bg-red-50 px-3 py-2 dark:border-red-900 dark:bg-red-950/40" data-testid="onboarding-connection-error">
                    <div class="text-xs font-semibold text-red-700 dark:text-red-300">{{ $t('data.connectionFailed') }}</div>
                    <div class="mt-1.5 max-h-40 overflow-y-auto whitespace-pre-wrap break-words font-mono text-xs leading-5 text-red-800 dark:text-red-200">{{ shownError.summary }}</div>
                    <details v-if="shownError.details" class="mt-1.5 text-xs text-red-700 dark:text-red-300">
                      <summary class="cursor-pointer select-none">{{ $t('agentsPage.details') }}</summary>
                      <pre class="mt-1.5 max-h-40 overflow-auto whitespace-pre-wrap break-all font-mono text-2xs leading-4 text-red-800 dark:text-red-200">{{ shownError.details }}</pre>
                    </details>
                    <div class="mt-1.5 text-xs text-red-700 dark:text-red-300">{{ $t('data.formNothingSaved') }}</div>
                  </div>
                  <div v-else-if="formState.warning" role="status" class="mb-4 whitespace-pre-wrap break-words rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-xs leading-5 text-amber-800 dark:border-amber-900 dark:bg-amber-950/40 dark:text-amber-200">{{ formState.warning }}</div>
                  <div v-else-if="formState.message && !formState.busy" role="status" class="mb-4 flex items-start gap-2 whitespace-pre-wrap break-words rounded-md border border-green-200 bg-green-50 px-3 py-2 text-xs leading-5 text-green-800 dark:border-green-900 dark:bg-green-950/40 dark:text-green-200" data-testid="onboarding-connection-ok">
                    <UIcon name="i-heroicons-check" class="mt-0.5 h-4 w-4 flex-none" />
                    <span class="min-w-0">{{ formState.message }}</span>
                  </div>

                  <div v-if="isToolForm" class="connection-tool-form">
                    <MCPConnectionForm v-if="selectedDataSource.type === 'mcp'" @saved="createAgentFor" @cancel="backToList" />
                    <CustomAPIConnectionForm v-else-if="selectedDataSource.type === 'custom_api'" @saved="createAgentFor" @cancel="backToList" />
                    <BrowserConnectionForm v-else-if="selectedDataSource.type === 'browser'" @saved="createAgentFor" @cancel="backToList" />
                    <IntegrationConnectionForm
                      v-else
                      :integration-type="selectedDataSource.type"
                      :integration-title="selectedDataSource.title"
                      @saved="createAgentFor"
                      @cancel="backToList"
                    />
                  </div>
                  <fieldset v-else :disabled="formState.busy" class="min-w-0">
                    <ConnectForm
                      ref="connectionForm"
                      embedded
                      mode="create"
                      :initialType="selectedDataSource.type"
                      :initialName="selectedDataSource.title"
                      :allowNameEdit="true"
                      :showLLMToggle="false"
                      :showRequireUserAuthToggle="false"
                      :forceShowSystemCredentials="true"
                      :hideHeader="true"
                      @state="formState = $event"
                      @success="onCreateSuccess"
                    />
                  </fieldset>
                </template>
              </div>

              <div v-if="!isToolForm && !savedConnection" class="flex items-center justify-end gap-3 border-t border-line px-4 py-3">
                <span class="me-auto hidden min-w-0 flex-1 truncate text-xs text-ink-muted md:block">{{ $t('data.formSavedAfterCheck') }}</span>
                <UButton color="white" class="flex-none" :loading="testing" :disabled="formState.busy" data-testid="onboarding-connection-test" @click="testNow">{{ $t('data.testConnection') }}</UButton>
                <UButton class="flex-none" :loading="formState.busy && !testing" :disabled="formState.busy" data-testid="onboarding-connection-save" @click="connectionForm?.connect()">{{ $t('data.saveAndContinue') }}</UButton>
              </div>
            </div>
          </div>
        </template>
      </OnboardingView>
      <div class="text-center mt-4">
        <button @click="skipForNow" class="text-gray-500 dark:text-gray-400 hover:text-gray-700 text-sm">{{ $t('onboarding.skip') }}</button>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
definePageMeta({ auth: true, layout: 'onboarding' })
import OnboardingView from '@/components/onboarding/OnboardingView.vue'
import ConnectForm from '@/components/datasources/ConnectForm.vue'
import MCPConnectionForm from '~/components/MCPConnectionForm.vue'
import CustomAPIConnectionForm from '~/components/CustomAPIConnectionForm.vue'
import IntegrationConnectionForm from '~/components/IntegrationConnectionForm.vue'
import BrowserConnectionForm from '~/components/BrowserConnectionForm.vue'
import { readableConnectionError } from '~/utils/connectionError'
import Spinner from '~/components/Spinner.vue'
import { useEnterprise } from '~/ee/composables/useEnterprise'

const { updateOnboarding } = useOnboarding()
const router = useRouter()
const { t } = useI18n()
const toast = useToast()
async function skipForNow() { await updateOnboarding({ dismissed: true }); router.push('/') }

const { isLicensed } = useEnterprise()

const available_ds = ref<any[]>([])
const {
  query,
  activeCategory,
  chips,
  isSearching,
  visible: visibleDataSources,
  noResults,
} = useDataSourcePicker(available_ds)
const demo_ds = ref<any[]>([])
const selectedDataSource = ref<any | null>(null)
const installingDemo = ref<string | null>(null)

const uninstalledDemos = computed(() => (demo_ds.value || []).filter((demo: any) => !demo.installed))

// Check if data source requires enterprise license and user is not licensed
const isLocked = (ds: any) => ds.requires_license === 'enterprise' && !isLicensed.value

async function getAvailableDataSources() {
  const { data, error } = await useMyFetch('/available_data_sources', { method: 'GET' })
  if (error.value) {
    throw new Error(t('onboarding.data.errorAvailable'))
  }
  available_ds.value = (data.value as any[]) || []
}

async function getDemoDataSources() {
  const { data } = await useMyFetch('/data_sources/demos', { method: 'GET' })
  if (data.value) {
    demo_ds.value = data.value as any[]
  }
}

async function installDemo(demoId: string) {
  installingDemo.value = demoId
  try {
    const { data } = await useMyFetch(`/data_sources/demos/${demoId}`, { method: 'POST' })
    const result = data.value as any
    if (result?.success && result.data_source_id) {
      updateOnboarding({ current_step: 'schema_selected' as any })
      navigateTo(`/onboarding/data/${result.data_source_id}/schema`)
    } else {
      const name = demo_ds.value.find(d => d.id === demoId)?.name || t('data.sampleDataFallback')
      toast.add({ title: t('data.sampleFailed'), description: t('data.sampleFailedNamed', { name }), color: 'red' })
    }
  } finally {
    installingDemo.value = null
  }
}

onMounted(async () => {
  nextTick(async () => {
    getAvailableDataSources()
    getDemoDataSources()
  })
})

const emptyState = () => ({ busy: false, error: '', warning: '', message: '' })
const formState = ref<{ busy: boolean; error: string; warning: string; message?: string }>(emptyState())
const shownError = computed(() => readableConnectionError(formState.value.error))
const connectionForm = ref<InstanceType<typeof ConnectForm> | null>(null)
// "Test connection" checks without saving; the result shows above the form.
const testing = ref(false)
async function testNow() {
  if (testing.value || formState.value.busy) return
  testing.value = true
  try { await (connectionForm.value as any)?.test?.() } finally { testing.value = false }
}

// Connectors with a form of their own (the registry's `ui_form`): they save a
// connection themselves, and the agent for the next step is made from it here.
const isToolForm = computed(() => {
  const ds = selectedDataSource.value
  return !!ds && (['mcp', 'custom_api', 'browser'].includes(ds.type) || ds.ui_form === 'integration')
})
const savedConnection = ref<any | null>(null)
const creatingAgent = ref(false)
const agentError = ref('')
async function createAgentFor(connection: any) {
  if (!connection?.id || creatingAgent.value) return
  creatingAgent.value = true
  agentError.value = ''
  try {
    const { data, error } = await useMyFetch('/data_sources', {
      method: 'POST',
      body: { name: connection.name || selectedDataSource.value?.title, type: connection.type, connection_ids: [connection.id] },
    })
    const created = data.value as any
    if (error.value || !created?.id) {
      const err: any = error.value
      throw new Error(String(err?.data?.detail || err?.message || t('data.requestFailed')))
    }
    onCreateSuccess(created)
  } catch (e: any) {
    // The connection exists; only the agent is missing. Keep it and offer a retry.
    savedConnection.value = connection
    agentError.value = e?.message || t('data.requestFailed')
  } finally {
    creatingAgent.value = false
  }
}

function selectDataSource(ds: any) {
  formState.value = emptyState()
  savedConnection.value = null
  agentError.value = ''
  selectedDataSource.value = ds
}

// Deliberately keeps the query and the active chip: coming back from a connect
// form should land on the results you picked from, not on the popular grid.
function backToList() {
  if (formState.value.busy) return
  formState.value = emptyState()
  savedConnection.value = null
  selectedDataSource.value = null
}

function onCreateSuccess(ds: any) {
  const dsId = ds?.id
  updateOnboarding({ current_step: 'schema_selected' as any })
  navigateTo(dsId ? `/onboarding/data/${dsId}/schema` : '/onboarding/data/schema')
}

</script>

<style scoped>
/* The tool forms pin their own action bar to the bottom of the card and
   reach its edges through these (see assets/css/connection-forms.css). */
.onboarding-connection-body { --connection-body-pad-x: 1rem; --connection-footer-pad-x: 1rem; }
/* The custom API form lays its tool editor beside its settings on a wide
   dialog. This column is narrow whatever the window's width: stack them. */
.onboarding-connection :deep(.md\:grid-cols-5) { display: flex; flex-direction: column; gap: 1.25rem; }
.onboarding-connection :deep(.md\:grid-cols-5 > .md\:col-span-3) { border-inline-start-width: 0; padding-inline-start: 0; border-top: 1px solid rgb(var(--bow-line-rgb)); padding-top: 1rem; }
</style>
