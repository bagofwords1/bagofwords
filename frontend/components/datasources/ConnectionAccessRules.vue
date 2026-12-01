<template>
  <!-- Access rules for one connection: which tables, rows and columns each
       person can read. Changes stay in the browser until "Review & publish";
       the parent modal asks before closing with unpublished changes. Rule
       logic lives in utils/accessRules.ts. -->
  <div class="flex min-h-0 flex-1 flex-col text-sm text-ink" data-testid="access-rules">
    <div class="-mx-5 h-[min(66vh,640px)] min-h-0 overflow-y-auto border-t border-line px-6 py-5" role="tabpanel">
      <!-- Not licensed -->
      <div v-if="!licensed" class="rounded-lg border border-amber-200 bg-amber-50/70 p-5 dark:border-amber-900/60 dark:bg-amber-950/40">
        <div class="font-semibold text-amber-800 dark:text-amber-300">{{ t('accessRules.enterprise.title') }}</div>
        <p class="mt-1.5 text-amber-800/90 dark:text-amber-300/90">{{ t('accessRules.enterprise.body') }}</p>
      </div>

      <div v-else-if="loading" class="flex h-full items-center justify-center text-ink-muted">
        <Spinner class="me-2 h-4 w-4" />{{ t('common.loading') }}
      </div>

      <p v-else-if="loadFailed" role="alert" class="text-red-600 dark:text-red-400">{{ t('accessRules.loadFailed') }}</p>

      <template v-else>
        <div v-if="notice" role="status" class="mb-4 flex items-center gap-2 rounded-lg bg-green-50 px-3.5 py-2.5 text-green-800 dark:bg-green-950/40 dark:text-green-300" data-testid="access-rules-notice">
          <UIcon name="i-heroicons-check-circle" class="h-4 w-4 shrink-0" />{{ notice }}
        </div>

        <!-- ================= Table list ================= -->
        <section v-if="!selected" data-testid="access-rules-list">
          <div class="flex flex-wrap items-start justify-between gap-3">
            <div class="min-w-0 max-w-xl">
              <h3 class="text-base font-semibold">{{ t('accessRules.title') }}</h3>
              <p class="mt-1 leading-relaxed text-ink-muted">{{ live ? t('accessRules.introOn') : t('accessRules.introOff') }}</p>
            </div>
            <div class="flex items-center gap-2.5 rounded-full border border-line px-3 py-1.5" data-testid="access-rules-status">
              <span class="h-2 w-2 rounded-full" :class="live ? 'bg-green-500' : 'bg-gray-400'" aria-hidden="true" />
              <span class="font-medium">{{ live ? t('accessRules.statusLive', { count: live.tables.length }, live.tables.length) : t('accessRules.statusOff') }}</span>
              <UButton v-if="live && canPublish" variant="link" color="primary" :padded="false" size="sm" data-testid="access-rules-turn-off" @click="openTurnOff">{{ t('accessRules.turnOffAction') }}</UButton>
            </div>
          </div>

          <div class="mt-5 flex flex-wrap gap-2">
            <UInput v-model="search" class="min-w-48 flex-1" icon="i-heroicons-magnifying-glass" :placeholder="t('accessRules.search')" :aria-label="t('accessRules.search')" />
            <USelect v-model="filter" class="w-56" :options="filterOptions" :aria-label="t('accessRules.filter.label')" />
          </div>

          <div class="bow-table-card mt-3 overflow-hidden">
            <div class="grid grid-cols-[minmax(0,1fr)_auto_1rem] gap-3 bg-surface-subtle px-4 py-2 text-xs font-medium text-ink-muted sm:grid-cols-[minmax(0,1.1fr)_minmax(0,2fr)_8rem_1rem]">
              <span>{{ t('accessRules.list.table') }}</span><span class="hidden sm:block">{{ t('accessRules.list.rule') }}</span><span>{{ t('accessRules.list.status') }}</span><span />
            </div>
            <button
              v-for="row in rows" :key="row.table" type="button"
              class="grid w-full grid-cols-[minmax(0,1fr)_auto_1rem] items-center gap-3 border-t border-line px-4 py-3 text-start hover:bg-surface-subtle sm:grid-cols-[minmax(0,1.1fr)_minmax(0,2fr)_8rem_1rem]"
              :data-testid="`access-rules-row-${row.table}`" @click="openTable(row.table)">
              <span class="min-w-0">
                <span class="block truncate font-medium" dir="ltr">{{ row.table }}</span>
                <span class="block truncate text-xs text-ink-muted sm:hidden">{{ row.summary }}</span>
              </span>
              <span class="hidden truncate text-ink-2 sm:block">{{ row.summary }}</span>
              <span><span :class="badgeClass(row.status)">{{ t('accessRules.status.' + row.status) }}</span></span>
              <UIcon name="i-heroicons-chevron-right" class="h-4 w-4 text-ink-muted rtl:rotate-180" />
            </button>
            <p v-if="coverage && !rows.length" class="border-t border-line p-5 text-ink-muted">{{ t('accessRules.list.empty') }}</p>
            <div v-if="!coverage" class="border-t border-line p-5 text-ink-muted"><Spinner class="me-2 inline h-4 w-4" />{{ t('common.loading') }}</div>
          </div>
          <div v-if="coverage && total > pageSize" class="mt-2 flex items-center justify-end gap-2 text-xs text-ink-muted">
            <span>{{ t('accessRules.list.range', { from: offset + 1, to: Math.min(offset + pageSize, total), total }) }}</span>
            <UButton size="xs" color="white" :disabled="offset === 0" @click="offset = Math.max(0, offset - pageSize)">{{ t('accessRules.list.previous') }}</UButton>
            <UButton size="xs" color="white" :disabled="offset + pageSize >= total" @click="offset += pageSize">{{ t('accessRules.list.next') }}</UButton>
          </div>

          <!-- Shared matching settings -->
          <div class="mt-5 rounded-lg border border-line" data-testid="access-rules-matching">
            <button type="button" class="flex w-full items-center gap-3 px-4 py-3 text-start" :aria-expanded="matchingOpen" @click="matchingOpen = !matchingOpen">
              <UIcon name="i-heroicons-user-circle" class="h-5 w-5 shrink-0 text-ink-muted" />
              <span class="min-w-0 flex-1">
                <span class="block font-medium">{{ t('accessRules.matching.title') }}</span>
                <span class="block truncate text-xs text-ink-muted">{{ matchingSummary }}</span>
              </span>
              <UIcon name="i-heroicons-chevron-down" :class="['h-4 w-4 text-ink-muted transition-transform', matchingOpen ? 'rotate-180' : '']" />
            </button>
            <div v-if="matchingOpen" class="border-t border-line px-4 py-4">
              <AccessMatchingFields v-bind="matchingProps" v-model="draft" />
            </div>
          </div>
        </section>

        <!-- ================= One table ================= -->
        <section v-else data-testid="access-rules-editor">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <nav class="flex min-w-0 items-center gap-1.5 text-ink-muted" :aria-label="t('accessRules.editor.back')">
              <UButton variant="link" color="primary" :padded="false" icon="i-heroicons-arrow-left" :ui="{ icon: { base: 'rtl:rotate-180' } }" data-testid="access-rules-back" @click="closeTable">{{ t('accessRules.editor.back') }}</UButton>
              <span aria-hidden="true">/</span>
              <span class="truncate font-medium text-ink" dir="ltr">{{ selected }}</span>
              <span :class="badgeClass(selectedStatus)" class="ms-1">{{ t('accessRules.status.' + selectedStatus) }}</span>
            </nav>
            <UButton v-if="rule && canPublish" color="red" variant="ghost" size="sm" icon="i-heroicons-trash" data-testid="access-rules-remove" @click="removeRule">{{ t('accessRules.editor.removeRule') }}</UButton>
          </div>

          <div class="mt-4 grid gap-6 md:grid-cols-[minmax(0,1fr)_19rem] md:items-start">
            <div class="min-w-0">
              <!-- The grant table itself -->
              <div v-if="isLookupTable" class="rounded-lg bg-surface-subtle p-4 text-ink-2">
                {{ t('accessRules.editor.lookupTable') }}
                <AccessMatchingFields v-bind="matchingProps" v-model="draft" class="mt-4" />
              </div>

              <!-- No rule yet -->
              <div v-else-if="!rule" class="rounded-lg border border-dashed border-line-strong p-6 text-center" data-testid="access-rules-no-rule">
                <div class="font-medium">{{ t('accessRules.editor.noRuleTitle', { table: selected }) }}</div>
                <p class="mx-auto mt-1 max-w-md text-ink-muted">{{ live ? t('accessRules.editor.noRuleOn') : t('accessRules.editor.noRuleOff') }}</p>
                <UButton v-if="canPublish" class="mt-4" icon="i-heroicons-plus" data-testid="access-rules-add" @click="addRule">{{ t('accessRules.editor.addRule') }}</UButton>
              </div>

              <fieldset v-else :disabled="!canPublish" class="m-0 min-w-0 space-y-7 border-0 p-0">
                <!-- Rows -->
                <section>
                  <h4 class="font-semibold">{{ t('accessRules.editor.rows') }}</h4>
                  <p class="mt-0.5 text-xs text-ink-muted">{{ t('accessRules.editor.rowsHelp') }}</p>
                  <div class="mt-3 grid gap-2 sm:grid-cols-3" role="radiogroup" :aria-label="t('accessRules.editor.rows')">
                    <button
                      v-for="option in modeOptions" :key="option.value" type="button" role="radio"
                      :aria-checked="mode === option.value"
                      :data-testid="`access-rules-mode-${option.value}`"
                      class="rounded-lg border p-3 text-start transition-colors"
                      :class="mode === option.value ? 'border-primary-500 bg-primary-50 ring-1 ring-primary-500 dark:bg-primary-950/40' : 'border-line hover:bg-surface-subtle'"
                      @click="setMode(option.value)">
                      <span class="block font-medium">{{ option.label }}</span>
                      <span class="mt-0.5 block text-xs leading-snug text-ink-muted">{{ option.help }}</span>
                    </button>
                  </div>

                  <div v-if="mode !== 'all'" class="mt-3 rounded-lg border border-line p-4">
                    <div class="flex flex-wrap items-center gap-2 text-ink-2">
                      <span>{{ t('accessRules.editor.showRowsWhere') }}</span>
                      <USelect
                        :model-value="rule.company_column || ''" :options="columnOptions" class="w-48"
                        :placeholder="t('accessRules.editor.chooseColumn')" :aria-label="t('accessRules.editor.chooseColumn')"
                        data-testid="access-rules-filter-column"
                        @update:model-value="patchRule({ company_column: $event || '' })" />
                      <template v-if="mode === 'property'">
                        <span>{{ t('accessRules.editor.equalsProperty') }}</span>
                        <USelect :model-value="rule.row_attribute || ''" :options="propertyOptions(rule.row_attribute)" class="w-56"
                          :aria-label="t('accessRules.matching.personProperty')" data-testid="access-rules-property"
                          @update:model-value="patchRule({ row_attribute: $event })" />
                      </template>
                      <span v-else>{{ t('accessRules.editor.isGranted') }}</span>
                    </div>
                    <p v-if="problemFor('company_column')" class="mt-2 text-xs text-red-600 dark:text-red-400">{{ problemFor('company_column') }}</p>

                    <template v-if="mode === 'grant'">
                      <div v-if="draft.source_column != null" class="mt-3 flex flex-wrap items-center gap-2 text-ink-2">
                        <span>{{ t('accessRules.editor.typeValue') }}</span>
                        <UInput :model-value="rule.source || ''" class="w-48" :aria-label="t('accessRules.editor.typeValue')" @update:model-value="patchRule({ source: $event.trim() || null })" />
                      </div>
                      <p v-if="problemFor('source')" class="mt-2 text-xs text-red-600 dark:text-red-400">{{ problemFor('source') }}</p>
                      <div class="mt-3 border-t border-line pt-3">
                        <div class="flex items-center gap-2 text-xs text-ink-muted">
                          <span class="min-w-0 flex-1">{{ lookupSummary }}</span>
                          <UButton variant="link" color="primary" :padded="false" size="xs" data-testid="access-rules-edit-lookup" @click="lookupOpen = !lookupOpen">{{ lookupOpen ? t('accessRules.matching.hide') : t('accessRules.matching.edit') }}</UButton>
                        </div>
                        <AccessMatchingFields v-if="lookupOpen" v-bind="matchingProps" v-model="draft" class="mt-3" />
                        <p v-else-if="lookupIssues.length" class="mt-2 text-xs text-red-600 dark:text-red-400">{{ t(lookupIssues[0].key) }}</p>
                      </div>
                    </template>
                  </div>
                </section>

                <!-- Columns -->
                <section>
                  <h4 class="font-semibold">{{ t('accessRules.editor.columns') }}</h4>
                  <p class="mt-0.5 text-xs text-ink-muted">{{ t('accessRules.editor.columnsHelp') }}</p>
                  <p v-if="!tableColumns.length" class="mt-3 text-xs text-ink-muted">{{ t('accessRules.editor.noColumns') }}</p>
                  <template v-else>
                    <UInput v-if="tableColumns.length > 10" v-model="columnSearch" class="mt-3" size="sm" icon="i-heroicons-magnifying-glass" :placeholder="t('accessRules.editor.columnsSearch')" :aria-label="t('accessRules.editor.columnsSearch')" />
                    <div class="mt-3 max-h-80 overflow-y-auto rounded-lg border border-line">
                      <div v-for="(column, index) in shownColumns" :key="column" :class="index ? 'border-t border-line' : ''" class="px-3 py-2" :data-testid="`access-rules-column-${column}`">
                        <div class="flex items-center gap-3">
                          <span class="min-w-0 flex-1 truncate font-mono text-xs" dir="ltr">{{ column }}</span>
                          <span v-if="columnModeOf(column) !== 'everyone'" :class="columnModeOf(column) === 'hidden' ? 'bg-red-50 text-red-700 dark:bg-red-950/40 dark:text-red-300' : 'bg-amber-50 text-amber-800 dark:bg-amber-950/40 dark:text-amber-300'" class="rounded-full px-2 py-0.5 text-xs font-medium">
                            {{ columnModeOf(column) === 'hidden' ? t('accessRules.editor.tagHidden') : t('accessRules.editor.tagLimited') }}
                          </span>
                          <USelect :model-value="columnModeOf(column)" :options="columnModeOptions" size="sm" class="w-48"
                            :aria-label="t('accessRules.editor.columnAccess', { column })"
                            @update:model-value="setColumn(column, $event)" />
                        </div>
                        <div v-if="columnModeOf(column) === 'match'" class="mt-2 grid gap-2 ps-0 sm:grid-cols-2">
                          <USelect :model-value="matchOf(column).source" :options="propertyOptions(matchOf(column).source)" size="sm"
                            :aria-label="t('accessRules.editor.matchProperty')"
                            @update:model-value="setColumn(column, 'match', { ...matchOf(column), source: $event })" />
                          <!-- Groups and roles are picked from the workspace, so a typo or a
                               different case can't silently hide the column from them. -->
                          <USelectMenu v-if="principalNames(matchOf(column).source)" :model-value="matchOf(column).values"
                            :options="principalNames(matchOf(column).source)" multiple searchable size="sm"
                            :placeholder="t('accessRules.editor.choosePrincipals')" :aria-label="t('accessRules.editor.matchValues')"
                            :data-testid="`access-rules-column-${column}-values`"
                            @update:model-value="setColumn(column, 'match', { ...matchOf(column), values: $event })">
                            <template #label>
                              <span class="truncate">{{ matchOf(column).values.join(', ') || t('accessRules.editor.choosePrincipals') }}</span>
                            </template>
                          </USelectMenu>
                          <UInput v-else :model-value="matchOf(column).values.join(', ')" size="sm" :placeholder="t('accessRules.editor.matchValuesHint')"
                            :aria-label="t('accessRules.editor.matchValues')"
                            @update:model-value="setColumn(column, 'match', { ...matchOf(column), values: splitValues($event) })" />
                          <p v-if="unknownValues(matchOf(column)).length" class="text-xs text-amber-700 dark:text-amber-300 sm:col-span-2">
                            {{ t('accessRules.editor.unknownValues', { values: unknownValues(matchOf(column)).join(', ') }) }}
                          </p>
                          <p v-if="problemFor('column:' + column)" class="text-xs text-red-600 dark:text-red-400 sm:col-span-2">{{ problemFor('column:' + column) }}</p>
                        </div>
                      </div>
                    </div>
                    <p v-if="rule.columns" class="mt-2 text-xs text-ink-muted">{{ t('accessRules.editor.columnsClosed') }}</p>
                    <p v-if="problemFor('columns')" class="mt-2 text-xs text-red-600 dark:text-red-400">{{ problemFor('columns') }}</p>
                  </template>
                </section>
              </fieldset>
            </div>

            <!-- Preview -->
            <aside v-if="!isLookupTable" class="min-w-0 rounded-lg border border-line bg-surface-subtle p-4 md:sticky md:top-0" data-testid="access-rules-preview">
              <h4 class="font-semibold">{{ t('accessRules.preview.title') }}</h4>
              <p class="mt-0.5 text-xs text-ink-muted">{{ t('accessRules.preview.help') }}</p>
              <USelectMenu v-if="canChooseMember" v-model="reader" class="mt-3" searchable :options="readerOptions"
                value-attribute="value" option-attribute="label" :aria-label="t('accessRules.preview.title')" data-testid="access-rules-reader" />
              <div class="mt-3" aria-live="polite">
                <p v-if="!rule" class="text-xs text-ink-muted">{{ t('accessRules.preview.needsRule') }}</p>
                <p v-else-if="previewBlocked" class="text-xs text-ink-muted">{{ t('accessRules.preview.fixFirst') }}</p>
                <p v-else-if="previewError" class="text-xs text-amber-800 dark:text-amber-300" data-testid="access-rules-preview-error">{{ previewError }}</p>
                <template v-else-if="sample">
                  <div class="rounded-lg border border-line bg-surface px-3 py-2" :class="{ 'opacity-60': previewing }">
                    <div class="font-medium" data-testid="access-rules-preview-summary">{{ sample.row_count != null
                      ? t('accessRules.preview.summaryCount', { name: readerName, rows: sample.row_count.toLocaleString(), visible: sample.visible_column_count, total: tableColumns.length || sample.visible_column_count })
                      : t('accessRules.preview.summary', { name: readerName, rows: sample.data.length, visible: sample.visible_column_count, total: tableColumns.length || sample.visible_column_count }) }}</div>
                    <div v-if="sampleNote" class="mt-0.5 text-xs text-ink-2">{{ sampleNote }}</div>
                  </div>
                  <div v-if="sample.data.length" class="mt-2 overflow-x-auto rounded-lg border border-line bg-surface">
                    <table class="min-w-full text-xs">
                      <thead><tr><th v-for="column in sample.columns" :key="column" class="whitespace-nowrap border-b border-line px-2.5 py-1.5 text-start font-medium text-ink-muted" dir="ltr">{{ column }}</th></tr></thead>
                      <tbody><tr v-for="(row, i) in sample.data" :key="i"><td v-for="(cell, j) in row" :key="j" class="max-w-40 truncate whitespace-nowrap border-t border-line px-2.5 py-1.5" :title="String(cell ?? '')">{{ cell }}</td></tr></tbody>
                    </table>
                  </div>
                  <p class="mt-2 text-xs text-ink-muted">{{ t('accessRules.preview.sample') }}</p>
                </template>
                <p v-else-if="previewing" class="text-xs text-ink-muted"><Spinner class="me-1.5 inline h-3 w-3" />{{ t('accessRules.preview.loading') }}</p>
              </div>
            </aside>
          </div>
        </section>
      </template>
    </div>

    <!-- Footer: every action of this tab in one place -->
    <div class="-mx-5 -mb-1 flex flex-wrap items-center gap-3 border-t border-line px-6 pt-4" data-testid="access-rules-footer">
      <template v-if="licensed && !loading && !loadFailed">
        <template v-if="dirty && canPublish">
          <span class="h-2 w-2 rounded-full bg-amber-500" aria-hidden="true" />
          <span class="text-ink-2" data-testid="access-rules-change-count">{{ t('accessRules.footer.changes', { count: changeCount }, changeCount) }}</span>
          <UButton variant="link" color="gray" :padded="false" data-testid="access-rules-discard" @click="discard">{{ t('accessRules.footer.discard') }}</UButton>
        </template>
        <span v-else-if="!canPublish" class="text-xs text-ink-muted">{{ t('accessRules.footer.readOnly') }}</span>
        <span v-if="dirty && canPublish && problems.length" class="text-xs text-red-600 dark:text-red-400" data-testid="access-rules-problems">{{ t('accessRules.problems.count', { count: problems.length }, problems.length) }}</span>
        <span v-else-if="dirty && canPublish && !activationEnabled" class="text-xs text-ink-muted">{{ t('accessRules.footer.disabled') }}</span>
      </template>
      <div class="ms-auto flex gap-2">
        <template v-if="dirty && canPublish">
          <UButton color="white" @click="emit('close')">{{ t('common.close') }}</UButton>
          <UButton :disabled="!canSubmit" data-testid="access-rules-review" @click="openPublish">{{ t('accessRules.footer.publish') }}</UButton>
        </template>
        <UButton v-else data-testid="access-rules-done" @click="emit('close')">{{ t('accessRules.footer.done') }}</UButton>
      </div>
    </div>

    <!-- Dialogs mount only while open: a closed modal nested in the connection
         modal would hold that modal's opening transition forever. -->
    <!-- Publish -->
    <UModal v-if="publishOpen" v-model="publishOpen" :ui="{ width: 'sm:max-w-lg' }">
      <div class="p-6" data-testid="access-rules-publish-dialog">
        <h3 class="text-lg font-semibold">{{ turningOffByRemoval ? t('accessRules.publish.titleOff') : t('accessRules.publish.title') }}</h3>
        <p class="mt-1 text-sm text-ink-muted">{{ t('accessRules.publish.intro', { connection: connectionName }) }}</p>
        <ul v-if="!turningOffByRemoval" class="mt-4 divide-y divide-line rounded-lg border border-line text-sm">
          <li v-for="change in changes.tables" :key="change.table" class="px-3.5 py-2.5">
            <div class="flex items-center gap-2"><span class="font-medium" dir="ltr">{{ change.table }}</span><span class="text-xs text-ink-muted">{{ t('accessRules.publish.' + change.kind) }}</span></div>
            <div v-if="change.kind !== 'removed'" class="text-ink-2">{{ summarize(ruleFor(draft, change.table), columnsCache[change.table] || []) }}</div>
          </li>
          <li v-if="changes.settings" class="px-3.5 py-2.5 text-ink-2">{{ t('accessRules.publish.settings') }}</li>
        </ul>
        <p v-if="!live && !turningOffByRemoval" class="mt-3 text-sm text-ink-2">{{ t('accessRules.publish.hiddenNote') }}</p>
        <p v-if="turningOffByRemoval" class="mt-3 text-sm text-ink-2">{{ t('accessRules.turnOff.body', { connection: connectionName }) }}</p>
        <p v-else class="mt-3 text-sm text-ink-muted">{{ t('accessRules.publish.newRuns') }}</p>
        <p v-if="!turningOffByRemoval" class="mt-2 text-sm text-ink-muted">{{ t('accessRules.publish.later') }}</p>
        <p v-if="actionError" role="alert" class="mt-3 text-sm text-red-600 dark:text-red-400">{{ actionError }}</p>
        <div class="mt-6 flex justify-end gap-2">
          <UButton color="white" @click="publishOpen = false">{{ t('accessRules.publish.cancel') }}</UButton>
          <UButton :color="turningOffByRemoval ? 'red' : 'primary'" :loading="busy" data-testid="access-rules-confirm" @click="publish">
            {{ turningOffByRemoval ? t('accessRules.turnOff.confirm') : t('accessRules.publish.confirm') }}
          </UButton>
        </div>
      </div>
    </UModal>

    <!-- Turn off -->
    <UModal v-if="turnOffOpen" v-model="turnOffOpen" :ui="{ width: 'sm:max-w-lg' }">
      <div class="p-6" data-testid="access-rules-turn-off-dialog">
        <h3 class="text-lg font-semibold">{{ t('accessRules.turnOff.title') }}</h3>
        <p class="mt-2 text-sm text-ink-2">{{ t('accessRules.turnOff.body', { connection: connectionName }) }}</p>
        <p v-if="actionError" role="alert" class="mt-3 text-sm text-red-600 dark:text-red-400">{{ actionError }}</p>
        <div class="mt-6 flex justify-end gap-2">
          <UButton color="white" @click="turnOffOpen = false">{{ t('accessRules.publish.cancel') }}</UButton>
          <UButton color="red" :loading="busy" data-testid="access-rules-turn-off-confirm" @click="turnOff">{{ t('accessRules.turnOff.confirm') }}</UButton>
        </div>
      </div>
    </UModal>
  </div>
