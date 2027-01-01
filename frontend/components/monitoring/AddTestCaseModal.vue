<template>
  <div>
    <UModal v-model="isOpen" :ui="{ width: 'sm:max-w-6xl' }">
      <UCard>
        <!-- All of the authoring UI lives in TestCaseEditor so the right-hand
             pane in KnowledgeExplorer renders the same editor rather than a
             second copy of the expectations builder. This component is now only
             the dialog chrome around it. -->
        <TestCaseEditor
          ref="editorRef"
          :suite-id="suiteId"
          :case-id="caseId"
          :agent-id="agentId"
          :folder-id="folderId"
          :folder-name="folderName"
          :folder-suites="folderSuites"
          @close="close"
          @created="(v: any) => emit('created', v)"
          @updated="(v: any) => emit('updated', v)"
          @promoted="(v: any) => emit('promoted', v)"
        />

        <template #footer>
          <div class="flex items-center justify-end space-x-2">
            <span v-if="editorRef?.isDraft" class="inline-flex items-center rounded-full bg-amber-100 text-amber-800 dark:bg-amber-500/10 dark:text-amber-400 text-2xs font-medium px-2 py-0.5">{{ $t('evals.panel.draft') }}</span>
            <UButton v-if="editorRef?.canPromote" :loading="editorRef?.isPromoting" color="green" variant="soft" icon="i-heroicons-check-badge" @click="() => editorRef?.promote()">{{ $t('evals.tests.promote') }}</UButton>
            <UButton color="gray" variant="soft" @click="requestClose">{{ $t('common.cancel') }}</UButton>
            <UButton
              :loading="editorRef?.isSaving"
              :disabled="!editorRef?.canSave"
              color="blue"
              @click="() => editorRef?.save()"
            >{{ $t('agentsPage.saveTest') }}</UButton>
            <UButton
              v-if="!folderId || folderCanQuery"
              :loading="editorRef?.isRunning"
              :disabled="!editorRef?.canSave"
              color="blue"
              variant="soft"
              @click="() => editorRef?.runNow()"
            >{{ $t('agentsPage.saveAndRun') }}</UButton>
          </div>
        </template>
      </UCard>
    </UModal>
  </div>
</template>

<script setup lang="ts">
import { ref, computed } from 'vue'
import TestCaseEditor from '~/components/monitoring/TestCaseEditor.vue'

const props = defineProps<{ modelValue: boolean, suiteId: string, caseId?: string, agentId?: string, folderId?: string, folderName?: string, folderCanQuery?: boolean, folderSuites?: {id:string, name:string}[] }>()
const emit = defineEmits<{
  (e: 'update:modelValue', value: boolean): void
  (e: 'created', value: any): void
  (e: 'updated', value: any): void
  (e: 'promoted', value: any): void
}>()

const editorRef = ref<any | null>(null)
const isOpen = computed({
  get: () => props.modelValue,
  // A click outside or Escape asks before it drops unsaved edits.
  set: (v) => { if (v || !editorRef.value || editorRef.value.canLeave()) emit('update:modelValue', v) },
})
const close = () => emit('update:modelValue', false)
const requestClose = () => { isOpen.value = false }
</script>
