<template>
  <div class="flex-1 min-h-0 flex flex-col" data-testid="agent-builder-instructions">
    <div class="shrink-0 flex flex-wrap items-start justify-between gap-x-4 gap-y-3">
      <div class="min-w-0 basis-56 grow">
        <h2 class="text-xl font-semibold text-ink">{{ $t('agentBuilder.instructions.title') }}</h2>
        <p class="mt-1 text-sm text-ink-muted">{{ $t('agentBuilder.instructions.subtitle', { name: agentName }) }}</p>
      </div>
      <div class="shrink-0 flex items-center gap-2">
        <UButton color="white" size="sm" icon="i-heroicons-plus" :disabled="busy" data-testid="agent-builder-add-instruction" @click="startNew">
          {{ $t('agentBuilder.instructions.add') }}
        </UButton>
        <UTooltip :text="store.linked.value.length ? '' : $t('agentBuilder.instructions.learnNeedsData')" :prevent="!!store.linked.value.length">
          <UButton
            color="blue"
            size="sm"
            icon="i-heroicons-sparkles"
            :loading="store.learning.value"
            :disabled="!store.linked.value.length || store.learning.value"
            data-testid="agent-builder-learn"
            @click="learn"
          >
            {{ store.learning.value ? $t('agentBuilder.instructions.learning') : $t('agentBuilder.instructions.learn') }}
          </UButton>
        </UTooltip>
      </div>
    </div>

    <Transition name="ab-fade">
      <div
        v-if="store.learnMessage.value"
        class="shrink-0 mt-3 flex items-start gap-2 rounded-lg px-3 py-2 text-sm"
        :class="store.learnMessage.value.kind === 'error' ? 'bg-amber-50 text-amber-900 dark:bg-amber-500/10 dark:text-amber-200' : 'bg-surface-muted text-ink-2'"
        role="status"
        data-testid="agent-builder-learn-message"
      >
        <span class="flex-1">{{ store.learnMessage.value.text }}</span>
        <button type="button" class="shrink-0 text-ink-muted hover:text-ink" :aria-label="$t('agentBuilder.close')" @click="store.learnMessage.value = null">
          <UIcon name="i-heroicons-x-mark" class="w-4 h-4" />
        </button>
      </div>
    </Transition>

    <!-- Nothing yet: say what instructions are and offer both ways in. -->
    <div
      v-if="isEmpty"
      class="flex-1 min-h-0 mt-4 rounded-xl border border-dashed border-line-strong flex flex-col items-center justify-center text-center px-8"
      data-testid="agent-builder-instructions-empty"
    >
      <h3 class="text-lg font-semibold text-ink">{{ $t('agentBuilder.instructions.emptyTitle') }}</h3>
      <p class="mt-2 max-w-md text-sm leading-relaxed text-ink-muted">
        {{ store.linked.value.length ? $t('agentBuilder.instructions.emptyBody') : $t('agentBuilder.instructions.emptyBodyNoData') }}
      </p>
      <div class="mt-5 flex items-center gap-2">
        <UButton color="white" size="md" icon="i-heroicons-plus" @click="startNew">{{ $t('agentBuilder.instructions.add') }}</UButton>
        <UButton v-if="store.linked.value.length" color="blue" size="md" icon="i-heroicons-sparkles" @click="learn">{{ $t('agentBuilder.instructions.learn') }}</UButton>
      </div>
    </div>

    <div v-else class="flex-1 min-h-0 mt-4 flex flex-col md:flex-row rounded-xl border border-line-strong overflow-hidden">
      <!-- Names only. -->
      <nav class="w-full md:w-52 max-h-32 md:max-h-none shrink-0 border-b md:border-b-0 md:border-e border-line bg-surface-subtle p-2 overflow-y-auto" :aria-label="$t('agentBuilder.instructions.title')">
        <TransitionGroup name="ab-row" tag="div" class="relative flex flex-col gap-0.5">
          <button
            v-if="store.editing.value && !store.editing.value.id"
            key="__new"
            type="button"
            class="ab-name is-active"
            aria-current="true"
          >{{ store.editing.value.title || $t('agentsPage.untitledInstruction') }}</button>
          <button
            v-for="ins in mainList"
            :key="ins.id"
            type="button"
            class="ab-name"
            :class="{ 'is-active': isCurrent(ins) }"
            :aria-current="isCurrent(ins) ? 'true' : undefined"
            :data-testid="`agent-builder-instruction-${ins.id}`"
            dir="auto"
            @click="select(ins)"
          >{{ instructionLabel(ins, $t('agentsPage.untitledInstruction')) }}</button>
          <div v-if="store.suggestions.value.length || store.learning.value" key="__label" class="px-3 pt-3 pb-1 text-xs font-medium text-ink-muted">
            {{ store.learning.value && !store.suggestions.value.length ? $t('agentBuilder.instructions.learning') : $t('agentBuilder.instructions.suggested') }}
          </div>
          <button
            v-for="ins in store.suggestions.value"
            :key="ins.id"
            type="button"
            class="ab-name"
            :class="{ 'is-active': isCurrent(ins) }"
            :aria-current="isCurrent(ins) ? 'true' : undefined"
            :data-testid="`agent-builder-suggestion-${ins.id}`"
            dir="auto"
            @click="select(ins)"
          >{{ instructionLabel(ins, $t('agentsPage.untitledInstruction')) }}</button>
          <div v-if="store.learning.value" key="__shimmer" class="px-3 py-2 flex flex-col gap-2" aria-hidden="true">
            <span class="bow-shimmer block h-2.5 w-3/4 rounded"></span>
            <span class="bow-shimmer block h-2.5 w-1/2 rounded"></span>
          </div>
        </TransitionGroup>
      </nav>

      <div class="flex-1 min-w-0 flex flex-col bg-surface">
        <Transition name="ab-fade" mode="out-in">
          <!-- Writing or editing -->
          <div v-if="store.editing.value" key="edit" class="flex-1 min-h-0 flex flex-col">
            <div class="flex-1 min-h-0 overflow-y-auto px-4 md:px-6 py-5">
              <input
                v-model="store.editing.value.title"
                dir="auto"
                maxlength="200"
                :placeholder="$t('agentsPage.untitledInstruction')"
                class="w-full bg-transparent outline-none text-lg font-semibold text-ink placeholder:text-ink-subtle mb-3"
                data-testid="agent-builder-instruction-title"
              />
              <div class="prose-instruction min-h-[180px]" data-testid="agent-builder-instruction-editor">
                <InstructionEditor
                  :key="'edit-' + (store.editing.value.id || 'new')"
                  v-model="store.editing.value.text"
                  mode="wysiwyg"
                  :editable="true"
                  :data-source-ids="store.dsId.value ? [store.dsId.value] : []"
                  :placeholder="$t('agentsPage.instructionPlaceholder')"
                  @mention-selected="onMention"
                />
              </div>
            </div>
            <div class="shrink-0 flex items-center gap-2 px-4 md:px-6 py-3 border-t border-line">
              <UButton color="blue" size="sm" :loading="saving" :disabled="!canSave" data-testid="agent-builder-instruction-save" @click="save">
                {{ $t('agentBuilder.instructions.save') }}
              </UButton>
              <UButton color="gray" variant="ghost" size="sm" :disabled="saving" @click="cancelEdit">{{ $t('agentBuilder.instructions.cancel') }}</UButton>
              <span class="ms-auto nums text-2xs text-ink-muted select-none" data-testid="agent-builder-token-count">
                {{ $t('agentsPage.tokenCount', { count: formatTokens(estimateTokens(store.editing.value.text)) }) }}
              </span>
            </div>
          </div>

          <!-- Reading -->
          <div v-else-if="current" :key="'view-' + current.id" class="flex-1 min-h-0 flex flex-col">
            <div
              v-if="isSuggestion(current)"
              class="shrink-0 flex flex-wrap items-center justify-end gap-x-3 gap-y-2 px-4 md:px-6 py-2.5 bg-blue-50 dark:bg-blue-500/10"
              data-testid="agent-builder-suggestion-banner"
            >
              <span class="flex-1 basis-48 text-xs text-ink-2">{{ $t('agentBuilder.instructions.suggestedBanner', { name: agentName }) }}</span>
              <UButton color="black" size="xs" :loading="acting === 'approve'" :disabled="!!acting" data-testid="agent-builder-approve" @click="approve(current)">
                {{ $t('agentBuilder.instructions.approve') }}
              </UButton>
              <UButton color="white" size="xs" :loading="acting === 'remove'" :disabled="!!acting" data-testid="agent-builder-remove" @click="remove(current)">
                {{ $t('agentBuilder.instructions.remove') }}
              </UButton>
            </div>
            <div class="flex-1 min-h-0 overflow-y-auto px-4 md:px-6 py-5">
              <div class="flex items-start gap-3">
                <h3 dir="auto" class="flex-1 min-w-0 text-lg font-semibold text-ink mb-2 break-words" data-testid="agent-builder-instruction-heading">
                  {{ current.title || $t('agentsPage.untitledInstruction') }}
                </h3>
                <div v-if="!isGit(current)" class="shrink-0 flex items-center gap-1">
                  <UButton color="gray" variant="ghost" size="xs" data-testid="agent-builder-instruction-edit" @click="startEdit(current)">{{ $t('agentBuilder.instructions.edit') }}</UButton>
                  <UButton v-if="!isSuggestion(current)" color="gray" variant="ghost" size="xs" :loading="acting === 'delete'" data-testid="agent-builder-instruction-delete" @click="confirmingDelete = true">
                    {{ $t('agentBuilder.instructions.delete') }}
                  </UButton>
                </div>
              </div>
              <p v-if="current.description" dir="auto" class="text-sm text-ink-muted mb-4">{{ current.description }}</p>
              <div class="prose-instruction">
                <InstructionText :text="current.text || ''" :references="flatReferences(current)" :prose="true" :markdown="true" />
              </div>
            </div>
            <Transition name="ab-fade">
              <div v-if="confirmingDelete" class="shrink-0 flex items-center gap-3 px-4 md:px-6 py-2.5 border-t border-line bg-surface-subtle" data-testid="agent-builder-delete-confirm">
                <span class="flex-1 text-sm text-ink-2">{{ $t('agentBuilder.instructions.deleteConfirm') }}</span>
                <UButton color="red" size="xs" :loading="acting === 'delete'" data-testid="agent-builder-delete-yes" @click="destroy(current)">{{ $t('agentBuilder.instructions.delete') }}</UButton>
                <UButton color="white" size="xs" @click="confirmingDelete = false">{{ $t('agentBuilder.instructions.cancel') }}</UButton>
              </div>
            </Transition>
            <div class="shrink-0 flex flex-wrap items-center gap-1.5 px-4 md:px-6 py-2.5 border-t border-line bg-surface-subtle">
              <span class="ab-pill">{{ statusLabel(current) }}</span>
              <span class="ab-pill"><UIcon name="i-heroicons-bolt" class="w-3 h-3 me-1 text-ink-muted" />{{ loadLabel(current) }}</span>
              <span v-if="isGit(current)" class="ab-pill">{{ $t('onboarding.context.gitSourced') }}</span>
              <span v-else-if="current.ai_source" class="ab-pill"><UIcon name="i-heroicons-sparkles" class="w-3 h-3 me-1 text-ink-muted" />{{ $t('agentBuilder.instructions.aiBadge') }}</span>
              <!-- Always in view, however long the instruction is. -->
              <span class="ms-auto nums text-2xs text-ink-muted select-none" data-testid="agent-builder-token-count">
                {{ $t('agentsPage.tokenCount', { count: formatTokens(estimateTokens(current.text)) }) }}
              </span>
            </div>
          </div>

          <!-- AI is working and nothing is open -->
          <div v-else-if="store.learning.value" key="learning" class="flex-1 min-h-0 flex flex-col justify-center px-10" data-testid="agent-builder-learning">
            <h3 class="text-lg font-semibold text-ink">{{ $t('agentBuilder.instructions.learningTitle') }}</h3>
            <p class="mt-2 max-w-md text-sm leading-relaxed text-ink-muted">{{ $t('agentBuilder.instructions.learningBody') }}</p>
            <p class="mt-2 max-w-md text-sm leading-relaxed text-ink-muted">{{ $t('agentBuilder.instructions.learningNoWait') }}</p>
          </div>

          <div v-else key="none" class="flex-1 min-h-0 flex items-center justify-center text-sm text-ink-muted">
            {{ $t('agentBuilder.instructions.selectHint') }}
          </div>
        </Transition>
      </div>
    </div>

    <div v-if="!store.agent.value?.git_repository" class="shrink-0 mt-3 flex items-center gap-2 text-xs text-ink-muted">
      <GitBranchIcon class="w-3.5 h-3.5 shrink-0" />
      <span>{{ $t('agentBuilder.instructions.git') }}</span>
      <button type="button" class="font-medium text-blue-600 hover:text-blue-700 hover:underline underline-offset-2" data-testid="agent-builder-git" @click="openGit">
        {{ $t('onboarding.context.integrateGit') }}
      </button>
    </div>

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
import { instructionLabel } from '~/composables/useAgentBuilder'
import InstructionEditor from '~/components/instructions/InstructionEditor.vue'
import InstructionText from '~/components/instructions/InstructionText.vue'
import GitRepoModalComponent from '~/components/GitRepoModalComponent.vue'
import GitBranchIcon from '~/components/icons/GitBranchIcon.vue'
import { estimateTokens, formatTokens } from '~/utils/tokens'
import type { AgentBuilderStore } from '~/composables/useAgentBuilder'

