<template>
  <!-- A short wizard: name it and pick what it works with, one step for each
       kind of thing picked (tables, tools, files), instructions, then a
       review to share and create from. -->
  <!-- eslint-disable-next-line vuejs-accessibility/no-static-element-interactions -->
  <div class="relative flex h-full min-h-0 w-full flex-col bg-surface text-ink" data-testid="agent-builder" @keydown.meta.enter.prevent="onShortcut" @keydown.ctrl.enter.prevent="onShortcut">
    <!-- What this is, and what this step is for -->
    <header v-show="!expanded" class="shrink-0 flex items-start gap-2.5 px-5 pt-4 pb-3">
      <div class="min-w-0 flex-1">
        <h1 class="text-base font-semibold text-ink" data-testid="agent-builder-heading">{{ mode === 'onboarding' ? $t('agentBuilder.eyebrowOnboarding') : $t('agentBuilder.heading') }}</h1>
        <p class="mt-0.5 text-sm text-ink-2" data-testid="agent-builder-title">{{ subHeader }}</p>
      </div>
      <span v-if="folderName" class="mt-0.5 hidden sm:flex items-center gap-1 text-xs text-ink-muted" data-testid="wizard-folder">
        <UIcon name="i-heroicons-folder" class="size-3.5" />{{ $t('agentChart.creatingIn', { name: folderName }) }}
      </span>
      <span v-if="steps.length > 1" class="mt-0.5 nums text-xs text-ink-muted" data-testid="agent-builder-progress">{{ $t('agentBuilder.progress', { n: stepIndex + 1, total: steps.length }) }}</span>
      <button
        v-if="mode === 'create'"
        type="button"
        class="-me-1.5 -mt-0.5 w-7 h-7 inline-flex items-center justify-center rounded-md text-ink-muted hover:text-ink hover:bg-surface-muted transition-colors"
        :aria-label="$t('agentBuilder.close')"
        data-testid="agent-builder-close"
        @click="requestClose"
      >
        <UIcon name="i-heroicons-x-mark" class="w-4 h-4" />
      </button>
    </header>

    <div class="flex-1 min-h-0 flex flex-col" :class="expanded ? 'p-3' : ''">
      <Transition :name="swapName" mode="out-in">
        <div v-if="!ready || store.loading.value" key="__loading" class="flex-1 min-h-0 flex items-center justify-center">
          <Spinner class="w-5 h-5 text-ink-muted" />
        </div>

        <!-- 1. Name it, and pick what it works with -->
        <div v-else-if="screen === 'pick'" key="pick" class="flex-1 min-h-0 flex flex-col">
          <div class="shrink-0 px-5 pb-3">
            <label for="agent-builder-name" class="mb-1 block text-xs font-medium text-ink-2">{{ $t('agentBuilder.nameLabel') }}</label>
            <UInput
              id="agent-builder-name"
              ref="nameInput"
              v-model="store.name.value"
              dir="auto"
              maxlength="120"
              autocomplete="off"
              :placeholder="$t('agentBuilder.namePlaceholder')"
              :color="store.nameError.value ? 'red' : 'white'"
              :aria-invalid="!!store.nameError.value"
              data-testid="agent-builder-name"
              @input="store.nameError.value = ''"
              @blur="store.saveName()"
              @keydown.enter.prevent="($event.target as HTMLInputElement).blur()"
            />
            <p v-if="store.nameError.value" class="mt-1 text-xs text-red-600 dark:text-red-400" role="alert" data-testid="agent-builder-name-error">{{ store.nameError.value }}</p>
            <p class="mt-3 text-xs font-medium text-ink-2">{{ $t('agentBuilder.connections.title') }}</p>
          </div>
          <AgentBuilderConnections
            :connections="store.orgConnections.value"
            :linked-ids="picked"
            :busy="{}"
            :registry="store.registry.value"
            :can-connect="canCreateConnection"
            :facets-of="facetsOf"
            :uploads-on="pickedUploads"
            @toggle="togglePick"
            @connect-new="showAddConnection = true"
            @upload="pickedUploads = !pickedUploads"
          />
        </div>

        <!-- 2. Tables: the product's own selector, for every picked connection at once -->
        <div v-else-if="screen === 'tables' && store.dsId.value && !discarding" key="tables" class="flex-1 min-h-0 flex flex-col" :class="expanded ? '' : 'px-5'" data-testid="agent-builder-workspace-tables">
          <div v-if="activeIndexing" v-show="!expanded" class="shrink-0 mb-3" data-testid="agent-builder-indexing">
            <p class="mb-2 text-xs text-ink-2">{{ $t('agentBuilder.tables.indexing') }}</p>
            <ConnectionIndexingProgress :indexing="activeIndexing" :show-logs="false" />
          </div>
          <div class="flex-1 min-h-0 flex flex-col">
            <TablesSelector
              ref="tablesRef"
              :key="'tables-' + tablesKey"
              :ds-id="store.dsId.value"
              schema="full"
              fill
              fullscreen-in-place
              :can-update="true"
              :show-refresh="true"
              :show-save="false"
              :show-header="false"
              :show-stats="false"
              :skip-refresh-on-save="true"
              quiet-save
              @selection-change="onSelectionChange"
              @saved="refreshTableCounts"
              @fullscreen-change="expanded = $event"
            />
          </div>
        </div>

        <!-- 3. Tools: on or off, and who may run them -->
        <div v-else-if="screen === 'tools' && store.dsId.value && !discarding" key="tools" class="flex-1 min-h-0 overflow-y-auto px-5" data-testid="agent-builder-workspace-tools">
          <ToolsSelector
            :ds-id="store.dsId.value"
            :connections="toolConns"
            :can-update="true"
            :show-header="false"
            @tools-changed="store.refreshTools()"
            @connections-changed="store.refreshAll()"
          />
        </div>

        <!-- 4. Files -->
        <div v-else-if="screen === 'files' && store.dsId.value && !discarding" key="files" class="flex-1 min-h-0 overflow-y-auto px-5" data-testid="agent-builder-workspace-files">
          <AgentFilesPanel :ds-id="store.dsId.value" :can-update="true" @changed="store.refreshUploads()" @edit-connection="openConnectionDetail" />
        </div>

        <!-- 5. Instructions: write one here, or let AI write them. What AI
             writes is in use straight away; it can be edited or undone. -->
        <div v-else-if="screen === 'instructions'" key="instructions" class="flex-1 min-h-0 flex flex-col" data-testid="agent-builder-instructions-list">
          <div v-if="instructionRows.length" class="shrink-0 flex items-center gap-1.5 overflow-x-auto px-5 pb-2" role="tablist">
            <button
              v-for="row in instructionRows"
              :key="row.ins.id"
              type="button"
              role="tab"
              :aria-selected="!composing && store.selectedInstructionId.value === row.ins.id"
              class="ab-chip max-w-[14rem]"
              :class="!composing && store.selectedInstructionId.value === row.ins.id ? 'ab-chip-on' : ''"
              :data-testid="`agent-builder-instruction-${row.ins.id}`"
              @click="openInstruction(row.ins)"
            >
              <UIcon :name="row.ins.ai_source ? 'i-heroicons-sparkles' : 'i-heroicons-cube'" class="w-3.5 h-3.5 shrink-0" />
              <span class="truncate" dir="auto">{{ instructionLabel(row.ins, $t('agentsPage.untitledInstruction')) }}</span>
            </button>
            <button type="button" class="ab-chip" :class="composing ? 'ab-chip-on' : ''" data-testid="agent-builder-add-instruction" @click="newInstruction">
              <UIcon name="i-heroicons-plus" class="w-3.5 h-3.5 shrink-0" />{{ $t('agentBuilder.instructions.addShort') }}
            </button>
          </div>

          <!-- Writing a new one: a plain page to type on. Continue saves it. -->
          <div v-if="composing" class="flex-1 min-h-0 flex flex-col px-5" data-testid="agent-builder-instructions-empty">
            <label for="agent-builder-first-instruction" class="sr-only">{{ $t('agentBuilder.instructions.add') }}</label>
            <textarea
              id="agent-builder-first-instruction"
              v-model="firstInstruction"
              dir="auto"
              class="ab-textarea flex-1 min-h-0"
              :placeholder="$t('agentBuilder.instructions.inlinePlaceholder')"
              data-testid="agent-builder-first-instruction"
            ></textarea>
          </div>
          <!-- An existing one: read it, edit it, remove it. -->
          <AgentBuilderInstructions v-else :store="store" :agent-name="displayName" detail @empty="newInstruction" />

          <div class="shrink-0 flex flex-wrap items-center gap-1.5 px-5 py-3">
            <span v-if="store.learning.value" class="ab-chip" role="status" data-testid="agent-builder-learning">
              <Spinner class="w-3 h-3" />{{ $t('agentBuilder.instructions.learning') }}
            </span>
            <template v-else>
              <span v-if="generatedIds.length" class="ab-chip" role="status" data-testid="agent-builder-generated">
                <UIcon name="i-heroicons-check-16-solid" class="w-3.5 h-3.5 text-green-600 dark:text-green-400" />{{ $t('agentBuilder.instructions.generated') }}
              </span>
              <button v-if="generatedIds.length" type="button" class="ab-chip" :disabled="undoing" data-testid="agent-builder-undo" @click="undoGenerated">{{ $t('agentBuilder.instructions.undo') }}</button>
              <UTooltip :text="store.linked.value.length ? '' : $t('agentBuilder.instructions.learnNeedsData')" :prevent="!!store.linked.value.length">
                <button type="button" class="ab-chip disabled:opacity-50" :disabled="!store.linked.value.length" data-testid="agent-builder-learn" @click="generate">
                  <UIcon name="i-heroicons-sparkles" class="w-3.5 h-3.5" />{{ generatedIds.length ? $t('agentBuilder.instructions.generateMore') : $t('agentBuilder.instructions.generate') }}
                </button>
              </UTooltip>
            </template>
            <button v-if="!store.agent.value?.git_repository" type="button" class="ab-chip" data-testid="agent-builder-git" @click="openGit">
              <GitBranchIcon class="w-3.5 h-3.5" />{{ $t('onboarding.context.integrateGit') }}
            </button>
            <span v-if="store.learnMessage.value?.kind === 'error'" class="text-xs text-amber-700 dark:text-amber-300" role="alert" data-testid="agent-builder-learn-message">{{ store.learnMessage.value.text }}</span>
          </div>
        </div>

        <!-- 6. Review: what was built, and who gets it -->
        <div v-else-if="screen === 'summary'" key="summary" class="flex-1 min-h-0 overflow-y-auto px-5" data-testid="agent-builder-summary">
          <label for="agent-builder-name" class="mb-1 block text-xs font-medium text-ink-2">{{ $t('agentBuilder.nameLabel') }}</label>
          <UInput
            id="agent-builder-name"
            ref="nameInput"
            v-model="store.name.value"
            dir="auto"
            maxlength="120"
            autocomplete="off"
            :placeholder="$t('agentBuilder.namePlaceholder')"
            :color="store.nameError.value ? 'red' : 'white'"
            :aria-invalid="!!store.nameError.value"
            data-testid="agent-builder-name"
            @input="store.nameError.value = ''"
            @blur="store.saveName()"
            @keydown.enter.prevent="($event.target as HTMLInputElement).blur()"
          />
          <p v-if="store.nameError.value" class="mt-1 text-xs text-red-600 dark:text-red-400" role="alert" data-testid="agent-builder-name-error">{{ store.nameError.value }}</p>

          <!-- One property per row; each opens the step it belongs to. -->
          <dl class="mt-4">
            <div v-for="prop in properties" :key="prop.key" class="flex min-h-[2.125rem] items-center" :data-testid="`agent-builder-line-${prop.key}`">
              <dt class="w-28 shrink-0 text-sm text-ink-muted">{{ prop.label }}</dt>
              <dd class="min-w-0">
                <button type="button" class="ab-chip max-w-full" :class="prop.todo ? 'ab-chip-warn' : ''" :data-testid="`agent-builder-token-${prop.key}`" @click="editFromSummary(prop.key)">
                  <span v-if="prop.conns.length" class="flex shrink-0 items-center gap-1">
                    <DataSourceIcon v-for="conn in prop.conns.slice(0, 3)" :key="conn.id" :type="conn.type" :connector-key="conn.connector_key" class="h-3.5" />
                  </span>
                  <UIcon v-else-if="prop.icon" :name="prop.icon" class="w-3.5 h-3.5 shrink-0" />
                  <span class="truncate nums" :data-testid="`agent-builder-detail-${prop.key}`">{{ prop.text }}</span>
                </button>
              </dd>
            </div>

            <!-- Who can use it: one chip, opening a list to pick from. -->
            <div class="flex min-h-[2.125rem] items-start pt-1" data-testid="agent-builder-invite" @focusout="onShareFocusOut">
              <dt class="w-28 shrink-0 pt-1 text-sm text-ink-muted">{{ $t('agentBuilder.share.access') }}</dt>
              <dd class="min-w-0 flex-1">
                <button type="button" class="ab-chip max-w-full" :class="shareOpen ? 'ab-chip-focus' : ''" :aria-expanded="shareOpen" aria-controls="agent-builder-share-options" data-testid="agent-builder-access" @click="toggleShare">
                  <UIcon :name="shareEveryone ? 'i-heroicons-globe-alt' : invited.length ? 'i-heroicons-user-group' : 'i-heroicons-lock-closed'" class="w-3.5 h-3.5 shrink-0" />
                  <span class="truncate" dir="auto">{{ accessText }}</span>
                </button>
                <div v-if="shareOpen" id="agent-builder-share-options" ref="shareList" class="mt-1.5 mb-2 w-full max-w-xs overflow-hidden rounded-lg border border-line bg-surface-elevated shadow-lg" data-testid="agent-builder-share-options">
                  <input
                    ref="shareInput"
                    v-model="inviteQuery"
                    type="text"
                    autocomplete="off"
                    class="ab-share-input block h-9 w-full border-b border-line bg-transparent px-3 text-sm text-ink outline-none placeholder:text-ink-subtle"
                    :placeholder="sharePlaceholder"
                    :aria-label="sharePlaceholder"
                    data-testid="agent-builder-invite-search"
                    @keydown.esc="onShareEscape"
                  />
                  <ul class="max-h-48 overflow-y-auto py-1">
                    <li v-for="person in inviteMatches" :key="person.key">
                      <button type="button" role="option" :aria-selected="isInvited(person)" class="mx-1 flex h-8 w-[calc(100%-0.5rem)] items-center gap-2 rounded-md px-2 text-start hover:bg-surface-subtle" :data-testid="`agent-builder-person-${person.id}`" @click="toggleInvite(person)">
                        <UIcon :name="person.type === 'me' ? 'i-heroicons-lock-closed' : person.type === 'everyone' ? 'i-heroicons-globe-alt' : person.type === 'group' ? 'i-heroicons-user-group' : 'i-heroicons-user'" class="w-3.5 h-3.5 shrink-0 text-ink-muted" />
                        <span class="min-w-0 flex-1 truncate text-sm text-ink" dir="auto">{{ person.name }}</span>
                        <span class="shrink-0 truncate text-xs text-ink-muted">{{ person.sub }}</span>
                        <UIcon v-if="isInvited(person)" name="i-heroicons-check-16-solid" class="w-3.5 h-3.5 shrink-0 text-ink" />
                      </button>
                    </li>
                    <li v-if="!inviteMatches.length" class="px-3 py-2 text-xs text-ink-muted">{{ $t('accessShare.noMatches') }}</li>
                  </ul>
                </div>
              </dd>
            </div>
          </dl>
        </div>

        <div v-else key="__none" class="flex-1"></div>
      </Transition>
    </div>

    <!-- While an existing instruction is being edited its own Save / Cancel bar is the footer. -->
    <footer v-show="!expanded && !(screen === 'instructions' && store.editing.value?.id)" class="shrink-0 flex items-center gap-2 h-[3.25rem] px-5 border-t border-line">
      <!-- The review's footer says what is missing (and takes you to it). -->
      <p v-if="screen === 'summary' && emptyTableLines.length" class="flex min-w-0 flex-1 items-center gap-1.5 text-xs font-medium text-amber-700 dark:text-amber-300" role="status" data-testid="agent-builder-not-ready">
        <span class="h-1.5 w-1.5 shrink-0 rounded-full bg-amber-500" aria-hidden="true"></span>
        <button type="button" class="truncate hover:underline underline-offset-2" data-testid="agent-builder-choose-tables" @click="editFromSummary('tables')">{{ $t('agentBuilder.status.noTablesYet', emptyTableLines.length) }}</button>
      </p>
      <p v-else class="min-h-4 flex-1 min-w-0 truncate text-xs text-ink-muted" :data-testid="screen === 'summary' ? 'agent-builder-ready' : 'agent-builder-status'">{{ footerText }}</p>
      <!-- Opened from the review: one button, straight back to it. -->
      <UButton v-if="fromSummary" color="blue" size="sm" :loading="advancing" data-testid="agent-builder-return" @click="returnToSummary">{{ $t('agentBuilder.done') }}</UButton>
      <template v-else>
        <UButton v-if="stepIndex > 0" color="white" size="sm" data-testid="agent-builder-prev" @click="goPrev">{{ $t('agentBuilder.back') }}</UButton>
        <UButton color="blue" size="sm" :loading="primaryBusy" :disabled="primaryDisabled" :data-testid="isLast ? 'agent-builder-primary' : 'agent-builder-next'" @click="onNext">
          {{ primaryLabel }}
          <kbd class="hidden sm:inline-flex h-4 items-center rounded-sm bg-white/20 px-1 text-2xs font-medium" aria-hidden="true">{{ shortcutLabel }}</kbd>
        </UButton>
      </template>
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

    <!-- The moment it exists. A person's first agent gets a small celebration
         and a choice of where to go; every later one just opens. -->
    <Transition name="ab-done">
      <div v-if="celebrating" class="absolute inset-0 z-overlay flex flex-col items-center justify-center overflow-hidden bg-surface px-6 pb-16 text-center" data-testid="agent-builder-done-mark" :data-first="firstAgent ? 'true' : 'false'" role="status">
        <div v-if="firstAgent" class="ab-confetti" aria-hidden="true" data-testid="agent-builder-confetti">
          <span v-for="(piece, i) in CONFETTI" :key="i" :style="piece"></span>
        </div>
        <div class="ab-pop relative flex items-center justify-center gap-3">
          <DataSourceIcon v-for="conn in store.linked.value.slice(0, 4)" :key="conn.id" :type="conn.type" :connector-key="conn.connector_key" class="h-6" />
          <span v-if="store.linked.value.length > 4" class="nums text-xs text-ink-muted">+{{ store.linked.value.length - 4 }}</span>
          <UIcon v-if="!store.linked.value.length" name="i-heroicons-cube" class="w-6 h-6 text-ink-muted" />
        </div>
        <h1 class="relative mt-5 max-w-full truncate text-2xl font-semibold tracking-tight text-ink" dir="auto" data-testid="agent-builder-done-name">{{ displayName }}</h1>
        <p class="relative mt-1.5 text-sm text-ink-muted">{{ !firstAgent ? $t('agentBuilder.celebrate.ready') : mode === 'onboarding' ? $t('agentBuilder.celebrate.onboarding') : $t('agentBuilder.celebrate.first') }}</p>
        <div v-if="firstAgent" class="relative mt-6 flex items-center gap-4">
          <UButton color="blue" size="sm" data-testid="agent-builder-ask" @click="leaveCelebration('ask')">{{ $t('agentBuilder.celebrate.ask') }}</UButton>
          <button type="button" class="ab-link" data-testid="agent-builder-open" @click="leaveCelebration('open')">{{ $t('agentBuilder.celebrate.open') }}</button>
        </div>
      </div>
    </Transition>

    <AddConnectionModal v-model="showAddConnection" @created="onConnectionCreated" />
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
import ConnectionDetailModal from '~/components/ConnectionDetailModal.vue'
import GitRepoModalComponent from '~/components/GitRepoModalComponent.vue'
import GitBranchIcon from '~/components/icons/GitBranchIcon.vue'
import AgentBuilderConnections from '~/components/agentBuilder/AgentBuilderConnections.vue'
import AgentBuilderInstructions from '~/components/agentBuilder/AgentBuilderInstructions.vue'
import { useAgentBuilder, instructionLabel, type BuilderMode } from '~/composables/useAgentBuilder'
import { useEnterprise } from '~/ee/composables/useEnterprise'

