<template>
  <div class="ab-root relative flex h-full min-h-0 w-full bg-surface text-ink" data-testid="agent-builder">
    <!-- ── The agent, written as a sentence ─────────────────────────────── -->
    <aside
      v-show="!expanded"
      class="w-full md:w-[19rem] shrink-0 flex flex-col border-e border-line px-5 py-5 overflow-y-auto"
      :class="narrowPane === 'workspace' ? 'hidden md:flex' : 'flex'"
    >
      <div class="flex items-center justify-between min-h-7 mb-1">
        <span class="text-xs font-medium text-ink-muted">{{ mode === 'onboarding' ? $t('agentBuilder.eyebrowOnboarding') : $t('agentBuilder.eyebrow') }}</span>
        <button
          v-if="mode === 'create'"
          type="button"
          class="-me-1.5 w-7 h-7 inline-flex items-center justify-center rounded-md text-ink-muted hover:text-ink hover:bg-surface-muted transition-colors"
          :aria-label="$t('agentBuilder.close')"
          data-testid="agent-builder-close"
          @click="requestClose"
        >
          <UIcon name="i-heroicons-x-mark" class="w-4 h-4" />
        </button>
      </div>

      <p v-if="folderName" class="mb-1.5 flex items-center gap-1.5 text-xs text-ink-2" data-testid="wizard-folder">
        <UIcon name="i-heroicons-folder" class="size-3.5 text-ink-muted" />{{ $t('agentChart.creatingIn', { name: folderName }) }}
      </p>

      <label for="agent-builder-name" class="sr-only">{{ $t('agentBuilder.nameLabel') }}</label>
      <input
        id="agent-builder-name"
        ref="nameInput"
        v-model="store.name.value"
        dir="auto"
        maxlength="120"
        autocomplete="off"
        :placeholder="$t('agentBuilder.namePlaceholder')"
        :aria-invalid="!!store.nameError.value"
        aria-describedby="agent-builder-name-error"
        class="ab-title w-full bg-transparent outline-none font-semibold tracking-tight text-ink placeholder:text-ink-subtle"
        data-testid="agent-builder-name"
        @input="store.nameError.value = ''"
        @blur="store.saveName()"
        @keydown.enter.prevent="($event.target as HTMLInputElement).blur()"
      />
      <Transition name="ab-fade">
        <p v-if="store.nameError.value" id="agent-builder-name-error" class="mt-1 text-xs text-red-600 dark:text-red-400" role="alert" data-testid="agent-builder-name-error">
          {{ store.nameError.value }}
        </p>
      </Transition>

      <div class="mt-4 flex flex-col gap-0.5">
        <div v-if="store.loading.value" class="flex flex-col gap-4 py-3" aria-hidden="true">
          <span class="bow-shimmer block h-6 w-4/5 rounded-md"></span>
          <span class="bow-shimmer block h-6 w-3/5 rounded-md"></span>
        </div>
        <TransitionGroup v-else name="ab-line" tag="div" class="relative flex flex-col gap-0.5">
          <div
            v-for="line in store.lines.value"
            :key="line.key"
            class="ab-line group"
            :class="{ 'is-active': store.active.value === line.key }"
            :data-testid="`agent-builder-line-${line.kind}`"
          >
            <i18n-t :keypath="lineKeypath(line)" tag="p" scope="global" class="ab-sentence">
              <template #things>
                <button
                  type="button"
                  class="ab-token"
                  :class="{ 'is-todo': line.todo, 'is-active': store.active.value === line.key }"
                  :aria-expanded="store.active.value === line.key"
                  :data-testid="`agent-builder-token-${line.key}`"
                  @click="go(line.key)"
                >{{ tokenText(line) }}</button>
              </template>
              <template #source>
                <span v-if="line.conn" class="inline-flex items-center gap-1.5 align-baseline font-medium text-ink whitespace-nowrap">
                  <DataSourceIcon :type="line.conn.type" :connector-key="line.conn.connector_key" class="h-4 shrink-0 self-center" />
                  <span dir="auto">{{ line.conn.name }}</span>
                </span>
              </template>
            </i18n-t>
            <button
              v-if="mode === 'create' && line.conn"
              type="button"
              class="ab-remove"
              :aria-label="$t('agentBuilder.removeConnection', { name: line.conn.name })"
              :disabled="!!store.busyConnections[line.conn.id]"
              :data-testid="`agent-builder-remove-${line.conn.id}`"
              @click="removeConnection(line.conn)"
            >
              <Spinner v-if="store.busyConnections[line.conn.id]" class="w-3.5 h-3.5" />
              <UIcon v-else name="i-heroicons-x-mark" class="w-3.5 h-3.5" />
            </button>
          </div>

          <div key="__instructions" class="ab-line" :class="{ 'is-active': store.active.value === 'instructions' }" data-testid="agent-builder-line-instructions">
            <i18n-t keypath="agentBuilder.line.follows" tag="p" scope="global" class="ab-sentence">
              <template #things>
                <button
                  type="button"
                  class="ab-token"
                  :class="{ 'is-todo': !store.liveInstructions.value.length, 'is-active': store.active.value === 'instructions' }"
                  :aria-expanded="store.active.value === 'instructions'"
                  data-testid="agent-builder-token-instructions"
                  @click="go('instructions')"
                >{{ instructionsToken }}</button>
              </template>
            </i18n-t>
            <p v-if="instructionsSub" class="mt-0.5 text-xs leading-snug text-ink-muted line-clamp-2" dir="auto" data-testid="agent-builder-instructions-sub">{{ instructionsSub }}</p>
          </div>

          <div v-if="mode === 'create'" key="__add" class="ab-line" :class="{ 'is-active': store.active.value === 'add' }">
            <button type="button" class="ab-add" :aria-expanded="store.active.value === 'add'" data-testid="agent-builder-add" @click="go('add')">
              <UIcon name="i-heroicons-plus" class="w-4 h-4 shrink-0" />{{ $t('agentBuilder.add') }}
            </button>
          </div>
        </TransitionGroup>
      </div>

      <div class="mt-auto pt-5 flex flex-col gap-2.5">
        <p class="text-xs leading-relaxed text-ink-muted" data-testid="agent-builder-status">{{ statusText }}</p>
        <UButton
          block
          size="md"
          color="blue"
          :loading="primaryBusy"
          :disabled="primaryDisabled"
          data-testid="agent-builder-primary"
          @click="onPrimary"
        >{{ primaryLabel }}</UButton>
        <button
          v-if="narrowPane === 'sentence'"
          type="button"
          class="md:hidden text-sm font-medium text-blue-600"
          @click="narrowPane = 'workspace'"
        >{{ $t('agentBuilder.openWorkspace') }}</button>
      </div>
    </aside>

    <!-- ── One workspace, for whichever line is active ──────────────────── -->
    <section
      class="flex-1 min-w-0 min-h-0 flex-col"
      :class="[expanded ? 'p-4' : 'px-5 md:px-6 py-5', narrowPane === 'sentence' ? 'hidden md:flex' : 'flex']"
    >
      <button v-if="!expanded" type="button" class="md:hidden mb-3 self-start inline-flex items-center gap-1 text-sm font-medium text-blue-600" @click="narrowPane = 'sentence'">
        <UIcon name="i-heroicons-chevron-left" class="w-4 h-4 rtl:rotate-180" />{{ store.name.value || $t('agentBuilder.eyebrow') }}
      </button>
      <Transition :name="swapName" mode="out-in">
        <div v-if="store.loading.value" key="__loading" class="flex-1 min-h-0 flex items-center justify-center">
          <Spinner class="w-5 h-5 text-ink-muted" />
        </div>

        <AgentBuilderConnections
          v-else-if="store.active.value === 'add'"
          key="add"
          :connections="store.orgConnections.value"
          :linked-ids="linkedIds"
          :busy="store.busyConnections"
          :registry="store.registry.value"
          :can-connect="canCreateConnection"
          :facets-of="facetsOf"
          @toggle="toggleConnection"
          @connect-new="showAddConnection = true"
          @upload="openUploads"
        />

        <AgentBuilderInstructions
          v-else-if="store.active.value === 'instructions'"
          key="instructions"
          :store="store"
          :agent-name="displayName"
          :before-learn="saveTables"
        />

        <div v-else-if="activeLine" :key="activeLine.key" class="flex-1 min-h-0 flex flex-col" :data-testid="`agent-builder-workspace-${activeLine.kind}`">
          <div v-show="!expanded" class="shrink-0 flex items-center gap-2.5 mb-3">
            <DataSourceIcon v-if="activeLine.conn" :type="activeLine.conn.type" :connector-key="activeLine.conn.connector_key" class="h-5 shrink-0" />
            <div class="min-w-0">
              <h2 class="text-base font-semibold text-ink truncate" dir="auto">{{ activeLine.conn ? activeLine.conn.name : $t('agentBuilder.uploads.title') }}</h2>
              <p class="text-xs text-ink-muted">{{ workspaceHint(activeLine) }}</p>
            </div>
          </div>

          <template v-if="activeLine.kind === 'tables'">
            <div v-if="activeIndexing" class="shrink-0 mb-3 rounded-lg border border-line bg-surface-subtle p-3" data-testid="agent-builder-indexing">
              <p class="mb-2 text-xs text-ink-2">{{ $t('agentBuilder.tables.indexing') }}</p>
              <ConnectionIndexingProgress :indexing="activeIndexing" :show-logs="false" />
            </div>
            <div class="flex-1 min-h-0 flex flex-col">
              <TablesSelector
                ref="tablesRef"
                :key="'tables-' + activeLine.conn.id + '-' + tablesKey"
                :ds-id="store.dsId.value"
                schema="full"
                :connection-filter="String(activeLine.conn.id)"
                fill
                fullscreen-in-place
                :can-update="true"
                :show-refresh="true"
                :show-save="false"
                :show-header="false"
                :show-stats="false"
                :skip-refresh-on-save="true"
                quiet-save
                @selection-change="onSelectionChange(activeLine.conn.id, $event)"
                @saved="store.refreshTableCount(String(activeLine.conn.id))"
                @fullscreen-change="expanded = $event"
              />
            </div>
          </template>

          <div v-else-if="activeLine.kind === 'tools'" class="flex-1 min-h-0 overflow-y-auto -mx-1 px-1">
            <ToolsSelector
              :ds-id="store.dsId.value"
              :connections="[activeLine.conn]"
              :can-update="true"
              :show-header="false"
              @edit-connection="openConnectionDetail"
              @add-mcp="openToolModal('mcp')"
              @add-custom-api="openToolModal('custom_api')"
              @delete-connection="confirmDelete"
            />
          </div>

          <div v-else class="flex-1 min-h-0 overflow-y-auto -mx-1 px-1">
            <AgentFilesPanel :ds-id="store.dsId.value" :can-update="true" @changed="store.refreshUploads()" @edit-connection="openConnectionDetail" />
          </div>

          <div v-if="!expanded && nextStep" class="shrink-0 mt-3 pt-3 border-t border-line flex items-center justify-end">
            <button type="button" class="inline-flex items-center gap-1.5 text-xs font-medium text-blue-600 hover:text-blue-700" data-testid="agent-builder-next" @click="go(nextStep.key)">
              {{ nextStep.label }}<UIcon name="i-heroicons-arrow-right" class="w-3.5 h-3.5 rtl:rotate-180" />
            </button>
          </div>
        </div>

        <div v-else key="__none" class="flex-1"></div>
      </Transition>
    </section>

    <!-- Closing with a draft: say what will be lost, and let them stay. -->
    <Transition name="ab-fade">
      <div v-if="confirmingDiscard" class="absolute inset-0 z-overlay flex items-center justify-center bg-gray-900/30 p-6" data-testid="agent-builder-discard">
        <div class="w-full max-w-sm rounded-xl bg-surface-elevated p-5 shadow-xl" role="alertdialog" aria-modal="true" :aria-label="$t('agentBuilder.discard.title')">
          <h3 class="text-base font-semibold text-ink">{{ $t('agentBuilder.discard.title') }}</h3>
          <p class="mt-1.5 text-sm leading-relaxed text-ink-muted">{{ $t('agentBuilder.discard.body') }}</p>
          <div class="mt-5 flex items-center justify-end gap-2">
            <UButton color="white" size="sm" :disabled="discarding" data-testid="agent-builder-discard-keep" @click="confirmingDiscard = false">{{ $t('agentBuilder.discard.keep') }}</UButton>
            <UButton color="red" size="sm" :loading="discarding" data-testid="agent-builder-discard-confirm" @click="discard">{{ $t('agentBuilder.discard.confirm') }}</UButton>
          </div>
        </div>
      </div>
    </Transition>

    <!-- The moment it exists. -->
    <Transition name="ab-done">
      <div v-if="celebrating" class="absolute inset-0 z-overlay flex flex-col items-center justify-center bg-surface" data-testid="agent-builder-done" role="status">
        <span class="ab-check w-11 h-11 rounded-full bg-green-100 text-green-700 dark:bg-green-500/15 dark:text-green-400 flex items-center justify-center">
          <UIcon name="i-heroicons-check-20-solid" class="w-5 h-5" />
        </span>
        <p class="mt-3 text-base font-semibold text-ink" dir="auto">{{ $t('agentBuilder.created', { name: displayName }) }}</p>
      </div>
    </Transition>

    <AddConnectionModal v-model="showAddConnection" @created="onConnectionCreated" />
    <AddMCPModal v-if="toolModal === 'mcp'" v-model="showToolModal" @created="onToolConnectionCreated" />
    <AddCustomAPIModal v-else-if="toolModal === 'custom_api'" v-model="showToolModal" @created="onToolConnectionCreated" />
    <ConnectionDetailModal v-model="showConnectionDetail" :connection="detailConnection" @updated="store.refreshAll()" />
    <UModal v-model="showDelete" :ui="{ width: 'sm:max-w-sm' }">
      <div class="p-5">
        <h3 class="text-sm font-semibold mb-2">{{ $t('data.deleteConnection') }}</h3>
        <p class="text-xs text-ink-muted mb-3">{{ deletingConnection?.name }}</p>
        <ConnectionDeleteAction
          v-if="showDelete && deletingConnection"
          :key="deletingConnection.id"
          :connection="deletingConnection"
          auto-confirm
          @cancel="showDelete = false"
          @deleted="onConnectionDeleted"
        />
      </div>
    </UModal>
  </div>
