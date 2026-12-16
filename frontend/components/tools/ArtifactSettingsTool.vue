<template>
  <div class="min-w-0">
    <ToolCallHeader :tool-execution="toolExecution" icon="heroicons-globe-alt" :expanded="toolHeaderExpanded" @toggle="toolHeaderExpanded = !toolHeaderExpanded">
      <template #label>
        <template v-if="isRunning">{{ args.publish ? t('tools.artifactSettings.publishing') : t('tools.artifactSettings.updating') }}</template>
        <template v-else-if="isSuccess && changedAnything">{{ t('tools.artifactSettings.updated', { title: displayTitle }) }}</template>
        <template v-else-if="isSuccess">{{ t('tools.artifactSettings.read', { title: displayTitle }) }}</template>
        <template v-else>{{ t('tools.artifactSettings.failed') }}</template>
      </template>
    </ToolCallHeader>

    <div v-if="toolHeaderExpanded && !isRunning" class="mt-2 min-w-0 text-chat-2" data-testid="artifact-settings-card">
      <div v-if="hasState" class="border border-line rounded-lg overflow-hidden bg-surface">
        <!-- The link: what the user came for. -->
        <div class="px-3 py-2 flex items-center gap-2 border-b border-line">
          <Icon :name="published ? 'heroicons-link' : 'heroicons-link-slash'" class="h-4 w-4 shrink-0 text-ink-muted" aria-hidden="true" />
          <template v-if="rj.url">
            <a :href="rj.url" target="_blank" rel="noopener" dir="ltr" class="truncate text-blue-600 dark:text-blue-400 hover:underline" data-testid="artifact-settings-url">{{ rj.url }}</a>
            <UButton size="2xs" color="gray" variant="ghost" :icon="copied ? 'i-heroicons-check' : 'i-heroicons-clipboard'"
              :aria-label="t('tools.artifactSettings.copyLink')" class="shrink-0" @click="copyLink" />
          </template>
          <span v-else class="text-ink-muted">{{ t('tools.artifactSettings.notPublished') }}</span>
        </div>

        <dl class="px-3 py-2 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
          <dt class="text-ink-muted">{{ t('tools.artifactSettings.status') }}</dt>
          <dd class="text-ink-2 min-w-0">
            <span :class="statusClass" class="inline-flex items-center gap-1 rounded px-1.5 text-chat-3 font-medium">{{ statusLabel }}</span>
            <span v-if="rj.published_version" class="ms-2 text-ink-muted text-chat-3 nums">{{ t('tools.artifactSettings.version', { n: rj.published_version }) }}</span>
          </dd>

          <dt class="text-ink-muted">{{ t('tools.artifactSettings.access') }}</dt>
          <dd class="text-ink-2 flex items-center gap-1 min-w-0">
            <Icon :name="visibilityIcon" class="h-3.5 w-3.5 shrink-0 text-ink-muted" aria-hidden="true" />
            <span>{{ visibilityLabel }}</span>
          </dd>

          <template v-if="sharedWith.length">
            <dt class="text-ink-muted">{{ t('tools.artifactSettings.people') }}</dt>
            <dd class="text-ink-2 min-w-0 break-words" data-testid="artifact-settings-people">
              <template v-for="(person, i) in sharedWith" :key="person"><bdi>{{ person }}</bdi><span v-if="i < sharedWith.length - 1">, </span></template>
            </dd>
          </template>

          <template v-if="notified.length || notifyFailed.length">
            <dt class="text-ink-muted">{{ t('tools.artifactSettings.notified') }}</dt>
            <dd class="text-ink-2 min-w-0 flex items-start gap-1" data-testid="artifact-settings-notified">
              <Icon :name="notified.length ? 'heroicons-envelope' : 'heroicons-exclamation-triangle'" class="h-3.5 w-3.5 shrink-0 mt-0.5 text-ink-muted" aria-hidden="true" />
              <span v-if="notified.length">{{ t('tools.artifactSettings.emailedPeople', notified.length) }}</span>
              <span v-else class="text-ink-muted">{{ t('tools.artifactSettings.emailFailed') }}</span>
            </dd>
          </template>

          <dt class="text-ink-muted">{{ t('tools.artifactSettings.schedule') }}</dt>
          <dd class="text-ink-2 min-w-0">
            <template v-if="rj.cron_schedule">
              <span>{{ getCronLabel(rj.cron_schedule) }}</span>
              <span v-if="rj.notify_me" class="ms-1 text-ink-muted">· {{ t('tools.artifactSettings.emailsYou') }}</span>
            </template>
            <span v-else class="text-ink-muted">{{ t('tools.artifactSettings.noSchedule') }}</span>
          </dd>
        </dl>

        <div v-if="notes.length" class="px-3 py-2 border-t border-line space-y-1">
          <div v-for="(note, i) in notes" :key="i" class="text-ink-muted text-chat-3 flex gap-1">
            <Icon name="heroicons-information-circle" class="h-3.5 w-3.5 shrink-0 mt-0.5" aria-hidden="true" />
            <span dir="auto">{{ note }}</span>
          </div>
        </div>
      </div>

      <div v-if="errorMessage" dir="auto" class="mt-2 text-red-600 dark:text-red-300 bg-red-50 dark:bg-red-950 rounded px-2 py-1 break-words" data-testid="artifact-settings-error">
        {{ errorMessage }}
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { copyText } from '~/utils/clipboard'
import { computed, ref } from 'vue'
import ToolCallHeader from '~/components/tools/ToolCallHeader.vue'
import { useResponseI18n } from '~/composables/useResponseI18n'
import { useCronLabel } from '~/composables/useCronLabel'

