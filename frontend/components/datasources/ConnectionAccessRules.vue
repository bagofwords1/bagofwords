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
              <p class="mt-1 leading-relaxed text-ink-muted">{{ live?.default_rule ? t('accessRules.introOnDefault') : live ? t('accessRules.introOn') : t('accessRules.introOff') }}</p>
            </div>
            <div class="flex items-center gap-2.5 rounded-full border border-line px-3 py-1.5" data-testid="access-rules-status">
              <span class="h-2 w-2 rounded-full" :class="live ? 'bg-green-500' : 'bg-gray-400'" aria-hidden="true" />
              <span class="font-medium">{{ live ? t('accessRules.statusLive', { count: liveProtectedCount }, liveProtectedCount) : t('accessRules.statusOff') }}</span>
              <UButton v-if="live && canPublish" variant="link" color="primary" :padded="false" size="sm" data-testid="access-rules-turn-off" @click="openTurnOff">{{ t('accessRules.turnOffAction') }}</UButton>
            </div>
          </div>

          <!-- Default rule: one rule for every table that has the filter column -->
          <div class="mt-5 rounded-lg border border-line" data-testid="access-rules-default">
            <div class="flex items-start gap-3 px-4 py-3">
              <UIcon name="i-heroicons-squares-2x2" class="mt-0.5 h-5 w-5 shrink-0 text-ink-muted" />
              <div class="min-w-0 flex-1">
                <div class="font-medium">{{ t('accessRules.defaultRule.title') }}</div>
                <p class="mt-0.5 text-xs leading-relaxed text-ink-muted">{{ draft.default_rule ? t('accessRules.defaultRule.onHelp') : t('accessRules.defaultRule.offHelp') }}</p>
              </div>
              <UToggle :model-value="!!draft.default_rule" :disabled="!canPublish" :aria-label="t('accessRules.defaultRule.title')"
                data-testid="access-rules-default-toggle" @update:model-value="toggleDefaultRule" />
            </div>
            <fieldset v-if="draft.default_rule" :disabled="!canPublish" class="m-0 min-w-0 space-y-4 border-0 border-t border-line px-4 py-4">
              <div>
                <label class="flex flex-wrap items-center gap-2 text-ink-2" for="access-rules-default-columns">
                  <span>{{ t('accessRules.defaultRule.filterBy') }}</span>
                  <UInput id="access-rules-default-columns" v-model="defaultColumnsInput" class="w-64" dir="ltr"
                    :placeholder="t('accessRules.defaultRule.filterPlaceholder')" data-testid="access-rules-default-columns" />
                  <span>{{ t('accessRules.editor.isGranted') }}</span>
                </label>
                <p class="mt-1.5 text-xs text-ink-muted">{{ t('accessRules.defaultRule.filterHelp') }}</p>
                <p v-if="defaultIssues.length" class="mt-1.5 text-xs text-red-600 dark:text-red-400">{{ t(defaultIssues[0].key) }}</p>
                <div class="mt-2 flex items-center gap-2 text-xs text-ink-muted">
                  <span class="min-w-0 flex-1">{{ lookupSummary }}</span>
                  <UButton variant="link" color="primary" :padded="false" size="xs" data-testid="access-rules-default-lookup" @click="matchingOpen = true">{{ t('accessRules.matching.edit') }}</UButton>
                </div>
                <p v-if="lookupIssues.length" class="mt-1 text-xs text-red-600 dark:text-red-400">{{ t(lookupIssues[0].key) }}</p>
              </div>
              <div>
                <div class="text-ink-2">{{ t('accessRules.defaultRule.without') }}</div>
                <div class="mt-2 grid gap-2 sm:grid-cols-2" role="radiogroup" :aria-label="t('accessRules.defaultRule.without')">
                  <button
                    v-for="option in withoutOptions" :key="option.value" type="button" role="radio"
                    :aria-checked="draft.default_rule.without_column === option.value"
                    :data-testid="`access-rules-default-without-${option.value}`"
                    class="rounded-lg border p-3 text-start transition-colors"
                    :class="draft.default_rule.without_column === option.value ? 'border-primary-500 bg-primary-50 ring-1 ring-primary-500 dark:bg-primary-950/40' : 'border-line hover:bg-surface-subtle'"
                    @click="setWithoutColumn(option.value)">
                    <span class="block font-medium">{{ option.label }}</span>
                    <span class="mt-0.5 block text-xs leading-snug text-ink-muted">{{ option.help }}</span>
                  </button>
                </div>
              </div>
              <p v-if="coverage && coverageWithDefault && !defaultIssues.length && !lookupIssues.length" class="text-xs text-ink-2" data-testid="access-rules-default-counts">
                {{ t('accessRules.defaultRule.counts', defaultCounts) }}
                <button v-if="defaultCounts.attention" type="button" class="ms-1 font-medium text-red-600 underline dark:text-red-400" @click="filter = 'conflict'">
                  {{ t('accessRules.defaultRule.attention', { count: defaultCounts.attention }, defaultCounts.attention) }}
                </button>
              </p>
            </fieldset>
          </div>

          <!-- Row filter exceptions: people who see every row (columns still limited) -->
          <div class="mt-3 rounded-lg border border-line" data-testid="access-rules-exemptions">
            <div class="flex items-start gap-3 px-4 py-3">
              <UIcon name="i-heroicons-shield-check" class="mt-0.5 h-5 w-5 shrink-0 text-ink-muted" />
              <div class="min-w-0 flex-1">
                <div class="flex flex-wrap items-center gap-2">
                  <span class="font-medium">{{ t('accessRules.exemptions.title') }}</span>
                  <span v-if="draft.row_exemptions.length" class="rounded-full bg-amber-50 px-2 py-0.5 text-xs font-medium text-amber-800 dark:bg-amber-950/40 dark:text-amber-300" data-testid="access-rules-exemptions-count">
                    {{ t('accessRules.exemptions.count', { count: draft.row_exemptions.length }, draft.row_exemptions.length) }}
                  </span>
                </div>
                <p class="mt-0.5 text-xs leading-relaxed text-ink-muted">{{ t('accessRules.exemptions.help') }}</p>
              </div>
            </div>
            <div class="border-t border-line px-4 py-3">
              <ul v-if="exemptionRows.length" class="space-y-1.5" :aria-label="t('accessRules.exemptions.title')">
                <li v-for="row in exemptionRows" :key="row.key" class="flex items-center gap-3 rounded-md px-2 py-1.5 hover:bg-surface-subtle"
                  :data-testid="`access-rules-exemption-${row.key}`">
                  <UIcon :name="row.icon" class="h-4 w-4 shrink-0" :class="row.unknown ? 'text-red-600 dark:text-red-400' : 'text-ink-muted'" />
                  <span class="min-w-0 flex-1">
                    <span class="block truncate" :class="row.unknown ? 'text-red-700 dark:text-red-300' : 'font-medium'">{{ row.label }}</span>
                    <span class="block truncate text-xs" :class="row.unknown ? 'text-red-600 dark:text-red-400' : 'text-ink-muted'">{{ row.detail }}</span>
                  </span>
                  <UTooltip v-if="row.synced" :text="t('accessRules.exemptions.syncedHelp')">
                    <span class="inline-flex items-center gap-1 rounded-full bg-blue-50 px-2 py-0.5 text-xs font-medium text-blue-700 dark:bg-blue-950/40 dark:text-blue-300" data-testid="access-rules-exemption-synced">
                      <UIcon name="i-heroicons-arrow-path" class="h-3 w-3" />{{ t('accessRules.exemptions.synced') }}
                    </span>
                  </UTooltip>
                  <UButton v-if="canPublish" color="gray" variant="ghost" size="xs" icon="i-heroicons-x-mark"
                    :aria-label="t('accessRules.exemptions.remove', { name: row.label })" :data-testid="`access-rules-exemption-remove-${row.key}`"
                    @click="removeExemption(row.item)" />
                </li>
              </ul>
              <p v-else class="text-xs text-ink-muted" data-testid="access-rules-exemptions-empty">{{ t('accessRules.exemptions.empty') }}</p>
              <p v-if="unknownExemptions.length" class="mt-2 text-xs text-red-600 dark:text-red-400" role="alert">{{ t('accessRules.exemptions.unknownHelp') }}</p>
              <p v-if="syncedExemptions.length" class="mt-2 flex items-start gap-1.5 text-xs text-amber-800 dark:text-amber-300" data-testid="access-rules-exemptions-synced-warning">
                <UIcon name="i-heroicons-exclamation-triangle" class="mt-0.5 h-3.5 w-3.5 shrink-0" />{{ t('accessRules.exemptions.syncedHelp') }}
              </p>
              <USelectMenu v-if="canPublish" class="mt-3 max-w-md" :model-value="undefined" :options="exemptionOptions" searchable
                :searchable-placeholder="t('accessRules.exemptions.add')" option-attribute="label" by="key"
                :search-attributes="['label', 'detail']" :aria-label="t('accessRules.exemptions.add')"
                data-testid="access-rules-exemptions-add" @update:model-value="addExemption">
                <template #label><span class="truncate text-ink-muted">{{ t('accessRules.exemptions.add') }}</span></template>
                <template #option="{ option }">
                  <UIcon :name="option.icon" class="h-4 w-4 shrink-0 text-ink-muted" />
                  <span class="min-w-0 flex-1 truncate">{{ option.label }}</span>
                  <span class="shrink-0 text-xs text-ink-muted">{{ option.detail }}</span>
                </template>
                <template #option-empty="{ query }">{{ t('accessRules.exemptions.noMatch', { term: query }) }}</template>
              </USelectMenu>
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
            <UButton v-if="rule && canPublish" :color="draft.default_rule ? 'gray' : 'red'" variant="ghost" size="sm"
              :icon="draft.default_rule ? 'i-heroicons-arrow-uturn-left' : 'i-heroicons-trash'" data-testid="access-rules-remove" @click="removeRule">
              {{ draft.default_rule ? t('accessRules.editor.useDefault') : t('accessRules.editor.removeRule') }}
            </UButton>
          </div>

          <div class="mt-4 grid gap-6 md:grid-cols-[minmax(0,1fr)_19rem] md:items-start">
            <div class="min-w-0">
              <!-- The grant table itself -->
              <div v-if="isLookupTable" class="rounded-lg bg-surface-subtle p-4 text-ink-2">
                {{ t('accessRules.editor.lookupTable') }}
                <AccessMatchingFields v-bind="matchingProps" v-model="draft" class="mt-4" />
              </div>

              <!-- Covered by the default rule (no rule of its own) -->
              <div v-else-if="!rule && draft.default_rule" class="rounded-lg border border-line p-5" data-testid="access-rules-default-table">
                <div class="flex items-center gap-2 font-medium">
                  <span>{{ selectedStatus === 'default' || selectedStatus === 'allRows' ? t('accessRules.editor.followsDefault') : t('accessRules.editor.notCovered') }}</span>
                </div>
                <p class="mt-1 text-ink-2">{{
                  selectedStatus === 'default' ? t('accessRules.editor.followsDefaultGrant', { column: selectedInfo?.filter_column || '' })
                  : selectedStatus === 'allRows' ? t('accessRules.editor.followsDefaultAll', { columns: defaultColumnsText })
                  : selectedStatus === 'excluded' ? t('accessRules.editor.excludedBody')
                  : selectedStatus === 'attention' ? t('accessRules.editor.conflictBody')
                  : t('accessRules.editor.hiddenNoColumn', { columns: defaultColumnsText }) }}</p>
                <p v-if="selectedStatus === 'attention' && checkProblems.find(p => p.table === selected)" class="mt-1 text-xs text-red-600 dark:text-red-400">
                  {{ checkProblems.find(p => p.table === selected)?.message }}
                </p>
                <div v-if="canPublish" class="mt-4 flex flex-wrap gap-2">
                  <UButton icon="i-heroicons-plus" data-testid="access-rules-add" @click="addRule">{{ t('accessRules.editor.ownRule') }}</UButton>
                  <UButton v-if="selectedHidden" color="white" icon="i-heroicons-arrow-uturn-left" data-testid="access-rules-unhide" @click="hideSelected(false)">{{ t('accessRules.editor.useDefault') }}</UButton>
                  <UButton v-else-if="selectedStatus !== 'hidden'" color="white" icon="i-heroicons-eye-slash" data-testid="access-rules-hide" @click="hideSelected(true)">{{ t('accessRules.editor.hideTable') }}</UButton>
                </div>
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
                  <div class="mt-3 grid gap-2 sm:grid-cols-2" role="radiogroup" :aria-label="t('accessRules.editor.rows')">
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
                      <span v-else-if="mode === 'listed'">{{ t('accessRules.editor.isListed') }}</span>
                      <span v-else>{{ t('accessRules.editor.isGranted') }}</span>
                    </div>
                    <p v-if="problemFor('company_column')" class="mt-2 text-xs text-red-600 dark:text-red-400">{{ problemFor('company_column') }}</p>

                    <!-- Listed values: who sees which values, typed into the rule itself. -->
                    <div v-if="mode === 'listed'" class="mt-3 space-y-2" data-testid="access-rules-listed">
                      <div v-for="(entry, index) in rule.row_values || []" :key="index"
                        class="rounded-md border border-line bg-surface-subtle p-3" :data-testid="`access-rules-listed-${index}`">
                        <div class="flex flex-wrap items-center gap-2 text-ink-2">
                          <USelect :model-value="entry.readers.source" :options="propertyOptions(entry.readers.source)" size="sm" class="w-44"
                            :aria-label="t('accessRules.editor.listedWho')" :data-testid="`access-rules-listed-${index}-source`"
                            @update:model-value="patchListed(index, { readers: { source: $event, values: [] } })" />
                          <USelectMenu v-if="listedReaderOptions(entry.readers.source)" :model-value="entry.readers.values"
                            :options="listedReaderOptions(entry.readers.source)!" multiple searchable size="sm" class="min-w-0 flex-1"
                            :placeholder="t('accessRules.editor.choosePrincipals')" :aria-label="t('accessRules.editor.listedWho')"
                            :data-testid="`access-rules-listed-${index}-readers`"
                            @update:model-value="patchListed(index, { readers: { ...entry.readers, values: $event } })">
                            <template #label>
                              <span class="truncate">{{ entry.readers.values.join(', ') || t('accessRules.editor.choosePrincipals') }}</span>
                            </template>
                          </USelectMenu>
                          <UInput v-else :model-value="entry.readers.values.join(', ')" size="sm" class="min-w-0 flex-1" dir="ltr"
                            :placeholder="t('accessRules.editor.matchValuesHint')" :aria-label="t('accessRules.editor.listedWho')"
                            :data-testid="`access-rules-listed-${index}-readers`"
                            @update:model-value="patchListed(index, { readers: { ...entry.readers, values: splitValues($event) } })" />
                        </div>
                        <div class="mt-2 flex flex-wrap items-center gap-2 text-ink-2">
                          <span class="text-xs">{{ t('accessRules.editor.listedSees', { column: rule.company_column || t('accessRules.editor.listedColumn') }) }}</span>
                          <UInput :model-value="entry.values.join(', ')" size="sm" class="min-w-0 flex-1" dir="ltr"
                            :placeholder="t('accessRules.editor.listedValuesHint')" :aria-label="t('accessRules.editor.listedValues')"
                            :data-testid="`access-rules-listed-${index}-values`"
                            @update:model-value="patchListed(index, { values: splitValues($event) })" />
                          <UButton color="gray" variant="ghost" size="xs" icon="i-heroicons-trash" :aria-label="t('accessRules.editor.listedRemove')"
                            :data-testid="`access-rules-listed-${index}-remove`" @click="removeListed(index)" />
                        </div>
                        <p v-if="unknownValues(entry.readers).length" class="mt-2 text-xs text-amber-700 dark:text-amber-300">
                          {{ t(entry.readers.source === 'user.email' ? 'accessRules.editor.unknownMembers' : 'accessRules.editor.unknownValues', { values: unknownValues(entry.readers).join(', ') }) }}
                        </p>
                        <p v-if="problemFor('row_values:' + index)" class="mt-2 text-xs text-red-600 dark:text-red-400">{{ problemFor('row_values:' + index) }}</p>
                      </div>
                      <UButton color="white" size="xs" icon="i-heroicons-plus" data-testid="access-rules-listed-add" @click="addListed">{{ t('accessRules.editor.listedAdd') }}</UButton>
                      <p v-if="problemFor('row_values')" class="text-xs text-red-600 dark:text-red-400">{{ problemFor('row_values') }}</p>
                      <p class="text-xs text-ink-muted">{{ t('accessRules.editor.listedHelp') }}</p>
                    </div>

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
                <p v-if="!effectiveRule" class="text-xs text-ink-muted">{{ draft.default_rule ? t('accessRules.preview.hiddenTable') : t('accessRules.preview.needsRule') }}</p>
                <p v-else-if="previewBlocked" class="text-xs text-ink-muted">{{ t('accessRules.preview.fixFirst') }}</p>
                <p v-else-if="previewError" class="text-xs text-amber-800 dark:text-amber-300" data-testid="access-rules-preview-error">{{ previewError }}</p>
                <template v-else-if="sample">
                  <div class="rounded-lg border border-line bg-surface px-3 py-2" :class="{ 'opacity-60': previewing }">
                    <div class="font-medium" data-testid="access-rules-preview-summary">{{ sample.row_count != null
                      ? t('accessRules.preview.summaryCount', { name: readerName, rows: sample.row_count.toLocaleString(), visible: sample.visible_column_count, total: tableColumns.length || sample.visible_column_count })
                      : t('accessRules.preview.summary', { name: readerName, rows: sample.data.length, visible: sample.visible_column_count, total: tableColumns.length || sample.visible_column_count }) }}</div>
                    <div v-if="sample.row_exemption" class="mt-1 flex items-start gap-1.5 text-xs text-amber-800 dark:text-amber-300" data-testid="access-rules-preview-exemption">
                      <UIcon name="i-heroicons-shield-check" class="mt-0.5 h-3.5 w-3.5 shrink-0" />
                      <span>{{ t('accessRules.preview.exempt', { type: exemptionTypeLabel(sample.row_exemption.principal_type).toLowerCase(), name: exemptionName(sample.row_exemption) }) }}</span>
                    </div>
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
          <li v-if="changes.exemptions" class="px-3.5 py-2.5" data-testid="access-rules-publish-exemptions">
            <div class="font-medium">{{ t('accessRules.publish.exemptions') }}</div>
            <div class="text-ink-2">{{ draft.row_exemptions.length
              ? t('accessRules.publish.exemptionsList', { names: exemptionNamesText })
              : t('accessRules.publish.exemptionsNone') }}</div>
          </li>
          <li v-if="changes.defaultRule" class="px-3.5 py-2.5" data-testid="access-rules-publish-default">
            <div class="font-medium">{{ !draft.default_rule ? t('accessRules.publish.defaultRemoved') : live?.default_rule ? t('accessRules.publish.defaultChanged') : t('accessRules.publish.defaultAdded') }}</div>
            <div v-if="draft.default_rule" class="text-ink-2" dir="auto">{{ t('accessRules.summary.default', { column: defaultColumnsText }) }}</div>
          </li>
        </ul>
        <div v-if="draft.default_rule && !turningOffByRemoval" class="mt-3 text-sm" aria-live="polite" data-testid="access-rules-publish-check">
          <p v-if="checking" class="text-ink-muted"><Spinner class="me-1.5 inline h-3 w-3" />{{ t('accessRules.publish.checking') }}</p>
          <p v-else-if="checkResult && !checkProblems.length" class="text-ink-2" data-testid="access-rules-publish-coverage">
            {{ t('accessRules.publish.coverage', { filtered: (checkResult.counts.default ?? 0) + (checkResult.counts.rule ?? 0), all: checkResult.counts.all_rows ?? 0, hidden: (checkResult.counts.hidden ?? 0) + (checkResult.counts.excluded ?? 0) }) }}
          </p>
          <div v-if="checkProblems.length" class="rounded-lg border border-red-200 bg-red-50/60 p-3 dark:border-red-900/60 dark:bg-red-950/30" data-testid="access-rules-publish-problems">
            <div class="font-medium text-red-700 dark:text-red-300">{{ t('accessRules.publish.problemsTitle', { count: checkProblems.length }, checkProblems.length) }}</div>
            <ul class="mt-1.5 max-h-40 space-y-1 overflow-y-auto text-xs text-ink-2">
              <li v-for="problem in checkProblems.slice(0, 50)" :key="problem.table"><span class="font-medium" dir="ltr">{{ problem.table }}</span> · {{ problem.message }}</li>
            </ul>
            <UButton v-if="checkProblems.some(p => !ruleFor(draft, p.table))" class="mt-2" size="xs" color="white" data-testid="access-rules-hide-problems" @click="hideProblemTables">
              {{ t('accessRules.publish.hideProblems') }}
            </UButton>
          </div>
        </div>
        <p v-if="!live && !turningOffByRemoval && !draft.default_rule" class="mt-3 text-sm text-ink-2">{{ t('accessRules.publish.hiddenNote') }}</p>
        <p v-if="turningOffByRemoval" class="mt-3 text-sm text-ink-2">{{ t('accessRules.turnOff.body', { connection: connectionName }) }}</p>
        <p v-else class="mt-3 text-sm text-ink-muted">{{ t('accessRules.publish.newRuns') }}</p>
        <p v-if="!turningOffByRemoval" class="mt-2 text-sm text-ink-muted">{{ t('accessRules.publish.later') }}</p>
        <p v-if="actionError" role="alert" class="mt-3 text-sm text-red-600 dark:text-red-400">{{ actionError }}</p>
        <div class="mt-6 flex justify-end gap-2">
          <UButton color="white" @click="publishOpen = false">{{ t('accessRules.publish.cancel') }}</UButton>
          <UButton :color="turningOffByRemoval ? 'red' : 'primary'" :loading="busy" :disabled="!canConfirm" data-testid="access-rules-confirm" @click="publish">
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
  columnMatch, columnMode, defaultRuleProblems, emptyPolicy, isDirty, isEmptyPolicy, limitedColumns, lookupProblems,
  memberOptions, newRule, normalizePolicy, pendingChanges, policyProblems, rowMode, rowStatus, ruleFor, ruleProblems,
  exemptionKey, setTableHidden, splitValues, stable, withColumnAccess, withDefaultRule, withExemption, withRowMode,
  type AccessPolicy, type AccessRule, type ExemptionType, type RowExemption, type ColumnMatch, type ColumnMode, type RowValueEntry, type CoverageStatus, type RowMode, type TableStatus,
} from '~/utils/accessRules'