</template>

<script setup lang="ts">
import AccessMatchingFields from '~/components/datasources/AccessMatchingFields.vue'
import { useEnterprise } from '~/ee/composables/useEnterprise'
import { useCan } from '~/composables/usePermissions'
import {
  columnMatch, columnMode, emptyPolicy, isDirty, limitedColumns, lookupProblems, memberOptions, newRule,
  normalizePolicy, pendingChanges, policyProblems, rowMode, ruleFor, ruleProblems, splitValues,
  stable, tableStatus, withColumnAccess, withRowMode,
  type AccessPolicy, type AccessRule, type ColumnMatch, type ColumnMode, type RowMode, type TableStatus,
} from '~/utils/accessRules'

const props = defineProps<{ connectionId: string, connectionName?: string }>()
const emit = defineEmits<{ (e: 'dirty', value: boolean): void, (e: 'close'): void }>()
const { t } = useI18n()
const { hasFeature } = useEnterprise()
const { organization } = useOrganization()
const { data: signedInUser } = useAuth()

const root = '/connections/' + encodeURIComponent(props.connectionId) + '/company-policy'
const licensed = computed(() => hasFeature('rls'))
const canPublish = computed(() => useCan('manage_connections'))
const canChooseMember = computed(() => useCan('full_admin_access'))
const connectionName = computed(() => props.connectionName || '')

