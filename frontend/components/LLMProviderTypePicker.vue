<template>
    <!-- Choose what kind of provider to add. -->
    <div class="grid grid-cols-2 sm:grid-cols-3 gap-3">
        <button
            v-for="option in types"
            :key="option.type"
            type="button"
            :aria-label="option.name"
            :data-testid="`provider-tile-${option.type}`"
            class="flex h-24 flex-col items-center justify-center gap-2 rounded-lg border border-line bg-surface px-3 text-center transition-colors hover:border-blue-400 hover:bg-surface-subtle focus-visible:border-blue-500 focus-visible:outline-none"
            @click="$emit('select', option.type)"
        >
            <LLMProviderIcon :provider="option.type" :icon="true" class="h-7 w-7" />
            <span class="text-sm text-ink-2 leading-tight">
                {{ option.name }}
                <span v-if="servesOnlyDecisions(option.type)" class="block text-2xs text-ink-muted">{{ $t('settings.llms.decision.providerTileHint') }}</span>
            </span>
        </button>
    </div>
</template>

<script setup lang="ts">
import type { ProviderTypeOption } from '~/composables/useLlmProviderForm'
import { servesOnlyDecisions } from '~/utils/llmProviderTypes'

defineProps<{ types: ProviderTypeOption[] }>()
defineEmits<{ select: [type: string] }>()
</script>
