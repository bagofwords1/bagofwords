<template>
  <div :class="fill ? 'flex-1 min-h-0 flex flex-col' : ''">
    <div v-if="!ready" class="py-10 text-center text-ink-muted text-sm">{{ $t('common.loading') }}</div>
    <div v-else :class="fill ? 'flex-1 min-h-0 flex flex-col' : ''">
      <!-- Category tabs — only the ones this agent has (Files always available). -->
      <div v-if="tabs.length > 1" class="shrink-0 flex gap-1 border-b border-gray-200 dark:border-gray-700 mb-4">
        <button v-for="tab in tabs" :key="tab.key" type="button"
          class="px-3 py-2 text-sm font-medium -mb-px border-b-2 transition-colors"
          :class="active === tab.key ? 'border-blue-600 text-blue-600' : 'border-transparent text-gray-500 hover:text-gray-700 dark:text-gray-400'"
          @click="active = tab.key">{{ tab.label }}</button>
      </div>

      <div v-show="active === 'tables'" class="bg-white dark:bg-gray-900 rounded-lg" :class="fill ? 'flex-1 min-h-0 flex flex-col' : ''">
        <TablesSelector ref="tablesRef" :ds-id="dsId" schema="full" :connection-filter="tableConnectionIds"
          :fill="fill" :fullscreen-in-place="fullscreenInPlace" @fullscreen-change="$emit('fullscreen-change', $event)" :can-update="true" :show-refresh="true" :show-save="false" :show-header="true"
          :header-title="$t('agentSetup.tablesTitle')" :header-subtitle="$t('agentSetup.tablesSubtitle')"
          :show-stats="true" :skip-refresh-on-save="true" />
      </div>

      <div v-show="active === 'files'" class="bg-white dark:bg-gray-900 rounded-lg px-1" :class="fill ? 'flex-1 min-h-0 overflow-y-auto' : ''">
        <AgentFilesPanel :key="filesKey" :ds-id="dsId" :can-update="true" @edit-connection="openFileConnection" />
      </div>

      <div v-show="active === 'tools'" class="bg-white dark:bg-gray-900 rounded-lg" :class="fill ? 'flex-1 min-h-0 overflow-y-auto' : ''">
        <ToolsSelector
          :ds-id="dsId" :connections="toolConns" :can-update="true"
          @connections-changed="loadConnections"
        />
      </div>

      <div v-if="showContinue" class="shrink-0 mt-4 flex items-center gap-3 justify-start rtl:flex-row-reverse">
        <button type="button" :disabled="saving" @click="saveAndContinue"
          class="px-4 py-2 text-sm font-medium text-white rounded-lg bg-blue-600 hover:bg-blue-700 disabled:bg-gray-400">
          {{ saving ? $t('data.saving') : continueLabel || $t('agentSetup.saveAndContinue') }}
        </button>
        <slot name="continue-actions" />
      </div>
    </div>
    <ConnectionDetailModal v-model="fileConnectionOpen" :connection="fileConnection" @updated="onFileConnectionUpdated" />
  </div>
</template>

<script setup lang="ts">
import TablesSelector from '@/components/datasources/TablesSelector.vue'
import AgentFilesPanel from '@/components/datasources/AgentFilesPanel.vue'
import ToolsSelector from '@/components/datasources/ToolsSelector.vue'
import ConnectionDetailModal from '~/components/ConnectionDetailModal.vue'

// `fill`: stretch to the parent's height (a bounded flex column) and let the
// active panel scroll or grow inside it, instead of sizing to content.
const props = withDefaults(defineProps<{ dsId: string; fill?: boolean; fullscreenInPlace?: boolean; showContinue?: boolean; continueLabel?: string }>(), {
  showContinue: true,
})
const emit = defineEmits(['saved', 'fullscreen-change'])
const { t } = useI18n()

const connections = ref<any[]>([])
const registryByType = ref<Record<string, any>>({})
const ready = ref(false)
const active = ref<'tables' | 'files' | 'tools'>('files')
const tablesRef = ref<any>(null)
const saving = ref(false)

const shapeOf = (c: any) => registryByType.value[c.type]?.data_shape
  || (['mcp', 'custom_api', 'remote_ssh', 'remote_smb'].includes(c.type) ? 'tools' : undefined)
const tableConns = computed(() => connections.value.filter((c: any) =>
  c.has_file_tables || ['tables', 'objects'].includes(shapeOf(c))
))
// Built-in connectors with actions keep their Files or Tables tab and also get Tools.
const ACTION_TYPES = ['outlook_mail', 'teams_messages', 'exchange_onprem', 'freshdesk']
const toolConns = computed(() => connections.value.filter((c: any) => shapeOf(c) === 'tools' || ACTION_TYPES.includes(c.type)))
const tableConnectionIds = computed(() => tableConns.value.map((c: any) => String(c.id)).join(','))

const tabs = computed(() => {
  const out: { key: 'tables' | 'files' | 'tools'; label: string }[] = []
  if (tableConns.value.length) out.push({ key: 'tables', label: t('agentsPage.tables') })
  out.push({ key: 'files', label: t('agentsPage.files') })
  if (toolConns.value.length) out.push({ key: 'tools', label: t('agentsPage.tools') })
  return out
})

/** Re-read the agent's connections; the open tab stays unless it is gone. */
async function loadConnections() {
  const { data, error } = await useMyFetch<any[]>(`/data_sources/${props.dsId}/connections`, { method: 'GET' })
  if (!error.value) connections.value = data.value || []
  if (!tabs.value.some(tab => tab.key === active.value)) active.value = tabs.value[0]?.key || 'files'
}
async function load() {
  try {
    const [reg] = await Promise.all([
      useMyFetch('/available_data_sources', { method: 'GET' }),
      loadConnections(),
    ])
    for (const entry of (reg.data.value as any[]) || []) registryByType.value[entry.type] = entry
  } catch (e) { /* non-fatal */ } finally {
    ready.value = true
    active.value = tabs.value[0]?.key || 'files'
  }
}
watch(() => props.dsId, load, { immediate: true })

// "Edit scope" on a file connection.
const fileConnectionOpen = ref(false)
const fileConnection = ref<any>(null)
const filesKey = ref(0)
function openFileConnection(conn: any) {
  fileConnection.value = conn
  fileConnectionOpen.value = true
}
async function onFileConnectionUpdated() {
  await loadConnections()
  filesKey.value++
}

async function saveAndContinue() {
  if (saving.value) return
  saving.value = true
  try {
    if (tablesRef.value && typeof tablesRef.value.save === 'function' && await tablesRef.value.save() === false) return
    emit('saved')
  } finally { saving.value = false }
}
</script>