type Coverage = {
  counts: Record<string, number>, properties: string[], active: boolean, activation_enabled: boolean,
  tables: { table: string }[]
}
type Sample = { columns: string[], data: unknown[][], access_status: string, visible_column_count: number, row_count?: number | null }

const loading = ref(true)
const loadFailed = ref(false)
const draft = ref<AccessPolicy>(emptyPolicy())
const live = ref<AccessPolicy | null>(null)
const revision = ref('')
const coverage = ref<Coverage | null>(null)
const notice = ref('')
const busy = ref(false)
const actionError = ref('')

// ---------- list ----------
const search = ref('')
const filter = ref<'all' | 'protected' | 'missing'>('all')
const offset = ref(0)
const pageSize = 12
const filterOptions = computed(() => (['all', 'protected', 'missing'] as const).map(value => ({
  value, label: t('accessRules.filter.' + value) + (coverage.value ? ` (${coverage.value.counts[value] ?? 0})` : ''),
})))
const total = computed(() => coverage.value?.counts[filter.value] ?? 0)
const activationEnabled = computed(() => coverage.value?.activation_enabled !== false)
const matchingOpen = ref(false)

function errorText(error: any) {
  const detail = error?.data?.detail ?? error?.response?._data?.detail
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) return detail.map((e: any) => e?.msg).filter(Boolean).join(' · ')
  return ''
}

