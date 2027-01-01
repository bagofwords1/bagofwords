<template>
  <!-- Settings | Tools of a saved tool connection, for the forms that have no
       tabs of their own. The settings stay mounted, so nothing typed is lost. -->
  <div>
    <div v-if="canManage" class="flex gap-5 mb-4 border-b border-line" role="tablist" data-testid="connection-modal-tabs">
      <button
        v-for="key in (['settings', 'tools'] as const)"
        :key="key"
        type="button"
        role="tab"
        :aria-selected="tab === key"
        class="relative -mb-px pb-2 text-sm border-b-2 transition-colors"
        :class="tab === key ? 'border-blue-500 text-ink font-medium' : 'border-transparent text-ink-muted hover:text-ink'"
        :data-testid="`connection-tab-${key}`"
        @click="tab = key"
      >{{ key === 'tools' ? $t('connectionTools.tab') : $t('connectionQueries.tabSettings') }}</button>
    </div>
    <div v-if="tab === 'tools'" class="max-h-[70vh] overflow-y-auto" role="tabpanel">
      <ConnectionToolsPanel
        :connection-id="String(connection.id)"
        :connection-type="connection.type"
        active
        :can-manage="canManage"
        :can-sign-in="connection.allowed_user_auth_modes?.includes('oauth')"
        @changed="emit('tools-changed')"
      />
    </div>
    <div v-show="tab === 'settings'"><slot /></div>
  </div>
</template>

<script setup lang="ts">
import ConnectionToolsPanel from '~/components/datasources/ConnectionToolsPanel.vue'
import { useCan } from '~/composables/usePermissions'

const props = defineProps<{ connection: any; initialTab?: 'settings' | 'tools' }>()
const emit = defineEmits<{ (e: 'tools-changed'): void }>()

const canManage = computed(() => useCan('manage_connection', { type: 'connection', id: String(props.connection?.id) }))
const tab = ref<'settings' | 'tools'>(props.initialTab === 'tools' && canManage.value ? 'tools' : 'settings')
</script>
