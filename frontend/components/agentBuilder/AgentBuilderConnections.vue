<template>
  <div class="flex-1 min-h-0 flex flex-col" data-testid="agent-builder-connections">
    <!-- Nothing to pick from: say what to do about it. -->
    <div v-if="!connections.length" class="flex-1 min-h-0 flex flex-col items-center justify-center text-center px-6" data-testid="agent-builder-no-connections">
      <div class="w-12 h-12 rounded-xl border border-line flex items-center justify-center">
        <UIcon name="i-heroicons-circle-stack" class="w-5 h-5 text-ink-muted" />
      </div>
      <h3 class="mt-4 text-base font-semibold text-ink">{{ $t('agentBuilder.connections.noneTitle') }}</h3>
      <p class="mt-1.5 max-w-sm text-sm leading-relaxed text-ink-muted">
        {{ canConnect ? $t('agentBuilder.connections.noneBody') : $t('agentBuilder.connections.noneNoPermission') }}
      </p>
      <div class="mt-5 flex items-center gap-2">
        <UButton v-if="canConnect" color="blue" size="md" icon="i-heroicons-plus" data-testid="agent-builder-connect-new" @click="$emit('connect-new')">
          {{ $t('agentBuilder.connections.connectNew') }}
        </UButton>
        <UButton color="white" size="md" icon="i-heroicons-arrow-up-tray" data-testid="agent-builder-upload" @click="$emit('upload')">
          {{ $t('agentBuilder.connections.upload') }}
        </UButton>
      </div>
    </div>

    <template v-else>
      <!-- One line: search on the left, ways to add on the right. -->
      <div class="shrink-0 flex items-center gap-3 h-9 px-5 border-y border-line">
        <input
          v-model="query"
          type="search"
          class="ab-search flex-1 min-w-0 h-8 bg-transparent text-sm text-ink placeholder:text-ink-subtle outline-none"
          :placeholder="$t('agentBuilder.connections.searchAll')"
          :aria-label="$t('agentBuilder.connections.searchAll')"
          data-testid="agent-builder-connection-search"
        />
        <button v-if="canConnect" type="button" class="shrink-0 text-xs font-medium text-ink-2 hover:text-ink" data-testid="agent-builder-connect-new" @click="$emit('connect-new')">+ {{ $t('agentBuilder.connections.connect') }}</button>
        <button type="button" class="shrink-0 inline-flex items-center gap-1 text-xs font-medium hover:text-ink" :class="uploadsOn ? 'text-blue-700 dark:text-blue-300' : 'text-ink-2'" :aria-pressed="uploadsOn" data-testid="agent-builder-upload" @click="$emit('upload')">
          <UIcon v-if="uploadsOn" name="i-heroicons-check-16-solid" class="w-3.5 h-3.5" />{{ $t('agentBuilder.connections.upload') }}
        </button>
      </div>

      <div class="flex-1 min-h-0 overflow-y-auto">
        <TransitionGroup name="ab-row" tag="ul" class="relative">
          <li v-for="conn in shown" :key="conn.id">
            <button
              type="button"
              role="checkbox"
              :aria-checked="isLinked(conn)"
              :disabled="!!busy[conn.id]"
              class="w-full flex items-center gap-2.5 h-9 px-5 text-start transition-colors hover:bg-surface-subtle disabled:opacity-60"
              :data-testid="`agent-builder-connection-${conn.id}`"
              @click="$emit('toggle', conn)"
            >
              <span
                class="w-3.5 h-3.5 shrink-0 rounded-sm border flex items-center justify-center transition-colors"
                :class="isLinked(conn) ? 'border-blue-600 bg-blue-600 text-white' : 'border-line-strong bg-surface'"
              >
                <Spinner v-if="busy[conn.id]" class="w-3 h-3" />
                <UIcon v-else-if="isLinked(conn)" name="i-heroicons-check-16-solid" class="w-3 h-3" />
              </span>
              <DataSourceIcon :type="conn.type" :connector-key="conn.connector_key" class="h-4 shrink-0" />
              <span class="flex-1 min-w-0">
                <span class="block truncate text-sm text-ink" :class="isLinked(conn) ? 'font-medium' : ''" dir="auto" :title="typeTitle(conn)">{{ conn.name }}</span>
              </span>
              <!-- Everything the connection offers, not only its main kind. -->
              <span class="shrink-0 nums text-xs text-ink-muted" :data-testid="`agent-builder-offers-${conn.id}`">{{ offers(conn) }}</span>
            </button>
          </li>
        </TransitionGroup>
        <p v-if="!matches.length" class="px-5 py-8 text-sm text-ink-muted" data-testid="agent-builder-connection-empty">
          {{ $t('agentBuilder.connections.empty') }}
        </p>
        <div v-if="matches.length > shown.length" class="py-2 text-center">
          <UButton color="gray" variant="ghost" size="xs" @click="limit += PAGE">
            {{ $t('agentBuilder.connections.showMore', { n: matches.length - shown.length }) }}
          </UButton>
        </div>
      </div>

    </template>
  </div>
