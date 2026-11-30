<template>
    <!-- The Ask / Auto / Allow all choices. Shared by the toolbar popover and
         the composer's compact "more" menu; PermissionModePicker owns the rules. -->
    <div>
        <!-- The org settings did not load, or the report's stored mode
             could not be read: the mode in force is unknown. A mode
             can still be picked; it is stored for the report. -->
        <div v-if="unknown || storedUnknown" class="px-2 py-1.5 flex flex-col items-start gap-2">
            <span class="text-gray-600 dark:text-gray-300 leading-snug">{{ $t('prompt.permissionMode.unknown.hint') }}</span>
            <button
                type="button"
                data-testid="permission-mode-retry"
                class="px-2 py-1 rounded border border-gray-200 dark:border-gray-700 hover:bg-gray-100 dark:hover:bg-gray-800/70 text-gray-800 dark:text-gray-100"
                @click="emit('retry')"
            >
                {{ $t('prompt.permissionMode.retry') }}
            </button>
        </div>
        <button
            v-for="m in shown"
            :key="m"
            type="button"
            :data-testid="`permission-mode-${m}`"
            class="w-full text-start px-2 py-1.5 rounded hover:bg-gray-100 dark:hover:bg-gray-800/70 flex items-start justify-between gap-2"
            @click="emit('pick', m)"
        >
            <span class="flex items-start gap-2 min-w-0">
                <Icon :name="m === 'allow_all' ? 'heroicons-shield-exclamation' : 'heroicons-shield-check'" class="w-4 h-4 mt-0.5 flex-shrink-0" :class="iconClass(m)" />
                <span class="min-w-0">
                    <span class="block text-gray-800 dark:text-gray-100">
                        {{ $t(`prompt.permissionMode.modes.${m}.label`) }}
                        <span v-if="!unknown && m === orgDefault" class="text-ink-muted">· {{ $t('prompt.permissionMode.default') }}</span>
                    </span>
                    <span class="block text-gray-500 dark:text-gray-400 leading-snug">{{ $t(`prompt.permissionMode.modes.${m}.hint`) }}</span>
                </span>
            </span>
            <Icon v-if="!modeUnknown && m === effective" name="heroicons-check" class="w-4 h-4 text-blue-500 flex-shrink-0 mt-0.5" />
        </button>
    </div>
</template>

<script setup lang="ts">
type Mode = 'ask' | 'auto' | 'allow_all'

defineProps<{
    shown: Mode[]
    orgDefault: Mode
    effective: Mode
    unknown?: boolean
    storedUnknown?: boolean
    modeUnknown?: boolean
}>()
const emit = defineEmits<{ (e: 'pick', m: Mode): void, (e: 'retry'): void }>()

function iconClass(m: Mode) {
    return m === 'allow_all' ? 'text-amber-500' : m === 'auto' ? 'text-blue-500' : 'text-ink-muted'
}
</script>
