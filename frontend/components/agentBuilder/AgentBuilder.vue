<template>
  <!-- A wizard in one column: pick what the agent works with, then one step
       per thing picked, then instructions, then a summary to create from. -->
  <div class="relative flex h-full min-h-0 w-full flex-col bg-surface text-ink" data-testid="agent-builder">
    <!-- Where you are -->
    <header v-show="!expanded" class="shrink-0">
      <div class="flex items-center h-12 px-6">
        <span class="flex-1 text-xs font-medium text-ink-muted">{{ mode === 'onboarding' ? $t('agentBuilder.eyebrowOnboarding') : $t('agentBuilder.eyebrow') }}</span>
        <span v-if="folderName" class="me-3 hidden sm:flex items-center gap-1 text-xs text-ink-muted" data-testid="wizard-folder">
          <UIcon name="i-heroicons-folder" class="size-3.5" />{{ $t('agentChart.creatingIn', { name: folderName }) }}
        </span>
        <span v-if="steps.length > 1" class="nums text-xs text-ink-muted" data-testid="agent-builder-progress">{{ $t('agentBuilder.progress', { n: stepIndex + 1, total: steps.length }) }}</span>
        <button
          v-if="mode === 'create'"
          type="button"
          class="ms-2 -me-1.5 w-7 h-7 inline-flex items-center justify-center rounded-md text-ink-muted hover:text-ink hover:bg-surface-muted transition-colors"
          :aria-label="$t('agentBuilder.close')"
          data-testid="agent-builder-close"
          @click="requestClose"
        >
          <UIcon name="i-heroicons-x-mark" class="w-4 h-4" />
        </button>
      </div>
      <div v-if="steps.length > 1" class="flex gap-1 px-6" aria-hidden="true">
        <span v-for="(_, i) in steps" :key="i" class="h-0.5 flex-1 rounded-full transition-colors duration-200" :class="i <= stepIndex ? 'bg-ink' : 'bg-line'"></span>
      </div>
    </header>

    <div class="flex-1 min-h-0 flex flex-col" :class="expanded ? 'p-3' : ''">
      <Transition :name="swapName" mode="out-in">
        <div v-if="!ready || store.loading.value" key="__loading" class="flex-1 min-h-0 flex items-center justify-center">
          <Spinner class="w-5 h-5 text-ink-muted" />
        </div>

        <!-- 1. Pick: several at once -->
        <div v-else-if="screen === 'pick'" key="pick" class="flex-1 min-h-0 flex flex-col px-6 pt-5">
          <label for="agent-builder-name" class="mb-1.5 block text-xs font-medium text-ink-2">{{ $t('agentBuilder.name') }}</label>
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
          <p class="mt-4 mb-0.5 text-xs font-medium text-ink-2">{{ $t('agentBuilder.ask.pick') }}</p>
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

        <!-- One connection's tables, tools or files: the product's own selectors -->
        <div v-else-if="screen === 'line' && activeLine && store.dsId.value && !discarding" :key="activeLine.key" class="flex-1 min-h-0 flex flex-col" :class="expanded ? '' : 'px-6 pt-5'" :data-testid="`agent-builder-workspace-${activeLine.kind}`">
          <div v-show="!expanded" class="shrink-0 mb-3">
            <h1 class="flex items-center gap-2 text-base font-semibold text-ink" data-testid="agent-builder-title">
              <DataSourceIcon v-if="activeLine.conn" :type="activeLine.conn.type" :connector-key="activeLine.conn.connector_key" class="h-4 shrink-0" />
              <span class="truncate" dir="auto">{{ activeLine.conn ? activeLine.conn.name : $t('agentBuilder.uploads.title') }}</span>
            </h1>
            <p class="mt-0.5 text-sm text-ink-muted">{{ askText(activeLine) }}</p>
          </div>
          <template v-if="activeLine.kind === 'tables'">
            <div v-if="activeIndexing" class="shrink-0 mb-3" data-testid="agent-builder-indexing">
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
              @tools-changed="store.refreshTools()"
              @connections-changed="store.refreshAll()"
            />
          </div>
          <div v-else class="flex-1 min-h-0 overflow-y-auto -mx-1 px-1">
            <AgentFilesPanel :ds-id="store.dsId.value" :can-update="true" @changed="store.refreshUploads()" @edit-connection="openConnectionDetail" />
          </div>
        </div>

        <!-- Instructions -->
        <div v-else-if="screen === 'instructions'" key="instructions" class="flex-1 min-h-0 overflow-y-auto px-6 pt-5" data-testid="agent-builder-instructions-list">
          <h1 class="text-base font-semibold text-ink" data-testid="agent-builder-title">{{ $t('agentBuilder.ask.instructions') }}</h1>
          <p class="mt-0.5 mb-3 text-sm text-ink-muted">{{ $t('agentBuilder.ask.instructionsHint') }}</p>
          <div
            v-if="store.learnMessage.value"
            class="mb-2 flex items-start gap-2 text-xs"
            :class="store.learnMessage.value.kind === 'error' ? 'text-amber-700 dark:text-amber-300' : 'text-ink-2'"
            role="status"
            data-testid="agent-builder-learn-message"
          >
            <span class="flex-1">{{ store.learnMessage.value.text }}</span>
            <button type="button" class="shrink-0 text-ink-muted hover:text-ink" :aria-label="$t('agentBuilder.close')" @click="store.learnMessage.value = null">
              <UIcon name="i-heroicons-x-mark" class="w-3.5 h-3.5" />
            </button>
          </div>
          <ul>
            <li v-for="row in instructionRows" :key="row.ins.id">
              <button type="button" class="ab-row w-full text-start" :data-testid="row.suggested ? `agent-builder-suggestion-${row.ins.id}` : `agent-builder-instruction-${row.ins.id}`" @click="openInstruction(row.ins)">
                <UIcon :name="row.suggested ? 'i-heroicons-sparkles' : 'i-heroicons-cube'" class="w-4 h-4 shrink-0 text-ink-muted" />
                <span class="flex-1 min-w-0 truncate text-sm font-medium text-ink" dir="auto">{{ instructionLabel(row.ins, $t('agentsPage.untitledInstruction')) }}</span>
                <span class="shrink-0 nums text-xs" :class="row.suggested ? 'font-medium text-blue-700 dark:text-blue-300' : 'text-ink-muted'">
                  {{ row.suggested ? $t('agentBuilder.action.review') : $t('agentsPage.tokenCount', { count: formatTokens(estimateTokens(row.ins.text)) }) }}
                </span>
                <UIcon name="i-heroicons-chevron-right" class="w-3.5 h-3.5 shrink-0 text-ink-muted rtl:rotate-180" />
              </button>
            </li>
            <li v-if="store.learning.value" class="ab-row" data-testid="agent-builder-learning">
              <UIcon name="i-heroicons-sparkles" class="w-4 h-4 shrink-0 text-ink-muted" />
              <span class="bow-shimmer block h-2.5 w-28 rounded"></span>
              <span class="text-xs text-ink-muted">{{ $t('agentBuilder.sub.learning') }}</span>
            </li>
          </ul>
          <!-- Nothing yet: type the first rule right here. Next (or Back) saves it. -->
          <div v-if="!instructionRows.length && !store.learning.value" data-testid="agent-builder-instructions-empty">
            <label for="agent-builder-first-instruction" class="sr-only">{{ $t('agentBuilder.instructions.add') }}</label>
            <textarea
              id="agent-builder-first-instruction"
              v-model="firstInstruction"
              dir="auto"
              rows="6"
              class="ab-textarea"
              :placeholder="$t('agentBuilder.instructions.inlinePlaceholder')"
              data-testid="agent-builder-first-instruction"
            ></textarea>
            <div class="mt-1 flex items-center justify-between text-xs text-ink-muted">
              <span>{{ store.linked.value.length ? $t('agentBuilder.instructions.inlineHint') : $t('agentBuilder.instructions.emptyBodyNoData') }}</span>
              <span v-if="firstInstruction.trim()" class="nums" data-testid="agent-builder-token-count">{{ $t('agentsPage.tokenCount', { count: formatTokens(estimateTokens(firstInstruction)) }) }}</span>
            </div>
          </div>
          <div class="mt-3 flex flex-wrap items-center gap-x-5 gap-y-1">
            <button type="button" class="ab-link" data-testid="agent-builder-add-instruction" @click="newInstruction">{{ instructionRows.length ? $t('agentBuilder.instructions.add') : $t('agentBuilder.instructions.fullEditor') }}</button>
            <UTooltip :text="store.linked.value.length ? '' : $t('agentBuilder.instructions.learnNeedsData')" :prevent="!!store.linked.value.length">
              <button
                type="button"
                class="ab-link inline-flex items-center gap-1.5 disabled:opacity-50 disabled:no-underline"
                :disabled="!store.linked.value.length || store.learning.value"
                data-testid="agent-builder-learn"
                @click="store.learn()"
              >
                <Spinner v-if="store.learning.value" class="w-3 h-3" />
                <UIcon v-else name="i-heroicons-sparkles" class="w-3.5 h-3.5" />
                {{ store.learning.value ? $t('agentBuilder.instructions.learning') : $t('agentBuilder.instructions.learn') }}
              </button>
            </UTooltip>
            <button v-if="!store.agent.value?.git_repository" type="button" class="ab-link inline-flex items-center gap-1.5" data-testid="agent-builder-git" @click="openGit">
              <GitBranchIcon class="w-3.5 h-3.5" />{{ $t('onboarding.context.integrateGit') }}
            </button>
          </div>
        </div>

        <!-- One instruction, opened from the list -->
        <div v-else-if="screen === 'instruction'" key="instruction" class="flex-1 min-h-0 flex flex-col">
          <div class="shrink-0 flex items-center gap-1 px-4 pt-3">
            <button type="button" class="w-7 h-7 inline-flex items-center justify-center rounded-md text-ink-2 hover:bg-surface-muted transition-colors" :aria-label="$t('agentBuilder.back')" data-testid="agent-builder-back" @click="go('instructions')">
              <UIcon name="i-heroicons-chevron-left" class="w-4 h-4 rtl:rotate-180" />
            </button>
            <span class="text-xs text-ink-muted">{{ $t('agentBuilder.instructions.title') }}</span>
          </div>
          <AgentBuilderInstructions :store="store" :agent-name="displayName" detail @empty="go('instructions')" />
        </div>

        <!-- Summary: what was built, and who gets it -->
        <div v-else-if="screen === 'summary'" key="summary" class="flex-1 min-h-0 overflow-y-auto px-6 pt-5" data-testid="agent-builder-summary">
          <label for="agent-builder-name" class="mb-1.5 block text-xs font-medium text-ink-2">{{ $t('agentBuilder.name') }}</label>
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

          <!-- What it is made of: one grid, so every row lines up. -->
          <div class="mt-5 grid grid-cols-[1.25rem_minmax(0,1fr)_auto_auto] items-center gap-x-3">
            <h2 v-if="store.lines.value.length" class="col-span-full mb-0.5 text-xs font-medium text-ink-muted">{{ $t('agentBuilder.section.worksWith') }}</h2>
            <div v-for="line in store.lines.value" :key="line.key" class="contents" :data-testid="`agent-builder-line-${line.kind}`">
              <span class="ab-cell">
                <DataSourceIcon v-if="line.conn" :type="line.conn.type" :connector-key="line.conn.connector_key" class="h-4" />
                <UIcon v-else name="i-heroicons-arrow-up-tray" class="w-4 h-4 text-ink-muted" />
              </span>
              <span class="ab-cell min-w-0"><span class="truncate text-sm font-medium text-ink" dir="auto">{{ line.conn ? line.conn.name : $t('agentBuilder.uploads.title') }}</span></span>
              <span class="ab-cell justify-end gap-1.5 nums text-xs" :class="line.todo ? 'font-medium text-amber-700 dark:text-amber-300' : 'text-ink-muted'" :data-testid="`agent-builder-detail-${line.key}`">
                <span v-if="line.todo" class="h-1.5 w-1.5 shrink-0 rounded-full bg-amber-500" aria-hidden="true"></span>{{ detailText(line) }}
              </span>
              <span class="ab-cell justify-end">
                <button type="button" class="ab-link" :data-testid="`agent-builder-token-${line.key}`" @click="editFromSummary(line.key)">{{ line.todo ? $t('agentBuilder.action.tables') : $t('agentBuilder.action.edit') }}</button>
              </span>
            </div>
            <h2 class="col-span-full mb-0.5 text-xs font-medium text-ink-muted" :class="store.lines.value.length ? 'mt-4' : ''">{{ $t('agentBuilder.section.knows') }}</h2>
            <div class="contents" data-testid="agent-builder-line-instructions">
              <span class="ab-cell"><UIcon name="i-heroicons-cube" class="w-4 h-4 text-ink-muted" /></span>
              <span class="ab-cell min-w-0"><span class="truncate text-sm font-medium text-ink">{{ $t('agentBuilder.instructions.title') }}</span></span>
              <span class="ab-cell justify-end nums text-xs text-ink-muted" data-testid="agent-builder-detail-instructions">{{ instructionsDetail }}</span>
              <span class="ab-cell justify-end">
                <button type="button" class="ab-link" data-testid="agent-builder-token-instructions" @click="editFromSummary('instructions')">{{ $t('agentBuilder.action.edit') }}</button>
              </span>
            </div>
          </div>

          <!-- Who can use it: one field. People, groups (where the plan has
               them) and "everyone" are all picked from the same list. -->
          <h2 class="mt-5 mb-1.5 text-xs font-medium text-ink-muted">{{ $t('agentBuilder.share.title') }}</h2>
          <div class="pb-3" data-testid="agent-builder-invite" @focusout="onShareFocusOut">
            <!-- eslint-disable-next-line vuejs-accessibility/click-events-have-key-events, vuejs-accessibility/no-static-element-interactions -->
            <div
              class="flex min-h-9 cursor-text flex-wrap items-center gap-1.5 rounded-md border bg-surface px-2 py-1 transition-colors"
              :class="shareOpen ? 'border-blue-500 ring-1 ring-blue-500' : 'border-line-strong'"
              @click="shareInput?.focus()"
            >
              <span v-for="person in shareChips" :key="person.key" class="inline-flex h-6 items-center gap-1 rounded-full bg-surface-muted ps-2 pe-1 text-xs text-ink" :data-testid="`agent-builder-invited-${person.id}`">
                {{ person.name }}
                <button type="button" class="inline-flex h-4 w-4 items-center justify-center rounded-full text-ink-muted hover:text-ink" :aria-label="$t('agentBuilder.share.remove', { name: person.name })" @click.stop="toggleInvite(person)">
                  <UIcon name="i-heroicons-x-mark" class="w-3 h-3" />
                </button>
              </span>
              <input
                ref="shareInput"
                v-model="inviteQuery"
                type="text"
                role="combobox"
                autocomplete="off"
                :aria-expanded="shareOpen"
                aria-controls="agent-builder-share-options"
                class="ab-share-input h-6 min-w-[8rem] flex-1 bg-transparent text-sm text-ink outline-none placeholder:text-ink-subtle"
                :placeholder="shareChips.length ? '' : sharePlaceholder"
                :aria-label="sharePlaceholder"
                data-testid="agent-builder-invite-search"
                @focus="openShare"
                @input="shareOpen = true"
                @keydown.esc="onShareEscape"
                @keydown.backspace="onShareBackspace"
              />
            </div>
            <ul v-if="shareOpen && inviteMatches.length" id="agent-builder-share-options" ref="shareList" class="mt-1 max-h-52 overflow-y-auto rounded-md border border-line bg-surface-elevated py-1 shadow-md" data-testid="agent-builder-share-options">
              <li v-for="person in inviteMatches" :key="person.key">
                <button type="button" role="option" :aria-selected="isInvited(person)" class="flex h-8 w-full items-center gap-2.5 px-2.5 text-start hover:bg-surface-subtle" :data-testid="`agent-builder-person-${person.id}`" @click="toggleInvite(person)">
                  <UIcon :name="person.type === 'everyone' ? 'i-heroicons-globe-alt' : person.type === 'group' ? 'i-heroicons-user-group' : 'i-heroicons-user'" class="w-4 h-4 shrink-0 text-ink-muted" />
                  <span class="min-w-0 flex-1 truncate text-sm text-ink" dir="auto">{{ person.name }}</span>
                  <span class="shrink-0 truncate text-xs text-ink-muted">{{ person.sub }}</span>
                  <UIcon v-if="isInvited(person)" name="i-heroicons-check-16-solid" class="w-4 h-4 shrink-0 text-blue-600 dark:text-blue-400" />
                </button>
              </li>
            </ul>
            <p v-else-if="shareOpen && inviteQuery.trim()" class="mt-1.5 text-xs text-ink-muted">{{ $t('accessShare.noMatches') }}</p>
            <p v-else-if="!shareOpen" class="mt-1.5 text-xs text-ink-muted" data-testid="agent-builder-share-hint">{{ shareHint }}</p>
          </div>
        </div>

        <div v-else key="__none" class="flex-1"></div>
      </Transition>
    </div>

    <!-- While an instruction is being written its own Save / Cancel bar is the footer. -->
    <footer v-show="!expanded && !(screen === 'instruction' && store.editing.value)" class="shrink-0 flex items-center gap-3 h-[3.75rem] px-6">
      <!-- The summary's footer says what is missing (and takes you to it), or sums the agent up. -->
      <p v-if="screen === 'summary' && emptyTableLines.length" class="flex min-w-0 flex-1 items-center gap-1.5 text-xs font-medium text-amber-700 dark:text-amber-300" role="status" data-testid="agent-builder-not-ready">
        <span class="h-1.5 w-1.5 shrink-0 rounded-full bg-amber-500" aria-hidden="true"></span>
        <button type="button" class="truncate hover:underline underline-offset-2" data-testid="agent-builder-choose-tables" @click="editFromSummary(emptyTableLines[0].key)">{{ $t('agentBuilder.status.noTablesYet', emptyTableLines.length) }}</button>
      </p>
      <p v-else class="min-h-4 flex-1 min-w-0 truncate text-xs text-ink-muted" :data-testid="screen === 'summary' ? 'agent-builder-ready' : 'agent-builder-status'">{{ footerText }}</p>
      <template v-if="screen === 'instruction'">
        <UButton color="blue" size="sm" data-testid="agent-builder-done" @click="go('instructions')">{{ $t('agentBuilder.done') }}</UButton>
      </template>
      <template v-else>
        <!-- Opened from the summary's "Edit": one button, straight back to the summary. -->
        <UButton v-if="fromSummary" color="blue" size="sm" :loading="advancing" data-testid="agent-builder-return" @click="returnToSummary">{{ $t('agentBuilder.done') }}</UButton>
        <template v-else>
          <button v-if="stepIndex > 0" type="button" class="h-8 px-1 text-sm font-medium text-ink-2 hover:text-ink" data-testid="agent-builder-prev" @click="goPrev">{{ $t('agentBuilder.back') }}</button>
          <UButton color="blue" size="sm" :loading="primaryBusy" :disabled="primaryDisabled" :data-testid="isLast ? 'agent-builder-primary' : 'agent-builder-next'" @click="onNext">{{ primaryLabel }}</UButton>
        </template>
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
import { useAgentBuilder, instructionLabel, type BuilderLine, type BuilderMode } from '~/composables/useAgentBuilder'
import { isIndexingActive } from '~/composables/useConnectionStatus'
import { estimateTokens, formatTokens } from '~/utils/tokens'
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
const activeLine = computed(() => store.lines.value.find(l => l.key === store.active.value) || null)
const activeIndexing = computed(() => {
  const conn = activeLine.value?.conn
  if (!conn) return null
  const live = (store.agent.value?.connections || []).find((c: any) => String(c.id) === String(conn.id))
  return isIndexingActive(live?.indexing) ? live.indexing : null
})

