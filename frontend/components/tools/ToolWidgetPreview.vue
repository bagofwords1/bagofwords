<template>
  <div class="widget-container" :class="{ 'widget-container--expanded': expanded, 'widget-container--compact': compact }" :data-testid="expanded ? 'data-panel' : undefined">
    <!-- Widget header with title and toggle. In the side panel there is
         nothing to collapse: the header stays pinned at the top as the
         card's toolbar while the result scrolls beneath it. -->
    <div class="widget-header" :class="{ 'widget-header--expanded': expanded || compact }" @click="toggleCollapsed">
      <div class="flex items-center justify-between w-full min-w-0">
        <div class="flex items-center min-w-0">
          <!-- Leading content from the host (e.g. a citation's number) -->
          <slot name="header-prefix" />
          <Icon v-if="!expanded && !compact" :name="isCollapsed ? 'heroicons-chevron-right' : 'heroicons-chevron-down'" class="w-3.5 h-3.5 me-1.5 text-gray-500 dark:text-gray-400 rtl-flip" />
          <Icon v-else-if="expanded" :name="showVisual ? 'heroicons:chart-bar' : 'heroicons:table-cells'" class="w-3.5 h-3.5 me-1.5 text-ink-muted flex-shrink-0" />
          <h3 class="widget-title truncate" :class="{ 'text-sm': expanded }">{{ widgetTitle }}</h3>
          <span v-if="effectiveStep?.data?.info?.source?.id === 'builtin:bow'" class="ms-2 shrink-0 text-chat-3 text-ink-muted inline-flex items-center gap-1">
            <img src="/assets/logo-128.png" class="w-3 h-3 object-contain" alt="" />
            {{ t('tools.createData.bowSource') }}
          </span>
          <button
            v-if="queryId && canRunCustomCode && (canEdit || !readonly) && !compact"
            @click.stop="onEditClick"
            class="text-xs px-2 py-0.5 text-ink-muted rounded transition-colors flex items-center"
            :title="t('tools.widgetPreview.editQueryCode')"
          >
            <Icon name="heroicons-pencil-square" class="w-3.5 h-3.5 me-1" />
            {{ t('tools.widgetPreview.edit') }}
          </button>
          <!-- In the side panel the bottom action bar sits below the full-height
               result, out of sight; Save Query lives up here instead. -->
          <template v-if="expanded && !readonly">
            <button
              v-if="!effectiveStep?.created_entity_id"
              data-testid="panel-save-query"
              class="text-xs px-2 py-0.5 rounded transition-colors flex items-center whitespace-nowrap hover:bg-gray-50 dark:hover:bg-gray-800"
              @click.stop="openEntityModal = true"
            >
              <Icon name="heroicons-bookmark" class="w-3.5 h-3.5 text-blue-500 me-1" />
              {{ t('tools.widgetPreview.saveQuery') }}
            </button>
            <span v-else class="text-xs px-2 py-0.5 flex items-center whitespace-nowrap" data-testid="panel-saved-query">
              <Icon name="heroicons-check-badge" class="w-3.5 h-3.5 me-1 text-green-500" />
              {{ t('tools.widgetPreview.savedQuery') }}
            </span>
          </template>
        </div>
        <div class="flex items-center gap-3">
          <UTooltip v-if="queryId && !compact" :text="t('tools.widgetPreview.copyIdTooltip')">
            <button
              @click.stop="copyQueryId"
              class="flex items-center gap-0.5 text-chat-3 text-ink-muted hover:text-gray-600 dark:hover:text-gray-300 font-mono transition-colors"
            >
              <Icon name="heroicons:clipboard-document" class="w-3 h-3" />
              {{ queryId.slice(0, 8) }}
            </button>
          </UTooltip>
          <div v-if="rowCount" class="text-chat-3 text-ink-muted leading-none flex items-center gap-1 whitespace-nowrap" data-testid="widget-row-count">
            <Spinner v-if="isHydratingStep" class="w-3 h-3 text-ink-muted" :title="t('tools.widgetPreview.loadingRows')" />
            {{ activeFilterCount > 0 ? t('tools.widgetPreview.rowsFiltered', { filtered: filteredRowCount, total: rowCount }) : t('tools.widgetPreview.rows', { count: rowCount }) }}
          </div>
          <UTooltip v-if="cardParamSpecs.length" text="Parameterized query">
            <div class="text-chat-3 text-ink-muted leading-none flex items-center gap-0.5" data-testid="card-param-chip">
              <Icon name="heroicons:adjustments-horizontal" class="w-3 h-3" />{{ cardParamSpecs.length }}
            </div>
          </UTooltip>

          <UTooltip v-if="canExpand && !expanded" :text="t('tools.widgetPreview.openInPanel')">
            <button
              type="button"
              @click.stop="openInPanel"
              class="text-ink-muted hover:text-gray-600 dark:hover:text-gray-300 transition-colors flex items-center"
              :aria-label="t('tools.widgetPreview.openInPanel')"
              data-testid="widget-open-panel"
            >
              <Icon name="heroicons:arrows-pointing-out" class="w-3.5 h-3.5" />
            </button>
          </UTooltip>
          <UTooltip v-if="hasChartForDownload && !compact" :text="t('tools.widgetPreview.downloadPng')">
            <button
              @click.stop="downloadChartPNG"
              class="text-ink-muted hover:text-gray-600 dark:hover:text-gray-300 transition-colors flex items-center"
            >
              <Icon name="heroicons:photo" class="w-3.5 h-3.5" />
            </button>
          </UTooltip>
          <UDropdown
            v-if="hasDataForDownload && !compact"
            :items="downloadItems"
            :popper="{ placement: 'bottom-end' }"
            :ui="{ width: 'w-48', item: { padding: 'px-2.5 py-1.5' } }"
            @click.stop
          >
            <UTooltip :text="t('tools.widgetPreview.download')">
              <button
                type="button"
                class="text-ink-muted hover:text-gray-600 dark:hover:text-gray-300 transition-colors flex items-center"
              >
                <Icon name="heroicons:arrow-down-tray" class="w-3.5 h-3.5" />
                <Icon name="heroicons:chevron-down" class="w-3 h-3 -ml-0.5 rtl-flip" />
              </button>
            </UTooltip>
            <template #item="{ item }">
              <Icon :name="item.icon" class="w-3.5 h-3.5 text-ink-muted flex-shrink-0" />
              <span class="text-xs truncate">{{ item.label }}</span>
            </template>
          </UDropdown>
          <!-- Extra header controls from the host (e.g. the Data modal's remove) -->
          <slot name="header-actions" />
        </div>
      </div>
      <!-- Second header line from the host (e.g. last-run status + error) -->
      <slot name="header-subtitle" />
    </div>

    <!-- Collapsible content -->
    <Transition name="slide-fade">
      <div v-if="!isCollapsed" class="widget-content" :class="{ 'widget-content--expanded': expanded, 'widget-content--compact': compact }">
        <!-- Error / empty state when step has an error -->
        <template v-if="hasStepError">
          <div class="min-h-[80px] flex items-center text-xs text-ink-muted">
            {{ t('tools.widgetPreview.noData') }}
          </div>
        </template>
        <template v-else>
          <!-- Params value bar: what this snapshot ran with + try other
               values in place. Viewer-mode runs only — the shared snapshot
               changes through the editor's Save, never from here. -->
          <div v-if="cardParamSpecs.length && !compact" class="mb-2 flex flex-wrap items-center gap-2 text-xs border-b border-gray-50 dark:border-gray-800 pb-2" data-testid="param-value-bar" @click.stop>
            <!-- a range's two inputs aren't in a <label> (it would focus only the first) -->
            <component :is="spec.type === 'date_range' ? 'div' : 'label'" v-for="spec in editableCardSpecs" :key="spec.name" class="flex items-center gap-1 text-gray-500 dark:text-gray-400">
              <span class="text-2xs">{{ spec.label || spec.name }}</span>
              <select v-if="cardParamOptions[spec.name] && spec.type !== 'list' && spec.type !== 'date_range'" v-model="cardParamValues[spec.name]"
                class="px-1.5 py-0.5 border border-gray-200 dark:border-gray-700 rounded text-xs bg-white dark:bg-gray-900" :data-testid="`card-param-${spec.name}`">
                <option :value="null">All</option>
                <option v-for="o in cardParamOptions[spec.name]" :key="String(o.value)" :value="o.value">{{ o.label }}</option>
              </select>
              <!-- date_range travels as {from, to}; a plain text input would
                   stringify it to "[object Object]". -->
              <template v-else-if="spec.type === 'date_range'">
                <input type="date" :value="dateInputValue(cardParamValues[spec.name]?.from)"
                  @input="setDateRangeBound(spec.name, 'from', ($event.target as HTMLInputElement).value)"
                  class="px-1.5 py-0.5 border border-gray-200 dark:border-gray-700 rounded text-xs bg-white dark:bg-gray-900"
                  :aria-label="`${spec.label || spec.name} from`"
                  :data-testid="`card-param-${spec.name}-from`" />
                <span class="text-2xs">–</span>
                <input type="date" :value="dateInputValue(cardParamValues[spec.name]?.to)"
                  @input="setDateRangeBound(spec.name, 'to', ($event.target as HTMLInputElement).value)"
                  class="px-1.5 py-0.5 border border-gray-200 dark:border-gray-700 rounded text-xs bg-white dark:bg-gray-900"
                  :aria-label="`${spec.label || spec.name} to`"
                  :data-testid="`card-param-${spec.name}-to`" />
              </template>
              <input v-else v-model="cardParamValues[spec.name]"
                class="w-32 px-1.5 py-0.5 border border-gray-200 dark:border-gray-700 rounded text-xs bg-white dark:bg-gray-900"
                :placeholder="spec.type === 'list' ? 'a, b, … (empty = All)' : (spec.default != null ? String(spec.default) : 'All')"
                :data-testid="`card-param-${spec.name}`" />
            </component>
            <span v-for="spec in identityCardSpecs" :key="spec.name"
              class="px-1.5 py-0.5 rounded bg-indigo-50 dark:bg-indigo-950 text-indigo-600 dark:text-indigo-300 border border-indigo-200 dark:border-indigo-800 text-2xs">
              {{ spec.label || spec.name }}: scoped to you
            </span>
            <button v-if="editableCardSpecs.length && !readonly" @click.stop="runCardParams" :disabled="cardRunLoading"
              class="px-2 py-0.5 rounded border border-gray-300 dark:border-gray-600 text-gray-600 dark:text-gray-300 hover:bg-gray-50 dark:hover:bg-gray-800 flex items-center gap-1"
              data-testid="card-param-run">
              <Icon name="heroicons-play" class="w-3 h-3" />{{ cardRunLoading ? t('queryRun.running') : t('queryRun.run') }}
            </button>
            <UButton v-if="cardRun.active.value" size="2xs" color="red" variant="soft" icon="i-heroicons-stop"
              :loading="cardRun.stopping.value" :title="t('queryRun.stopTitle')"
              data-testid="card-param-stop" @click.stop="cardRun.stop()">
              {{ cardRun.stopping.value ? t('queryRun.stopping') : t('queryRun.stop') }}
            </UButton>
            <span v-else-if="cardRun.stopped.value" class="text-2xs text-ink-muted" data-testid="card-param-stopped">
              {{ t('queryRun.stopped') }}
            </span>
            <span v-if="cardAppliedParams" class="text-2xs text-ink-muted" data-testid="card-applied">
              ran with {{ formatAppliedParams(cardAppliedParams) }}
            </span>
            <span v-if="cardRunError" class="text-2xs text-red-500">{{ cardRunError }}</span>
          </div>

          <!-- Tab Navigation -->
          <div v-if="showTabs" class="widget-tabs flex border-b border-gray-100 dark:border-gray-800 mb-2">
            <button
              v-if="showVisual"
              @click="activeTab = 'chart'"
              :class="[
                'px-3 py-1.5 text-chat-2 font-medium border-b-2 transition-colors',
                activeTab === 'chart'
                  ? 'border-blue-500 text-blue-600'
                  : 'border-transparent text-ink-muted hover:text-gray-600 dark:hover:text-gray-300'
              ]"
            >
              {{ t('tools.widgetPreview.tabChart') }}
            </button>
            <button
              v-if="hasData"
              @click="activeTab = 'table'"
              :class="[
                'px-3 py-1.5 text-chat-2 font-medium border-b-2 transition-colors',
                activeTab === 'table'
                  ? 'border-blue-500 text-blue-600'
                  : 'border-transparent text-ink-muted hover:text-gray-600 dark:hover:text-gray-300'
              ]"
            >
              {{ t('tools.widgetPreview.tabData') }}
            </button>
            <button
              v-if="hasCode"
              @click="activeTab = 'code'"
              :class="[
                'px-3 py-1.5 text-chat-2 font-medium border-b-2 transition-colors',
                activeTab === 'code'
                  ? 'border-blue-500 text-blue-600'
                  : 'border-transparent text-ink-muted hover:text-gray-600 dark:hover:text-gray-300'
              ]"
            >
              {{ t('tools.widgetPreview.tabCode') }}
            </button>
          </div>

          <!-- Filter Row (above chart) - uses shared filter system, hidden on code tab -->
          <div v-if="hasData && visualizationId && reportId && activeTab !== 'code' && !compact" class="flex justify-end mb-2">
            <VisualizationFilter
              :report-id="reportId"
              :visualization-id="visualizationId"
              :rows="effectiveStep?.data?.rows || []"
              :columns="effectiveStep?.data?.columns"
            />
          </div>

          <!-- Tab Content -->
          <div class="tab-content" :class="{ 'flex-1 min-h-0': expanded }">
            <!-- Chart Content -->
            <Transition name="fade" mode="out-in">
              <div ref="chartContainerRef" v-if="(showTabs && activeTab === 'chart') || (!showTabs && showVisual)" :class="{ 'h-full': expanded && !isMetricCardType }">
                <!-- A truncated preview is only the first rows: charting it
                     draws a different chart that then jumps to the real one
                     when the full set lands. Hold the slot (same height, no
                     layout shift) until that fetch settles. -->
                <div v-if="awaitingFullRows" :class="chartHeightClass" :style="chartHeightStyle" data-testid="chart-awaiting-rows">
                  <div class="flex items-center justify-center w-full h-full">
                    <Spinner class="w-5 h-5 text-ink-muted" />
                  </div>
                </div>
                <div v-else-if="resolvedCompEl" :class="chartHeightClass" :style="chartHeightStyle">
                  <Suspense>
                    <component
                      :is="resolvedCompEl"
                      :widget="effectiveWidget"
                      :data="filteredData"
                      :data_model="effectiveStep?.data_model"
                      :step="filteredStep"
                      :view="normalizedView"
                      :reportThemeName="reportThemeName"
                      :reportOverrides="reportOverrides"
                      :expandable="false"
                    />
                    <template #fallback>
                      <div class="flex items-center justify-center w-full h-full">
                        <Spinner class="w-5 h-5 text-ink-muted" />
                      </div>
                    </template>
                  </Suspense>
                </div>
                <div v-else-if="chartVisualTypes.has(effectiveStep?.data_model?.type)" :class="compact ? 'h-[190px]' : (expanded ? 'h-full' : 'h-[340px]')">
                  <Suspense>
                    <RenderVisual :widget="effectiveWidget" :data="filteredData" :data_model="effectiveStep?.data_model" :view="normalizedView" />
                    <template #fallback>
                      <div class="flex items-center justify-center w-full h-full">
                        <Spinner class="w-5 h-5 text-ink-muted" />
                      </div>
                    </template>
                  </Suspense>
                </div>
              </div>
            </Transition>

            <!-- Table Content -->
            <Transition name="fade" mode="out-in">
              <div
                v-if="(showTabs && activeTab === 'table') || (!showTabs && isTableType)"
                :class="tableHeightClass"
              >
                <RenderTable :widget="widget" :step="{ ...(filteredStep || {}), data_model: { ...(effectiveStep?.data_model || {}), type: 'table' } } as any" :expandable="false" :column-formats="tableColumnFormats(normalizedView)" />
              </div>
            </Transition>

            <!-- Code Content -->
            <Transition name="fade" mode="out-in">
              <div
                v-if="(showTabs && activeTab === 'code') || (!showTabs && hasCode && !showVisual && !hasData)"
                :class="{ 'h-full flex flex-col': expanded }"
              >
                <div class="relative" :class="{ 'flex-1 min-h-0 flex flex-col': expanded }">
                  <!-- Header with toggle and edit button -->
                  <div class="flex items-center justify-between mb-2 flex-shrink-0">
                    <!-- Toggle between Queries and Full Code (only when executed_queries available) -->
                    <div v-if="hasExecutedQueries" class="flex items-center space-x-1 bg-gray-100 dark:bg-gray-800 rounded p-0.5">
                      <button
                        @click="showFullCode = false"
                        :class="[
                          'px-2 py-0.5 text-2xs rounded transition-colors',
                          !showFullCode ? 'bg-white dark:bg-gray-900 text-gray-800 dark:text-gray-200 shadow-sm' : 'text-gray-500 dark:text-gray-400 hover:text-gray-700 dark:hover:text-gray-300'
                        ]"
                      >
                        {{ t('tools.widgetPreview.toggleQueries') }}
                      </button>
                      <button
                        @click="showFullCode = true"
                        :class="[
                          'px-2 py-0.5 text-2xs rounded transition-colors',
                          showFullCode ? 'bg-white dark:bg-gray-900 text-gray-800 dark:text-gray-200 shadow-sm' : 'text-gray-500 dark:text-gray-400 hover:text-gray-700 dark:hover:text-gray-300'
                        ]"
                      >
                        {{ t('tools.widgetPreview.toggleFullCode') }}
                      </button>
                    </div>
                    <div v-else></div>

                    <!-- Edit button -->
                    <button
                      v-if="queryId && canRunCustomCode && (canEdit || !readonly)"
                      @click="onEditClick"
                      class="text-xs px-2 py-1 text-gray-500 dark:text-gray-400 hover:text-gray-700 dark:hover:text-gray-300 hover:bg-gray-100 dark:hover:bg-gray-700 rounded transition-colors flex items-center"
                      :title="t('tools.widgetPreview.editCode')"
                    >
                      <Icon name="heroicons-pencil-square" class="w-3 h-3 me-1" />
                      {{ t('tools.widgetPreview.edit') }}
                    </button>
                  </div>

                  <!-- Code editor with Monaco.
                       MonacoEditor has a top-level `await useMonaco()` in its
                       setup, so mounting it suspends until the monaco chunk has
                       loaded — with no boundary of its own the Code tab just
                       rendered an empty box for that beat. The local Suspense
                       gives that wait a spinner; ClientOnly's fallback covers
                       the SSR/hydration pass before it. -->
                  <div class="relative rounded overflow-hidden border border-gray-200 dark:border-gray-700" :class="expanded ? 'flex-1 min-h-[250px]' : (compact ? 'h-[170px]' : 'h-[250px]')">
                    <ClientOnly>
                      <Suspense>
                        <MonacoEditor
                          :modelValue="displayedCode"
                          :lang="codeLanguage"
                          :options="{
                            theme: 'vs',
                            readOnly: true,
                            automaticLayout: true,
                            minimap: { enabled: false },
                            wordWrap: 'on',
                            scrollBeyondLastLine: false,
                            fontSize: 13,
                            lineNumbers: 'off',
                            folding: false,
                            renderLineHighlight: 'none',
                            overviewRulerLanes: 0,
                            hideCursorInOverviewRuler: true,
                            scrollbar: { vertical: 'auto', horizontal: 'hidden' }
                          }"
                          style="height: 100%"
                        />
                        <template #fallback>
                          <div class="flex items-center justify-center w-full h-full">
                            <Spinner class="w-5 h-5 text-ink-muted" />
                          </div>
                        </template>
                      </Suspense>
                      <template #fallback>
                        <div class="flex items-center justify-center w-full h-full">
                          <Spinner class="w-5 h-5 text-ink-muted" />
                        </div>
                      </template>
                    </ClientOnly>
                  </div>
                </div>

                <!-- Execution details -->
                <div v-if="executionDuration || rowCount" class="mt-2 flex items-center gap-3 text-chat-3 text-ink-muted flex-shrink-0">
                  <span v-if="executionDuration">
                    <Icon name="heroicons-clock" class="w-3 h-3 inline-block me-1" />
                    {{ executionDuration }}
                  </span>
                  <span v-if="rowCount">
                    <Icon name="heroicons-table-cells" class="w-3 h-3 inline-block me-1" />
                    {{ t('tools.widgetPreview.rows', { count: rowCount }) }}
                  </span>
                </div>

                <!-- Attempts section -->
                <div v-if="attempts.length > 0" class="mt-3 border-t border-gray-100 dark:border-gray-800 pt-3 flex-shrink-0">
                  <div
                    class="flex items-center text-chat-2 text-gray-500 dark:text-gray-400 cursor-pointer hover:text-gray-700 dark:hover:text-gray-300"
                    @click="attemptsExpanded = !attemptsExpanded"
                  >
                    <Icon :name="attemptsExpanded ? 'heroicons-chevron-down' : 'heroicons-chevron-right'" class="w-3 h-3 me-1.5 rtl-flip" />
                    <span>{{ t('tools.widgetPreview.attempts', { count: attempts.length }) }}</span>
                  </div>
                  <Transition name="fade">
                    <div v-if="attemptsExpanded" class="mt-2 ms-4">
                      <ul class="text-chat-2 text-gray-600 dark:text-gray-400 space-y-1.5">
                        <li v-for="(att, idx) in attempts" :key="idx" class="flex items-start">
                          <span class="text-ink-muted me-2 flex-shrink-0">{{ idx + 1 }}.</span>
                          <span class="text-red-500">{{ att }}</span>
                        </li>
                      </ul>
                    </div>
                  </Transition>
                </div>
              </div>
            </Transition>
          </div>
        </template>

        <!-- Bottom Action Buttons (hidden in readonly mode) -->
        <div v-if="!readonly" class="mt-2 pt-2 border-t border-gray-100 dark:border-gray-800 flex items-center justify-between" :class="{ 'flex-shrink-0': expanded }">
          <div class="flex items-center space-x-2">
            <button
              v-if="isExcel && hasDataForDownload"
              class="text-xs px-2 py-0.5 rounded transition-colors flex items-center hover:bg-gray-50 dark:hover:bg-gray-800 text-green-600 hover:text-green-700"
              @click.stop="addToSpreadsheet"
              :title="t('tools.widgetPreview.addToSpreadsheetTitle')"
            >
              <Icon name="heroicons-table-cells" class="w-3.5 h-3.5 me-1" />
              {{ t('tools.widgetPreview.addToSpreadsheet') }}
            </button>
            <span
              v-else-if="canAddToDashboard && isAlreadyInDashboard"
              class="text-xs px-2 py-0.5 rounded flex items-center text-green-600"
            >
              <Icon name="heroicons:check-circle-solid" class="w-3.5 h-3.5 me-1" />
              {{ t('tools.widgetPreview.addedToDashboard') }}
            </span>
            <button
              v-else-if="canAddToDashboard"
              :disabled="isAddingToDashboard"
              class="text-xs px-2 py-0.5 rounded transition-colors flex items-center hover:bg-gray-50 dark:hover:bg-gray-800 text-blue-500 hover:text-blue-600 disabled:opacity-40"
              @click.stop="addToDashboard"
            >
              <Icon v-if="!isAddingToDashboard" name="heroicons:squares-plus" class="w-3.5 h-3.5 me-1" />
              <Icon v-else name="heroicons:arrow-path" class="w-3.5 h-3.5 me-1 animate-spin" />
              {{ t('tools.widgetPreview.addToDashboard') }}
            </button>
          </div>
          <div class="flex items-center space-x-2">
            <!-- Connection admins only, and only where a custom table can be
                 created from this result (see useCacheCandidate). -->
            <button
              v-if="canSaveAsCachedTable"
              data-testid="save-as-cached-table"
              :disabled="cacheModalLoading"
              class="text-xs px-2 py-0.5 rounded transition-colors flex items-center whitespace-nowrap hover:bg-gray-50 dark:hover:bg-gray-800 disabled:opacity-40"
              :title="t('tools.widgetPreview.saveAsCachedTableTooltip')"
              @click.stop="openCacheModal"
            >
              <Icon v-if="!cacheModalLoading" name="heroicons-bolt" class="w-3.5 h-3.5 text-amber-500 me-1" />
              <Icon v-else name="heroicons:arrow-path" class="w-3.5 h-3.5 me-1 animate-spin" />
              {{ t('tools.widgetPreview.saveAsCachedTable') }}
            </button>
            <!-- The side panel shows Save Query in its header instead. -->
            <template v-if="!expanded">
              <button
                v-if="!effectiveStep?.created_entity_id"
                class="text-xs px-2 py-0.5 rounded transition-colors flex items-center hover:bg-gray-50 dark:hover:bg-gray-800"
                @click.stop="openEntityModal = true"
              >
                <Icon name="heroicons-bookmark" class="w-3.5 h-3.5 text-blue-500 me-1" />
                {{ t('tools.widgetPreview.saveQuery') }}
              </button>
              <span v-else class="text-xs flex items-center">
                <Icon name="heroicons-check-badge" class="w-3.5 h-3.5 me-1 text-green-500" />
                {{ t('tools.widgetPreview.savedQuery') }}
              </span>
            </template>
          </div>
        </div>

      </div>
    </Transition>
    <!-- Save as Entity Modal -->
    <EntityCreateModal
      :visible="openEntityModal"
      :initialTitle="widgetTitle"
      :initialCode="effectiveStep?.code || ''"
      :initialView="visualization?.view || (effectiveStep?.view || null)"
      :initialData="effectiveStep?.data || null"
      :dataModel="effectiveStep?.data_model || null"
      :stepId="effectiveStep?.id || null"
      :initialDataSourceIds="reportDataSources"
      :parameters="cardParamSpecs"
      @close="openEntityModal = false"
      @saved="handleEntitySaved"
    />

    <CustomQueryModal
      v-if="cacheModalMounted && cacheCandidate && cacheConnection"
      v-model="cacheModalOpen"
      :connection-id="cacheConnection.id"
      :connection-name="cacheConnection.name"
      :connection-type="cacheConnection.type || ''"
      :initial-sql="cacheDefinition"
      :initial-name="cacheInitialName"
      :activate-for-datasource-id="cacheCandidate.dataSourceId"
      @vue:mounted="onCacheModalMounted"
      @saved="onCachedTableSaved"
    />
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch, nextTick, defineAsyncComponent, inject, provide, onMounted, onUnmounted, unref } from 'vue'
import { useRoute } from 'vue-router'
import { useMyFetch } from '~/composables/useMyFetch'
import { dateInputValue, withDateRangeBound, dateRangeToSend, dateRangeRunValue, dateRangeReversed } from '~/composables/useQueryParams'
import { cardHydrationRequest, deriveViewerRun } from '~/utils/viewerRunHydration'
import {
  withSentRequests,
  withSentRequestsAppended,
  withSourceQueryIds,
  withSourceQueryIdsAppended,
} from '~/utils/sentRequests'
import RenderVisual from '../RenderVisual.vue'
import RenderTable from '../RenderTable.vue'
import Spinner from '../Spinner.vue'
import { resolveEntryByType } from '@/components/dashboard/registry'
import EntityCreateModal from '../entity/EntityCreateModal.vue'
import { cacheCandidateFrom, cacheTableNameFor } from '~/utils/cacheCandidate'
import { fetchCacheDefinition, useCacheConnections } from '~/composables/useCacheCandidate'
import { useCachedTableNames } from '~/composables/useFastTable'
const CustomQueryModal = defineAsyncComponent(() => import('@/components/datasources/CustomQueryModal.vue'))
import { useExcel } from '~/composables/useExcel'
import VisualizationFilter from '@/components/dashboard/VisualizationFilter.vue'
import {
  parseColumnKey,
  evaluateFilters as sharedEvaluateFilters,
  type FilterGroup
} from '~/composables/useSharedFilters'
import { GRID_FILTER_BRIDGE, createReportFilterBridge } from '~/utils/valueFilter'
import { tableColumnFormats } from '~/utils/gridColumns'

