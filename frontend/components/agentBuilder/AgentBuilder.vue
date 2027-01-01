<template>
  <!-- One column. Pick connections, then either go straight to the one that
       was picked or land on the list of what the agent has; every row opens
       in this same column and comes back. -->
  <div class="relative flex h-full min-h-0 w-full flex-col bg-surface text-ink" data-testid="agent-builder">
    <!-- Header -->
    <header v-show="!expanded" class="shrink-0 flex items-center gap-2 h-12 px-5 border-b border-line">
      <button
        v-if="canGoBack"
        type="button"
        class="-ms-1.5 w-7 h-7 inline-flex items-center justify-center rounded-md text-ink-2 hover:bg-surface-muted transition-colors"
        :aria-label="$t('agentBuilder.back')"
        data-testid="agent-builder-back"
        @click="goBack"
      >
        <UIcon name="i-heroicons-chevron-left" class="w-4 h-4 rtl:rotate-180" />
      </button>
      <DataSourceIcon v-if="activeLine?.conn" :type="activeLine.conn.type" :connector-key="activeLine.conn.connector_key" class="h-4 shrink-0" />
      <h1 class="flex-1 min-w-0 truncate text-sm font-semibold text-ink" dir="auto" data-testid="agent-builder-title">{{ title }}</h1>
      <span v-if="folderName && !isDetail" class="hidden sm:flex items-center gap-1 text-xs text-ink-muted" data-testid="wizard-folder">
        <UIcon name="i-heroicons-folder" class="size-3.5" />{{ $t('agentChart.creatingIn', { name: folderName }) }}
      </span>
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
    </header>

    <!-- Body -->
    <div class="flex-1 min-h-0 flex flex-col" :class="expanded ? 'p-3' : ''">
      <Transition :name="swapName" mode="out-in">
        <div v-if="store.loading.value" key="__loading" class="flex-1 min-h-0 flex items-center justify-center">
          <Spinner class="w-5 h-5 text-ink-muted" />
        </div>

        <!-- Pick: several connections at once -->
        <div v-else-if="screen === 'add'" key="add" class="flex-1 min-h-0 flex flex-col gap-4 px-5 py-4">
          <div v-if="mode === 'create' && !store.dsId.value" class="shrink-0">
            <label for="agent-builder-name" class="ab-label">{{ $t('agentBuilder.name') }}</label>
            <input
              id="agent-builder-name"
              ref="nameInput"
              v-model="store.name.value"
              dir="auto"
              maxlength="120"
              autocomplete="off"
              :placeholder="$t('agentBuilder.namePlaceholder')"
              :aria-invalid="!!store.nameError.value"
              class="ab-input"
              data-testid="agent-builder-name"
              @input="store.nameError.value = ''"
            />
            <p v-if="store.nameError.value" class="mt-1 text-xs text-red-600 dark:text-red-400" role="alert" data-testid="agent-builder-name-error">{{ store.nameError.value }}</p>
          </div>
          <AgentBuilderConnections
            :connections="store.orgConnections.value"
            :linked-ids="picked"
            :busy="{}"
            :registry="store.registry.value"
            :can-connect="canCreateConnection"
            :facets-of="facetsOf"
            @toggle="togglePick"
            @connect-new="showAddConnection = true"
            @upload="openUploads"
          />
        </div>

        <!-- Home: what the agent has -->
        <div v-else-if="screen === 'home'" key="home" class="flex-1 min-h-0 overflow-y-auto px-5 py-4 flex flex-col gap-5" data-testid="agent-builder-home">
          <div>
            <label for="agent-builder-name" class="ab-label">{{ $t('agentBuilder.name') }}</label>
            <input
              id="agent-builder-name"
              ref="nameInput"
              v-model="store.name.value"
              dir="auto"
              maxlength="120"
              autocomplete="off"
              :placeholder="$t('agentBuilder.namePlaceholder')"
              :aria-invalid="!!store.nameError.value"
              class="ab-input"
              data-testid="agent-builder-name"
              @input="store.nameError.value = ''"
              @blur="store.saveName()"
              @keydown.enter.prevent="($event.target as HTMLInputElement).blur()"
            />
            <p v-if="store.nameError.value" class="mt-1 text-xs text-red-600 dark:text-red-400" role="alert" data-testid="agent-builder-name-error">{{ store.nameError.value }}</p>
          </div>

          <!-- Data, tools and files -->
          <section>
            <h2 class="ab-label">{{ $t('agentBuilder.sectionData') }}</h2>
            <TransitionGroup v-if="store.lines.value.length" name="ab-row" tag="ul" class="ab-box relative">
              <li v-for="line in store.lines.value" :key="line.key" class="ab-row" :data-testid="`agent-builder-line-${line.kind}`">
                <DataSourceIcon v-if="line.conn" :type="line.conn.type" :connector-key="line.conn.connector_key" class="h-4 shrink-0" />
                <UIcon v-else name="i-heroicons-arrow-up-tray" class="w-4 h-4 shrink-0 text-ink-muted" />
                <span class="min-w-0 truncate text-sm font-medium text-ink" dir="auto">{{ line.conn ? line.conn.name : $t('agentBuilder.uploads.title') }}</span>
                <span class="shrink-0 nums text-xs" :class="line.todo ? 'font-medium text-blue-700 dark:text-blue-300' : 'text-ink-muted'" :data-testid="`agent-builder-detail-${line.key}`">{{ detailText(line) }}</span>
                <span class="flex-1"></span>
                <button type="button" class="ab-link" :data-testid="`agent-builder-token-${line.key}`" @click="go(line.key)">{{ actionText(line) }}</button>
                <button
                  v-if="mode === 'create' && line.conn"
                  type="button"
                  class="w-6 h-6 inline-flex items-center justify-center rounded text-ink-muted hover:text-ink hover:bg-surface-muted transition-colors disabled:opacity-50"
                  :aria-label="$t('agentBuilder.removeConnection', { name: line.conn.name })"
                  :disabled="!!store.busyConnections[line.conn.id]"
                  :data-testid="`agent-builder-remove-${line.conn.id}`"
                  @click="store.removeConnection(line.conn)"
                >
                  <Spinner v-if="store.busyConnections[line.conn.id]" class="w-3 h-3" />
                  <UIcon v-else name="i-heroicons-x-mark" class="w-3.5 h-3.5" />
                </button>
              </li>
            </TransitionGroup>
            <p v-else class="text-xs text-ink-muted">{{ $t('agentBuilder.status.noData') }}</p>
            <button v-if="mode === 'create'" type="button" class="ab-link mt-2.5 inline-flex items-center gap-1.5" data-testid="agent-builder-add" @click="go('add')">
              <UIcon name="i-heroicons-plus" class="w-3.5 h-3.5" />{{ $t('agentBuilder.connections.title') }}
            </button>
          </section>

          <!-- Instructions -->
          <section data-testid="agent-builder-instructions-list">
            <h2 class="ab-label">
              {{ $t('agentBuilder.instructions.title') }}
              <span class="ms-1.5 font-normal text-ink-muted">{{ $t('agentBuilder.instructions.subtitle', { name: displayName }) }}</span>
            </h2>
            <div
              v-if="store.learnMessage.value"
              class="mb-2 flex items-start gap-2 rounded-md px-2.5 py-1.5 text-xs"
              :class="store.learnMessage.value.kind === 'error' ? 'bg-amber-50 text-amber-900 dark:bg-amber-500/10 dark:text-amber-200' : 'bg-surface-muted text-ink-2'"
              role="status"
              data-testid="agent-builder-learn-message"
            >
              <span class="flex-1">{{ store.learnMessage.value.text }}</span>
              <button type="button" class="shrink-0 text-ink-muted hover:text-ink" :aria-label="$t('agentBuilder.close')" @click="store.learnMessage.value = null">
                <UIcon name="i-heroicons-x-mark" class="w-3.5 h-3.5" />
              </button>
            </div>
            <ul v-if="instructionRows.length || store.learning.value" class="ab-box">
              <li v-for="row in instructionRows" :key="row.ins.id" class="ab-row">
                <UIcon :name="row.suggested ? 'i-heroicons-sparkles' : 'i-heroicons-document-text'" class="w-4 h-4 shrink-0 text-ink-muted" />
                <span class="min-w-0 truncate text-sm font-medium text-ink" dir="auto">{{ instructionLabel(row.ins, $t('agentsPage.untitledInstruction')) }}</span>
                <span class="shrink-0 nums text-xs" :class="row.suggested ? 'font-medium text-blue-700 dark:text-blue-300' : 'text-ink-muted'">
                  {{ row.suggested ? $t('agentBuilder.instructions.suggested') : $t('agentsPage.tokenCount', { count: formatTokens(estimateTokens(row.ins.text)) }) }}
                </span>
                <span class="flex-1"></span>
                <button type="button" class="ab-link" :data-testid="row.suggested ? `agent-builder-suggestion-${row.ins.id}` : `agent-builder-instruction-${row.ins.id}`" @click="openInstruction(row.ins)">
                  {{ row.suggested ? $t('agentBuilder.action.review') : $t('agentBuilder.action.open') }}
                </button>
              </li>
              <li v-if="store.learning.value" class="ab-row" data-testid="agent-builder-learning">
                <UIcon name="i-heroicons-sparkles" class="w-4 h-4 shrink-0 text-ink-muted" />
                <span class="bow-shimmer block h-2.5 w-28 rounded"></span>
                <span class="text-xs text-ink-muted">{{ $t('agentBuilder.sub.learning') }}</span>
              </li>
            </ul>
            <p v-else class="text-xs text-ink-muted" data-testid="agent-builder-instructions-empty">
              {{ store.linked.value.length ? $t('agentBuilder.instructions.emptyBody') : $t('agentBuilder.instructions.emptyBodyNoData') }}
            </p>
            <div class="mt-2.5 flex flex-wrap items-center gap-2">
              <UButton color="white" size="xs" icon="i-heroicons-plus" data-testid="agent-builder-add-instruction" @click="newInstruction">{{ $t('agentBuilder.instructions.add') }}</UButton>
              <UTooltip :text="store.linked.value.length ? '' : $t('agentBuilder.instructions.learnNeedsData')" :prevent="!!store.linked.value.length">
                <UButton
                  color="white"
                  size="xs"
                  icon="i-heroicons-sparkles"
                  :loading="store.learning.value"
                  :disabled="!store.linked.value.length || store.learning.value"
                  data-testid="agent-builder-learn"
                  @click="store.learn()"
                >{{ store.learning.value ? $t('agentBuilder.instructions.learning') : $t('agentBuilder.instructions.learn') }}</UButton>
              </UTooltip>
              <button v-if="!store.agent.value?.git_repository" type="button" class="ab-link ms-auto inline-flex items-center gap-1.5" data-testid="agent-builder-git" @click="openGit">
                <GitBranchIcon class="w-3.5 h-3.5" />{{ $t('onboarding.context.integrateGit') }}
              </button>
            </div>
          </section>
        </div>

        <!-- One instruction -->
        <div v-else-if="screen === 'instructions'" key="instructions" class="flex-1 min-h-0 flex flex-col">
          <AgentBuilderInstructions :store="store" :agent-name="displayName" detail @empty="go('home')" />
        </div>

        <!-- One connection's tables, tools or files -->
        <div v-else-if="activeLine && store.dsId.value" :key="activeLine.key" class="flex-1 min-h-0 flex flex-col" :class="expanded ? '' : 'px-5 py-4'" :data-testid="`agent-builder-workspace-${activeLine.kind}`">
          <template v-if="activeLine.kind === 'tables'">
            <div v-if="activeIndexing" class="shrink-0 mb-3 rounded-md border border-line bg-surface-subtle p-3" data-testid="agent-builder-indexing">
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
        </div>

        <div v-else key="__none" class="flex-1"></div>
      </Transition>
    </div>

    <!-- Footer: where things stand, and the one next step -->
    <!-- While an instruction is being written its own Save / Cancel bar is the footer. -->
    <footer v-show="!expanded && !(screen === 'instructions' && store.editing.value)" class="shrink-0 flex items-center gap-2 h-14 px-5 border-t border-line">
      <p class="flex-1 min-w-0 truncate text-xs text-ink-muted" data-testid="agent-builder-status">{{ footerText }}</p>
      <template v-if="screen === 'add'">
        <UButton v-if="store.dsId.value" color="white" size="sm" data-testid="agent-builder-back-home" @click="go('home')">{{ $t('agentBuilder.back') }}</UButton>
        <UButton v-else color="white" size="sm" data-testid="agent-builder-cancel" @click="requestClose">{{ $t('common.cancel') }}</UButton>
        <UButton color="blue" size="sm" :loading="advancing || store.creating.value" data-testid="agent-builder-next" @click="onNext">{{ $t('agentBuilder.next') }}</UButton>
      </template>
      <template v-else-if="showPrimary">
        <UButton v-if="mode === 'create'" color="white" size="sm" data-testid="agent-builder-cancel" @click="requestClose">{{ $t('common.cancel') }}</UButton>
        <UButton color="blue" size="sm" :loading="primaryBusy" :disabled="primaryDisabled" data-testid="agent-builder-primary" @click="onPrimary">{{ primaryLabel }}</UButton>
      </template>
      <UButton v-else color="blue" size="sm" data-testid="agent-builder-done" @click="go('home')">{{ $t('agentBuilder.done') }}</UButton>
    </footer>

    <!-- Closing with something to lose: say what, and let them stay. -->
    <Transition name="ab-fade">
      <div v-if="confirmingDiscard" class="absolute inset-0 z-overlay flex items-center justify-center bg-gray-900/30 p-6" data-testid="agent-builder-discard">
        <div class="w-full max-w-sm rounded-xl bg-surface-elevated p-5 shadow-xl" role="alertdialog" aria-modal="true" :aria-label="$t('agentBuilder.discard.title')">
          <h3 class="text-sm font-semibold text-ink">{{ $t('agentBuilder.discard.title') }}</h3>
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
      <div v-if="celebrating" class="absolute inset-0 z-overlay flex flex-col items-center justify-center bg-surface" data-testid="agent-builder-done-mark" role="status">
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
    <GitRepoModalComponent
      v-if="store.dsId.value"
      v-model="showGit"
      :datasource-id="store.dsId.value"
      :git-repository="store.agent.value?.git_repository"
      :metadata-resources="{ resources: [] }"
      @changed="onGitChanged"
      @update:model-value="v => { if (!v) onGitChanged() }"
    />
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
import GitRepoModalComponent from '~/components/GitRepoModalComponent.vue'
import GitBranchIcon from '~/components/icons/GitBranchIcon.vue'
import AgentBuilderConnections from '~/components/agentBuilder/AgentBuilderConnections.vue'
import AgentBuilderInstructions from '~/components/agentBuilder/AgentBuilderInstructions.vue'
import { useAgentBuilder, instructionLabel, type BuilderLine, type BuilderMode } from '~/composables/useAgentBuilder'
import { isIndexingActive } from '~/composables/useConnectionStatus'
import { estimateTokens, formatTokens } from '~/utils/tokens'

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
const swapName = ref('ab-swap-forward')
// The pick screen's own selection: nothing is linked until "Next".
const picked = ref<string[]>([])

