<!--
  One query's detail view: header + workflow actions + parameter bar + the
  visual/data/code tabs.

  Extracted from the old standalone /queries/<id> page when the catalog moved
  into the /agents knowledge tree, so the tree's right pane and the deep-link
  route render the same thing instead of drifting into two detail views. The
  host supplies the id and listens for `changed` / `deleted` to keep its own
  list in step.
-->
<template>
  <div class="py-6">
    <div class="max-w-3xl mx-auto px-4">
      <div class="mb-5">
        <div class="flex items-start gap-3">
          <div class="min-w-0 flex-1">
            <div class="flex items-center gap-2 mb-1">
              <span
                class="text-2xs px-1.5 py-0.5 rounded border"
                :class="detail?.type === 'metric'
                  ? 'text-emerald-700 dark:text-emerald-300 border-emerald-200 dark:border-emerald-500/30 bg-emerald-50 dark:bg-emerald-500/15'
                  : 'text-blue-700 dark:text-blue-300 border-blue-200 dark:border-blue-500/30 bg-blue-50 dark:bg-blue-500/15'"
              >{{ (detail?.type || '').toUpperCase() }}</span>
              <span
                v-if="paramSpecs.length"
                class="text-2xs px-1.5 py-0.5 rounded border text-gray-600 dark:text-gray-300 border-gray-200 dark:border-gray-700 bg-gray-50 dark:bg-gray-900 inline-flex items-center gap-1"
                data-testid="entity-parameterized-badge"
              ><Icon name="heroicons:adjustments-horizontal" class="w-3 h-3" />{{ $t('queries.detail.parameterizedBadge') }}</span>

              <!-- Green check badge for approved/published entities -->
              <Icon
                v-if="entityType === 'global'"
                name="heroicons:check-badge"
                class="w-4 h-4 text-green-600"
                :title="$t('queries.detail.approvedTitle')"
              />

              <!-- Entity workflow status badge -->
              <span
                v-if="entityType === 'draft'"
                class="text-2xs px-1.5 py-0.5 rounded border text-gray-700 dark:text-gray-300 border-gray-200 dark:border-gray-700 bg-gray-50 dark:bg-gray-900"
              >{{ $t('queries.draftBadge') }}</span>
              <span
                v-else-if="entityType === 'private'"
                class="text-2xs px-1.5 py-0.5 rounded border text-gray-700 dark:text-gray-300 border-gray-200 dark:border-gray-700 bg-gray-50 dark:bg-gray-900"
              >{{ $t('queries.draftBadge') }}</span>
              <span
                v-else-if="entityType === 'suggested'"
                class="text-2xs px-1.5 py-0.5 rounded border text-amber-700 dark:text-amber-300 border-amber-200 dark:border-amber-500/30 bg-amber-50 dark:bg-amber-500/15"
              >{{ $t('queries.suggestedBadge') }}</span>
            </div>
            <h1 v-text-dir class="text-lg font-semibold text-gray-900 dark:text-white">{{ detail?.title || detail?.slug }}</h1>
            <div v-text-dir.align class="text-xs text-gray-600 dark:text-gray-400 mt-1">{{ detail?.description || '—' }}</div>
            <!-- Data source icons under description -->
            <div v-if="detail?.data_sources?.length" class="mt-2 flex items-center gap-1.5">
              <img
                v-for="ds in (detail?.data_sources || [])"
                :key="ds.id"
                :src="dataSourceIcon(ds.type)"
                :alt="ds.type"
                class="w-5 h-5 rounded border border-gray-100 dark:border-gray-800 bg-surface object-contain p-0.5"
                @error="(e: any) => e.target && (e.target.style.visibility = 'hidden')"
              />
            </div>
          </div>
          <div class="flex-shrink-0 ms-auto flex items-center gap-2">
            <button v-if="canDeleteEntities" class="text-2xs px-2 py-0.5 rounded border border-red-300 dark:border-red-500/40 bg-red-50 dark:bg-red-950 text-red-700 dark:text-red-300 hover:bg-red-100 dark:hover:bg-red-900/50" @click="deleteEntity" :disabled="deleting">
              <span v-if="deleting">{{ $t('queries.detail.deletingInProgress') }}</span>
              <span v-else>{{ $t('queries.detail.deleteAction') }}</span>
            </button>
            <button v-if="canUpdateEntities" class="text-2xs px-2 py-0.5 rounded border border-gray-200 dark:border-gray-700 hover:bg-gray-50 dark:hover:bg-gray-800" @click="openEdit = true">
              {{ $t('queries.detail.editAction') }}
            </button>
          </div>
        </div>

        <div class="mt-3 flex items-center gap-2 flex-wrap">
          <div v-if="viewType" class="text-2xs text-gray-500 dark:text-gray-400 px-1.5 py-0.5 bg-gray-50 dark:bg-gray-900 border border-gray-100 dark:border-gray-800 rounded">{{ viewType }}</div>
          <div v-if="detail?.data?.info?.total_rows !== undefined" class="text-2xs text-ink-muted">{{ $t('queries.detail.rowsLabel', { n: formatCount(detail?.data?.info?.total_rows) }) }}</div>
          <div v-if="detail?.data?.info?.total_columns !== undefined" class="text-2xs text-ink-muted">{{ $t('queries.detail.columnsLabel', { n: formatCount(detail?.data?.info?.total_columns) }) }}</div>
          <div v-if="detail?.last_refreshed_at" class="text-2xs text-ink-muted">{{ $t('queries.detail.refreshedLabel', { when: timeAgo(detail?.last_refreshed_at as any) }) }}</div>
          <!-- Live query: run whenever it is read (backend app/services/entity_live.py). -->
          <span
            v-if="detail?.auto_refresh_enabled"
            class="inline-flex items-center gap-1 text-2xs px-1.5 py-0.5 rounded border border-green-200 dark:border-green-500/40 bg-green-50 dark:bg-green-950 text-green-700 dark:text-green-300"
            :title="$t('queries.detail.liveBadgeTitle')"
            data-testid="entity-live-badge"
          >
            <span class="w-1.5 h-1.5 rounded-full bg-green-500" :class="{ 'animate-pulse': liveRefreshing }" />{{ $t('queries.detail.liveBadge') }}
          </span>
          <span v-if="liveRefreshing" class="text-2xs text-ink-muted" data-testid="entity-live-refreshing">{{ $t('queries.detail.liveRefreshing') }}</span>

          <!-- Workflow actions -->
          <button v-if="canSuggest" class="ms-auto text-2xs px-2 py-0.5 rounded border border-amber-300 dark:border-amber-500/40 bg-amber-50 dark:bg-amber-950 text-amber-700 dark:text-amber-300 hover:bg-amber-100 dark:hover:bg-amber-900/50" @click="suggestEntity" :disabled="suggesting">
            <span v-if="suggesting">{{ $t('queries.detail.suggestingInProgress') }}</span>
            <span v-else>{{ $t('queries.detail.suggestAction') }}</span>
          </button>

          <button v-if="canWithdraw" class="ms-auto text-2xs px-2 py-0.5 rounded border border-gray-200 dark:border-gray-700 hover:bg-gray-50 dark:hover:bg-gray-800" @click="withdrawSuggestion" :disabled="withdrawing">
            <span v-if="withdrawing">{{ $t('queries.detail.withdrawingInProgress') }}</span>
            <span v-else>{{ $t('queries.detail.withdrawAction') }}</span>
          </button>

          <button v-if="canApprove" class="ms-auto text-2xs px-2 py-0.5 rounded border border-green-300 dark:border-green-500/40 bg-green-50 dark:bg-green-950 text-green-700 dark:text-green-300 hover:bg-green-100 dark:hover:bg-green-900/50" @click="approveSuggestion" :disabled="approving">
            <span v-if="approving">{{ $t('queries.detail.approvingInProgress') }}</span>
            <span v-else>{{ $t('queries.detail.approveAction') }}</span>
          </button>

          <button v-if="canApprove" class="text-2xs px-2 py-0.5 rounded border border-red-300 dark:border-red-500/40 bg-red-50 dark:bg-red-950 text-red-700 dark:text-red-300 hover:bg-red-100 dark:hover:bg-red-900/50" @click="rejectSuggestion" :disabled="rejecting">
            <span v-if="rejecting">{{ $t('queries.detail.rejectingInProgress') }}</span>
            <span v-else>{{ $t('queries.detail.rejectAction') }}</span>
          </button>


          <!-- One Run for every query. With editable parameters it lives in
               the parameter bar; otherwise here. Whether it refreshes the
               shared result or only the caller's is decided by the server
               (defaults + permission) and shown in the scope note. -->
          <button
            v-if="!editableParamSpecs.length"
            class="text-2xs px-2 py-0.5 rounded border border-gray-200 dark:border-gray-700 hover:bg-gray-50 dark:hover:bg-gray-800 flex items-center gap-1"
            :class="{ 'ms-auto': !canCreateEntities && !isOwner && !canSuggest && !canWithdraw && !canApprove }"
            :disabled="refreshing"
            data-testid="entity-run"
            @click="refreshEntity"
          >
            <Icon :name="refreshing ? 'heroicons-arrow-path' : 'heroicons-play'" class="w-3 h-3" :class="{ 'animate-spin': refreshing }" />{{ refreshing ? $t('queries.detail.paramsRunning') : $t('queries.detail.paramsRun') }}
          </button>
          <span v-if="lastRunScope && !editableParamSpecs.length" class="text-2xs text-ink-muted" data-testid="entity-run-scope">
            {{ lastRunScope === 'shared' ? $t('queries.detail.runScopeShared') : $t('queries.detail.runScopePersonal') }}
          </span>
        </div>

        <!-- Parameter bar: run the SAVED code with these values. Values that
             differ from the defaults give the caller their own result (cached
             server-side); with the defaults it is a plain Run, which refreshes
             the shared result when the caller may. -->
        <div
          v-if="paramSpecs.length"
          class="mt-3 flex flex-wrap items-center gap-2 text-xs border border-gray-100 dark:border-gray-800 rounded bg-white dark:bg-gray-900 px-3 py-2"
          data-testid="entity-param-bar"
        >
          <!-- a <label> would send every click to its first input: a range's
               two inputs sit in a plain element with their own aria-labels -->
          <component :is="spec.type === 'date_range' ? 'div' : 'label'" v-for="spec in editableParamSpecs" :key="spec.name" class="flex items-center gap-1 text-gray-500 dark:text-gray-400">
            <span class="text-2xs">{{ spec.label || spec.name }}</span>
            <select
              v-if="paramOptions[spec.name] && spec.type !== 'list' && spec.type !== 'date_range'"
              v-model="paramValues[spec.name]"
              class="px-1.5 py-0.5 border border-gray-200 dark:border-gray-700 rounded text-xs bg-white dark:bg-gray-900"
              :data-testid="`entity-param-${spec.name}`"
            >
              <!-- On an identity-default param, null binds the viewer's own value, not "All". -->
              <option :value="null">{{ spec.source === 'input_identity_default' ? $t('queries.detail.paramScopedToYou') : $t('queries.detail.paramAll') }}</option>
              <option v-for="o in paramOptions[spec.name]" :key="String(o.value)" :value="o.value">{{ o.label }}</option>
            </select>
            <!-- date_range travels as {from, to}; a plain text input would
                 stringify it to "[object Object]". -->
            <template v-else-if="spec.type === 'date_range'">
              <input
                type="date"
                :value="dateInputValue(paramValues[spec.name]?.from)"
                class="px-1.5 py-0.5 border border-gray-200 dark:border-gray-700 rounded text-xs bg-white dark:bg-gray-900"
                :aria-label="$t('queries.detail.paramRangeFrom', { name: spec.label || spec.name })"
                :data-testid="`entity-param-${spec.name}-from`"
                @input="setDateRangeBound(spec.name, 'from', ($event.target as HTMLInputElement).value)"
              />
              <span class="text-2xs">–</span>
              <input
                type="date"
                :value="dateInputValue(paramValues[spec.name]?.to)"
                class="px-1.5 py-0.5 border border-gray-200 dark:border-gray-700 rounded text-xs bg-white dark:bg-gray-900"
                :aria-label="$t('queries.detail.paramRangeTo', { name: spec.label || spec.name })"
                :data-testid="`entity-param-${spec.name}-to`"
                @input="setDateRangeBound(spec.name, 'to', ($event.target as HTMLInputElement).value)"
              />
            </template>
            <input
              v-else
              v-model="paramValues[spec.name]"
              class="w-32 px-1.5 py-0.5 border border-gray-200 dark:border-gray-700 rounded text-xs bg-white dark:bg-gray-900"
              :placeholder="spec.type === 'list' ? $t('queries.detail.paramListPlaceholder') : spec.source === 'input_identity_default' ? $t('queries.detail.paramScopedToYou') : (spec.default != null ? String(spec.default) : $t('queries.detail.paramAll'))"
              :data-testid="`entity-param-${spec.name}`"
              @keyup.enter="runWithParams"
            />
          </component>
          <span
            v-for="spec in identityParamSpecs"
            :key="spec.name"
            class="px-1.5 py-0.5 rounded bg-indigo-50 dark:bg-indigo-500/15 text-indigo-600 dark:text-indigo-300 border border-indigo-200 dark:border-indigo-500/30 text-2xs"
          >{{ spec.label || spec.name }}: {{ $t('queries.detail.paramScopedToYou') }}</span>
          <button
            v-if="editableParamSpecs.length"
            class="px-2 py-0.5 rounded border border-gray-300 dark:border-gray-600 text-gray-600 dark:text-gray-300 hover:bg-gray-50 dark:hover:bg-gray-800 flex items-center gap-1"
            :disabled="isRunning"
            data-testid="entity-param-run"
            @click="runWithParams"
          >
            <Icon :name="isRunning ? 'heroicons-arrow-path' : 'heroicons-play'" class="w-3 h-3" :class="{ 'animate-spin': isRunning }" />{{ isRunning ? $t('queries.detail.paramsRunning') : $t('queries.detail.paramsRun') }}
          </button>
          <span v-if="detail?.applied_params" class="text-2xs text-ink-muted" data-testid="entity-applied">
            {{ $t('queries.detail.paramsRanWith', { values: formatAppliedParams(detail.applied_params) }) }}
          </span>
          <span v-if="lastRunScope && editableParamSpecs.length" class="text-2xs text-ink-muted" data-testid="entity-run-scope">
            {{ lastRunScope === 'shared' ? $t('queries.detail.runScopeShared') : $t('queries.detail.runScopePersonal') }}
          </span>
          <span v-if="paramRunError" class="text-2xs text-red-500" data-testid="entity-param-error">{{ paramRunError }}</span>
        </div>

        <div class="mt-4">
          <div class="relative border border-gray-100 dark:border-gray-800 rounded bg-white dark:bg-gray-900" :aria-busy="isRunning">
            <!-- While a Run is in flight the result below is the previous one;
                 dim it so nobody reads stale rows as fresh. -->
            <div
              v-if="isRunning"
              class="absolute inset-0 z-10 flex items-start justify-center pt-16 bg-white/60 dark:bg-gray-900/60 rounded"
              data-testid="entity-run-overlay"
            >
              <div class="flex items-center gap-2 px-3 py-1.5 rounded-full border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 shadow-sm text-xs text-gray-600 dark:text-gray-300" role="status">
                <Icon name="heroicons-arrow-path" class="w-3.5 h-3.5 animate-spin" />
                <span>{{ $t('queries.detail.paramsRunning') }}</span>
              </div>
            </div>
            <!-- Tab Navigation -->
            <div class="flex border-b border-gray-100 dark:border-gray-800">
              <button
                v-if="showVisual"
                @click="activeTab = 'visual'"
                :class="[
                  'px-4 py-2 text-xs font-medium border-b-2 transition-colors',
                  activeTab === 'visual'
                    ? 'border-blue-500 text-blue-600'
                    : 'border-transparent text-gray-500 dark:text-gray-400 hover:text-gray-700 dark:hover:text-gray-300'
                ]"
              >
                {{ $t('queries.detail.tabVisual') }}
              </button>
              <button
                @click="activeTab = 'data'"
                :class="[
                  'px-4 py-2 text-xs font-medium border-b-2 transition-colors',
                  activeTab === 'data'
                    ? 'border-blue-500 text-blue-600'
                    : 'border-transparent text-gray-500 dark:text-gray-400 hover:text-gray-700 dark:hover:text-gray-300'
                ]"
              >
                <span>{{ $t('queries.detail.tabData') }}</span>
                <span v-if="rowCount" class="ms-1.5 text-2xs text-ink-muted">({{ rowCount }})</span>
              </button>
              <button
                @click="activeTab = 'code'"
                :class="[
                  'px-4 py-2 text-xs font-medium border-b-2 transition-colors',
                  activeTab === 'code'
                    ? 'border-blue-500 text-blue-600'
                    : 'border-transparent text-gray-500 dark:text-gray-400 hover:text-gray-700 dark:hover:text-gray-300'
                ]"
              >
                {{ $t('queries.detail.tabCode') }}
              </button>
              <!-- Full-screen table, at the end of the tab row (the grid's own
                   button is off here). -->
              <div v-if="activeTab === 'data'" class="ms-auto flex items-center pe-3">
                <UTooltip :text="$t('dataGrid.expand')">
                  <button
                    type="button"
                    class="text-ink-muted hover:text-gray-600 dark:hover:text-gray-300 transition-colors flex items-center"
                    :aria-label="$t('dataGrid.expand')"
                    data-testid="entity-table-expand"
                    @click="dataTableRef?.expand()"
                  >
                    <Icon name="heroicons:arrows-pointing-out" class="w-3.5 h-3.5" />
                  </button>
                </UTooltip>
              </div>
            </div>

            <div class="p-3">
              <!-- A column filter (the funnel in a table header) narrows the
                   chart too; this line says so on both tabs, with a way back. -->
              <div
                v-if="filterStatus && activeTab !== 'code'"
                class="mb-2 flex items-center gap-2 text-2xs text-ink-muted"
                data-testid="entity-filter-status"
              >
                <Icon name="heroicons:funnel" class="w-3 h-3 text-blue-500" />
                <span dir="auto">{{ $t('dataGrid.filteredRows', filterStatus) }}</span>
                <button type="button" class="underline underline-offset-2 hover:text-gray-700 dark:hover:text-gray-300" @click="pageFilters = []">
                  {{ $t('dataGrid.clearFilters') }}
                </button>
              </div>
              <!-- Visual Content -->
              <Transition name="fade" mode="out-in">
                <div v-if="activeTab === 'visual'">
                  <div v-if="resolvedCompEl" :class="chartHeightClass">
                    <component
                      :is="resolvedCompEl"
                      :widget="effectiveWidget"
                      :data="filteredData"
                      :data_model="detail?.data_model || { type: viewType }"
                      :step="effectiveStep"
                      :view="detail?.view"
                    />
                  </div>
                  <div v-else-if="chartVisualTypes.has(viewType)" class="h-[340px]">
                    <RenderVisual :widget="effectiveWidget" :data="filteredData" :data_model="detail?.data_model || { type: viewType }" />
                  </div>
                </div>
              </Transition>

              <!-- Data/Table Content -->
              <Transition name="fade" mode="out-in">
                <div v-if="activeTab === 'data'" class="h-[400px]">
                  <RenderTable ref="dataTableRef" :widget="effectiveWidget" :step="effectiveStep" :expandable="false" />
                </div>
              </Transition>

              <!-- Code Content -->
              <Transition name="fade" mode="out-in">
                <div v-if="activeTab === 'code'" class="bg-gray-50 dark:bg-gray-900 rounded p-3 overflow-auto" style="max-height: 400px;">
                  <div class="flex items-center justify-between mb-2">
                    <span class="text-2xs text-gray-500 dark:text-gray-400">&nbsp;</span>
                    <button class="text-2xs px-2 py-0.5 rounded border border-gray-200 dark:border-gray-700 hover:bg-white dark:hover:bg-gray-800" @click="copyCode">{{ $t('queries.detail.copyAction') }}</button>
                  </div>
                  <pre class="text-2xs text-gray-800 dark:text-gray-200"><code>{{ detail?.code || $t('queries.detail.noCode') }}</code></pre>
                </div>
              </Transition>
            </div>
          </div>
        </div>
      </div>
    </div>

    <EntityDashboardsWarning ref="dashWarning" />
    <EntityEditModal
      v-model="openEdit"
      :detail="detail"
      :entity-id="id"
      :editor-lang="editorLang"
      @saved="onModalSaved"
    />
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, watch, provide, defineAsyncComponent } from 'vue'
import { useMyFetch } from '~/composables/useMyFetch'
import { dateInputValue, withDateRangeBound, dateRangeRunValue, dateRangeReversed, dateRangeToSend } from '~/composables/useQueryParams'
import { buildRunParams } from '~/composables/useParamDefaults'
import { useCan } from '~/composables/usePermissions'
import { useAuth } from '#imports'
import RenderVisual from '~/components/RenderVisual.vue'
import RenderTable from '~/components/RenderTable.vue'
import { resolveEntryByType } from '@/components/dashboard/registry'
import EntityEditModal from '~/components/entity/EntityEditModal.vue'
import EntityDashboardsWarning from '~/components/entity/EntityDashboardsWarning.vue'