// ── The steps ────────────────────────────────────────────────────────────
// Create: pick, then one step per thing picked, then instructions, then the
// summary. Onboarding keeps its two routes: the data route walks the agent's
// connections, the instructions route is the instructions step.
const steps = computed<string[]>(() => {
  const lines = store.lines.value.map(l => l.key)
  if (props.mode === 'onboarding') return props.section === 'data' && lines.length ? lines : ['instructions']
  return ['pick', ...lines, 'instructions', 'summary']
})
// An open instruction is a side trip from the instructions step, not a step.
const stepKey = computed(() => (store.active.value === 'instruction' ? 'instructions' : store.active.value))
const stepIndex = computed(() => Math.max(0, steps.value.indexOf(stepKey.value)))
const isLast = computed(() => stepIndex.value === steps.value.length - 1)
const screen = computed<'pick' | 'line' | 'instructions' | 'instruction' | 'summary'>(() => {
  const a = store.active.value
  return a === 'pick' || a === 'instructions' || a === 'instruction' || a === 'summary' ? a : 'line'
})

function askText(line: BuilderLine) {
  return line.kind === 'tables' ? t('agentBuilder.ask.tables') : line.kind === 'tools' ? t('agentBuilder.ask.tools') : t('agentBuilder.ask.files')
}
function detailText(line: BuilderLine) {
  if (line.kind === 'tables') {
    if (line.count === null) return ''
    return line.count ? t('agentBuilder.detail.tables', { n: line.count, total: line.total ?? line.count }) : t('agentBuilder.detail.noTables')
  }
  if (line.kind === 'tools') return t('agentBuilder.detail.tools', { n: line.count || 0, total: line.total ?? (line.count || 0) })
  if (line.kind === 'uploads') return t('agentBuilder.status.uploads', line.count || 0)
  return t('agentBuilder.token.files')
}
// Published first, then the user's own drafts, then what AI suggested.
const instructionRows = computed(() => [
  ...[...store.liveInstructions.value, ...store.ownDrafts.value].map(ins => ({ ins, suggested: false })),
  ...store.suggestions.value.map(ins => ({ ins, suggested: true })),
])
// Connections that are attached but give the agent nothing to read yet.
const emptyTableLines = computed(() => store.lines.value.filter(l => l.kind === 'tables' && l.count === 0 && l.conn))
const instructionsDetail = computed(() => {
  const n = store.liveInstructions.value.length
  return n ? t('agentBuilder.status.instructions', n) : t('agentBuilder.status.noInstructions')
})
// The summary in one line: what it has, and who gets it.
const summaryText = computed(() => {
  const sum = (kind: string) => store.lines.value.filter(l => l.kind === kind).reduce((n, l) => n + (l.count || 0), 0)
  const parts: string[] = []
  if (sum('tables')) parts.push(t('agentBuilder.token.tables', sum('tables')))
  if (sum('tools')) parts.push(t('agentBuilder.token.tools', sum('tools')))
  if (store.liveInstructions.value.length) parts.push(t('agentBuilder.status.instructions', store.liveInstructions.value.length))
  if (shareEveryone.value) parts.push(t('agentBuilder.status.everyone'))
  else if (invited.value.length) parts.push(t('agentBuilder.status.sharedWith', { n: invited.value.length }))
  return parts.join(' · ')
})
const footerText = computed(() => {
  if (screen.value === 'pick') return t('agentBuilder.selected', picked.value.length + (pickedUploads.value ? 1 : 0))
  if (screen.value === 'line' && activeLine.value) return activeLine.value.kind === 'files' ? '' : detailText(activeLine.value)
  if (screen.value === 'instructions' || screen.value === 'instruction') return store.learning.value ? t('agentBuilder.sub.learning') : instructionsDetail.value
  if (screen.value === 'summary') return summaryText.value
  return ''
})