const showAddConnection = ref(false)
const showToolModal = ref(false)
const toolModal = ref<'mcp' | 'custom_api' | null>(null)
const showConnectionDetail = ref(false)
const detailConnection = ref<any>(null)
const showDelete = ref(false)
const deletingConnection = ref<any>(null)
const showGit = ref(false)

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

// ── Which screen ─────────────────────────────────────────────────────────
const screen = computed<'add' | 'home' | 'instructions' | 'detail'>(() => {
  const a = store.active.value
  return a === 'add' || a === 'home' || a === 'instructions' ? a : 'detail'
})
const isDetail = computed(() => screen.value === 'detail' || screen.value === 'instructions')
const canGoBack = computed(() => isDetail.value || (screen.value === 'add' && !!store.dsId.value))
const currentInstruction = computed(() => store.instructions.value.find(i => i.id === store.selectedInstructionId.value) || null)
const title = computed(() => {
  if (screen.value === 'detail') return activeLine.value?.conn ? activeLine.value.conn.name : t('agentBuilder.uploads.title')
  if (screen.value === 'instructions') {
    const ins = store.editing.value || currentInstruction.value
    return ins ? instructionLabel(ins as any, t('agentsPage.untitledInstruction')) : t('agentBuilder.instructions.title')
  }
  if (screen.value === 'add' && store.dsId.value) return t('agentBuilder.connections.title')
  return props.mode === 'onboarding' ? t('agentBuilder.eyebrowOnboarding') : t('agentBuilder.eyebrow')
})

