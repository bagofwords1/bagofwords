<template>
  <div class="-mx-5 min-h-0 overflow-y-auto border-t border-line text-sm text-ink" role="tabpanel">
    <p v-if="!hasFeature('rls')" class="p-6">{{ t('errors.license.enterprise_required') }}</p>
    <fieldset v-else :disabled="busy" class="m-0 min-w-0 border-0 px-5 py-5 sm:px-7">
      <div v-if="screen === 'catalog'" class="space-y-5">
        <header class="flex flex-wrap items-start justify-between gap-3">
          <div><h3 class="heading">{{ t('accessEditor.tables') }}</h3><p class="hint">{{ t('accessEditor.chooseTable') }}</p></div>
          <UButton color="white" icon="i-heroicons-adjustments-horizontal" @click="openMapping">{{ t('accessEditor.connectionSetup') }}</UButton>
        </header>
        <div class="overflow-hidden rounded-lg border border-line">
          <div class="flex flex-wrap items-center gap-2 border-b border-line p-3">
            <UInput v-model="search" class="min-w-48 flex-1" icon="i-heroicons-magnifying-glass" :placeholder="t('liveAccess.search')" :aria-label="t('liveAccess.search')" />
            <select v-model="filter" class="control w-auto" :aria-label="t('accessEditor.status')">
              <option v-for="s in statuses" :key="s" :value="s">{{ t('liveAccess.' + s) }} ({{ coverage?.counts[s] ?? '…' }})</option>
            </select>
            <UButton color="gray" variant="ghost" icon="i-heroicons-arrow-up-tray" @click="screen = 'import'">{{ t('accessEditor.import') }}</UButton>
          </div>
          <div v-if="draft.inventory.length" class="border-b border-line px-4 py-2"><label class="flex items-center gap-2"><input v-model="inventoryOnly" type="checkbox">{{ t('liveAccess.inventory') }}</label></div>
          <p v-if="coverage?.unresolved_total" class="p-3 text-xs">{{ t('liveAccess.missing') }} ({{ coverage.unresolved_total }}) · {{ coverage.unresolved.join(', ') }}</p>
          <div class="flex items-center gap-3 bg-surface-subtle px-4 py-2 text-xs text-ink-muted">
            <input v-if="canPublish" type="checkbox" :aria-label="t('ruleSave.selectPage')" :checked="allOnPage" :disabled="!selectablePage.length" @change="selectPage(($event.target as HTMLInputElement).checked)" />
            <span>{{ t('fabricCompany.table') }}</span>
            <UButton v-if="chosen.length" class="ms-auto" size="xs" color="white" @click="openBulk">{{ t('ruleSave.bulk', { count: chosen.length }) }}</UButton>
          </div>
          <div v-for="row in coverage?.tables" :key="row.table" class="flex items-center gap-3 border-t border-line px-4">
            <input v-if="canPublish" v-model="chosen" type="checkbox" :value="row.table" :disabled="row.table === draft.grants_table" :aria-label="row.table" />
            <button class="catalog-row min-w-0 flex-1 text-start hover:bg-surface-subtle" @click="row.table === draft.grants_table ? openMapping() : openTable(row.table)">
              <span class="truncate font-medium">{{ row.table }}</span>
              <span class="text-xs text-ink-muted">{{ row.table === draft.grants_table ? t('fabricCompany.grants_table') : t('liveAccess.' + (row.protected ? 'protected' : 'missing')) }}</span>
              <UIcon name="i-heroicons-chevron-right" class="size-4 text-ink-muted rtl:rotate-180" />
            </button>
          </div>
          <p v-if="coverage && !coverage.tables.length" class="p-5 text-ink-muted">{{ t('accessEditor.noTables') }}</p>
        </div>
        <div class="flex items-center justify-between gap-2">
          <div class="flex gap-2">
            <UButton v-if="offset" color="white" @click="offset -= pageSize">{{ t('liveAccess.previous') }}</UButton>
            <UButton v-if="coverage && offset + pageSize < coverage.counts[filter]" color="white" @click="offset += pageSize">{{ t('liveAccess.next') }}</UButton>
          </div>
        </div>
      </div>
      <template v-else>
        <button class="mb-3 inline-flex items-center gap-1 text-xs text-ink-muted hover:text-ink" @click="screen = 'catalog'">
          <UIcon name="i-heroicons-arrow-left" class="size-3.5 rtl:rotate-180" />{{ t('accessEditor.tables') }}
        </button>
        <template v-if="screen === 'editor'">
          <h3 class="heading flex items-center gap-2"><UIcon name="i-heroicons-table-cells" class="size-5 text-ink-muted" />{{ selected }}</h3>
          <div class="mt-4 grid gap-5 md:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
            <section class="min-w-0">
              <div class="inline-flex rounded-lg bg-surface-muted p-1">
                <button v-for="mode in modes" :key="mode" :aria-pressed="tab === mode" class="rounded-md px-3 py-1.5 text-xs font-medium" :class="tab === mode ? 'bg-surface text-ink shadow-sm' : 'text-ink-muted'" @click="tab = mode">{{ t('accessEditor.' + mode) }}</button>
              </div>
              <div v-if="!rule" class="mt-4"><UButton @click="addRule">{{ t('fabricCompany.add') }}</UButton></div>
              <div v-else-if="tab === 'rows'" class="mt-4 space-y-4">
                <label class="label">{{ t('grantMapping.target') }}<select v-if="physicalColumns.length" v-model="rule.company_column" class="control"><option disabled value="">{{ t('grantMapping.chooseColumn') }}</option><option v-for="name in [...new Set([rule.company_column, ...physicalColumns].filter(Boolean))]" :key="name" :value="name">{{ name }}</option></select><input v-else v-model.trim="rule.company_column" class="control" /><span class="field-hint">{{ t('samplePreview.filterHelp') }}</span></label>
                <label class="label">{{ t('accessEditor.grantVia') }}
                  <select :value="rule.row_attribute != null ? 'property' : 'table'" class="control" @change="setRowMode(($event.target as HTMLSelectElement).value)">
                    <option value="table">{{ t('fabricCompany.grants_table') }}</option><option value="property">{{ t('accessEditor.property') }}</option>
                  </select>
                </label>
                <template v-if="rule.row_attribute == null">
                  <label v-if="draft.source_column" class="label">{{ t('grantMapping.resourceTypeValue') }}<input v-model.trim="rule.source" class="control" /></label>
                  <p v-if="issue && mappingIssue" role="alert" class="text-sm text-amber-700">{{ issue }}</p>
                  <button class="flex max-w-full items-center gap-1.5 text-xs text-ink-muted underline" @click="openMapping"><UIcon name="i-heroicons-link" class="size-3.5" />{{ draft.grants_table || t('accessEditor.connectionSetup') }}</button>
                </template>
                <label v-else class="label">{{ t('accessEditor.property') }}<select v-model="rule.row_attribute" class="control"><option v-for="prop in propertyOptions(rule.row_attribute)" :key="prop" :value="prop">{{ propertyLabel(prop) }}</option></select></label>
              </div>
              <div v-else class="mt-4 space-y-3">
                <label class="flex items-center gap-2 font-medium"><input type="checkbox" :checked="rule.columns != null" @change="toggleColumns(($event.target as HTMLInputElement).checked)" />{{ t('liveAccess.restrict') }}</label>
                <p class="hint">{{ t(rule.columns == null ? 'accessEditor.allColumns' : 'accessEditor.selectedColumns') }}</p>
                <template v-if="rule.columns != null">
                  <UInput v-if="columnChoices.length > editorPageSize" v-model="editorSearch" icon="i-heroicons-magnifying-glass" :placeholder="t('accessEditor.columnName')" :aria-label="t('accessEditor.columnName')" />
                  <div v-for="column in editorPage" :key="column" class="rounded-lg border border-line p-3">
                    <label class="flex items-center gap-2 font-medium"><input type="checkbox" :checked="Object.hasOwn(rule.columns, column)" @change="setVisible(column, ($event.target as HTMLInputElement).checked)" />{{ column }}</label>
                    <div v-if="Object.hasOwn(rule.columns, column)" class="mt-2 space-y-2">
                      <select class="control" :aria-label="t('accessEditor.audience')" :value="rule.columns[column] == null ? 'all' : 'match'" @change="setAudience(column, ($event.target as HTMLSelectElement).value)">
                        <option value="all">{{ t('accessEditor.everyReader') }}</option><option value="match">{{ t('accessEditor.match') }}</option>
                      </select>
                      <div v-if="rule.columns[column] != null" class="grid gap-2 sm:grid-cols-2">
                        <label class="label">{{ t('accessEditor.property') }}<select class="control" :value="matchFor(column).source" @change="setMatch(column, 'source', ($event.target as HTMLSelectElement).value)"><option v-for="prop in propertyOptions(matchFor(column).source)" :key="prop" :value="prop">{{ propertyLabel(prop) }}</option></select></label>
                        <label class="label">{{ t('accessEditor.values') }}<input class="control" :value="matchFor(column).values.join(', ')" @change="setMatch(column, 'values', ($event.target as HTMLInputElement).value)" /></label>
                      </div>
                    </div>
                  </div>
                  <div v-if="editorMatches.length > editorPageSize" class="flex gap-2">
                    <UButton size="xs" color="white" :disabled="editorOffset === 0" @click="editorOffset -= editorPageSize">{{ t('common.previous') }}</UButton>
                    <UButton size="xs" color="white" :disabled="editorOffset + editorPageSize >= editorMatches.length" @click="editorOffset += editorPageSize">{{ t('common.next') }}</UButton>
                  </div>
                  <form v-if="!physicalColumns.length" class="flex items-center gap-2" @submit.prevent="addColumn"><input v-model.trim="newColumn" class="control" :placeholder="t('accessEditor.columnName')" :aria-label="t('accessEditor.columnName')" /><UButton type="submit" color="white" :disabled="!newColumn">{{ t('accessEditor.add') }}</UButton></form>
                </template>
              </div>
              <div class="mt-5 flex items-center justify-between gap-2 border-t border-line pt-3">

                <UButton v-if="rule && draft.tables.length > 1" color="gray" variant="ghost" size="xs" @click="removeRule">{{ t('accessEditor.removeRule') }}</UButton>
              </div>
            </section>
            <aside class="min-w-0 self-start rounded-lg border border-line bg-surface-subtle p-4">
              <h4 class="flex items-center gap-2 font-semibold"><UIcon name="i-heroicons-eye" class="size-4 text-ink-muted" />{{ t('accessEditor.previewAs') }}</h4>
              <p class="hint">{{ t('ruleSave.preview') }}</p>
              <div class="mt-3 space-y-2">
                <USelectMenu v-if="canChooseMember" v-model="reader" searchable :options="memberOptions" option-attribute="label" value-attribute="value" :aria-label="t('accessEditor.previewAs')" />
                <UButton size="xs" color="white" :loading="previewing" :disabled="busy || !rule" @click="preview()">{{ t('accessEditor.runPreview') }}</UButton>
                <template v-if="sample">
                  <p class="text-xs font-medium text-ink" role="status">{{ t('samplePreview.summary', { member: readerLabel, rows: sample.data.length, columns: sample.visible_column_count }) }}</p>
                  <form class="space-y-1.5 border-t border-line pt-2" @submit.prevent="preview(columnSearch.trim())">
                    <label class="label">{{ t('samplePreview.checkColumn') }}
                      <input v-model="columnSearch" type="search" list="sample-column-matches" class="control" :placeholder="t('accessEditor.columnName')" />
                    </label>
                    <datalist id="sample-column-matches"><option v-for="name in columnMatches" :key="name" :value="name" /></datalist>
                    <UButton type="submit" size="xs" color="white" :disabled="busy || !columnSearch.trim()">{{ t('samplePreview.check') }}</UButton>
                  </form>
                  <p v-if="sample.checked_visible != null" class="text-xs font-medium" role="status">{{ t(sample.checked_visible ? 'samplePreview.visible' : 'samplePreview.hidden', { column: lastChecked, member: readerLabel }) }}</p>
                  <p v-if="sample.access_status !== 'rows'" class="hint">{{ t(sample.access_status === 'no_columns' ? 'samplePreview.noColumns' : 'liveAccess.' + sample.access_status) }}</p>
                  <div v-if="sample.data.length" class="max-h-48 overflow-auto rounded border border-line bg-surface p-2 text-xs">
                    <table class="w-full"><thead class="sticky top-0 bg-surface"><tr><th v-for="col in sample.columns" :key="col">{{ col }}</th></tr></thead><tbody><tr v-for="(row,j) in sample.data" :key="j"><td v-for="(cell,k) in row" :key="k" class="max-w-40 truncate" :title="String(cell ?? '')">{{ cell }}</td></tr></tbody></table>
                  </div>
                </template>
              </div>
            </aside>
          </div>
        </template>
        <section v-if="screen === 'mapping'" class="space-y-4">
          <div><h3 class="heading">{{ t('accessEditor.connectionSetup') }}</h3><p class="hint">{{ t('samplePreview.mappingHelp') }}</p></div>
          <div class="grid max-w-2xl gap-4 sm:grid-cols-2">
            <label class="label">{{ t('liveAccess.identity') }}<select v-model="draft.reader_source" class="control"><option value="entra">Microsoft Entra</option><option value="verified_email">{{ t('liveAccess.email') }}</option></select></label>
            <label v-if="draft.reader_source === 'entra'" class="label">{{ t('fabricCompany.tenant_id') }}<input v-model.trim="draft.tenant_id" class="control" /></label>
          </div>
          <div class="max-w-2xl space-y-3 border-t border-line pt-4">
            <label class="label">{{ t('fabricCompany.grants_table') }}<input v-model.trim="draft.grants_table" list="grant-tables" class="control" @input="searchGrantTables" /></label>
            <datalist id="grant-tables"><option v-for="name in grantTables" :key="name" :value="name" /></datalist>
            <div class="grid gap-3 sm:grid-cols-2">
              <label class="label">{{ t('grantMapping.principal') }}
                <select v-model="draft.grant_principal" class="control" :aria-label="t('grantMapping.principal')"><option v-for="prop in propertyOptions(draft.grant_principal)" :key="prop" :value="prop">{{ propertyLabel(prop) }}</option></select>
              </label>
              <label class="label">{{ t('grantMapping.principalColumn') }}<input v-model.trim="draft.employee_column" class="control" list="grant-columns" /></label>
              <label class="label">{{ t('grantMapping.valueColumn') }}<input v-model.trim="draft.company_column" class="control" list="grant-columns" /></label>
            </div>
            <label class="flex items-center gap-2"><input type="checkbox" :checked="draft.source_column != null" @change="toggleResourceType(($event.target as HTMLInputElement).checked)" />{{ t('grantMapping.useType') }}</label>
            <label v-if="draft.source_column != null" class="label">{{ t('grantMapping.typeColumn') }}<input v-model.trim="draft.source_column" class="control" list="grant-columns" /></label>
            <datalist id="grant-columns"><option v-for="name in grantColumns" :key="name" :value="name" /></datalist>
          </div>
          <UButton color="white" @click="screen = mappingReturn">{{ t('accessEditor.applySetup') }}</UButton>
        </section>
        <section v-if="screen === 'import'" class="max-w-xl space-y-3"><h3 class="heading">{{ t('liveAccess.bulk') }}</h3><label class="label">{{ t(draft.source_column ? 'grantMapping.importTyped' : 'grantMapping.importSimple') }}<textarea v-model="bulkText" class="control" rows="5" /></label><UButton @click="applyBulk">{{ t('accessEditor.add') }}</UButton></section>
        <section v-if="screen === 'bulk'" class="space-y-4">
          <h3 class="heading">{{ t('ruleSave.bulk', { count: bulkRows.length }) }}</h3>
          <label class="label">{{ t('grantMapping.target') }}<input v-model.trim="bulkKey" class="control" /></label>
          <label class="label">{{ t('accessEditor.grantVia') }}
            <select v-model="bulkProperty" class="control"><option value="">{{ t('fabricCompany.grants_table') }}</option><option v-for="prop in propertyOptions('user.email')" :key="prop" :value="prop">{{ propertyLabel(prop) }}</option></select>
          </label>
          <div v-for="entry in bulkRows" :key="entry.table" class="grid gap-2 border-t border-line py-2 sm:grid-cols-3">
            <span class="self-center break-all font-medium">{{ entry.table }}</span>
            <label class="label">{{ t('grantMapping.target') }}<input v-model.trim="entry.key" class="control" :placeholder="bulkKey" :list="'bulk-fields-' + entry.table" @focus="suggestColumns(entry.table)" /><datalist :id="'bulk-fields-' + entry.table"><option v-for="field in bulkColumns[entry.table]" :key="field" :value="field" /></datalist></label>
            <label v-if="!bulkProperty && draft.source_column" class="label">{{ t('grantMapping.resourceTypeValue') }}<input v-model.trim="entry.source" class="control" /></label>
          </div>
        </section>
      </template>
      <div v-if="issue && !(mappingIssue && screen === 'editor' && rule && tab === 'rows' && !rule.row_attribute)" role="alert" class="mt-3 rounded border border-amber-300 px-3 py-2 text-sm">
        {{ issue }} <button v-if="mappingIssue && screen !== 'mapping'" class="underline" @click="openMapping">{{ t('accessEditor.connectionSetup') }}</button>
      </div>
      <div v-if="screen !== 'import' && canPublish && (changed || screen === 'bulk')" class="mt-4 space-y-2 border-t border-line pt-3">
        <p v-if="!coverage?.active" class="hint">{{ t('liveAccess.impact') }}</p>
        <div class="flex items-center gap-3"><UButton :disabled="busy || loadFailed || !revision || !coverage?.activation_enabled" @click="save">{{ t('common.save') }}</UButton>
          <span class="text-xs text-ink-muted">{{ t('ruleSave.unsaved') }}</span></div>
      </div>
      <p v-if="message" role="status" class="mt-3 text-sm">{{ message }}</p>
    </fieldset>
  </div>
