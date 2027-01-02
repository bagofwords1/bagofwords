<template>
  <div class="min-h-0" data-testid="agent-builder-connections">
    <!-- Nothing to pick from: say what to do about it. -->
    <div v-if="!connections.length" class="rounded-md border border-dashed border-line-strong px-4 py-5 text-center" data-testid="agent-builder-no-connections">
      <p class="text-xs font-semibold text-ink">{{ $t('agentBuilder.connections.noneTitle') }}</p>
      <p class="mx-auto mt-1 max-w-sm text-xs leading-[18px] text-ink-muted">
        {{ canConnect ? $t('agentBuilder.connections.noneBody') : $t('agentBuilder.connections.noneNoPermission') }}
      </p>
      <div class="mt-3 flex items-center justify-center gap-2">
        <UButton v-if="canConnect" icon="i-heroicons-plus" data-testid="agent-builder-connect-new" @click="$emit('connect-new')">
          {{ $t('agentBuilder.connections.connectNew') }}
        </UButton>
        <UButton color="white" :icon="uploadsOn ? 'i-heroicons-check' : 'i-heroicons-arrow-up-tray'" :aria-pressed="uploadsOn" data-testid="agent-builder-upload" @click="$emit('upload')">
          {{ $t('agentBuilder.connections.upload') }}
        </UButton>
      </div>
    </div>

    <!-- A field holding what was chosen; its list opens under it. -->
    <div v-else ref="root" class="relative" @focusout="onFocusOut">
      <!-- eslint-disable-next-line vuejs-accessibility/click-events-have-key-events, vuejs-accessibility/no-static-element-interactions -->
      <div
        class="ab-field flex min-h-[30px] cursor-text flex-wrap items-center gap-1 rounded-md border bg-surface px-1.5 py-[3px]"
        :class="open ? 'ab-field-open' : 'border-line-strong'"
        @click="focus"
      >
        <span v-for="conn in chosen" :key="conn.id" class="inline-flex h-[22px] max-w-full items-center gap-1 rounded bg-surface-muted ps-1.5 pe-0.5 text-xs text-ink" :data-testid="`agent-builder-picked-${conn.id}`">
          <DataSourceIcon :type="conn.type" :connector-key="conn.connector_key" class="h-3.5 shrink-0" />
          <span class="truncate" dir="auto">{{ conn.name }}</span>
          <button type="button" class="inline-flex h-4 w-4 shrink-0 items-center justify-center rounded text-ink-muted hover:text-ink" :aria-label="$t('agentBuilder.connections.remove', { name: conn.name })" @click.stop="$emit('toggle', conn)">
            <UIcon name="i-heroicons-x-mark" class="h-3 w-3" />
          </button>
        </span>
        <span v-if="uploadsOn" class="inline-flex h-[22px] items-center gap-1 rounded bg-surface-muted ps-1.5 pe-0.5 text-xs text-ink" data-testid="agent-builder-picked-uploads">
          <UIcon name="i-heroicons-arrow-up-tray" class="h-3.5 w-3.5 shrink-0 text-ink-muted" />{{ $t('agentBuilder.connections.upload') }}
          <button type="button" class="inline-flex h-4 w-4 shrink-0 items-center justify-center rounded text-ink-muted hover:text-ink" :aria-label="$t('agentBuilder.connections.remove', { name: $t('agentBuilder.connections.upload') })" @click.stop="$emit('upload')">
            <UIcon name="i-heroicons-x-mark" class="h-3 w-3" />
          </button>
        </span>
        <input
          ref="input"
          v-model="query"
          type="text"
          role="combobox"
          autocomplete="off"
          :aria-expanded="open"
          aria-controls="agent-builder-connection-list"
          class="ab-bare h-[22px] min-w-[7rem] flex-1 bg-transparent px-1 text-xs text-ink outline-none placeholder:text-ink-subtle"
          :placeholder="chosen.length || uploadsOn ? $t('agentBuilder.connections.addAnother') : $t('agentBuilder.connections.choose')"
          :aria-label="$t('agentBuilder.connections.title')"
          data-testid="agent-builder-connection-search"
          @focus="open = true"
          @input="open = true"
          @keydown.esc="onEscape"
        />
        <UIcon name="i-heroicons-chevron-down" class="me-0.5 h-3.5 w-3.5 shrink-0 text-ink-muted" />
      </div>

      <div v-if="open" id="agent-builder-connection-list" class="absolute inset-x-0 top-full z-dropdown mt-1 overflow-hidden rounded-md border border-line bg-surface-elevated shadow-lg" data-testid="agent-builder-connection-list">
        <p v-if="!query.trim() && matches.length" class="px-3 pb-0.5 pt-2 text-2xs font-medium text-ink-muted">{{ $t('agentBuilder.connections.mostUsed') }}</p>
        <ul class="max-h-32 overflow-y-auto py-1">
          <li v-for="conn in shown" :key="conn.id">
            <button
              type="button"
              role="checkbox"
              :aria-checked="isLinked(conn)"
              :disabled="!!busy[conn.id]"
              class="mx-1 flex h-8 w-[calc(100%-0.5rem)] items-center gap-2.5 rounded px-2 text-start hover:bg-surface-subtle disabled:opacity-60"
              :data-testid="`agent-builder-connection-${conn.id}`"
              @click="$emit('toggle', conn)"
            >
              <DataSourceIcon :type="conn.type" :connector-key="conn.connector_key" class="h-4 shrink-0" />
              <span class="min-w-0 flex-1 truncate text-xs text-ink" dir="auto" :title="typeTitle(conn)">{{ conn.name }}</span>
              <!-- Everything the connection offers, not only its main kind. -->
              <span class="nums shrink-0 text-xs text-ink-muted" :data-testid="`agent-builder-offers-${conn.id}`">{{ offers(conn) }}</span>
              <span class="flex h-3.5 w-3.5 shrink-0 items-center justify-center">
                <Spinner v-if="busy[conn.id]" class="h-3 w-3" />
                <UIcon v-else-if="isLinked(conn)" name="i-heroicons-check-16-solid" class="h-3.5 w-3.5 text-blue-600 dark:text-blue-400" />
              </span>
            </button>
          </li>
          <li v-if="!matches.length" class="px-3 py-2 text-xs text-ink-muted" data-testid="agent-builder-connection-empty">{{ $t('agentBuilder.connections.empty') }}</li>
          <li v-if="matches.length > shown.length" class="px-1">
            <button type="button" class="flex h-8 w-full items-center rounded px-2 text-xs text-ink-muted hover:bg-surface-subtle hover:text-ink" @click="limit += PAGE">
              {{ $t('agentBuilder.connections.showMore', { n: matches.length - shown.length }) }}
            </button>
          </li>
        </ul>
        <div class="border-t border-line py-1">
          <button v-if="canConnect" type="button" class="mx-1 flex h-8 w-[calc(100%-0.5rem)] items-center gap-2.5 rounded px-2 text-start text-xs text-ink-2 hover:bg-surface-subtle hover:text-ink" data-testid="agent-builder-connect-new" @click="$emit('connect-new')">
            <UIcon name="i-heroicons-plus" class="h-4 w-4 shrink-0 text-ink-muted" />{{ $t('agentBuilder.connections.connectNew') }}
          </button>
          <button type="button" role="checkbox" :aria-checked="uploadsOn" class="mx-1 flex h-8 w-[calc(100%-0.5rem)] items-center gap-2.5 rounded px-2 text-start text-xs text-ink-2 hover:bg-surface-subtle hover:text-ink" data-testid="agent-builder-upload" @click="$emit('upload')">
            <UIcon name="i-heroicons-arrow-up-tray" class="h-4 w-4 shrink-0 text-ink-muted" />
            <span class="flex-1">{{ $t('agentBuilder.connections.upload') }}</span>
            <UIcon v-if="uploadsOn" name="i-heroicons-check-16-solid" class="h-3.5 w-3.5 text-blue-600 dark:text-blue-400" />
          </button>
        </div>
      </div>
    </div>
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
  // "Upload files" is picked like a connection: it becomes part of the Files step.
  uploadsOn?: boolean
  // What the connection gives an agent. More than one can be true.
  facetsOf: (conn: any) => { tables: boolean; tools: boolean; files: boolean }
}>()
defineEmits<{ (e: 'toggle', conn: any): void; (e: 'connect-new'): void; (e: 'upload'): void }>()