const props = defineProps<{
  store: AgentBuilderStore
  agentName: string
  // Runs before AI learning starts (the host saves pending table picks).
  beforeLearn?: () => Promise<boolean>
}>()

const { t } = useI18n()
const toast = useToast()
const { getErrorMessage } = useErrorMessage()
const store = props.store

const saving = ref(false)
const acting = ref<'' | 'approve' | 'remove' | 'delete'>('')
const confirmingDelete = ref(false)
const showGit = ref(false)

const busy = computed(() => saving.value || !!acting.value || store.creating.value)
// Published first, then the user's own unpublished drafts; AI suggestions get
// their own group below.
const mainList = computed(() => [...store.liveInstructions.value, ...store.ownDrafts.value])
const isEmpty = computed(() => !store.instructions.value.length && !store.editing.value && !store.learning.value)
const current = computed(() => store.instructions.value.find(i => i.id === store.selectedInstructionId.value) || null)
const canSave = computed(() => !!store.editing.value?.text.trim() && !saving.value)

const isCurrent = (ins: any) => !store.editing.value && current.value?.id === ins.id || store.editing.value?.id === ins.id
const isSuggestion = (ins: any) => ins.status === 'draft' && !!ins.ai_source
const isGit = (ins: any) => ['git', 'dbt', 'markdown'].includes(ins.source_type)
const statusLabel = (ins: any) => isSuggestion(ins) ? t('agentBuilder.instructions.suggested') : ins.status === 'draft' ? t('agentBuilder.instructions.statusDraft') : t('agentBuilder.instructions.statusPublished')
const loadLabel = (ins: any) => ins.load_mode === 'intelligent' ? t('agentsPage.optLoadSmart') : ins.load_mode === 'disabled' ? t('agentsPage.optLoadOff') : t('agentsPage.optLoadAlways')
const flatReferences = (ins: any) => (ins.references || []).map((r: any) => ({
  id: String(r.object_id),
  type: r.object_type,
  name: r.display_text || null,
  data_source_type: r.object?.data_source_type || r.object?.connection_type || null,
}))