const dashWarning = ref<InstanceType<typeof EntityDashboardsWarning> | null>(null)
import { evaluateFilters, type FilterGroup } from '~/composables/useSharedFilters'
import { GRID_FILTER_BRIDGE, createReportFilterBridge } from '~/utils/valueFilter'

const toast = useToast()
const { t } = useI18n()
const { getErrorMessage } = useErrorMessage()

type MinimalDS = { id: string; name?: string; type?: string }
type EntityDetail = {
  id: string
  type: string
  title: string
  slug: string
  description?: string | null
  data?: any
  data_model?: any
  view?: any
  last_refreshed_at?: string | null
  auto_refresh_enabled?: boolean
  updated_at?: string | null
  tags?: string[]
  status?: string
  data_sources?: MinimalDS[]
  code?: string
  private_status?: string | null
  global_status?: string | null
  owner_id?: string
  reviewed_by?: any
  parameters?: any[] | null
  applied_params?: Record<string, any> | null
}

// The entity to show. Lives as a prop rather than a route param so the same
// panel serves the /agents tree (right pane) and the /queries/<id> deep link.
const props = defineProps<{ entityId: string }>()
// `changed` carries the updated row so a host tree can refresh the leaf's badge
// without re-fetching the whole group; `deleted` is the row going away.
const emit = defineEmits<{ (e: 'deleted'): void; (e: 'changed', entity: any): void }>()
const { data: authData } = useAuth()
const id = computed(() => String(props.entityId || ''))
const detail = ref<EntityDetail | null>(null)
const loading = ref(true)
// Per-agent `create_entities` on EVERY attached agent gates manage actions
// (agent owners hold it via `manage`; org `manage_entities` / full admin via
// implication). The old org-level checks used permission names that don't
// exist ('create_entities'/'update_entities'/... are per-agent or nonexistent
// strings), so every affordance was admin-only.
const detailDsIds = computed(() => (detail.value?.data_sources || []).map((d: any) => d?.id).filter(Boolean))
const canManageEntity = computed(() =>
  detailDsIds.value.length ? useCanAll('create_entities', 'data_source', detailDsIds.value) : useCan('manage_entities')
)
const canCreateEntities = canManageEntity
// The entity's owner may edit/delete their own entity while it is not
// globally approved (mirrors the backend owner allowance).
const ownerEditable = computed(() => isOwner.value && ['private', 'suggested', 'archived'].includes(String(entityType.value)))
const canUpdateEntities = computed(() => canManageEntity.value || ownerEditable.value)
const canDeleteEntities = computed(() => canManageEntity.value || ownerEditable.value)
// Suggesting is open to any member for their own private entity.
const canSuggestEntities = computed(() => true)
// Approving/rejecting suggestions stays an org-admin capability.
const canApproveEntities = computed(() => useCan('manage_entities'))

