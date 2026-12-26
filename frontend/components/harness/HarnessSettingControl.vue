<template>
    <!-- The control for one harness setting's value: a switch, a choice, a
         number or a line of text. Used by the full editor and the prompt
         box's quick edit, so a setting behaves the same in both. -->
    <UToggle
        v-if="setting.type === 'boolean'"
        :model-value="!!modelValue"
        :disabled="disabled"
        :aria-label="label"
        :data-testid="`harness-value-${setting.key}`"
        @update:model-value="emit('update:modelValue', $event)"
    />
    <USelect
        v-else-if="setting.type === 'choice'"
        :model-value="modelValue"
        :options="setting.choices.map(c => ({ value: c, label: choiceLabel(c) }))"
        option-attribute="label"
        value-attribute="value"
        size="sm"
        :class="compact ? 'w-32' : 'w-36'"
        :disabled="disabled"
        :aria-label="label"
        :data-testid="`harness-value-${setting.key}`"
        @update:model-value="emit('update:modelValue', $event)"
    />
    <USelect
        v-else-if="setting.picker === 'decision_model'"
        :model-value="modelValue"
        :options="decisionModels.map(m => ({ value: m.id, label: m.name }))"
        option-attribute="label"
        value-attribute="value"
        size="sm"
        :class="compact ? 'w-44' : 'w-56'"
        :disabled="disabled"
        :placeholder="$t('harnesses.settings.notSet')"
        :aria-label="label"
        :data-testid="`harness-value-${setting.key}`"
        @update:model-value="emit('update:modelValue', $event)"
    />
    <UInput
        v-else-if="setting.type === 'text'"
        :model-value="modelValue ?? ''"
        :maxlength="setting.max_length ?? undefined"
        size="sm"
        :class="compact ? 'w-56' : 'w-72'"
        :disabled="disabled"
        :placeholder="$t('harnesses.settings.textPlaceholder')"
        :aria-label="label"
        :data-testid="`harness-value-${setting.key}`"
        @update:model-value="emit('update:modelValue', $event)"
    />
    <UInput
        v-else
        :model-value="modelValue"
        type="number"
        inputmode="numeric"
        step="1"
        :min="setting.minimum ?? undefined"
        :max="setting.maximum ?? undefined"
        size="sm"
        class="w-24"
        :disabled="disabled"
        :aria-label="label"
        :data-testid="`harness-value-${setting.key}`"
        @update:model-value="emit('update:modelValue', $event === '' ? '' : Number($event))"
    />
</template>

<script setup lang="ts">
import type { HarnessSetting } from '~/composables/useHarnessSettings'

defineProps<{
    setting: HarnessSetting
    modelValue: any
    label: string
    disabled?: boolean
    compact?: boolean
}>()
const emit = defineEmits<{ (e: 'update:modelValue', value: any): void }>()

const { choiceLabel } = useHarnessSettings()
const { decisionModels, load } = useHarnessModels()
onMounted(load)
</script>