</template>

<script setup lang="ts">
import Spinner from '~/components/Spinner.vue'
import DataSourceIcon from '~/components/DataSourceIcon.vue'
import TablesSelector from '~/components/datasources/TablesSelector.vue'
import ToolsSelector from '~/components/datasources/ToolsSelector.vue'
import AgentFilesPanel from '~/components/datasources/AgentFilesPanel.vue'
import ConnectionIndexingProgress from '~/components/ConnectionIndexingProgress.vue'
import AddConnectionModal from '~/components/AddConnectionModal.vue'
import AddMCPModal from '~/components/AddMCPModal.vue'
import AddCustomAPIModal from '~/components/AddCustomAPIModal.vue'
import ConnectionDetailModal from '~/components/ConnectionDetailModal.vue'
import ConnectionDeleteAction from '~/components/ConnectionDeleteAction.vue'
import AgentBuilderConnections from '~/components/agentBuilder/AgentBuilderConnections.vue'
import AgentBuilderInstructions from '~/components/agentBuilder/AgentBuilderInstructions.vue'
import { useAgentBuilder, instructionLabel, type BuilderLine, type BuilderMode } from '~/composables/useAgentBuilder'
import { isIndexingActive } from '~/composables/useConnectionStatus'

const props = withDefaults(defineProps<{
  mode?: BuilderMode
  // Onboarding: the agent already exists.
  dsId?: string
  // Onboarding: which of its two steps this is.
  section?: 'data' | 'instructions'
  folderId?: string | null
  folderName?: string
}>(), { mode: 'create', dsId: '', section: 'data', folderId: null, folderName: '' })