// Entity workflow status
const entityType = computed(() => {
  const e = detail.value
  if (!e) return null
  if (e.status === 'archived' || e.private_status === 'archived') return 'archived'
  if (e.private_status && !e.global_status) return 'private'
  if (e.private_status && e.global_status === 'suggested') return 'suggested'
  // Global approved entities - check if they're published or draft
  if (!e.private_status && e.global_status === 'approved') {
    if (e.status === 'published') return 'global'
    if (e.status === 'draft') return 'draft'  // Admin draft
  }
  return 'unknown'
})

const isOwner = computed(() => {
  const currentUserId = ((authData.value as any)?.user?.id ?? (authData.value as any)?.id)
  return currentUserId && detail.value?.owner_id === currentUserId
})

const canSuggest = computed(() => {
  return isOwner.value && entityType.value === 'private' && canSuggestEntities.value
})

const canWithdraw = computed(() => {
  return isOwner.value && entityType.value === 'suggested'
})

const canApprove = computed(() => {
  return canApproveEntities.value && entityType.value === 'suggested'
})

const viewType = computed(() => {
  const viewObj = detail.value?.view
  return String(viewObj?.view?.type || viewObj?.type || '')
})
const shape = computed(() => {
  const d = detail.value?.data
  if (!d) return null
  const rows = Array.isArray(d?.rows) ? d.rows.length : (typeof d?.info?.total_rows === 'number' ? d.info.total_rows : null)
  const cols = Array.isArray(d?.columns) ? d.columns.length : (Array.isArray(d?.rows) && d.rows[0] ? Object.keys(d.rows[0]).length : null)
  return { rows, cols }
})

