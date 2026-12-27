<template>
    <UModal v-model="isOpen" :ui="{ width: 'sm:max-w-xl' }">
        <div class="p-6 max-h-[calc(100dvh-4rem)] overflow-y-auto">
            <div class="mb-6">
                <div class="flex items-center justify-between gap-3">
                    <div class="flex items-center gap-3 min-w-0">
                        <DataSourceIcon v-if="agentInfo" :type="agentInfo.type || connections[0]?.type" :icon="agentInfo.icon" class="w-7 h-7 shrink-0" />
                        <div class="min-w-0">
                            <h3 class="text-lg font-semibold text-gray-900 dark:text-white break-words">{{ agentInfo?.name || $t('data.connectionsTitle') }}</h3>
                            <p v-if="agentInfo?.description" class="mt-1 text-sm leading-5 text-ink-muted whitespace-pre-wrap break-words">{{ agentInfo.description }}</p>
                            <p v-if="agentInfo" class="mt-2 text-xs text-ink-muted">{{ $t('data.connectionsTitle') }}</p>
                        </div>
                    </div>
                    <div class="flex items-center gap-2">
                        <UButton
                            v-if="canLinkConnections"
                            color="blue"
                            variant="soft"
                            size="xs"
                            :aria-expanded="showLinkPicker"
                            aria-controls="link-connection-picker"
                            data-testid="link-connection-toggle"
                            @click="toggleLinkPicker"
                        >
                            <UIcon name="heroicons-plus" class="w-3.5 h-3.5 me-1" />
                            {{ $t('data.linkConnection') }}
                        </UButton>
                        <UButton color="gray" variant="ghost" size="xs" icon="i-heroicons-x-mark" @click="isOpen = false" />
                    </div>
                </div>
            </div>

            <!-- Link picker: lives in this modal (no modal over modal). Search,
                 tick any number of connections, link them in one go. -->
            <div
                v-if="showLinkPicker && canLinkConnections"
                id="link-connection-picker"
                data-testid="link-connection-picker"
                class="mb-6 overflow-hidden rounded-lg border border-line bg-surface"
            >
                <div class="border-b border-line p-2">
                    <UInput
                        ref="linkSearchInput"
                        v-model="linkSearch"
                        size="sm"
                        icon="i-heroicons-magnifying-glass"
                        autocomplete="off"
                        :placeholder="$t('data.searchConnections')"
                        :aria-label="$t('data.searchConnections')"
                        data-testid="link-connection-search"
                        @keydown.enter.prevent="linkSelected"
                    />
                </div>

                <div v-if="loadingOrgConnections" class="flex items-center justify-center py-6">
                    <Spinner class="w-5 h-5" />
                </div>
                <div v-else-if="availableConnections.length === 0" class="px-3 py-6 text-center text-sm text-ink-muted">
                    {{ $t('data.noConnectionsToLink') }}
                </div>
                <!-- Height follows the unfiltered list, so typing in the search
                     narrows the rows without resizing (and re-centring) the modal. -->
                <div v-else-if="filteredConnections.length === 0" class="flex items-center justify-center px-3 py-6 text-center text-sm text-ink-muted [overflow-wrap:anywhere]" :style="{ minHeight: linkListMinHeight }">
                    {{ $t('data.noConnectionsMatch', { query: linkSearch.trim() }) }}
                </div>
                <ul v-else class="max-h-64 overflow-y-auto py-1" :style="{ minHeight: linkListMinHeight }" :aria-label="$t('data.linkConnection')">
                    <li v-for="conn in filteredConnections" :key="conn.id">
                        <label
                            class="flex cursor-pointer items-center gap-3 px-3 py-2 hover:bg-surface-subtle"
                            :class="{ 'bg-blue-50 hover:bg-blue-50 dark:bg-blue-950/40 dark:hover:bg-blue-950/40': isSelected(conn.id) }"
                            data-testid="link-connection-option"
                        >
                            <UCheckbox
                                :model-value="isSelected(conn.id)"
                                :disabled="isLinking"
                                :aria-label="conn.name"
                                @update:model-value="setSelected(conn.id, $event)"
                            />
                            <DataSourceIcon :type="conn.type" :connector-key="conn.connector_key" class="h-5 w-5 shrink-0" />
                            <span class="min-w-0 flex-1">
                                <span class="block truncate text-sm text-ink">{{ conn.name }}</span>
                                <span v-if="linkErrors[conn.id]" class="block text-xs text-red-600 dark:text-red-400 [overflow-wrap:anywhere]" role="alert">{{ linkErrors[conn.id] }}</span>
                            </span>
                            <span class="flex shrink-0 items-center gap-1.5 text-xs text-ink-muted">
                                <span class="h-1.5 w-1.5 shrink-0 rounded-full" :class="statusDotClass(getConnectionEffective(conn))" />
                                {{ getStatusLabel(conn) }}
                            </span>
                            <span class="nums w-20 shrink-0 truncate text-end text-xs text-ink-muted">
                                <template v-for="count in connectionCounts(conn).slice(0, 1)" :key="count.key">{{ $t(count.key, { n: count.value }, count.value) }}</template>
                            </span>
                        </label>
                    </li>
                </ul>

                <div class="flex items-center justify-between gap-3 border-t border-line bg-surface-subtle px-3 py-2">
                    <div class="flex min-w-0 items-center gap-2 text-xs text-ink-muted" aria-live="polite">
                        <template v-if="selectedIds.length">
                            <span class="nums truncate">{{ $t('data.selectedCount', { n: selectedIds.length }, selectedIds.length) }}</span>
                            <UButton color="gray" variant="link" size="xs" :padded="false" :disabled="isLinking" @click="clearSelection">{{ $t('data.clearSelection') }}</UButton>
                        </template>
                    </div>
                    <div class="flex shrink-0 items-center gap-2">
                        <UButton color="gray" variant="ghost" size="xs" :disabled="isLinking" @click="closeLinkPicker">{{ $t('data.cancel') }}</UButton>
                        <UButton
                            color="blue"
                            size="xs"
                            :disabled="!selectedIds.length || isLinking"
                            :loading="isLinking"
                            data-testid="link-connection-submit"
                            @click="linkSelected"
                        >
                            {{ selectedIds.length ? $t('data.linkCount', { n: selectedIds.length }) : $t('data.link') }}
                        </UButton>
                    </div>
                </div>
            </div>

            <div v-if="!ready" class="py-6 text-center text-sm text-ink-muted">{{ $t('common.loading') }}</div>

            <div v-else-if="displayConnections.length === 0" class="py-8 text-center">
                <UIcon name="heroicons-link" class="w-8 h-8 mx-auto mb-2 text-gray-300 dark:text-gray-600" />
                <p class="text-sm text-gray-500 dark:text-gray-400">{{ $t('data.noLinkedConnections') }}</p>
                <UButton v-if="canLinkConnections && !showLinkPicker" color="blue" variant="soft" size="sm" class="mt-3" @click="toggleLinkPicker">
                    {{ $t('data.linkConnection') }}
                </UButton>
            </div>

            <div v-else class="divide-y divide-gray-100 dark:divide-gray-800">
                <div
                    v-for="conn in displayConnections"
                    :key="conn.id"
                    class="py-4 first:pt-0 last:pb-0"
                >
                    <div class="flex items-start justify-between gap-3">
                        <div class="flex items-center gap-3 min-w-0">
                            <DataSourceIcon :type="conn.type" :connector-key="conn.connector_key" class="w-5 h-5 mt-0.5 flex-shrink-0" />
                            <div class="min-w-0">
                                <div class="text-sm font-medium text-gray-900 dark:text-white truncate">{{ conn.name }}</div>
                                <div class="mt-1 flex items-center gap-1.5 text-xs text-ink-muted" role="status">
                                    <span class="w-1.5 h-1.5 rounded-full shrink-0" :class="statusDotClass(getConnectionEffective(conn))" />
                                    {{ getStatusLabel(conn) }}
                                </div>
                                <button v-if="canToggleIdentity(conn)" type="button" :disabled="switchingIdentityId === conn.id"
                                    class="mt-1.5 inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-2xs font-medium disabled:opacity-50"
                                    :class="conn.user_status?.query_identity === 'service_account' ? 'border-violet-200 bg-violet-50 text-violet-700 hover:bg-violet-100 dark:hover:bg-violet-900/50 dark:border-violet-800 dark:bg-violet-950 dark:text-violet-300' : 'border-blue-200 bg-blue-50 text-blue-700 hover:bg-blue-100 dark:hover:bg-blue-900/50 dark:border-blue-800 dark:bg-blue-950 dark:text-blue-300'"
                                    :aria-label="t('schemaIdentity.changeIdentity')" :title="t('schemaIdentity.changeIdentity')"
                                    @click="toggleIdentity(conn)">
                                    <Spinner v-if="switchingIdentityId === conn.id" class="h-3 w-3" />
                                    {{ identityLabel(conn) }}
                                    <UIcon v-if="switchingIdentityId !== conn.id" name="i-heroicons-arrows-right-left" class="h-3 w-3" />
                                </button>
                                <span v-else-if="conn.auth_policy === 'user_required'" class="mt-1.5 inline-flex rounded-full border border-gray-200 bg-gray-50 px-2 py-0.5 text-2xs text-gray-600 dark:border-gray-700 dark:bg-gray-800 dark:text-gray-300">{{ identityLabel(conn) }}</span>
                                <div v-if="connectionCounts(conn).length" class="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-xs text-ink-muted">
                                    <span v-for="count in connectionCounts(conn)" :key="count.key">{{ $t(count.key, { n: count.value }, count.value) }}</span>
                                </div>
                                <!-- Signed in by email (KMS secret key): who the person reads as, or that the
                                     source does not know them, and a check they can run. Nothing to sign in to. -->
                                <MemberEmailAccess v-if="isSignedInByEmail(conn)" class="mt-2" :connection-id="conn.id" :user-status="conn.user_status" @checked="emit('changed')" />
                            </div>
                        </div>
                        <div class="flex flex-wrap items-center justify-end gap-1.5 shrink-0 max-w-[45%]">
                            <button
                                v-if="needsConnectionSignIn(conn)"
                                @click="signInConnection(conn)"
                                :disabled="!!signingInId"
                                :aria-busy="signingInId === conn.id"
                                class="inline-flex items-center gap-1.5 px-2 py-1 rounded text-xs text-blue-600 dark:text-blue-300 bg-blue-50 dark:bg-blue-950 hover:bg-blue-100 dark:hover:bg-blue-900/50 disabled:opacity-50"
                            >
                                <Spinner v-if="signingInId === conn.id" class="w-3 h-3" />
                                {{ $t('data.signIn') }}
                            </button>
                            <button
                                v-if="canManageConnection(conn)"
                                @click="testConnection(conn.id)"
                                :disabled="testingConnectionId === conn.id"
                                class="inline-flex items-center gap-1.5 rounded-md border border-gray-200 px-2.5 py-1 text-xs font-medium text-gray-600 hover:bg-gray-50 disabled:opacity-50 dark:border-gray-700 dark:text-gray-300 dark:hover:bg-gray-800"
                            >
                                <Spinner v-if="testingConnectionId === conn.id" class="h-3 w-3" />
                                {{ $t('data.testConnection') }}
                            </button>
                            <UButton
                                v-if="canManageConnection(conn)"
                                color="gray" variant="ghost" size="xs"
                                @click="openEditModal(conn)"
                            >
                                <UIcon name="heroicons-pencil" class="w-4 h-4" />
                            </UButton>
                            <UButton
                                v-if="canLinkConnections && !(isConnector && connections.length <= 1)"
                                color="red" variant="ghost" size="xs"
                                @click="unlinkConnection(conn.id)"
                                :title="$t('data.unlink')"
                            >
                                <UIcon name="heroicons-link-slash" class="w-4 h-4" />
                            </UButton>
                        </div>
                    </div>

                    <!-- Test result -->
                    <div v-if="testResults[conn.id]" class="mt-2 ms-10 text-xs">
                        <span :class="testResults[conn.id]?.success ? 'text-green-600' : 'text-red-600'">
                            {{ testResults[conn.id]?.success ? $t('data.connectionSuccessful') : (testResults[conn.id]?.message || $t('data.connectionFailed')) }}
                        </span>
                    </div>

                    <!-- Indexing progress -->
                    <div v-if="conn.indexing" class="mt-2 ms-10">
                        <ConnectionIndexingProgress
                            :indexing="conn.indexing"
                            :show-logs="true"
                            :allow-cancel="conn.indexing.scope === 'user' || canManageConnection(conn)"
                            :cancelling="!!stoppingIndexing[conn.id]"
                            @cancel="stopIndexing(conn)"
                        />
                        <div v-if="conn.indexing.status === 'failed' && canManageConnection(conn)" class="mt-2">
                            <UButton size="xs" color="amber" variant="soft" @click="reindexConnection(conn.id)">
                                {{ $t('data.retry') }}
                            </UButton>
                        </div>
                    </div>
                </div>
            </div>
        </div>
    </UModal>

    <UserDataSourceCredentialsModal v-model="showCredentials" :data-source="credentialSource" @saved="onCredentialsSaved" />

    <!-- MCP / Custom API / integration connections have their own edit forms -->
    <AddMCPModal v-model="showMcpEditModal" :editConnection="editingConnection" @created="handleEditSuccess" />
    <AddCustomAPIModal v-model="showCustomApiEditModal" :editConnection="editingConnection" @created="handleEditSuccess" />
    <UModal v-model="showIntegrationEditModal" :ui="{ width: 'sm:max-w-lg' }">
        <div class="p-6">
            <div class="flex items-center gap-2 mb-4">
                <DataSourceIcon v-if="editingConnection" :type="editingConnection.type" :connector-key="editingConnection.connector_key" class="h-5" />
                <h3 class="text-sm font-semibold">{{ $t('data.editConnection') }}</h3>
            </div>
            <IntegrationConnectionForm
                v-if="showIntegrationEditModal && editingConnection"
                :integration-type="editingConnection.type"
                :integration-title="editingConnection.name"
                :editConnection="editingConnection"
                @saved="handleEditSuccess"
                @cancel="showIntegrationEditModal = false"
            />
        </div>
    </UModal>

    <!-- Edit connection modal -->
    <EditConnectionModal v-model="showEditModal" :connection="editingConnection" :initial-values="editingConnection ? getEditFormValues(editingConnection) : null" :loading="loadingEditDetails" :last-test="editingConnection ? testResults[editingConnection.id] : null" @success="refresh" @tested="refresh" @deleted="handleEditSuccess" />

    <!-- Before an unlink: the published dashboards that use the connection -->
    <EntityDashboardsWarning ref="dashWarning" />