type Destination = 'ask' | 'open' | 'stay'

const props = withDefaults(defineProps<{
  mode?: BuilderMode
  // Onboarding: the agent already exists.
  dsId?: string
  // Onboarding: which of its two steps this is.
  section?: 'data' | 'instructions'
  folderId?: string | null
  folderName?: string
  // Create mode: connections to start with already ticked (the wizard was
  // opened from a connection that was just added).
  initialConnectionIds?: string[]
}>(), { mode: 'create', dsId: '', section: 'data', folderId: null, folderName: '', initialConnectionIds: () => [] })

const emit = defineEmits<{
  // Create mode: the agent now exists and is published. `then` is where the
  // person chose to go: ask it a question, open it, or stay where they were.
  (e: 'created', id: string, then?: Destination): void
  // Create mode: closed without creating; nothing was left behind.
  (e: 'closed'): void
  // Create mode: there is something to lose (the host should not close without asking).
  (e: 'dirty', dirty: boolean): void
  // The table diagram took the whole surface (Escape should only undo that).
  (e: 'expanded', on: boolean): void
  // Onboarding: this step is done.
  (e: 'next'): void
  // Onboarding: everything is done (sent before the celebration asks where to go).
  (e: 'complete'): void
  (e: 'finish', then?: Destination): void
}>()