// Tab state and visualization logic
const activeTab = ref<'visual' | 'data' | 'code'>('visual')
const dataTableRef = ref<{ expand: () => void } | null>(null)

const chartVisualTypes = new Set<string>([
  'pie_chart',
  'line_chart',
  'bar_chart',
  'area_chart',
  'heatmap',
  'scatter_plot',
  'map',
  'candlestick',
  'treemap',
  'radar_chart'
])

const showVisual = computed(() => {
  // Handle both v2 format (view.view.type) and legacy format (view.type)
  const viewObj = detail.value?.view
  const vType = viewObj?.view?.type || viewObj?.type
  const t = vType || detail.value?.data_model?.type
  if (!t) return false
  const entry = resolveEntryByType(String(t).toLowerCase())
  if (entry) {
    return entry.componentKey !== 'table.aggrid'
  }
  return chartVisualTypes.has(String(t)) || String(t) === 'count'
})

const hasData = computed(() => {
  const rows = detail.value?.data?.rows
  if (Array.isArray(rows)) return rows.length >= 0
  return !!detail.value
})

const rowCount = computed(() => {
  const rows = detail.value?.data?.rows
  if (Array.isArray(rows)) {
    return `${rows.length.toLocaleString()}`
  }
  return null
})

// Dashboard registry-driven dynamic component
const compCache = new Map<string, any>()
function getCompForType(type?: string | null) {
  const t = (type || '').toLowerCase()
  if (!t) return null
  if (compCache.has(t)) return compCache.get(t)
  const entry = resolveEntryByType(t)
  if (!entry) return null
  const comp = defineAsyncComponent(entry.load)
  compCache.set(t, comp)
  return comp
}