</template>

<script setup lang="ts">
import UserDataSourceCredentialsModal from '~/components/UserDataSourceCredentialsModal.vue'
import { useConnectionSignIn } from '~/composables/useConnectionSignIn'
import Spinner from '~/components/Spinner.vue'
import EditConnectionModal from '~/components/EditConnectionModal.vue'
import MemberEmailAccess from '~/components/datasources/MemberEmailAccess.vue'
import ConnectionIndexingProgress from '~/components/ConnectionIndexingProgress.vue'
import AddMCPModal from '~/components/AddMCPModal.vue'
import AddCustomAPIModal from '~/components/AddCustomAPIModal.vue'
import IntegrationConnectionForm from '~/components/IntegrationConnectionForm.vue'
import EntityDashboardsWarning from '~/components/entity/EntityDashboardsWarning.vue'
import { useCan } from '~/composables/usePermissions'
import {
    getEffectiveStatus as deriveStatus,
    statusDotClass,
    statusLabelKey,
    needsConnectionSignIn,
    isSignedInByEmail,
    stopConnectionIndexing,
} from '~/composables/useConnectionStatus'
import type { Ref } from 'vue'

const dashWarning = ref<InstanceType<typeof EntityDashboardsWarning> | null>(null)

const props = defineProps<{
    modelValue: boolean
    // When used standalone (e.g. KnowledgeExplorer) the parent passes the
    // agent id + its connections directly. When omitted, we fall back to the
    // injected `integration` provided by the legacy agents layout.
    agent?: any
    dsId?: string
    connections?: any[]
}>()
const emit = defineEmits<{
    (e: 'update:modelValue', val: boolean): void
    (e: 'changed'): void
}>()

