<template>
  <div class="flex flex-col gap-3" data-testid="connection-setup-status">
    <!-- What was connected, in one line. -->
    <div v-if="name || summaryParts.length" class="flex items-center gap-3 rounded-lg bg-surface-subtle px-4 py-3">
      <div class="min-w-0 flex-1">
        <div class="truncate text-sm font-medium text-ink">{{ name }}</div>
        <div v-if="summaryParts.length" class="mt-0.5 break-words text-xs leading-5 text-ink-muted">{{ summaryParts.join(' · ') }}</div>
      </div>
      <UButton v-if="canEdit" color="gray" variant="ghost" size="xs" class="flex-none" data-testid="setup-edit" @click="$emit('edit')">{{ $t('data.setupEdit') }}</UButton>
    </div>

    <ul class="divide-y divide-line" aria-live="polite">
      <!-- 1. The connection itself. -->
      <li class="setup-row" data-testid="setup-row-connected">
        <span class="setup-mark text-green-600"><UIcon name="i-heroicons-check" class="h-4 w-4" /></span>
        <div class="min-w-0 flex-1">
          <div class="text-sm font-medium text-ink">{{ $t('data.setupConnected') }}</div>
          <p v-if="connectedDetail" class="mt-0.5 whitespace-pre-wrap break-words text-xs leading-5 text-ink-muted">{{ connectedDetail }}</p>
          <p v-if="connectedWarning" role="status" class="mt-1 whitespace-pre-wrap break-words text-xs leading-5 text-amber-700 dark:text-amber-400" data-testid="setup-connected-warning">{{ connectedWarning }}</p>
          <p v-if="retestResult" role="status" class="mt-1 whitespace-pre-wrap break-words text-xs leading-5" :class="retestResult.success ? 'text-green-700 dark:text-green-400' : 'text-red-600'">{{ retestResult.message }}</p>
        </div>
      </li>

      <!-- 2. What it found: tables or files, while and after indexing. -->
      <li v-if="showCatalog" class="setup-row" :data-state="catalogState" data-testid="setup-row-catalog">
        <span class="setup-mark" :class="catalogMarkClass">
          <Spinner v-if="catalogState === 'running'" class="h-4 w-4" />
          <UIcon v-else-if="catalogState === 'completed'" name="i-heroicons-check" class="h-4 w-4" />
          <UIcon v-else-if="catalogState === 'failed'" name="i-heroicons-exclamation-triangle" class="h-4 w-4" />
          <UIcon v-else name="i-heroicons-stop-circle" class="h-4 w-4" />
        </span>
        <div class="min-w-0 flex-1">
          <div class="text-sm font-medium" :class="catalogState === 'failed' ? 'text-red-700 dark:text-red-400' : 'text-ink'">{{ catalogTitle }}</div>
          <p v-if="catalogState === 'failed'" class="mt-0.5 text-xs leading-5 text-ink-muted">{{ $t('data.setupSavedDiscoveryFailed') }}</p>
          <ConnectionIndexingProgress
            class="mt-1.5"
            :indexing="indexing"
            :show-logs="true"
            hide-headline
            :allow-cancel="catalogState === 'running'"
            :cancelling="stopping"
            @cancel="$emit('stop')"
          />
          <div v-if="catalogState === 'failed' || catalogState === 'cancelled'" class="mt-2">
            <UButton color="white" size="xs" :loading="retrying" data-testid="setup-retry" @click="$emit('retry')">{{ $t('data.retry') }}</UButton>
          </div>
        </div>
      </li>

      <!-- 3. Its tools, by name. -->
      <li v-if="showTools" class="setup-row" :data-state="tools.state" data-testid="setup-row-tools">
        <span class="setup-mark" :class="tools.state === 'done' ? 'text-green-600' : 'text-ink-muted'">
          <Spinner v-if="tools.state === 'loading'" class="h-4 w-4" />
          <UIcon v-else-if="tools.state === 'done' && tools.names.length" name="i-heroicons-check" class="h-4 w-4" />
          <UIcon v-else name="i-heroicons-minus" class="h-4 w-4" />
        </span>
        <div class="min-w-0 flex-1">
          <div class="text-sm font-medium text-ink">{{ toolsTitle }}</div>
          <p v-if="toolsDetail" class="mt-0.5 text-xs leading-5 text-ink-muted">{{ toolsDetail }}</p>
          <ToolChips v-if="tools.names.length" class="mt-2" :names="tools.names" />
        </div>
      </li>
    </ul>

    <slot />
  </div>