const emit = defineEmits<{
  // Create mode: the agent now exists and is published.
  (e: 'created', id: string): void
  // Create mode: closed without creating; nothing was left behind.
  (e: 'closed'): void
  // Create mode: there is something to lose (the host should not close without asking).
  (e: 'dirty', dirty: boolean): void
  // The table diagram took the whole surface (Escape should only undo that).
  (e: 'expanded', on: boolean): void
  // Onboarding: the user asked for the other step.
  (e: 'navigate', section: 'data' | 'instructions'): void
  // Onboarding: this step is done.
  (e: 'next'): void
  (e: 'finish'): void
}>()

const { t } = useI18n()
const store = useAgentBuilder({ mode: props.mode, folderId: () => props.folderId })

const nameInput = ref<HTMLInputElement | null>(null)
const tablesRef = ref<any>(null)
const tablesKey = ref(0)
const expanded = ref(false)
const confirmingDiscard = ref(false)
const discarding = ref(false)
const celebrating = ref(false)
const advancing = ref(false)
// Below the md breakpoint the two sides take turns.
const narrowPane = ref<'sentence' | 'workspace'>('sentence')
const swapName = ref('ab-swap-forward')

const showAddConnection = ref(false)
const showToolModal = ref(false)
const toolModal = ref<'mcp' | 'custom_api' | null>(null)
const showConnectionDetail = ref(false)
const detailConnection = ref<any>(null)
const showDelete = ref(false)
const deletingConnection = ref<any>(null)