let generation = 0
async function loadCoverage() {
  const id = ++generation
  const { data, error } = await useMyFetch(root + '/coverage', {
    query: { search: search.value, status: filter.value, offset: offset.value, limit: pageSize },
  })
  if (id !== generation) return
  if (error.value) { coverage.value = null; loadFailed.value = true; return }
  coverage.value = data.value as Coverage
}
let searchTimer: ReturnType<typeof setTimeout> | undefined
watch(search, () => { clearTimeout(searchTimer); searchTimer = setTimeout(() => { offset.value = 0; loadCoverage() }, 250) })
watch(filter, () => { offset.value = 0; loadCoverage() })
watch(offset, loadCoverage)

function summarize(rule: AccessRule | undefined, columns: string[] = []) {
  if (!rule) return t('accessRules.summary.none')
  const mode = rowMode(rule)
  let text = mode === 'all' ? t('accessRules.summary.all')
    : !rule.company_column ? t('accessRules.summary.incomplete')
    : mode === 'property' ? t('accessRules.summary.property', { column: rule.company_column, property: propertyLabel(rule.row_attribute || '') })
    : t('accessRules.summary.grant', { column: rule.company_column })
  const limited = limitedColumns(rule, columns).length
  if (limited) text += ' · ' + t('accessRules.summary.columns', { count: limited }, limited)
  return text
}

