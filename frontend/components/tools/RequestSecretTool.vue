<template>
  <div class="min-w-0" data-testid="request-secret">
    <!-- Running, or nothing was asked (the secret already exists, a bad name). -->
    <ToolCallHeader
      v-if="status === 'running' || !secretName"
      :tool-execution="toolExecution"
      icon="heroicons-key"
      :expandable="false"
    >
      <template #label>{{ llmTitle || t('tools.requestSecret.asking') }}</template>
    </ToolCallHeader>

    <!-- The card: what is needed and why, a masked input, Save. The value goes
         from here straight to the person's own secrets; the agent never sees it. -->
    <div
      v-else
      class="mt-1 max-w-xl rounded-lg border border-line bg-surface overflow-hidden"
    >
      <div class="flex items-start gap-3 px-3 py-2.5">
        <Icon name="heroicons-key" class="w-5 h-5 mt-0.5 text-ink-muted flex-shrink-0" />
        <div class="min-w-0 flex-1">
          <div class="font-mono text-chat-2 font-medium text-ink truncate" data-testid="request-secret-name">{{ secretName }}</div>
          <div v-if="description" class="text-chat-3 text-ink-muted"><bdi>{{ description }}</bdi></div>
        </div>
        <span
          v-if="saved"
          class="inline-flex items-center gap-1 text-chat-2 font-medium text-green-700 dark:text-green-400 flex-shrink-0"
          data-testid="request-secret-saved"
        >
          <Icon name="heroicons-check-circle" class="w-4 h-4" />
          {{ t('tools.requestSecret.saved') }}
        </span>
      </div>

      <form v-if="!saved" class="flex items-center gap-2 px-3 pb-2.5" @submit.prevent="save">
        <label :for="inputId" class="sr-only">{{ t('tools.requestSecret.valueLabel', { name: secretName }) }}</label>
        <UInput
          :id="inputId"
          v-model="value"
          type="password"
          autocomplete="new-password"
          size="sm"
          class="flex-1 min-w-0"
          :placeholder="t('tools.requestSecret.placeholder')"
          :disabled="saving"
          data-testid="request-secret-input"
        />
        <UButton type="submit" size="sm" color="blue" :loading="saving" :disabled="!value" data-testid="request-secret-save">
          {{ t('tools.requestSecret.save') }}
        </UButton>
      </form>
      <p v-if="errorText && !saved" class="px-3 pb-2 text-chat-3 text-red-600 dark:text-red-400" data-testid="request-secret-error">{{ errorText }}</p>

      <div v-if="!saved" class="px-3 py-2 bg-surface-subtle border-t border-line-subtle text-chat-3 text-ink-muted">
        {{ t('tools.requestSecret.note') }}
      </div>
      <!-- Once saved the same question can run again. -->
      <div v-else class="flex items-center justify-between gap-3 px-3 py-2 bg-surface-subtle border-t border-line-subtle">
        <span class="text-chat-3 text-ink-muted">{{ t('tools.requestSecret.readyHint') }}</span>
        <button
          type="button"
          class="inline-flex items-center gap-1.5 px-3 py-1 text-chat-2 font-medium text-blue-700 dark:text-blue-300 bg-blue-50 dark:bg-blue-950 border border-blue-200 dark:border-blue-800 hover:bg-blue-100 dark:hover:bg-blue-900 rounded-md transition-colors flex-shrink-0"
          data-testid="request-secret-ask-again"
          @click="askAgain"
        >
          <Icon name="heroicons-arrow-path" class="w-3.5 h-3.5" />
          {{ t('tools.requestSecret.askAgain') }}
        </button>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import ToolCallHeader from '~/components/tools/ToolCallHeader.vue'
import { useResponseI18n } from '~/composables/useResponseI18n'

const { t } = useResponseI18n()
const { getErrorMessage } = useErrorMessage()

interface ToolExecution {
  id: string
  tool_name: string
  status: string
  result_json?: any
  arguments_json?: any
}

const props = defineProps<{ toolExecution: ToolExecution, systemCompletionId?: string }>()

const status = computed<string>(() => props.toolExecution?.status || '')
const llmTitle = computed<string>(() => {
  const v = props.toolExecution?.arguments_json?.title
  return typeof v === 'string' ? v.trim() : ''
})
const result = computed<any>(() => props.toolExecution?.result_json || {})
// Only a request that was actually made shows the card.
const secretName = computed<string>(() => (result.value.success && typeof result.value.name === 'string' ? result.value.name : ''))
const description = computed<string>(() => (typeof result.value.description === 'string' ? result.value.description : ''))
const inputId = computed(() => `request-secret-${props.toolExecution?.id || 'value'}`)

const value = ref('')
const saving = ref(false)
const saved = ref(false)
const errorText = ref('')

// The card is a snapshot from when the agent asked; the person may have saved
// the secret since (this card on an earlier visit, or their profile).
async function refreshStatus() {
  if (!secretName.value) return
  try {
    const { data } = await useMyFetch('/secrets/mine', { method: 'GET' })
    const payload = ((data as any)?.value || {}) as any
    const names = [...(payload.personal || []), ...(payload.shared || [])].map((s: any) => s.name)
    if (names.includes(secretName.value)) saved.value = true
  } catch {
    // Unknown: leave the input in place.
  }
}

async function save() {
  if (!value.value || saving.value) return
  saving.value = true
  errorText.value = ''
  try {
    const { error } = await useMyFetch('/secrets', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        scope: 'personal',
        name: secretName.value,
        value: value.value,
        description: description.value || null,
      }),
    })
    if (error.value) throw error.value
    saved.value = true
  } catch (e) {
    errorText.value = getErrorMessage(e) || t('tools.requestSecret.saveFailed')
  } finally {
    // The typed value is not kept in the page once it has been sent.
    value.value = ''
    saving.value = false
  }
}

// Re-send the question that led here, now that the secret exists. The report
// page owns the prompt box and the rerun gates; it resolves which user
// message this completion answered.
function askAgain() {
  window.dispatchEvent(new CustomEvent('prompt:rerun-for-completion', {
    detail: { completionId: props.systemCompletionId },
  }))
}

onMounted(refreshStatus)
watch(secretName, (name, prev) => { if (name && name !== prev) refreshStatus() })
</script>