// Open something by default so the pane is never blank when there is content.
watch(
  () => [store.instructions.value.length, store.selectedInstructionId.value, !!store.editing.value],
  () => {
    if (store.editing.value || current.value) return
    const first = mainList.value[0] || store.suggestions.value[0]
    if (first) store.selectedInstructionId.value = first.id
  },
  { immediate: true },
)

// Something typed and not yet saved: a click elsewhere must not throw it away.
function hasUnsavedEdit() {
  const draft = store.editing.value
  if (!draft) return false
  if (!draft.id) return !!draft.text.trim() || !!draft.title.trim()
  const original = store.instructions.value.find(i => i.id === draft.id)
  return (original?.text || '') !== draft.text || (original?.title || '') !== draft.title
}

/** Moving on from something half-written keeps it: it is saved first. */
async function settleEdit(): Promise<boolean> {
  if (!hasUnsavedEdit()) return true
  if (!store.editing.value?.text.trim()) return true
  return await save()
}

async function select(ins: any) {
  if (!(await settleEdit())) return
  store.editing.value = null
  confirmingDelete.value = false
  store.selectedInstructionId.value = ins.id
}

async function startNew() {
  if (!(await settleEdit())) return
  confirmingDelete.value = false
  store.editing.value = { id: null, title: '', text: '', references: [] }
}

