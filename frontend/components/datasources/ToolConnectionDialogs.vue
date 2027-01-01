<template>
  <!-- Edit: the connection's own form, straight away (Settings | Tools). -->
  <ConnectionDetailModal v-model="editOpen" edit-only :edit-tab="editTab" :connection="editing" @updated="emit('connections-changed')" @tools-changed="emit('tools-changed')" />

  <AddMCPModal v-model="mcpOpen" :existing-connections="existingOf('mcp')" @created="onCreated" />
  <AddCustomAPIModal v-model="customApiOpen" :existing-connections="existingOf('custom_api')" @created="onCreated" />

  <!-- The shared confirmation: shows what the delete affects and waits for it. -->
  <UModal v-model="deleteOpen" :ui="{ width: 'sm:max-w-sm' }">
    <div class="p-5" data-testid="tools-delete-connection-modal">
      <h3 class="text-sm font-semibold mb-2">{{ $t('data.deleteConnection') }}</h3>
      <p class="text-xs text-ink-muted mb-3 break-words" dir="auto">{{ deleting?.name }}</p>
      <ConnectionDeleteAction
        v-if="deleteOpen && deleting"
        :key="deleting.id"
        :connection="deleting"
        auto-confirm
        @cancel="deleteOpen = false"
        @deleted="onDeleted"
      />
    </div>
  </UModal>
</template>

<script setup lang="ts">
// Everything the tool list's connection buttons open: add, edit and delete a
// tool connection of one agent. It lives inside ToolsSelector, so the buttons
// work wherever the list is shown and no page has to wire them up.
import AddMCPModal from '~/components/AddMCPModal.vue'
import AddCustomAPIModal from '~/components/AddCustomAPIModal.vue'
import ConnectionDetailModal from '~/components/ConnectionDetailModal.vue'
import ConnectionDeleteAction from '~/components/ConnectionDeleteAction.vue'
import { useCan } from '~/composables/usePermissions'

const props = defineProps<{ dsId: string; connections: any[] }>()
const emit = defineEmits<{
  // The agent's connections, or a connection's settings, are not what they were.
  (e: 'connections-changed'): void
  // Only the connection-level tool settings (on/off, policy, lock) changed.
  (e: 'tools-changed'): void
}>()

const { t } = useI18n()
const toast = useToast()
const { getErrorMessage } = useErrorMessage()

// Connections of the organization that could be attached instead of creating
// one. Attaching needs create_data_sources on the connection.
const orgConnections = ref<any[]>([])
async function loadOrgConnections() {
  const { data } = await useMyFetch<any[]>('/connections', { method: 'GET' })
  orgConnections.value = Array.isArray(data.value) ? data.value : []
}
onMounted(loadOrgConnections)
function existingOf(type: string) {
  const linked = new Set((props.connections || []).map((c: any) => String(c.id)))
  return orgConnections.value.filter((c: any) => c.type === type && !linked.has(String(c.id))
    && useCan('create_data_sources', { type: 'connection', id: String(c.id) }))
}
/** Whether "Add" leads anywhere: a new connection, or an existing one to attach. */
function canAdd(type: string) {
  return useCan('create_connections') || existingOf(type).length > 0
}

const mcpOpen = ref(false)
const customApiOpen = ref(false)
function openAdd(type: 'mcp' | 'custom_api') {
  if (type === 'mcp') mcpOpen.value = true
  else customApiOpen.value = true
}

// The form created (or picked) a connection of the organization: attach it to
// this agent. useMyFetch resolves on HTTP errors, so each step reads `error`.
async function onCreated(conn?: any, meta?: { existing?: boolean }) {
  if (!conn?.id) return
  // Its creator owns a new connection: re-read the session so this person's
  // per-connection permissions show without a reload.
  if (!meta?.existing) { try { await useAuth().getSession() } catch { /* the next load has them */ } }
  const link = await useMyFetch(`/data_sources/${props.dsId}/connections/${conn.id}`, { method: 'POST' })
  if (link.error.value) {
    toast.add({ title: t('agentsPage.connectionLinkFailed'), description: getErrorMessage(link.error.value, ''), color: 'red' })
  } else {
    if (meta?.existing) toast.add({ title: t('agentsPage.connectionLinked'), color: 'green' })
    if (useCan('manage_connection', { type: 'connection', id: String(conn.id) })) {
      const refreshed = await useMyFetch(`/connections/${conn.id}/refresh-tools`, { method: 'POST' })
      // With a sign-in of each person's own, the tools come with their sign-in.
      if (refreshed.error.value && conn.auth_policy !== 'user_required') {
        toast.add({ title: t('toolsSelector.refreshFailed'), description: getErrorMessage(refreshed.error.value, ''), color: 'red' })
      }
    }
  }
  void loadOrgConnections()
  emit('connections-changed')
}

const editOpen = ref(false)
const editTab = ref<'settings' | 'tools'>('settings')
const editing = ref<any>(null)
function openEdit(conn: any, tab: 'settings' | 'tools' = 'settings') {
  editing.value = conn
  editTab.value = tab
  editOpen.value = true
}

const deleteOpen = ref(false)
const deleting = ref<any>(null)
function openDelete(conn: any) {
  deleting.value = conn
  deleteOpen.value = true
}
function onDeleted() {
  deleteOpen.value = false
  void loadOrgConnections()
  emit('connections-changed')
}

defineExpose({ openAdd, openEdit, openDelete, canAdd })
</script>
