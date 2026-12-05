<template>
  <UModal v-model="open" :ui="{ width: 'sm:max-w-2xl', height: 'sm:h-[80vh]' }">
    <div class="h-full flex flex-col bg-gray-50 dark:bg-gray-900">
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
              <!-- Save as a new query, or overwrite one the user may edit.
                   Shown only when there is something to overwrite. -->
              <div v-if="hasTargets" class="max-w-2xl mx-auto mb-4" data-testid="entity-save-mode">
                <div class="inline-flex rounded-lg border border-line p-0.5 bg-surface-subtle" role="tablist">
                  <button
                    v-for="option in modeOptions"
                    :key="option.value"
                    type="button"
                    role="tab"
                    :aria-selected="mode === option.value"
                    :data-testid="`entity-save-mode-${option.value}`"
                    class="no-press text-xs px-3 py-1 rounded-md transition-colors"
                    :class="mode === option.value ? 'bg-surface text-ink font-medium shadow-sm' : 'text-ink-muted hover:text-ink'"
                    @click="setMode(option.value)"
                  >{{ option.label }}</button>
                </div>
              </div>

              <div v-if="isUpdate" class="max-w-2xl mx-auto mb-4 space-y-3" data-testid="entity-update-panel">
                <div>
                  <label class="text-xs font-medium text-gray-700 dark:text-gray-300 mb-1 block">{{ $t('entityCreate.targetLabel') }}</label>
                  <USelectMenu
                    :model-value="target || undefined"
                    :searchable="searchTargets"
                    :searchable-placeholder="$t('entityCreate.targetSearch')"
                    :placeholder="$t('entityCreate.targetPlaceholder')"
                    option-attribute="title"
                    by="id"
                    size="xs"
                    class="w-full text-xs"
                    data-testid="entity-update-target"
                    @update:model-value="pickTarget"
                  >
                    <template #label>
                      <span v-if="target" class="truncate text-ink" dir="auto">{{ target.title || target.slug }}</span>
                      <span v-else class="text-ink-subtle">{{ $t('entityCreate.targetPlaceholder') }}</span>
                    </template>
                    <template #option="{ option }">
                      <div class="flex flex-1 items-center justify-between gap-2 min-w-0" :data-testid="`entity-update-option-${option.id}`">
                        <span class="truncate text-xs" dir="auto">{{ option.title || option.slug }}</span>
                        <span class="flex-shrink-0 text-2xs text-ink-muted">{{ targetAgents(option) }}</span>
                      </div>
                    </template>
                    <template #empty>
                      <span class="text-xs text-ink-muted">{{ $t('entityCreate.targetEmpty') }}</span>
                    </template>
                  </USelectMenu>
                  <div v-if="suggestedHint" class="mt-1 text-2xs text-ink-muted" data-testid="entity-update-suggested">{{ suggestedHint }}</div>
                </div>

                <!-- What the overwrite does, before it is done: it cannot be undone. -->
                <div v-if="target" class="p-3 bg-amber-50 dark:bg-amber-950 border border-amber-200 dark:border-amber-800 rounded-lg text-xs text-amber-900 dark:text-amber-200" data-testid="entity-update-warning">
                  <div class="font-medium mb-1">{{ $t('entityCreate.updateHeading', { title: target.title || target.slug }) }}</div>
                  <div>{{ $t('entityCreate.updateBody') }}</div>
                  <ul v-if="removedColumns.length || removedParams.length" class="mt-2 list-disc ps-4 space-y-0.5">
                    <li v-if="removedColumns.length" data-testid="entity-update-removed-columns">
                      {{ $t('entityCreate.removedColumns', { columns: removedColumns.join(', ') }) }}
                    </li>
                    <li v-if="removedParams.length" data-testid="entity-update-removed-params">
                      {{ $t('entityCreate.removedParams', { params: removedParams.join(', ') }) }}
                    </li>
                  </ul>
                </div>
              </div>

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
              <EntityForm v-model="form" :show-status="canCreateEntities && !isUpdate" :show-live="!isUpdate" />
              <!-- Declared parameters travel with the saved query: show them so
                   the author knows what anyone loading the entity can set. -->
              <div v-if="declaredParams.length" class="max-w-2xl mx-auto mt-4" data-testid="entity-create-params">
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
  </UModal>

</template>

<script setup lang="ts">
import { ref, computed, watch, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { useMyFetch } from '~/composables/useMyFetch'
import { useCanAll, useCanAny } from '~/composables/usePermissions'
import EntityForm from './EntityForm.vue'

const { t } = useI18n()
const toast = useToast()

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

const modeOptions = computed<{ value: SaveMode; label: string }[]>(() => [
  { value: 'new', label: t('entityCreate.modeNew') },
  { value: 'update', label: t('entityCreate.modeUpdate') },
])

const suggestedHint = computed(() => {
  if (!target.value || !suggested.value || suggested.value.id !== target.value.id) return ''
  if (suggested.value.reason === 'same_query') return t('entityCreate.suggestedSameQuery')
  if (suggested.value.reason === 'same_title') return t('entityCreate.suggestedSameTitle')
  return ''
})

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

async function searchTargets(q: string) {
  if (!q) return targets.value
  return (await fetchTargets(q)).targets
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
    // start there. A same-named query is only preselected for the switch.
    if (suggested.value?.reason === 'same_query' && mode.value === 'new' && !target.value) {
      setMode('update')
    }
  } catch {
    targets.value = []
  }
}

function setMode(next: SaveMode) {
  if (next === mode.value) return
  errorMsg.value = ''
  if (next === 'update') {
    newDraft = { type: form.value.type, title: form.value.title, description: form.value.description }
    mode.value = 'update'
    const first = target.value
      || targets.value.find((e: any) => suggested.value && e.id === suggested.value.id)
      || null
    if (first) pickTarget(first)
  } else {
    mode.value = 'new'
    if (newDraft) form.value = { ...form.value, ...newDraft }
  }
}

// The query keeps its own name, description and type unless the user edits
// them here: a result's working title should not rename a query others load.
async function pickTarget(option: any) {
  if (!option?.id) return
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

