<template>
  <UModal v-model="isOpen" :ui="{ width: 'sm:max-w-4xl' }">
    <div class="p-6">
      <h2 class="text-lg font-semibold mb-4">{{ isEditMode ? $t('data.capiEditTitle') : $t('data.capiConnectTitle') }}</h2>
      <component
        :is="isEditMode ? ConnectionSettingsTabs : 'div'"
        v-if="isOpen"
        v-bind="isEditMode ? { connection: editConnection, initialTab, onToolsChanged: () => emit('tools-changed') } : {}"
      >
        <CustomAPIConnectionForm
          :editConnection="editConnection"
          :existingConnections="existingConnections"
          @saved="handleSaved"
          @cancel="isOpen = false"
        />
      </component>
    </div>
  </UModal>
</template>

<script setup lang="ts">
import ConnectionSettingsTabs from '~/components/datasources/ConnectionSettingsTabs.vue'
import CustomAPIConnectionForm from '~/components/CustomAPIConnectionForm.vue'

const isOpen = defineModel<boolean>({ default: false })
const props = defineProps<{
  editConnection?: any
  existingConnections?: any[]
  // The tab an edit opens on.
  initialTab?: 'settings' | 'tools'
}>()
const emit = defineEmits<{
  (e: 'created', connection: any, meta?: { existing?: boolean }): void
  (e: 'tools-changed'): void
}>()

const toast = useToast()
const { t } = useI18n()
const isEditMode = computed(() => !!props.editConnection)

function handleSaved(connection: any, meta?: { existing?: boolean }) {
  // "Use existing connection" saves nothing here — the parent links it to the
  // agent and toasts the real outcome, so a success toast now would be a lie.
  if (!meta?.existing) {
    toast.add({ title: isEditMode.value ? t('data.connectionUpdated') : t('data.capiConnected'), color: 'green' })
  }
  isOpen.value = false
  emit('created', connection, meta)
}
</script>
