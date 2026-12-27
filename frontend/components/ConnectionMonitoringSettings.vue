<template>
<div v-if="canChoose">
<!-- What Monitoring shows other people about runs that used this connection.
     "metadata" keeps the prompt, answer and tool results with the person who
     ran it (a personal mailbox, chat or drive starts there). Applies to runs
     from now on; past runs keep the level they ran under. -->
<details class="border-t border-line pt-3" data-testid="connection-monitoring-level"><summary class="flex items-center gap-2 text-sm text-ink-2 cursor-pointer list-none"><UIcon name="heroicons-chevron-right" class="schedule-chevron w-3.5 h-3.5 shrink-0 text-ink-muted" /><span>{{ $t('data.monitoringLevel.title') }}</span><span class="ms-auto text-xs text-ink-muted" data-testid="connection-monitoring-level-summary">{{ $t(monitoringLevel === 'metadata' ? 'data.monitoringLevel.metadata' : 'data.monitoringLevel.full') }}</span></summary>
      <div class="py-3 border-t border-line space-y-2">
        <label
          v-for="opt in monitoringOptions"
          :key="opt.value"
          class="flex items-start gap-2 rounded-md border px-2.5 py-2 cursor-pointer"
          :class="monitoringLevel === opt.value ? 'border-blue-300 bg-blue-50/60 dark:border-blue-800 dark:bg-blue-950/40' : 'border-line'"
          :data-testid="`connection-monitoring-level-${opt.value}`"
        >
          <input
            type="radio"
            name="connection-monitoring-level"
            class="mt-0.5"
            :value="opt.value"
            :checked="monitoringLevel === opt.value"
            :disabled="savingMonitoringLevel || enforced"
            @change="onMonitoringLevel(opt.value)"
          />
          <span class="min-w-0">
            <span class="block text-xs font-medium text-ink-2">{{ opt.label }}</span>
            <span class="block text-2xs text-ink-muted mt-0.5">{{ opt.hint }}</span>
          </span>
        </label>
        <p v-if="enforced" class="flex items-start gap-1.5 text-2xs text-ink-2" data-testid="connection-monitoring-level-enforced">
          <UIcon name="i-heroicons-lock-closed" class="w-3.5 h-3.5 flex-shrink-0 mt-px" />
          <span>{{ $t('data.monitoringLevel.enforced') }}</span>
        </p>
        <p class="text-2xs text-ink-muted" data-testid="connection-monitoring-level-note">
          {{ monitoringLevel === 'metadata'
            ? $t(adminsMayReveal ? 'data.monitoringLevel.revealOn' : 'data.monitoringLevel.revealOff')
            : $t('data.monitoringLevel.futureRuns') }}
        </p>
        <p v-if="monitoringLevelError" class="text-2xs text-red-500">{{ monitoringLevelError }}</p>
      </div>
</details>
</div>
</template>
<script setup lang="ts">
import { useCan } from '~/composables/usePermissions'
// Who reads these conversations in Monitoring is a full admin's decision, not
// one that comes with managing the connection, so only full admins see it.
// Shown for every connection, including the ones each person signs in to
// themselves: those are the ones this setting is for.
const props = defineProps<{ connection: any }>()
const { t } = useI18n()
const toast = useToast()
const canChoose = computed(() => useCan('full_admin_access'))
// The organization enforces private monitoring for this connection (a personal
// connector while "Keep personal connectors private" is on): shown, not editable.
const enforced = ref(false)

// ── What Monitoring shows other people about runs on this connection ─────────
const monitoringLevel = ref<'full' | 'metadata'>('full')
const adminsMayReveal = ref(false)   // org setting: full admins can reveal private runs
const monitoringLevelError = ref<string | null>(null)
const savingMonitoringLevel = ref(false)
const monitoringOptions = computed(() => [
  { value: 'full' as const, label: t('data.monitoringLevel.full'), hint: t('data.monitoringLevel.fullHint') },
  { value: 'metadata' as const, label: t('data.monitoringLevel.metadata'), hint: t('data.monitoringLevel.metadataHint') },
])

function applyMonitoringLevel(d: any) {
  if (!d || !canChoose.value) return
  enforced.value = d.monitoring_level_enforced === true
  monitoringLevel.value = (enforced.value || d.monitoring_level === 'metadata') ? 'metadata' : 'full'
  adminsMayReveal.value = d.admins_may_reveal_private === true
}

async function onMonitoringLevel(val: 'full' | 'metadata') {
  if (!props.connection?.id || savingMonitoringLevel.value || enforced.value || val === monitoringLevel.value) return
  const previous = monitoringLevel.value
  monitoringLevel.value = val
  savingMonitoringLevel.value = true
  monitoringLevelError.value = null
  try {
    const { error } = await useMyFetch(`/connections/${props.connection.id}`, {
      method: 'PUT',
      body: { monitoring_level: val },
    })
    if (error.value) {
      monitoringLevel.value = previous  // revert on failure
      monitoringLevelError.value = (error.value as any)?.data?.detail || (error.value as any)?.message || t('data.monitoringLevel.saveFailed')
      toast.add({ title: t('data.monitoringLevel.saveFailed'), description: String(monitoringLevelError.value), color: 'red' })
    }
  } finally {
    savingMonitoringLevel.value = false
  }
}

watch(() => [props.connection?.id, canChoose.value], async ([id]) => {
  if (!id || !canChoose.value) return
  const { data } = await useMyFetch(`/connections/${id}`, { method: 'GET' })
  if (props.connection?.id !== id || !data.value) return
  applyMonitoringLevel(data.value)
}, { immediate: true })
</script>
<style scoped>
summary::-webkit-details-marker { display: none; }
details[open] > summary .schedule-chevron { transform: rotate(90deg); }
</style>