const isOpen = computed({
    get: () => props.modelValue,
    set: (v) => emit('update:modelValue', v),
})

const route = useRoute()
const toast = useToast()
const { t } = useI18n()
const { getErrorMessage } = useErrorMessage()

const integration = inject<Ref<any>>('integration', ref(null))
const fetchIntegration = inject<() => Promise<void>>('fetchIntegration', async () => {})

// Prefer explicit props (standalone use); fall back to the injected integration.
const dsId = computed(() => props.dsId ?? String(route.params.id || ''))
const connections = computed(() => props.connections ?? (integration.value?.connections || []))
const identityConnections = ref<Record<string, any>>({})
const displayConnections = computed(() => connections.value.map((conn: any) => ({
    ...conn,
    ...identityConnections.value[conn.id],
})))
const agentInfo = computed(() => props.agent ?? integration.value)
// A connector is nothing but its connection: the backend refuses to unlink
// its last one (delete the connector instead), so don't offer it.
const isConnector = computed(() => (agentInfo.value?.kind ?? null) === 'connector' || agentInfo.value?.is_connector === true)
const ready = computed(() => props.dsId != null || !!integration.value)
let identityRequest = 0
async function loadIdentityConnections() {
    const version = ++identityRequest
    if (!isOpen.value || !dsId.value) return
    const { data, error } = await useMyFetch(`/data_sources/${dsId.value}/connections`, { method: 'GET' })
    if (version !== identityRequest || error.value) return
    identityConnections.value = Object.fromEntries(((data.value as any[]) || []).map(conn => [conn.id, conn]))
}
watch([isOpen, dsId], () => { if (isOpen.value) loadIdentityConnections() }, { immediate: true })

