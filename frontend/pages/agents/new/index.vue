<template>
  <div class="flex ps-2 md:ps-4 text-sm mx-auto md:w-1/2 md:pt-10">
    <div class="w-full px-4 ps-0 py-4">
      <div>
        <h1 class="text-lg font-semibold text-center">Create Data Agent</h1>
        <p class="mt-2 text-gray-500 dark:text-gray-400 text-center">Set data source, select tables, and define additional context</p>
      </div>

      <WizardSteps class="mt-7" current="connect" />

      <!-- Loading connections -->
      <div v-if="loadingConnections" class="flex flex-col items-center justify-center py-16">
        <Spinner class="h-4 w-4 text-ink-muted" />
        <p class="text-sm text-gray-500 dark:text-gray-400 mt-2">Loading connections...</p>
      </div>

      <div v-else class="mt-6 bg-white dark:bg-gray-900 rounded-lg border border-gray-200 dark:border-gray-700 p-4">
        <!-- Agent name -->
        <div class="mb-4">
          <label class="block text-sm font-medium text-gray-700 dark:text-gray-300 mb-1">
            Name <span class="text-red-500">*</span>
          </label>
          <UInput
            v-model="agentName"
            placeholder="e.g., Sales, Marketing, Finance"
            size="lg"
            :disabled="creatingFromConnection"
          />
        </div>

        <!-- Connection selector (multi-select for existing connections) -->
        <div class="mb-4">
          <label class="block text-sm font-medium text-gray-700 dark:text-gray-300 mb-1">
            Connections <span class="font-normal text-ink-muted">{{ $t('connectionlessAgent.optional') }}</span>
          </label>
          <USelectMenu
            v-model="selectedConnections"
            :options="connections"
            placeholder="Select connections"
            size="lg"
            :disabled="creatingFromConnection"
            by="id"
            multiple
            searchable
            searchable-placeholder="Search connections..."
            option-attribute="name"
            :search-attributes="['name', 'type']"
          >
            <template #label>
              <div v-if="selectedConnections.length > 0" class="flex items-center gap-1.5 flex-wrap">
                <template v-for="conn in selectedConnections" :key="conn.id">
                  <div class="flex items-center gap-1 bg-gray-100 dark:bg-gray-800 rounded px-1.5 py-0.5">
                    <DataSourceIcon :type="conn.type" :connector-key="conn.connector_key" class="h-3.5 flex-shrink-0" />
                    <span class="text-xs truncate max-w-[100px]">{{ conn.name }}</span>
                  </div>
                </template>
              </div>
              <span v-else class="text-ink-muted">Select connections</span>
            </template>
            <template #option="{ option }">
              <div class="flex items-center gap-2 w-full">
                <DataSourceIcon :type="option.type" :connector-key="option.connector_key" class="h-4 flex-shrink-0" />
                <div class="flex-1 min-w-0">
                  <div class="font-medium truncate">{{ option.name }}</div>
                  <div class="text-2xs text-ink-muted">
                    {{ connectionCountLabel(option) }} · {{ option.agent_count || 0 }} agents
                  </div>
                </div>
              </div>
            </template>
          </USelectMenu>
          <p v-if="selectedConnections.length === 0" class="mt-1.5 text-xs text-ink-muted">
            {{ $t('connectionlessAgent.createHint') }}
          </p>
          <button
            type="button"
            class="mt-2 inline-flex items-center gap-1.5 text-xs text-blue-600 hover:text-blue-700"
            v-if="canCreateConnection"
            :disabled="creatingFromConnection"
            @click="showAddConnectionModal = true"
          >
            <UIcon name="heroicons-plus-circle" class="h-3.5 w-3.5" />
            <span>Create new connection</span>
          </button>
        </div>

        <!-- Connections are optional: with none, the agent is instructions,
             files and a description, and a connection can be linked later. -->
        <div>
          <div v-if="selectedConnections.length > 0" class="flex items-center gap-2 mb-4">
            <UToggle v-model="useLlmSync" :disabled="creatingFromConnection" size="xs" color="blue" />
            <span class="text-xs text-gray-700 dark:text-gray-300">Use LLM to learn agent</span>
          </div>

          <div v-if="errorMessage" class="p-3 bg-red-50 dark:bg-red-950 text-red-700 dark:text-red-300 rounded-lg text-sm mb-4">
            {{ errorMessage }}
          </div>

          <div class="flex justify-between items-center pt-4 border-t border-gray-100 dark:border-gray-800">
            <NuxtLink to="/agents" class="text-sm text-gray-500 dark:text-gray-400 hover:text-gray-700 dark:hover:text-gray-300">
              ← Cancel
            </NuxtLink>
            <UButton
              color="blue"
              size="xs"
              :loading="creatingFromConnection"
              :disabled="!canSubmitExisting"
              @click="createAgentFromExistingConnection"
            >
              Save & Continue
            </UButton>
          </div>
        </div>
      </div>

      <!-- Add Connection Modal -->
      <AddConnectionModal v-model="showAddConnectionModal" :skipSuccessStep="true" @created="handleNewConnectionCreated" />
    </div>
  </div>
