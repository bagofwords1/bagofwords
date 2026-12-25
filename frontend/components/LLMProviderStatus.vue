<template>
    <!-- One line next to the buttons: how the last test went, else what is
         still missing. -->
    <div
        role="status"
        class="min-w-0 text-xs break-words"
        :class="!form.testResult ? 'text-ink-muted' : form.testResult.ok ? 'text-green-700 dark:text-green-400' : 'text-red-600 dark:text-red-400'"
        data-testid="provider-status"
    >
        <span class="block max-h-24 overflow-y-auto">{{ form.testResult?.message || (form.testing ? '' : form.blocker) }}</span>
    </div>
</template>

<script setup lang="ts">
import type { LlmProviderForm } from '~/composables/useLlmProviderForm'

defineProps<{ form: LlmProviderForm }>()
</script>