const { t } = useI18n()
const { organization } = useOrganization()
const { hasFeature } = useEnterprise()
// Groups come with the custom-roles entitlement; without it the endpoint answers 402.
const groupsAvailable = computed(() => hasFeature('custom_roles'))
const store = useAgentBuilder({ mode: props.mode, folderId: () => props.folderId })

// Confetti for a first agent: a fixed scatter across the top third, in the
// accent and neutral tokens so it follows the theme and the brand.
const CONFETTI = (() => {
  const colours = ['rgb(var(--bow-accent-500))', 'rgb(var(--bow-accent-300))', 'rgb(var(--bow-ink-muted-rgb))', 'rgb(var(--bow-line-rgb))', 'rgb(var(--bow-accent-600))']
  const shapes = [['0.5rem', '0.125rem', '2px'], ['0.25rem', '0.25rem', '9999px'], ['0.125rem', '0.5rem', '2px']]
  const n = 18
  return Array.from({ length: n }, (_, i) => {
    const [width, height, borderRadius] = shapes[i % shapes.length]
    return {
      insetInlineStart: `${6 + (i * 88) / (n - 1) + ((i * 7) % 5) - 2}%`,
      top: `${4 + ((i * 37) % 26)}%`,
      width, height, borderRadius,
      background: colours[(i * 3) % colours.length],
      rotate: `${(i * 47) % 180}deg`,
      animationDelay: `${(i * 113) % 700}ms`,
    }
  })
})()

