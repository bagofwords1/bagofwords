<template>
  <div data-testid="openapi-import" class="flex flex-col gap-4">
    <!-- Header: back + title + steps -->
    <div class="flex items-center gap-3">
      <button type="button" :aria-label="$t('data.openapiImport.back')" @click="goBack"
        class="p-1 text-gray-500 hover:text-gray-800 dark:text-gray-400 dark:hover:text-gray-200">
        <UIcon name="heroicons-chevron-left" class="w-4 h-4 rtl:rotate-180" />
      </button>
      <div class="min-w-0">
        <h3 class="text-sm font-semibold text-gray-900 dark:text-gray-100">
          {{ step === 'pick' ? $t('data.openapiImport.pickTitle') : $t('data.openapiImport.title') }}
        </h3>
        <p class="text-2xs text-ink-muted truncate">
          {{ step === 'pick' && result ? $t('data.openapiImport.pickSubtitle', { title: specLabel }) : $t('data.openapiImport.loadSubtitle') }}
        </p>
      </div>
      <div class="flex-1" />
      <div class="hidden sm:flex items-center gap-2 text-2xs text-ink-muted">
        <span :class="['w-5 h-5 rounded-full flex items-center justify-center font-semibold', step === 'load' ? 'bg-blue-600 text-white' : 'bg-green-100 text-green-700 dark:bg-green-950 dark:text-green-400']">
          <UIcon v-if="step === 'pick'" name="heroicons-check" class="w-3 h-3" /><template v-else>1</template>
        </span>
        {{ $t('data.openapiImport.stepLoad') }}
        <span class="w-6 h-px bg-gray-300 dark:bg-gray-700" />
        <span :class="['w-5 h-5 rounded-full flex items-center justify-center font-semibold', step === 'pick' ? 'bg-blue-600 text-white' : 'bg-gray-200 text-gray-600 dark:bg-gray-800 dark:text-gray-400']">2</span>
        {{ $t('data.openapiImport.stepPick') }}
      </div>
    </div>

    <!-- ═══ Step 1: load ═══ -->
    <template v-if="step === 'load'">
      <div role="tablist" class="flex gap-1 border-b border-gray-200 dark:border-gray-800">
        <button v-for="tb in tabs" :key="tb.id" type="button" role="tab" :aria-selected="tab === tb.id"
          :data-testid="`openapi-tab-${tb.id}`" @click="setTab(tb.id)"
          :class="['px-3 py-2 text-xs -mb-px border-b-2', tab === tb.id ? 'border-blue-600 text-blue-700 dark:text-blue-400 font-semibold' : 'border-transparent text-gray-600 dark:text-gray-400 hover:text-gray-800 dark:hover:text-gray-200 font-medium']">
          {{ tb.label }}
        </button>
      </div>

      <div v-if="tab === 'paste'">
        <label for="openapi-paste" class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">{{ $t('data.openapiImport.pasteLabel') }}</label>
        <textarea id="openapi-paste" dir="ltr" v-model="pasted" rows="9" spellcheck="false" data-testid="openapi-paste"
          placeholder="openapi: 3.0.3&#10;info:&#10;  title: My API&#10;paths:&#10;  /items:&#10;    get: …"
          class="w-full border border-gray-300 dark:border-gray-700 dark:bg-gray-800 dark:text-gray-100 dark:placeholder-gray-500 rounded-md px-3 py-2 text-xs font-mono focus:outline-none focus:ring-1 focus:ring-blue-500" />
      </div>

      <div v-else-if="tab === 'file'">
        <div @dragover.prevent="dragging = true" @dragleave.prevent="dragging = false" @drop.prevent="onDrop"
          :class="['border-2 border-dashed rounded-md px-4 py-8 flex flex-col items-center gap-2 text-center', dragging ? 'border-blue-400 bg-blue-50 dark:bg-blue-950' : 'border-gray-200 dark:border-gray-800']">
          <UIcon name="heroicons-arrow-up-tray" class="w-6 h-6 text-ink-muted" />
          <p class="text-xs text-gray-700 dark:text-gray-300">{{ $t('data.openapiImport.fileDrop') }}</p>
          <button type="button" @click="fileInput?.click()" class="text-xs font-medium text-blue-600 hover:text-blue-800">{{ $t('data.openapiImport.chooseFile') }}</button>
          <input ref="fileInput" type="file" accept=".json,.yaml,.yml,application/json,application/yaml,text/yaml" class="hidden" data-testid="openapi-file" @change="onFilePicked" />
          <p class="text-2xs text-ink-muted">{{ fileName ? $t('data.openapiImport.fileChosen', { name: fileName }) : $t('data.openapiImport.fileLimit') }}</p>
        </div>
      </div>

      <div v-else>
        <label for="openapi-url" class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">{{ $t('data.openapiImport.urlLabel') }}</label>
        <input id="openapi-url" dir="ltr" v-model="url" type="url" data-testid="openapi-url" placeholder="https://api.example.com/openapi.json" @keydown.enter.prevent="load"
          class="w-full border border-gray-300 dark:border-gray-700 dark:bg-gray-800 dark:text-gray-100 dark:placeholder-gray-500 rounded-md px-3 py-2 text-xs font-mono focus:outline-none focus:ring-1 focus:ring-blue-500" />
        <p class="mt-1 text-2xs text-ink-muted">{{ $t('data.openapiImport.urlHint') }}</p>
      </div>

      <div v-if="error" data-testid="openapi-error" class="text-xs px-3 py-2 rounded bg-red-50 dark:bg-red-950 text-red-700 dark:text-red-300">{{ error }}</div>

      <!-- Summary of the loaded spec -->
      <div v-if="result" data-testid="openapi-summary" class="border border-green-200 dark:border-green-900 bg-green-50 dark:bg-green-950/40 rounded-md p-3 space-y-3">
        <div class="flex items-center gap-2 flex-wrap">
          <UIcon name="heroicons-check" class="w-4 h-4 text-green-700 dark:text-green-400" />
          <span class="text-xs font-semibold text-green-900 dark:text-green-200">{{ result.title }}</span>
          <span v-if="result.version" class="text-xs text-green-800 dark:text-green-300">v{{ result.version }}</span>
          <span class="text-2xs font-semibold text-green-800 dark:text-green-300 bg-green-100 dark:bg-green-900 rounded px-1.5 py-0.5">{{ specKind }}</span>
        </div>
        <div class="grid grid-cols-2 md:grid-cols-4 gap-3">
          <div class="min-w-0">
            <div class="text-2xs uppercase tracking-wide text-green-800 dark:text-green-300">{{ $t('data.openapiImport.operations') }}</div>
            <div class="text-base font-semibold text-green-900 dark:text-green-100">{{ result.operations.length }}</div>
            <div class="text-2xs text-green-800 dark:text-green-300">{{ $t('data.openapiImport.importableCount', { importable: importableCount, unsupported: result.operations.length - importableCount }) }}</div>
          </div>
          <div class="min-w-0">
            <div class="text-2xs uppercase tracking-wide text-green-800 dark:text-green-300">{{ $t('data.openapiImport.tags') }}</div>
            <div class="text-base font-semibold text-green-900 dark:text-green-100">{{ groupedTags.length }}</div>
            <div class="text-2xs text-green-800 dark:text-green-300 truncate" :title="groupedTags.join(', ')">{{ groupedTags.slice(0, 6).join(', ') }}<template v-if="groupedTags.length > 6">, …</template></div>
          </div>
          <div class="min-w-0">
            <div class="text-2xs uppercase tracking-wide text-green-800 dark:text-green-300">{{ $t('data.openapiImport.server') }}</div>
            <div dir="ltr" class="text-xs font-medium font-mono text-green-900 dark:text-green-100 break-all rtl:text-right">{{ result.base_url || $t('data.openapiImport.serverMissing') }}</div>
          </div>
          <div class="min-w-0">
            <div class="text-2xs uppercase tracking-wide text-green-800 dark:text-green-300">{{ $t('data.openapiImport.auth') }}</div>
            <div class="text-xs font-medium text-green-900 dark:text-green-100">{{ authLabel }}</div>
            <div v-if="result.auth.headers.length" class="text-2xs text-green-800 dark:text-green-300 truncate">+ {{ result.auth.headers.join(', ') }}</div>
          </div>
        </div>
        <details v-if="result.warnings.length" class="text-2xs text-green-800 dark:text-green-300">
          <summary class="cursor-pointer">{{ $t('data.openapiImport.specNotes') }} ({{ result.warnings.length }})</summary>
          <ul class="mt-1 list-disc ps-4 space-y-0.5"><li v-for="w in result.warnings" :key="w">{{ w }}</li></ul>
        </details>
      </div>

      <div class="flex items-center justify-end gap-2 pt-1">
        <UButton color="gray" variant="ghost" size="sm" @click="emit('cancel')">{{ $t('data.openapiImport.cancel') }}</UButton>
        <UButton v-if="!result" color="blue" size="sm" data-testid="openapi-load" :loading="loading" :disabled="!canLoad" @click="load">
          {{ $t('data.openapiImport.load') }}
        </UButton>
        <UButton v-else color="blue" size="sm" data-testid="openapi-next" @click="step = 'pick'">
          {{ $t('data.openapiImport.next') }}
        </UButton>
      </div>
    </template>

    <!-- ═══ Step 2: pick ═══ -->
    <template v-else-if="result">
      <div class="flex items-center gap-2 flex-wrap">
        <div class="relative flex-1 min-w-[200px] max-w-sm">
          <UIcon name="heroicons-magnifying-glass" class="w-3.5 h-3.5 text-ink-muted absolute start-2.5 top-2.5" />
          <input v-model="query" type="search" data-testid="openapi-search" :aria-label="$t('data.openapiImport.search')" :placeholder="$t('data.openapiImport.search')"
            class="w-full border border-gray-300 dark:border-gray-700 dark:bg-gray-800 dark:text-gray-100 dark:placeholder-gray-500 rounded-md ps-8 pe-3 py-1.5 text-xs focus:outline-none focus:ring-1 focus:ring-blue-500" />
        </div>
        <span class="text-2xs text-ink-muted">{{ $t('data.openapiImport.quickSelect') }}</span>
        <button type="button" data-testid="openapi-select-gets" @click="selectWhere(o => o.endpoint.method === 'GET')" class="px-2.5 py-1 rounded-full border border-gray-300 dark:border-gray-700 text-2xs font-medium text-gray-700 dark:text-gray-300 hover:bg-gray-50 dark:hover:bg-gray-800">{{ $t('data.openapiImport.selectGets') }}</button>
        <button type="button" data-testid="openapi-select-all" @click="selectWhere(() => true)" class="px-2.5 py-1 rounded-full border border-gray-300 dark:border-gray-700 text-2xs font-medium text-gray-700 dark:text-gray-300 hover:bg-gray-50 dark:hover:bg-gray-800">{{ $t('data.openapiImport.selectAll') }}</button>
        <button type="button" data-testid="openapi-select-none" @click="selected.clear()" class="px-2.5 py-1 rounded-full border border-gray-300 dark:border-gray-700 text-2xs font-medium text-gray-700 dark:text-gray-300 hover:bg-gray-50 dark:hover:bg-gray-800">{{ $t('data.openapiImport.selectNone') }}</button>
        <div class="flex-1" />
        <span class="text-xs text-gray-700 dark:text-gray-300" data-testid="openapi-count">{{ $t('data.openapiImport.selectedCount', { count: selected.size, total: selectableCount }) }}</span>
      </div>

      <div v-if="selected.size > TOO_MANY" class="flex items-center gap-2 text-2xs px-3 py-2 rounded border border-amber-200 dark:border-amber-900 bg-amber-50 dark:bg-amber-950/40 text-amber-800 dark:text-amber-300">
        <UIcon name="heroicons-exclamation-triangle" class="w-4 h-4 shrink-0" />
        {{ $t('data.openapiImport.tooMany', { count: selected.size }) }}
      </div>

      <div class="border border-gray-200 dark:border-gray-800 rounded-md max-h-[52vh] overflow-y-auto" data-testid="openapi-list">
        <p v-if="!visibleGroups.length" class="px-4 py-6 text-center text-xs text-ink-muted">{{ $t('data.openapiImport.noMatches') }}</p>
        <div v-for="g in visibleGroups" :key="g.tag">
          <div class="sticky top-0 z-10 flex items-center gap-2 px-3 py-1.5 bg-gray-50 dark:bg-gray-900 border-b border-gray-200 dark:border-gray-800">
            <input type="checkbox" :checked="g.allSelected" :indeterminate.prop="g.someSelected && !g.allSelected" :disabled="!g.selectable.length"
              :aria-label="$t('data.openapiImport.selectGroup', { tag: g.tag })" @change="toggleGroup(g)" />
            <span class="text-2xs font-semibold uppercase tracking-wide text-gray-700 dark:text-gray-300">{{ g.tag }}</span>
            <span class="text-2xs text-ink-muted">{{ $t('data.openapiImport.groupSummary', { count: g.all.length, selected: g.selectedCount }) }}</span>
          </div>
          <label v-for="op in g.ops" :key="op.key" :data-testid="`openapi-op-${op.endpoint.name}`" :title="op.supported ? undefined : (op.unsupported_reason || undefined)"
            :class="['flex items-center gap-3 px-3 py-2 border-b border-gray-100 dark:border-gray-800 text-xs', isDisabled(op) ? 'opacity-60 cursor-not-allowed' : 'cursor-pointer hover:bg-gray-50 dark:hover:bg-gray-800/60', selected.has(op.key) ? 'bg-blue-50/60 dark:bg-blue-950/30' : '']">
            <input type="checkbox" :checked="selected.has(op.key)" :disabled="isDisabled(op)" @change="toggle(op)" />
            <span :class="['w-14 shrink-0 text-center text-2xs font-semibold font-mono rounded py-0.5', methodChipClass(op.endpoint.method)]">{{ op.endpoint.method }}</span>
            <span class="min-w-0 flex-1 grid grid-cols-1 lg:grid-cols-[minmax(0,1.1fr)_minmax(0,0.9fr)_minmax(0,1.2fr)] gap-x-3 gap-y-0.5">
              <span dir="ltr" class="font-mono text-gray-900 dark:text-gray-100 truncate rtl:text-right" :title="op.endpoint.path">{{ op.endpoint.path }}</span>
              <span dir="ltr" class="font-mono text-ink-muted truncate rtl:text-right" :title="op.endpoint.name">{{ op.endpoint.name }}</span>
              <span class="text-gray-700 dark:text-gray-300 truncate" :title="op.summary">{{ op.summary }}</span>
            </span>
            <span class="hidden md:flex flex-wrap justify-end gap-1 shrink-0 w-48 lg:w-56 min-w-0">
              <span v-if="existingKeys.has(op.key)" :class="[BADGE, 'bg-gray-100 text-gray-600 dark:bg-gray-800 dark:text-gray-400']">{{ $t('data.openapiImport.alreadyAdded') }}</span>
              <span v-else-if="!op.supported" :class="[BADGE, 'bg-gray-100 text-gray-600 dark:bg-gray-800 dark:text-gray-400']" :title="op.unsupported_reason || ''">{{ $t('data.openapiImport.unsupported', { reason: op.unsupported_reason }) }}</span>
              <span v-if="op.supported && WRITE_METHODS.includes(op.endpoint.method)" :class="[BADGE, 'bg-orange-50 text-orange-800 dark:bg-orange-950 dark:text-orange-300']">{{ $t('data.openapiImport.writeAsks') }}</span>
              <span v-if="op.name_generated" :class="[BADGE, 'bg-violet-50 text-violet-800 dark:bg-violet-950 dark:text-violet-300']">{{ $t('data.openapiImport.nameGenerated') }}</span>
              <span v-if="op.deprecated" :class="[BADGE, 'bg-amber-50 text-amber-800 dark:bg-amber-950 dark:text-amber-300']">{{ $t('data.openapiImport.deprecated') }}</span>
              <span v-if="op.warnings.length" :class="[BADGE, 'bg-amber-50 text-amber-800 dark:bg-amber-950 dark:text-amber-300']" :title="op.warnings.join('\n')">{{ $t('data.openapiImport.notes', { count: op.warnings.length }, op.warnings.length) }}</span>
            </span>
          </label>
        </div>
      </div>

      <div class="flex flex-col gap-1.5">
        <label v-if="result.base_url && result.base_url !== currentBaseUrl" class="flex items-center gap-2 text-xs text-gray-700 dark:text-gray-300">
          <input v-model="applyBaseUrl" type="checkbox" data-testid="openapi-apply-base-url" />
          <span>{{ $t('data.openapiImport.setBaseUrl', { url: result.base_url }) }}</span>
        </label>
        <label v-if="result.auth.type !== 'none' && result.auth.type !== currentAuthType" class="flex items-center gap-2 text-xs text-gray-700 dark:text-gray-300">
          <input v-model="applyAuth" type="checkbox" data-testid="openapi-apply-auth" />
          <span>{{ $t('data.openapiImport.setAuth', { type: authLabel }) }}</span>
        </label>
        <label v-if="missingHeaders.length" class="flex items-center gap-2 text-xs text-gray-700 dark:text-gray-300">
          <input v-model="applyHeaders" type="checkbox" data-testid="openapi-apply-headers" />
          <span>{{ $t('data.openapiImport.addHeaders', { names: missingHeaders.join(', ') }, missingHeaders.length) }}</span>
        </label>
      </div>

      <div class="flex items-center justify-end gap-2">
        <UButton color="gray" variant="ghost" size="sm" @click="step = 'load'">{{ $t('data.openapiImport.back') }}</UButton>
        <UButton color="blue" size="sm" data-testid="openapi-add" :disabled="!selected.size" @click="confirm">
          {{ selected.size ? $t('data.openapiImport.add', { count: selected.size }, selected.size) : $t('data.openapiImport.selectSome') }}
        </UButton>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