</template>

<script setup lang="ts">
definePageMeta({ auth: true })
import { useCan } from '~/composables/usePermissions'
import Spinner from '~/components/Spinner.vue'
import WizardSteps from '@/components/datasources/WizardSteps.vue'
import AddConnectionModal from '~/components/AddConnectionModal.vue'
import { connectionCatalogLabel } from '~/composables/useCatalogCount'

const route = useRoute()

interface Connection {
  id: string
  name: string
  type: string
  connector_key?: string | null
  // Registry data_shape (tables | files | objects | tools) — drives which noun
  // the catalog count uses. Sent by GET /connections.
  data_shape?: string
  table_count?: number
  tool_count?: number
  agent_count?: number
}

// "11 files" / "3 tools" / "12 tables" — the noun follows the connection's
// data_shape rather than a hardcoded type list.
const connectionCountLabel = connectionCatalogLabel

const connections = ref<Connection[]>([])
const loadingConnections = ref(true)
const selectedConnections = ref<Connection[]>([])
const agentName = ref('')
const useLlmSync = ref(true)
const creatingFromConnection = ref(false)
const errorMessage = ref('')
const showAddConnectionModal = ref(false)

// Creating a connection needs `create_connections` (POST /connections); without
// it the button would only lead to a 403.
const canCreateConnection = computed(() => useCan('create_connections'))

async function handleNewConnectionCreated(connectionData: any) {
  // The creator owns the new connection — refresh the session so its
  // per-connection permissions reach the permission store.
  try { await useAuth().getSession() } catch {}
  // Refresh connections list
  await loadConnections()

  // Select the newly created connection — and ONLY it. Creating a connection
  // from this screen is an explicit "build the agent on this" action, but the
  // page auto-selects the single pre-existing connection on mount, so appending
  // silently produced a two-connection agent (observed: a Fabric agent that also
  // carried Power BI, showing both catalogs in its Select Tables step).
  if (connectionData?.id) {
    const newConn = connections.value.find(c => c.id === connectionData.id)
    if (newConn) {
      selectedConnections.value = [newConn]
    }
  }
}

const canSubmitExisting = computed(() => {
  // Only a name is required: connections are optional.
  return (
    agentName.value.trim().length > 0 &&
    !creatingFromConnection.value
  )
})

async function loadConnections() {
  loadingConnections.value = true
  try {
    const response = await useMyFetch('/connections', { method: 'GET' })
    const all = (response.data.value || []) as Connection[]
    // Only offer connections the user can actually build an agent on, so we
    // don't surface a connection that would be rejected on Save.
    connections.value = all.filter(c =>
      useCan('create_data_sources', { type: 'connection', id: (c as any).id })
    )
  } catch (err) {
    console.error('Failed to load connections:', err)
  } finally {
    loadingConnections.value = false
  }
}

async function createAgentFromExistingConnection() {
  if (!agentName.value.trim()) return
  const noConnections = selectedConnections.value.length === 0
  creatingFromConnection.value = true
  errorMessage.value = ''

  try {
    const payload = {
      name: agentName.value.trim(),
      connection_ids: selectedConnections.value.map(c => c.id),
      // Nothing to learn from without a connection.
      use_llm_sync: noConnections ? false : useLlmSync.value,
      is_public: false,
      // Built through "New agent" = an analysis agent, whatever it connects
      // to (an MCP wrapped here is a curated agent, not a personal connector).
      kind: 'agent',
      generate_summary: false,
      generate_conversation_starters: false,
      generate_ai_rules: false,
    }

    const response = await useMyFetch('/data_sources', {
      method: 'POST',
      body: payload,
    })

    if (response.error.value) {
      const errData = (response.error.value as any).data as any
      errorMessage.value = errData?.detail || 'Failed to create agent'
      return
    }

    const result = response.data.value as any
    if (result?.id) {
      // The creator now manages the agent: refresh per-agent permissions.
      try { await useAuth().getSession() } catch {}
      // No connection, no tables to select: straight to the context step.
      navigateTo(noConnections ? `/agents/new/${result.id}/context` : `/agents/new/${result.id}/schema`)
    } else {
      navigateTo('/agents')
    }
  } catch (err: any) {
    errorMessage.value = err?.message || 'An error occurred'
  } finally {
    creatingFromConnection.value = false
  }
}

onMounted(async () => {
  await loadConnections()

  const forcedNew = String(route.query.mode || '') === 'new_connection'
  const connectionParam = route.query.connection as string

  // Pre-select connection if passed via query param (from AddConnectionModal)
  if (connectionParam) {
    const matchingConn = connections.value.find(c => c.id === connectionParam)
    if (matchingConn) {
      selectedConnections.value = [matchingConn]
    }
  } else if (forcedNew) {
    // Open Add Connection modal only when asked to. With no connections the
    // form stays usable: an agent can be created without one.
    showAddConnectionModal.value = true
  } else if (connections.value.length === 1) {
    // Single connection - auto-select it
    selectedConnections.value = [connections.value[0]]
  }
})
</script>