interface ToolExecution {
  id: string
  tool_name: string
  status: string
  result_json?: any
  created_widget_id?: string
  created_step_id?: string
  created_widget?: any
  created_step?: any
  created_visualizations?: Array<{ id: string; title?: string; status?: string; report_id?: string; query_id?: string; view?: Record<string, any> }>
}

const props = defineProps<{
  toolExecution: ToolExecution
  readonly?: boolean
  initialCollapsed?: boolean
  /** Host page has a side panel this result can be opened into. */
  canExpand?: boolean
  /** Rendering inside that side panel: full width, full height, no collapse. */
  expanded?: boolean
  /**
   * A small read-only glance at the result (e.g. a citation's hover preview):
   * the same title, tabs, chart, grid and code, at reduced heights and without
   * the collapse toggle, filters, parameter bar, edit, copy-id and download
   * controls. Pair with `readonly`.
   */
  compact?: boolean
  // Show the Edit button even in readonly mode (readonly hides the whole
  // bottom action bar; hosts like the Data modal want edit without the bar)
  canEdit?: boolean
}>()
const emit = defineEmits(['toggleSplitScreen', 'editQuery', 'openDataPanel'])

// The "edit query" affordance needs both: something to show (`view_code`) and
// the right to change it (`run_custom_code`, enforced on the run route).
const canRunCustomCode = useCanRunCustomCode()
const canViewCode = useCanViewCode()
const { isExcel } = useExcel()
const { t } = useResponseI18n()
// The parameter re-run can be stopped while it runs.
const cardRun = useStoppableRun()
const toast = useToast()