type AuthHint = { type: 'none' | 'bearer' | 'basic' | 'api_key' | 'oauth_app'; headers: string[]; header_name?: string; authorize_url?: string; token_url?: string; scopes?: string }
type Operation = {
  key: string
  tag: string
  operation_id: string | null
  summary: string
  deprecated: boolean
  supported: boolean
  unsupported_reason: string | null
  warnings: string[]
  name_generated: boolean
  endpoint: { name: string; method: string; path: string; description?: string; parameters?: any[] }
}
type ImportResult = {
  spec_version: string; title: string; version: string; description: string
  base_url: string | null; auth: AuthHint; operations: Operation[]; warnings: string[]
}
export type OpenAPIImportPayload = {
  endpoints: any[]
  renamed: string[]
  title: string
  base_url?: string
  auth?: AuthHint
  headers?: string[]
}

const props = defineProps<{
  existingEndpoints: { name: string; method: string; path: string }[]
  currentBaseUrl: string
  currentAuthType: string
  currentHeaderNames: string[]
}>()
const emit = defineEmits<{
  (e: 'cancel'): void
  (e: 'import', payload: OpenAPIImportPayload): void
}>()

const { t } = useI18n()
const { getErrorMessage } = useErrorMessage()

const WRITE_METHODS = ['POST', 'PUT', 'PATCH', 'DELETE']
const TOO_MANY = 30
const BADGE = 'text-2xs font-medium rounded px-1.5 py-0.5 whitespace-nowrap truncate max-w-full'
const MAX_FILE_BYTES = 10_000_000