const canCreateConnection = computed(() => useCan('create_connections'))
const linkedIds = computed(() => store.linked.value.map(c => String(c.id)))
// A connection can be several things at once (tables and tools, files and tools).
const facetsOf = (conn: any) => ({ tables: store.hasTables(conn), tools: store.hasTools(conn), files: store.hasFiles(conn) })
const displayName = computed(() => store.name.value.trim() || t('agentBuilder.untitled'))
const activeLine = computed(() => store.lines.value.find(l => l.key === store.active.value) || null)
const activeIndexing = computed(() => {
  const conn = activeLine.value?.conn
  if (!conn) return null
  const live = (store.agent.value?.connections || []).find((c: any) => String(c.id) === String(conn.id))
  return isIndexingActive(live?.indexing) ? live.indexing : null
})

// ── The sentence ─────────────────────────────────────────────────────────
const lineKeypath = (line: BuilderLine) => ({
  tables: 'agentBuilder.line.reads',
  tools: 'agentBuilder.line.uses',
  files: 'agentBuilder.line.knows',
  uploads: 'agentBuilder.line.knowsUploads',
}[line.kind])

function tokenText(line: BuilderLine) {
  if (line.kind === 'tables') {
    if (line.count === null) return t('agentBuilder.token.tablesUnknown')
    return line.count ? t('agentBuilder.token.tables', line.count) : t('agentBuilder.token.chooseTables')
  }
  if (line.kind === 'tools') return t('agentBuilder.token.tools', line.count || 0)
  if (line.kind === 'uploads') return t('agentBuilder.token.uploads', line.count || 0)
  return t('agentBuilder.token.files')
}

