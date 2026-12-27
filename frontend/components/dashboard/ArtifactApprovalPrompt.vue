<template>
  <!-- A tool of the viewer's conversation asks before it runs. Drawn by this
       page, outside the app's sandboxed frame, from what the server said: the
       app's code can neither draw over it nor answer it. -->
  <div v-if="current" class="pointer-events-none fixed inset-x-0 top-4 z-toast flex justify-center px-4">
    <div class="pointer-events-auto w-full max-w-md rounded-lg border border-line-strong bg-surface-elevated p-4 shadow-lg"
         role="alertdialog" :aria-label="$t('artifactApproval.title')" data-testid="artifact-approval">
      <p class="text-2xs font-medium uppercase tracking-wide text-ink-muted">
        {{ $t('artifactApproval.title') }}
        <span v-if="pending.length > 1" class="nums" data-testid="artifact-approval-count">· {{ $t('artifactApproval.more', { count: pending.length - 1 }) }}</span>
      </p>
      <p class="mt-1 text-sm font-medium text-ink" dir="auto" data-testid="artifact-approval-title">{{ current.title || $t('artifactApproval.unnamed') }}</p>
      <p v-if="current.summary" class="mt-0.5 text-xs text-ink-2" dir="auto">{{ current.summary }}</p>
      <p v-if="current.target" class="mt-0.5 text-xs text-ink-2" data-testid="artifact-approval-target">
        {{ $t('artifactApproval.target') }} <span dir="ltr" class="font-mono">{{ current.target }}</span>
      </p>
      <p v-if="current.effect === 'destructive' || current.effect === 'external'" class="mt-1 text-xs text-amber-700 dark:text-amber-300">
        {{ current.effect === 'destructive' ? $t('artifactApproval.destructive') : $t('artifactApproval.external') }}
      </p>
      <details v-if="current.details" class="mt-2 text-xs text-ink-muted">
        <summary class="cursor-pointer select-none">{{ $t('artifactApproval.details') }}</summary>
        <pre class="mt-1 max-h-40 overflow-auto whitespace-pre-wrap break-words text-ink-2" dir="ltr" data-testid="artifact-approval-details">{{ current.details }}</pre>
      </details>
      <p v-if="current.detailsTruncated" class="mt-2 text-xs text-amber-700 dark:text-amber-300" data-testid="artifact-approval-truncated">
        {{ $t('artifactApproval.truncated') }}
      </p>
      <p class="mt-2 text-xs text-ink-muted">{{ $t('artifactApproval.once') }}</p>
      <p v-if="error" class="mt-2 text-xs text-red-600 dark:text-red-400" data-testid="artifact-approval-error">{{ error }}</p>
      <div class="mt-3 flex justify-end gap-2">
        <UButton size="sm" color="gray" variant="soft" :disabled="busy" data-testid="artifact-approval-deny" @click="answer(false)">
          {{ $t('artifactApproval.deny') }}
        </UButton>
        <UButton size="sm" color="blue" :loading="busy" data-testid="artifact-approval-allow" @click="answer(true)">
          {{ $t('artifactApproval.allow') }}
        </UButton>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import type { PendingApproval } from '~/composables/useArtifactRuntime'

const props = defineProps<{
  pending: PendingApproval[]
  answerApproval: (p: PendingApproval, approved: boolean) => Promise<string | null>
}>()

const busy = ref(false)
const error = ref('')
const current = computed(() => props.pending[0] || null)
watch(() => current.value?.key, () => { error.value = '' })

async function answer(approved: boolean) {
  const p = current.value
  if (!p || busy.value) return
  busy.value = true
  error.value = ''
  try { error.value = (await props.answerApproval(p, approved)) || '' }
  finally { busy.value = false }
}
</script>