const { t } = useI18n()
const query = ref('')
const limit = ref(PAGE)
const open = ref(false)
const root = ref<HTMLElement | null>(null)
const input = ref<HTMLInputElement | null>(null)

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
// The chips, in the order they were picked.
const chosen = computed(() => props.linkedIds.map(id => props.connections.find(c => String(c.id) === id)).filter(Boolean) as any[])

// The connections most agents already use come first, until a search says otherwise.
const matches = computed(() => {
  const q = query.value.trim().toLowerCase()
  return props.connections
    .filter(c => !q || String(c.name || '').toLowerCase().includes(q) || String(typeTitle(c)).toLowerCase().includes(q))
    .slice()
    .sort((a, b) => (Number(b.agent_count) || 0) - (Number(a.agent_count) || 0) || String(a.name || '').localeCompare(String(b.name || '')))
})
const shown = computed(() => matches.value.slice(0, limit.value))
watch(query, () => { limit.value = PAGE })

const focus = () => input.value?.focus()
// The list closes when focus leaves the field and its options.
function onFocusOut(e: FocusEvent) {
  const next = e.relatedTarget as Node | null
  if (!next || !root.value?.contains(next)) open.value = false
}
// Escape closes the list; with the list closed it is left for the wizard.
function onEscape(e: KeyboardEvent) {
  if (!open.value) return
  e.stopPropagation()
  e.preventDefault()
  open.value = false
}
defineExpose({ close: () => { open.value = false } })
</script>

<style scoped>
.ab-field { transition: border-color 120ms, outline-color 120ms; }
.ab-field-open { border-color: rgb(var(--bow-accent-500)); outline: 3px solid rgb(var(--bow-accent-500) / 0.18); }
/* The input inside the field is bare: the field is the control. */
.ab-bare { border: 0; box-shadow: none; padding-block: 0; }
</style>