interface ToolExecution {
  id: string
  tool_name: string
  status: string
  result_json?: any
  arguments_json?: any
}

const props = defineProps<{ toolExecution: ToolExecution }>()
const { t } = useResponseI18n()
const { getCronLabel } = useCronLabel(t)

// Open by default: the link is the result of this call, not a detail of it.
const toolHeaderExpanded = ref(true)
const copied = ref(false)

const rj = computed<any>(() => props.toolExecution?.result_json || {})
const args = computed<any>(() => props.toolExecution?.arguments_json || {})
const status = computed(() => props.toolExecution?.status || '')
const isRunning = computed(() => ['running', 'in_progress', 'pending', 'queued'].includes(status.value))
const isSuccess = computed(() => status.value === 'success' && rj.value.success === true)
const hasState = computed(() => !!rj.value.artifact_id)
const changedAnything = computed(() => (rj.value.changed || []).length > 0)
const published = computed(() => !!rj.value.published)
const displayTitle = computed(() => rj.value.title || t('tools.artifactSettings.artifact'))
const notes = computed<string[]>(() => rj.value.notes || [])
const sharedWith = computed<string[]>(() => rj.value.shared_with || [])
const notified = computed<string[]>(() => rj.value.notified || [])
const notifyFailed = computed<string[]>(() => rj.value.notify_failed || [])

const statusLabel = computed(() => {
  if (rj.value.publish_status === 'publishing') return t('tools.artifactSettings.statusPublishing')
  if (rj.value.publish_status === 'failed' && !published.value) return t('tools.artifactSettings.statusFailed')
  if (published.value && rj.value.has_unpublished_changes) return t('tools.artifactSettings.statusOutdated')
  return published.value ? t('tools.artifactSettings.statusPublished') : t('tools.artifactSettings.statusDraft')
})
const statusClass = computed(() => {
  if (rj.value.publish_status === 'publishing') return 'bg-blue-50 text-blue-700 dark:bg-blue-950 dark:text-blue-300'
  if (!published.value) return 'bg-surface-muted text-ink-muted'
  if (rj.value.has_unpublished_changes) return 'bg-amber-50 text-amber-700 dark:bg-amber-950 dark:text-amber-300'
  return 'bg-green-50 text-green-700 dark:bg-green-950 dark:text-green-300'
})

const visibilityLabel = computed(() => {
  switch (rj.value.visibility) {
    case 'public': return t('tools.artifactSettings.visibilityPublic')
    case 'internal': return t('tools.artifactSettings.visibilityInternal')
    case 'shared': return t('tools.artifactSettings.visibilityShared')
    default: return t('tools.artifactSettings.visibilityNone')
  }
})
const visibilityIcon = computed(() => ({
  public: 'heroicons-globe-alt',
  internal: 'heroicons-building-office',
  shared: 'heroicons-user-group',
}[rj.value.visibility as string] || 'heroicons-lock-closed'))

const errorMessage = computed(() => {
  if (status.value === 'error') return rj.value.error || rj.value.message || t('tools.artifactSettings.failed')
  if (status.value === 'success' && rj.value.success === false) return rj.value.error || ''
  return ''
})

async function copyLink() {
  if (!rj.value.url) return
  try {
    await copyText(rj.value.url)
    copied.value = true
    setTimeout(() => { copied.value = false }, 1500)
  } catch { /* clipboard unavailable: the link stays selectable */ }
}
</script>
