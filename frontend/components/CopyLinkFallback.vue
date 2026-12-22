<template>
    <!-- Shown when "Copy link" could not reach the clipboard (plain http, a
         locked-down browser or iframe): the link itself, ready for Ctrl/Cmd+C. -->
    <div data-testid="copy-link-fallback">
        <label :for="inputId" class="block text-xs text-ink-muted mb-1.5" role="alert">{{ $t('share.copyManually') }}</label>
        <input :id="inputId" ref="input" :value="url" type="text" readonly dir="ltr" data-testid="copy-link-url"
            class="w-full h-9 px-3 text-sm rounded-md border border-gray-300 dark:border-gray-600 bg-gray-50 dark:bg-gray-900 text-gray-900 dark:text-gray-100 outline-none focus:border-blue-500"
            @focus="select" @click="select" />
    </div>
</template>

<script setup lang="ts">
defineProps<{ url: string }>()

const inputId = useId()
const input = ref<HTMLInputElement | null>(null)
const select = () => input.value?.select()

// Selects through the focus handler.
onMounted(() => input.value?.focus())
</script>