// A UInput: the element itself is its `input`.
const nameInput = ref<any>(null)
const focusName = () => nameInput.value?.input?.focus?.()
// The first step slides in after loading, so the box does not exist yet when
// the wizard mounts: focus it the first time it appears.
let nameFocused = false
watch(nameInput, (el) => {
  if (!el || nameFocused || props.mode !== 'create' || store.active.value !== 'pick') return
  nameFocused = true
  nextTick(focusName)
})
const tablesRef = ref<any>(null)
const tablesKey = ref(0)
const expanded = ref(false)
// Nothing is shown until the first load has run: a step rendered before it
// would be torn down a moment later, taking anything typed into it along.
const ready = ref(false)
const confirmingDiscard = ref(false)
const discarding = ref(false)
const celebrating = ref(false)
// Whether this is the first agent this person has made.
const firstAgent = ref(false)
const advancing = ref(false)
const swapName = ref('ab-swap-forward')
// The pick step's own selection: nothing is linked until "Next".
const picked = ref<string[]>([])
const pickedUploads = ref(false)

const showAddConnection = ref(false)
const showConnectionDetail = ref(false)
const detailConnection = ref<any>(null)
const showGit = ref(false)

const canCreateConnection = computed(() => useCan('create_connections'))
const linkedIds = computed(() => store.linked.value.map(c => String(c.id)))
// A connection can be several things at once (tables and tools, files and tools).
const facetsOf = (conn: any) => ({ tables: store.hasTables(conn), tools: store.hasTools(conn), files: store.hasFiles(conn) })
const displayName = computed(() => store.name.value.trim() || t('agentBuilder.untitled'))
const ofKind = (kind: string) => store.lines.value.filter(l => l.kind === kind)
const tableConns = computed(() => ofKind('tables').map(l => l.conn))
const toolConns = computed(() => ofKind('tools').map(l => l.conn))
// A connection still being read: its tables are on their way.
const activeIndexing = computed(() => {
  const ids = new Set(tableConns.value.map((c: any) => String(c.id)))
  return store.indexingConnections.value.find((c: any) => ids.has(String(c.id)))?.indexing || null
})

