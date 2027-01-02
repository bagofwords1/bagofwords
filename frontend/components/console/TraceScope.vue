<template>
  <!-- Where the run started, which agents its context was on, which it worked with -->
  <dl v-if="folders.length || focused || used.length" data-testid="trace-scope" class="flex flex-wrap items-center gap-x-4 gap-y-1.5 text-xs">
    <div v-if="folders.length" class="flex min-w-0 items-center gap-1.5" data-testid="trace-scope-folder">
      <dt class="flex items-center gap-1 text-ink-muted"><UIcon name="i-heroicons-folder" class="h-3.5 w-3.5" />{{ $t('traceModal.scopeFolder') }}</dt>
      <dd v-text-dir class="text-ink-2">{{ folders.join(' · ') }}</dd>
    </div>
    <div v-if="focused" class="flex min-w-0 items-center gap-1.5" data-testid="trace-scope-focus">
      <dt class="text-ink-muted" :title="$t('traceModal.scopeFocusHint')">{{ $t('traceModal.scopeFocus') }}</dt>
      <dd class="flex flex-wrap items-center gap-1.5">
        <template v-if="changed">
          <span v-text-dir :class="start.length ? 'text-ink-2' : 'text-ink-muted'">{{ list(start) }}</span>
          <UIcon name="i-heroicons-arrow-right" class="h-3 w-3 text-ink-muted rtl-flip" aria-hidden="true" />
          <span class="sr-only">{{ $t('traceModal.scopeFocusThen') }}</span>
        </template>
        <span v-text-dir :class="end.length ? 'text-ink-2' : 'text-ink-muted'">{{ list(end) }}</span>
      </dd>
    </div>
    <div v-if="used.length" class="flex min-w-0 items-center gap-1.5" data-testid="trace-scope-used">
      <dt class="text-ink-muted" :title="$t('traceModal.scopeUsedHint')">{{ $t('traceModal.scopeUsed') }}</dt>
      <dd v-text-dir class="text-ink-2">{{ used.join(', ') }}</dd>
    </div>
  </dl>
</template>

<script setup lang="ts">
interface Scope {
  folder_name?: string | null
  folder_names?: string[]
  used_agents?: string[]
  // null = not recorded (a run from before focus was kept per run)
  focus_start?: string[] | null
  focus_end?: string[] | null
}
const props = defineProps<{ trace?: Scope | null }>()
const { t } = useI18n()

const folders = computed(() => props.trace?.folder_names?.length
  ? props.trace.folder_names
  : props.trace?.folder_name ? [props.trace.folder_name] : [])
const used = computed(() => props.trace?.used_agents || [])
const start = computed(() => props.trace?.focus_start || [])
// A run still going (or cut off) has no end yet: show what it started on.
const end = computed(() => props.trace?.focus_end ?? start.value)
const focused = computed(() => start.value.length > 0 || end.value.length > 0)
const changed = computed(() => [...start.value].sort().join('\n') !== [...end.value].sort().join('\n'))

const MAX_NAMES = 4
const list = (names: string[]) => {
  if (!names.length) return t('traceModal.scopeNoFocus')
  const more = names.length - MAX_NAMES
  return names.slice(0, MAX_NAMES).join(', ') + (more > 0 ? ` +${more}` : '')
}
</script>