</template>
<script setup lang="ts">
import { useEnterprise } from '~/ee/composables/useEnterprise'
import { useCan } from '~/composables/usePermissions'

type Screen = 'catalog' | 'editor' | 'mapping' | 'bulk' | 'import'
type Match = { source: string, values: string[] }
type Rule = {
  table: string, company_column: string, source: string | null, row_attribute: string | null,
  columns: Record<string, null | string[] | Match> | null
}
const statuses = ['all', 'protected', 'missing'] as const
type Status = typeof statuses[number]
type Coverage = {
  counts: Record<Status, number>, properties: string[], active: boolean, activation_enabled: boolean,
  unresolved_total: number, unresolved: string[], tables: {table: string, protected: boolean}[]
}
type Sample = { columns: string[], data: unknown[][], access_status: string, visible_column_count: number, checked_visible: boolean | null }

const props = defineProps<{ connectionId: string }>()
const root = '/connections/' + encodeURIComponent(props.connectionId) + '/company-policy'
const { hasFeature } = useEnterprise()
const { organization } = useOrganization()
const canChooseMember = computed(() => useCan('full_admin_access'))
const { t } = useI18n()
const screen = ref<Screen>('catalog')
const mappingReturn = ref<Screen>('catalog')
const modes = ['rows', 'columns'] as const
const tab = ref<typeof modes[number]>('rows')
const draft = reactive({
  grant_principal: 'user.email', reader_source: 'verified_email', tenant_id: null as string | null, grants_table: null as string | null,
  employee_column: null as string | null, company_column: null as string | null, source_column: null as string | null,
  inventory: [] as string[], tables: [] as Rule[]
})
const coverage = ref<Coverage | null>(null)
const filter = ref<Status>('all'), search = ref(''), offset = ref(0), inventoryOnly = ref(false)
const pageSize = 12
const selected = ref(''), physicalColumns = ref<string[]>([]), grantColumns = ref<string[]>([])
const grantTables = ref<string[]>([]), newColumn = ref(''), bulkText = ref('')
const rule = computed(() => draft.tables.find(row => row.table === selected.value))
const columnChoices = computed(() => [...new Set([...physicalColumns.value, ...Object.keys(rule.value?.columns || {})])])
const editorPageSize = 12
const editorSearch = ref(''), editorOffset = ref(0)
const editorMatches = computed(() => columnChoices.value.filter(name => name.toLowerCase().includes(editorSearch.value.trim().toLowerCase())))
const editorPage = computed(() => editorMatches.value.slice(editorOffset.value, editorOffset.value + editorPageSize))
watch(editorSearch, () => { editorOffset.value = 0 })
const revision = ref(''), unpublished = ref(false), issue = ref(''), mappingIssue = ref(false)
const canPublish = computed(() => useCan('manage_connections'))
const chosen = ref<string[]>([])
const bulkKey = ref(''), bulkProperty = ref('')
const bulkColumns = ref<Record<string, string[]>>({})
async function suggestColumns(table: string) {
  if (!bulkColumns.value[table]) bulkColumns.value[table] = await loadColumns(table)
}
const bulkRows = ref<{table: string, key: string, source: string}[]>([])
const selectablePage = computed(() => (coverage.value?.tables || []).map(r => r.table).filter(n => n !== draft.grants_table))
const allOnPage = computed(() => selectablePage.value.length > 0 && selectablePage.value.every(n => chosen.value.includes(n)))
function selectPage(on: boolean) {
  chosen.value = on ? [...new Set([...chosen.value, ...selectablePage.value])] : chosen.value.filter(n => !selectablePage.value.includes(n))
}
function openBulk() {
  bulkProperty.value = ''
  const configured = new Set(draft.tables.filter(row => chosen.value.includes(row.table)).map(row => row.company_column).filter(Boolean))
  bulkKey.value = configured.size === 1 ? [...configured][0] : (draft.company_column || '')
  bulkRows.value = chosen.value.map(table => {
    const existing = draft.tables.find(r => r.table === table)
    const key = existing?.company_column || ''
    return {table, key: key === bulkKey.value ? '' : key, source: existing?.source || table.split('.').pop()!}
  })
  screen.value = 'bulk'
}
const message = ref(''), busy = ref(false), loadFailed = ref(false), savedText = ref('')
const saved = computed(() => savedText.value === JSON.stringify(draft))
const changed = computed(() => !!revision.value && (!saved.value || unpublished.value))
const self = '__current_reader__'
const reader = ref(self)
const sample = ref<Sample | null>(null)
const { data: signedInUser } = useAuth()
const readerLabel = computed(() => reader.value === self ? (signedInUser.value?.email || t('accessEditor.myself')) : reader.value)
const columnSearch = ref('')
const lastChecked = ref('')
const columnMatches = computed(() => {
  const term = columnSearch.value.trim().toLowerCase()
  return columnChoices.value.filter(name => name.toLowerCase().includes(term)).slice(0, 12)
})
const previewing = ref(false)
const members = ref<{email: string, name?: string}[]>([])
const memberOptions = computed(() => [
  {value: self, label: t('accessEditor.myself')},
  ...members.value.map(member => ({value: member.email, label: member.name ? member.name + ' · ' + member.email : member.email}))
])
let previewRevision = 0
function clearPreview() {
  previewRevision++
  columnSearch.value = ''
  lastChecked.value = ''
  sample.value = null
}
let generation = 0
async function loadCoverage(query: Record<string, unknown>) {
  const {data, error} = await useMyFetch(root + '/coverage', {query})
  if (error.value) throw Error()
  return data.value as Coverage
}
async function refresh() {
  const id = ++generation
  try {
    const result = await loadCoverage({search: search.value, status: filter.value, inventory_only: inventoryOnly.value, offset: offset.value, limit: pageSize})
    if (id === generation) {
      coverage.value = result
    }
  } catch {
    if (id === generation) { coverage.value = null; message.value = t('ruleSave.failed') }
  }
}
async function loadColumns(table: string) {
  if (!table) return []
  const {data, error} = await useMyFetch(root + '/columns', {query: {table}})
  return error.value ? [] : data.value as string[]
}
async function searchGrantTables() {
  const term = draft.grants_table || ''
  const result = await loadCoverage({search: term, limit: 30})
  if (term === (draft.grants_table || '')) grantTables.value = result.tables.map(row => row.table)
}
watch([search, filter, inventoryOnly], () => { offset.value = 0; refresh() })
watch(offset, refresh)
watch(draft, () => { clearPreview(); message.value = ''; issue.value = ''; mappingIssue.value = false }, {deep: true, flush: 'sync'})
watch(() => draft.grants_table, async name => {
  grantColumns.value = []
  const cols = await loadColumns(name || '')
  if (name === draft.grants_table) grantColumns.value = cols
})
watch(reader, clearPreview, {flush: 'sync'})
watch(() => hasFeature('rls'), async enabled => {
  if (!enabled) return
  try {
    const {data, error} = await useMyFetch(root)
    if (error.value) throw Error()
    const state = data.value as {policy: typeof draft | null, revision: string, unpublished: boolean}
    if (state.policy) Object.assign(draft, state.policy)
    savedText.value = JSON.stringify(draft)
    revision.value = state.revision
    unpublished.value = state.unpublished
    await refresh()
    if (canChooseMember.value && organization.value?.id) {
      const result = await useMyFetch('/organizations/' + organization.value.id + '/members')
      if (Array.isArray(result.data.value)) members.value = result.data.value.filter(member => member.email)
    }
  } catch { loadFailed.value = true; message.value = t('ruleSave.failed') }
}, {immediate: true})
function propertyOptions(current: string) {
  return [...new Set([current, ...(coverage.value?.properties || [])])].filter(Boolean)
}
function propertyLabel(source: string) {
  const labels: Record<string, string> = {'user.email': 'auth.email', groups: 'quotaPolicies.groups', roles: 'quotaPolicies.roles'}
  return labels[source] ? t(labels[source]) : source
}
async function openTable(name: string) {
  selected.value = name
  screen.value = 'editor'
  tab.value = 'rows'
  editorSearch.value = ''
  editorOffset.value = 0
  newColumn.value = ''
  message.value = ''
  clearPreview()
  physicalColumns.value = []
  const cols = await loadColumns(name)
  if (selected.value === name) physicalColumns.value = cols
}
function addRule() {
  if (!rule.value) draft.tables.push({
    table: selected.value, company_column: '', columns: null, row_attribute: null,
    source: draft.source_column ? selected.value.split('.').pop()! : null
  })
}
function removeRule() {
  draft.tables = draft.tables.filter(row => row.table !== selected.value)
}
function setRowMode(mode: string) {
  if (!rule.value) return
  rule.value.row_attribute = mode === 'property' ? 'user.email' : null
  rule.value.source = mode === 'table' && draft.source_column ? selected.value.split('.').pop()! : null
}
function toggleResourceType(enabled: boolean) {
  draft.source_column = enabled ? '' : null
  for (const row of draft.tables) {
    if (!row.row_attribute) row.source = enabled ? row.table.split('.').pop()! : null
  }
}
function toggleColumns(on: boolean) {
  if (rule.value) rule.value.columns = on ? {} : null
}
function setVisible(name: string, visible: boolean) {
  const cols = rule.value?.columns
  if (!cols) return
  if (visible) cols[name] = null
  else delete cols[name]
}
function setAudience(name: string, mode: string) {
  if (rule.value?.columns) rule.value.columns[name] = mode === 'all' ? null : {source: 'roles', values: []}
}
function matchFor(name: string): Match {
  const match = rule.value?.columns?.[name]
  return Array.isArray(match) ? {source: 'user.email', values: match} : match || {source: 'roles', values: []}
}
function setMatch(name: string, field: 'values' | 'source', value: string) {
  if (!rule.value?.columns) return
  const match = matchFor(name)
  rule.value.columns[name] = field === 'values'
    ? {...match, values: value.split(',').map(v => v.trim()).filter(Boolean)}
    : {...match, source: value.trim()}
}
function addColumn() {
  if (!newColumn.value || !rule.value?.columns) return
  if (!Object.hasOwn(rule.value.columns, newColumn.value)) setVisible(newColumn.value, true)
  newColumn.value = ''
}
function openMapping() {
  if (screen.value !== 'mapping') mappingReturn.value = screen.value
  screen.value = 'mapping'
  searchGrantTables().catch(() => { message.value = t('ruleSave.failed') })
}
function applyBulk() {
  const entries = bulkText.value.split('\n').map(line => line.trim()).filter(Boolean).map(line => line.split(',').map(v => v.trim()))
  if (!entries.length || entries.some(v => ![1, draft.source_column ? 3 : 2].includes(v.length) || v.some(field => !field))) {
    message.value = t(draft.source_column ? 'grantMapping.importTyped' : 'grantMapping.importSimple')
    return
  }
  for (const [table, key, source] of entries) {
    if (!draft.inventory.includes(table)) draft.inventory.push(table)
    if (key && !draft.tables.some(r => r.table === table)) draft.tables.push({table, company_column: key, source: source || null, row_attribute: null, columns: null})
  }
  bulkText.value = ''
  screen.value = 'catalog'
}
function validateForm() {
  mappingIssue.value = false
  if (draft.tables.some(row => !row.row_attribute) && (!draft.grants_table || !draft.employee_column || !draft.company_column)) {
    mappingIssue.value = true
    return t('ruleSave.mapping')
  }
  for (const row of draft.tables) {
    if (!row.company_column) return row.table + ' · ' + t('grantMapping.chooseColumn')
    if (row.table.toLowerCase() === draft.grants_table?.toLowerCase()) return row.table + ' · ' + t('ruleSave.grantConflict')
    if (!row.row_attribute && draft.source_column && !row.source) return row.table + ' · ' + t('grantMapping.resourceTypeValue')
  }
  return ''
}
function errorText(error: any) {
  const detail = error?.data?.detail || error?.response?._data?.detail
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) return detail.map(e => [e.loc?.slice(1).join('.'), e.msg].filter(Boolean).join(' — ')).join(' · ')
  return t('ruleSave.failed')
}
async function save() {
  if (busy.value || !canPublish.value) return
  if (screen.value === 'bulk') {
    const missing = bulkRows.value.find(entry => !(entry.key || bulkKey.value))
    if (missing) { issue.value = missing.table + ' · ' + t('grantMapping.chooseColumn'); return }
    for (const entry of bulkRows.value) {
      let row = draft.tables.find(r => r.table === entry.table)
      if (!row) {
        row = {table: entry.table, company_column: '', columns: null, row_attribute: null, source: null}
        draft.tables.push(row)
      }
      row.company_column = entry.key || bulkKey.value
      row.row_attribute = bulkProperty.value || null
      row.source = !row.row_attribute && draft.source_column ? entry.source : null
    }
  }
  issue.value = validateForm()
  if (issue.value) return
  busy.value = true
  try {
    const {data, error} = await useMyFetch(root, {method: 'PUT', query: {revision: revision.value}, body: JSON.parse(JSON.stringify(draft))})
    if (error.value || !data.value) { issue.value = errorText(error.value); return }
    const result = data.value as {policy: typeof draft, revision: string}
    revision.value = result.revision
    Object.assign(draft, result.policy)
    savedText.value = JSON.stringify(draft)
    unpublished.value = false
    chosen.value = []
    screen.value = 'catalog'
    message.value = t('ruleSave.live')
    await refresh()
  } catch (err) { issue.value = errorText(err) }
  finally { busy.value = false }
}
async function preview(checkedColumn = '') {
  const table = selected.value, email = reader.value, version = savedText.value
  const revision = ++previewRevision
  busy.value = true
  previewing.value = true
  if (!checkedColumn) columnSearch.value = ''
  try {
    issue.value = validateForm()
    if (issue.value) return
    const {data, error} = await useMyFetch(root + '/preview', {method: 'POST', body: draft, query: {table, member_email: email === self ? undefined : email, checked_column: checkedColumn || undefined}})
    if (error.value || !data.value) throw Error()
    if (revision === previewRevision && table === selected.value && email === reader.value && version === savedText.value) {
      sample.value = data.value as Sample
      lastChecked.value = checkedColumn
    }
  } catch {
    if (revision === previewRevision) {
      sample.value = null
      message.value = t('grantMapping.previewError')
    }
  }
  finally { busy.value = false; previewing.value = false }
}
</script>
<style scoped>
.heading { @apply text-lg font-semibold tracking-tight text-ink; }
.hint { @apply mt-1 text-xs leading-5 text-ink-muted; }
.field-hint { @apply text-xs font-normal leading-5 text-ink-muted; }
.label { @apply flex min-w-0 flex-col gap-1.5 text-xs font-medium text-ink-2; }
.control { @apply min-w-0 rounded-md border border-line-strong bg-surface px-2.5 py-1.5 text-sm font-normal text-ink focus:border-primary-500 focus:outline-none focus:ring-1 focus:ring-primary-500; }
.catalog-row { @apply grid grid-cols-[minmax(0,1fr)_minmax(7rem,30%)_1rem] items-center gap-2 px-4 py-3; }
th, td { @apply border-b border-line p-1.5 text-start; }
</style>