// ── Rows ─────────────────────────────────────────────────────────────────
function detailText(line: BuilderLine) {
  if (line.kind === 'tables') {
    if (line.count === null) return ''
    return line.count ? t('agentBuilder.detail.tables', { n: line.count, total: line.total ?? line.count }) : t('agentBuilder.detail.noTables')
  }
  if (line.kind === 'tools') return t('agentBuilder.detail.tools', { n: line.count || 0, total: line.total ?? (line.count || 0) })
  if (line.kind === 'uploads') return t('agentBuilder.status.uploads', line.count || 0)
  return ''
}
function actionText(line: BuilderLine) {
  if (line.kind === 'tables') return t('agentBuilder.action.tables')
  if (line.kind === 'tools') return t('agentBuilder.action.tools')
  return t('agentBuilder.action.files')
}
// Published first, then the user's own drafts, then what AI suggested.
const instructionRows = computed(() => [
  ...[...store.liveInstructions.value, ...store.ownDrafts.value].map(ins => ({ ins, suggested: false })),
  ...store.suggestions.value.map(ins => ({ ins, suggested: true })),
])

const statusText = computed(() => {
  const tables = store.lines.value.filter(l => l.kind === 'tables').reduce((n, l) => n + (l.count || 0), 0)
  const tools = store.lines.value.filter(l => l.kind === 'tools').reduce((n, l) => n + (l.count || 0), 0)
  const parts: string[] = []
  if (store.lines.value.some(l => l.kind === 'tables')) parts.push(t('agentBuilder.status.tables', tables))
  if (store.lines.value.some(l => l.kind === 'tools')) parts.push(t('agentBuilder.status.tools', tools))
  if (store.lines.value.some(l => l.kind === 'files')) parts.push(t('agentBuilder.token.files'))
  if (store.uploads.value.length) parts.push(t('agentBuilder.status.uploads', store.uploads.value.length))
  if (!parts.length) parts.push(t('agentBuilder.status.noData'))
  const ins = store.liveInstructions.value.length
  parts.push(ins ? t('agentBuilder.status.instructions', ins) : t('agentBuilder.status.noInstructions'))
  return t('agentBuilder.status.summary', { list: parts.join(', ') })
})
const footerText = computed(() => {
  if (screen.value === 'add') return t('agentBuilder.selected', picked.value.length)
  if (screen.value === 'detail' && activeLine.value) {
    return activeLine.value.kind === 'tables' ? t('agentBuilder.tables.hint') : activeLine.value.kind === 'tools' ? t('agentBuilder.tools.hint') : t('agentBuilder.files.hint')
  }
  if (screen.value === 'instructions') return store.learning.value ? t('agentBuilder.sub.learning') : ''
  return statusText.value
})

