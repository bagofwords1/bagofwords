<template>
  <div class="min-w-0" data-testid="bow-help-tool">
    <!-- Status header: BOW's logo, what was looked up (click for the passages) -->
    <ToolCallHeader :tool-execution="toolExecution" icon="heroicons-book-open" :expanded="expanded" :expandable="hasDetails" @toggle="expanded = !expanded">
      <template #label>{{ headerLabel }}</template>
    </ToolCallHeader>
    <Transition name="fade">
      <div v-if="expanded && hasDetails" class="tool-call-details w-full min-w-0 mt-2 text-chat-2 text-gray-600 dark:text-gray-400">
        <ul class="ms-1 space-y-1 leading-snug">
          <li v-for="item in items" :key="item.id" :data-testid="`bow-help-item-${item.id}`">
            <button
              type="button"
              class="flex w-full min-w-0 items-center py-1 px-1 rounded text-start hover:bg-gray-50 dark:hover:bg-gray-800 focus:outline-none focus-visible:ring-1 focus-visible:ring-blue-500"
              :aria-expanded="isOpen(item.id)"
              @click="toggle(item.id)"
            >
              <Icon :name="isOpen(item.id) ? 'heroicons-chevron-down' : 'heroicons-chevron-right'" class="w-3 h-3 text-ink-muted me-1 shrink-0 rtl-flip" />
              <Icon name="heroicons-document-text" class="w-3 h-3 me-1.5 text-ink-muted shrink-0" />
              <bdi class="font-medium text-gray-700 dark:text-gray-300 truncate">{{ item.heading || item.title }}</bdi>
              <span class="ms-1.5 text-chat-3 px-1 py-0.5 rounded bg-gray-100 dark:bg-gray-800 text-gray-500 dark:text-gray-400 truncate max-w-[45%] shrink-0"><bdi>{{ item.heading ? item.title : t('tools.bowHelp.overview') }}</bdi></span>
            </button>
            <Transition name="fade">
              <!-- The docs are English: left to right whatever the reader's language. -->
              <div v-if="isOpen(item.id)" class="ps-6 pe-1 pb-2">
                <div dir="ltr" class="bow-help-passage max-h-64 overflow-y-auto text-chat-2 leading-relaxed" data-testid="bow-help-passage">
                  <InstructionText v-if="item.text" :text="item.truncated ? `${item.text}\n\n…` : item.text" :markdown="true" />
                  <p v-else>{{ item.snippet }}</p>
                </div>
                <a
                  v-if="docsLink(item)"
                  :href="docsLink(item)"
                  target="_blank"
                  rel="noopener noreferrer"
                  class="mt-1.5 text-chat-2 text-blue-600 hover:text-blue-800 dark:text-blue-400 dark:hover:text-blue-300 inline-flex items-center gap-1"
                >
                  <Icon name="heroicons:arrow-top-right-on-square" class="w-3 h-3 rtl-flip" />
                  <span>{{ t('tools.bowHelp.open') }}</span>
                </a>
              </div>
            </Transition>
          </li>
          <li v-if="notFound.length" class="px-1 py-1 text-ink-muted">{{ t('tools.bowHelp.notFound') }} <bdi dir="ltr">{{ notFound.join(', ') }}</bdi></li>
        </ul>
      </div>
    </Transition>
  </div>
</template>

<script setup lang="ts">
import { computed, provide, ref } from 'vue'
import InstructionText from '~/components/instructions/InstructionText.vue'
import ToolCallHeader from '~/components/tools/ToolCallHeader.vue'
import { useResponseI18n } from '~/composables/useResponseI18n'
import { BOW_AGENT, toolAgentIconKey } from '~/utils/toolAgentIcon'

interface HelpItem {
  id: string
  title: string
  heading?: string
  url?: string
  text?: string
  snippet?: string
  truncated?: boolean
}

const props = defineProps<{
  toolExecution: { status?: string; result_json?: any; arguments_json?: any }
}>()

const { t } = useResponseI18n()

// Inside a group a row normally drops its icon for the tool's own; BOW's docs
// keep the logo in every position.
provide(toolAgentIconKey, computed(() => BOW_AGENT))

const expanded = ref(false)
const open = ref<Set<string>>(new Set())
const isOpen = (id: string) => open.value.has(id)
function toggle(id: string) {
  const next = new Set(open.value)
  if (!next.delete(id)) next.add(id)
  open.value = next
}

const running = computed(() => ['running', 'in_progress', 'pending', 'queued'].includes(props.toolExecution?.status || ''))
const result = computed<any>(() => props.toolExecution?.result_json || {})
const items = computed<HelpItem[]>(() => (Array.isArray(result.value.items) ? result.value.items : []))
const notFound = computed<string[]>(() => (Array.isArray(result.value.not_found) ? result.value.not_found : []))
const hasDetails = computed(() => items.value.length > 0 || notFound.value.length > 0)
const query = computed<string>(() => {
  const q = result.value.query ?? props.toolExecution?.arguments_json?.query
  return typeof q === 'string' ? q.trim() : ''
})

const headerLabel = computed<string>(() => {
  if (running.value) return query.value ? t('tools.bowHelp.searching', { query: query.value }) : t('tools.bowHelp.reading')
  if (query.value) return t(items.value.length || !result.value.success ? 'tools.bowHelp.searched' : 'tools.bowHelp.empty', { query: query.value })
  const titles = [...new Set(items.value.map(i => i.title))].join(', ')
  return titles ? t('tools.bowHelp.read', { titles }) : t('reportView.runFold.groups.bowDocs')
})

/** Only ever a link into the docs site. */
function docsLink(item: HelpItem): string | undefined {
  return item.url?.startsWith('https://docs.bow.ai/') ? item.url : undefined
}
</script>

<style scoped>
.fade-enter-active, .fade-leave-active { transition: opacity 0.2s ease, transform 0.2s ease; }
.fade-enter-from, .fade-leave-to { opacity: 0; transform: translateY(2px); }
</style>