// Reactive state for collapsible behavior
const isCollapsed = ref(props.expanded ? false : (props.initialCollapsed ?? false))
const isAddingToDashboard = ref(false)
const artifactVizIds = ref<string[]>([])
const chartContainerRef = ref<HTMLElement | null>(null)
const route = useRoute()
const reportId = computed(() => String(route.params.id || ''))
const reportThemeName = ref<string | null>(null)
const reportOverrides = ref<Record<string, any> | null>(null)
const reportDataSources = ref<string[]>([])
const providedReport = inject<any>('reportSnapshot', null)
// The report page loads the active artifact's visualization ids once and
// shares them; this seeds "Added to Dashboard" state on refresh even when the
// artifact panel (and its broadcast) never mounts.
const providedArtifactVizIds = inject<any>('artifactVizIds', null)
watch(
  () => unref(providedArtifactVizIds),
  (ids) => {
    if (Array.isArray(ids)) artifactVizIds.value = ids.map((id: any) => String(id))
  },
  { immediate: true },
)
const openEntityModal = ref(false)
const attemptsExpanded = ref(false)

function applyReportSnapshot(snapshot: any) {
  const report = unref(snapshot)
  if (!report) return false
  reportThemeName.value = report.report_theme_name || report.theme_name || null
  reportOverrides.value = report.theme_overrides || null
  reportDataSources.value = Array.isArray(report.data_sources)
    ? report.data_sources.map((ds: any) => String(ds.id))
    : []
  return true
}