const resolvedCompEl = computed(() => {
  const viewObj = detail.value?.view
  const vType = viewObj?.view?.type || viewObj?.type
  const dmType = detail.value?.data_model?.type
  return getCompForType(String(vType || dmType || ''))
})

const chartHeightClass = computed(() => {
  const viewObj = detail.value?.view
  const vType = viewObj?.view?.type || viewObj?.type
  const t = String((vType || detail.value?.data_model?.type || '')).toLowerCase()
  return t === 'count' || t === 'metric_card' ? 'h-[120px] flex items-start' : 'h-[340px]'
})

const effectiveWidget = computed(() => {
  return { id: detail.value?.id || 'preview', title: detail.value?.title || detail.value?.slug } as any
})

// ---- Column filters for this page ------------------------------------------
// The table's header funnels write here (the same bridge a chat result uses
// for its report filters, kept on this page instead), so the Visual tab shows
// the rows the table shows. Not saved: leaving the page clears them.
const PAGE_VIZ = 'entity'
const pageFilters = ref<FilterGroup[]>([])
provide(GRID_FILTER_BRIDGE, createReportFilterBridge({
  filters: () => pageFilters.value as any,
  vizId: () => PAGE_VIZ,
  rows: () => (Array.isArray(detail.value?.data?.rows) ? detail.value!.data.rows : []),
  commit: (groups) => { pageFilters.value = groups as any },
}))
watch(() => detail.value?.id, () => { pageFilters.value = [] })

