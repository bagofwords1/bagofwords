<template>
  <!-- A colour as a swatch (the native picker) plus its hex code, kept in
       step. `null` means "not set": the app's own colour applies. -->
  <div class="flex items-center gap-2">
    <label
      class="relative h-9 w-9 shrink-0 rounded-md border border-line-strong overflow-hidden"
      :class="disabled ? 'opacity-50 cursor-not-allowed' : 'cursor-pointer'"
      :style="{ backgroundColor: swatch }"
    >
      <span class="sr-only">{{ label }}</span>
      <span v-if="!modelValue" class="absolute inset-0 flex items-center justify-center text-ink-subtle" aria-hidden="true">
        <UIcon name="i-heroicons-eye-dropper" class="w-4 h-4" />
      </span>
      <input
        type="color"
        class="absolute inset-0 h-full w-full opacity-0"
        :class="disabled ? 'cursor-not-allowed' : 'cursor-pointer'"
        :value="pickerValue"
        :disabled="disabled"
        :data-testid="testId ? `${testId}-picker` : undefined"
        @input="onPick"
      />
    </label>
    <!-- Hex codes are Latin and read left to right in every locale. -->
    <UInput
      :model-value="text"
      dir="ltr"
      class="w-32"
      :ui="{ base: 'font-mono uppercase' }"
      :placeholder="placeholder"
      :disabled="disabled"
      :color="invalid ? 'red' : undefined"
      maxlength="7"
      spellcheck="false"
      autocomplete="off"
      :aria-label="label"
      :aria-invalid="invalid || undefined"
      :data-testid="testId"
      @update:model-value="onType"
      @blur="onBlur"
    />
    <UButton
      v-if="modelValue && !disabled"
      color="gray"
      variant="ghost"
      size="sm"
      :data-testid="testId ? `${testId}-clear` : undefined"
      @click="clear"
    >
      {{ clearLabel }}
    </UButton>
  </div>
</template>

<script setup lang="ts">
import { isHexColor } from '~/utils/brandTheme'

const props = defineProps<{
  // A valid "#rrggbb", or null. Half-typed text never leaves the field.
  modelValue: string | null
  label: string
  clearLabel: string
  // The colour in effect when none is set, shown in the swatch and as the
  // field's placeholder.
  fallback: string
  disabled?: boolean
  testId?: string
}>()

const emit = defineEmits<{
  (e: 'update:modelValue', value: string | null): void
  // Whether the field holds text that is not a colour.
  (e: 'update:invalid', value: boolean): void
}>()

const text = ref(props.modelValue ? props.modelValue.toUpperCase() : '')
const invalid = computed(() => text.value.trim() !== '' && !isHexColor(normalize(text.value)))

watch(() => props.modelValue, (value) => {
  const current = normalize(text.value)
  if ((value || '') !== (isHexColor(current) ? current : '')) text.value = value ? value.toUpperCase() : ''
})
watch(invalid, value => emit('update:invalid', value), { immediate: true })

const placeholder = computed(() => props.fallback.toUpperCase())
const swatch = computed(() => props.modelValue || props.fallback)
const pickerValue = computed(() => props.modelValue || props.fallback)

function normalize(raw: string): string {
  const value = raw.trim().toLowerCase()
  if (!value) return ''
  const body = value.startsWith('#') ? value.slice(1) : value
  // #abc -> #aabbcc, as a designer would paste it.
  if (/^[0-9a-f]{3}$/.test(body)) return '#' + body.split('').map(c => c + c).join('')
  return '#' + body
}

function onType(value: string | number) {
  text.value = String(value ?? '')
  const candidate = normalize(text.value)
  if (!candidate) emit('update:modelValue', null)
  else if (isHexColor(candidate)) emit('update:modelValue', candidate)
}

function onBlur() {
  const candidate = normalize(text.value)
  if (isHexColor(candidate)) text.value = candidate.toUpperCase()
}

function onPick(event: Event) {
  const value = (event.target as HTMLInputElement).value.toLowerCase()
  text.value = value.toUpperCase()
  emit('update:modelValue', value)
}

function clear() {
  text.value = ''
  emit('update:modelValue', null)
}
</script>