// ── Moving between screens ───────────────────────────────────────────────
/** Save whatever the tables screen holds unsaved. False = stay put. */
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
  if (key === store.active.value) return
  // Leaving a screen keeps what was done on it.
  if (!(await saveTables())) return
  if (store.active.value === 'instructions' && !(await store.saveEditing())) return
  if (key === 'add') picked.value = [...linkedIds.value]
  const depth = (k: string) => (k === 'add' && !store.dsId.value ? 0 : k === 'home' ? 1 : 2)
  swapName.value = depth(key) >= depth(store.active.value) ? 'ab-swap-forward' : 'ab-swap-back'
  expanded.value = false
  store.active.value = key
}

const goBack = () => go('home')

// Table picks are local to the selector until saved; `dirty` says some are pending.
const tablesDirty = ref(false)
function onSelectionChange(connectionId: string, counts: { selected: number; total: number; dirty?: boolean }) {
  store.tableCounts[String(connectionId)] = { selected: counts.selected, total: counts.total }
  tablesDirty.value = !!counts.dirty
}
watch(() => store.active.value, () => { tablesDirty.value = false })

// Tool toggles save themselves and tell nobody, so the count follows by asking.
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

// ── Picking connections ──────────────────────────────────────────────────
function togglePick(conn: any) {
  const id = String(conn.id)
  picked.value = picked.value.includes(id) ? picked.value.filter(x => x !== id) : [...picked.value, id]
}