const instructionsToken = computed(() => {
  const n = store.liveInstructions.value.length
  return n ? t('agentBuilder.token.instructions', n) : t('agentBuilder.token.noInstructions')
})
const instructionsSub = computed(() => {
  if (store.learning.value) return t('agentBuilder.sub.learning')
  const pending = store.suggestions.value.length
  if (pending) return t('agentBuilder.sub.suggestions', pending)
  const names = store.liveInstructions.value.map(i => instructionLabel(i, '')).filter(Boolean).slice(0, 3)
  return names.join(' · ')
})

const statusText = computed(() => {
  const tables = store.lines.value.filter(l => l.kind === 'tables').reduce((n, l) => n + (l.count || 0), 0)
  const tools = store.lines.value.filter(l => l.kind === 'tools').reduce((n, l) => n + (l.count || 0), 0)
  const hasTableLines = store.lines.value.some(l => l.kind === 'tables')
  const hasToolLines = store.lines.value.some(l => l.kind === 'tools')
  const parts: string[] = []
  if (hasTableLines) parts.push(t('agentBuilder.status.tables', tables))
  if (hasToolLines) parts.push(t('agentBuilder.status.tools', tools))
  if (store.lines.value.some(l => l.kind === 'files')) parts.push(t('agentBuilder.token.files'))
  if (store.uploads.value.length) parts.push(t('agentBuilder.status.uploads', store.uploads.value.length))
  if (!parts.length) parts.push(t('agentBuilder.status.noData'))
  const ins = store.liveInstructions.value.length
  parts.push(ins ? t('agentBuilder.status.instructions', ins) : t('agentBuilder.status.noInstructions'))
  return t('agentBuilder.status.summary', { list: parts.join(', ') })
})

function workspaceHint(line: BuilderLine) {
  if (line.kind === 'tables') return t('agentBuilder.tables.hint')
  if (line.kind === 'tools') return t('agentBuilder.tools.hint')
  return t('agentBuilder.files.hint')
}

// The order the lines are read in is the order the work is done in.
const order = computed(() => [...store.lines.value.map(l => l.key), 'instructions'])
const nextStep = computed(() => {
  if (props.mode !== 'create') return null
  const i = order.value.indexOf(store.active.value)
  const key = i >= 0 ? order.value[i + 1] : null
  if (!key) return null
  if (key === 'instructions') return { key, label: t('agentBuilder.next.instructions') }
  const line = store.lines.value.find(l => l.key === key)
  return { key, label: t('agentBuilder.next.source', { name: line?.conn?.name || t('agentBuilder.uploads.title') }) }
})