// Linking/unlinking a connection to THIS agent is an agent-management action:
// anyone who can manage the agent may attach connections they have access to
// (the picker only lists connections the caller can see, and the API enforces
// per-connection read access on link). This is distinct from managing the
// shared connection object below.
const canLinkConnections = computed(() =>
    useCan('manage', { type: 'data_source', id: dsId.value })
)

// Editing / testing / reindexing mutates the SHARED connection (config,
// credentials, catalog) used by every agent it backs, so it stays gated by the
// per-connection `manage_connection` permission (org `manage_connections` and
// full_admin imply it) rather than agent-management.
function canManageConnection(conn: any) {
    return useCan('manage_connection', { type: 'connection', id: conn.id })
}
function canToggleIdentity(conn: any) {
    return conn.auth_policy === 'user_required' && !!conn.user_status?.can_switch_identity && canManageConnection(conn)
}
function identityLabel(conn: any) {
    return t(conn.user_status?.query_identity === 'service_account' ? 'schemaIdentity.serviceAccount' : 'schemaIdentity.myAccount')
}
const switchingIdentityId = ref<string | null>(null)
async function toggleIdentity(conn: any) {
    if (!canToggleIdentity(conn) || switchingIdentityId.value) return
    switchingIdentityId.value = conn.id
    const current = conn.user_status?.query_identity === 'service_account' ? 'service_account' : 'self'
    const target = current === 'self' ? 'service_account' : 'self'
    try {
        const { data, error } = await useMyFetch(`/connections/${conn.id}/query-identity`, {
            method: 'PATCH', body: { query_identity: target },
        })
        if (error.value) {
            toast.add({ title: t('data.switchIdentityFailed'), description: (error.value as any)?.data?.detail, color: 'red' })
            return
        }
        identityConnections.value = {
            ...identityConnections.value,
            [conn.id]: { ...conn, user_status: data.value },
        }
        await refresh()
        await loadIdentityConnections()
    } catch (error: any) {
        toast.add({ title: t('data.switchIdentityFailed'), description: error?.message, color: 'red' })
    } finally {
        switchingIdentityId.value = null
    }
}