const step = ref<'load' | 'pick'>('load')
const tab = ref<'paste' | 'file' | 'url'>('url')
const tabs = computed(() => [
  { id: 'paste' as const, label: t('data.openapiImport.tabPaste') },
  { id: 'file' as const, label: t('data.openapiImport.tabFile') },
  { id: 'url' as const, label: t('data.openapiImport.tabUrl') },
])
const pasted = ref('')
const url = ref('')
const fileText = ref('')
const fileName = ref('')
const fileInput = ref<HTMLInputElement | null>(null)
const dragging = ref(false)
const loading = ref(false)
const error = ref<string | null>(null)
const result = ref<ImportResult | null>(null)

const query = ref('')
const selected = reactive(new Set<string>())
const applyBaseUrl = ref(true)
const applyAuth = ref(true)
const applyHeaders = ref(true)

// Any edit to the source invalidates the loaded result.
watch([tab, pasted, url, fileText], () => { result.value = null; error.value = null })

const canLoad = computed(() => {
  if (tab.value === 'paste') return !!pasted.value.trim()
  if (tab.value === 'file') return !!fileText.value
  return /^https?:\/\/\S+$/i.test(url.value.trim())
})

function setTab(id: 'paste' | 'file' | 'url') { tab.value = id }

function readFile(file: File | undefined | null) {
  if (!file) return
  error.value = null
  if (file.size > MAX_FILE_BYTES) {
    error.value = t("errors['connection.openapi_too_large']", { detail: `${Math.round(file.size / 1_000_000)} MB` })
    return
  }
  const reader = new FileReader()
  reader.onload = () => { fileText.value = String(reader.result || ''); fileName.value = file.name }
  reader.readAsText(file)
}
function onFilePicked(e: Event) { readFile((e.target as HTMLInputElement).files?.[0]) }
function onDrop(e: DragEvent) { dragging.value = false; readFile(e.dataTransfer?.files?.[0]) }