// ── Moving between lines ─────────────────────────────────────────────────
/** Save whatever the current workspace holds unsaved. False = stay put. */
async function saveTables(): Promise<boolean> {
  if (activeLine.value?.kind !== 'tables' || !tablesRef.value?.save) return true
  const ok = await tablesRef.value.save()
  if (ok === false) return false
  await store.refreshTableCount(String(activeLine.value.conn.id))
  return true
}

// Moves are taken one at a time, in the order they were asked for: a second
// click made while the first is still saving is not dropped, it follows it.
let moving: Promise<void> = Promise.resolve()
function go(key: string): Promise<void> {
  moving = moving.then(() => move(key)).catch(() => {})
  return moving
}

async function move(key: string) {
  narrowPane.value = 'workspace'
  if (key === store.active.value) return
  if (props.mode === 'onboarding' && (key === 'instructions') !== (props.section === 'instructions')) {
    if (!(await saveTables())) return
    // The other step is another route: what is being written is saved first.
    if (!(await store.saveEditing())) return
    emit('navigate', key === 'instructions' ? 'instructions' : 'data')
    return
  }
  if (!(await saveTables())) return
  const all = ['add', ...order.value]
  swapName.value = all.indexOf(key) >= all.indexOf(store.active.value) ? 'ab-swap-forward' : 'ab-swap-back'
  expanded.value = false
  store.active.value = key
}

// Table picks are local to the selector until saved; `dirty` says some are pending.
const tablesDirty = ref(false)
function onSelectionChange(connectionId: string, counts: { selected: number; total: number; dirty?: boolean }) {
  store.tableCounts[String(connectionId)] = { selected: counts.selected, total: counts.total }
  tablesDirty.value = !!counts.dirty
}
watch(() => store.active.value, () => { tablesDirty.value = false })

// Tool toggles save themselves and tell nobody, so the sentence follows by asking.
let toolsTimer: ReturnType<typeof setInterval> | null = null
watch(() => store.active.value.startsWith('tools:'), (on) => {
  if (toolsTimer) { clearInterval(toolsTimer); toolsTimer = null }
  if (on) toolsTimer = setInterval(() => store.refreshTools(), 2500)
  else store.refreshTools()
})

// A connection that is still being read: poll until its catalog is there.
// When one finishes, only that connection is refreshed. The selector on screen
// is remounted (to load the new catalog) only if it shows that connection, and
// its pending picks are saved first; another connection's selector, and
// whatever is unsaved in it, is left alone.
let indexingTimer: ReturnType<typeof setInterval> | null = null
const indexingIds = computed(() => store.indexingConnections.value.map((c: any) => String(c.id)).sort().join(','))
watch(indexingIds, async (now, before) => {
  if (indexingTimer) { clearInterval(indexingTimer); indexingTimer = null }
  if (now) indexingTimer = setInterval(() => store.refreshAgent(), 2000)
  const still = new Set(now ? now.split(',') : [])
  const finished = (before ? before.split(',') : []).filter(id => !still.has(id))
  for (const id of finished) {
    const onScreen = activeLine.value?.kind === 'tables' && String(activeLine.value.conn.id) === id
    if (onScreen) {
      if (tablesDirty.value && !(await saveTables())) continue
      tablesKey.value++
    }
    await store.refreshTableCount(id)
  }
})

// ── Connections ──────────────────────────────────────────────────────────
async function toggleConnection(conn: any) {
  if (linkedIds.value.includes(String(conn.id))) await store.removeConnection(conn)
  else {
    swapName.value = 'ab-swap-forward'
    await store.addConnection(conn)
  }
}

async function removeConnection(conn: any) {
  if (store.active.value.endsWith(`:${conn.id}`)) tablesRef.value = null
  await store.removeConnection(conn)
}

async function openUploads() {
  if (!(await store.ensureAgent())) return
  swapName.value = 'ab-swap-forward'
  store.active.value = 'uploads'
}

async function onConnectionCreated(payload: any) {
  showAddConnection.value = false
  // A sample database installs as a finished agent of its own. With nothing
  // started here, that agent is the result. With work in progress, the work
  // is kept: the sample's connection joins the agent being built.
  if (payload?.isDemo && payload?.id) {
    if (!store.isDirty.value) { emit('created', String(payload.id)); return }
    // The sample agent is new to this session: learn its permissions first.
    try { await useAuth().getSession() } catch { /* the calls below still run */ }
    const { data } = await useMyFetch(`/data_sources/${payload.id}/connections`, { method: 'GET' })
    const sample = ((data.value as any[]) || [])[0]
    await store.loadOrgConnections()
    if (sample) await store.addConnection(store.orgConnections.value.find(c => String(c.id) === String(sample.id)) || sample)
    return
  }
  if (!payload?.id) return
  try { await useAuth().getSession() } catch { /* the list below still loads */ }
  await store.loadOrgConnections()
  const conn = store.orgConnections.value.find(c => String(c.id) === String(payload.id)) || payload
  await store.addConnection(conn)
}