// ── The steps ────────────────────────────────────────────────────────────
// One step per kind of thing, however many connections were picked: tables,
// tools, files. A kind nothing was picked for has no step.
const kinds = computed(() => {
  const out: string[] = []
  if (ofKind('tables').length) out.push('tables')
  if (ofKind('tools').length) out.push('tools')
  if (ofKind('files').length || ofKind('uploads').length) out.push('files')
  return out
})
// Create: pick, the kinds, instructions, review. Onboarding keeps its two
// routes: the data route walks the kinds, the other is the instructions step.
const steps = computed<string[]>(() => {
  if (props.mode === 'onboarding') return props.section === 'data' && kinds.value.length ? kinds.value : ['instructions']
  return ['pick', ...kinds.value, 'instructions', 'summary']
})
const screen = computed(() => store.active.value)
const stepIndex = computed(() => Math.max(0, steps.value.indexOf(screen.value)))
const isLast = computed(() => stepIndex.value === steps.value.length - 1)

// The line under the heading: what this step is for, with the agent's name
// once it has one.
const subHeader = computed(() => {
  const name = store.name.value.trim()
  const key = ({ pick: 'pick', tables: 'tables', tools: 'tools', files: 'files', instructions: 'instructions', summary: 'summary' } as Record<string, string>)[screen.value] || 'pick'
  return name && key !== 'pick' ? t(`agentBuilder.step.${key}Named`, { name }) : t(`agentBuilder.step.${key}`)
})

const sumOf = (kind: string, field: 'count' | 'total') => ofKind(kind).reduce((n, l) => n + (Number(l[field]) || 0), 0)
// Published first, then the user's own drafts, then anything AI left waiting.
const instructionRows = computed(() => [
  ...[...store.liveInstructions.value, ...store.ownDrafts.value].map(ins => ({ ins, suggested: false })),
  ...store.suggestions.value.map(ins => ({ ins, suggested: true })),
])
// Connections that are attached but give the agent nothing to read yet.
const emptyTableLines = computed(() => ofKind('tables').filter(l => l.count === 0 && l.conn))
const instructionsDetail = computed(() => {
  const n = store.liveInstructions.value.length
  return n ? t('agentBuilder.status.instructions', n) : t('agentBuilder.status.noInstructions')
})
// Table picks are local to the selector until saved: what it shows right now.
const tablesNow = ref<{ selected: number; total: number } | null>(null)
const tablesText = computed(() => {
  const known = ofKind('tables').every(l => l.count !== null)
  if (screen.value === 'tables' && tablesNow.value) return t('agentBuilder.detail.tables', { n: tablesNow.value.selected, total: tablesNow.value.total })
  return known ? t('agentBuilder.detail.tables', { n: sumOf('tables', 'count'), total: sumOf('tables', 'total') }) : ''
})
const toolsText = computed(() => t('agentBuilder.detail.tools', { n: sumOf('tools', 'count'), total: sumOf('tools', 'total') }))
const filesText = computed(() => {
  const parts: string[] = []
  if (ofKind('files').length) parts.push(ofKind('files').map(l => l.conn.name).join(', '))
  const uploads = store.uploads.value.length
  if (uploads) parts.push(t('agentBuilder.status.uploads', uploads))
  return parts.join(' · ') || t('agentBuilder.status.noFiles')
})
// The review: one row per thing the agent has, each leading back to its step.
const properties = computed(() => {
  const rows: { key: string; label: string; text: string; conns: any[]; icon?: string; todo?: boolean }[] = []
  if (kinds.value.includes('tables')) {
    const todo = emptyTableLines.value.length > 0
    rows.push({ key: 'tables', label: t('agentBuilder.prop.tables'), text: todo ? t('agentBuilder.action.tables') : tablesText.value, conns: todo ? emptyTableLines.value.map(l => l.conn) : tableConns.value, todo })
  }
  if (kinds.value.includes('tools')) rows.push({ key: 'tools', label: t('agentBuilder.prop.tools'), text: toolsText.value, conns: toolConns.value })
  if (kinds.value.includes('files')) rows.push({ key: 'files', label: t('agentBuilder.prop.files'), text: filesText.value, conns: ofKind('files').map(l => l.conn), icon: 'i-heroicons-paper-clip' })
  rows.push({ key: 'instructions', label: t('agentBuilder.instructions.title'), text: instructionsDetail.value, conns: [], icon: 'i-heroicons-cube' })
  return rows
})
const footerText = computed(() => {
  if (screen.value === 'pick') return t('agentBuilder.selected', picked.value.length + (pickedUploads.value ? 1 : 0))
  if (screen.value === 'tables') return tablesText.value
  if (screen.value === 'tools') return toolsText.value
  if (screen.value === 'instructions') return store.learning.value ? t('agentBuilder.sub.learning') : instructionsDetail.value
  return ''
})

