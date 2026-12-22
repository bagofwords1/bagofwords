<template>
  <!-- Saved queries a code read (load_entity): one quiet line each - the
       name, and how many values it ran with. The chevron opens the values
       and when its rows are from. Same line in the conversation's create_data
       card and in the query editor. -->
  <div v-if="rows.length" class="space-y-1">
  <!-- Panel (query editor): always open - name and data time on one line,
       the values as small chips under it. -->
  <template v-if="variant === 'panel'">
    <div v-for="sq in rows" :key="sq.key" :data-testid="testid"
         class="rounded-md border border-gray-100 dark:border-gray-800 bg-gray-50/70 dark:bg-gray-900/40 px-2.5 py-1.5 space-y-0.5">
      <div class="flex items-center gap-x-1.5 min-w-0">
        <Icon name="heroicons-bookmark" class="w-3 h-3 shrink-0 text-ink-muted" />
        <span class="shrink-0 text-ink-muted">{{ t('tools.createData.savedQuery') }}</span>
        <span class="min-w-0 truncate font-medium text-gray-700 dark:text-gray-300" :title="sq.title"><bdi>{{ sq.title }}</bdi></span>
        <span v-if="sq.rows != null" class="shrink-0 text-ink-muted">· {{ t('tools.common.rows', { n: sq.rows }) }}</span>
        <!-- How old the rows are, as a small tag; the full date on hover -->
        <span class="ms-auto shrink-0 rounded-full bg-gray-100 dark:bg-gray-800 px-2 leading-4 text-ink-muted"
              :title="sq.refreshedLabel ? t('tools.createData.savedQueryDataFrom', { date: sq.refreshedLabel }) : ''"
              :data-testid="`${testid}-age`">
          <template v-if="sq.mode === 'live'">{{ t('tools.createData.savedQueryLive') }}</template>
          <template v-else-if="sq.refreshedLabel">{{ sq.relative || sq.refreshedLabel }}</template>
          <template v-else>{{ t('tools.createData.savedQuerySnapshot') }}</template>
        </span>
      </div>
      <!-- The values it ran with, on one line of text -->
      <div v-if="sq.params.length" class="text-gray-600 dark:text-gray-400 truncate" :data-testid="`${testid}-params`"
           :title="sq.params.map(p => `${p.name}: ${p.value}`).join('\n')">
        <template v-for="(p, i) in sq.params" :key="p.name"><span v-if="i" class="text-ink-muted"> · </span><bdi class="text-ink-muted">{{ p.name }}</bdi>&nbsp;<bdi>{{ p.value }}</bdi></template>
      </div>
    </div>
  </template>
  <template v-else>
  <div v-for="sq in rows" :key="sq.key" :data-testid="testid">
    <div class="flex items-center gap-x-1 min-w-0">
      <Icon name="heroicons-bookmark" class="w-3 h-3 shrink-0 text-ink-muted" />
      <span class="shrink-0">{{ t('tools.createData.savedQuery') }}</span>
      <span class="min-w-0 truncate max-w-[22rem] text-gray-700 dark:text-gray-300" :title="sq.title"><bdi>{{ sq.title }}</bdi></span>
      <span v-if="sq.params.length" class="shrink-0" :data-testid="`${testid}-params-count`">· {{ t('tools.createData.savedQueryParams', { n: sq.params.length }) }}</span>
      <button type="button" class="shrink-0 p-0.5 hover:text-gray-700 dark:hover:text-gray-300"
              :aria-expanded="!!open[sq.key]" :data-testid="`${testid}-toggle`"
              @click="open[sq.key] = !open[sq.key]">
        <Icon :name="open[sq.key] ? 'heroicons-chevron-down' : 'heroicons-chevron-right'" class="w-3 h-3 rtl-flip" aria-hidden="true" />
      </button>
    </div>
    <div v-if="open[sq.key]" class="ms-4 mt-0.5 space-y-0.5" :data-testid="`${testid}-details`">
      <div v-for="p in sq.params" :key="p.name" class="flex gap-x-1 min-w-0">
        <bdi class="shrink-0">{{ p.name }}:</bdi><bdi class="truncate text-gray-700 dark:text-gray-300" :title="p.value">{{ p.value }}</bdi>
      </div>
      <div :data-testid="`${testid}-age`">
        <template v-if="sq.mode === 'live'">{{ t('tools.createData.savedQueryLive') }}</template>
        <template v-else-if="sq.refreshedLabel">{{ t('tools.createData.savedQueryDataFrom', { date: sq.refreshedLabel }) }}<span v-if="sq.relative"> ({{ sq.relative }})</span></template>
        <template v-else>{{ t('tools.createData.savedQuerySnapshot') }}</template>
        <span v-if="sq.rows != null"> · {{ t('tools.common.rows', { n: sq.rows }) }}</span>
      </div>
    </div>
  </div>
  </template>
  </div>
</template>

<script setup lang="ts">
import { computed, reactive } from 'vue'

const props = withDefaults(defineProps<{
  // result_json.saved_queries / a query run's saved_queries.
  items?: any[] | null
  // The conversation's card speaks the response language; the editor the UI's.
  responseLocale?: boolean
  testid?: string
  // line: one line, a chevron opens the details (the conversation's card).
  // panel: always open (the query editor).
  variant?: 'line' | 'panel'
}>(), { items: null, responseLocale: false, testid: 'saved-query', variant: 'line' })

const { t, locale } = props.responseLocale ? useResponseI18n() : useI18n()
const open = reactive<Record<string, boolean>>({})

function relativeAge(when: Date): string {
  const secs = (when.getTime() - Date.now()) / 1000
  if (Math.abs(secs) < 60) {
    try { return new Intl.RelativeTimeFormat(locale.value, { numeric: 'auto' }).format(0, 'second') } catch { return '' }
  }
  const units: [Intl.RelativeTimeFormatUnit, number][] = [['year', 31536000], ['month', 2592000], ['day', 86400], ['hour', 3600], ['minute', 60]]
  const [unit, size] = units.find(([, s]) => Math.abs(secs) >= s)!
  try { return new Intl.RelativeTimeFormat(locale.value, { numeric: 'auto' }).format(Math.round(secs / size), unit) } catch { return '' }
}

const rows = computed(() => {
  const list = props.items
  if (!Array.isArray(list)) return []
  return list.filter((sq: any) => sq && sq.id).map((sq: any, i: number) => {
    const when = sq.refreshed_at ? new Date(sq.refreshed_at) : null
    const valid = !!when && !isNaN(when.getTime())
    const params = sq.params && typeof sq.params === 'object'
      ? Object.entries(sq.params).map(([k, v]) => ({ name: k, value: typeof v === 'object' ? JSON.stringify(v) : String(v) }))
      : []
    return {
      key: `${sq.id}-${i}`,
      title: sq.title || String(sq.id),
      mode: sq.mode,
      rows: typeof sq.rows === 'number' ? sq.rows : null,
      refreshedLabel: valid ? when!.toLocaleString(locale.value, { dateStyle: 'short', timeStyle: 'short' }) : '',
      relative: valid ? relativeAge(when!) : '',
      params,
    }
  })
})
</script>
