<template>
  <!-- Not positioned: the panel hangs from the whole toolbar, so it stays
       inside a narrow page or side panel wherever the cog wraps to. -->
  <div ref="root">
    <button ref="cog" type="button" data-testid="new-tables-settings" aria-haspopup="dialog" :aria-expanded="open"
      :aria-label="t('newTables.settings')" :title="t('newTables.settings')" @click="toggle"
      class="inline-flex h-7 w-7 items-center justify-center rounded-md border hover:bg-surface-subtle"
      :class="rules.some(r => r.auto_activate) ? 'border-blue-200 text-blue-600 dark:border-blue-800 dark:text-blue-400' : 'border-line text-ink-muted'">
      <UIcon name="i-heroicons-cog-6-tooth" class="h-3.5 w-3.5" />
    </button>

    <div v-if="open" ref="panel" role="dialog" tabindex="-1" :aria-label="t('newTables.title')" data-testid="new-tables-panel"
      class="absolute end-0 top-full z-30 mt-1 flex max-h-[70vh] w-96 max-w-full flex-col rounded-lg border border-line bg-surface-elevated text-start shadow-lg outline-none"
      @keydown.esc.stop.prevent="close(true)">
      <div class="px-4 pt-3">
        <h3 class="text-sm font-medium text-ink">{{ t('newTables.title') }}</h3>
        <p class="mt-0.5 text-xs text-ink-muted">{{ t('newTables.intro') }}</p>
      </div>

      <div class="mt-2 min-h-0 flex-1 divide-y divide-line overflow-y-auto px-4">
        <section v-for="draft in drafts" :key="draft.id" class="py-3" :data-testid="`new-tables-${draft.name}`">
          <div class="flex items-center gap-2">
            <DataSourceIcon :type="draft.type" class="h-4 w-4 shrink-0" />
            <span class="min-w-0 flex-1">
              <span class="block truncate text-xs font-medium text-ink"><bdi>{{ draft.name }}</bdi></span>
              <span v-if="draft.preview" class="block text-2xs text-ink-muted">{{ t('newTables.tableCount', { n: draft.preview.total }) }}</span>
            </span>
            <UToggle v-model="draft.on" size="sm" color="blue" :disabled="saving"
              :aria-label="t('newTables.toggleFor', { name: draft.name })" @update:model-value="refreshPreview(draft, 0)" />
          </div>

          <div v-if="draft.on" class="mt-3 space-y-2.5">
            <label v-for="field in (['include', 'exclude'] as const)" :key="field" class="block">
              <span class="block text-2xs font-medium text-ink-2">{{ t(`newTables.${field}`) }}</span>
              <UInput v-model="draft[field]" size="xs" class="mt-1" dir="ltr" autocomplete="off" spellcheck="false" :disabled="saving"
                :placeholder="t(`newTables.${field}Placeholder`)" @update:model-value="refreshPreview(draft)" />
            </label>
            <p class="text-2xs text-ink-muted">{{ t('newTables.patternHint') }}</p>

            <p v-if="draft.failed" class="text-2xs text-red-600 dark:text-red-400" role="alert">{{ draft.failed }}</p>
            <template v-else-if="draft.preview">
              <p class="text-xs text-ink-2" role="status" data-testid="new-tables-preview">
                {{ t('newTables.preview', { matching: draft.preview.matching, total: draft.preview.total }) }}
              </p>
              <label v-if="draft.preview.matching_inactive" class="flex items-start gap-2 text-xs text-ink-2">
                <input v-model="draft.backfill" type="checkbox" :disabled="saving"
                  class="mt-0.5 h-3.5 w-3.5 rounded border-line-strong text-blue-600 focus:ring-blue-500" />
                <span>{{ t('newTables.backfill', { n: draft.preview.matching_inactive }) }}</span>
              </label>
              <p v-if="draft.preview.matching > draft.preview.soft_limit" class="text-2xs text-amber-700 dark:text-amber-400">
                {{ t('newTables.manyTables', { limit: draft.preview.soft_limit.toLocaleString(locale) }) }}
              </p>
            </template>
            <p v-if="draft.personal" class="text-2xs text-ink-muted">{{ t('newTables.personalSignIn') }}</p>
          </div>
        </section>
      </div>

      <div class="border-t border-line px-4 py-3">
        <p class="text-2xs text-ink-muted">{{ t('newTables.note') }}</p>
        <div class="mt-2.5 flex justify-end gap-2">
          <UButton size="xs" color="gray" variant="ghost" :disabled="saving" :label="t('newTables.cancel')" @click="close(true)" />
          <UButton size="xs" color="blue" data-testid="new-tables-save" :loading="saving"
            :disabled="!changed.length || changed.some(d => d.failed)" :label="t('newTables.save')" @click="save" />
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
// The agent's rule for tables that appear on a connection later: per
// connection, whether they are activated by themselves and which ones.
// Backend: app/services/new_table_policy.py.
import { onClickOutside } from '@vueuse/core'
import DataSourceIcon from '@/components/DataSourceIcon.vue'
import type { NewTablesRule } from '~/utils/newTables'