// ── Moving between steps ─────────────────────────────────────────────────
const refreshTableCounts = () => Promise.all(tableConns.value.map((c: any) => store.refreshTableCount(String(c.id))))
/** Save whatever the tables step holds unsaved. False = stay put. */
async function saveTables(): Promise<boolean> {
  if (screen.value !== 'tables' || !tablesRef.value?.save) return true
  const ok = await tablesRef.value.save()
  if (ok === false) return false
  await refreshTableCounts()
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
  // Leaving a step keeps what was done on it.
  if (!(await saveTables())) return
  if (store.active.value === 'instructions' && !(await store.saveEditing())) return
  if (key === 'pick') { picked.value = [...linkedIds.value]; pickedUploads.value = store.wantUploads.value || store.uploads.value.length > 0 }
  swapName.value = steps.value.indexOf(key) >= steps.value.indexOf(store.active.value) ? 'ab-swap-forward' : 'ab-swap-back'
  expanded.value = false
  tablesNow.value = null
  store.active.value = key
}

const goPrev = () => go(steps.value[Math.max(0, stepIndex.value - 1)])

// A step opened from the summary's "Edit" is a visit, not the walkthrough:
// it ends with Done, which saves and goes straight back to the summary.
const fromSummary = ref(false)
function editFromSummary(key: string) {
  fromSummary.value = true
  go(key)
}
async function returnToSummary() {
  advancing.value = true
  try { await go('summary') } finally { advancing.value = false }
}

// Table picks are local to the selector until saved; `dirty` says some are pending.
const tablesDirty = ref(false)
// A new agent starts with every table ticked when there are few enough to
// read through, so Continue is enough; a large catalog starts empty and is
// searched. Done once: after that the selection is the person's own.
const SELECT_ALL_UP_TO = 200
let preselected = false
function onSelectionChange(counts: { selected: number; total: number; dirty?: boolean }) {
  tablesNow.value = { selected: counts.selected, total: counts.total }
  tablesDirty.value = !!counts.dirty
  if (preselected || props.mode !== 'create' || fromSummary.value) return
  if (!counts.total || activeIndexing.value) return
  preselected = true
  if (counts.selected === 0 && counts.total <= SELECT_ALL_UP_TO) tablesRef.value?.selectAll?.()
}
watch(() => store.active.value, (now, before) => {
  tablesDirty.value = false
  // Tool toggles save themselves: re-read the counts when the tools step is left.
  if (before === 'tools' && store.dsId.value) store.refreshTools()
  if (now === 'summary') { fromSummary.value = false; shareOpen.value = false; loadPeople() }
  if (now === 'instructions') enterInstructions()
})

// A connection that is still being read: poll until its catalog is there.
// When one finishes, the selector on screen is remounted to load the new
// catalog, and its pending picks are saved first.
let indexingTimer: ReturnType<typeof setInterval> | null = null
const indexingIds = computed(() => store.indexingConnections.value.map((c: any) => String(c.id)).sort().join(','))
watch(indexingIds, async (now, before) => {
  if (indexingTimer) { clearInterval(indexingTimer); indexingTimer = null }
  if (now) indexingTimer = setInterval(() => store.refreshAgent(), 2000)
  const still = new Set(now ? now.split(',') : [])
  const finished = (before ? before.split(',') : []).filter(id => !still.has(id))
  if (!finished.length) return
  if (screen.value === 'tables') {
    if (tablesDirty.value && !(await saveTables())) return
    tablesKey.value++
  }
  for (const id of finished) await store.refreshTableCount(id)
})

// ── Picking ──────────────────────────────────────────────────────────────
function togglePick(conn: any) {
  const id = String(conn.id)
  picked.value = picked.value.includes(id) ? picked.value.filter(x => x !== id) : [...picked.value, id]
}

/** Apply the picks: link what was ticked, unlink what was unticked. */
async function applyPicks(): Promise<boolean> {
  store.wantUploads.value = pickedUploads.value
  const ok = await store.setConnections([...picked.value])
  if (!ok && !store.dsId.value) return false
  // Uploads need an agent to attach to, even with no connection picked.
  if (pickedUploads.value && !(await store.ensureAgent())) return false
  return true
}

async function onConnectionCreated(payload: any) {
  showAddConnection.value = false
  // A sample database installs as a finished agent of its own. With nothing
  // started here, that agent is the result. With work in progress, the work
  // is kept: the sample's connection is picked for the agent being built.
  let connectionId = payload?.id
  if (payload?.isDemo && payload?.id) {
    if (!dirty.value) { emit('created', String(payload.id)); return }
    // The sample agent is new to this session: learn its permissions first.
    try { await useAuth().getSession() } catch { /* the calls below still run */ }
    const { data } = await useMyFetch(`/data_sources/${payload.id}/connections`, { method: 'GET' })
    connectionId = ((data.value as any[]) || [])[0]?.id
  }
  if (!connectionId) return
  try { await useAuth().getSession() } catch { /* the list below still loads */ }
  await store.loadOrgConnections()
  const id = String(connectionId)
  if (!picked.value.includes(id)) picked.value = [...picked.value, id]
}

function openConnectionDetail(conn: any) {
  detailConnection.value = conn
  showConnectionDetail.value = true
}

// ── Instructions ─────────────────────────────────────────────────────────
// Writing a new instruction: the page to type on. Shown when there is none
// yet, or after "Add".
const composing = computed(() => !instructionRows.value.length || (!!store.editing.value && !store.editing.value.id) || !store.selectedInstructionId.value)
// On arriving: show the first instruction there is, or the empty page.
function enterInstructions() {
  if (store.editing.value) return
  const known = instructionRows.value.some(r => r.ins.id === store.selectedInstructionId.value)
  if (!known) store.selectedInstructionId.value = instructionRows.value[0]?.ins.id || null
}
async function openInstruction(ins: any) {
  // Anything being typed is kept before another one is shown.
  if (store.editing.value && !(await store.saveEditing())) return
  store.editing.value = null
  store.selectedInstructionId.value = ins.id
}
async function newInstruction() {
  if (store.editing.value?.id && !(await store.saveEditing())) return
  store.selectedInstructionId.value = null
  if (!store.editing.value || store.editing.value.id) store.editing.value = { id: null, title: '', text: '', references: [] }
}
// The page being typed on is the store's "instruction being written", so it
// is guarded on close and saved like any other.
const firstInstruction = computed({
  get: () => (store.editing.value && !store.editing.value.id ? store.editing.value.text : ''),
  set: (text: string) => {
    if (store.editing.value && !store.editing.value.id) store.editing.value.text = text
    else if (text) store.editing.value = { id: null, title: '', text, references: [] }
  },
})
// What AI wrote this session. It is in use straight away; "Undo" takes it back.
const generatedIds = ref<string[]>([])
const undoing = ref(false)
async function generate() {
  // What was being typed is kept as its own instruction first.
  if (store.editing.value && !(await store.saveEditing())) return
  const ids = await store.learnAndApply()
  if (ids.length) generatedIds.value = [...generatedIds.value, ...ids]
}
async function undoGenerated() {
  undoing.value = true
  try {
    await store.removeInstructions(generatedIds.value)
    generatedIds.value = []
    enterInstructions()
  } finally {
    undoing.value = false
  }
}