const props = defineProps<{ connectionId: string, connectionName?: string }>()
const emit = defineEmits<{ (e: 'dirty', value: boolean): void, (e: 'close'): void }>()
const { t, locale } = useI18n()
const { hasFeature } = useEnterprise()
const { organization } = useOrganization()
const { data: signedInUser } = useAuth()

const root = '/connections/' + encodeURIComponent(props.connectionId) + '/company-policy'
const licensed = computed(() => hasFeature('rls'))
const canPublish = computed(() => useCan('manage_connections'))
const canChooseMember = computed(() => useCan('full_admin_access'))
const connectionName = computed(() => props.connectionName || '')

type CoverageRow = { table: string, status?: CoverageStatus | null, filter_column?: string | null, pending?: boolean }
type Coverage = {
  counts: Record<string, number>, properties: string[], active: boolean, activation_enabled: boolean,
  tables: CoverageRow[]
}
type CheckProblem = { table: string, message: string, origin?: string }
type Sample = { columns: string[], data: unknown[][], access_status: string, visible_column_count: number, row_count?: number | null,
  row_exemption?: RowExemption | null }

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
const filter = ref('all')
const offset = ref(0)
const pageSize = 12
// With a default rule the list filters by where each table's access comes
// from (the backend's coverage statuses); without one, as before.
const filterValues = computed(() => draft.value.default_rule
  ? ['all', 'default', 'all_rows', 'hidden', 'excluded', 'rule', 'conflict', 'pending']
  : ['all', 'protected', 'missing'])