const filteredData = computed(() => {
  const data = detail.value?.data
  const rows = data?.rows
  if (!pageFilters.value.length || !Array.isArray(rows)) return data
  return { ...data, rows: rows.filter((row: any) => evaluateFilters(row, pageFilters.value, PAGE_VIZ)) }
})
const filterStatus = computed(() => {
  if (!pageFilters.value.length) return null
  const total = detail.value?.data?.rows?.length || 0
  return { shown: filteredData.value?.rows?.length || 0, total }
})

const effectiveStep = computed(() => {
  return {
    id: detail.value?.id,
    data: filteredData.value,
    data_model: detail.value?.data_model || { type: viewType.value },
    code: detail.value?.code,
    status: 'success'
  } as any
})

const openEdit = ref(false)
const editorLang = ref('python')
const form = ref<{
  type: string
  title: string
  description: string | null
  code: string
  status: string
  data_source_ids?: string[]
  global_status?: string | null
}>({
  type: 'model',
  title: '',
  description: null,
  code: '',
  status: 'draft',
  data_source_ids: [],
  global_status: null
})
const editTab = ref<'details'|'code'>('details')
const errorMsg = ref('')
const saving = ref(false)
const running = ref(false)
const runMode = ref<'preview' | 'save' | null>(null)
const codePreview = ref<any | null>(null)
const codeErrorMsg = ref('')

// Watch for data changes to update active tab
watch([showVisual, hasData], () => {
  if (showVisual.value) {
    activeTab.value = 'visual'
  } else if (hasData.value) {
    activeTab.value = 'data'
  } else {
    activeTab.value = 'code'
  }
}, { immediate: true })

onMounted(load)
// Switching leaves in the tree swaps the prop on a mounted panel: reset the
// per-entity state or the previous query's rows and parameter inputs bleed
// into the next one while it loads.
watch(() => props.entityId, () => {
  detail.value = null
  paramValues.value = {}
  paramOptions.value = {}
  paramRunError.value = null
  lastRunScope.value = null
  load()
})

// Where the last Run's result went: 'shared' (everyone sees it) or
// 'personal' (only the caller). Null until a Run in this view.
const lastRunScope = ref<'shared' | 'personal' | null>(null)

// Every workflow action returns the updated entity; funnel them through one
// place so the host is told exactly once, with the row it should now show.
function applyDetail(v: any) {
  detail.value = v
  // Every action that swaps the shown rows clears the run note; the Run
  // handlers set it again right after, from the response.
  lastRunScope.value = null
  emit('changed', v)
}

async function load() {
  loading.value = true
  try {
    const { data, error } = await useMyFetch(`/api/entities/${id.value}`, { method: 'GET' })
    if (error.value) throw error.value
    detail.value = data.value as any
  } catch {
  } finally {
    loading.value = false
  }
  // The stored rows show at once; a live query then fetches current ones.
  refreshLive()
}

// A live query runs when its page opens (unless its rows are within its
// max age, which the server decides). The stored rows stay on screen
// until the current ones arrive.
const liveRefreshing = ref(false)
// The query whose page-open run is in flight; another query's run may start
// meanwhile (the panel swaps queries in place) and owns the state from then.
let liveRunFor: string | null = null
async function refreshLive() {
  const entityId = id.value
  if (!detail.value?.auto_refresh_enabled || liveRunFor === entityId) return
  if (refreshing.value && liveRunFor === null) return  // a Run the user clicked is in flight
  liveRunFor = entityId
  liveRefreshing.value = true
  refreshing.value = true
  try {
    const { data, error } = await useMyFetch(`/api/entities/${entityId}/run`, { method: 'POST', body: { auto: true } })
    // The user moved on to another query meanwhile: this answer is not theirs.
    if (entityId !== id.value) return
    if (error.value) throw error.value
    applyDetail(data.value as any)
    lastRunScope.value = (data.value as any)?.run_scope || null
  } catch (e: any) {
    toast.add({ title: t('queries.detail.toastErrorTitle'), description: getErrorMessage(e, t('queries.detail.errRunParams')), color: 'red' })
  } finally {
    if (liveRunFor === entityId) {
      liveRunFor = null
      liveRefreshing.value = false
      refreshing.value = false
    }
  }
}

// ── Parameters ──────────────────────────────────────────────────────────────
// Declared ParamSpecs travel with the entity; identity-source params never
// carry a client value (the server binds them to the viewer).
const paramSpecs = computed<any[]>(() =>
  (Array.isArray(detail.value?.parameters) ? detail.value!.parameters! : []).filter((p: any) => p && p.name))