// ── Moving between steps ─────────────────────────────────────────────────
/** Save whatever the tables step holds unsaved. False = stay put. */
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

const depth = (key: string) => (key === 'instruction' ? steps.value.indexOf('instructions') + 0.5 : steps.value.indexOf(key))

async function move(key: string) {
  if (key === store.active.value) return
  // Leaving a step keeps what was done on it.
  if (!(await saveTables())) return
  if (store.active.value === 'instruction' && !(await store.saveEditing())) return
  if (store.active.value === 'instructions' && key !== 'instruction' && !(await store.saveEditing())) return
  if (key === 'pick') { picked.value = [...linkedIds.value]; pickedUploads.value = store.wantUploads.value || store.uploads.value.length > 0 }
  swapName.value = depth(key) >= depth(store.active.value) ? 'ab-swap-forward' : 'ab-swap-back'
  expanded.value = false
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
function onSelectionChange(connectionId: string, counts: { selected: number; total: number; dirty?: boolean }) {
  store.tableCounts[String(connectionId)] = { selected: counts.selected, total: counts.total }
  tablesDirty.value = !!counts.dirty
}
watch(() => store.active.value, (now, before) => {
  tablesDirty.value = false
  // Tool toggles save themselves: re-read the counts when the tools step is left.
  if (String(before).startsWith('tools:') && store.dsId.value) store.refreshTools()
  if (now === 'summary') { fromSummary.value = false; loadPeople() }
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
function openInstruction(ins: any) {
  store.editing.value = null
  store.selectedInstructionId.value = ins.id
  go('instruction')
}
// The full editor picks up whatever was typed inline.
function newInstruction() {
  store.selectedInstructionId.value = null
  if (!store.editing.value || store.editing.value.id) store.editing.value = { id: null, title: '', text: '', references: [] }
  go('instruction')
}
// The inline first instruction is the store's "instruction being written",
// so it is guarded on close and saved like any other.
const firstInstruction = computed({
  get: () => (store.editing.value && !store.editing.value.id ? store.editing.value.text : ''),
  set: (text: string) => {
    if (store.editing.value && !store.editing.value.id) store.editing.value.text = text
    else if (text) store.editing.value = { id: null, title: '', text, references: [] }
  },
})
// Saving or cancelling an instruction returns to the list of them.
watch(() => !!store.editing.value, (now, was) => { if (was && !now && store.active.value === 'instruction') go('instructions') })

async function openGit() {
  if (!(await store.ensureAgent())) return
  showGit.value = true
}
async function onGitChanged() {
  await Promise.all([store.refreshAgent(), store.refreshInstructions()])
}

// ── Sharing (the summary step) ───────────────────────────────────────────
type Person = { key: string; type: 'user' | 'group' | 'everyone'; id: string; name: string; sub: string }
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
const shareChips = computed(() => (shareEveryone.value ? [everyone.value, ...invited.value] : invited.value))
const isInvited = (person: Person) => (person.type === 'everyone' ? shareEveryone.value : invited.value.some(p => p.key === person.key))
function toggleInvite(person: Person) {
  if (person.type === 'everyone') shareEveryone.value = !shareEveryone.value
  else invited.value = isInvited(person) ? invited.value.filter(p => p.key !== person.key) : [...invited.value, person]
  inviteQuery.value = ''
  shareInput.value?.focus()
}
// "Everyone" first, then groups, then people: what matches, or the first few.
const inviteMatches = computed(() => {
  const q = inviteQuery.value.trim().toLowerCase()
  const all = [everyone.value, ...people.value]
  return all.filter(p => !q || p.name.toLowerCase().includes(q) || p.sub.toLowerCase().includes(q)).slice(0, q ? 8 : 6)
})
const shareHint = computed(() => {
  if (shareEveryone.value) return t('agentBuilder.share.everyoneHint')
  return invited.value.length ? t('agentBuilder.share.hint') : t('agentBuilder.share.onlyYou')
})
async function openShare() {
  shareOpen.value = true
  await nextTick()
  shareList.value?.scrollIntoView?.({ block: 'nearest' })
}
// The list closes when focus leaves the field and its options.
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
function onShareBackspace() {
  if (inviteQuery.value) return
  if (invited.value.length) invited.value = invited.value.slice(0, -1)
  else shareEveryone.value = false
}

// ── The one forward button ───────────────────────────────────────────────
const primaryBusy = computed(() => store.publishing.value || advancing.value || (screen.value === 'pick' && store.creating.value))
const primaryDisabled = computed(() => primaryBusy.value || celebrating.value || (props.mode === 'create' && isLast.value && !store.name.value.trim()))
const primaryLabel = computed(() => {
  if (props.mode === 'onboarding') return isLast.value ? (props.section === 'instructions' ? t('onboarding.context.save') : t('onboarding.schema.save')) : t('agentBuilder.next')
  return isLast.value ? t('agentBuilder.create') : t('agentBuilder.next')
})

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
  resize: vertical;
  padding: 0.5rem 0;
  border: 0;
  border-bottom: 1px solid rgb(var(--bow-line-rgb));
  background: transparent;
  font-size: 0.8125rem;
  line-height: 1.5;
  color: rgb(var(--bow-ink-rgb));
  outline: none;
}
.ab-textarea:focus { border-bottom-color: rgb(var(--bow-accent-500)); }
.ab-textarea::placeholder { color: rgb(var(--bow-ink-muted-rgb)); }

/* Summary cells: every row the same height, whatever it holds. */
.ab-cell {
  display: flex;
  align-items: center;
  min-height: 2.375rem;
}
/* The phone rule pins inputs to 16px; inside the chip field that is fine, but
   the field must not grow a border or a ring of its own. */
.ab-share-input { border: 0; box-shadow: none; padding: 0; }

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