async function startEdit(ins: any) {
  if (!(await settleEdit())) return
  confirmingDelete.value = false
  store.editing.value = {
    id: ins.id,
    title: ins.title || '',
    text: ins.text || '',
    references: (ins.references || []).map((r: any) => ({
      object_type: r.object_type, object_id: String(r.object_id), relation_type: r.relation_type || 'scope', display_text: r.display_text || null, column_name: r.column_name ?? null,
    })),
  }
}

function cancelEdit() {
  store.editing.value = null
}

function onMention(item: any) {
  const draft = store.editing.value
  if (!draft || !item?.id || !item?.type) return
  if (draft.references.some(r => String(r.object_id) === String(item.id))) return
  draft.references.push({ object_type: item.type, object_id: String(item.id), relation_type: 'scope', display_text: item.name || String(item.id), column_name: null })
}

/** Save the instruction being written. Returns false when it could not be saved. */
async function save(): Promise<boolean> {
  const draft = store.editing.value
  if (!draft || saving.value) return false
  const text = draft.text.trim()
  if (!text) return false
  saving.value = true
  try {
    // Writing an instruction is one of the things that brings the agent into being.
    const id = await store.ensureAgent()
    if (!id) return false
    const title = draft.title.trim() || null
    const res = draft.id
      ? await useMyFetch(`/instructions/${draft.id}`, { method: 'PUT', body: { title, text, references: draft.references } })
      : await useMyFetch('/instructions', {
          method: 'POST',
          body: { title, text, status: 'published', category: 'general', load_mode: 'always', data_source_ids: [id], references: draft.references },
        })
    if (res.error.value) {
      toast.add({ title: t('agentBuilder.instructions.saveFailed'), description: getErrorMessage(res.error.value), color: 'red' })
      return false
    }
    const savedId = (res.data.value as any)?.id || draft.id
    store.editing.value = null
    await store.refreshInstructions()
    if (savedId) store.selectedInstructionId.value = savedId
    await ensurePrimary(savedId)
    return true
  } finally {
    saving.value = false
  }
}