const editableParamSpecs = computed(() => paramSpecs.value.filter((s: any) => s.source !== 'identity'))
const identityParamSpecs = computed(() => paramSpecs.value.filter((s: any) => s.source === 'identity'))
const paramValues = ref<Record<string, any>>({})
const paramOptions = ref<Record<string, Array<{ value: any; label: string }>>>({})
const paramRunLoading = ref(false)
const paramRunError = ref<string | null>(null)

function formatAppliedParams(applied: Record<string, any>): string {
  return Object.entries(applied || {})
    .map(([k, v]) => `${k} = ${v === null || v === undefined ? t('queries.detail.paramAll') : JSON.stringify(v)}`)
    .join(', ')
}

// Seed the inputs from the values the shown rows were produced with, so the
// controls never contradict the data under them.
function seedParamValuesFromApplied() {
  const applied = detail.value?.applied_params || {}
  for (const s of editableParamSpecs.value) {
    if (paramValues.value[s.name] !== undefined) continue
    // input_identity_default: the snapshot's value is its runner's identity
    // (e.g. the admin's region). Seeding it would run every viewer with
    // someone else's value; left empty (null - which a select shows as its
    // "scoped to you" option), the server binds the viewer's own.
    if (s.source === 'input_identity_default') { paramValues.value[s.name] = null; continue }
    const v = (applied as any)[s.name]
    const seeded = v === undefined ? (s.default ?? null) : v
    // date_range: a copy, so editing a bound never mutates applied_params
    paramValues.value[s.name] = (s.type === 'date_range' && seeded && typeof seeded === 'object')
      ? { ...seeded } : seeded
  }
}

function setDateRangeBound(name: string, key: 'from' | 'to', value: string) {
  paramValues.value[name] = withDateRangeBound(paramValues.value[name], key, value)
}

function resolveParamOptions() {
  const out: Record<string, Array<{ value: any; label: string }>> = {}
  for (const spec of editableParamSpecs.value) {
    if (Array.isArray(spec.options) && spec.options.length) {
      out[spec.name] = spec.options.map((v: any) =>
        (v && typeof v === 'object' && 'value' in v) ? v : { value: v, label: String(v) })
    }
  }
  paramOptions.value = out
}

watch(paramSpecs, () => { seedParamValuesFromApplied(); resolveParamOptions() }, { immediate: true })

async function runWithParams() {
  if (paramRunLoading.value) return
  paramRunLoading.value = true
  paramRunError.value = null
  try {
    // Only values that differ from the defaults are sent (buildRunParams).
    const specs = editableParamSpecs.value
    const params = buildRunParams(specs.filter((s: any) => s.type !== 'date_range'), paramValues.value)
    // date_range: the set bounds; cleared over a default = an explicit null
    // (All) — omitting it would bring the default back. Bounds equal to the
    // default are a default like any other, so the Run stays a plain Run.
    for (const s of specs) {
      if (s.type !== 'date_range') continue
      const raw = paramValues.value[s.name]
      if (dateRangeReversed(raw)) { paramRunError.value = t('queries.detail.errDateRangeReversed'); return }
      const rv = dateRangeRunValue(s, raw)
      if (rv === undefined) continue
      if (rv !== null && JSON.stringify(rv) === JSON.stringify(dateRangeToSend(s.default))) continue
      params[s.name] = rv
    }
    // All defaults → a plain Run (shared refresh when the caller may).
    if (!Object.keys(params).length) { await refreshEntity(); return }
    const { data, error } = await useMyFetch(`/api/entities/${id.value}/run`, { method: 'POST', body: { params } })
    if (error.value) throw error.value
    applyDetail(data.value as any)
    lastRunScope.value = (data.value as any)?.run_scope || 'personal'
  } catch (e: any) {
    // A refused run (guard, quota, rate limit) says why; show that reason.
    paramRunError.value = getErrorMessage(e, t('queries.detail.errRunParams'))
  } finally {
    paramRunLoading.value = false
  }
}

const refreshing = ref(false)
// Either Run path (plain refresh or with parameter values) is in flight.
const isRunning = computed(() => refreshing.value || paramRunLoading.value)
async function refreshEntity() {
  if (refreshing.value) return
  refreshing.value = true
  try {
    const { data, error } = await useMyFetch(`/api/entities/${id.value}/run`, { method: 'POST', body: {} })
    if (error.value) throw error.value
    applyDetail(data.value as any)
    lastRunScope.value = (data.value as any)?.run_scope || null
  } catch (e: any) {
    toast.add({ title: t('queries.detail.toastErrorTitle'), description: getErrorMessage(e, t('queries.detail.errRunParams')), color: 'red' })
  } finally {
    refreshing.value = false
  }
}

const deleting = ref(false)
async function deleteEntity() {
  if (deleting.value) return
  // Always confirms; lists the published dashboards that read it.
  if (!dashWarning.value || !(await dashWarning.value.ask(String(id.value), 'delete'))) return
  deleting.value = true
  try {
    const { error } = await useMyFetch(`/api/entities/${id.value}`, { method: 'DELETE' })
    if (error.value) throw error.value
    toast.add({ title: t('queries.detail.toastDeletedTitle'), description: t('queries.detail.toastDeletedBody'), color: 'green' })
    emit('deleted')
  } catch (e: any) {
    toast.add({ title: t('queries.detail.toastErrorTitle'), description: e?.data?.detail || e?.message || t('queries.detail.errDeleteEntity'), color: 'red' })
  } finally {
    deleting.value = false
  }
}