watch(
  () => unref(providedReport),
  (snapshot) => { applyReportSnapshot(snapshot) },
  { immediate: true },
)

// Code view toggle state
const showFullCode = ref(false)

// Tab state - default to chart if available, otherwise table, then code
const activeTab = ref<'chart' | 'table' | 'code'>('chart')

const widget = computed(() => props.toolExecution?.created_widget || null)
const step = computed(() => {
  // First try created_step
  if (props.toolExecution?.created_step) {
    return props.toolExecution.created_step
  }
  // Fallback: build synthetic step from result_json (for public/readonly views)
  const rj = props.toolExecution?.result_json as any
  if (rj?.data?.rows || rj?.data?.columns) {
    return {
      id: props.toolExecution?.created_step_id || `step-${props.toolExecution?.id || 'preview'}`,
      title: rj?.title || rj?.widget_title || 'Results',
      code: rj?.code || '',
      data: rj?.data || {},
      data_model: rj?.data_model || { type: 'table' },
      view: rj?.view || null,
      status: 'success',
    }
  }
  return null
})
/**
 * Non-null when this card shows one run_query parameter slice rather than the
 * query's saved snapshot. Read off the execution so it survives every way the
 * card gets mounted — inline in the transcript, and the separate component the
 * side panel mounts from stored state.
 */
const viewerRun = computed(() => deriveViewerRun(props.toolExecution))

const stepOverride = ref<any | null>(null)
const effectiveStep = computed(() => stepOverride.value || step.value)

// ── Params value bar ─────────────────────────────────────────────────────────
// Shows what the snapshot ran with and lets the builder try other values right
// on the card. Runs are viewer-mode (per-user cached, transient) — the shared
// snapshot only changes through the editor's Save. Declaration editing stays
// in the editor modal.
const hydratedParams = ref<any[] | null>(null)
const cardParamSpecs = computed<any[]>(() =>
  hydratedParams.value
  || (((props.toolExecution as any)?.result_json?.parameters as any[]) || []))
const editableCardSpecs = computed(() =>
  cardParamSpecs.value.filter((s: any) => s?.name && s.source !== 'identity'))
const identityCardSpecs = computed(() =>
  cardParamSpecs.value.filter((s: any) => s?.name && s.source === 'identity'))
const cardParamValues = ref<Record<string, any>>({})
const cardParamOptions = ref<Record<string, Array<{ value: any; label: string }>>>({})
const cardAppliedParams = computed(() => (effectiveStep.value as any)?.applied_params || null)
const cardRunLoading = ref(false)
const cardRunError = ref<string | null>(null)

async function ensureCardParams() {
  if (cardParamSpecs.value.length || !queryId.value) return
  try {
    const { data, error } = await useMyFetch(`/api/queries/${queryId.value}`)
    if (!error.value && Array.isArray((data.value as any)?.parameters)) {
      hydratedParams.value = (data.value as any).parameters
    }
  } catch { /* no params bar */ }
}

async function resolveCardOptions() {
  const out: Record<string, Array<{ value: any; label: string }>> = {}
  for (const spec of editableCardSpecs.value) {
    if (Array.isArray(spec.options) && spec.options.length) {
      out[spec.name] = spec.options.map((v: any) =>
        (v && typeof v === 'object' && 'value' in v) ? v : { value: v, label: String(v) })
      continue
    }
    const src = spec.options_source
    if (!src?.query_id) continue
    try {
      const { data } = await useMyFetch(`/api/queries/${src.query_id}`)
      const rows = (data.value as any)?.default_step?.data?.rows || []
      const seen = new Set<string>()
      const opts: Array<{ value: any; label: string }> = []
      for (const r of rows) {
        const value = r?.[src.value_column]
        if (value === undefined || value === null) continue
        const key = String(value)
        if (seen.has(key)) continue
        seen.add(key)
        opts.push({ value, label: String(src.label_column ? (r?.[src.label_column] ?? value) : value) })
      }
      if (opts.length) out[spec.name] = opts
    } catch { /* plain input fallback */ }
  }
  cardParamOptions.value = out
}

async function runCardParams() {
  if (!queryId.value || cardRunLoading.value) return
  cardRunLoading.value = true
  cardRunError.value = null
  try {
    const params: Record<string, any> = {}
    for (const s of editableCardSpecs.value) {
      let v = cardParamValues.value[s.name]
      // date_range: the set bounds; cleared over a default = an explicit null
      // (All) — omitting it would bring the default back
      if (s.type === 'date_range') {
        if (dateRangeReversed(v)) { cardRunError.value = "'from' must not be after 'to'"; return }
        const rv = dateRangeRunValue(s, v)
        if (rv !== undefined) params[s.name] = rv
        continue
      }
      if (v === undefined || v === '' || v === null) continue
      // list-typed params submit arrays; the input takes comma-separated text
      if (s.type === 'list' && typeof v === 'string') {
        const items = v.split(',').map((x: string) => x.trim()).filter(Boolean)
        if (!items.length) continue
        v = items
      }
      params[s.name] = v
    }
    const handle = cardRun.begin()
    const { data, error } = await useMyFetch(`/api/queries/${queryId.value}/run`, {
      method: 'POST', body: { mode: 'viewer', params }, ...handle.fetchOptions,
    })
    // Stopped: the card keeps the rows it had.
    if (cardRun.end(handle, error.value)) return
    if (error.value) throw new Error((error.value as any)?.data?.detail || 'Run failed')
    const res: any = data.value
    if (res?.status === 'error') { cardRunError.value = res?.error || 'Run failed'; return }
    const base = JSON.parse(JSON.stringify(effectiveStep.value || {}))
    stepOverride.value = { ...base, data: res?.data || {}, applied_params: res?.applied_params || params }
  } catch (e: any) {
    cardRunError.value = e?.message || 'Run failed'
  } finally {
    cardRunLoading.value = false
  }
}

function formatAppliedParams(applied: Record<string, any>): string {
  return Object.entries(applied)
    .map(([k, v]) => `${k} = ${v === null || v === undefined ? 'All' : JSON.stringify(v)}`)
    .join(', ')
}

function seedCardValuesFromApplied() {
  // The inputs must agree with the data below them: seed from the snapshot's
  // applied values so a Rock-filtered snapshot shows Rock selected, not an
  // empty "All" placeholder contradicting the rows.
  const applied = cardAppliedParams.value || {}
  for (const s of editableCardSpecs.value) {
    if (cardParamValues.value[s.name] !== undefined) continue
    const av = (applied as any)[s.name]
    if (s.type === 'date_range') {
      // No applied value recorded → the rows came from the default: show it.
      // (An applied null means the run was All: leave the inputs empty.)
      // A copy, so editing a bound never mutates applied_params/the spec.
      const seed = av === undefined ? dateRangeToSend(s.default) : av
      if (seed && typeof seed === 'object' && !Array.isArray(seed)) cardParamValues.value[s.name] = { ...seed }
      continue
    }
    if (av === null || av === undefined) continue
    cardParamValues.value[s.name] = Array.isArray(av) ? av.join(', ') : av
  }
}

function setDateRangeBound(name: string, key: 'from' | 'to', value: string) {
  cardParamValues.value[name] = withDateRangeBound(cardParamValues.value[name], key, value)
}

onMounted(async () => {
  await ensureCardParams()
  if (cardParamSpecs.value.length) {
    seedCardValuesFromApplied()
    await resolveCardOptions()
  }
})
const hydratedVisualization = ref<any | null>(null)

const visualization = computed(() => {
  if (hydratedVisualization.value) return hydratedVisualization.value
  const list = (props.toolExecution as any)?.created_visualizations
  if (Array.isArray(list) && list.length) return list[0]
  // Fallback: build synthetic visualization from result_json (for public/readonly views)
  // Mark as synthetic so we don't allow adding to dashboard with wrong ID
  const rj = props.toolExecution?.result_json as any
  if (rj?.view || rj?.data_model) {
    return {
      id: `viz-${props.toolExecution?.id || 'preview'}`,
      title: rj?.title || rj?.widget_title || 'Results',
      view: rj?.view || { type: rj?.data_model?.type || 'table' },
      status: 'success',
      _isSynthetic: true,  // Flag to prevent adding to dashboard
    }
  }
  return null
})

// ============ SHARED FILTER LOGIC ============
// Filters are now managed via shared events (filter:updated) for dashboard synchronization
const sharedFilters = ref<FilterGroup[]>([])
const filterInstanceId = `toolpreview-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`