</template>

<script setup lang="ts">
import Spinner from '~/components/Spinner.vue'
import ConnectionIndexingProgress from '~/components/ConnectionIndexingProgress.vue'
import ToolChips from '~/components/connections/ToolChips.vue'
import { isIndexingActive, type ConnectionIndexing } from '~/composables/useConnectionStatus'

/**
 * A connection's state as a short list: it connected, what it found, which
 * tools it has. One row per thing the connection provides, each with its own
 * state, so a connector with tables and tools shows both and either can still
 * be running, or have failed, while the other is done.
 */
export interface SetupTools { state: 'idle' | 'loading' | 'done'; names: string[]; awaitingSignIn?: boolean }

const props = withDefaults(defineProps<{
  name?: string
  summaryParts?: string[]
  connectedDetail?: string
  // Saved, with something the admin should still read (the shared account
  // cannot query, each member signs in): the check's own words.
  connectedWarning?: string
  retestResult?: { success: boolean; message: string } | null
  // Tables / files: shown for connections that build a catalog.
  showCatalog?: boolean
  indexing?: ConnectionIndexing | null
  // Fallback nouns until a run reports its own ("files", "model tables").
  nounPlural?: string
  stopping?: boolean
  retrying?: boolean
  canEdit?: boolean
  showTools?: boolean
  tools?: SetupTools
}>(), {
  name: '', summaryParts: () => [], connectedDetail: '', connectedWarning: '', retestResult: null,
  showCatalog: false, indexing: null, nounPlural: '', stopping: false, retrying: false, canEdit: false,
  showTools: false, tools: () => ({ state: 'idle', names: [] }),
})
defineEmits<{ (e: 'stop'): void; (e: 'retry'): void; (e: 'edit'): void }>()

const { t } = useI18n()

const catalogState = computed<'running' | 'completed' | 'failed' | 'cancelled'>(() => {
  const status = props.indexing?.status
  if (!props.indexing || isIndexingActive(props.indexing)) return 'running'
  if (status === 'failed') return 'failed'
  if (status === 'cancelled') return 'cancelled'
  return 'completed'
})
const catalogMarkClass = computed(() => ({
  running: 'text-ink-muted', completed: 'text-green-600', failed: 'text-red-600', cancelled: 'text-ink-muted',
}[catalogState.value]))

const nouns = computed(() => {
  const stats = props.indexing?.stats
  const plural = stats?.item_noun_plural || (stats?.item_noun ? `${stats.item_noun}s` : '') || props.nounPlural || t('data.nounTables')
  const singular = stats?.item_noun || plural
  return { singular, plural }
})
const catalogTitle = computed(() => {
  const stats = props.indexing?.stats
  if (catalogState.value === 'running') return t('data.setupFinding', { items: nouns.value.plural })
  if (catalogState.value === 'failed') return t('data.indexingFailed')
  if (catalogState.value === 'cancelled') return t('data.indexingStopped')
  if (stats?.per_user_catalog) return t('data.perUserIndexedHint', { items: nouns.value.plural })
  if (stats?.awaiting_user_sign_in) {
    const items = nouns.value.plural
    return t('data.perUserDiscoveredHint', { items: items.charAt(0).toUpperCase() + items.slice(1) })
  }
  const count = stats?.tool_count != null ? stats.tool_count : (stats?.table_count ?? 0)
  return t('data.setupFound', { n: Number(count).toLocaleString(), noun: count === 1 ? nouns.value.singular : nouns.value.plural })
})

const toolsTitle = computed(() => {
  if (props.tools.state !== 'done') return t('data.setupLoadingTools')
  if (props.tools.names.length) return t('data.setupLoadedTools', { n: props.tools.names.length }, props.tools.names.length)
  return t('data.aboutCapTools')
})
const toolsDetail = computed(() => {
  if (props.tools.state !== 'done') return ''
  if (props.tools.names.length) return t('data.setupToolsHint')
  return props.tools.awaitingSignIn ? t('data.setupToolsAfterSignIn') : t('data.setupNoTools')
})
</script>

<style scoped>
.setup-row { display: flex; gap: 0.75rem; padding: 0.875rem 0; }
.setup-row:first-child { padding-top: 0.25rem; }
.setup-mark { display: flex; height: 1.25rem; width: 1.25rem; flex: none; align-items: center; justify-content: center; }
</style>