const rows = computed(() => (coverage.value?.tables || []).map(({ table }) => {
  const status = tableStatus(table, draft.value, live.value)
  const rule = ruleFor(draft.value, table)
  const summary = status === 'lookup' ? t('accessRules.summary.lookup')
    : rule ? summarize(rule, columnsCache[table] || [])
    : ruleFor(live.value, table) ? t('accessRules.summary.removed')
    : live.value ? t('accessRules.summary.noneHidden') : t('accessRules.summary.none')
  return { table, status, summary }
}))

function badgeClass(status: TableStatus) {
  const tone: Record<TableStatus, string> = {
    protected: 'bg-green-50 text-green-700 dark:bg-green-950/40 dark:text-green-300',
    unpublished: 'bg-amber-50 text-amber-800 dark:bg-amber-950/40 dark:text-amber-300',
    hidden: 'bg-gray-100 text-gray-700 dark:bg-gray-800 dark:text-gray-300',
    open: 'bg-gray-100 text-gray-700 dark:bg-gray-800 dark:text-gray-300',
    lookup: 'bg-blue-50 text-blue-700 dark:bg-blue-950/40 dark:text-blue-300',
  }
  return 'inline-block whitespace-nowrap rounded-full px-2 py-0.5 text-xs font-medium ' + tone[status]
}

