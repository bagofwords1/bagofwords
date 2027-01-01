<template>
  <UModal v-model="open" :ui="{ width: 'sm:max-w-4xl' }">
    <div class="p-5 flex flex-col max-h-[calc(100dvh-5rem)]">
      <div class="flex items-center gap-2 mb-3 shrink-0">
        <DataSourceIcon :type="connection?.type" :connector-key="connection?.connector_key" class="h-5" />
        <h3 class="text-lg font-semibold">{{ $t('data.manageConnection') }}</h3>
        <button :aria-label="$t('common.close')" class="ms-auto text-ink-muted hover:text-ink-2" @click="open = false"><UIcon name="heroicons-x-mark" class="w-5 h-5" /></button>
      </div>
      <!-- Settings | Tools | Indexing | Queries (connection managers: what agents may do here, what BOW runs here) -->
      <div v-if="canSeeQueries" class="flex gap-5 shrink-0" role="tablist" data-testid="connection-modal-tabs">
        <button
          v-for="tab in tabs"
          :key="tab.key"
          type="button"
          role="tab"
          :aria-selected="activeTab === tab.key"
          class="relative -mb-px pb-2 text-sm border-b-2 transition-colors"
          :class="activeTab === tab.key ? 'border-blue-500 text-ink font-medium' : 'border-transparent text-ink-muted hover:text-ink'"
          :data-testid="`connection-tab-${tab.key}`"
          @click="activeTab = tab.key"
        >{{ tab.label }}</button>
      </div>
      <!-- Kept mounted once opened, so switching tabs keeps unpublished rule changes. -->
      <ConnectionAccessRules
        v-if="accessMounted && canSeeQueries && supportsAccessRules" v-show="activeTab === 'company'"
        :key="`${connection.id}-${openCount}`" :connection-id="connection.id" :connection-name="connection.name"
        @dirty="accessDirty = $event" @close="open = false" />
      <div v-if="activeTab === 'queries' && canSeeQueries" class="min-h-0 overflow-y-auto -mx-5 border-t border-gray-100 dark:border-gray-800 px-6 py-6 md:px-8 md:max-h-[70vh]" role="tabpanel">
        <ConnectionQueriesPanel :connection-id="connection.id" :active="open && activeTab === 'queries'" />
      </div>
      <div v-else-if="activeTab === 'caching' && canSeeQueries" class="min-h-0 overflow-y-auto -mx-5 border-t border-gray-100 dark:border-gray-800 px-6 py-6 md:px-8 md:max-h-[70vh]" role="tabpanel">
        <ConnectionCachingPanel :connection-id="String(connection.id)" :connection-name="connection.name" :connection-type="connection.type" :active="open && activeTab === 'caching'" />
      </div>
      <div v-else-if="activeTab === 'indexing' && canSeeQueries" class="min-h-0 overflow-y-auto -mx-5 border-t border-gray-100 dark:border-gray-800 px-6 py-6 md:px-8 md:max-h-[70vh]" role="tabpanel">
        <ConnectionIndexingPanel :connection-id="String(connection.id)" :connection-name="connection.name" :active="open && activeTab === 'indexing'" :personal="personalManagement" :disabled="needsPersonalSignIn" @changed="poll()" />
      </div>
      <div v-else-if="activeTab === 'tools' && canSeeQueries" class="min-h-0 overflow-y-auto -mx-5 border-t border-gray-100 dark:border-gray-800 px-6 py-6 md:px-8 md:max-h-[70vh]" role="tabpanel">
        <ConnectionToolsPanel :connection-id="connection.id" :connection-type="connection.type" :active="open && activeTab === 'tools'" :can-manage="canSeeQueries" :can-sign-in="connection?.allowed_user_auth_modes?.includes('oauth')" @changed="emit('tools-changed')" />
      </div>
      <div v-else-if="activeTab !== 'company'" class="md:grid min-h-0 overflow-y-auto md:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)] -mx-5 border-t border-gray-100 dark:border-gray-800">
        <div class="min-w-0 px-6 py-6 md:px-8 md:max-h-[70vh] md:overflow-y-auto">
          <div class="flex items-center justify-between gap-3 mb-6"><h4 class="text-sm font-medium">{{ $t('data.connectionSettings') }}</h4><button v-if="!editing" :disabled="loading || state.busy" class="text-xs text-blue-600" @click="editing = true">{{ $t('data.editSettings') }}</button></div>
          <Spinner v-if="loading" class="w-5 h-5 mx-auto" />
          <fieldset v-else :disabled="state.busy">
            <ConnectForm v-if="open && localValues" :key="formRevision" ref="form" :read-only="!editing" unified-edit embedded mode="edit" :initial-type="connection.type" :connection-id="connection.id" :initial-values="localValues" :force-show-system-credentials="true" :show-require-user-auth-toggle="true" :show-l-l-m-toggle="false" :allow-name-edit="true" :hide-header="true" @state="updateState" @success="saved" />
          </fieldset>
        </div>
        <aside class="connection-status min-w-0 border-t md:border-t-0 md:border-s border-gray-100 dark:border-gray-800 px-6 py-6 md:px-8 md:max-h-[70vh] md:overflow-y-auto" aria-live="polite">
          <h4 class="status-heading font-medium">{{ $t('data.setupStatus') }}</h4>
          <div class="mt-2 mb-5" data-testid="management-account">
            <p class="status-meta font-medium text-gray-700 dark:text-gray-300">{{ $t(personalManagement ? 'data.yourAccount' : 'data.organizationAccount') }}</p>
            <p class="status-meta text-ink-muted mt-1">{{ $t(personalManagement ? 'data.managementPersonalHint' : 'data.managementOrganizationHint') }}</p>
            <UButton v-if="personalExchange" class="mt-2" size="xs" color="blue" :disabled="loading || state.busy || editing" @click="showLogin = true">
              {{ $t(needsPersonalSignIn ? 'data.signIn' : 'data.edit') }}
            </UButton>
            <button v-else-if="needsPersonalSignIn" :disabled="signingIn" class="mt-2 inline-flex items-center gap-1.5 rounded bg-blue-600 px-3 py-1.5 text-xs font-medium text-white disabled:opacity-50" @click="signIn"><Spinner v-if="signingIn" class="h-3 w-3" />{{ $t('data.signIn') }}</button>
          </div>
          <div v-if="!needsPersonalSignIn" class="space-y-1 mb-6">
            <div class="flex items-start gap-2 status-body text-gray-800 dark:text-gray-200">
              <Spinner v-if="state.busy" class="w-4 h-4 shrink-0 mt-0.5 text-ink-muted" data-testid="connection-testing-spinner" />
              <UIcon v-else :name="testIsError ? 'heroicons-exclamation-circle' : testWarning ? 'heroicons-exclamation-triangle' : lastResult?.success ? 'heroicons-check-circle' : 'heroicons-minus-circle'" class="w-4 h-4 shrink-0 mt-0.5" :class="testIsError ? 'text-red-600' : testWarning ? 'text-amber-600' : lastResult?.success ? 'text-green-600' : 'text-ink-muted'" />
              <p role="status" class="whitespace-pre-wrap break-words" :class="testIsError ? 'text-red-600' : testWarning ? 'text-amber-700 dark:text-amber-400' : ''">{{ state.busy ? $t('data.testing') : state.error || state.warning || (lastResult?.success && !testWarning ? $t('data.lastConnectionTestPassed') : state.message || lastResult?.message || $t('data.never')) }}</p>
            </div>
            <p class="status-meta text-ink-muted ps-6">{{ $t('data.lastChecked') }} · {{ checkedAt ? _df.formatDateTime(checkedAt) : $t('data.never') }}</p>
            <p v-if="state.settingsChanged" class="status-meta text-amber-700 dark:text-amber-400 ps-6">{{ $t('data.settingsNeedTest') }}</p>
          </div>
          <section class="space-y-2">
            <div class="flex items-center gap-2">
              <p class="status-meta text-ink-muted">{{ personalManagement ? $t('data.myAccount') : $t('data.indexingSection') }}</p>
              <button v-if="canSeeQueries" type="button" class="status-meta ms-auto text-blue-600 hover:underline dark:text-blue-400" data-testid="connection-view-runs" @click="activeTab = 'indexing'">{{ $t('connectionIndexing.viewRuns') }}</button>
            </div>
            <ConnectionIndexingProgress v-if="indexing" :indexing="indexing" :show-logs="true" compact :allow-cancel="canStop" :cancelling="stopping" @cancel="stopIndexing" />
            <p v-if="operationError" role="alert" class="status-body text-red-600 whitespace-pre-wrap break-words">{{ operationError }}</p>
          </section>
          <div class="flex flex-wrap items-center gap-2 my-4" data-testid="connection-actions">
            <button :disabled="loading || state.busy || needsPersonalSignIn" class="status-body border border-gray-200 dark:border-gray-700 rounded px-3 py-1.5 disabled:opacity-50" @click="form?.test()">{{ $t('data.testConnection') }}</button>
            <button :disabled="refreshing || active || needsPersonalSignIn" class="status-body border border-gray-200 dark:border-gray-700 rounded px-3 py-1.5 disabled:opacity-50" data-testid="connection-reindex" @click="refreshSchema">{{ active || refreshing ? $t('data.indexingNow') : $t(personalManagement ? 'data.reindexMine' : 'data.reindex') }}</button>
          </div>
          <ConnectionScheduleSettings v-if="!personalManagement" :connection="connection" :displayed-error="indexing?.error" />
          <ConnectionMonitoringSettings v-if="connection" :connection="connection" />
          <ConnectionDeleteAction :connection="connection" compact @deleted="open = false; emit('deleted')" />
        </aside>
      </div>
      <div v-if="activeTab !== 'company'" class="flex shrink-0 justify-end gap-3 border-t border-gray-100 dark:border-gray-800 pt-4">
        <template v-if="editing"><button :disabled="state.busy" class="text-xs px-3 py-1.5 text-gray-600 dark:text-gray-300" @click="cancelEdit">{{ $t('data.cancel') }}</button><button :disabled="loading || state.busy" class="bg-blue-600 hover:bg-blue-700 text-white text-xs font-medium py-1.5 px-3 rounded disabled:opacity-50" @click="form?.connect()">{{ state.busy ? $t('data.saving') : $t('common.saveChanges') }}</button></template>
        <button v-else class="bg-blue-600 hover:bg-blue-700 text-white text-xs font-medium py-1.5 px-3 rounded" @click="open = false">{{ $t('data.setupDone') }}</button>
      </div>
    </div>
    <UModal v-if="discardOpen" v-model="discardOpen" :ui="{ width: 'sm:max-w-md' }">
      <div class="p-6" data-testid="access-rules-discard-dialog">
        <h3 class="text-lg font-semibold">{{ $t('accessRules.discard.title') }}</h3>
        <p class="mt-2 text-sm text-ink-2">{{ $t('accessRules.discard.body') }}</p>
        <div class="mt-6 flex justify-end gap-2">
          <UButton color="white" @click="discardOpen = false">{{ $t('accessRules.discard.keep') }}</UButton>
          <UButton color="red" data-testid="access-rules-discard-confirm" @click="confirmDiscard">{{ $t('accessRules.discard.confirm') }}</UButton>
        </div>
      </div>
    </UModal>
    <UserDataSourceCredentialsModal v-model="showLogin" :data-source="{ name: connection?.name, connection }" @saved="loginSaved" />
  </UModal>
