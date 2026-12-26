<template>
  <UPopover :popper="{ placement: 'bottom-start' }" :ui="{ ring: '', shadow: 'shadow-md' }">
    <button type="button" class="inline-flex items-center gap-1.5 h-7 px-2 rounded-md text-2xs text-gray-600 dark:text-gray-400 bg-gray-50 dark:bg-gray-800 hover:bg-gray-100 dark:hover:bg-gray-800/70 transition-colors max-w-[180px]">
      <template v-if="selectedIcons.length">
        <template v-for="(o, i) in selectedIcons.slice(0, 3)" :key="i">
          <DataSourceIcon v-if="o.type" :type="o.type" :connector-key="o.connectorKey" :icon="o.iconToken" class="w-3.5 h-3.5 shrink-0" />
          <UIcon v-else-if="o.heroicon" :name="o.heroicon" class="w-3 h-3 text-ink-muted shrink-0" />
        </template>
      </template>
      <UIcon v-else-if="icon" :name="icon" class="w-3 h-3 text-ink-muted shrink-0" />
      <span class="truncate">{{ displayLabel }}</span>
      <UIcon name="i-heroicons-chevron-down" class="w-3 h-3 text-gray-300 dark:text-gray-600 shrink-0" />
    </button>
    <template #panel="{ close }">
      <div class="p-1 min-w-[170px] max-h-64 overflow-y-auto bg-white dark:bg-gray-900 rounded-md">
        <button
          v-for="opt in options" :key="opt.value"
          type="button"
          class="w-full flex items-center gap-2 px-2 py-1.5 text-2xs rounded-md hover:bg-gray-50 dark:hover:bg-gray-800/50 text-left transition-colors"
          @click="pick(opt.value, close)"
        >
          <span v-if="multiple" class="w-3.5 h-3.5 rounded border flex items-center justify-center shrink-0" :class="isSel(opt.value) ? 'bg-gray-900 dark:bg-gray-100 border-gray-900 dark:border-gray-100' : 'border-gray-300 dark:border-gray-700'">
            <UIcon v-if="isSel(opt.value)" name="i-heroicons-check" class="w-2.5 h-2.5 text-white dark:text-gray-900" />
          </span>
          <UIcon v-else name="i-heroicons-check" class="w-3 h-3 shrink-0" :class="isSel(opt.value) ? 'text-gray-900 dark:text-gray-100' : 'text-transparent'" />
          <DataSourceIcon v-if="opt.type" :type="opt.type" :connector-key="opt.connectorKey" :icon="opt.iconToken" class="w-3.5 h-3.5 shrink-0" />
          <UIcon v-else-if="opt.heroicon" :name="opt.heroicon" class="w-3 h-3 shrink-0 text-ink-muted" />
          <span class="text-gray-700 dark:text-gray-300 truncate">{{ opt.label }}</span>
        </button>
        <button
          v-if="multiple && (modelValue || []).length"
          type="button"
          class="w-full px-2 py-1.5 text-2xs text-gray-500 dark:text-gray-400 hover:bg-gray-50 dark:hover:bg-gray-800/50 border-t border-gray-100 dark:border-gray-800 text-left mt-1"
          @click="$emit('update:modelValue', []); close && close()"
        >Clear</button>
      </div>
    </template>
  </UPopover>
</template>

<script setup lang="ts">
import DataSourceIcon from '~/components/DataSourceIcon.vue'
// An option renders its leading glyph one of two ways: `type` (+ the optional
// `connectorKey` / `iconToken` overrides, forwarded so a connector-backed agent
// shows its brand logo and a custom agent emoji still wins) goes to
// DataSourceIcon; `heroicon` covers options that aren't a data source at all —
// a connection tool, say — which would otherwise render with no icon.
interface KSelectOption {
  value: string
  label: string
  // Shown on the button instead of `label`, which stays in the list.
  shortLabel?: string
  type?: string
  connectorKey?: string | null
  iconToken?: string | null
  heroicon?: string
}
const props = defineProps<{
  modelValue: any
  options: KSelectOption[]
  multiple?: boolean
  icon?: string
  placeholder?: string
  // Render a multi-selection as "first +N" instead of joining every label.
  // The button is width-capped, so a joined list of long values (table paths,
  // say) truncates to noise past the first entry.
  summarize?: boolean
}>()
const emit = defineEmits(['update:modelValue'])

const selectedOptions = computed(() => {
  const vals = props.multiple ? (props.modelValue || []) : (props.modelValue != null && props.modelValue !== '' ? [props.modelValue] : [])
  return vals.map((v: string) => props.options.find(o => o.value === v)).filter(Boolean) as KSelectOption[]
})
const selectedIcons = computed(() => selectedOptions.value.filter(o => o.type || o.heroicon))
const isSel = (v: string) => props.multiple ? (props.modelValue || []).includes(v) : props.modelValue === v
const pick = (v: string, close?: () => void) => {
  if (props.multiple) {
    const cur = [...(props.modelValue || [])]
    const i = cur.indexOf(v)
    i >= 0 ? cur.splice(i, 1) : cur.push(v)
    emit('update:modelValue', cur)
  } else {
    emit('update:modelValue', v)
    close && close()
  }
}
const displayLabel = computed(() => {
  if (props.multiple) {
    const a = props.modelValue || []
    if (!a.length) return props.placeholder || 'Any'
    const labels = a.map((v: string) => {
      const o = props.options.find(o => o.value === v)
      return o?.shortLabel || o?.label || v
    })
    if (props.summarize && labels.length > 1) return `${labels[0]} +${labels.length - 1}`
    return labels.join(', ')
  }
  return props.options.find(o => o.value === props.modelValue)?.label || props.placeholder || '—'
})
</script>
