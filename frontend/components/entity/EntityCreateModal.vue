<template>
  <!-- The height lives on the content, not the modal's `ui`: changing `ui`
       while open re-runs the modal's enter transition and leaves it hidden. -->
  <UModal v-model="open" :ui="{ width: 'sm:max-w-2xl' }">
    <div class="flex flex-col bg-gray-50 dark:bg-gray-900" :class="showForm ? 'h-full sm:h-[80vh]' : ''">
      <!-- Header -->
      <div class="px-4 py-3 bg-white dark:bg-gray-900 border-b flex items-center justify-between flex-shrink-0">
        <div class="text-sm font-medium text-gray-800 dark:text-gray-200">
          {{ isUpdate ? $t('entityCreate.updateQuery') : (canCreateEntities ? $t('entityCreate.saveQuery') : $t('entityCreate.suggestQuery')) }}
        </div>
        <button class="text-xs text-gray-500 dark:text-gray-400 hover:text-gray-700 dark:hover:text-gray-300" @click="open = false">{{ $t('entityCreate.close') }}</button>
      </div>

      <div class="flex-1 flex overflow-hidden min-h-0">
        <!-- Single-pane content -->
        <section class="flex-1 flex flex-col overflow-hidden min-h-0">
          <div class="flex-1 overflow-auto">
            <div class="bg-white dark:bg-gray-900 rounded-lg p-3">
              <!-- Info message for non-admins (suggestions) -->
              <div v-if="!isUpdate && !canCreateEntities && canSuggestEntities" class="mb-4 p-3 bg-blue-50 dark:bg-blue-950 border border-blue-200 rounded-lg text-xs text-blue-800 dark:text-blue-300">
                <div class="font-medium mb-1">{{ $t('entityCreate.suggestHeading') }}</div>
                <div>{{ $t('entityCreate.suggestBody') }}</div>
              </div>

              <!-- Info message for admins -->
              <div v-if="!isUpdate && canCreateEntities" class="mb-4 p-3 bg-green-50 dark:bg-green-950 border border-green-200 rounded-lg text-xs text-green-800 dark:text-green-300">
                <div class="font-medium mb-1">{{ $t('entityCreate.adminHeading') }}</div>
                <div>{{ $t('entityCreate.adminBody') }}</div>
              </div>

              <!-- Error message for no permissions -->
              <div v-if="!isUpdate && !canCreateEntities && !canSuggestEntities" class="mb-4 p-3 bg-red-50 dark:bg-red-950 border border-red-200 rounded-lg text-xs text-red-800 dark:text-red-300">
                <div class="font-medium mb-1">{{ $t('entityCreate.noPermissionHeading') }}</div>
                <div>{{ $t('entityCreate.noPermissionBody') }}</div>
              </div>
              <!-- Save failure: surface the backend's reason instead of failing silently -->
              <div v-if="errorMsg" class="mb-4 p-3 bg-red-50 dark:bg-red-950 border border-red-200 rounded-lg text-xs text-red-800 dark:text-red-300">
                <div class="font-medium mb-1">{{ $t('entityCreate.saveFailed') }}</div>
                <div>{{ errorMsg }}</div>
              </div>
              <!-- One name field. Typing a name saves a new query; picking a
                   saved query from the list under it updates that query. Only
                   an explicit pick updates: a typed name never overwrites. -->
              <div v-if="hasTargets" class="max-w-2xl mx-auto mb-4" data-testid="entity-save-to">
                <label class="text-xs font-medium text-gray-700 dark:text-gray-300 mb-1 block">{{ $t('entityForm.title') }}</label>
                <div v-if="!isUpdate" class="relative">
                  <UInput
                    v-model="form.title"
                    v-text-dir
                    size="sm"
                    placeholder="Revenue by month"
                    autocomplete="off"
                    data-testid="entity-save-name"
                    @focus="openSuggestions"
                    @update:model-value="onNameTyped"
                    @keydown.esc.stop="suggestOpen = false"
                    @blur="closeSuggestionsSoon"
                  />
                  <div
                    v-if="suggestOpen && suggestions.length"
                    class="absolute z-dropdown mt-1 w-full rounded-lg border border-line bg-surface-elevated shadow-lg py-1 max-h-56 overflow-auto"
                    data-testid="entity-update-suggestions"
                  >
                    <div class="px-3 py-1 text-2xs text-ink-muted">{{ $t('entityCreate.suggestionsHeading') }}</div>
                    <button
                      v-for="option in suggestions"
                      :key="option.id"
                      type="button"
                      class="no-press w-full flex items-center justify-between gap-2 px-3 py-1.5 text-start hover:bg-surface-muted"
                      :data-testid="`entity-update-option-${option.id}`"
                      @mousedown.prevent="pickTarget(option)"
                    >
                      <span class="flex items-center gap-1.5 min-w-0">
                        <Icon name="heroicons:arrow-path" class="w-3.5 h-3.5 flex-shrink-0 text-ink-muted" />
                        <span class="truncate text-xs text-ink" dir="auto">{{ option.title || option.slug }}</span>
                      </span>
                      <span class="flex-shrink-0 text-2xs text-ink-muted">{{ targetAgents(option) }}</span>
                    </button>
                  </div>
                  <div class="mt-1 text-2xs text-ink-muted">{{ $t('entityCreate.nameHint') }}</div>
                </div>

                <template v-else-if="target">
                  <div class="flex items-center justify-between gap-2 border border-line rounded-lg px-3 py-1.5 bg-surface-subtle" data-testid="entity-update-target">
                    <span class="flex items-center gap-1.5 min-w-0">
                      <Icon name="heroicons:arrow-path" class="w-3.5 h-3.5 flex-shrink-0 text-ink-muted" />
                      <span class="truncate text-sm text-ink" dir="auto">{{ target.title || target.slug }}</span>
                    </span>
                    <button
                      type="button"
                      class="no-press flex-shrink-0 text-xs text-blue-600 dark:text-blue-400 hover:underline"
                      data-testid="entity-update-clear"
                      @click="setMode('new')"
                    >{{ $t('entityCreate.saveAsNewInstead') }}</button>
                  </div>
                  <!-- What the overwrite does, before it is done: it cannot be undone. -->
                  <div class="mt-1.5 text-xs text-ink-muted" data-testid="entity-update-warning">
                    {{ $t('entityCreate.replaceNote', { title: target.title || target.slug }) }}
                    <button
                      v-if="!showDetails"
                      type="button"
                      class="no-press ms-1 text-blue-600 dark:text-blue-400 hover:underline"
                      data-testid="entity-update-edit-details"
                      @click="showDetails = true"
                    >{{ $t('entityCreate.editDetails') }}</button>
                  </div>
                  <!-- Only when something others may rely on goes away. -->
                  <div v-if="removedColumns.length || removedParams.length" class="mt-2 p-3 bg-amber-50 dark:bg-amber-950 border border-amber-200 dark:border-amber-800 rounded-lg text-xs text-amber-900 dark:text-amber-200" data-testid="entity-update-removed">
                    <div v-if="removedColumns.length" data-testid="entity-update-removed-columns">
                      {{ $t('entityCreate.removedColumns', { columns: removedColumns.join(', ') }) }}
                    </div>
                    <div v-if="removedParams.length" data-testid="entity-update-removed-params">
                      {{ $t('entityCreate.removedParams', { params: removedParams.join(', ') }) }}
                    </div>
                  </div>
                </template>
              </div>
              <EntityForm v-if="showForm" v-model="form" :show-title="!hasTargets || isUpdate" :show-status="canCreateEntities && !isUpdate" :show-live="!isUpdate" />
              <!-- Declared parameters travel with the saved query: show them so
                   the author knows what anyone loading the entity can set. -->
              <div v-if="showForm && declaredParams.length" class="max-w-2xl mx-auto mt-4" data-testid="entity-create-params">
                <label class="text-xs font-medium text-gray-700 dark:text-gray-300 mb-1 block">{{ $t('entityCreate.parametersHeading') }}</label>
                <div class="text-2xs text-gray-500 dark:text-gray-400 mb-2">{{ $t('entityCreate.parametersBody') }}</div>
                <div class="flex flex-wrap gap-1.5">
                  <span
                    v-for="p in declaredParams"
                    :key="p.name"
                    class="inline-flex items-center gap-1 px-2 py-0.5 rounded border border-gray-200 dark:border-gray-700 bg-gray-50 dark:bg-gray-800 text-2xs text-gray-700 dark:text-gray-200"
                    :data-testid="`entity-create-param-${p.name}`"
                  >
                    <Icon name="heroicons:adjustments-horizontal" class="w-3 h-3 text-ink-muted" />
                    <span class="font-medium">{{ p.label || p.name }}</span>
                    <span class="text-ink-muted">{{ p.type || 'string' }}</span>
                    <span v-if="p.source === 'identity'" class="text-indigo-600">{{ $t('entityCreate.paramIdentity') }}</span>
                    <span v-else-if="p.default !== null && p.default !== undefined" class="text-ink-muted">= {{ p.default }}</span>
                    <span v-else class="text-ink-muted">{{ $t('entityCreate.paramAll') }}</span>
                  </span>
                </div>
              </div>
            </div>
          </div>

          <!-- Footer Actions -->
          <div class="px-4 py-3 bg-white dark:bg-gray-900 border-t flex items-center justify-end gap-2 flex-shrink-0">
            <button class="bg-white dark:bg-gray-900 border border-gray-300 dark:border-gray-600 rounded-lg px-3 py-1.5 text-xs hover:bg-gray-50 dark:hover:bg-gray-800" @click="open = false">{{ $t('entityCreate.cancel') }}</button>
            <button
              class="text-white text-xs font-medium py-1.5 px-3 rounded-lg disabled:opacity-50"
              :class="(canCreateEntities || isUpdate) ? 'bg-blue-500 hover:bg-blue-600' : 'bg-amber-500 hover:bg-amber-600'"
              :disabled="saving || !canSave || loadingAgents"
              data-testid="entity-save-submit"
              @click="onSave"
            >
              <span v-if="saving">{{ (canCreateEntities || isUpdate) ? $t('entityCreate.saving') : $t('entityCreate.submitting') }}</span>
              <span v-else-if="isUpdate">{{ $t('entityCreate.updateEntity') }}</span>
              <span v-else>{{ canCreateEntities ? $t('entityCreate.saveEntity') : $t('entityCreate.suggestEntity') }}</span>
            </button>
          </div>
        </section>
      </div>
    </div>
    <EntityDashboardsWarning ref="dashWarning" />
  </UModal>