/**
 * "Next" applies the picks. One connection picked: straight to choosing its
 * tables (or tools, or files). Several, or none: the list of what the agent
 * has, where each row opens its own screen.
 */
async function onNext() {
  if (advancing.value) return
  advancing.value = true
  try {
    const ids = [...picked.value]
    if (!(await store.setConnections(ids)) && !store.dsId.value) return
    const only = ids.length === 1 ? store.lines.value.find(l => l.conn && String(l.conn.id) === ids[0]) : null
    await go(only ? only.key : 'home')
  } finally {
    advancing.value = false
  }
}

async function openUploads() {
  if (!(await store.setConnections([...picked.value])) && !store.dsId.value) return
  if (!(await store.ensureAgent())) return
  await go('uploads')
}

async function onConnectionCreated(payload: any) {
  showAddConnection.value = false
  // A sample database installs as a finished agent of its own. With nothing
  // started here, that agent is the result. With work in progress, the work
  // is kept: the sample's connection is picked for the agent being built.
  let connectionId = payload?.id
  if (payload?.isDemo && payload?.id) {
    if (!store.isDirty.value && !picked.value.length) { emit('created', String(payload.id)); return }
    // The sample agent is new to this session: learn its permissions first.
    try { await useAuth().getSession() } catch { /* the calls below still run */ }
    const { data } = await useMyFetch(`/data_sources/${payload.id}/connections`, { method: 'GET' })
    connectionId = ((data.value as any[]) || [])[0]?.id
  }
  if (!connectionId) return
  try { await useAuth().getSession() } catch { /* the list below still loads */ }
  await store.loadOrgConnections()
  const id = String(connectionId)
  // On the pick screen a new connection is one more pick; anywhere else it is added at once.
  if (screen.value === 'add') { if (!picked.value.includes(id)) picked.value = [...picked.value, id] } else await store.setConnections([...linkedIds.value, id])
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
  store.active.value = 'home'
  await Promise.all([store.refreshAll(), store.loadOrgConnections()])
}