// Visualization ID for filter targeting
const visualizationId = computed(() => {
  const v = visualization.value as any
  return v?.id || null
})

// Listen for shared filter updates
function handleSharedFilterUpdate(ev: Event) {
  const detail = (ev as CustomEvent).detail
  if (!detail || detail.source === filterInstanceId) return
  if (reportId.value && detail.reportId !== reportId.value) return
  sharedFilters.value = JSON.parse(JSON.stringify(detail.filters || []))
}

// The table's header filter writes into these same shared filters (one
// condition per column), so there is ONE filter here: what a header filters,
// the chart and the Filters popover show too. The grid lists values from
// every row, not just the filtered ones.
provide(GRID_FILTER_BRIDGE, createReportFilterBridge({
  filters: () => sharedFilters.value,
  vizId: () => (reportId.value && visualizationId.value ? String(visualizationId.value) : null),
  rows: () => {
    const rows = effectiveStep.value?.data?.rows
    return Array.isArray(rows) ? rows : []
  },
  commit: (groups) => {
    sharedFilters.value = JSON.parse(JSON.stringify(groups))
    window.dispatchEvent(new CustomEvent('filter:updated', {
      detail: { reportId: reportId.value, filters: sharedFilters.value, source: filterInstanceId }
    }))
  },
}))

// Count active filters for this visualization
const activeFilterCount = computed(() => {
  if (!visualizationId.value) return 0
  let count = 0
  for (const group of sharedFilters.value) {
    for (const cond of group.conditions) {
      const { vizId } = parseColumnKey(cond.column)
      if (vizId === visualizationId.value) count++
    }
  }
  return count
})

// Apply shared filters to get filtered rows. The view's defaultFilters are NOT
// applied directly here: they reach this computed only through the seeded
// shared-filter state (seedDefaultFiltersFromView), so the filter popover shows
// them and Clear/removing the condition actually restores the rows. First-paint
// correctness for single-value cards is preserved because the seed watcher runs
// synchronously (immediate) during setup, before the first render.
const filteredRows = computed(() => {
  const rows = effectiveStep.value?.data?.rows
  if (!Array.isArray(rows)) return []

  if (sharedFilters.value.length === 0 || !visualizationId.value) return rows

  return rows.filter((row: any) =>
    sharedEvaluateFilters(row, sharedFilters.value, visualizationId.value)
  )
})

// Normalize the view to ensure it's in the v2 format { view: {...}, version: 'v2' }
const normalizedView = computed(() => {
  const v = visualization.value?.view || (step.value as any)?.view
  if (!v) return null
  // Already in v2 format (has .view.type)
  if (v.view?.type) return v
  // Flat format - wrap it
  if (v.type) return { view: v, version: 'v2' }
  return v
})

// ------------------------------------------------------------------
// Default-filter seeding
// When a visualization declares `view.defaultFilters`, push them into the
// shared-filter runtime on first paint so the viz opens filtered. We only
// seed once per viz id so clearing filters doesn't re-seed.
// ------------------------------------------------------------------
const seededDefaultsFor = ref<Set<string>>(new Set())
const lastSeededVizId = ref<string | null>(null)