// ---------- matching settings (shared by every rule) ----------
function propertyLabel(source: string) {
  if (source === 'user.email') return t('accessRules.property.email')
  if (source === 'groups') return t('accessRules.property.groups')
  if (source === 'roles') return t('accessRules.property.roles')
  if (source.startsWith('custom.')) return t('accessRules.property.custom', { key: source.slice(7) })
  if (source.startsWith('profile.')) return t('accessRules.property.profile', { key: source.slice(8) })
  return source
}
function propertyOptions(current?: string | null) {
  const values = [...new Set([...(coverage.value?.properties || ['user.email', 'groups', 'roles']), current].filter(Boolean) as string[])]
  return values.map(value => ({ value, label: propertyLabel(value) }))
}
const lookupIssues = computed(() => lookupProblems(draft.value))
const matchingSummary = computed(() => {
  const who = draft.value.reader_source === 'entra' ? t('accessRules.matching.summaryEntra') : t('accessRules.matching.summaryEmail')
  return who + ' ' + lookupSummary.value
})
const lookupSummary = computed(() => draft.value.grants_table && draft.value.employee_column && draft.value.company_column
  ? t('accessRules.matching.lookupSummary', { table: draft.value.grants_table, person: draft.value.employee_column, value: draft.value.company_column })
  : t('accessRules.matching.lookupMissing'))
const matchingProps = computed(() => ({
  properties: propertyOptions(draft.value.grant_principal),
  problems: lookupIssues.value,
  searchTables: searchTables,
  loadColumns: loadColumns,
  disabled: !canPublish.value,
}))
async function searchTables(term: string) {
  const { data, error } = await useMyFetch(root + '/coverage', { query: { search: term, limit: 25 } })
  return error.value ? [] : ((data.value as Coverage).tables || []).map(row => row.table)
}