</template>
<script setup lang="ts">
import UserDataSourceCredentialsModal from '~/components/UserDataSourceCredentialsModal.vue'
import ConnectionAccessRules from '~/components/datasources/ConnectionAccessRules.vue'
import ConnectForm from '~/components/datasources/ConnectForm.vue'
import ConnectionIndexingPanel from '~/components/datasources/ConnectionIndexingPanel.vue'
import ConnectionCachingPanel from '~/components/datasources/ConnectionCachingPanel.vue'
import ConnectionQueriesPanel from '~/components/datasources/ConnectionQueriesPanel.vue'
import ConnectionToolsPanel from '~/components/datasources/ConnectionToolsPanel.vue'
import { useCan } from '~/composables/usePermissions'
import { stopConnectionIndexing, type ConnectionIndexing } from '~/composables/useConnectionStatus'
import { connectionSignInError } from '~/composables/useConnectionSignIn'
import { isSafeHttpUrl } from '~/utils/safeUrl'
const props = defineProps<{ modelValue: boolean; connection: any; initialValues: any; loading?: boolean; lastTest?: { success: boolean; message: string } | null; initialTab?: 'settings' | 'tools' }>()
const emit = defineEmits(['update:modelValue', 'success', 'deleted', 'tested', 'tools-changed'])
// Closing with unpublished access-rule changes asks first.
const accessDirty = ref(false)
const discardOpen = ref(false)
const open = computed({
  get: () => props.modelValue,
  set: value => {
    if (!value && accessDirty.value) { discardOpen.value = true; return }
    emit('update:modelValue', value)
  },
})
function confirmDiscard() {
  discardOpen.value = false
  accessDirty.value = false
  emit('update:modelValue', false)
}
const { t } = useI18n()
const _df = useFormatDate()
// The Queries tab lists every query BOW sends to this connection and lets the
// viewer kill one: connection managers only (the API enforces the same).
const canSeeQueries = computed(() => !!props.connection?.id && useCan('manage_connection', { type: 'connection', id: String(props.connection.id) }))
const activeTab = ref<'settings' | 'indexing' | 'caching' | 'tools' | 'queries' | 'company'>('settings')
// Caching (custom tables) is an organization setting; the tab lists them and their refresh jobs.
const { isCustomQueriesEnabled: cachingEnabled } = useOrgSettings()
// Connection types whose tools an admin manages here: tool providers and
// built-in connectors with native actions (Outlook, Teams, Exchange, GitLab, Freshdesk).
const TOOL_TYPES = ['mcp', 'custom_api', 'remote_ssh', 'remote_smb', 'outlook_mail', 'teams_messages', 'exchange_onprem', 'gitlab', 'freshdesk']
const hasTools = computed(() => TOOL_TYPES.includes(props.connection?.type))
const supportsAccessRules = computed(() => ['ms_fabric', 'mssql', 'oracledb', 'postgresql', 'sqlite', 'duckdb', 'qvd'].includes(String(props.connection?.type).toLowerCase()))
const tabs = computed(() => [
  { key: 'settings' as const, label: t('connectionQueries.tabSettings') },
  ...(supportsAccessRules.value ? [{ key: 'company' as const, label: t('accessRules.tab') }] : []),
  ...(hasTools.value ? [{ key: 'tools' as const, label: t('connectionTools.tab') }] : []),
  { key: 'indexing' as const, label: t('connectionIndexing.tab') },
  ...(cachingEnabled.value && canSeeQueries.value ? [{ key: 'caching' as const, label: t('connectionCaching.tab') }] : []),
  { key: 'queries' as const, label: t('connectionQueries.tabQueries') },
])
const accessMounted = ref(false)
const openCount = ref(0)
watch(open, value => {
  if (!value) return
  activeTab.value = props.initialTab === 'tools' && hasTools.value && canSeeQueries.value ? 'tools' : 'settings'
  accessMounted.value = false
  accessDirty.value = false
  openCount.value++
})
watch(activeTab, tab => { if (tab === 'company') accessMounted.value = true })
const editing = ref(false)
const formRevision = ref(0)
const savedValues = ref<any>(null)
const localValues = computed(() => savedValues.value || props.initialValues)
const personalExchange = computed(() => props.connection?.type === 'exchange_onprem'
  && (localValues.value?.auth_policy ?? props.connection.auth_policy) === 'user_required')