async function load() {
  if (!canLoad.value || loading.value) return
  loading.value = true
  error.value = null
  const body = tab.value === 'url' ? { url: url.value.trim() } : { spec: tab.value === 'paste' ? pasted.value : fileText.value }
  try {
    const res = await useMyFetch('/connections/custom-api/openapi-import', { method: 'POST', body })
    if (res.error?.value) {
      error.value = getErrorMessage(res.error.value)
      return
    }
    result.value = res.data.value as ImportResult
    selected.clear()
    query.value = ''
  } catch (e) {
    error.value = getErrorMessage(e)
  } finally {
    loading.value = false
  }
}

function goBack() {
  if (step.value === 'pick') step.value = 'load'
  else emit('cancel')
}

const specLabel = computed(() => result.value ? [result.value.title, result.value.version && `v${result.value.version}`].filter(Boolean).join(' ') : '')
const specKind = computed(() => {
  const v = result.value?.spec_version || ''
  return v.startsWith('2') ? `Swagger ${v}` : `OpenAPI ${v}`
})
const importableCount = computed(() => result.value?.operations.filter((o) => o.supported).length || 0)

const authLabel = computed(() => {
  const a = result.value?.auth
  switch (a?.type) {
    case 'bearer': return t('data.openapiImport.authBearer')
    case 'basic': return t('data.openapiImport.authBasic')
    case 'api_key': return t('data.openapiImport.authApiKey', { header: a.header_name || 'X-API-Key' })
    case 'oauth_app': return t('data.openapiImport.authOauth')
    default: return t('data.openapiImport.authNone')
  }
})

