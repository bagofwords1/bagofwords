<template>
    <!-- The link, always visible, with Copy beside it. When the clipboard is
         refused (plain http, a locked-down browser or iframe) the link is
         selected, ready for Ctrl/Cmd+C. -->
    <div data-testid="copy-link-field">
        <div class="flex items-center gap-2">
            <input ref="input" :value="url" type="text" readonly dir="ltr" :aria-label="$t('share.copyLink')" data-testid="copy-link-url"
                class="min-w-0 flex-1 h-9 px-3 text-sm truncate rounded-md border border-gray-300 dark:border-gray-600 bg-gray-50 dark:bg-gray-900 text-gray-700 dark:text-gray-200 outline-none focus:border-blue-500"
                @focus="select" @click="select" />
            <button type="button" @click="copy" :data-testid="buttonTestid"
                class="flex-shrink-0 inline-flex items-center gap-2 h-9 px-4 text-sm font-medium rounded-full border border-gray-300 dark:border-gray-600 text-blue-700 dark:text-blue-400 hover:bg-blue-50 dark:hover:bg-blue-950">
                <Icon :name="copied ? 'heroicons:check' : 'heroicons:link'" class="w-4 h-4" />
                {{ copied ? $t('share.copied') : $t('share.copyLink') }}
            </button>
        </div>
        <p v-if="failed" role="alert" data-testid="copy-link-failed" class="mt-1.5 text-xs text-amber-700 dark:text-amber-400">{{ $t('share.copyManually') }}</p>
    </div>
</template>

<script setup lang="ts">
import { copyText } from '~/utils/clipboard'

const props = defineProps<{ url: string; buttonTestid?: string }>()

const input = ref<HTMLInputElement | null>(null)
const copied = ref(false)
const failed = ref(false)
const select = () => input.value?.select()

const copy = async () => {
    try {
        await copyText(props.url)
        failed.value = false
        copied.value = true
        setTimeout(() => { copied.value = false }, 2000)
    } catch {
        failed.value = true
        input.value?.focus()
        select()
    }
}
</script>