</template>

<script setup lang="ts">
import Spinner from '~/components/Spinner.vue'
import DataSourceIcon from '~/components/DataSourceIcon.vue'
import { connectionCatalogLabel } from '~/composables/useCatalogCount'

const PAGE = 40

const props = defineProps<{
  connections: any[]
  linkedIds: string[]
  busy: Record<string, boolean>
  registry: Record<string, any>
  canConnect: boolean
  // "Upload files" is picked like a connection: it becomes a step of its own.
  uploadsOn?: boolean
  // What the connection gives an agent. More than one can be true.
  facetsOf: (conn: any) => { tables: boolean; tools: boolean; files: boolean }
}>()
defineEmits<{ (e: 'toggle', conn: any): void; (e: 'connect-new'): void; (e: 'upload'): void }>()

const { t } = useI18n()
const query = ref('')
const limit = ref(PAGE)

/** "27 tables · 12 tools": one part per thing the connection offers. */
const offers = (conn: any) => {
  const f = props.facetsOf(conn)
  const parts: string[] = []
  const main = connectionCatalogLabel(conn)
  if ((f.tables || f.files) && main) parts.push(main)
  if (f.tools) {
    const n = Number(conn.tool_count) || 0
    const label = n ? t('agentBuilder.token.tools', n) : t('agentBuilder.connections.tools').toLowerCase()
    if (!parts.includes(label)) parts.push(label)
  }
  return parts.join(' · ') || main
}
const typeTitle = (conn: any) => props.registry[conn.type]?.title || conn.type
const isLinked = (conn: any) => props.linkedIds.includes(String(conn.id))

// What matches the search, the connections most agents already use first.
const matches = computed(() => {
  const q = query.value.trim().toLowerCase()
  return props.connections
    .filter(c => !q || String(c.name || '').toLowerCase().includes(q) || String(typeTitle(c)).toLowerCase().includes(q))
    .slice()
    .sort((a, b) => (Number(b.agent_count) || 0) - (Number(a.agent_count) || 0) || String(a.name || '').localeCompare(String(b.name || '')))
})
const shown = computed(() => matches.value.slice(0, limit.value))
watch(query, () => { limit.value = PAGE })
</script>

<style scoped>
/* The search sits on a ruled line, not in a box of its own. */
.ab-search { border: 0; box-shadow: none; padding: 0; }
.ab-row-enter-active, .ab-row-leave-active { transition: opacity 160ms ease-out, transform 160ms ease-out; }
.ab-row-enter-from, .ab-row-leave-to { opacity: 0; transform: translateY(-4px); }
.ab-row-leave-active { position: absolute; inset-inline: 0; }
.ab-row-move { transition: transform 180ms ease-out; }
</style>
