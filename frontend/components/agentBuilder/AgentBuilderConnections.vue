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
      <div v-if="connections.length > 5" class="shrink-0 flex items-center gap-2 border-b border-line">
        <UIcon name="i-heroicons-magnifying-glass" class="w-3.5 h-3.5 shrink-0 text-ink-muted" />
        <input
          v-model="query"
          type="search"
          class="flex-1 min-w-0 h-8 bg-transparent text-sm text-ink placeholder:text-ink-muted outline-none"
          :placeholder="$t('agentBuilder.connections.search', { n: connections.length })"
          :aria-label="$t('agentBuilder.connections.search', { n: connections.length })"
          data-testid="agent-builder-connection-search"
        />
      </div>
      <div v-if="chips.length > 2" class="shrink-0 flex flex-wrap items-center gap-1.5"  :class="connections.length > 5 ? 'mt-3' : ''">
        <button
          v-for="chip in chips"
          :key="chip.key"
          type="button"
          :aria-pressed="filter === chip.key"
          class="h-6 px-2 rounded-full text-xs font-medium transition-colors"
          :class="filter === chip.key ? 'bg-surface-muted text-ink' : 'text-ink-muted hover:text-ink'"
          @click="filter = chip.key"
        >
          {{ chip.label }} <span class="nums font-normal text-ink-muted">{{ chip.count }}</span>
        </button>
      </div>

      <div class="flex-1 min-h-0 mt-2 overflow-y-auto -mx-2 px-2">
        <TransitionGroup name="ab-row" tag="ul" class="relative">
          <li v-for="conn in shown" :key="conn.id">
            <button
              type="button"
              role="checkbox"
              :aria-checked="isLinked(conn)"
              :disabled="!!busy[conn.id]"
              class="w-full flex items-center gap-3 h-10 px-2 -mx-2 rounded-md text-start transition-colors hover:bg-surface-subtle disabled:opacity-60"
              :data-testid="`agent-builder-connection-${conn.id}`"
              @click="$emit('toggle', conn)"
            >
              <span
                class="w-4 h-4 shrink-0 rounded border flex items-center justify-center transition-colors"
                :class="isLinked(conn) ? 'border-blue-600 bg-blue-600 text-white' : 'border-line-strong bg-surface'"
              >
                <Spinner v-if="busy[conn.id]" class="w-3 h-3" />
                <UIcon v-else-if="isLinked(conn)" name="i-heroicons-check-16-solid" class="w-3 h-3" />
              </span>
              <DataSourceIcon :type="conn.type" :connector-key="conn.connector_key" class="h-5 shrink-0" />
              <span class="flex-1 min-w-0">
                <span class="block truncate text-sm font-medium text-ink" dir="auto" :title="typeTitle(conn)">{{ conn.name }}</span>
              </span>
              <!-- Everything the connection offers, not only its main kind. -->
              <span class="shrink-0 nums text-xs text-ink-muted" :data-testid="`agent-builder-offers-${conn.id}`">{{ offers(conn) }}</span>
            </button>
          </li>
        </TransitionGroup>
        <p v-if="!matches.length" class="py-10 text-center text-sm text-ink-muted" data-testid="agent-builder-connection-empty">
          {{ $t('agentBuilder.connections.empty') }}
        </p>
        <div v-if="matches.length > shown.length" class="py-2 text-center">
          <UButton color="gray" variant="ghost" size="xs" @click="limit += PAGE">
            {{ $t('agentBuilder.connections.showMore', { n: matches.length - shown.length }) }}
          </UButton>
        </div>
      </div>

      <div class="shrink-0 pt-3 flex flex-wrap items-center gap-x-5 gap-y-1">
        <button v-if="canConnect" type="button" class="ab-action" data-testid="agent-builder-connect-new" @click="$emit('connect-new')">{{ $t('agentBuilder.connections.connectNew') }}</button>
        <button type="button" class="ab-action inline-flex items-center gap-1.5" :aria-pressed="uploadsOn" data-testid="agent-builder-upload" @click="$emit('upload')">
          <UIcon v-if="uploadsOn" name="i-heroicons-check-16-solid" class="w-3.5 h-3.5" />{{ $t('agentBuilder.connections.upload') }}
        </button>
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
const filter = ref<'all' | 'data' | 'tools' | 'files'>('all')
const limit = ref(PAGE)

// A connection belongs to every group it has something for: a mail connector
// with actions is under Files and under Tools.
const inGroup = (conn: any, group: 'data' | 'tools' | 'files') => {
  const f = props.facetsOf(conn)
  return group === 'data' ? f.tables : group === 'tools' ? f.tools : f.files
}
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

const chips = computed(() => {
  const count = (g: 'data' | 'tools' | 'files') => props.connections.filter(c => inGroup(c, g)).length
  return [
    { key: 'all' as const, label: t('agentBuilder.connections.all'), count: props.connections.length },
    { key: 'data' as const, label: t('agentBuilder.connections.databases'), count: count('data') },
    { key: 'tools' as const, label: t('agentBuilder.connections.tools'), count: count('tools') },
    { key: 'files' as const, label: t('agentBuilder.connections.files'), count: count('files') },
  ].filter(c => c.key === 'all' || c.count > 0)
})

const matches = computed(() => {
  const q = query.value.trim().toLowerCase()
  return props.connections
    .filter(c => filter.value === 'all' || inGroup(c, filter.value as 'data' | 'tools' | 'files'))
    .filter(c => !q || String(c.name || '').toLowerCase().includes(q) || String(typeTitle(c)).toLowerCase().includes(q))
})
const shown = computed(() => matches.value.slice(0, limit.value))
watch([query, filter], () => { limit.value = PAGE })
</script>

<style scoped>
.ab-action { font-size: 0.8125rem; font-weight: 500; color: rgb(var(--bow-accent-700)); }
.ab-action:hover { text-decoration: underline; text-underline-offset: 2px; }
.dark .ab-action { color: rgb(var(--bow-accent-300)); }
.ab-row-enter-active, .ab-row-leave-active { transition: opacity 160ms ease-out, transform 160ms ease-out; }
.ab-row-enter-from, .ab-row-leave-to { opacity: 0; transform: translateY(-4px); }
.ab-row-leave-active { position: absolute; inset-inline: 0; }
.ab-row-move { transition: transform 180ms ease-out; }
</style>