const filterOptions = computed(() => filterValues.value.map(value => ({
  value, label: t('accessRules.filter.' + value) + (coverage.value ? ` (${coverage.value.counts[value] ?? 0})` : ''),
})))
watch(filterValues, values => { if (!values.includes(filter.value)) filter.value = 'all' })
const total = computed(() => coverage.value?.counts[filter.value] ?? 0)
const activationEnabled = computed(() => coverage.value?.activation_enabled !== false)
const matchingOpen = ref(false)

function errorProblems(error: any): CheckProblem[] {
  const problems = error?.data?.problems ?? error?.response?._data?.problems
  return Array.isArray(problems) ? problems : []
}
function errorText(error: any) {
  const detail = error?.data?.detail ?? error?.response?._data?.detail
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) return detail.map((e: any) => e?.msg).filter(Boolean).join(' · ')
  return ''
}

let generation = 0
let coverageDraft: unknown = null
async function loadCoverage() {
  const id = ++generation
  // POST the in-browser draft: only the backend can resolve a default rule
  // against the whole catalog. A draft that isn't complete yet (the editor
  // shows what's missing) keeps the last complete one.
  if (!policyProblems(draft.value).length) coverageDraft = isEmptyPolicy(draft.value) ? null : serialize(draft.value)
  const withDefault = !!(coverageDraft as AccessPolicy | null)?.default_rule
  const { data, error } = await useMyFetch(root + '/coverage', {
    method: 'POST', body: { policy: coverageDraft },
    query: { search: search.value, status: filter.value, offset: offset.value, limit: pageSize },
  })
  if (id !== generation) return
  if (error.value) {
    // Once the list has loaded, a refused refresh keeps the last result.
    if (!coverage.value) loadFailed.value = true
    return
  }
  coverage.value = data.value as Coverage
  coverageWithDefault.value = withDefault
  for (const row of coverage.value.tables) tableInfo[row.table] = row
}
// Where each seen table's access comes from under the draft (from coverage).
const tableInfo = reactive<Record<string, CoverageRow>>({})
// Whether the coverage shown was computed with a default rule. While a new
// default rule is incomplete the list keeps showing the last complete state.
const coverageWithDefault = ref(false)
const listDraft = computed(() => draft.value.default_rule && !coverageWithDefault.value
  ? { ...draft.value, default_rule: null } : draft.value)