// The agent's page opens on its primary instruction. The first instruction to
// go live takes that place, as the old wizard's single instruction did.
async function ensurePrimary(instructionId?: string | null) {
  if (!instructionId || !store.dsId.value || store.agent.value?.primary_instruction_id) return
  const live = store.liveInstructions.value.find(i => i.id === instructionId)
  if (!live) return
  const res = await useMyFetch(`/data_sources/${store.dsId.value}`, { method: 'PUT', body: { primary_instruction_id: instructionId } })
  if (!res.error.value) await store.refreshAgent()
}

async function approve(ins: any) {
  if (acting.value) return
  acting.value = 'approve'
  try {
    const res = await useMyFetch(`/instructions/${ins.id}`, { method: 'PUT', body: { status: 'published', is_seen: true } })
    if (res.error.value) {
      toast.add({ title: t('agentBuilder.instructions.saveFailed'), description: getErrorMessage(res.error.value), color: 'red' })
      return
    }
    await store.refreshInstructions()
    store.selectedInstructionId.value = ins.id
    if (!store.suggestions.value.length) store.learnMessage.value = null
    await ensurePrimary(ins.id)
  } finally {
    acting.value = ''
  }
}

async function remove(ins: any) {
  if (acting.value) return
  acting.value = 'remove'
  try {
    const res = await useMyFetch(`/instructions/${ins.id}`, { method: 'PUT', body: { status: 'archived', is_seen: true } })
    if (res.error.value) {
      toast.add({ title: t('agentBuilder.instructions.saveFailed'), description: getErrorMessage(res.error.value), color: 'red' })
      return
    }
    store.selectedInstructionId.value = null
    await store.refreshInstructions()
    if (!store.suggestions.value.length) store.learnMessage.value = null
  } finally {
    acting.value = ''
  }
}