const personalManagement = computed(() => personalExchange.value || localValues.value?.management_auth === 'user')
const showLogin = ref(false)
const savedLogin = ref(false)
const { load: refreshConnectors } = useConnectors()
const needsPersonalSignIn = computed(() => personalManagement.value
  && (personalExchange.value ? !savedLogin.value : props.connection?.allowed_user_auth_modes?.includes('oauth'))
  && !props.connection?.user_status?.has_user_credentials)
function loginSaved() {
  savedLogin.value = true
  currentTest.value = null
  testedAt.value = null
  cancelEdit()
  emit('success')
  void refreshConnectors({ force: true })
}
const signingIn = ref(false)
const route = useRoute()
async function signIn() {
  signingIn.value = true
  try {
    const { data, error } = await useMyFetch(`/connections/${props.connection.id}/oauth/authorize?return_to=${encodeURIComponent(route.fullPath)}`, { method: 'GET' })
    if (error.value || !isSafeHttpUrl((data.value as any)?.authorization_url)) {
      operationError.value = error.value
        ? connectionSignInError(error.value, t('data.requestFailed'))
        : t('data.requestFailed')
      signingIn.value = false
      return
    }
    window.location.href = (data.value as any).authorization_url
  } catch (e: any) { operationError.value = connectionSignInError(e, t('data.requestFailed')); signingIn.value = false }
}
function cancelEdit() { editing.value = false; formRevision.value++; state.value = { busy: false, error: '', warning: '', message: '', settingsChanged: false } }
async function saved(result: any) {
  const { data } = await useMyFetch(`/connections/${props.connection.id}`, { method: 'GET' })
  if (data.value) { const d = data.value as any; savedValues.value = { ...d, credentials: d.credentials_meta || {} } }
  cancelEdit()
  emit('success', result)
}
const form = ref<InstanceType<typeof ConnectForm> | null>(null)
const state = ref({ busy: false, error: '', warning: '', message: '', settingsChanged: false })
const indexing = ref<ConnectionIndexing | null>(null)
const currentTest = ref<{ success: boolean; message: string; warning?: boolean } | null>(null)
const testedAt = ref<string | null>(null)
function updateState(value: typeof state.value) {
  const finished = state.value.busy && !value.busy
  state.value = value
  if (finished) emit('tested')
  const message = value.error || value.warning || value.message
  if (!value.busy && message) {
    currentTest.value = { success: !value.error, message, warning: !!value.warning }
    testedAt.value = new Date().toISOString()
  }
}
const testWarning = computed(() => !!state.value.warning || currentTest.value?.warning)
const testIsError = computed(() => !!state.value.error || (!state.value.message && !state.value.warning && lastResult.value?.success === false))
const checkedAt = computed(() => testedAt.value || (!personalManagement.value && localValues.value?.last_connection_checked_at))
const lastResult = computed(() => {
  if (currentTest.value) return currentTest.value
  const status = !personalManagement.value && localValues.value?.last_connection_status
  if (!status) return null
  const success = status === 'success'
  return { success, message: t(success ? 'data.connectionSuccessful' : 'data.connectionFailed') }
})
const active = computed(() => ['pending', 'running'].includes(indexing.value?.status || ''))
// Your own catalog sync is always yours to stop; the shared one needs
// manage_connection (the same gate as the reindex it undoes).
const canStop = computed(() => personalManagement.value || canSeeQueries.value)
const stopping = ref(false)
async function stopIndexing() {
  if (stopping.value || !props.connection?.id) return
  stopping.value = true
  operationError.value = ''
  try {
    const row = await stopConnectionIndexing(String(props.connection.id), personalManagement.value ? 'user' : 'org')
    if (row) indexing.value = row
    else poll()
  } catch (e: any) {
    operationError.value = e?.data?.detail || t('data.stopFailed')
  } finally {
    stopping.value = false
  }
}
const refreshing = ref(false)
const operationError = ref('')
let session = 0
let timer: ReturnType<typeof setTimeout> | undefined
function stop() { session++; clearTimeout(timer) }
async function poll(current = session) {
  const id = props.connection?.id
  if (!id || !open.value) return
  try {
    const { data } = await useMyFetch(`/connections/${id}/indexing?scope=${personalManagement.value ? 'user' : 'org'}`, { method: 'GET' })
    if (current !== session) return
    if (data.value) indexing.value = data.value as ConnectionIndexing
  } catch {
    // Keep the last result while retrying a transient polling failure.
  } finally {
    if (current === session && active.value) timer = setTimeout(() => poll(current), 1500)
  }
}
async function refreshSchema() {
  if (refreshing.value || active.value) return
  refreshing.value = true
  operationError.value = ''
  const current = session
  try {
    const action = personalManagement.value ? 'my-schema/refresh?background=true' : 'reindex'
    const { data, error } = await useMyFetch(`/connections/${props.connection.id}/${action}`, { method: 'POST' })
    if (current !== session) return
    if (error.value) { operationError.value = (error.value as any)?.data?.detail || t('data.reindexFailed'); return }
    indexing.value = (data.value as any)?.indexing || null
    clearTimeout(timer)
    if (active.value) poll(current)
  } finally { if (current === session) refreshing.value = false }
}
watch(() => [props.modelValue, props.connection?.id], () => {
  stop()
  showLogin.value = false
  savedLogin.value = false
  if (!props.modelValue || !props.connection?.id) return
  editing.value = false
  savedValues.value = null
  formRevision.value++
  currentTest.value = null
  testedAt.value = null
  operationError.value = ''
  refreshing.value = false
  signingIn.value = false
  state.value = { busy: false, error: '', warning: '', message: '', settingsChanged: false }
  const scope = personalManagement.value ? 'user' : 'org'
  indexing.value = props.connection?.indexing?.scope === scope ? props.connection.indexing : null
  poll()
}, { immediate: true })
watch(personalManagement, () => {
  stop()
  indexing.value = null
  currentTest.value = null
  testedAt.value = null
  if (open.value) poll()
})
onBeforeUnmount(stop)
</script>

<style scoped>
.connection-status { --status-body: 13px; --status-meta: 12px; font-size: var(--status-body); line-height: 1.5; font-weight: 400; }
.connection-status :deep(.status-body),
.connection-status :deep(.text-sm),
.connection-status :deep(.text-\[13px\]) { font-size: var(--status-body); line-height: 1.5; }
.connection-status :deep(.status-meta),
.connection-status :deep(.text-xs),
.connection-status :deep(.text-\[11px\]) { font-size: var(--status-meta); line-height: 1.5; }
.connection-status .status-heading { font-size: 14px; line-height: 1.5; }
.connection-status :deep(summary) { font-size: var(--status-body); font-weight: 400; }
</style>