// ---------- columns ----------
const columnsCache = reactive<Record<string, string[]>>({})
async function loadColumns(table: string): Promise<string[]> {
  if (!table) return []
  if (columnsCache[table]) return columnsCache[table]
  const { data, error } = await useMyFetch(root + '/columns', { query: { table } })
  const list = error.value ? [] : (data.value as string[])
  if (!error.value) columnsCache[table] = list
  return list
}

// ---------- one table ----------
const selected = ref('')
const rule = computed(() => ruleFor(draft.value, selected.value))
const selectedStatus = computed(() => tableStatus(selected.value, draft.value, live.value))
const isLookupTable = computed(() => selectedStatus.value === 'lookup')
const mode = computed<RowMode>(() => rule.value ? rowMode(rule.value) : 'all')
const lookupOpen = ref(false)
const columnSearch = ref('')
const tableColumns = computed(() => [...new Set([...(columnsCache[selected.value] || []), ...Object.keys(rule.value?.columns || {})])])
const shownColumns = computed(() => {
  const term = columnSearch.value.trim().toLowerCase()
  return term ? tableColumns.value.filter(name => name.toLowerCase().includes(term)) : tableColumns.value
})
const columnOptions = computed(() => tableColumns.value.map(name => ({ value: name, label: name })))
const modeOptions = computed(() => [
  { value: 'all' as const, label: t('accessRules.editor.modeAll'), help: t('accessRules.editor.modeAllHelp') },
  { value: 'property' as const, label: t('accessRules.editor.modeProperty'), help: t('accessRules.editor.modePropertyHelp') },
  { value: 'grant' as const, label: t('accessRules.editor.modeGrant'), help: t('accessRules.editor.modeGrantHelp') },
])
const columnModeOptions = computed(() => [
  { value: 'everyone', label: t('accessRules.editor.columnEveryone') },
  { value: 'hidden', label: t('accessRules.editor.columnHidden') },
  { value: 'match', label: t('accessRules.editor.columnMatch') },
])

async function openTable(table: string) {
  selected.value = table
  notice.value = ''
  columnSearch.value = ''
  lookupOpen.value = !draft.value.grants_table
  await loadColumns(table)
}
function closeTable() { selected.value = '' }

function replaceRule(next: AccessRule | null) {
  const tables = draft.value.tables.filter(r => r.table !== selected.value)
  draft.value = { ...draft.value, tables: next ? [...tables, next].sort((a, b) => a.table.localeCompare(b.table)) : tables }
}
function patchRule(patch: Partial<AccessRule>) {
  if (rule.value) replaceRule({ ...rule.value, ...patch })
}
function addRule() {
  const fresh = newRule(selected.value, draft.value)
  const guess = (columnsCache[selected.value] || []).find(name => name.toLowerCase() === (draft.value.company_column || '').toLowerCase())
  replaceRule(guess ? { ...fresh, company_column: guess } : fresh)
  lookupOpen.value = rowMode(fresh) === 'grant' && !draft.value.grants_table
}
function removeRule() { replaceRule(null) }
function setMode(next: RowMode) {
  if (!rule.value) return
  replaceRule(withRowMode(rule.value, next, draft.value))
  if (next === 'grant' && !draft.value.grants_table) lookupOpen.value = true
}
function columnModeOf(column: string) { return rule.value ? columnMode(rule.value, column) : 'everyone' }
function matchOf(column: string) { return rule.value ? columnMatch(rule.value, column) : { source: 'groups', values: [] } }
function setColumn(column: string, next: ColumnMode, match?: ColumnMatch) {
  if (rule.value) replaceRule(withColumnAccess(rule.value, columnsCache[selected.value] || [], column, next, match))
}
const ruleIssues = computed(() => rule.value ? ruleProblems(rule.value, draft.value, columnsCache[selected.value] || []) : [])
function problemFor(field: string) {
  const found = ruleIssues.value.find(p => p.field === field)
  return found ? t(found.key) : ''
}

// ---------- preview ----------
const self = '__me__'
const reader = ref(self)
const members = ref<{ email: string, name: string }[]>([])
const readerOptions = computed(() => [
  { value: self, label: t('accessRules.preview.me') + (signedInUser.value?.email ? ` (${signedInUser.value.email})` : '') },
  ...members.value
    .filter(m => m.email.toLowerCase() !== String(signedInUser.value?.email || '').toLowerCase())
    .map(m => ({ value: m.email, label: m.name ? `${m.name} · ${m.email}` : m.email })),
])
const readerName = computed(() => {
  if (reader.value === self) return signedInUser.value?.name || signedInUser.value?.email || t('accessRules.preview.me')
  const member = members.value.find(m => m.email === reader.value)
  return member?.name || reader.value
})
const sample = ref<Sample | null>(null)
const previewing = ref(false)
const previewError = ref('')
const previewBlocked = computed(() => !!rule.value && (ruleIssues.value.length > 0 || (mode.value === 'grant' && lookupIssues.value.length > 0)
  || (draft.value.reader_source === 'entra' && lookupIssues.value.some(p => p.field === 'tenant_id'))))