type Preview = { total: number; matching: number; matching_inactive: number; soft_limit: number }
type Draft = {
  id: string; name: string; type: string; personal: boolean
  on: boolean; include: string; exclude: string; backfill: boolean
  preview: Preview | null; failed: string; request: number
}

const props = defineProps<{ dsId: string; rules: NewTablesRule[] }>()
const emit = defineEmits<{ (e: 'saved', activated: number): void }>()
const { t, locale } = useI18n()
const { getErrorMessage } = useErrorMessage()
const toast = useToast()

const root = ref<HTMLElement | null>(null)
const panel = ref<HTMLElement | null>(null)
const cog = ref<HTMLElement | null>(null)
const open = ref(false)
const saving = ref(false)
const drafts = ref<Draft[]>([])
const timers = new Map<string, ReturnType<typeof setTimeout>>()

const patterns = (text: string) => text.split(/[,\n]/).map(p => p.trim()).filter(Boolean)

const changed = computed(() => drafts.value.filter((d) => {
  const saved = props.rules.find(r => r.connection_id === d.id)
  if (!saved || d.on !== saved.auto_activate) return true
  return d.on && (d.backfill
    || patterns(d.include).join() !== saved.include.join() || patterns(d.exclude).join() !== saved.exclude.join())
}))

function toggle() { open.value ? close() : show() }
function show() {
  drafts.value = props.rules.map(r => ({
    id: r.connection_id, name: r.connection_name, type: r.connection_type, personal: r.personal_sign_in,
    on: r.auto_activate, include: r.include.join(', '), exclude: r.exclude.join(', '), backfill: false,
    preview: null, failed: '', request: 0,
  }))
  for (const draft of drafts.value) refreshPreview(draft, 0)
  open.value = true
  nextTick(() => panel.value?.focus())
}
function close(refocus = false) {
  if (saving.value) return
  open.value = false
  if (refocus) nextTick(() => cog.value?.focus())
}
onClickOutside(root, () => close())
defineExpose({ show })

const pathFor = (id: string) => `/data_sources/${props.dsId}/connections/${id}/new-tables`

function refreshPreview(draft: Draft, delay = 300) {
  clearTimeout(timers.get(draft.id))
  // Only the newest answer counts: an earlier one describes older patterns.
  const request = ++draft.request
  timers.set(draft.id, setTimeout(async () => {
    const { data, error } = await useMyFetch(`${pathFor(draft.id)}/preview`, {
      method: 'POST', body: { include: patterns(draft.include), exclude: patterns(draft.exclude) },
    })
    if (request !== draft.request) return
    draft.failed = error.value ? getErrorMessage(error.value) : ''
    if (!error.value) draft.preview = data.value as Preview
    if (!draft.preview?.matching_inactive) draft.backfill = false
  }, delay))
}
onBeforeUnmount(() => timers.forEach(clearTimeout))

async function save() {
  saving.value = true
  let activated = 0
  try {
    for (const draft of changed.value) {
      const { data, error } = await useMyFetch(pathFor(draft.id), {
        method: 'PUT',
        body: {
          auto_activate: draft.on, include: patterns(draft.include), exclude: patterns(draft.exclude),
          activate_matching: draft.on && draft.backfill,
        },
      })
      if (error.value) {
        draft.failed = getErrorMessage(error.value)
        toast.add({ title: t('newTables.saveFailed'), description: draft.failed, color: 'red' })
        return
      }
      activated += (data.value as any)?.activated_count || 0
    }
    open.value = false
    toast.add({
      title: t('newTables.saved'), color: 'green',
      description: activated ? t('newTables.backfilled', { n: activated }) : undefined,
    })
  } finally {
    saving.value = false
    // Also after a failure part way: what was saved before it is real.
    emit('saved', activated)
  }
}
</script>