// Refresh both the legacy layout (via inject) and the standalone parent (via emit).
async function refresh() {
    await fetchIntegration()
    emit('changed')
}

const signIn = useConnectionSignIn()
const signingInId = ref<string | null>(null)
const showCredentials = ref(false)
const credentialSource = ref<any>(null)
async function signInConnection(conn: any) {
    if (signingInId.value) return
    signingInId.value = conn.id
    let redirecting = false
    try {
        const result = await signIn.triggerUserSignIn(conn, { returnTo: route.fullPath })
        redirecting = result.redirecting
        if (redirecting) return
        if (result.error) toast.add({ title: t('agentsPage.toastSignInFailed'), description: result.error, color: 'red' })
        credentialSource.value = { id: dsId.value, type: conn.type, connection: conn, connections: [conn] }
        showCredentials.value = true
    } catch (error: any) {
        toast.add({ title: t('agentsPage.toastSignInFailed'), description: error?.message || String(error), color: 'red' })
    } finally {
        if (!redirecting) signingInId.value = null
    }
}
async function onCredentialsSaved() {
    showCredentials.value = false
    await refresh()
}

const testingConnectionId = ref<string | null>(null)
const testResults = ref<Record<string, any>>({})
const showEditModal = ref(false)
const editingConnection = ref<any>(null)
const showLinkPicker = ref(false)
const linkSearch = ref('')
const linkSearchInput = ref<any>(null)
const selectedIds = ref<string[]>([])
// Per-connection refusal from the last attempt, shown on its row.
const linkErrors = ref<Record<string, string>>({})
const loadingOrgConnections = ref(false)
const orgConnections = ref<any[]>([])
const isLinking = ref(false)