const existingKeys = computed(() => new Set(props.existingEndpoints.map((e) => `${(e.method || 'GET').toUpperCase()} ${e.path}`)))
const missingHeaders = computed(() => {
  const have = new Set(props.currentHeaderNames.map((h) => h.toLowerCase()))
  return (result.value?.auth.headers || []).filter((h) => !have.has(h.toLowerCase()))
})

function isDisabled(op: Operation) { return !op.supported || existingKeys.value.has(op.key) }
const selectableCount = computed(() => result.value?.operations.filter((o) => !isDisabled(o)).length || 0)

const groupedTags = computed(() => [...new Set((result.value?.operations || []).map((o) => o.tag))])

function matches(op: Operation, q: string) {
  if (!q) return true
  return `${op.endpoint.method} ${op.endpoint.path} ${op.endpoint.name} ${op.summary} ${op.tag}`.toLowerCase().includes(q)
}

const visibleGroups = computed(() => {
  const q = query.value.trim().toLowerCase()
  const byTag = new Map<string, Operation[]>()
  for (const op of result.value?.operations || []) {
    if (!byTag.has(op.tag)) byTag.set(op.tag, [])
    byTag.get(op.tag)!.push(op)
  }
  const out: { tag: string; all: Operation[]; ops: Operation[]; selectable: Operation[]; selectedCount: number; allSelected: boolean; someSelected: boolean }[] = []
  for (const [tag, all] of byTag) {
    const ops = all.filter((o) => matches(o, q))
    if (!ops.length) continue
    const selectable = ops.filter((o) => !isDisabled(o))
    const selectedCount = all.filter((o) => selected.has(o.key)).length
    const selVisible = selectable.filter((o) => selected.has(o.key)).length
    out.push({ tag, all, ops, selectable, selectedCount, allSelected: selectable.length > 0 && selVisible === selectable.length, someSelected: selVisible > 0 })
  }
  return out
})