function seedDefaultFiltersFromView() {
  const vizId = visualizationId.value
  if (!vizId || seededDefaultsFor.value.has(vizId)) return

  // The visualization id can change after hydration (synthetic `viz-<id>`
  // fallback -> real visualization id). Drop the conditions we seeded under the
  // previous id so they don't linger as ghost state nobody can see or remove.
  if (lastSeededVizId.value && lastSeededVizId.value !== vizId) {
    const staleId = lastSeededVizId.value
    sharedFilters.value = sharedFilters.value
      .map(g => ({
        ...g,
        conditions: g.conditions.filter(c => parseColumnKey(c.column).vizId !== staleId)
      }))
      .filter(g => g.conditions.length > 0)
  }

  const v = normalizedView.value as any
  const viewInner = v?.view || v
  const defaults = Array.isArray(viewInner?.defaultFilters) ? viewInner.defaultFilters : []
  if (!defaults.length) {
    seededDefaultsFor.value.add(vizId)
    return
  }

  // Respect existing user-authored filters for this viz
  const alreadyHasConditions = sharedFilters.value.some(g =>
    g.conditions.some(c => parseColumnKey(c.column).vizId === vizId)
  )
  if (alreadyHasConditions) {
    seededDefaultsFor.value.add(vizId)
    return
  }

  const conditions = defaults
    .filter((d: any) => d && typeof d.column === 'string' && d.column.length > 0)
    .map((d: any, i: number) => ({
      id: `default-${vizId}-${i}-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
      column: `${vizId}:${d.column}`,
      operator: String(d.operator || 'equals'),
      value: d.value
    }))

  if (!conditions.length) {
    seededDefaultsFor.value.add(vizId)
    return
  }

  const group: FilterGroup = {
    id: `default-group-${vizId}-${Date.now()}`,
    conditions
  }
  const next = [...sharedFilters.value, group]
  sharedFilters.value = next
  seededDefaultsFor.value.add(vizId)
  lastSeededVizId.value = vizId

  // Broadcast so VisualizationFilter/FilterBuilder receive the seeded state
  try {
    window.dispatchEvent(new CustomEvent('filter:updated', {
      detail: { reportId: reportId.value, filters: next, source: filterInstanceId }
    }))
  } catch {}
}

watch(
  () => {
    const v = normalizedView.value as any
    const viewInner = v?.view || v
    const defaults = Array.isArray(viewInner?.defaultFilters) ? viewInner.defaultFilters : []
    // Stringify so the watcher only fires when the seed-relevant fields change,
    // avoiding deep traversal of the full normalized view.
    return [visualizationId.value, JSON.stringify(defaults)]
  },
  () => { seedDefaultFiltersFromView() },
  { immediate: true }
)

const filteredRowCount = computed(() => filteredRows.value.length)

// Filtered data object for components
const filteredData = computed(() => {
  if (!effectiveStep.value?.data) return null
  return {
    ...effectiveStep.value.data,
    rows: filteredRows.value
  }
})

// Filtered step for table component
const filteredStep = computed(() => {
  if (!effectiveStep.value) return null
  return {
    ...effectiveStep.value,
    data: filteredData.value
  }
})
// ============ END SHARED FILTER LOGIC ============

// Provide a stable widget object for children even if upstream is null
const effectiveWidget = computed(() => {
  const v = visualization.value as any
  const w = widget.value as any
  if (w && w.id) return w
  return { id: v?.id || (props.toolExecution as any)?.created_step_id || 'preview', title: v?.title || widgetTitle.value } as any
})

// Derive query id from available sources
const queryId = computed(() => {
  const v = visualization.value as any
  const s = effectiveStep.value as any
  return v?.query_id || s?.query_id || (props.toolExecution as any)?.result_json?.query_id || null
})

async function hydrateVisualizationIfNeeded() {
  try {
    const v = visualization.value as any
    // Always hydrate if we only have a synthetic visualization (no real viz ID)
    if (v?.id && v?.status && !v?._isSynthetic) return
    if (!queryId.value) return
    const { data, error } = await useMyFetch(`/api/queries/${queryId.value}`, { method: 'GET' })
    if (error.value) return
    const q = data.value as any
    const vList = (q && Array.isArray(q.visualizations)) ? q.visualizations : []
    const ok = vList.find((it: any) => it?.status === 'success') || vList[0]
    if (ok) hydratedVisualization.value = ok
  } catch (_) {
    // noop
  }
}

async function loadReportSnapshotIfNeeded() {
  if (applyReportSnapshot(providedReport)) return
  try {
    if (!reportId.value) return
    const { data, error } = await useMyFetch(`/api/reports/${reportId.value}`, { method: 'GET' })
    if (!error.value) applyReportSnapshot(data.value)
  } catch {}
}

/**
 * The step payload this card should display, for every path that refreshes it.
 *
 * A viewer-run card shows one parameter slice; the query's default step
 * answers the saved values, so fetching it would swap the rows out from under
 * a header that still names the requested params. Re-request the same slice
 * instead — it is served from the per-viewer cache (StepUserResult, keyed by
 * the params fingerprint), so this is a lookup, not a re-execution, and it
 * returns every row rather than the 20-row serialized preview.
 *
 * Identity-sourced values are dropped before submitting: the server resolves
 * those from the session and rejects any the client sends.
 */
async function fetchCardStep(): Promise<any | null> {
  const req = cardHydrationRequest({
    viewerRun: viewerRun.value,
    queryId: queryId.value,
    currentApplied: cardAppliedParams.value,
    paramSpecs: cardParamSpecs.value,
  })
  if (!req) return null

  const { data, error } = await useMyFetch(
    req.url,
    req.method === 'POST' ? { method: 'POST', body: req.body } : { method: 'GET' },
  )
  if (error.value) return null

  if (req.method === 'GET') return ((data.value as any) || {}).step || null

  const res: any = data.value
  if (!res || res.status === 'error') return null
  // Keep the card's own view/data_model; only the rows and the values they
  // answer come from the run.
  const base = JSON.parse(JSON.stringify(effectiveStep.value || {}))
  return {
    ...base,
    data: res.data || {},
    applied_params: res.applied_params || req.body?.params || {},
  }
}

async function hydrateLatestStep() {
  const truncatedKey = truncatedStepKey.value
  isHydratingStep.value = true
  try {
    if (viewerRun.value?.queryId || queryId.value) {
      const fetched = await fetchCardStep()
      if (fetched) stepOverride.value = JSON.parse(JSON.stringify(fetched))
      return
    }
    // No query to resolve (legacy execute tools, deduplicated step payloads):
    // fall back to the canonical Step itself.
    const sid = (props.toolExecution as any)?.created_step_id
    if (!sid) return
    const { data, error } = await useMyFetch(`/api/steps/${sid}`, { method: 'GET' })
    if (!error.value && data.value) {
      stepOverride.value = JSON.parse(JSON.stringify(data.value))
    }
  } catch {} finally {
    isHydratingStep.value = false
    // Settled either way: on failure the chart falls back to the preview.
    if (truncatedKey) settledTruncatedKeys.value.add(truncatedKey)
  }
}

// The step this card shows is a capped preview (see needsFullStep). Keyed so a
// failed upgrade is attempted once per step, not on every re-render.
const truncatedStepKey = computed<string | null>(() => {
  const s: any = effectiveStep.value
  if (!s?.data?.truncated) return null
  return String(s.id || queryId.value || props.toolExecution?.id || 'preview')
})
const settledTruncatedKeys = ref(new Set<string>())
const awaitingFullRows = computed(() =>
  !!truncatedStepKey.value && !settledTruncatedKeys.value.has(truncatedStepKey.value))

// The host can swap a full step back to its preview after mount (the report
// page reloads the transcript when a run finishes). Upgrade it again rather
// than leaving the card on the first rows.
watch(truncatedStepKey, (key) => {
  if (!key || isCollapsed.value || isHydratingStep.value) return
  if (settledTruncatedKeys.value.has(key)) return
  void hydrateLatestStep()
})

// Summary/fork cards start collapsed and hydrate when the user opens one.
// Timeline cards mount already expanded, so they hydrate on mount — but only
// when the inline preview is insufficient (truncated rows, or a card whose
// step payload was deduplicated server-side). Small complete results issue no
// extra requests during report load.
function needsFullStep(): boolean {
  const s: any = effectiveStep.value
  if (!s) return !!(queryId.value || props.toolExecution?.created_step_id)
  const data = s.data
  if (!data) return true
  if (data.truncated) return true
  return !(data.rows?.length || data.columns?.length)
}

function hydrateExpandedCard() {
  void loadReportSnapshotIfNeeded()
  void hydrateVisualizationIfNeeded()
  if (needsFullStep()) void hydrateLatestStep()
}

watch(isCollapsed, (collapsed, wasCollapsed) => {
  if (!collapsed && wasCollapsed) hydrateExpandedCard()
})

// Widget title from various sources
const widgetTitle = computed(() => {
  return widget.value?.title ||
         effectiveStep.value?.title ||
         props.toolExecution?.result_json?.widget_title ||
         'Results'
})

// Row count for display. The inline projection ships only the first
// PREVIEW_ROWS rows and says so (`truncated` + `total_rows`): report the
// server's total rather than the preview's length, so the label never reads
// "20 rows" for a 24-row result while the full set is still on its way.
const rowCount = computed(() => {
  const data = effectiveStep.value?.data
  const rows = data?.rows
  if (!Array.isArray(rows)) return null
  const total = data?.truncated && typeof data?.total_rows === 'number' ? data.total_rows : rows.length
  return `${Math.max(total, rows.length).toLocaleString()}`
})

// True while the full step is being fetched to replace a truncated preview.
const isHydratingStep = ref(false)

// Execution duration for display
const executionDuration = computed(() => {
  const ms = (props.toolExecution as any)?.duration_ms
  if (!ms || ms < 100) return null
  if (ms < 1000) return `${ms}ms`
  const seconds = (ms / 1000).toFixed(1)
  return `${seconds}s`
})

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
  const viewObj = visualization.value?.view as any
  const vType = viewObj?.view?.type || viewObj?.type
  const t = vType || effectiveStep.value?.data_model?.type
  if (!t) return false
  const entry = resolveEntryByType(String(t).toLowerCase())
  if (entry) {
    // treat table as data-only; everything else is a visual
    return entry.componentKey !== 'table.aggrid'
  }
  return chartVisualTypes.has(String(t)) || String(t) === 'count' || String(t) === 'metric_card'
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
// Prefer the visualization.view.type if available; fall back to data_model.type
// Support both v2 schema (view.view.type) and legacy (view.type)
const resolvedCompEl = computed(() => {
  const viewObj = visualization.value?.view as any
  const vType = viewObj?.view?.type || viewObj?.type
  const dmType = effectiveStep.value?.data_model?.type
  return getCompForType(String(vType || dmType || ''))
})

// Check if current visualization is a metric card type
const isMetricCardType = computed(() => {
  const viewObj = visualization.value?.view as any
  const t = String((viewObj?.view?.type || viewObj?.type || effectiveStep.value?.data_model?.type || '')).toLowerCase()
  return t === 'count' || t === 'metric_card'
})

// Adjust height for compact metric cards - dynamically based on content
const chartHeightClass = computed(() => {
  if (isMetricCardType.value) return 'flex items-start'
  if (props.compact) return 'h-[190px]'
  return props.expanded ? 'h-full' : 'h-[340px]'
})

// Dynamic style for metric card height
const chartHeightStyle = computed(() => {
  if (!isMetricCardType.value) return {}

  const viewObj = visualization.value?.view as any
  const viewConfig = viewObj?.view || viewObj || {}

  // Check if sparkline is enabled
  const hasSparkline = viewConfig?.sparkline?.enabled === true
  const sparklineHeight = viewConfig?.sparkline?.height || 64

  // Check if comparison/trend is present
  const hasComparison = !!viewConfig?.comparison

  // Base height for title + value (with padding)
  let height = 120
  // Add space for comparison row if present
  if (hasComparison) height += 28
  // Add sparkline height if enabled (no extra padding - chart is edge to edge)
  if (hasSparkline) height += sparklineHeight

  // Minimum height to ensure good appearance
  height = Math.max(height, 160)

  return { height: `${height}px` }
})

// Determine if table/data is present
const hasData = computed(() => {
  const rows = effectiveStep.value?.data?.rows
  if (Array.isArray(rows)) return rows.length >= 0
  // If structure differs, still attempt to show table; RenderTable guards internal nulls
  return !!effectiveStep.value
})

// Check if code is available. The permission is part of the condition, not just
// the presence of a string: the server already redacts `code` to null, so this
// is the belt to that braces — a payload cached client-side from before a role
// change (or optimistic state from the live stream) must not resurrect the tab.
const hasCode = computed(() => canViewCode.value && !!effectiveStep.value?.code)

// Executed queries from backend (captured from client.execute_query calls)
const executedQueries = computed(() => {
  if (!canViewCode.value) return []
  const queries = props.toolExecution?.result_json?.executed_queries
  return Array.isArray(queries) ? queries : []
})

// Check if we have executed queries to show
const hasExecutedQueries = computed(() => executedQueries.value.length > 0)

// --- Save as cached table ---------------------------------------------------
// Offered on a result that one query against one connection produced, to the
// admins of that connection. The dialog is the same one the agent's tables
// page uses, opened with this result's query already in it.
const { isCustomQueriesEnabled } = useOrgSettings()
const { ensureLoaded: ensureCacheConnections, connectionFor: cacheConnectionFor } = useCacheConnections()
const { ensureLoaded: ensureCachedTableNames } = useCachedTableNames()

const cacheCandidate = computed(() => {
  if (props.compact || props.readonly || !canViewCode.value) return null
  if (!isCustomQueriesEnabled.value) return null
  // The card can show a run other than the one this tool execution recorded:
  // a parameterized query re-run with other values, or a viewer's own run.
  // The query on record would then not be the query behind the rows.
  if (cardParamSpecs.value.length || viewerRun.value?.queryId) return null
  const candidate = cacheCandidateFrom(props.toolExecution?.result_json)
  if (!candidate) return null
  return useCan('manage_connection', { type: 'connection', id: candidate.connectionId }) ? candidate : null
})

watch(cacheCandidate, (c) => { if (c) ensureCacheConnections(c.connectionId) }, { immediate: true })

const cacheConnection = computed(() => cacheConnectionFor(cacheCandidate.value))
const canSaveAsCachedTable = computed(() => !!cacheCandidate.value && !!cacheConnection.value)

// Mounted on first use: the dialog is large, and creating it already open
// skips its open transition so it never appears.
const cacheModalMounted = ref(false)
const cacheModalOpen = ref(false)
const cacheModalLoading = ref(false)
// The dialog fills its form when it goes from closed to open. It is loaded on
// demand, so it must be mounted closed and opened only afterwards: mounted
// already open, it never sees that transition and shows an empty form.
const cacheModalReady = ref(false)
const cacheDefinition = ref('')

async function onCacheModalMounted() {
  cacheModalReady.value = true
  await nextTick()
  cacheModalOpen.value = true
}
const cacheInitialName = computed(() => cacheTableNameFor(widgetTitle.value))

async function openCacheModal() {
  const candidate = cacheCandidate.value
  const toolExecutionId = props.toolExecution?.id
  if (!canSaveAsCachedTable.value || !candidate || !toolExecutionId || cacheModalLoading.value) return
  cacheModalLoading.value = true
  try {
    const { definition, error } = await fetchCacheDefinition(candidate, String(toolExecutionId))
    if (!definition) {
      toast.add({ title: t('tools.widgetPreview.saveAsCachedTableFailed'), description: error, color: 'red' })
      return
    }
    cacheDefinition.value = definition
    if (cacheModalReady.value) {
      cacheModalOpen.value = true
    } else {
      // First use: the dialog is loaded on demand and opens itself once it
      // has mounted (see onCacheModalMounted).
      cacheModalMounted.value = true
    }
  } finally {
    cacheModalLoading.value = false
  }
}

function onCachedTableSaved() {
  // Later results that read the new table are badged as cached.
  const loaded = useState<boolean>('bow-cached-table-names-loaded')
  loaded.value = false
  ensureCachedTableNames()
}

// Per-query timing records; a connector that rewrote a query records the
// request it actually sent there (`sent_request`). Redacted with the code.
const queryTimings = computed(() => {
  if (!canViewCode.value) return []
  const timings = (props.toolExecution?.result_json as any)?.query_timings
  return Array.isArray(timings) ? timings : []
})

// Code to display based on toggle state
const displayedCode = computed(() => {
  if (showFullCode.value || !hasExecutedQueries.value) {
    // The request actually sent, when the connector rewrote the query, follows
    // the code as a comment (the editor is read-only; Edit uses step.code).
    // The source's own query ids follow as one more comment block.
    return withSourceQueryIdsAppended(
      withSentRequestsAppended(
        effectiveStep.value?.code || '',
        queryTimings.value,
        t('tools.widgetPreview.sentRequest'),
      ),
      queryTimings.value,
      t('tools.widgetPreview.sourceQueryId'),
    )
  }
  // Each executed query, followed by the request actually sent when the
  // connector rewrote it, separated by blank lines.
  // Then the source's own id for the query, when it reported one.
  return withSourceQueryIds(
    withSentRequests(
      executedQueries.value,
      queryTimings.value,
      t('tools.widgetPreview.sentRequest'),
    ),
    queryTimings.value,
    t('tools.widgetPreview.sourceQueryId'),
  ).join('\n\n')
})

// Language for Monaco editor based on toggle state
const codeLanguage = computed(() => {
  if (showFullCode.value || !hasExecutedQueries.value) {
    return 'python'
  }
  return 'sql'
})

// Get attempts/errors from tool execution
const attempts = computed(() => {
  const errs = (props.toolExecution?.result_json as any)?.errors || []
  return errs.map((pair: any) => {
    const msg = Array.isArray(pair) ? pair[1] : (pair?.message || String(pair))
    const firstLine = (msg || '').split('\n')[0]
    return firstLine
  })
})

// Show tabs when we have multiple content types available
const showTabs = computed(() => {
  const contentTypes = [showVisual.value, hasData.value, hasCode.value].filter(Boolean).length
  return contentTypes > 1
})

// Error / table-specific helpers
const hasStepError = computed(() => {
  const s: any = effectiveStep.value as any
  if (!s) return false
  if (s.error) return true
  const status = String(s.status || '').toLowerCase()
  return status === 'error' || status === 'fail' || status === 'failed'
})

const tableHasRows = computed(() => {
  const rows = effectiveStep.value?.data?.rows
  return Array.isArray(rows) && rows.length > 0
})

const tableHeightClass = computed(() => {
  if (!tableHasRows.value) return 'min-h-[80px]'
  if (props.compact) return 'h-[200px]'
  return props.expanded ? 'h-full' : 'h-[400px]'
})

// Check if current type is table
const isTableType = computed(() => {
  const viewObj = visualization.value?.view as any
  const t = String((viewObj?.view?.type || viewObj?.type || effectiveStep.value?.data_model?.type || '')).toLowerCase()
  return t === 'table'
})

// Watch for data changes to update active tab
watch([showVisual, hasData, hasCode], () => {
  if (showVisual.value) {
    activeTab.value = 'chart'
  } else if (hasData.value) {
    activeTab.value = 'table'
  } else if (hasCode.value) {
    activeTab.value = 'code'
  }
}, { immediate: true })

function toggleCollapsed() {
  if (props.expanded || props.compact) return
  isCollapsed.value = !isCollapsed.value
}

// Hand the whole execution to the host so the side panel renders this same
// result at full width — every edit/download/dashboard control included.
function openInPanel() {
  emit('openDataPanel', { toolExecution: props.toolExecution, title: widgetTitle.value, visual: showVisual.value })
}

// Chart PNG download
const hasChartForDownload = computed(() => {
  return showVisual.value && hasDataForDownload.value
})

function downloadChartPNG() {
  const container = chartContainerRef.value
  if (!container) return
  const canvas = container.querySelector('canvas')
  if (!canvas) return

  const dataURL = canvas.toDataURL('image/png', 1.0)
  const link = document.createElement('a')
  link.href = dataURL
  link.download = `${widgetTitle.value || 'chart'}.png`
  link.style.visibility = 'hidden'
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
}

// CSV download functionality
const hasDataForDownload = computed(() => {
  const rows = effectiveStep.value?.data?.rows
  return Array.isArray(rows) && rows.length > 0
})

function downloadCSV() {
  const rows = effectiveStep.value?.data?.rows
  const columns = effectiveStep.value?.data?.columns

  if (!Array.isArray(rows) || !Array.isArray(columns) || rows.length === 0) {
    return
  }

  // Header row: prefer the human-readable display name so the CSV matches both
  // the on-screen table and the server-side Excel/CSV export (which use headerName).
  const headers = columns.map(col => col.headerName || col.field || col.colId || '').join(',')
  const csvRows = rows.map(row =>
    columns.map(col => {
      const field = col.field || col.colId
      const value = row[field] || ''
      // Escape quotes and wrap in quotes if contains comma or quote
      const stringValue = String(value)
      if (stringValue.includes(',') || stringValue.includes('"') || stringValue.includes('\n')) {
        return `"${stringValue.replace(/\"/g, '""')}"`
      }
      return stringValue
    }).join(',')
  )

  const csvContent = [headers, ...csvRows].join('\n')

  // Prepend a UTF-8 BOM so Excel auto-detects UTF-8 and renders non-ASCII
  // headers/values (e.g. Hebrew) correctly instead of ANSI mojibake.
  const blob = new Blob(['﻿' + csvContent], { type: 'text/csv;charset=utf-8;' })
  const link = document.createElement('a')
  const url = URL.createObjectURL(blob)
  link.setAttribute('href', url)
  link.setAttribute('download', `${widgetTitle.value || 'data'}.csv`)
  link.style.visibility = 'hidden'
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
}

// Excel (.xlsx) export. Real .xlsx requires a spreadsheet writer, so it is
// generated server-side (pandas + openpyxl) and streamed back as a blob.
// Only available when the step is persisted (has a real server id).
const downloadableStepId = computed(() => {
  const id = effectiveStep.value?.id
  if (!id) return null
  const s = String(id)
  // Synthetic ids built for readonly/public previews can't be exported server-side.
  if (s.startsWith('step-') || s.startsWith('viz-') || s === 'preview') return null
  return s
})

async function downloadExcel() {
  const stepId = downloadableStepId.value
  if (!stepId) {
    // Fallback: no server-side step available, keep the user unblocked with CSV.
    downloadCSV()
    return
  }
  try {
    const { data, error } = await useMyFetch(`/api/steps/${stepId}/export`, {
      query: { format: 'xlsx' },
      responseType: 'blob',
    })
    if (error.value || !data.value) {
      throw new Error(error.value?.message || 'No data received from server.')
    }
    const blob = data.value as Blob
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.setAttribute('href', url)
    link.setAttribute('download', `${widgetTitle.value || 'data'}.xlsx`)
    link.style.visibility = 'hidden'
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    URL.revokeObjectURL(url)
  } catch (e) {
    console.error('Error downloading the Excel file:', e)
  }
}

// Items for the download dropdown (CSV always available; Excel when persisted).
const downloadItems = computed(() => {
  const items: Array<{ label: string; icon: string; click: () => void }> = [
    {
      label: t('tools.widgetPreview.downloadCsv'),
      icon: 'heroicons:document-text',
      click: () => downloadCSV(),
    },
    {
      label: t('tools.widgetPreview.downloadExcel'),
      icon: 'heroicons:table-cells',
      click: () => downloadExcel(),
    },
  ]
  return [items]
})

// --- Add to Dashboard ---
const isAlreadyInDashboard = computed(() => {
  const v = visualization.value as any
  return v?.id && artifactVizIds.value.includes(v.id)
})

const canAddToDashboard = computed(() => {
  if (isExcel.value) return false
  const v = visualization.value as any
  if (!v || !v.id || v._isSynthetic) return false
  if (!reportId.value) return false
  if (props.readonly) return false
  // Show button once we have data (step succeeded), even if viz status
  // hasn't been updated to 'success' yet during streaming
  const stepStatus = effectiveStep.value?.status
  const vizStatus = v.status
  if (vizStatus === 'success' || stepStatus === 'success') return true
  // Also show if we already have rows (data is ready)
  if (effectiveStep.value?.data?.rows?.length > 0) return true
  return false
})

async function addToDashboard() {
  const v = visualization.value as any
  if (!v?.id || !reportId.value || isAddingToDashboard.value) return

  isAddingToDashboard.value = true
  try {
    const { data, error } = await useMyFetch(
      `/api/artifacts/report/${reportId.value}/add-visualization`,
      { method: 'POST', body: { visualization_id: v.id } },
    )
    if (error.value) {
      const msg = (error.value as any)?.data?.detail || 'Failed to add to dashboard'
      console.error('Add to dashboard failed:', msg)
      return
    }
    const result = data.value as any
    if (result?.id) {
      // Track locally so button switches to "Added to Dashboard"
      if (!artifactVizIds.value.includes(v.id)) {
        artifactVizIds.value = [...artifactVizIds.value, v.id]
      }
      window.dispatchEvent(new CustomEvent('artifact:created', { detail: { report_id: reportId.value, artifact_id: result.id } }))
      window.dispatchEvent(new CustomEvent('artifact:open', { detail: { artifact_id: result.id } }))
    }
  } catch (err) {
    console.error('Add to dashboard error:', err)
  } finally {
    isAddingToDashboard.value = false
  }
}

// Helper for external broadcasts
function broadcastDefaultStep(step: any) {
  try {
    if (step?.query_id) {
      window.dispatchEvent(new CustomEvent('query:default_step_changed', { detail: { query_id: step.query_id, step } }))
    }
  } catch {}
}

// Window listeners registered by THIS instance. Kept per instance (not on a
// window global) because several previews live on a page at once — the
// timeline cards plus the side-panel copy — and a shared slot would let the
// last one mounted remove another instance's listeners on unmount.
const windowListeners: Array<[string, EventListener]> = []
function listen(name: string, handler: (ev: any) => void) {
  window.addEventListener(name, handler as EventListener)
  windowListeners.push([name, handler as EventListener])
}

// Keep membership state in sync when dashboard layout changes elsewhere
onMounted(() => {
  // Listen for shared filter updates from VisualizationFilter and FilterBuilder
  window.addEventListener('filter:updated', handleSharedFilterUpdate as any)

  // Defaults seeded during setup were broadcast before children (the filter
  // popover) registered their listeners, so that event was lost. Re-broadcast
  // once now — children have mounted by the time the parent's onMounted runs —
  // so the popover shows the seeded conditions and can remove them.
  if (sharedFilters.value.length > 0) {
    try {
      window.dispatchEvent(new CustomEvent('filter:updated', {
        detail: { reportId: reportId.value, filters: sharedFilters.value, source: filterInstanceId }
      }))
    } catch {}
  }

  // Track which viz IDs are in the active artifact (for "Added to Dashboard" state)
  function handleArtifactVizIds(ev: Event) {
    artifactVizIds.value = (ev as CustomEvent).detail?.visualization_ids || []
  }
  listen('artifact:viz-ids', handleArtifactVizIds)

  function handleVizUpdated(ev: CustomEvent) {
    try {
      const detail: any = (ev as any)?.detail || {}
      const id: string | undefined = detail?.id
      const updated: any = detail?.visualization
      const current = visualization.value as any
      if (!id || !updated || !current?.id) return
      if (String(current.id) !== String(id)) return
      // Update local hydrated viz so preview re-renders with latest view/title
      hydratedVisualization.value = JSON.parse(JSON.stringify({ ...(current || {}), ...(updated || {}) }))
    } catch {}
  }
  listen('visualization:updated', handleVizUpdated)
  // create_data's background visualization inference landed. The props side
  // (result_json / created_step) is patched by the report page; this patches
  // the copies the card fetched itself before the refinement was written.
  function handleVizRefined(ev: CustomEvent) {
    try {
      const d: any = (ev as any)?.detail || {}
      const te: any = props.toolExecution
      const mine = (d.tool_execution_id && String(te?.id) === String(d.tool_execution_id))
        || (d.step_id && String(te?.created_step_id || '') === String(d.step_id))
      if (!mine) return
      if (stepOverride.value && d.data_model) {
        stepOverride.value = { ...stepOverride.value, data_model: JSON.parse(JSON.stringify(d.data_model)) }
      }
      if (hydratedVisualization.value && d.view) {
        hydratedVisualization.value = { ...hydratedVisualization.value, view: JSON.parse(JSON.stringify(d.view)) }
      }
    } catch {}
  }
  listen('visualization:refined', handleVizRefined)
  // Live theme updates from dashboard
  function handleThemeChanged(ev: CustomEvent) {
    try {
      const detail: any = (ev as any)?.detail || {}
      if (!detail) return
      if (String(detail.report_id || '') !== String(reportId.value || '')) return
      reportThemeName.value = detail.themeName || null
      reportOverrides.value = detail.overrides ? JSON.parse(JSON.stringify(detail.overrides)) : null
    } catch {}
  }
  listen('dashboard:theme_changed', handleThemeChanged)
  // Update local step when the editor broadcasts a new default step for this query
  function handleDefaultStepChanged(ev: CustomEvent) {
    try {
      const detail: any = (ev as any)?.detail || {}
      if (!detail?.query_id) return
      if (String(detail.query_id) !== String(queryId.value || '')) return
      // Always refetch from the backend to avoid stale payloads. On a
      // viewer-run card that means re-running the same slice against the new
      // default step — the broadcast payload is the default snapshot, which
      // answers other values, so it is never adopted there.
      ;(async () => {
        try {
          const fetched = await fetchCardStep()
          if (fetched) {
            stepOverride.value = JSON.parse(JSON.stringify(fetched))
          } else if (detail.step && !viewerRun.value?.queryId) {
            stepOverride.value = JSON.parse(JSON.stringify(detail.step))
          }
        } catch {
          if (detail.step && !viewerRun.value?.queryId) {
            stepOverride.value = JSON.parse(JSON.stringify(detail.step))
          }
        }
      })()
    } catch {}
  }
  listen('query:default_step_changed', handleDefaultStepChanged)
  // Allow editor to explicitly rebind this preview to a specific query id
  function handleToolPreviewRebind(ev: CustomEvent) {
    try {
      const detail: any = (ev as any)?.detail || {}
      const teid: string | undefined = detail?.tool_execution_id
      const qid: string | undefined = detail?.query_id
      if (!teid || String(teid) !== String((props.toolExecution as any)?.id || (props.toolExecution as any)?.created_step_id || '')) return
      if (!qid) return
      // Update visualization/query binding and fetch the latest default step immediately
      hydratedVisualization.value = null
      ;(async () => {
        try {
          const fetched = await fetchCardStep()
          if (fetched) {
            stepOverride.value = JSON.parse(JSON.stringify(fetched))
          }
        } catch {}
      })()
    } catch {}
  }
  listen('tool_preview:rebind', handleToolPreviewRebind)
})

onUnmounted(() => {
  // Remove shared filter listener
  try { window.removeEventListener('filter:updated', handleSharedFilterUpdate as any) } catch {}
  for (const [name, handler] of windowListeners.splice(0)) {
    try { window.removeEventListener(name, handler) } catch {}
  }
})

async function addToSpreadsheet() {
  // The inline preview is capped server-side; exports must carry every row.
  if (effectiveStep.value?.data?.truncated) await hydrateLatestStep()
  const step = effectiveStep.value
  if (!step?.data?.columns || !step?.data?.rows) return
  // Build a clean payload with columns (headerName + field) and rows keyed by field
  const columns = step.data.columns
  const rows = step.data.rows
  // Also add lowercase keys to rows for backwards compatibility with cached taskpane
  const normalizedRows = rows.map((row: any) => {
    const normalized: Record<string, any> = {}
    for (const key of Object.keys(row)) {
      normalized[key] = row[key]
      const lower = key.toLowerCase().replace(/ /g, '_')
      if (lower !== key) normalized[lower] = row[key]
    }
    return normalized
  })
  const payload = { widget: { last_step: { ...step, data: { ...step.data, rows: normalizedRows } } } }
  window.parent.postMessage({ type: 'applyToExcel', data: JSON.stringify(payload) }, '*')
}

async function copyQueryId() {
  if (!queryId.value) return
  try {
    await navigator.clipboard.writeText(queryId.value)
    toast.add({ title: t('tools.widgetPreview.copied'), description: t('tools.widgetPreview.copiedDesc'), color: 'green' })
  } catch {
    toast.add({ title: t('tools.widgetPreview.copyFailed'), color: 'red' })
  }
}

function onEditClick() {
  if (!queryId.value) return

  // Emit event with query information for opening the editor
  emit('editQuery', {
    queryId: queryId.value,
    stepId: step.value?.id || null,
    initialCode: step.value?.code || '',
    title: widgetTitle.value
  })
}

// A saved query can be re-pointed to a newer result (Save Query -> Update
// existing). The result it came from is then no longer its source: offer
// "Save Query" on that card again without waiting for a page load.
function onEntityOverwritten(event: Event) {
  const detail = (event as CustomEvent).detail || {}
  const current = effectiveStep.value
  if (!current?.created_entity_id || String(current.created_entity_id) !== String(detail.entity_id)) return
  if (String(current.id) === String(detail.step_id)) return
  stepOverride.value = { ...JSON.parse(JSON.stringify(current)), created_entity_id: null }
}
onMounted(() => window.addEventListener('entity:overwritten', onEntityOverwritten))
onUnmounted(() => window.removeEventListener('entity:overwritten', onEntityOverwritten))

async function handleEntitySaved() {
  openEntityModal.value = false

  // Refresh the step to get the updated created_entity_id
  try {
    if (queryId.value || viewerRun.value?.queryId) {
      const fetched = await fetchCardStep()
      if (fetched) {
        stepOverride.value = JSON.parse(JSON.stringify(fetched))
      }
    }
  } catch (e) {
    console.error('Error refreshing step after entity save:', e)
  }
}

onMounted(() => {
  if (isCollapsed.value) {
    void loadReportSnapshotIfNeeded()
  } else {
    hydrateExpandedCard()
  }
})
</script>

<style scoped>
.widget-container {
  @apply mt-2 mb-2 border border-gray-100 dark:border-gray-800 rounded-lg bg-white dark:bg-gray-900 shadow-sm;
}

.widget-header {
  @apply px-3 py-2 cursor-pointer hover:bg-gray-50 dark:hover:bg-gray-800 border-b border-gray-100 dark:border-gray-800 transition-colors duration-150;
}

.widget-title {
  @apply text-chat-2 font-medium text-gray-700 dark:text-gray-300 select-none;
}

.widget-content {
  @apply p-3;
}

/* Compact mode: the host (a popover) supplies the frame. */
.widget-container--compact {
  @apply mt-0 mb-0 border-0 shadow-none bg-transparent;
}
.widget-content--compact {
  @apply p-2 overflow-y-auto;
  max-height: 300px;
}
/* A glance has no use for the grid's paging bar; the full result has it. */
.widget-content--compact :deep(.ag-paging-panel) {
  display: none;
}
.widget-content--compact .widget-tabs {
  @apply mb-1.5;
}
.widget-content--compact .widget-tabs > button {
  @apply px-2 py-1 text-2xs;
}

/* Side-panel mode: the same card, sized to the pane the way a document is
   in the file panel. Height flows down flex-1/min-h-0 so the chart or grid
   fills what the toolbar, tabs and action bar leave over, instead of the
   fixed 340/400px an inline card gets. */
.widget-container--expanded {
  @apply mt-0 mb-0 h-full flex flex-col min-h-0;
}

.widget-header--expanded {
  @apply cursor-default flex-shrink-0;
}

.widget-header--expanded:hover {
  @apply bg-transparent;
}

.widget-content--expanded {
  @apply flex-1 min-h-0 flex flex-col overflow-y-auto;
}

.fade-enter-active,
.fade-leave-active {
  transition: opacity 0.2s ease;
}

.fade-enter-from,
.fade-leave-to {
  opacity: 0;
}

.slide-fade-enter-active {
  transition: all 0.2s ease-out;
}

.slide-fade-leave-active {
  transition: all 0.2s ease-in;
}

.slide-fade-enter-from,
.slide-fade-leave-to {
  transform: translateY(-10px);
  opacity: 0;
}
</style>