// ── Instructions ─────────────────────────────────────────────────────────
function openInstruction(ins: any) {
  store.editing.value = null
  store.selectedInstructionId.value = ins.id
  go('instructions')
}
function newInstruction() {
  store.selectedInstructionId.value = null
  store.editing.value = { id: null, title: '', text: '', references: [] }
  go('instructions')
}
async function openGit() {
  if (!(await store.ensureAgent())) return
  showGit.value = true
}
async function onGitChanged() {
  await Promise.all([store.refreshAgent(), store.refreshInstructions()])
}

// ── The primary action ───────────────────────────────────────────────────
// Create mode: "Create agent" lives on the list of what the agent has.
// Onboarding: the tables step ends on the tables screen itself.
const showPrimary = computed(() => screen.value === 'home' || (props.mode === 'onboarding' && props.section === 'data' && screen.value === 'detail'))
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
    // Saved by the store, so it works whichever screen is open.
    if (!(await store.saveEditing())) return
    if (props.mode === 'onboarding') {
      emit(props.section === 'instructions' ? 'finish' : 'next')
      return
    }
    const id = await store.publish()
    if (!id) { nameInput.value?.focus(); return }
    celebrating.value = true
    setTimeout(() => emit('created', id), 1100)
  } finally {
    advancing.value = false
  }
}