let searchTimer: ReturnType<typeof setTimeout> | undefined
watch(search, () => { clearTimeout(searchTimer); searchTimer = setTimeout(() => { offset.value = 0; loadCoverage() }, 250) })
watch(filter, () => { offset.value = 0; loadCoverage() })
watch(offset, loadCoverage)
let draftTimer: ReturnType<typeof setTimeout> | undefined
watch(() => stable(draft.value), (now, before) => {
  if (loading.value || now === before) return
  clearTimeout(draftTimer)
  draftTimer = setTimeout(loadCoverage, 400)
})

function summarize(rule: AccessRule | undefined, columns: string[] = []) {
  if (!rule) return t('accessRules.summary.none')
  const mode = rowMode(rule)
  let text = mode === 'all' ? t('accessRules.summary.all')
    : !rule.company_column ? t('accessRules.summary.incomplete')
    : mode === 'property' ? t('accessRules.summary.property', { column: rule.company_column, property: propertyLabel(rule.row_attribute || '') })
    : mode === 'listed' ? t('accessRules.summary.listed', { column: rule.company_column, count: rule.row_values?.length || 0 }, rule.row_values?.length || 0)
    : t('accessRules.summary.grant', { column: rule.company_column })
  const limited = limitedColumns(rule, columns).length
  if (limited) text += ' · ' + t('accessRules.summary.columns', { count: limited }, limited)
  return text
}