const sampleNote = computed(() => {
  if (!sample.value) return ''
  const status = sample.value.access_status
  if (status === 'no_columns') return t('accessRules.preview.noColumns')
  if (status === 'denied') return t('accessRules.preview.denied')
  if (status === 'empty') return t('accessRules.preview.empty')
  return ''
})
let previewTimer: ReturnType<typeof setTimeout> | undefined
let previewRun = 0
async function runPreview() {
  const table = selected.value
  if (!rule.value || previewBlocked.value || isLookupTable.value) { sample.value = null; previewError.value = ''; return }
  const run = ++previewRun
  previewing.value = true
  previewError.value = ''
  const { data, error } = await useMyFetch(root + '/preview', {
    method: 'POST', body: serialize(draft.value),
    query: { table, member_email: reader.value === self ? undefined : reader.value },
  })
  if (run !== previewRun) return
  previewing.value = false
  if (error.value) {
    sample.value = null
    const status = (error.value as any)?.statusCode ?? (error.value as any)?.status
    const reason = errorText(error.value)
    previewError.value = status === 403 && !reason.toLowerCase().includes('sign in') ? t('accessRules.preview.adminOnly')
      : reason ? t('accessRules.preview.failed', { reason }) : t('accessRules.preview.failedGeneric')
    return
  }
  sample.value = data.value as Sample
}
watch([selected, () => stable(draft.value), reader], () => {
  clearTimeout(previewTimer)
  if (!selected.value) { sample.value = null; return }
  previewTimer = setTimeout(runPreview, 350)
})

// ---------- changes ----------
const dirty = computed(() => isDirty(draft.value, live.value))
watch(dirty, value => emit('dirty', value), { immediate: true })
const changes = computed(() => pendingChanges(draft.value, live.value))
const changeCount = computed(() => changes.value.tables.length + (changes.value.settings ? 1 : 0))
const problems = computed(() => policyProblems(draft.value))
const turningOffByRemoval = computed(() => !!live.value && draft.value.tables.length === 0)
const canSubmit = computed(() => dirty.value && canPublish.value && !problems.value.length && (activationEnabled.value || turningOffByRemoval.value))

function serialize(policy: AccessPolicy) {
  return JSON.parse(JSON.stringify({ ...policy, tenant_id: policy.reader_source === 'entra' ? policy.tenant_id : null }))
}

function discard() {
  draft.value = live.value ? normalizePolicy(live.value) : { ...normalizePolicy(draft.value), tables: [] }
  notice.value = ''
}

const publishOpen = ref(false)
function openPublish() {
  actionError.value = ''
  publishOpen.value = true
}
async function publish() {
  if (turningOffByRemoval.value) return turnOff()
  busy.value = true
  actionError.value = ''
  try {
    const { data, error } = await useMyFetch(root, { method: 'PUT', query: { revision: revision.value }, body: serialize(draft.value) })
    if (error.value) { actionError.value = t('accessRules.publish.failed', { reason: errorText(error.value) || t('accessRules.preview.failedGeneric') }); return }
    const result = data.value as { policy: AccessPolicy, revision: string }
    live.value = normalizePolicy(result.policy)
    draft.value = normalizePolicy(result.policy)
    revision.value = result.revision
    publishOpen.value = false
    selected.value = ''
    notice.value = t('accessRules.publish.done')
    await loadCoverage()
  } finally { busy.value = false }
}

const turnOffOpen = ref(false)
function openTurnOff() { actionError.value = ''; turnOffOpen.value = true }
async function turnOff() {
  busy.value = true
  actionError.value = ''
  try {
    const { error } = await useMyFetch(root, { method: 'DELETE', query: { revision: revision.value } })
    if (error.value) { actionError.value = t('accessRules.turnOff.failed', { reason: errorText(error.value) || t('accessRules.preview.failedGeneric') }); return }
    publishOpen.value = false
    turnOffOpen.value = false
    selected.value = ''
    await load()
    notice.value = t('accessRules.turnOff.done')
  } finally { busy.value = false }
}

// ---------- load ----------
async function load() {
  loading.value = true
  loadFailed.value = false
  try {
    const { data, error } = await useMyFetch(root)
    if (error.value) throw error.value
    const state = data.value as { policy: AccessPolicy | null, live: AccessPolicy | null, revision: string }
    live.value = state.live ? normalizePolicy(state.live) : null
    draft.value = normalizePolicy(state.policy)
    revision.value = state.revision
    await loadCoverage()
  } catch {
    loadFailed.value = true
  } finally {
    loading.value = false
  }
}
async function loadMembers() {
  if (!canChooseMember.value || !organization.value?.id) return
  const { data } = await useMyFetch('/organizations/' + organization.value.id + '/members')
  members.value = memberOptions(data.value)
}

// The workspace's group and role names, for column limits by group or role.
const groupNames = ref<string[] | null>(null)
const roleNames = ref<string[] | null>(null)
async function loadPrincipals() {
  if (!organization.value?.id) return
  const base = '/organizations/' + organization.value.id
  const [groups, roles] = await Promise.all([useMyFetch(base + '/groups'), useMyFetch(base + '/roles')])
  const names = (rows: unknown) => Array.isArray(rows) ? [...new Set(rows.map((r: any) => String(r?.name || '')).filter(Boolean))].sort() : null
  groupNames.value = groups.error.value ? null : names(groups.data.value)
  roleNames.value = roles.error.value ? null : names(roles.data.value)
}
function principalNames(source: string) {
  return source === 'groups' ? groupNames.value : source === 'roles' ? roleNames.value : null
}
function unknownValues(match: ColumnMatch) {
  const known = principalNames(match.source)
  return known ? match.values.filter(v => !known.includes(v)) : []
}
watch(licensed, enabled => {
  if (!enabled) { loading.value = false; return }
  load()
  loadMembers()
  loadPrincipals()
}, { immediate: true })

</script>