async function openGit() {
  if (!(await store.ensureAgent())) return
  showGit.value = true
}
async function onGitChanged() {
  await Promise.all([store.refreshAgent(), store.refreshInstructions()])
}

// ── Sharing (the summary step) ───────────────────────────────────────────
type Person = { key: string; type: 'user' | 'group' | 'everyone' | 'me'; id: string; name: string; sub: string }
const onlyMe = computed<Person>(() => ({ key: 'me', type: 'me', id: 'only-me', name: t('agentBuilder.share.onlyMe'), sub: '' }))
const everyone = computed<Person>(() => ({ key: 'everyone', type: 'everyone', id: 'everyone', name: t('agentAccess.everyone'), sub: '' }))
const shareEveryone = ref(false)
const people = ref<Person[]>([])
const invited = ref<Person[]>([])
const inviteQuery = ref('')
const shareOpen = ref(false)
const shareInput = ref<HTMLInputElement | null>(null)
const shareList = ref<HTMLElement | null>(null)
let peopleLoaded = false

async function loadPeople() {
  if (peopleLoaded) return
  peopleLoaded = true
  const me = String((useAuth().data.value as any)?.id || '')
  const [users, groups] = await Promise.all([
    useMyFetch('/organization/members', { method: 'GET' }),
    groupsAvailable.value && organization.value?.id ? useMyFetch(`/organizations/${organization.value.id}/groups`, { method: 'GET' }) : Promise.resolve(null),
  ])
  const list: Person[] = []
  for (const g of ((groups?.data.value as any[]) || [])) {
    list.push({ key: `group:${g.id}`, type: 'group', id: String(g.id), name: g.name, sub: '' })
  }
  for (const u of ((users.data.value as any[]) || [])) {
    if (String(u.id) === me) continue
    list.push({ key: `user:${u.id}`, type: 'user', id: String(u.id), name: u.display_name || u.name || u.email || String(u.id), sub: u.email || '' })
  }
  people.value = list
}
const sharePlaceholder = computed(() => (groupsAvailable.value ? t('agentBuilder.share.search') : t('agentBuilder.share.searchPeople')))
const isInvited = (person: Person) => {
  if (person.type === 'me') return !shareEveryone.value && !invited.value.length
  if (person.type === 'everyone') return shareEveryone.value
  return invited.value.some(p => p.key === person.key)
}
function toggleInvite(person: Person) {
  if (person.type === 'me') { shareEveryone.value = false; invited.value = [] }
  else if (person.type === 'everyone') shareEveryone.value = !shareEveryone.value
  else invited.value = isInvited(person) ? invited.value.filter(p => p.key !== person.key) : [...invited.value, person]
  inviteQuery.value = ''
  shareInput.value?.focus()
}
// "Only me" and "Everyone" first, then groups, then people: what matches.
const inviteMatches = computed(() => {
  const q = inviteQuery.value.trim().toLowerCase()
  const all = [onlyMe.value, everyone.value, ...people.value]
  return all.filter(p => !q || p.name.toLowerCase().includes(q) || p.sub.toLowerCase().includes(q)).slice(0, q ? 10 : 8)
})
// The chip says who gets it, in a few words.
const accessText = computed(() => {
  const names = invited.value.map(p => p.name)
  const shown = names.slice(0, 2).join(', ') + (names.length > 2 ? ` +${names.length - 2}` : '')
  if (shareEveryone.value) return shown ? `${everyone.value.name}, ${shown}` : everyone.value.name
  return shown || onlyMe.value.name
})
async function toggleShare() {
  shareOpen.value = !shareOpen.value
  if (!shareOpen.value) return
  await nextTick()
  shareInput.value?.focus()
  shareList.value?.scrollIntoView?.({ block: 'nearest' })
}
// The list closes when focus leaves the chip and its options.
function onShareFocusOut(e: FocusEvent) {
  const next = e.relatedTarget as Node | null
  if (!next || !(e.currentTarget as HTMLElement).contains(next)) shareOpen.value = false
}
// Escape closes the list. With the list already closed it is left alone, so
// it reaches the wizard like anywhere else.
function onShareEscape(e: KeyboardEvent) {
  if (!shareOpen.value) return
  e.stopPropagation()
  e.preventDefault()
  shareOpen.value = false
}

// ── The one forward button ───────────────────────────────────────────────
const primaryBusy = computed(() => store.publishing.value || advancing.value || (screen.value === 'pick' && store.creating.value))
const primaryDisabled = computed(() => primaryBusy.value || celebrating.value || (props.mode === 'create' && isLast.value && !store.name.value.trim()))
const primaryLabel = computed(() => {
  if (props.mode === 'onboarding') return isLast.value ? (props.section === 'instructions' ? t('onboarding.context.save') : t('onboarding.schema.save')) : t('agentBuilder.next')
  return isLast.value ? t('agentBuilder.create') : t('agentBuilder.next')
})
// Cmd/Ctrl + Enter presses the forward button, wherever the focus is.
const shortcutLabel = computed(() => (typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform || '') ? '⌘↵' : 'Ctrl ↵'))
function onShortcut() {
  if (celebrating.value || confirmingDiscard.value || expanded.value) return
  if (fromSummary.value) returnToSummary()
  else if (!(screen.value === 'instructions' && store.editing.value?.id)) onNext()
}