// Suggestion workflow actions
const suggesting = ref(false)
async function suggestEntity() {
  if (suggesting.value) return
  // Sending a published saved query for approval takes it out of
  // "published" until it is approved: dashboards that read it stop finding it.
  if (detail.value?.status === 'published' && dashWarning.value
      && !(await dashWarning.value.ask(String(id.value), 'suggest'))) return
  suggesting.value = true
  try {
    const { data, error } = await useMyFetch(`/api/entities/${id.value}/suggest`, { method: 'POST' })
    if (error.value) throw error.value
    applyDetail(data.value as any)
    toast.add({
      title: t('queries.detail.toastSuccessTitle'),
      description: t('queries.detail.suggestSuccessBody'),
      color: 'green'
    })
  } catch (e: any) {
    console.error('Failed to suggest entity:', e)
    toast.add({
      title: t('queries.detail.toastErrorTitle'),
      description: t('queries.detail.errSuggestEntity'),
      color: 'red'
    })
  }
  suggesting.value = false
}

const withdrawing = ref(false)
async function withdrawSuggestion() {
  if (withdrawing.value) return
  withdrawing.value = true
  try {
    const { data, error } = await useMyFetch(`/api/entities/${id.value}/withdraw`, { method: 'POST' })
    if (error.value) throw error.value
    applyDetail(data.value as any)
    toast.add({
      title: t('queries.detail.toastSuccessTitle'),
      description: t('queries.detail.withdrawSuccessBody'),
      color: 'green'
    })
  } catch (e: any) {
    console.error('Failed to withdraw suggestion:', e)
    toast.add({
      title: t('queries.detail.toastErrorTitle'),
      description: t('queries.detail.errWithdrawSuggestion'),
      color: 'red'
    })
  }
  withdrawing.value = false
}

const approving = ref(false)
async function approveSuggestion() {
  if (approving.value) return
  approving.value = true
  try {
    const { data, error } = await useMyFetch(`/api/entities/${id.value}/approve`, { method: 'POST' })
    if (error.value) throw error.value
    applyDetail(data.value as any)
    toast.add({
      title: t('queries.detail.toastSuccessTitle'),
      description: t('queries.detail.approveSuccessBody'),
      color: 'green'
    })
  } catch (e: any) {
    console.error('Failed to approve suggestion:', e)
    toast.add({
      title: t('queries.detail.toastErrorTitle'),
      description: t('queries.detail.errApproveEntity'),
      color: 'red'
    })
  }
  approving.value = false
}

const rejecting = ref(false)
async function rejectSuggestion() {
  if (rejecting.value) return
  rejecting.value = true
  try {
    const { data, error } = await useMyFetch(`/api/entities/${id.value}/reject`, { method: 'POST' })
    if (error.value) throw error.value
    applyDetail(data.value as any)
    toast.add({
      title: t('queries.detail.toastSuccessTitle'),
      description: t('queries.detail.rejectSuccessBody'),
      color: 'green'
    })
  } catch (e: any) {
    console.error('Failed to reject suggestion:', e)
    toast.add({
      title: t('queries.detail.toastErrorTitle'),
      description: t('queries.detail.errRejectEntity'),
      color: 'red'
    })
  }
  rejecting.value = false
}

watch(openEdit, (v) => {
  if (v && detail.value) {
    form.value = {
      type: detail.value.type,
      title: detail.value.title,
      description: (detail.value.description || null) as any,
      code: detail.value.code || '',
      status: detail.value.status || 'draft',
      data_source_ids: detail.value.data_sources?.map(ds => ds.id) || [],
      global_status: detail.value.global_status || null
    }
    editTab.value = 'details'
    codePreview.value = detail.value.data || null
    codeErrorMsg.value = ''
    errorMsg.value = ''
  }
})

function parseAsUTCIfNaive(s: string): Date {
  // if string has no timezone, treat as UTC
  const hasTZ = /Z|[+-]\d{2}:?\d{2}$/.test(s)
  return new Date(hasTZ ? s : `${s}Z`)
}

function timeAgo(iso: string | Date | null | undefined) {
  if (!iso) return '—'
  const d = typeof iso === 'string' ? parseAsUTCIfNaive(iso) : iso
  const diff = Math.max(0, Date.now() - (d?.getTime?.() || 0))
  const mins = Math.floor(diff / 60000)
  if (mins < 60) return t('queries.timeMinutesAgo', { n: mins })
  const hrs = Math.floor(mins / 60)
  if (hrs < 24) return t('queries.timeHoursAgo', { n: hrs })
  const days = Math.floor(hrs / 24)
  return t('queries.timeDaysAgo', { n: days })
}

function dataSourceIcon(type?: string) {
  if (!type) return '/public/icons/database.png'
  const key = String(type).toLowerCase()
  return `/data_sources_icons/${key}.png`
}

function copyCode() {
  try {
    const code = detail.value?.code || ''
    navigator.clipboard.writeText(code)
  } catch {}
}

function formatCount(num?: number): string {
  if (num === undefined || num === null) return '—'
  if (num >= 1000000) return `${(num / 1000000).toFixed(1)}M`
  if (num >= 1000) return `${(num / 1000).toFixed(1)}K`
  return String(num)
}

function onModalSaved() {
  load().then(() => emit('changed', detail.value))
  toast.add({ title: t('queries.detail.toastSuccessTitle'), description: t('queries.detail.savedSuccessBody'), color: 'green' })
}
</script>

<style scoped>
.line-clamp-2 {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.fade-enter-active,
.fade-leave-active {
  transition: opacity 0.2s ease;
}

.fade-enter-from,
.fade-leave-to {
  opacity: 0;
}
</style>