function toggle(op: Operation) {
  if (isDisabled(op)) return
  if (selected.has(op.key)) selected.delete(op.key)
  else selected.add(op.key)
}

function toggleGroup(g: { selectable: Operation[]; allSelected: boolean }) {
  const on = !g.allSelected
  for (const o of g.selectable) on ? selected.add(o.key) : selected.delete(o.key)
}

// Quick-select acts on what the search currently shows.
function selectWhere(pred: (o: Operation) => boolean) {
  selected.clear()
  for (const g of visibleGroups.value) for (const o of g.selectable) if (pred(o)) selected.add(o.key)
}

function methodChipClass(method: string): string {
  switch (method) {
    case 'GET': return 'bg-green-50 text-green-700 dark:bg-green-950 dark:text-green-400'
    case 'POST': return 'bg-blue-50 text-blue-700 dark:bg-blue-950 dark:text-blue-400'
    case 'PUT':
    case 'PATCH': return 'bg-amber-50 text-amber-700 dark:bg-amber-950 dark:text-amber-400'
    case 'DELETE': return 'bg-red-50 text-red-700 dark:bg-red-950 dark:text-red-400'
    default: return 'bg-gray-100 text-gray-600 dark:bg-gray-800 dark:text-gray-400'
  }
}

function confirm() {
  if (!result.value || !selected.size) return
  const taken = new Set(props.existingEndpoints.map((e) => e.name))
  const renamed: string[] = []
  const endpoints: any[] = []
  for (const op of result.value.operations) {
    if (!selected.has(op.key)) continue
    const ep = JSON.parse(JSON.stringify(op.endpoint))
    if (taken.has(ep.name)) {
      let i = 2
      const base = ep.name.slice(0, 60)
      while (taken.has(`${base}_${i}`)) i++
      renamed.push(`${ep.name} → ${base}_${i}`)
      ep.name = `${base}_${i}`
    }
    taken.add(ep.name)
    endpoints.push(ep)
  }
  const payload: OpenAPIImportPayload = { endpoints, renamed, title: specLabel.value }
  if (applyBaseUrl.value && result.value.base_url && result.value.base_url !== props.currentBaseUrl) payload.base_url = result.value.base_url
  if (applyAuth.value && result.value.auth.type !== 'none' && result.value.auth.type !== props.currentAuthType) payload.auth = result.value.auth
  if (applyHeaders.value && missingHeaders.value.length) payload.headers = [...missingHeaders.value]
  emit('import', payload)
}
</script>