// "company_id or org_id", in the reader's language.
const defaultColumnsText = computed(() => {
  const columns = draft.value.default_rule?.filter_columns || []
  try { return new Intl.ListFormat(locale.value, { type: 'disjunction' }).format(columns) } catch { return columns.join(', ') }
})
function defaultSummary(info: CoverageRow | undefined) {
  switch (info?.status) {
    case 'default': return t('accessRules.summary.default', { column: info.filter_column || '' })
    case 'all_rows': return t('accessRules.summary.defaultAll', { columns: defaultColumnsText.value })
    case 'excluded': return t('accessRules.summary.excluded')
    case 'conflict': return t('accessRules.summary.conflict')
    default: return t('accessRules.summary.defaultHidden', { columns: defaultColumnsText.value })
  }
}
const rows = computed(() => (coverage.value?.tables || []).map((row) => {
  const table = row.table
  const status = rowStatus(table, listDraft.value, live.value, row)
  const rule = ruleFor(draft.value, table)
  const summary = status === 'lookup' ? t('accessRules.summary.lookup')
    : rule ? summarize(rule, columnsCache[table] || [])
    : listDraft.value.default_rule ? defaultSummary(row)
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
    own: 'bg-green-50 text-green-700 dark:bg-green-950/40 dark:text-green-300',
    default: 'bg-green-50 text-green-700 dark:bg-green-950/40 dark:text-green-300',
    allRows: 'bg-gray-100 text-gray-700 dark:bg-gray-800 dark:text-gray-300',
    excluded: 'bg-gray-100 text-gray-700 dark:bg-gray-800 dark:text-gray-300',
    attention: 'bg-red-50 text-red-700 dark:bg-red-950/40 dark:text-red-300',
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

// ---------- default rule ----------
const defaultIssues = computed(() => defaultRuleProblems(draft.value))
const liveProtectedCount = computed(() => coverage.value?.counts.protected ?? live.value?.tables.length ?? 0)
function toggleDefaultRule(on: boolean) {
  draft.value = withDefaultRule(draft.value, on)
  if (on && lookupIssues.value.length) matchingOpen.value = true
}
function setDefaultColumns(text: string) {
  if (!draft.value.default_rule) return
  draft.value = { ...draft.value, default_rule: { ...draft.value.default_rule, filter_columns: splitValues(text) } }
}
function setWithoutColumn(value: 'hidden' | 'all_rows') {
  if (!draft.value.default_rule) return
  draft.value = { ...draft.value, default_rule: { ...draft.value.default_rule, without_column: value } }
}
const defaultCounts = computed(() => {
  const counts = coverage.value?.counts || {}
  return {
    filtered: counts.default ?? 0, all: counts.all_rows ?? 0,
    hidden: (counts.hidden ?? 0) + (counts.excluded ?? 0), own: counts.rule ?? 0, attention: counts.conflict ?? 0,
  }
})
const withoutOptions = computed(() => [
  { value: 'hidden' as const, label: t('accessRules.defaultRule.withoutHidden'), help: t('accessRules.defaultRule.withoutHiddenHelp') },
  { value: 'all_rows' as const, label: t('accessRules.defaultRule.withoutAll'), help: t('accessRules.defaultRule.withoutAllHelp') },
])
const defaultColumnsInput = ref('')
watch(() => draft.value.default_rule?.filter_columns, columns => {
  // Keep what the admin is typing (a trailing comma, spaces) unless it changed elsewhere.
  if (stable(splitValues(defaultColumnsInput.value)) !== stable(columns || [])) defaultColumnsInput.value = (columns || []).join(', ')
}, { immediate: true })
watch(defaultColumnsInput, setDefaultColumns)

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
const selectedInfo = computed(() => tableInfo[selected.value])
const selectedStatus = computed(() => rowStatus(selected.value, listDraft.value, live.value, selectedInfo.value))
// The rule that applies to the selected table: its own, or the one the default
// rule derives for it (used for the preview and the summary).
const effectiveRule = computed<AccessRule | undefined>(() => {
  if (rule.value) return rule.value
  if (!draft.value.default_rule) return undefined
  const info = selectedInfo.value
  if (info?.status === 'default') {
    return { table: selected.value, company_column: info.filter_column || null, row_attribute: null, columns: null,
      source: draft.value.source_column != null ? selected.value.split('.').pop() || null : null }
  }
  if (info?.status === 'all_rows') return { table: selected.value, company_column: null, row_attribute: null, columns: null, source: null }
  return undefined
})
const selectedHidden = computed(() => !!draft.value.default_rule?.hidden.includes(selected.value))
function hideSelected(hidden: boolean) {
  if (hidden && rule.value) replaceRule(null)
  draft.value = setTableHidden(draft.value, selected.value, hidden)
}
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
  { value: 'listed' as const, label: t('accessRules.editor.modeListed'), help: t('accessRules.editor.modeListedHelp') },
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
  if (selectedHidden.value) draft.value = setTableHidden(draft.value, selected.value, false)
  const fresh = newRule(selected.value, draft.value)
  const wanted = [selectedInfo.value?.filter_column, draft.value.company_column].filter(Boolean).map(v => v!.toLowerCase())
  const guess = (columnsCache[selected.value] || []).find(name => wanted.includes(name.toLowerCase()))
  replaceRule(guess ? { ...fresh, company_column: guess } : fresh)
  lookupOpen.value = rowMode(fresh) === 'grant' && !draft.value.grants_table
}
function removeRule() { replaceRule(null) }
function setMode(next: RowMode) {
  if (!rule.value) return
  replaceRule(withRowMode(rule.value, next, draft.value))
  if (next === 'grant' && !draft.value.grants_table) lookupOpen.value = true
}
function patchListed(index: number, patch: Partial<RowValueEntry>) {
  if (!rule.value) return
  const entries = (rule.value.row_values || []).map((entry, i) => i === index ? { ...entry, ...patch } : entry)
  replaceRule({ ...rule.value, row_values: entries })
}
function addListed() {
  if (!rule.value) return
  replaceRule({ ...rule.value, row_values: [...(rule.value.row_values || []), { readers: { source: 'user.email', values: [] }, values: [] }] })
}
function removeListed(index: number) {
  if (!rule.value) return
  replaceRule({ ...rule.value, row_values: (rule.value.row_values || []).filter((_, i) => i !== index) })
}
// Members, groups and roles are picked from the workspace; other properties are typed.
function listedReaderOptions(source: string) {
  if (source === 'user.email') return members.value.length ? members.value.map(m => m.email) : null
  return principalNames(source)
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
const members = ref<{ id: string, email: string, name: string }[]>([])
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
const previewBlocked = computed(() => !!effectiveRule.value && (ruleIssues.value.length > 0 || defaultIssues.value.length > 0
  || (rowMode(effectiveRule.value) === 'grant' && lookupIssues.value.length > 0)
  || (draft.value.reader_source === 'entra' && lookupIssues.value.some(p => p.field === 'tenant_id'))))
const sampleNote = computed(() => {
  if (!sample.value) return ''
  const status = sample.value.access_status
  if (status === 'no_columns') return t('accessRules.preview.noColumns')
  if (status === 'denied') return t(effectiveRule.value && rowMode(effectiveRule.value) === 'listed' ? 'accessRules.preview.deniedListed' : 'accessRules.preview.denied')
  if (status === 'empty') return t('accessRules.preview.empty')
  return ''
})
let previewTimer: ReturnType<typeof setTimeout> | undefined
let previewRun = 0
async function runPreview() {
  const table = selected.value
  if (!effectiveRule.value || previewBlocked.value || isLookupTable.value) { sample.value = null; previewError.value = ''; return }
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
watch([selected, () => stable(draft.value), reader, () => selectedInfo.value?.status], () => {
  clearTimeout(previewTimer)
  if (!selected.value) { sample.value = null; return }
  previewTimer = setTimeout(runPreview, 350)
})

// ---------- changes ----------
const dirty = computed(() => isDirty(draft.value, live.value))
watch(dirty, value => emit('dirty', value), { immediate: true })
const changes = computed(() => pendingChanges(draft.value, live.value))
const changeCount = computed(() => changes.value.tables.length + (changes.value.settings ? 1 : 0) + (changes.value.defaultRule ? 1 : 0)
  + (changes.value.exemptions ? 1 : 0))
const problems = computed(() => policyProblems(draft.value))
const turningOffByRemoval = computed(() => !!live.value && isEmptyPolicy(draft.value))
// An exception naming a deleted principal would be refused on publish: fix it here first.
const canSubmit = computed(() => dirty.value && canPublish.value && !problems.value.length && !unknownExemptions.value.length
  && (activationEnabled.value || turningOffByRemoval.value))

function serialize(policy: AccessPolicy) {
  return JSON.parse(JSON.stringify({ ...policy, tenant_id: policy.reader_source === 'entra' ? policy.tenant_id : null }))
}

function discard() {
  draft.value = live.value ? normalizePolicy(live.value) : { ...normalizePolicy(draft.value), tables: [], default_rule: null }
  notice.value = ''
}

const publishOpen = ref(false)
// Publishing a default rule checks every table it covers on the warehouse
// first, so the dialog can say what it will do and what needs attention.
const checking = ref(false)
const checkResult = ref<{ counts: Record<string, number>, problems: CheckProblem[] } | null>(null)
const checkProblems = computed(() => checkResult.value?.problems || [])
async function runCheck() {
  checking.value = true
  actionError.value = ''
  checkResult.value = null
  try {
    const { data, error } = await useMyFetch(root + '/check', { method: 'POST', body: serialize(draft.value) })
    if (error.value) { actionError.value = t('accessRules.publish.checkFailed', { reason: errorText(error.value) || t('accessRules.preview.failedGeneric') }); return }
    checkResult.value = data.value as { counts: Record<string, number>, problems: CheckProblem[] }
  } finally { checking.value = false }
}
function openPublish() {
  actionError.value = ''
  checkResult.value = null
  publishOpen.value = true
  if (draft.value.default_rule && !turningOffByRemoval.value) runCheck()
}
function hideProblemTables() {
  for (const problem of checkProblems.value) {
    if (ruleFor(draft.value, problem.table)) continue
    draft.value = setTableHidden(draft.value, problem.table, true)
  }
  runCheck()
}
const canConfirm = computed(() => !busy.value && !checking.value && !checkProblems.value.length
  && (!draft.value.default_rule || turningOffByRemoval.value || !!checkResult.value))
async function publish() {
  if (turningOffByRemoval.value) return turnOff()
  busy.value = true
  actionError.value = ''
  try {
    const { data, error } = await useMyFetch(root, { method: 'PUT', query: { revision: revision.value }, body: serialize(draft.value) })
    if (error.value) {
      const problems = errorProblems(error.value)
      if (problems.length) { checkResult.value = { counts: checkResult.value?.counts || {}, problems }; return }
      actionError.value = t('accessRules.publish.failed', { reason: errorText(error.value) || t('accessRules.preview.failedGeneric') })
      return
    }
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
const membersLoaded = ref(false)
async function loadMembers() {
  if (!canChooseMember.value || !organization.value?.id) return
  const { data, error } = await useMyFetch('/organizations/' + organization.value.id + '/members')
  members.value = memberOptions(data.value)
  membersLoaded.value = !error.value
}

// The workspace's group and role names, for column limits by group or role.
type GroupRow = { id: string, name: string, member_count?: number, external_provider?: string | null }
type RoleRow = { id: string, name: string }
const groupNames = ref<string[] | null>(null)
const roleNames = ref<string[] | null>(null)
const groupRows = ref<GroupRow[] | null>(null)
const roleRows = ref<RoleRow[] | null>(null)
async function loadPrincipals() {
  if (!organization.value?.id) return
  const base = '/organizations/' + organization.value.id
  const [groups, roles] = await Promise.all([useMyFetch(base + '/groups'), useMyFetch(base + '/roles')])
  const rowsOf = (data: unknown) => Array.isArray(data) ? (data as any[]).filter(r => r?.id && r?.name) : null
  groupRows.value = groups.error.value ? null : rowsOf(groups.data.value)
  roleRows.value = roles.error.value ? null : rowsOf(roles.data.value)
  const names = (rows: { name: string }[] | null) => rows ? [...new Set(rows.map(r => String(r.name)))].sort() : null
  groupNames.value = names(groupRows.value)
  roleNames.value = names(roleRows.value)
}

// ---------- row filter exceptions ----------
const EXEMPTION_ICONS: Record<ExemptionType, string> = {
  user: 'i-heroicons-user', group: 'i-heroicons-user-group', role: 'i-heroicons-identification',
}
function exemptionTypeLabel(type: ExemptionType) {
  return t({ user: 'accessRules.exemptions.typeUser', group: 'accessRules.exemptions.typeGroup', role: 'accessRules.exemptions.typeRole' }[type])
}
// Lookups are null until their list loads (or when it can't be read): an
// exception is only "unknown" once we know the list and it isn't in it.
function lookupExemption(item: RowExemption): { name: string, detail: string, synced: boolean } | null | undefined {
  if (item.principal_type === 'user') {
    if (!canChooseMember.value || !membersLoaded.value) return undefined
    const m = members.value.find(x => x.id === item.principal_id)
    return m ? { name: m.name || m.email, detail: m.name ? m.email : exemptionTypeLabel('user'), synced: false } : null
  }
  if (item.principal_type === 'group') {
    if (!groupRows.value) return undefined
    const g = groupRows.value.find(x => x.id === item.principal_id)
    return g ? { name: g.name, detail: t('accessRules.exemptions.groupMembers', { count: g.member_count ?? 0 }, g.member_count ?? 0), synced: !!g.external_provider } : null
  }
  if (!roleRows.value) return undefined
  const r = roleRows.value.find(x => x.id === item.principal_id)
  return r ? { name: r.name, detail: t('accessRules.exemptions.roleLabel'), synced: false } : null
}
function exemptionName(item: RowExemption) {
  return lookupExemption(item)?.name || item.principal_id
}
const exemptionRows = computed(() => draft.value.row_exemptions.map((item) => {
  const found = lookupExemption(item)
  const unknown = found === null
  return {
    item, key: exemptionKey(item), icon: unknown ? 'i-heroicons-exclamation-circle' : EXEMPTION_ICONS[item.principal_type],
    label: unknown ? t('accessRules.exemptions.unknown', { type: exemptionTypeLabel(item.principal_type).toLowerCase() }) : (found?.name || item.principal_id),
    detail: unknown ? item.principal_id : (found?.detail || exemptionTypeLabel(item.principal_type)),
    synced: !!found?.synced, unknown,
  }
}).sort((a, b) => EXEMPTION_ORDER.indexOf(a.item.principal_type) - EXEMPTION_ORDER.indexOf(b.item.principal_type)
  || a.label.localeCompare(b.label, locale.value)))
const EXEMPTION_ORDER: ExemptionType[] = ['user', 'group', 'role']
const unknownExemptions = computed(() => exemptionRows.value.filter(r => r.unknown))
const syncedExemptions = computed(() => exemptionRows.value.filter(r => r.synced))
const exemptionNamesText = computed(() => {
  const names = exemptionRows.value.map(r => r.label)
  try { return new Intl.ListFormat(locale.value, { type: 'conjunction' }).format(names) } catch { return names.join(', ') }
})
const exemptionOptions = computed(() => {
  const taken = new Set(draft.value.row_exemptions.map(exemptionKey))
  const options: { key: string, item: RowExemption, label: string, detail: string, icon: string }[] = []
  for (const g of groupRows.value || []) {
    options.push({ key: 'group:' + g.id, item: { principal_type: 'group', principal_id: g.id }, label: g.name,
      detail: t('accessRules.exemptions.groupMembers', { count: g.member_count ?? 0 }, g.member_count ?? 0), icon: EXEMPTION_ICONS.group })
  }
  for (const r of roleRows.value || []) {
    options.push({ key: 'role:' + r.id, item: { principal_type: 'role', principal_id: r.id }, label: r.name,
      detail: t('accessRules.exemptions.roleLabel'), icon: EXEMPTION_ICONS.role })
  }
  for (const m of members.value) {
    if (!m.id) continue
    options.push({ key: 'user:' + m.id, item: { principal_type: 'user', principal_id: m.id }, label: m.name || m.email,
      detail: m.name ? m.email : exemptionTypeLabel('user'), icon: EXEMPTION_ICONS.user })
  }
  return options.filter(o => !taken.has(o.key))
})
function addExemption(option: { item: RowExemption } | null) {
  if (option?.item) draft.value = withExemption(draft.value, option.item, true)
}
function removeExemption(item: RowExemption) {
  draft.value = withExemption(draft.value, item, false)
}
function principalNames(source: string) {
  return source === 'groups' ? groupNames.value : source === 'roles' ? roleNames.value : null
}
function unknownValues(match: ColumnMatch) {
  if (match.source === 'user.email') {
    if (!members.value.length) return []
    const emails = new Set(members.value.map(m => m.email.toLowerCase()))
    return match.values.filter(v => !emails.has(v.toLowerCase()))
  }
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