// Offer only connections the caller (a) hasn't already linked and (b) may build
// agents on — per-connection `create_data_sources`, the same permission the link
// API enforces. Keeps the picker in sync with what the backend will accept.
const availableConnections = computed(() => {
    const linked = new Set(connections.value.map((c: any) => c.id))
    return orgConnections.value.filter((c) =>
        !linked.has(c.id) &&
        useCan('create_data_sources', { type: 'connection', id: c.id })
    )
})

// Healthy connections first, then by name; the search matches the name and the
// type ("postgres", "mcp"), so a long org list narrows in a few keystrokes.
const LINK_STATUS_RANK: Record<string, number> = { success: 0, indexing: 1, unknown: 2, sign_in_required: 3, indexing_failed: 4, error: 5 }
const filteredConnections = computed(() => {
    const q = linkSearch.value.trim().toLowerCase()
    const rank = (c: any) => LINK_STATUS_RANK[deriveStatus(c)] ?? 2
    return availableConnections.value
        .filter((c) => !q || [c.name, c.type, c.connector_key].some((v) => String(v || '').toLowerCase().includes(q)))
        .sort((a, b) => rank(a) - rank(b) || String(a.name || '').localeCompare(String(b.name || ''), undefined, { sensitivity: 'base', numeric: true }))
})
// 2.25rem per row + the list's own padding, capped at its max-h-64 (16rem).
const linkListMinHeight = computed(() => `${Math.min(availableConnections.value.length * 2.25 + 0.5, 16)}rem`)
function isSelected(id: string) { return selectedIds.value.includes(id) }
function setSelected(id: string, on: boolean) {
    if (isLinking.value) return
    selectedIds.value = on ? [...selectedIds.value.filter((x) => x !== id), id] : selectedIds.value.filter((x) => x !== id)
}
function clearSelection() { selectedIds.value = [] }

function getConnectionEffective(conn: any) {
    const local = testResults.value[conn.id]
    if (local) return local.success ? 'success' : 'error'
    return deriveStatus(conn)
}

