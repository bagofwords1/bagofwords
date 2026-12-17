<template>
    <div class="flex flex-col gap-3" data-testid="ai-setting-code_sandbox_confinement">
        <div>
            <div class="text-sm font-medium text-ink flex items-center">
                <Icon name="heroicons:shield-check" class="me-2 w-4 h-4 text-ink-muted" />
                {{ $t('settings.aiSettingsPage.features.code_sandbox_confinement.name') }}
                <UTooltip v-if="disabled" :text="$t('settings.aiSettingsPage.locked')">
                    <Icon name="heroicons:lock-closed" class="ms-2 w-3.5 h-3.5 text-ink-muted" />
                </UTooltip>
            </div>
            <p class="mt-1 text-sm text-ink-2 leading-relaxed max-w-2xl">{{ $t('settings.aiSettingsPage.codeSandbox.description') }}</p>
        </div>

        <!-- What this server can enforce, from GET /organization/code_sandbox. -->
        <p
            v-if="status"
            class="flex items-center gap-1.5 text-xs"
            :class="status.available ? 'text-green-700 dark:text-green-400' : 'text-amber-700 dark:text-amber-400'"
            data-testid="code-sandbox-host-status"
        >
            <Icon :name="status.available ? 'heroicons:check-circle' : 'heroicons:exclamation-triangle'" class="w-3.5 h-3.5 shrink-0" />
            {{ status.available
                ? $t('settings.aiSettingsPage.codeSandbox.hostAvailable')
                : $t('settings.aiSettingsPage.codeSandbox.hostUnavailable', { abi: status.landlock_abi }) }}
        </p>

        <div class="grid gap-2 sm:grid-cols-3" role="radiogroup" :aria-label="$t('settings.aiSettingsPage.features.code_sandbox_confinement.name')">
            <button
                v-for="c in CHOICES"
                :key="c"
                type="button"
                role="radio"
                :aria-checked="choice === c"
                :disabled="disabled || saving || (c === 'best_effort' && !!status?.host_locked)"
                :data-testid="`code-sandbox-${c}`"
                class="text-start rounded-lg border p-3 transition-colors disabled:opacity-60 disabled:cursor-not-allowed"
                :class="choice === c
                    ? 'border-blue-500 bg-blue-50/70 dark:bg-blue-950/40 ring-1 ring-blue-500'
                    : 'border-gray-200 dark:border-gray-700 hover:border-gray-300 dark:hover:border-gray-600'"
                @click="save(c)"
            >
                <div class="text-sm font-medium text-ink">
                    {{ $t(`settings.aiSettingsPage.codeSandbox.choices.${c}`) }}
                    <span v-if="c === 'host' && status" class="text-xs font-normal text-ink-muted">
                        ({{ status.host_requires ? $t('settings.aiSettingsPage.codeSandbox.choices.required') : $t('settings.aiSettingsPage.codeSandbox.choices.best_effort') }})
                    </span>
                </div>
                <p class="mt-1 text-xs text-ink-muted leading-snug">{{ $t(`settings.aiSettingsPage.codeSandbox.hints.${c}`) }}</p>
            </button>
        </div>

        <p v-if="status?.host_locked" class="text-xs text-ink-muted" data-testid="code-sandbox-host-locked">
            {{ $t('settings.aiSettingsPage.codeSandbox.hostLocked') }}
        </p>
        <p
            v-if="status && !status.can_run"
            class="flex items-center gap-1.5 text-xs font-medium text-red-700 dark:text-red-400"
            data-testid="code-sandbox-cannot-run"
        >
            <Icon name="heroicons:x-circle" class="w-3.5 h-3.5 shrink-0" />
            {{ $t('settings.aiSettingsPage.codeSandbox.cannotRun') }}
        </p>
        <p
            v-else-if="status && !status.available && !status.effective_required"
            class="flex items-center gap-1.5 text-xs font-medium text-amber-700 dark:text-amber-400"
            data-testid="code-sandbox-unconfined"
        >
            <Icon name="heroicons:exclamation-triangle" class="w-3.5 h-3.5 shrink-0" />
            {{ $t('settings.aiSettingsPage.codeSandbox.runsUnconfined') }}
        </p>
    </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

// See backend/app/ai/code_execution/sandbox/config.py (require_landlock_for_org)
// and GET /api/organization/code_sandbox.
interface Status {
    mode: string
    landlock_abi: number
    available: boolean
    host_requires: boolean
    host_locked: boolean
    choice: string
    effective_required: boolean
    can_run: boolean
}

const CHOICES = ['host', 'required', 'best_effort'] as const

const props = defineProps<{ feature: any, disabled?: boolean }>()
const emit = defineEmits<{ (e: 'updated', feature: any): void }>()

const { t } = useI18n()
const toast = useToast()
const { getErrorMessage } = useErrorMessage()

const saving = ref(false)
const status = ref<Status | null>(null)

const choice = computed(() => {
    const v = props.feature?.value
    return typeof v === 'string' && (CHOICES as readonly string[]).includes(v) ? v : 'host'
})

async function load() {
    const { data, error } = await useMyFetch('/api/organization/code_sandbox', { method: 'GET' })
    status.value = error?.value || !data.value ? null : data.value as Status
}
onMounted(load)

async function save(c: string) {
    if (c === choice.value) return
    saving.value = true
    try {
        const response = await useMyFetch('/api/organization/settings', {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ config: { code_sandbox_confinement: { value: c } } }),
        })
        if (response.status.value !== 'success') {
            toast.add({ title: getErrorMessage(response.error?.value, t('settings.aiSettingsPage.updateError')), color: 'red' })
            return
        }
        const updated = (response.data?.value as any)?.config?.code_sandbox_confinement
        if (updated) emit('updated', updated)
        await load()
    } catch (e: any) {
        toast.add({ title: getErrorMessage(e, t('settings.aiSettingsPage.updateError')), color: 'red' })
    } finally {
        saving.value = false
    }
}
</script>
