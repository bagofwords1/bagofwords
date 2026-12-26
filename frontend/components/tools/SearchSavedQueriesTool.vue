<template>
  <div class="min-w-0">
    <!-- Status header (click to expand/collapse results) -->
    <ToolCallHeader :tool-execution="toolExecution" icon="heroicons-magnifying-glass" :expanded="expanded" @toggle="expanded = !expanded">
      <template #label>{{ headerLabel }}</template>
    </ToolCallHeader>
    <div v-if="expanded" class="tool-call-details w-full min-w-0 mt-2" data-testid="search-saved-queries-details">
      <ul v-if="savedQueries.length" class="ms-1 space-y-1 leading-snug text-chat-2 text-ink-2">
        <li v-for="item in shownQueries" :key="item.id" data-testid="search-saved-queries-item">
          <button
            type="button"
            class="flex w-full min-w-0 items-center gap-1 rounded px-1 py-1 text-start hover:bg-gray-50 dark:hover:bg-gray-800 focus:outline-none focus-visible:ring-1 focus-visible:ring-blue-500"
            :aria-expanded="isOpen(item.id)"
            @click="toggleItem(item.id)"
          >
            <Icon :name="isOpen(item.id) ? 'heroicons-chevron-down' : 'heroicons-chevron-right'" class="h-3 w-3 shrink-0 text-ink-muted rtl-flip" aria-hidden="true" />
            <Icon name="heroicons-document-text" class="h-3 w-3 shrink-0 text-ink-muted" aria-hidden="true" />
            <bdi class="truncate font-medium text-ink">{{ item.title || t('tools.searchSavedQueries.untitled') }}</bdi>
            <span v-if="agentNames(item)" class="max-w-40 shrink-0 truncate rounded bg-gray-100 px-1 py-0.5 text-chat-3 text-ink-muted dark:bg-gray-800"><bdi>{{ agentNames(item) }}</bdi></span>
          </button>
          <div v-if="isOpen(item.id)" class="space-y-1.5 pb-2 pe-1 ps-6">
            <p v-if="item.description" class="whitespace-pre-line text-ink-2"><bdi>{{ item.description }}</bdi></p>
            <table v-if="item.parameters?.length" class="min-w-0 text-chat-2">
              <thead class="text-ink-muted">
                <tr>
                  <th class="pe-4 text-start font-normal">{{ t('tools.searchSavedQueries.parameter') }}</th>
                  <th class="pe-4 text-start font-normal">{{ t('tools.searchSavedQueries.type') }}</th>
                  <th v-if="hasOptions(item)" class="text-start font-normal">{{ t('tools.searchSavedQueries.options') }}</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="param in item.parameters" :key="param.name" class="align-top">
                  <td class="pe-4"><bdi>{{ param.name }}</bdi></td>
                  <td class="pe-4 text-ink-muted">{{ param.type || '—' }}</td>
                  <td v-if="hasOptions(item)" class="text-ink-muted"><bdi>{{ (param.options || []).join(', ') || '—' }}</bdi></td>
                </tr>
              </tbody>
            </table>
            <NuxtLink :to="`/queries/${item.id}`" target="_blank" class="inline-flex items-center gap-1 text-blue-600 hover:underline dark:text-blue-400">
              <Icon name="heroicons-arrow-top-right-on-square" class="h-3 w-3" aria-hidden="true" />
              {{ t('tools.searchSavedQueries.open') }}
            </NuxtLink>
          </div>
        </li>
        <li v-if="savedQueries.length > shownQueries.length">
          <button type="button" class="rounded px-1 py-1 text-ink-muted hover:underline focus:outline-none focus-visible:ring-1 focus-visible:ring-blue-500" @click="showAll = true">
            {{ t('tools.searchSavedQueries.showMore', { count: savedQueries.length - shownQueries.length }) }}
          </button>
        </li>
      </ul>
      <div v-else-if="!running && !failed" class="ms-2 text-chat-2 text-ink-muted">{{ t('tools.searchSavedQueries.empty') }}</div>
      <div v-else-if="failed && result.message" class="ms-2 text-chat-2 text-ink-muted"><bdi>{{ result.message }}</bdi></div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import ToolCallHeader from '~/components/tools/ToolCallHeader.vue'
import { useResponseI18n } from '~/composables/useResponseI18n'

const ROWS_SHOWN = 10
const TERMS_SHOWN = 4

const props = defineProps<{
  toolExecution: { id: string; tool_name: string; status: string; result_json?: any; arguments_json?: any }
}>()
const { t, locale } = useResponseI18n()

const expanded = ref(false)
const showAll = ref(false)
const openItems = ref<Set<string>>(new Set())

const status = computed<string>(() => props.toolExecution?.status || '')
const running = computed(() => ['running', 'in_progress', 'pending', 'queued'].includes(status.value))
const result = computed<any>(() => props.toolExecution?.result_json || {})
const failed = computed(() => ['error', 'failed'].includes(status.value) || result.value.success === false)
const savedQueries = computed<any[]>(() => Array.isArray(result.value.saved_queries) ? result.value.saved_queries : [])
const shownQueries = computed(() => showAll.value ? savedQueries.value : savedQueries.value.slice(0, ROWS_SHOWN))
const total = computed(() => Number(result.value.total ?? savedQueries.value.length))

// The terms searched for; empty when everything was listed ("*" or no query).
const terms = computed<string>(() => {
  const query = props.toolExecution?.arguments_json?.query
  const list = (Array.isArray(query) ? query : [query]).filter((q): q is string => typeof q === 'string' && !!q.trim())
  if (list.some((q) => /^(?:[*%]+|\^?\.[*+]\$?)$/.test(q.trim()))) return ''
  const more = list.length - TERMS_SHOWN
  if (!list.length) return ''
  // Isolated (FSI…PDI): Latin terms in a Hebrew label would pull the count in.
  return `\u2068${list.slice(0, TERMS_SHOWN).join(', ')}${more > 0 ? ` +${formatInt(more)}` : ''}\u2069`
})
const headerLabel = computed<string>(() => {
  if (running.value || failed.value) {
    return terms.value
      ? t('tools.searchSavedQueries.searching', { terms: terms.value })
      : t('tools.searchSavedQueries.searchingAll')
  }
  // One page of more says which, so that several pages in a row read apart.
  const count = pageNote.value || formatInt(total.value)
  return terms.value
    ? t('tools.searchSavedQueries.searched', { terms: terms.value, count })
    : t('tools.searchSavedQueries.listed', { count })
})
// "1–50 of 640", only when this is one page of more.
const pageNote = computed<string>(() => {
  if (!savedQueries.value.length || total.value <= savedQueries.value.length) return ''
  const from = Number(result.value.offset || 0) + 1
  return t('tools.searchSavedQueries.page', {
    from: formatInt(from), to: formatInt(from + savedQueries.value.length - 1), total: formatInt(total.value),
  })
})

function formatInt(n: number): string {
  return new Intl.NumberFormat(locale.value).format(n || 0)
}
function toggleItem(id: string) {
  if (!openItems.value.delete(id)) openItems.value.add(id)
}
function isOpen(id: string): boolean { return openItems.value.has(id) }
function agentNames(item: any): string {
  return (item?.agents || []).map((a: any) => a?.name).filter(Boolean).join(', ')
}
function hasOptions(item: any): boolean {
  return (item?.parameters || []).some((p: any) => p?.options?.length)
}
</script>