function connectionCounts(conn: any) {
    // Embedded counts are viewer-scoped; do not substitute a shared discovery
    // total for personal access, or call a files catalog "tables".
    if (needsConnectionSignIn(conn)) return []
    const values = [
        { key: 'agentsPage.countTools', value: conn.tool_count },
        { key: 'agentsPage.countFiles', value: conn.file_count ?? (conn.data_shape === 'files' ? conn.table_count : undefined) },
        { key: 'agentsPage.countTables', value: conn.data_shape === 'files' ? undefined : conn.table_count },
    ]
    return values.filter(c => typeof c.value === 'number' && c.value > 0)
}
function getStatusLabel(conn: any) { return t(statusLabelKey(getConnectionEffective(conn) as any)) }

function getEditFormValues(conn: any) {
    // Prefer the freshly-fetched detail: the embedded connection payload can
    // lack config, and has_credentials must reflect the server state (it
    // decides whether the credentials section opens locked).
    const d = editingDetails.value
    return {
        management_auth: d?.management_auth,
        last_connection_status: d?.last_connection_status,
        last_connection_checked_at: d?.last_connection_checked_at,
        name: d?.name ?? conn.name,
        config: d?.config ?? conn.config ?? {},
        auth_policy: d?.auth_policy ?? conn.auth_policy ?? 'system_only',
        member_bindings: d?.member_bindings ?? null,
        has_credentials: d?.has_credentials ?? true,
        credentials: d?.credentials_meta ?? {},
    }
}

async function testConnection(connectionId: string) {
    if (testingConnectionId.value) return
    testingConnectionId.value = connectionId
    testResults.value[connectionId] = null
    try {
        const { data, error } = await useMyFetch(`/connections/${connectionId}/test`, { method: 'POST' })
        // useMyFetch resolves (never throws) on HTTP errors — surface them as a
        // failed test instead of silently showing nothing.
        if (error.value) {
            const detail = (error.value as any)?.data?.detail || (error.value as any)?.message
            testResults.value[connectionId] = { success: false, message: detail || t('data.testFailed') }
        } else {
            testResults.value[connectionId] = (data as any)?.value || null
        }
        await refresh()
    } finally {
        testingConnectionId.value = null
    }
}

const stoppingIndexing = ref<Record<string, boolean>>({})
async function stopIndexing(conn: any) {
    if (stoppingIndexing.value[conn.id]) return
    stoppingIndexing.value = { ...stoppingIndexing.value, [conn.id]: true }
    try {
        await stopConnectionIndexing(String(conn.id), conn.indexing?.scope === 'user' ? 'user' : 'org')
        await refresh()
    } catch (e: any) {
        toast.add({ title: t('data.stopFailed'), description: e?.data?.detail || String(e), color: 'red' })
    } finally {
        stoppingIndexing.value = { ...stoppingIndexing.value, [conn.id]: false }
    }
}

async function reindexConnection(connectionId: string) {
    const { error } = await useMyFetch(`/connections/${connectionId}/reindex`, { method: 'POST' })
    if (error.value) {
        toast.add({ title: t('data.reindexFailed'), description: (error.value as any)?.data?.detail, color: 'red' })
        return
    }
    await refresh()
}

const loadingEditDetails = ref(false)
const editingDetails = ref<any>(null)
const showMcpEditModal = ref(false)
const showCustomApiEditModal = ref(false)
const showIntegrationEditModal = ref(false)
// Integration-managed types whose config is NOT the SQL-flavored ConnectForm
// shape. Same routing as ConnectionDetailModal.openEdit.
const _INTEGRATION_TYPES = ['onedrive', 'google_drive', 'outlook_mail', 'gmail_mail', 'teams_messages', 'slack_messages']
async function openEditModal(conn: any) {
    editingConnection.value = conn
    editingDetails.value = null
    // MCP / Custom API / OAuth integrations store different config shapes —
    // the generic ConnectForm would rewrite their config with the wrong fields.
    if (conn?.type === 'mcp') { showMcpEditModal.value = true; return }
    if (conn?.type === 'custom_api') { showCustomApiEditModal.value = true; return }
    if (_INTEGRATION_TYPES.includes(conn?.type)) { showIntegrationEditModal.value = true; return }
    showEditModal.value = true
    loadingEditDetails.value = true
    try {
        const { data, error } = await useMyFetch(`/connections/${conn.id}`, { method: 'GET' })
        if (!error.value && data.value) editingDetails.value = data.value
    } finally {
        loadingEditDetails.value = false
    }
}