async function destroy(ins: any) {
  if (acting.value) return
  acting.value = 'delete'
  try {
    const res = await useMyFetch(`/instructions/${ins.id}`, { method: 'DELETE' })
    if (res.error.value) {
      toast.add({ title: t('agentBuilder.instructions.saveFailed'), description: getErrorMessage(res.error.value), color: 'red' })
      return
    }
    confirmingDelete.value = false
    store.selectedInstructionId.value = null
    await Promise.all([store.refreshInstructions(), store.refreshAgent()])
  } finally {
    acting.value = ''
  }
}

async function learn() {
  await store.learn(props.beforeLearn)
}

async function openGit() {
  if (!(await store.ensureAgent())) return
  showGit.value = true
}

async function onGitChanged() {
  await Promise.all([store.refreshAgent(), store.refreshInstructions()])
}

defineExpose({ save })
</script>

<style scoped>
.ab-name {
  display: block;
  width: 100%;
  height: 34px;
  padding: 0 12px;
  border-radius: 8px;
  text-align: start;
  font-size: 0.875rem;
  color: rgb(var(--bow-ink-2-rgb));
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  transition: background-color 120ms ease-out, color 120ms ease-out;
}
.ab-name:hover { background-color: rgb(var(--bow-bg-muted-rgb)); }
.ab-name.is-active {
  background-color: rgb(var(--bow-bg-elevated-rgb));
  color: rgb(var(--bow-ink-rgb));
  font-weight: 600;
  box-shadow: 0 1px 2px rgb(17 24 39 / 0.10);
}
.ab-pill {
  display: inline-flex;
  align-items: center;
  height: 1.75rem;
  padding: 0 0.5rem;
  border-radius: 6px;
  background-color: rgb(var(--bow-bg-muted-rgb));
  color: rgb(var(--bow-ink-2-rgb));
  font-size: 0.6875rem;
  font-weight: 500;
}
.ab-fade-enter-active, .ab-fade-leave-active { transition: opacity 140ms ease-out; }
.ab-fade-enter-from, .ab-fade-leave-to { opacity: 0; }
.ab-row-enter-active, .ab-row-leave-active { transition: opacity 160ms ease-out, transform 160ms ease-out; }
.ab-row-enter-from, .ab-row-leave-to { opacity: 0; transform: translateY(-4px); }
.ab-row-move { transition: transform 180ms ease-out; }
</style>
