<template>
    <div
        :data-testid="`ai-setting-${settingKey}`"
        :class="['flex flex-col', child ? 'ps-4 border-s-2 border-line' : '']"
    >
        <div class="flex items-center justify-between gap-4">
            <div class="text-sm font-medium text-ink flex items-center">
                {{ label }}
                <UTooltip v-if="feature.is_lab" :text="$t('settings.aiSettingsPage.beta')">
                    <Icon name="heroicons:beaker" class="ms-2 w-3.5 h-3.5 text-ink-muted" />
                </UTooltip>
                <UTooltip v-if="locked" :text="$t('settings.aiSettingsPage.locked')">
                    <Icon name="heroicons:lock-closed" class="ms-2 w-3.5 h-3.5 text-ink-muted" />
                </UTooltip>
            </div>
            <!-- A fixed set of choices (e.g. default / yes / no). -->
            <USelect
                v-if="options && options.length"
                v-model="feature.value"
                :options="options"
                option-attribute="label"
                value-attribute="value"
                :disabled="!feature.editable || locked"
                class="w-40 shrink-0"
                :data-testid="`select-${settingKey}`"
                @change="emit('change')"
            />
            <UToggle
                v-else-if="typeof feature.value === 'boolean'"
                v-model="feature.value"
                :disabled="!feature.editable || locked"
                @change="emit('change')"
            />
            <!-- Retention (days): 0 means "keep forever" and shows as an empty field. -->
            <UInput
                v-else-if="retention && feature.editable && !locked"
                v-model="retentionDays"
                type="number"
                min="0"
                max="3650"
                step="1"
                inputmode="numeric"
                :placeholder="$t('settings.aiSettingsPage.retention.keepForever')"
                class="w-36 shrink-0"
                :data-testid="`retention-input-${settingKey}`"
                @blur="emit('change')"
                @keyup.enter="emit('change')"
            />
            <!-- Rate limit: 0 means "no limit" and shows as an empty field. -->
            <UInput
                v-else-if="noLimit && feature.editable && !locked"
                v-model="limitValue"
                type="number"
                min="0"
                step="1"
                inputmode="numeric"
                :placeholder="emptyLabel || $t('settings.aiSettingsPage.rateLimits.noLimit')"
                class="w-36 shrink-0"
                :data-testid="`rate-limit-input-${settingKey}`"
                @blur="emit('change')"
                @keyup.enter="emit('change')"
            />
            <UInput
                v-else-if="feature.editable && !locked && typeof feature.value === 'number'"
                v-model.number="feature.value"
                type="number"
                :min="min"
                :max="max"
                :step="min !== undefined ? 1 : undefined"
                class="w-28 shrink-0"
                @blur="emit('change')"
                @keyup.enter="emit('change')"
            />
            <UInput
                v-else-if="feature.editable && !locked"
                v-model="feature.value"
                type="text"
                class="w-56 shrink-0"
                @blur="emit('change')"
                @keyup.enter="emit('change')"
            />
            <span v-else class="text-sm text-ink-muted">
                {{ feature.value }} {{ $t('settings.aiSettingsPage.notEditable') }}
            </span>
        </div>
        <p class="mt-1 text-sm text-ink-muted leading-relaxed max-w-2xl">{{ description }}</p>
    </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'

// Mirrors the backend FeatureConfig. The row mutates feature.value in place
// (the parent owns the object) and emits `change` to persist it.
interface Feature {
    name: string
    description: string
    value: any
    state: 'enabled' | 'disabled' | 'locked'
    editable: boolean
    is_lab: boolean
}

const props = defineProps<{
    settingKey: string
    feature: Feature
    label: string
    description: string
    child?: boolean
    // A retention setting in days, where 0 (off) shows as an empty field.
    retention?: boolean
    // Allowed range of a number setting, when the server enforces one.
    min?: number
    max?: number
    // A rate limit, where 0 (no limit) shows as an empty field.
    noLimit?: boolean
    // What the empty field means, when not "No limit" (e.g. "Server default").
    emptyLabel?: string
    // Choices shown as a dropdown instead of a free field.
    options?: { value: string, label: string }[]
}>()
const emit = defineEmits<{ (e: 'change'): void }>()

const locked = computed(() => props.feature.state === 'locked')

// 0 ⇄ empty; anything else is kept as typed so the server validates it.
const limitValue = computed<string | number>({
    get: () => (typeof props.feature.value === 'number' && props.feature.value > 0 ? props.feature.value : ''),
    set: (v) => {
        const n = v === '' || v === null || v === undefined ? 0 : Number(v)
        props.feature.value = Number.isInteger(n) ? n : v
    },
})

const retentionDays = computed<string | number>({
    get: () => (typeof props.feature.value === 'number' && props.feature.value > 0 ? props.feature.value : ''),
    set: (v) => {
        const n = v === '' || v === null || v === undefined ? 0 : Number(v)
        // Not a whole number: keep what was typed so the server refuses it
        // with its own message instead of us silently changing the value.
        props.feature.value = Number.isInteger(n) ? n : v
    },
})
</script>