function handleEditSuccess() {
    showEditModal.value = false
    showMcpEditModal.value = false
    showCustomApiEditModal.value = false
    showIntegrationEditModal.value = false
    editingConnection.value = null
    editingDetails.value = null
    refresh()
}

function closeLinkPicker() {
    showLinkPicker.value = false
    linkSearch.value = ''
    selectedIds.value = []
    linkErrors.value = {}
}
async function toggleLinkPicker() {
    if (showLinkPicker.value) { closeLinkPicker(); return }
    showLinkPicker.value = true
    loadingOrgConnections.value = true
    nextTick(() => linkSearchInput.value?.input?.focus?.())
    try {
        const response = await useMyFetch('/connections', { method: 'GET' })
        orgConnections.value = (response.data as any)?.value || []
    } finally {
        loadingOrgConnections.value = false
    }
}
// A reopened modal starts clean, not on a stale selection.
watch(isOpen, (open) => { if (!open) closeLinkPicker() })

async function linkSelected() {
    if (!selectedIds.value.length || isLinking.value) return
    isLinking.value = true
    linkErrors.value = {}
    const ids = [...selectedIds.value]
    const failed: Record<string, string> = {}
    let linked = 0
    try {
        // One request per connection, in order: the API links a single
        // connection, and each link syncs that connection's tables into the agent.
        for (const id of ids) {
            // useMyFetch resolves (never throws) on HTTP errors — check error.value,
            // otherwise a failed link would still count as linked.
            const { error } = await useMyFetch(`/data_sources/${dsId.value}/connections/${id}`, { method: 'POST' })
            if (error.value) failed[id] = getErrorMessage(error.value, (error.value as any)?.data?.detail || t('data.linkFailed'))
            else linked++
        }
        if (linked) {
            toast.add({ title: t('data.connectionsLinked', { n: linked }, linked), color: 'green' })
            await refresh()
        }
        const failedIds = Object.keys(failed)
        if (failedIds.length) {
            // Keep the picker open on what was refused: each row says why.
            selectedIds.value = failedIds
            linkErrors.value = failed
            toast.add({ title: t('data.connectionsNotLinked', { n: failedIds.length }, failedIds.length), color: 'red' })
        } else {
            closeLinkPicker()
        }
    } finally {
        isLinking.value = false
    }
}

async function unlinkConnection(connectionId: string) {
    // The last connection can go too: the agent stays, with no data connection.
    const last = connections.value.length <= 1
    // Lists the published dashboards that use it through this agent: their
    // next refresh fails, and their owners are told after.
    const question = last ? t('connectionlessAgent.unlinkLastConfirm') : t('data.unlinkConfirm')
    const ok = dashWarning.value
        ? await dashWarning.value.ask(connectionId, 'unlink', {
            url: `/api/data_sources/${encodeURIComponent(String(dsId.value))}/connections/${encodeURIComponent(connectionId)}/dashboards`,
            body: question,
        })
        : confirm(question)
    if (!ok) return
    const { error } = await useMyFetch(`/data_sources/${dsId.value}/connections/${connectionId}`, { method: 'DELETE' })
    if (error.value) {
        // Typed server errors arrive localized: a refused unlink names the
        // stage and the database reason (data_source.unlink_failed), or says
        // another operation held the tables (data_source.unlink_busy). It
        // stays until closed so it can be read out to support; long
        // constraint names wrap instead of running off the toast.
        toast.add({ title: t('data.unlinkFailed'), description: getErrorMessage(error.value, (error.value as any)?.data?.detail), color: 'red', timeout: 0, ui: { description: '[overflow-wrap:anywhere]' } })
        return
    }
    toast.add({ title: t('data.connectionUnlinked'), color: 'green' })
    await refresh()
}
</script>