// ── Closing ──────────────────────────────────────────────────────────────
// Picks made but not applied yet are something to lose too.
const dirty = computed(() => store.isDirty.value || (props.mode === 'create' && screen.value === 'add' && picked.value.join() !== linkedIds.value.join()))

function requestClose() {
  if (celebrating.value) return
  // Escape from the full-size diagram steps back to the builder, nothing more.
  if (expanded.value) { tablesRef.value?.exitFullscreen?.(); expanded.value = false; return }
  if (confirmingDiscard.value) { confirmingDiscard.value = false; return }
  // One guard for the X, Cancel, Escape and a click outside: an untouched
  // builder closes at once; anything typed, picked, written or added asks first.
  if (dirty.value) confirmingDiscard.value = true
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

watch(dirty, value => emit('dirty', value), { immediate: true })
watch(expanded, on => emit('expanded', on))

onMounted(async () => {
  if (props.dsId) {
    await store.load(props.dsId)
    // The tables step opens on the tables when there is one thing to choose from.
    const lines = store.lines.value
    store.active.value = props.section === 'data' && lines.length === 1 ? lines[0].key : 'home'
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
.ab-label {
  display: block;
  margin-bottom: 0.375rem;
  font-size: 0.75rem;
  line-height: 1rem;
  font-weight: 500;
  color: rgb(var(--bow-ink-2-rgb));
}
.ab-input {
  width: 100%;
  height: 2.125rem;
  padding: 0 0.625rem;
  border: 1px solid rgb(var(--bow-line-strong-rgb));
  border-radius: 0.375rem;
  background: transparent;
  font-size: 0.8125rem;
  color: rgb(var(--bow-ink-rgb));
  outline: none;
  transition: border-color 120ms ease-out, box-shadow 120ms ease-out;
}
.ab-input::placeholder { color: rgb(var(--bow-ink-muted-rgb)); }
.ab-input:focus { border-color: rgb(var(--bow-accent-500)); box-shadow: 0 0 0 2px rgb(var(--bow-accent-500) / 0.18); }
.ab-input[aria-invalid='true'] { border-color: rgb(220 38 38); }

.ab-box {
  border: 1px solid rgb(var(--bow-line-rgb));
  border-radius: 0.5rem;
  overflow: hidden;
}
.ab-row {
  display: flex;
  align-items: center;
  gap: 0.625rem;
  min-height: 2.5rem;
  padding: 0 0.5rem 0 0.75rem;
}
.ab-row + .ab-row { border-top: 1px solid rgb(var(--bow-line-rgb)); }
.ab-link {
  font-size: 0.75rem;
  font-weight: 500;
  color: rgb(var(--bow-accent-700));
  white-space: nowrap;
}
.ab-link:hover { text-decoration: underline; text-underline-offset: 2px; }
.dark .ab-link { color: rgb(var(--bow-accent-300)); }

.ab-row-enter-active, .ab-row-leave-active { transition: opacity 160ms ease-out; }
.ab-row-enter-from, .ab-row-leave-to { opacity: 0; }

/* Going deeper slides one way, coming back the other. */
.ab-swap-forward-enter-active, .ab-swap-forward-leave-active,
.ab-swap-back-enter-active, .ab-swap-back-leave-active { transition: opacity 140ms ease-out, transform 140ms ease-out; }
.ab-swap-forward-enter-from, .ab-swap-back-leave-to { opacity: 0; transform: translateX(8px); }
.ab-swap-forward-leave-to, .ab-swap-back-enter-from { opacity: 0; transform: translateX(-8px); }
[dir='rtl'] .ab-swap-forward-enter-from, [dir='rtl'] .ab-swap-back-leave-to { transform: translateX(-8px); }
[dir='rtl'] .ab-swap-forward-leave-to, [dir='rtl'] .ab-swap-back-enter-from { transform: translateX(8px); }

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
