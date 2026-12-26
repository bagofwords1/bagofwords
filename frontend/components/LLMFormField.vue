<template>
    <!-- One labelled field of the provider form, with an optional hint. -->
    <div>
        <label :for="id" class="block text-sm font-medium text-ink-2 mb-1.5">
            {{ label }}<span v-if="required" class="text-red-500 ms-0.5" aria-hidden="true">*</span>
        </label>
        <slot :id="id" />
        <p v-if="hint" class="text-xs text-ink-muted mt-1.5">{{ hint }}</p>
    </div>
</template>

<script setup lang="ts">
defineProps<{ label: string; hint?: string; required?: boolean }>()

const id = useId()
</script>