</template>

<script setup lang="ts">
import { ref, computed, watch, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { useMyFetch } from '~/composables/useMyFetch'
import { useCanAll, useCanAny } from '~/composables/usePermissions'
import EntityForm from './EntityForm.vue'
import EntityDashboardsWarning from './EntityDashboardsWarning.vue'

const { t } = useI18n()
const toast = useToast()
const dashWarning = ref<InstanceType<typeof EntityDashboardsWarning> | null>(null)

interface Props {
  visible: boolean
  stepId?: string | null
  initialTitle?: string
  initialView?: Record<string, any> | null
  initialData?: any
  dataModel?: any
  initialCode?: string
  editorLang?: string
  initialDataSourceIds?: string[]
  // Declared ParamSpecs of the source query (carried onto the entity by the
  // backend); shown read-only so the author sees what gets saved.
  parameters?: any[] | null
}

const props = defineProps<Props>()
const emit = defineEmits(['close', 'saved'])

const open = computed({
  get: () => props.visible,
  set: (v: boolean) => { if (!v) emit('close') }
})

const errorMsg = ref('')
const saving = ref(false)
const viewType = computed(() => String((props.initialView && props.initialView.type) || ''))
const declaredParams = computed<any[]>(() =>
  (Array.isArray(props.parameters) ? props.parameters : []).filter((p: any) => p && p.name))

const form = ref<{
  type: string
  title: string
  description: string | null
  status: string
  data_source_ids?: string[]
  auto_refresh_enabled?: boolean
  auto_refresh_interval?: number | null
  auto_refresh_interval_unit?: string | null
}>({
  type: (viewType.value === 'count' ? 'metric' : 'model'),
  title: props.initialTitle || '',
  description: null,
  status: 'draft', // set on open by the watcher below (needs canCreateEntities)
  data_source_ids: props.initialDataSourceIds || [],
})

// ── Update existing ─────────────────────────────────────────────────────────
// The dialog can also overwrite a saved query the user may edit with this
// result (PUT /entities/{id}/from_step/{step}). The server lists the queries
// they may overwrite and names the one this result most plausibly updates.
type SaveMode = 'new' | 'update'
const mode = ref<SaveMode>('new')
const isUpdate = computed(() => mode.value === 'update')
const targets = ref<any[]>([])
const hasTargets = computed(() => targets.value.length > 0)
const target = ref<any | null>(null)
const targetDetail = ref<any | null>(null)
const suggested = ref<{ id: string; reason: string | null } | null>(null)
// What the user typed for a NEW query, restored when they switch back.
let newDraft: { type: string; title: string; description: string | null } | null = null

// When updating, the query keeps its own name, description and agents; the
// fields stay out of the way unless the user asks for them.
const showDetails = ref(false)
const showForm = computed(() => !isUpdate.value || showDetails.value)

// The saved queries offered under the name field: the server's suggestion
// first, narrowed by what is typed (the server searches titles).
const suggestOpen = ref(false)
const suggestions = ref<any[]>([])
let nameTimer: ReturnType<typeof setTimeout> | null = null
let nameSeq = 0

function ordered(list: any[]): any[] {
  const id = suggested.value?.id
  if (!id) return list
  return [...list.filter(e => e.id === id), ...list.filter(e => e.id !== id)]
}
function openSuggestions() {
  suggestions.value = ordered(targets.value)
  suggestOpen.value = true
}
function closeSuggestionsSoon() {
  // After the click on a suggestion has been handled.
  setTimeout(() => { suggestOpen.value = false }, 120)
}
function onNameTyped(value: string) {
  suggestOpen.value = true
  if (nameTimer) clearTimeout(nameTimer)
  const q = String(value || '').trim()
  const seq = ++nameSeq
  nameTimer = setTimeout(async () => {
    const found = q ? (await fetchTargets(q)).targets : ordered(targets.value)
    if (seq === nameSeq) suggestions.value = found
  }, 200)
}

function targetAgents(option: any): string {
  return (option?.data_sources || []).map((d: any) => d?.name).filter(Boolean).join(', ')
}

async function fetchTargets(q = ''): Promise<{ targets: any[]; suggested_entity_id?: string | null; suggested_reason?: string | null }> {
  const stepId = props.stepId
  if (!stepId) return { targets: [] }
  const { data, error } = await useMyFetch(`/api/entities/from_step/${stepId}/overwrite_targets`, {
    method: 'GET',
    query: q ? { q } : undefined,
  })
  if (error.value || props.stepId !== stepId) return { targets: [] }
  const body: any = data.value || {}
  return { ...body, targets: Array.isArray(body.targets) ? body.targets : [] }
}

async function loadTargets() {
  const stepId = props.stepId
  try {
    const found = await fetchTargets()
    if (!props.visible || props.stepId !== stepId) return
    targets.value = found.targets
    suggested.value = found.suggested_entity_id
      ? { id: String(found.suggested_entity_id), reason: found.suggested_reason || null }
      : null
    // A later version of a query that is already saved updates that query:
    // start there. A same-named query is only listed first.
    if (suggested.value?.reason === 'same_query' && mode.value === 'new' && !target.value) {
      const first = targets.value.find((e: any) => e.id === suggested.value?.id)
      if (first) pickTarget(first)
    }
  } catch {
    targets.value = []
  }
}

function setMode(next: SaveMode) {
  errorMsg.value = ''
  if (next === 'new' && mode.value !== 'new') {
    mode.value = 'new'
    target.value = null
    targetDetail.value = null
    showDetails.value = false
    if (newDraft) form.value = { ...form.value, ...newDraft }
  }
}

// The query keeps its own name, description and type unless the user edits
// them here: a result's working title should not rename a query others load.
async function pickTarget(option: any) {
  if (!option?.id) return
  errorMsg.value = ''
  suggestOpen.value = false
  if (mode.value === 'new') {
    newDraft = { type: form.value.type, title: form.value.title, description: form.value.description }
    mode.value = 'update'
  }
  target.value = option
  targetDetail.value = null
  form.value = {
    ...form.value,
    type: option.type || form.value.type,
    title: option.title || '',
    description: option.description ?? null,
  }
  const id = option.id
  try {
    const { data, error } = await useMyFetch(`/api/entities/${id}`, { method: 'GET' })
    if (error.value || target.value?.id !== id) return
    targetDetail.value = data.value
  } catch {
    // The comparison is a courtesy; the overwrite does not depend on it.
  }
}

function columnNames(data: any): string[] {
  const cols = Array.isArray(data?.columns) ? data.columns : []
  return cols.map((c: any) => String(c?.field ?? c?.headerName ?? c?.name ?? '')).filter(Boolean)
}
// Columns and parameters the saved query has today and this result lacks:
// what a dashboard or another query built on it would stop finding.
const removedColumns = computed<string[]>(() => {
  const before = columnNames(targetDetail.value?.data)
  const after = new Set(columnNames(props.initialData))
  if (!before.length || !after.size) return []
  return before.filter(name => !after.has(name))
})
const removedParams = computed<string[]>(() => {
  const before = (Array.isArray(targetDetail.value?.parameters) ? targetDetail.value.parameters : [])
    .map((p: any) => p?.name).filter(Boolean)
  const after = new Set(declaredParams.value.map((p: any) => p.name))
  return before.filter((name: string) => !after.has(name))
})

// Publishing needs per-agent `create_entities` on EVERY attached agent
// (agent owners hold it via their `manage` grant; org `manage_entities` and
// full admins via implication). There is no org-level 'create_entities'
// permission — the old org-level check locked out agent owners entirely.
const canCreateEntities = computed(() => {
  const ids = (form.value?.data_source_ids || []).filter(Boolean)
  return ids.length
    ? useCanAll('create_entities', 'data_source', ids)
    : useCanAny('create_entities', 'data_source')
})
// Any member may SUGGEST an entity (draft pending admin approval) from their
// own query; the backend enforces access to the attached agents.
const canSuggestEntities = computed(() => true)

// Keep the Status field truthful: the publish verdict depends on the selected
// agents, which can change after the modal opens (async report snapshot, user
// edits the Data Sources select). If the verdict drops to suggest-tier while
// Status still says Published, the save would silently downgrade to a
// suggestion — reset it so the UI always shows what will actually happen.
watch(canCreateEntities, (can) => {
  if (!can && form.value.status === 'published') form.value.status = 'draft'
})

// Watch for modal opening and update form with latest props
const { getSession } = useAuth()
function onOpen() {
  // Reset/update form when modal opens
  mode.value = 'new'
  targets.value = []
  target.value = null
  targetDetail.value = null
  suggested.value = null
  suggestions.value = []
  suggestOpen.value = false
  showDetails.value = false
  newDraft = null
  errorMsg.value = ''
  form.value = {
    type: (viewType.value === 'count' ? 'metric' : 'model'),
    title: props.initialTitle || '',
    description: null,
    status: canCreateEntities.value ? 'published' : 'draft',
    data_source_ids: props.initialDataSourceIds || [],
    auto_refresh_enabled: false,
    auto_refresh_interval: null,
    auto_refresh_interval_unit: null,
  }
  // The permission store is a session snapshot; grants earned mid-session
  // (e.g. `manage` on an agent the user just created) aren't in it yet and
  // would wrongly downgrade the modal to suggest-tier. Refreshing the
  // session re-resolves the store (fetchPermissions plugin watches it), and
  // the computeds above re-evaluate reactively.
  getSession().then(() => {
    if (canCreateEntities.value && form.value.status !== 'published') {
      form.value.status = 'published'
    }
  }).catch(() => {})
  prefillAgents()
  loadTargets()
}
watch(() => props.visible, (isVisible) => { if (isVisible) onOpen() })
// A host that mounts the dialog already open (the chat figure's `v-if`) never
// triggers the watcher: open it once mounted, after everything below exists.
onMounted(() => { if (props.visible) onOpen() })

// The agents the save will link: the backend's rule (the agents the step's
// code queries, else the conversation's, else the @-mentioned ones), not the
// conversation's agents alone. Those are empty in an Auto conversation, and
// in a conversation with several agents the save would send all of them as
// an explicit choice. Save waits for this so it never sends the stale list.
const loadingAgents = ref(false)
function sameIds(a?: string[], b?: string[]) {
  const x = [...(a || [])].map(String).sort()
  const y = [...(b || [])].map(String).sort()
  return x.length === y.length && x.every((v, i) => v === y[i])
}
async function prefillAgents() {
  const stepId = props.stepId
  if (!stepId) return
  const openedWith = [...(form.value.data_source_ids || [])]
  loadingAgents.value = true
  try {
    const { data, error } = await useMyFetch(`/api/entities/from_step/${stepId}/data_sources`, { method: 'GET' })
    const ids = (data.value as any)?.data_source_ids
    // Keep the user's own pick, and ignore a reply for a dialog since reopened elsewhere.
    if (error.value || !Array.isArray(ids) || !props.visible || props.stepId !== stepId) return
    if (!sameIds(form.value.data_source_ids, openedWith)) return
    form.value = { ...form.value, data_source_ids: ids.map(String) }
  } catch {
    // Keep the conversation's agents; the backend still checks what is saved.
  } finally {
    loadingAgents.value = false
  }
}

// No preview; backend uses the step to get code/data

function slugify(s: string): string {
  return (s || '')
    .toLowerCase()
    .replace(/[^a-z0-9\s-]/g, '')
    .trim()
    .replace(/\s+/g, '-')
    .replace(/-+/g, '-')
}

const canSave = computed(() => {
  if (!props.stepId) return false
  if (isUpdate.value) return !!target.value
  return canCreateEntities.value || canSuggestEntities.value
})

async function onUpdate() {
  const stepId = props.stepId
  const entityId = target.value?.id
  if (!stepId || !entityId) throw new Error(t('entityCreate.targetRequired'))
  const ids = (form.value.data_source_ids || []).filter(Boolean)
  const body: any = {
    type: form.value.type || undefined,
    title: form.value.title || undefined,
    description: form.value.description ?? '',
  }
  // No agents picked leaves the query on the agents it already has.
  if (ids.length) body.data_source_ids = ids
  // Its code and result are replaced: list the published dashboards that read it.
  if (dashWarning.value && !(await dashWarning.value.ask(String(entityId), 'edit'))) return
  const { data, error } = await useMyFetch(`/api/entities/${entityId}/from_step/${stepId}`, { method: 'PUT', body })
  if (error.value) throw error.value
  toast.add({ title: t('entityCreate.updatedToast'), color: 'green' })
  // The query now comes from this result: the card of the result it came
  // from before is no longer "Saved" (it listens for this).
  window.dispatchEvent(new CustomEvent('entity:overwritten', { detail: { entity_id: String(entityId), step_id: String(stepId) } }))
  emit('saved', data.value)
  open.value = false
}

async function onSave() {
  saving.value = true
  errorMsg.value = ''
  try {
    if (!props.stepId) throw new Error(t('entityCreate.stepRequired'))
    if (isUpdate.value) {
      await onUpdate()
      return
    }

    // If user can create entities, respect their status choice
    // If user can only suggest, force it to be a suggestion (draft)
    const publish = canCreateEntities.value ? (form.value.status === 'published') : false

    const body: any = {
      type: form.value.type || 'model',
      title: form.value.title || '',
      description: form.value.description || null,
      publish,
      data_source_ids: form.value.data_source_ids || [],
      auto_refresh_enabled: !!form.value.auto_refresh_enabled,
    }
    // The max age's two fields go together, or not at all.
    if (form.value.auto_refresh_interval && form.value.auto_refresh_interval_unit) {
      body.auto_refresh_interval = form.value.auto_refresh_interval
      body.auto_refresh_interval_unit = form.value.auto_refresh_interval_unit
    }

    const { data, error } = await useMyFetch(`/api/entities/from_step/${props.stepId}`, { method: 'POST', body })
    if (error.value) throw error.value
    // Announce what actually happened — published to catalog vs suggestion
    // pending review — so a save never ends without visible feedback.
    const saved: any = data.value
    toast.add({
      title: saved?.global_status === 'approved' && saved?.status === 'published'
        ? t('entityCreate.publishedToast')
        : t('entityCreate.suggestedToast'),
      color: 'green',
    })
    emit('saved', saved)
    open.value = false
  } catch (e: any) {
    errorMsg.value = e?.data?.detail || e?.message || t('entityCreate.saveFailed')
    toast.add({ title: t('entityCreate.saveFailed'), description: errorMsg.value, color: 'red' })
  } finally {
    saving.value = false
  }
}

</script>

<style scoped>
</style>

