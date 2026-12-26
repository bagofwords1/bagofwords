<template>
  <div class="relative flex flex-col h-full min-h-0" data-testid="agent-instructions-panel" @dragover="onDragOver" @dragleave="onDragLeave" @drop="onDrop">
    <div v-if="dropping" class="pointer-events-none absolute inset-2 z-sticky flex items-center justify-center gap-2 rounded-lg border-2 border-dashed border-blue-400 bg-surface/90 text-sm text-ink-2" data-testid="instruction-dropzone">
      <UIcon name="i-heroicons-arrow-up-tray" class="w-4 h-4" />{{ $t('agentsPage.importDrop') }}
    </div>
    <div class="shrink-0 px-3 pt-3 pb-2 flex items-center gap-2">
      <div class="relative flex-1">
        <UIcon name="i-heroicons-magnifying-glass" class="absolute start-2.5 top-1/2 -translate-y-1/2 w-3.5 h-3.5 text-ink-muted" />
        <input ref="panelSearchInput" :value="search || ''" type="text" :placeholder="$t('agentsPage.searchAgentInstructions')" data-testid="agent-instructions-search" class="w-full h-8 ps-8 text-sm bg-gray-50 dark:bg-gray-800 border border-gray-200 dark:border-gray-700 dark:text-gray-100 rounded-md outline-none focus:border-gray-400 focus:bg-white dark:focus:bg-gray-800 placeholder:text-ink-subtle dark:placeholder:text-gray-500" :class="search ? 'pe-8' : 'pe-2'" @input="emit('search', ($event.target as HTMLInputElement).value)" @keydown.escape="emit('search', '')" />
        <button v-if="search" type="button" class="absolute end-1.5 top-1/2 -translate-y-1/2 h-6 w-6 flex items-center justify-center rounded text-ink-muted hover:text-gray-700 dark:hover:text-gray-200 hover:bg-gray-100 dark:hover:bg-gray-700" :title="$t('agentsPage.clearSearch')" :aria-label="$t('agentsPage.clearSearch')" @click="emit('search', '')">
          <UIcon name="i-heroicons-x-mark" class="w-3.5 h-3.5" />
        </button>
      </div>
      <slot name="actions" />
      <span v-if="!loading" class="text-xs tabular-nums text-ink-muted shrink-0" data-testid="agent-instructions-count">{{ count }}</span>
      <div v-if="canAdd" class="inline-flex h-8 shrink-0 items-stretch rounded-md border border-gray-200 dark:border-gray-800 text-gray-600 dark:text-gray-400 text-xs font-medium">
        <button type="button" class="px-2.5 rounded-s-md hover:bg-gray-50 dark:hover:bg-gray-800/50" data-testid="instruction-add" @click="emit('add')">{{ $t('agentsPage.addShort') }}</button>
        <UDropdown :items="addItems" :popper="{ placement: 'bottom-end' }" :ui="{ wrapper: 'relative flex', trigger: 'flex w-full', width: 'w-44' }">
          <button type="button" class="flex items-center px-1.5 rounded-e-md border-s border-gray-200 dark:border-gray-800 hover:bg-gray-50 dark:hover:bg-gray-800/50" :title="$t('agentsPage.addMore')" :aria-label="$t('agentsPage.addMore')" data-testid="instruction-add-menu">
            <UIcon name="i-heroicons-chevron-down" class="w-3 h-3" />
          </button>
        </UDropdown>
      </div>
    </div>
    <div class="flex-1 min-h-0 overflow-y-auto px-2 pb-3 space-y-0.5">
      <div v-if="loading" class="flex items-center gap-2 h-8 text-sm text-ink-muted" style="padding-inline-start:20px"><Spinner class="w-3.5 h-3.5" /><span>{{ $t('agentsPage.loading') }}</span></div>
      <slot v-else />
    </div>
  </div>
</template>
<script setup lang="ts">
const props = defineProps<{search: string, loading: boolean, count: number, canAdd: boolean}>()
// `import` without a file asks the owner to open the file picker.
const emit = defineEmits<{search:[value:string], add:[], import:[file?:File]}>()
const { t } = useI18n()
const toast = useToast()
const addItems = computed(() => [[
  { label: t('agentsPage.addWrite'), icon: 'i-heroicons-pencil-square', click: () => emit('add') },
  { label: t('agentsPage.addImportMd'), icon: 'i-heroicons-arrow-up-tray', click: () => emit('import') },
]])

// Dropping a file on the panel imports it, like picking it from the menu.
const dropping = ref(false)
const carriesFiles = (e: DragEvent) => props.canAdd && !!e.dataTransfer?.types.includes('Files')
function onDragOver(e: DragEvent) {
  if (!carriesFiles(e)) return
  e.preventDefault()
  dropping.value = true
}
function onDragLeave(e: DragEvent) {
  if (!(e.currentTarget as HTMLElement).contains(e.relatedTarget as Node | null)) dropping.value = false
}
function onDrop(e: DragEvent) {
  dropping.value = false
  if (!carriesFiles(e)) return
  e.preventDefault()
  const files = e.dataTransfer!.files
  if (files.length > 1) toast.add({ title: t('agentsPage.importOneFile'), color: 'orange' })
  else if (files[0]) emit('import', files[0])
}
const panelSearchInput = ref<HTMLInputElement>()
defineExpose({focus: () => panelSearchInput.value?.focus()})
</script>
