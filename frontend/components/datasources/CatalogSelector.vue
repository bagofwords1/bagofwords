<template>
  <div class="p-1">
    <div v-if="loading" class="py-10 text-center text-ink-muted text-sm">{{ $t('common.loading') }}</div>

    <template v-else>
      <!-- File connections → scope view (one card per file connection) -->
      <div v-if="fileConnections.length" class="mb-6">
        <FileSourceScope
          :connections="fileConnections"
          :registry-by-type="registryByType"
          :show-header="true"
          :header-title="$t('agentSetup.fileSources')"
          :show-save="false" />
      </div>

      <!-- One selection and graph across table connections, including onboarding. -->
      <div v-if="tableConnections.length" class="mb-6">
        <TablesSelector
          ref="tablesRef"
          :ds-id="dsId"
          schema="full"
          :connection-filter="tableConnections.map(conn => conn.id).join(',')"
          :can-update="canUpdate"
          :show-refresh="true"
          :show-save="false"
          :show-header="false"
          :show-stats="true"
          :item-noun="tableNoun" />
      </div>

      <!-- Tool / MCP connections → the tools picker (per-connection internally) -->
      <div v-if="toolConnections.length" class="mb-6">
        <ToolsSelector
          :ds-id="dsId"
          :connections="toolConnections"
          :can-update="canUpdate"
          @connections-changed="$emit('connections-changed')" />
      </div>

      <div v-if="!fileConnections.length && !tableConnections.length && !toolConnections.length"
           class="py-10 text-center text-sm text-gray-500 dark:text-gray-400">
        {{ $t('agentSetup.noConnections') }}
      </div>

      <div v-if="showContinue" class="mt-2 flex justify-start rtl:justify-end px-1">
        <button type="button" :disabled="saving" @click="saveAndContinue"
                class="px-4 py-2 text-sm font-medium text-white rounded-lg bg-blue-600 hover:bg-blue-700 disabled:bg-gray-400">
          {{ saving ? $t('data.saving') : continueLabel || $t('agentSetup.saveAndContinue') }}
        </button>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import TablesSelector from '@/components/datasources/TablesSelector.vue'
import ToolsSelector from '@/components/datasources/ToolsSelector.vue'
import FileSourceScope from '@/components/datasources/FileSourceScope.vue'
import { nounFor } from '@/composables/useCatalogCount'

const props = withDefaults(defineProps<{
  dsId: string
  connections: any[]
  registryByType: Record<string, any>
  loading?: boolean
  canUpdate?: boolean
  showContinue?: boolean
  continueLabel?: string
}>(), {
  loading: false,
  canUpdate: true,
  showContinue: false,
})
const emit = defineEmits(['saved', 'connections-changed'])

const shapeOf = (c: any) => props.registryByType[c.type]?.data_shape
  || (['mcp', 'custom_api', 'remote_ssh', 'remote_smb'].includes(c.type) ? 'tools' : 'tables')

const fileConnections = computed(() => (props.connections || []).filter((c) => shapeOf(c) === 'files'))
const toolConnections = computed(() => (props.connections || []).filter((c) => shapeOf(c) === 'tools'))
const tableConnections = computed(() => (props.connections || []).filter((c) => {
  const s = shapeOf(c); return s !== 'files' && s !== 'tools'
}))

// One table-shaped connection keeps its own noun (Neo4j: node and
// relationship types; MongoDB: collections); several fall back to tables.
const tableNoun = computed(() => {
  const only = tableConnections.value.length === 1 ? tableConnections.value[0] : null
  return nounFor(only ? shapeOf(only) : 'tables', only ? props.registryByType[only.type]?.catalog_nouns : null)
})

const tablesRef = ref<InstanceType<typeof TablesSelector> | null>(null)

const saving = ref(false)
async function saveAndContinue() {
  if (saving.value) return
  saving.value = true
  try {
    if (tablesRef.value && await tablesRef.value.save() === false) return
    emit('saved')
  } finally {
    saving.value = false
  }
}
</script>