function openToolModal(type: 'mcp' | 'custom_api') {
  toolModal.value = type
  showToolModal.value = true
}

async function onToolConnectionCreated(conn: any) {
  showToolModal.value = false
  if (conn?.id) await onConnectionCreated(conn)
}

function openConnectionDetail(conn: any) {
  detailConnection.value = conn
  showConnectionDetail.value = true
}

function confirmDelete(conn: any) {
  deletingConnection.value = conn
  showDelete.value = true
}

async function onConnectionDeleted() {
  showDelete.value = false
  store.active.value = 'add'
  await Promise.all([store.refreshAll(), store.loadOrgConnections()])
}

// ── The primary action ───────────────────────────────────────────────────
const primaryBusy = computed(() => store.publishing.value || advancing.value)
const primaryDisabled = computed(() => primaryBusy.value || store.creating.value || celebrating.value || (props.mode === 'create' && !store.name.value.trim()))
const primaryLabel = computed(() => {
  if (props.mode === 'create') return t('agentBuilder.create')
  return props.section === 'instructions' ? t('onboarding.context.save') : t('onboarding.schema.save')
})

async function onPrimary() {
  if (primaryDisabled.value) return
  advancing.value = true
  try {
    if (!(await saveTables())) return
    if (!(await store.saveName())) return
    if (props.mode === 'onboarding') {
      if (props.section === 'instructions') {
        // Saved by the store, so it works from whichever workspace is open.
    if (!(await store.saveEditing())) { store.active.value = props.mode === 'create' || props.section === 'instructions' ? 'instructions' : store.active.value; return }
        emit('finish')
      } else emit('next')
      return
    }
    // Saved by the store, so it works from whichever workspace is open.
    if (!(await store.saveEditing())) { store.active.value = props.mode === 'create' || props.section === 'instructions' ? 'instructions' : store.active.value; return }
    const id = await store.publish()
    if (!id) { nameInput.value?.focus(); return }
    celebrating.value = true
    setTimeout(() => emit('created', id), 1100)
  } finally {
    advancing.value = false
  }
}

// ── Closing ──────────────────────────────────────────────────────────────
function requestClose() {
  if (celebrating.value) return
  // Escape from the full-size diagram steps back to the builder, nothing more.
  if (expanded.value) { tablesRef.value?.exitFullscreen?.(); expanded.value = false; return }
  if (confirmingDiscard.value) { confirmingDiscard.value = false; return }
  // One guard for the X, Escape and a click outside: an untouched builder
  // closes at once; anything typed, written or added asks first.
  if (store.isDirty.value) confirmingDiscard.value = true
  else emit('closed')
}

async function discard() {
  discarding.value = true
  try {
    // Waits for a draft still being created, deletes it, and stays open if
    // that fails: closing then would leave the draft behind.
    if (!(await store.discard())) { confirmingDiscard.value = false; return }
    confirmingDiscard.value = false
    emit('closed')
  } finally {
    discarding.value = false
  }
}

watch(() => store.isDirty.value, dirty => emit('dirty', dirty), { immediate: true })
watch(expanded, on => emit('expanded', on))

onMounted(async () => {
  if (props.dsId) {
    await store.load(props.dsId)
    store.active.value = props.section === 'instructions' ? 'instructions' : (store.firstDataLine() || 'instructions')
    narrowPane.value = 'workspace'
  } else {
    await store.start()
    await nextTick()
    nameInput.value?.focus()
  }
})

onBeforeUnmount(() => {
  if (toolsTimer) clearInterval(toolsTimer)
  if (indexingTimer) clearInterval(indexingTimer)
})

defineExpose({ requestClose, saveTables, store })
</script>

<style scoped>
/* The name is the agent's title. The selector outweighs the phone rule that
   pins every input to 16px (this is larger, so iOS still does not zoom). */