async function onNext() {
  if (primaryDisabled.value) return
  advancing.value = true
  try {
    if (!(await saveTables())) return
    if (screen.value === 'pick') {
      if (!(await applyPicks())) return
    } else if (!(await store.saveName())) return
    if (!isLast.value) { await go(steps.value[stepIndex.value + 1]); return }
    // The last step: finish.
    if (!(await store.saveEditing())) return
    if (props.mode === 'onboarding') {
      if (props.section !== 'instructions') { emit('next'); return }
      firstAgent.value = !!store.dsId.value && await store.isFirstAgent(store.dsId.value)
      if (!firstAgent.value) { emit('finish'); return }
      emit('complete')
      celebrating.value = true
      return
    }
    const id = await store.publish({
      isPublic: shareEveryone.value,
      invitees: invited.value.map(p => ({ principal_type: p.type, principal_id: p.id })),
    })
    if (!id) { focusName(); return }
    firstAgent.value = await store.isFirstAgent(id)
    celebrating.value = true
    // A first agent waits for a choice; any later one just opens.
    if (!firstAgent.value) setTimeout(() => emit('created', id), 1100)
  } finally {
    advancing.value = false
  }
}

// ── Closing ──────────────────────────────────────────────────────────────
// Picks made but not applied yet are something to lose too.
const dirty = computed(() => celebrating.value || store.isDirty.value || (props.mode === 'create' && screen.value === 'pick' && (picked.value.join() !== linkedIds.value.join() || pickedUploads.value)))

function leaveCelebration(then: Destination) {
  if (props.mode === 'onboarding') emit('finish', then)
  else if (store.dsId.value) emit('created', store.dsId.value, then)
}

function requestClose() {
  // The agent exists by now. Closing a first agent's celebration leaves the
  // person where they were; a later agent is already on its way to opening.
  if (celebrating.value) { if (firstAgent.value) leaveCelebration('stay'); return }
  if (shareOpen.value) { shareOpen.value = false; return }
  // Escape from the full-size diagram steps back to the wizard, nothing more.
  if (expanded.value) { tablesRef.value?.exitFullscreen?.(); expanded.value = false; return }
  if (confirmingDiscard.value) { confirmingDiscard.value = false; return }
  // One guard for the X, Escape and a click outside: an untouched wizard
  // closes at once; anything typed, picked, written or added asks first.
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
  try { await begin() } finally { ready.value = true }
})
async function begin() {
  if (props.dsId) {
    await store.load(props.dsId)
    store.active.value = steps.value[0]
    if (store.active.value === 'instructions') enterInstructions()
  } else {
    // start() resets to the pick step itself. Nothing is set after it: a Next
    // pressed while the connection list was still loading must not be undone.
    // Ticked before the list loads, for the same reason: the tick is what the
    // person came with, and the pick step only shows it once the row exists.
    if (props.initialConnectionIds.length) picked.value = props.initialConnectionIds.map(String)
    await store.start()
  }
}

onBeforeUnmount(() => {
  if (indexingTimer) clearInterval(indexingTimer)
})

defineExpose({ requestClose, saveTables, store })
</script>

<style scoped>
.ab-textarea {
  display: block;
  width: 100%;
  resize: none;
  padding: 0;
  border: 0;
  background: transparent;
  box-shadow: none;
  font-size: 0.875rem;
  line-height: 1.5rem;
  color: rgb(var(--bow-ink-rgb));
  outline: none;
}
.ab-textarea::placeholder { color: rgb(var(--bow-ink-muted-rgb)); }

/* The chip field's input must not grow a border or a ring of its own. */
.ab-share-input { border-top: 0; border-inline: 0; box-shadow: none; }

/* A small bordered chip: a property's value, a tab, a quiet action. */
.ab-chip {
  display: inline-flex;
  align-items: center;
  gap: 0.375rem;
  height: 1.5rem;
  padding: 0 0.5rem;
  border: 1px solid rgb(var(--bow-line-strong-rgb));
  border-radius: 0.375rem;
  background: rgb(var(--bow-bg-rgb));
  font-size: 0.75rem;
  font-weight: 500;
  color: rgb(var(--bow-ink-2-rgb));
  white-space: nowrap;
  transition: background-color 120ms, border-color 120ms, color 120ms;
}
button.ab-chip:hover { background: rgb(var(--bow-bg-subtle-rgb)); color: rgb(var(--bow-ink-rgb)); }
.ab-chip-on { background: rgb(var(--bow-bg-muted-rgb)); color: rgb(var(--bow-ink-rgb)); }
.ab-chip-focus { border-color: rgb(var(--bow-accent-500)); box-shadow: 0 0 0 2px rgb(var(--bow-accent-500) / 0.2); }
.ab-chip-warn { border-color: rgb(245 158 11 / 0.5); background: rgb(245 158 11 / 0.08); color: rgb(180 83 9); }
.dark .ab-chip-warn { color: rgb(252 211 77); }

/* Rows are separated by space, not by boxes. */
.ab-row {
  display: flex;
  align-items: center;
  gap: 0.75rem;
  min-height: 2.375rem;
}
.ab-link {
  font-size: 0.8125rem;
  font-weight: 500;
  color: rgb(var(--bow-accent-700));
  white-space: nowrap;
}
.ab-link:hover { text-decoration: underline; text-underline-offset: 2px; }
.dark .ab-link { color: rgb(var(--bow-accent-300)); }

/* Forward slides one way, back the other. */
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
.ab-pop { animation: ab-pop 460ms cubic-bezier(0.16, 1, 0.3, 1) both; }
@keyframes ab-pop {
  from { transform: scale(0.6); opacity: 0; }
  to { transform: scale(1); opacity: 1; }
}
/* A few small pieces in the product's own colours, falling in once. */
.ab-confetti { position: absolute; inset: 0; pointer-events: none; }
.ab-confetti > span {
  position: absolute;
  animation: ab-fall 1800ms cubic-bezier(0.2, 0.7, 0.3, 1) both;
}
@keyframes ab-fall {
  from { translate: 0 -9rem; opacity: 0; }
  30% { opacity: 1; }
  to { translate: 0 0; opacity: 0.9; }
}
@media (prefers-reduced-motion: reduce) {
  .ab-confetti { display: none; }
  .ab-pop { animation: none; }
}
</style>