.ab-root input.ab-title:not([type='checkbox']):not([type='radio']):not([type='range']) {
  font-size: 1.25rem !important;
  line-height: 1.75rem;
}
@media (max-width: 640px) {
  .ab-root input.ab-title:not([type='checkbox']):not([type='radio']):not([type='range']) {
    font-size: 1.25rem !important;
    line-height: 1.75rem;
  }
}

.ab-line {
  position: relative;
  margin-inline: -0.5rem;
  padding: 0.375rem 0.5rem;
  border-radius: 0.5rem;
  transition: background-color 180ms ease-out;
}
.ab-line.is-active { background-color: rgb(var(--bow-accent-50) / 1); }
.dark .ab-line.is-active { background-color: rgb(var(--bow-accent-500) / 0.12); }

.ab-sentence {
  font-size: 0.9375rem;
  line-height: 1.5rem;
  color: rgb(var(--bow-ink-muted-rgb));
  padding-inline-end: 1.5rem;
  overflow-wrap: anywhere;
}
.ab-token {
  display: inline;
  padding: 0 0.1rem;
  font-weight: 600;
  color: rgb(var(--bow-ink-rgb));
  border-bottom: 1.5px solid rgb(var(--bow-line-strong-rgb));
  transition: border-color 140ms ease-out, color 140ms ease-out;
}
.ab-token:hover { border-bottom-color: rgb(var(--bow-accent-600)); }
.ab-token.is-active { border-bottom-color: rgb(var(--bow-accent-600)); }
.ab-token.is-todo { color: rgb(var(--bow-accent-700)); border-bottom-color: rgb(var(--bow-accent-600)); }
.dark .ab-token.is-todo { color: rgb(var(--bow-accent-300)); }

.ab-remove {
  position: absolute;
  top: 0.375rem;
  inset-inline-end: 0.25rem;
  width: 1.5rem;
  height: 1.5rem;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 0.375rem;
  color: rgb(var(--bow-ink-muted-rgb));
  opacity: 0;
  transition: opacity 120ms ease-out, background-color 120ms ease-out;
}
.ab-line:hover .ab-remove, .ab-remove:focus-visible, .ab-remove:disabled { opacity: 1; }
.ab-remove:hover { background-color: rgb(var(--bow-bg-muted-rgb)); color: rgb(var(--bow-ink-rgb)); }
@media (hover: none) { .ab-remove { opacity: 1; } }

.ab-add {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  font-size: 0.9375rem;
  line-height: 1.5rem;
  font-weight: 500;
  color: rgb(var(--bow-accent-700));
}
.dark .ab-add { color: rgb(var(--bow-accent-300)); }

/* Lines arriving in and leaving the sentence. */
.ab-line-enter-active, .ab-line-leave-active { transition: opacity 200ms ease-out, transform 200ms ease-out; }
.ab-line-enter-from { opacity: 0; transform: translateY(-6px); }
.ab-line-leave-to { opacity: 0; transform: translateX(-8px); }
.ab-line-leave-active { position: absolute; inset-inline: 0; }
.ab-line-move { transition: transform 220ms ease-out; }

/* The workspace follows the line: forward slides one way, back the other. */
.ab-swap-forward-enter-active, .ab-swap-forward-leave-active,
.ab-swap-back-enter-active, .ab-swap-back-leave-active { transition: opacity 160ms ease-out, transform 160ms ease-out; }
.ab-swap-forward-enter-from, .ab-swap-back-leave-to { opacity: 0; transform: translateX(10px); }
.ab-swap-forward-leave-to, .ab-swap-back-enter-from { opacity: 0; transform: translateX(-10px); }
[dir='rtl'] .ab-swap-forward-enter-from, [dir='rtl'] .ab-swap-back-leave-to { transform: translateX(-10px); }
[dir='rtl'] .ab-swap-forward-leave-to, [dir='rtl'] .ab-swap-back-enter-from { transform: translateX(10px); }

.ab-fade-enter-active, .ab-fade-leave-active { transition: opacity 140ms ease-out; }
.ab-fade-enter-from, .ab-fade-leave-to { opacity: 0; }

.ab-done-enter-active { transition: opacity 200ms ease-out; }
.ab-done-enter-from { opacity: 0; }
.ab-check { animation: ab-pop 420ms cubic-bezier(0.16, 1, 0.3, 1) both; }
@keyframes ab-pop {
  from { transform: scale(0.6); opacity: 0; }
  to { transform: scale(1); opacity: 1; }
}
</style>
