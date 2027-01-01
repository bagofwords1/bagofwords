<template>
  <div class="flex flex-col min-h-0">
    <!-- Suite + build pickers live with the editor, not the dialog chrome:
         the right-hand pane needs them exactly as much as the modal did. -->
    <div class="mb-3">
            <!-- The dialog needs its own title; the right-hand pane already has
                 one in its header, so it hides this row rather than showing the
                 same words twice. -->
            <div v-if="closable" class="flex items-center justify-between">
                <h3 class="text-lg font-semibold text-gray-900 dark:text-white">{{ isEditing ? $t('agentsPage.editTest') : $t('agentsPage.newTest') }}</h3>
                <UButton color="gray" variant="ghost" icon="i-heroicons-x-mark-20-solid" @click="requestClose" />
            </div>
            <USelectMenu v-if="folderId && folderSuites?.length && !isEditing" v-model="selectedSuiteIdLocal"
              :options="folderSuites" option-attribute="name" value-attribute="id" size="xs" class="mt-2 md:w-64"
              :aria-label="$t('evals.tests.colSuite')" />
            <div class="mt-2 flex flex-col md:flex-row md:items-center gap-2">
                <label for="test-case-name" class="text-xs text-gray-600 dark:text-gray-400 md:w-20">{{ $t('evals.editor.name') }}</label>
                <UInput id="test-case-name" v-model="caseName" size="xs" class="flex-1 md:max-w-lg" maxlength="200" :placeholder="$t('evals.editor.namePlaceholder')" />
                <span v-if="promptMode && promptMode !== 'chat'" data-testid="case-mode" class="shrink-0 inline-flex items-center px-1.5 h-5 rounded bg-blue-50 text-blue-700 dark:bg-blue-500/10 dark:text-blue-400 text-2xs font-medium">{{ $t('evals.editor.mode', { mode: promptMode === 'training' ? $t('prompts.modeTraining') : promptMode }) }}</span>
            </div>
            <div v-if="!folderId" class="mt-2 space-y-2">
                <div class="flex flex-col md:flex-row md:items-center gap-2">
                    <div class="text-xs text-gray-600 dark:text-gray-400 md:w-20">{{ $t('evals.tests.colSuite') }}</div>
                    <div class="flex-1">
                        <USelectMenu
                            v-model="selectedSuiteIdLocal"
                            :options="suiteOptions"
                            :loading="suitesLoading"
                            option-attribute="label"
                            value-attribute="value"
                            size="xs"
                            class="text-xs w-full md:w-64"
                            @change="onSuiteMenuChanged"
                        >
                            <template #option="{ option }">
                                <div class="flex items-center gap-1.5 min-w-0 w-full">
                                    <span class="text-xs truncate">{{ option.label }}</span>
                                    <span v-if="option.hint" class="ms-auto shrink-0 text-2xs px-1 rounded bg-gray-100 dark:bg-gray-800 text-gray-500 dark:text-gray-400">{{ option.hint }}</span>
                                </div>
                            </template>
                        </USelectMenu>
                    </div>
                </div>
                <div class="flex flex-col md:flex-row md:items-center gap-2">
                    <div class="text-xs text-gray-600 dark:text-gray-400 md:w-20">{{ $t('evals.runs.colBuild') }}</div>
                    <div class="flex-1">
                        <USelectMenu
                            v-model="selectedBuildId"
                            :options="buildOptions"
                            :loading="buildsLoading"
                            option-attribute="label"
                            value-attribute="value"
                            size="xs"
                            class="text-xs w-full md:w-64"
                        >
                            <template #option="{ option }">
                                <div class="text-xs truncate">{{ option.label }}</div>
                            </template>
                        </USelectMenu>
                    </div>
                </div>
                <div class="text-2xs text-ink-muted">
                    {{ $t('evals.editor.buildHint') }}
                </div>
            </div>
    </div>
    <div class="max-h-[62vh] overflow-hidden pe-1">
        <div v-if="initialLoading" class="min-h-[420px] flex flex-col items-center justify-center gap-2 text-ink-muted">
            <UIcon name="i-heroicons-arrow-path" class="w-6 h-6 animate-spin" />
            <div class="text-xs">{{ $t('common.loading') }}</div>
        </div>
        <!-- Nothing to edit: a blank form here would overwrite the saved test. -->
        <div v-else-if="loadError" class="min-h-[420px] flex flex-col items-center justify-center gap-2 text-center" role="alert" data-testid="case-load-error">
            <div class="text-sm font-medium text-gray-900 dark:text-white">{{ $t('evals.editor.loadFailed') }}</div>
            <div class="text-xs text-ink-muted">{{ loadError }}</div>
            <UButton size="xs" color="gray" variant="soft" icon="i-heroicons-arrow-path" @click="props.caseId && loadCaseForEdit(props.caseId)">{{ $t('common.retry') }}</UButton>
        </div>
        <div v-else class="grid grid-cols-1 md:grid-cols-2 gap-4 min-h-[420px]">
        <!-- Left: Prompt -->
        <div class="border border-gray-200 dark:border-gray-700 rounded-lg overflow-hidden">
            <div class="px-3 py-2 border-b border-gray-200 dark:border-gray-700 text-xs text-gray-600 dark:text-gray-400">{{ $t('evals.run.prompt') }}</div>
            <div class="p-2">
                <TestPromptBox
                    :folder-id="folderId"
                    :folder-name="folderName"
                    :textareaContent="promptText"
                    :selectedDataSources="testSelectedDataSources"
                    :selectedModelId="testSelectedModelId"
                    permission="manage_evals"
                    @update:modelValue="(v:string) => promptText = v"
                    @update:selectedDataSources="(v:any[]) => testSelectedDataSources = v"
                    @update:selectedModelId="(v:string) => testSelectedModelId = v"
                    :selectedEffort="testSelectedEffort"
                    @update:selectedEffort="(v:string) => testSelectedEffort = v"
                    @update:uploadedFiles="(v:any[]) => testUploadedFiles = v"
                    @update:mentions="(v:any[]) => testMentions = v"
                />
                <div v-if="keptFiles.length" class="px-3 pb-2 flex flex-wrap items-center gap-1.5 text-2xs" data-testid="case-files">
                    <span v-for="f in keptFiles" :key="f.id" class="inline-flex items-center gap-1 max-w-full rounded bg-gray-100 dark:bg-gray-800 px-1.5 py-0.5 text-gray-700 dark:text-gray-300">
                        <UIcon name="i-heroicons-paper-clip" class="w-3 h-3 shrink-0" />
                        <span class="truncate" dir="auto">{{ f.filename || $t('evals.editor.missingFile') }}</span>
                        <button type="button" :aria-label="$t('common.remove')" @click="keptFiles = keptFiles.filter(k => k.id !== f.id)"><UIcon name="i-heroicons-x-mark" class="w-3 h-3" /></button>
                    </span>
                </div>
            </div>
        </div>

        <!-- Right: Expectations Builder -->
        <div class="border border-gray-100 dark:border-gray-800 rounded-lg overflow-hidden flex flex-col max-h-[58vh]">
            <div class="px-3 py-2 border-b border-gray-100 dark:border-gray-800 text-xs text-gray-700 dark:text-gray-300">{{ $t('evals.run.expectations') }}</div>
            <div class="p-3 flex-1 flex flex-col space-y-3 overflow-y-auto">
                <div v-if="categoryRules.length === 0 && !otherRules.length" class="p-6 text-center" data-testid="case-no-rules">
                  <div class="text-sm font-medium text-gray-800 dark:text-gray-200 mb-1">{{ $t('evals.editor.noRulesTitle') }}</div>
                  <div class="text-2xs text-gray-500 dark:text-gray-400 mb-3">{{ $t('evals.editor.noRulesHint') }}</div>
                  <div class="flex items-center justify-center">
                    <UButton color="blue" size="xs" variant="soft" icon="i-heroicons-plus" @click="addCategory">{{ $t('evals.editor.addRule') }}</UButton>
                  </div>
                  <div class="text-2xs text-gray-500 dark:text-gray-400 mt-2" v-if="catalogLoading">{{ $t('common.loading') }}</div>
                </div>
                <template v-else>
                  <div class="flex items-center gap-2">
                      <UButton color="blue" size="xs" variant="soft" icon="i-heroicons-plus" @click="addCategory">{{ $t('evals.editor.addRule') }}</UButton>
                      <div class="text-2xs text-gray-500 dark:text-gray-400 ms-auto" v-if="catalogLoading">{{ $t('common.loading') }}</div>
                  </div>
                  <!-- Category list -->
                  <div class="space-y-3">
                    <div v-for="cat in categoryRules" :key="cat.key" class="rounded-md border border-blue-200">
                    <!-- Header: Category anchor + remove -->
                    <div class="flex items-center gap-2 px-3 py-2">
                      <div class="w-56">
                        <USelectMenu
                          v-model="cat.categoryId"
                          :options="categoryOptions"
                          option-attribute="label"
                          value-attribute="id"
                          size="xs"
                          class="text-xs w-32"
                          :ui="{ content: 'w-56' }"
                          :uiMenu="{
                            base: 'w-56',
                          }"
                          @change="() => onChangeCategory(cat)"
                        >
                          <template #option="{ option }">
                            <div class="text-xs truncate">{{ option.label }}</div>
                          </template>
                        </USelectMenu>
                      </div>
                      <div class="ms-auto">
                        <UButton color="gray" variant="ghost" icon="i-heroicons-trash" @click="removeCategory(cat.key)" />
                      </div>
                    </div>

                    <!-- Category helper text -->
                    <div class="px-3 pb-1 text-2xs text-gray-500 dark:text-gray-400">
                      {{ categoryShortHelp(cat.categoryId) }}
                    </div>

                    <!-- Field rows -->
                    <div v-if="cat.categoryId === 'judge'" class="px-3 pb-3 space-y-3">
                      <!-- Judge prompt textarea -->
                      <div class="space-y-1">
                        <div class="text-2xs text-gray-500 dark:text-gray-400 mb-1">{{ $t('evals.run.prompt') }}</div>
                        <textarea v-text-dir.align
                          v-model="(getJudgeRule(cat, 'prompt').matcher as any).value"
                          rows="4"
                          class="border border-gray-300 dark:border-gray-600 rounded px-2 py-1 text-xs w-full"
                          :placeholder="$t('evals.editor.judgePlaceholder')"
                        />
                      </div>
                      <div class="space-y-1">
                        <div class="text-2xs text-gray-500 dark:text-gray-400 mb-1">{{ $t('evals.editor.output') }}</div>
                        <div class="flex items-center gap-2">
                          <span class="bg-green-100 dark:bg-green-900/50 text-green-800 dark:text-green-300 text-xs px-2 py-1 rounded-md">{{ $t('evals.run.rulePass') }}</span>
                          <span class="bg-red-100 dark:bg-red-900/50 text-red-800 dark:text-red-300 text-xs px-2 py-1 rounded-md">{{ $t('evals.run.ruleFail') }}</span>
                        </div>
                      </div>
                      <!-- Judge model selector (popover UI like PromptBoxV2) -->
                      <div class="space-y-1">
                        <div class="text-2xs text-gray-500 dark:text-gray-400 mb-1">{{ $t('evals.run.model') }}</div>
                        <UPopover>
                          <UTooltip :text="judgeSelectedModelLabel(cat)" :popper="{ strategy: 'fixed', placement: 'bottom-start' }">
                            <button class="text-gray-600 dark:text-gray-400 hover:text-gray-900 dark:hover:text-white hover:bg-gray-50 dark:hover:bg-gray-800 rounded-md px-2 py-1 text-xs flex items-center border border-gray-200 dark:border-gray-700">
                              <Icon name="heroicons-cpu-chip" class="w-4 h-4" />
                              <span class="ms-1 truncate max-w-[240px] text-start">{{ judgeSelectedModelLabel(cat) }}</span>
                            </button>
                          </UTooltip>
                          <template #panel="{ close }">
                            <div class="p-2 text-xs max-h-64 overflow-y-auto w-[260px]">
                              <div class="px-2 py-1 rounded hover:bg-gray-100 dark:hover:bg-gray-800 cursor-pointer flex items-center" @click="() => { setJudgeModel(cat, null); close(); }">
                                <span class="font-medium flex-1 text-start">{{ $t('evals.editor.judgeDefault') }}</span>
                                <Icon v-if="!(getJudgeRule(cat, 'model_id').matcher as any).value" name="heroicons-check" class="w-4 h-4 text-blue-500 ms-2 flex-shrink-0" />
                              </div>
                              <div v-for="m in judgeModels" :key="m.id || m.model_id" class="px-2 py-1 rounded hover:bg-gray-100 dark:hover:bg-gray-800 cursor-pointer flex items-center" @click="() => { setJudgeModel(cat, m); close(); }">
                                <div class="me-2">
                                  <LLMProviderIcon :provider="m.provider?.provider_type || 'default'" :icon="true" class="w-4 h-4" />
                                </div>
                                <div class="flex flex-col flex-1 text-start min-w-0">
                                  <span class="font-medium truncate">{{ m.name || m.model_id }}</span>
                                  <span class="text-gray-500 dark:text-gray-400 text-2xs truncate">{{ m.provider?.name || m.provider_name || '' }}</span>
                                </div>
                                <Icon v-if="(getJudgeRule(cat, 'model_id').matcher as any).value && [m.id, m.model_id].includes((getJudgeRule(cat, 'model_id').matcher as any).value)" name="heroicons-check" class="w-4 h-4 text-blue-500 ms-2 flex-shrink-0" />
                              </div>
                            </div>
                          </template>
                        </UPopover>
                      </div>
                    </div>
                    <div v-else class="px-3 pb-3 space-y-2">
                      <div v-for="fr in cat.fieldRules" :key="fr.key" class="grid grid-cols-1 md:grid-cols-8 gap-2 items-center">
                        <!-- Field -->
                        <div class="md:col-span-2">
                          <div class="text-2xs text-gray-500 dark:text-gray-400 mb-1">{{ $t('evals.editor.field') }}</div>
                          <USelectMenu
                            v-model="fr.target.field"
                            :options="fieldOptionsForCategory(cat.categoryId)"
                            option-attribute="label"
                            value-attribute="key"
                            size="xs"
                            class="text-xs"
                            :ui="{ width: 'w-72' }"
                            :uiMenu="{
                              base: 'w-56',
                            }"
                            @change="() => onChangeField(cat, fr)"
                          >
                            <template #option="{ option }">
                              <div class="text-xs truncate">{{ option.label }}</div>
                            </template>
                          </USelectMenu>
                        </div>
                        <!-- Op -->
                        <div class="md:col-span-2">
                          <div class="text-2xs text-gray-500 dark:text-gray-400 mb-1">{{ $t('evals.editor.operator') }}</div>
                          <USelectMenu
                            v-model="(fr.matcher as any).type"
                            :options="opOptionsFor(cat, fr)"
                            option-attribute="label"
                            value-attribute="value"
                            size="xs"
                            class="text-xs"
                            :ui="{ width: 'w-72' }"
                            :uiMenu="{
                              base: 'w-56',
                            }"
                            @change="() => onChangeOp(fr)"
                          >
                            <template #option="{ option }">
                              <div class="text-xs truncate">{{ option.label }}</div>
                            </template>
                          </USelectMenu>
                        </div>
                        <!-- Value editor -->
                        <div class="md:col-span-3">
                          <div class="text-2xs text-gray-500 dark:text-gray-400 mb-1">{{ $t('evals.editor.value') }}</div>
                          <div v-if="(fr.matcher as any).type === 'number.cmp' || (fr.matcher as any).type === 'length.cmp'" class="flex items-center gap-2">
                            <USelectMenu
                              v-model="(fr.matcher as any).op"
                              :options="cmpOps"
                              option-attribute="label"
                              value-attribute="value"
                              size="xs"
                              class="text-xs"
                            >
                              <template #option="{ option }">
                                <div class="text-xs truncate">{{ option.label }}</div>
                              </template>
                            </USelectMenu>
                            <input type="number" v-model.number="(fr.matcher as any).value" class="border border-gray-300 dark:border-gray-600 rounded px-2 py-1 text-xs w-full" />
                          </div>
                          <USelectMenu
                            v-else-if="getFieldMeta(cat.categoryId, fr.target.field)?.options?.length && (fr.matcher as any).type !== 'text.regex' && (fr.matcher as any).type !== 'list.contains_any' && (fr.matcher as any).type !== 'list.contains_all'"
                            v-model="(fr.matcher as any).value"
                            :options="getFieldMeta(cat.categoryId, fr.target.field)?.options || []"
                            option-attribute="label"
                            value-attribute="value"
                            size="xs"
                            class="text-xs w-full"
                           >
                             <template #option="{ option }">
                               <div class="text-xs truncate">{{ option.label }}</div>
                             </template>
                           </USelectMenu>
                          <input v-else-if="(fr.matcher as any).type === 'text.regex'" type="text" v-model="(fr.matcher as any).pattern" class="border border-gray-300 dark:border-gray-600 rounded px-2 py-1 text-xs w-full" placeholder="/pattern/" />
                          <input v-else-if="(fr.matcher as any).type === 'list.contains_any' || (fr.matcher as any).type === 'list.contains_all'" type="text" v-model="fr.valuesComma" @change="onValuesCommaChange(fr)" class="border border-gray-300 dark:border-gray-600 rounded px-2 py-1 text-xs w-full" placeholder="apple, banana" />
                          <input v-else type="text" v-model="(fr.matcher as any).value" class="border border-gray-300 dark:border-gray-600 rounded px-2 py-1 text-xs w-full" />
                        </div>
                        <div class="md:col-span-1 flex items-end justify-end h-full">
                          <UButton color="gray" size="xs" variant="ghost" icon="i-heroicons-trash" @click="removeField(cat, fr.key)" />
                        </div>
                      </div>
                      <div class="pt-1" v-if="cat.categoryId !== 'judge'">
                        <UButton color="gray" variant="soft" size="xs" icon="i-heroicons-plus" @click="addField(cat)">{{ $t('evals.editor.addCondition') }}</UButton>
                      </div>
                    </div>
                  </div>
                  </div>
                </template>

                <!-- Other rules (preserved through round-trip) -->
                <div v-if="otherRules.length" class="space-y-2 pt-2 border-t border-gray-100 dark:border-gray-800">
                  <div class="text-2xs text-gray-500 dark:text-gray-400">{{ $t('evals.editor.otherRules') }}</div>
                  <div v-for="({ rule: r }, idx) in otherRules" :key="`other:${idx}`" class="rounded-md border border-blue-200 px-3 py-2 space-y-2">
                    <div class="flex items-center gap-2">
                      <span class="bg-blue-50 dark:bg-blue-950 text-blue-700 dark:text-blue-300 text-2xs uppercase tracking-wide px-2 py-0.5 rounded">{{ r.type }}</span>
                      <UButton class="ms-auto" color="gray" variant="ghost" size="xs" icon="i-heroicons-trash" @click="removeOtherRule(idx)" />
                    </div>

                    <template v-if="r.type === 'tool.calls'">
                      <div class="grid grid-cols-1 md:grid-cols-8 gap-2 items-center">
                        <div class="md:col-span-3">
                          <div class="text-2xs text-gray-500 dark:text-gray-400 mb-1">{{ $t('evals.editor.tool') }}</div>
                          <input type="text" v-model="r.tool" class="border border-gray-300 dark:border-gray-600 rounded px-2 py-1 text-xs w-full" placeholder="e.g. create_data" />
                        </div>
                        <div class="md:col-span-2">
                          <div class="text-2xs text-gray-500 dark:text-gray-400 mb-1">{{ $t('evals.editor.minCalls') }}</div>
                          <input type="number" min="0" v-model.number="r.min_calls" class="border border-gray-300 dark:border-gray-600 rounded px-2 py-1 text-xs w-full" />
                        </div>
                        <div class="md:col-span-3">
                          <div class="text-2xs text-gray-500 dark:text-gray-400 mb-1">{{ $t('evals.editor.maxCalls') }}</div>
                          <input type="number" min="0" :value="r.max_calls ?? ''" @input="(e: any) => { const v = e.target.value; r.max_calls = v === '' ? null : Number(v) }" class="border border-gray-300 dark:border-gray-600 rounded px-2 py-1 text-xs w-full" />
                        </div>
                      </div>
                    </template>

                    <template v-else-if="r.type === 'ordering'">
                      <div class="text-2xs text-gray-600 dark:text-gray-400">
                        {{ $t('evals.editor.toolOrder') }} <span class="font-mono" dir="ltr">{{ (r.sequence || []).map((s: any) => s.tool_or_bind).join(' → ') }}</span>
                      </div>
                      <div class="text-2xs text-ink-muted">{{ $t('evals.editor.readOnly') }}</div>
                    </template>

                    <template v-else-if="r.type === 'phase'">
                      <div class="text-2xs text-gray-600 dark:text-gray-400">
                        {{ $t(r.occurred === false ? 'evals.editor.phaseDidNotRun' : 'evals.editor.phaseRan', { phase: r.phase }) }}
                      </div>
                      <div class="text-2xs text-ink-muted">{{ $t('evals.editor.readOnly') }}</div>
                    </template>

                    <template v-else>
                      <pre class="text-2xs bg-gray-50 dark:bg-gray-900 p-2 rounded overflow-x-auto">{{ JSON.stringify(r, null, 2) }}</pre>
                    </template>
                  </div>
                </div>
            </div>
        </div>
        </div>
    </div>
    <!-- Homed on the agent being authored against; without it the create
         asks for an org-wide shelf and 403s for an agent manager. -->
    <CreateSuiteModal v-if="showCreateSuiteModal" v-model="showCreateSuiteModal" :data-source-id="props.agentId || null" @created="onSuiteCreatedFromModal" />
  </div>
</template>

<script setup lang="ts">
import TestPromptBox from '~/components/monitoring/TestPromptBox.vue'
import LLMProviderIcon from '~/components/LLMProviderIcon.vue'
import CreateSuiteModal from '~/components/monitoring/CreateSuiteModal.vue'

// Use agent selector for initial data source selection
const { selectedAgentObjects } = useAgent()
const toast = useToast()
const { t } = useI18n()
const { getErrorMessage } = useErrorMessage()

const props = withDefaults(defineProps<{
  modelValue?: boolean, suiteId: string, caseId?: string, agentId?: string, folderId?: string, folderName?: string, folderSuites?: {id:string, name:string}[],
  /** Show the title row's dismiss button. The right-hand pane has its own. */
  closable?: boolean,
}>(), { modelValue: true, closable: true })
const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  (e: 'close'): void
  (e: 'created', payload: any): void
  (e: 'updated', payload: any): void
  (e: 'promoted', payload: { id: string, status: string }): void
}>()

// Mounted means open. A host that unmounts the editor closes it.
const isOpen = computed({ get: () => props.modelValue !== false, set: (v) => emit('update:modelValue', v) })
const isEditing = computed(() => !!props.caseId)
// A case this editor already created while open in create mode. "Save and Run"
// creates the case before it starts the run, so when the run then fails the
// editor stays open on a case that exists — and the next Save used to POST it
// again, filing a duplicate. Once set, every save is an update of this case.
const savedCaseId = ref<string | null>(null)
const persistedCaseId = computed(() => props.caseId || savedCaseId.value)
// The saved case as loaded. A save changes only what was edited: everything
// else (mode, files, mentions, a rule's phase and turn) stays as it is here.
const loadedCase = ref<any>(null)
const loadError = ref('')
const caseName = ref('')
const promptMode = ref('')
const keptFiles = ref<{ id: string, filename?: string }[]>([])
const promptText = ref('')
const isSaving = ref(false)
const isRunning = ref(false)
// Set from the loaded case. A draft is left out of suite runs until promoted.
const caseStatus = ref('')
const caseAgentIds = ref<string[]>([])
const isPromoting = ref(false)
const isDraft = computed(() => caseStatus.value === 'draft')
// The server's rule: a folder's case follows the suite it is in (folderSuites
// lists the owned ones), any other needs every agent the case targets.
const canPromote = computed(() => isDraft.value && (props.folderId
  ? !!props.folderSuites?.some(s => String(s.id) === String(props.suiteId))
  : useCanAll('manage_evals', 'data_source', caseAgentIds.value)))
// True while the modal is fetching the data it needs to render (suites,
// builds, catalog, and — when editing — the case itself).
const caseLoading = ref(false)
const buildsLoading = ref(false)
const router = useRouter()
// Suites
const suitesLoading = ref(false)
const suites = ref<Array<{ id: string, name: string, scope?: 'agent' | 'global' | 'other' }>>([])
const selectedSuiteIdLocal = ref<string>(props.suiteId || '')
const suiteOptions = computed(() => {
  const base = (suites.value || []).map(s => ({
    label: s.name,
    value: s.id,
    // Only meaningful next to an agent's own shelves; with no agent every
    // suite here is org-wide and the tag would be on every row. 'other' is the
    // one case worth flagging regardless — a shelf belonging to a different
    // agent, which only appears when an existing case is already filed there.
    hint: s.scope === 'other' ? t('evals.editor.anotherAgent')
      : (props.agentId && s.scope === 'global') ? t('evals.strip.orgWide') : '',
  }))
  return [...base, { label: t('evals.editor.createSuite'), value: '__create__', hint: '' }]
})
const showCreateSuiteModal = ref(false)
// Build selection for test runs
interface BuildItem { id: string; build_number: number; source?: string; is_main?: boolean }
const builds = ref<BuildItem[]>([])
const selectedBuildId = ref<string>('latest')
const buildOptions = computed(() => {
    const opts = [{ label: t('evals.editor.latestBuild'), value: 'latest' }]
    const entries = builds.value.map(b => ({
        label: `${t('evals.run.build', { n: b.build_number })}${b.is_main ? ` (${t('evals.editor.currentBuild')})` : ''} - ${b.source || 'user'}`,
        value: b.id
    }))
    return [...opts, ...entries]
})
// Test prompt context
const testSelectedDataSources = ref<any[]>([])
const testSelectedModelId = ref<string>('')
// Reasoning level saved with the case, so a run is reproducible.
const testSelectedEffort = ref<string>('')
const testUploadedFiles = ref<any[]>([])
const testMentions = ref<any[]>([])
// Catalog and targets (Category → Field)
type AllowedOp = 'text.contains' | 'text.not_contains' | 'text.equals' | 'text.regex' | 'number.cmp' | 'list.contains' | 'list.contains_any' | 'list.contains_all' | 'length.cmp'
type ValueType = 'text' | 'number' | 'list<string>' | 'list<object>' | 'object'
type SelectOption = { label: string, value: any }
type FieldDescriptor = { key: string, label: string, value_type: ValueType, allowed_ops: AllowedOp[], io?: 'input'|'output', examples?: any[], options?: SelectOption[] }
type CategoryDescriptor = { id: string, label: string, kind: 'tool'|'metadata'|'completion', tool_name?: string, fields: FieldDescriptor[] }
type TestCatalog = { categories: CategoryDescriptor[] }

const catalogLoading = ref(false)
const initialLoading = computed(() => caseLoading.value || suitesLoading.value || buildsLoading.value || catalogLoading.value)
const categories = ref<CategoryDescriptor[]>([])
const categoryById = computed(() => Object.fromEntries(categories.value.map(c => [c.id, c])))

// Field rules state
type Matcher = any
type FieldRuleUI = {
  key: string
  /** The saved rule this row was read from, and its place in the case. */
  src?: any
  order?: number
  categoryKind: CategoryDescriptor['kind']
  target: { category: string, field: string, occurrence?: number }
  allowedOps: AllowedOp[]
  matcher: Matcher
  valuesComma?: string // for contains_any/all editing convenience
}

type CategoryRuleUI = {
  key: string
  categoryId: string
  categoryKind: CategoryDescriptor['kind']
  fieldRules: FieldRuleUI[]
}

const categoryRules = ref<CategoryRuleUI[]>([])
// Non-field rules (tool.calls / ordering / phase / unknown). Round-tripped
// verbatim on save so create_eval-authored drafts don't lose data when an
// admin opens them in this modal. `judge` (new shape) is converted to/from
// the legacy judge category UI instead of living here.
const otherRules = ref<{ rule: any, order: number }[]>([])
const judgeModels = ref<any[]>([])

const cmpOps = [
  { label: '>', value: 'gt' },
  { label: '≥', value: 'gte' },
  { label: '<', value: 'lt' },
  { label: '≤', value: 'lte' },
  { label: '=', value: 'eq' },
  { label: '≠', value: 'ne' },
]

const categoryOptions = computed(() => (categories.value || []).map(c => ({ id: c.id, label: c.label })))
const categoryShortHelp = (categoryId: string) => {
  return categoryId === 'judge' ? t('evals.editor.judgeHelp') : t('evals.editor.fieldHelp')
}

const fieldOptionsForCategory = (categoryId: string) => {
  const cat = categoryById.value[categoryId]
  if (!cat) return [] as Array<{ key: string; label: string }>
  return cat.fields.map(f => ({ key: f.key, label: f.label }))
}

const getFieldMeta = (categoryId: string, fieldKey: string): FieldDescriptor | undefined => {
  const cat = categoryById.value[categoryId]
  return cat?.fields.find(f => f.key === fieldKey)
}

const opOptionsFor = (cat: CategoryRuleUI, r: FieldRuleUI) => {
  const catMeta = categoryById.value[cat.categoryId]
  const field = catMeta?.fields.find(f => f.key === r.target.field)
  const ops = field?.allowed_ops || []
  const labelFor = (op: AllowedOp) => {
    if (op === 'text.contains') return t('evals.op.textContains')
    if (op === 'text.not_contains') return t('evals.op.textNotContains')
    if (op === 'text.equals') return t('evals.op.textEquals')
    if (op === 'text.regex') return t('evals.op.textRegex')
    if (op === 'number.cmp') return t('evals.op.numberCmp')
    if (op === 'length.cmp') return t('evals.op.lengthCmp')
    if (op === 'list.contains') return t('evals.op.listContains')
    if (op === 'list.contains_any') return t('evals.op.listContainsAny')
    if (op === 'list.contains_all') return t('evals.op.listContainsAll')
    return op
  }
  return ops.map(op => ({ label: labelFor(op), value: op }))
}

// Create missing categories/fields dynamically for legacy or custom rules so edit works
function ensureDynamicCategoryAndField(categoryId: string, fieldKey: string, matcherType?: string) {
  // If category exists and field exists, nothing to do
  const existingCat = (categories.value || []).find(c => c.id === categoryId)
  if (existingCat) {
    const fieldExists = (existingCat.fields || []).some(f => f.key === fieldKey)
    if (fieldExists) return
  }
  // Build a new or augmented category descriptor
  const deriveKind = (catId: string): CategoryDescriptor['kind'] => {
    if (catId === 'completion') return 'completion'
    if (catId === 'metadata' || catId === 'judge') return 'metadata'
    return catId.startsWith('tool:') ? 'tool' as const : 'metadata'
  }
  const humanize = (s: string) => {
    try {
      return s.replace(/_/g, ' ').replace(/\b\w/g, (m) => m.toUpperCase())
    } catch {
      return s
    }
  }
  const valueTypeForMatcher = (m?: string): ValueType => {
    if (!m) return 'text'
    if (m === 'number.cmp' || m === 'length.cmp') return 'number'
    if (m === 'list.contains_any' || m === 'list.contains_all') return 'list<string>'
    if (m === 'list.contains') return 'text'
    if (m.startsWith('text.')) return 'text'
    return 'text'
  }
  const allowedOpsForMatcher = (m?: string): AllowedOp[] => {
    if (!m) return ['text.contains']
    if (m === 'number.cmp') return ['number.cmp']
    if (m === 'length.cmp') return ['length.cmp']
    if (m === 'list.contains_any') return ['list.contains_any']
    if (m === 'list.contains_all') return ['list.contains_all']
    if (m === 'list.contains') return ['list.contains']
    if (m === 'text.regex') return ['text.regex']
    if (m === 'text.equals') return ['text.equals']
    if (m === 'text.not_contains') return ['text.not_contains']
    return ['text.contains']
  }
  const newField: FieldDescriptor = {
    key: fieldKey,
    label: humanize(fieldKey),
    value_type: valueTypeForMatcher(matcherType),
    allowed_ops: allowedOpsForMatcher(matcherType),
    io: undefined,
    examples: [],
    options: [],
  }
  if (existingCat) {
    existingCat.fields = [...existingCat.fields, newField]
    // trigger reactivity by replacing array
    categories.value = categories.value.map(c => (c.id === existingCat.id ? existingCat : c))
  } else {
    const newCat: CategoryDescriptor = {
      id: categoryId,
      label: categoryId.startsWith('tool:') ? humanize(categoryId.split(':')[1] || categoryId) : humanize(categoryId),
      kind: deriveKind(categoryId),
      tool_name: categoryId.startsWith('tool:') ? (categoryId.split(':')[1] || undefined) : undefined,
      fields: [newField],
    }
    categories.value = [...categories.value, newCat]
  }
}

const loadCatalog = async () => {
  catalogLoading.value = true
  try {
    const res: any = await useMyFetch('/api/tests/catalog')
    if (res?.error?.value) throw res.error.value
    const data = (res?.data?.value || {}) as TestCatalog
    categories.value = data.categories || []
  } catch (e) {
    console.error('Failed to load test catalog', e)
  } finally {
    catalogLoading.value = false
  }
}

// Before any await, so the prompt box's selector sees the in-context agent on
// its very first render instead of mounting against an empty selection.
if (!isEditing.value) seedAgentSelection()

onMounted(async () => {
  if (isEditing.value) caseLoading.value = true
  await Promise.all([loadSuites(), loadBuilds(), loadCatalog(), loadJudgeModels()])
  // Prepopulate when editing; otherwise seed create defaults (agent + Judge rule)
  // here — the open watch doesn't fire when the modal mounts already-open (v-if).
  if (isEditing.value && props.caseId) {
    await loadCaseForEdit(props.caseId)
  } else {
    resetFormForCreate()
  }
})

watch(() => props.suiteId, (v) => {
  if (v && !selectedSuiteIdLocal.value) selectedSuiteIdLocal.value = v
})

// Ensure we fetch latest case data when the modal opens or caseId changes
watch([() => props.caseId, isOpen], async ([cid, open]) => {
  if (open && cid) {
    caseLoading.value = true
    // Ensure dependencies are loaded
    if ((categories.value || []).length === 0) await loadCatalog()
    if ((suites.value || []).length === 0) await loadSuites()
    await loadCaseForEdit(String(cid))
  } else if (open && !cid) {
    // Opening fresh create modal: reset state to avoid leaking previous edit values
    resetFormForCreate()
  }
})

// This asked for every suite in the ORGANIZATION, so authoring a case for one
// agent offered the shelves of all the others — while the tree beside it, asking
// the same endpoint with a scope, said "No suites yet" for the same agent. Two
// answers to one question on one screen, and picking a foreign entry silently
// filed the case onto another agent's shelf (create_case gates on the case's
// agents, never on the destination suite).
//
// Org-wide suites stay offered: their cases run against every agent, so they are
// a real destination, not clutter. They are just labelled as such — which also
// disambiguates two suites that happen to share a name.
async function loadSuites() {
  if (props.folderId) return
  suitesLoading.value = true
  try {
    const scoped = props.agentId
      ? `data_source_id=${encodeURIComponent(props.agentId)}`
      : 'scope=global'
    const reqs = [useMyFetch(`/api/tests/suites?limit=100&${scoped}`)]
    // An agent's own shelves come first, then the org-wide ones. With no agent
    // the first request already IS the org-wide list — don't ask twice.
    if (props.agentId) reqs.push(useMyFetch('/api/tests/suites?limit=100&scope=global'))
    const [own, global] = await Promise.all(reqs)
    const rows = (r: any) => ((r?.data?.value || []) as Array<{ id: string, name: string }>)
    suites.value = rows(own).map(s => ({ ...s, scope: 'agent' as const }))
      .concat(rows(global).map(s => ({ ...s, scope: 'global' as const })))
  } catch (e) {
    suites.value = []
  } finally {
    suitesLoading.value = false
  }
}

async function loadBuilds() {
  if (props.folderId) return
  buildsLoading.value = true
  try {
    const res = await useMyFetch<{ items: BuildItem[] }>('/api/builds?limit=20')
    builds.value = (res.data.value as any)?.items || []
  } catch (e) {
    console.error('Failed to load builds', e)
  } finally {
    buildsLoading.value = false
  }
}

// Editing a case whose suite is outside this editor's scope — one filed onto
// another agent's shelf back when the picker offered every suite in the org.
// Narrowing the list would otherwise blank the Suite box for it and hide where
// the case actually lives, so the row is added back, named and tagged.
async function ensureSuiteListed(suiteId: string) {
  if (props.folderId) return
  if (!suiteId || (suites.value || []).some(s => s.id === suiteId)) return
  try {
    const res: any = await useMyFetch(`/api/tests/suites/${suiteId}`)
    const s = res?.data?.value
    if (!s?.id) return
    const scope = s.data_source_id
      ? (String(s.data_source_id) === String(props.agentId) ? 'agent' : 'other')
      : 'global'
    suites.value = [...suites.value, { id: s.id, name: s.name, scope: scope as any }]
  } catch { /* leave it unlisted rather than block the edit */ }
}

async function ensureSuiteId(): Promise<string> {
  // Prefer explicit selection
  if (selectedSuiteIdLocal.value) return selectedSuiteIdLocal.value
  if (props.suiteId) return props.suiteId
  throw new Error(t('evals.editor.suiteRequired'))
}

function onSuiteMenuChanged() {
  if (selectedSuiteIdLocal.value === '__create__') {
    // reset selection and open create modal
    selectedSuiteIdLocal.value = props.suiteId || ''
    showCreateSuiteModal.value = true
  }
}

function onSuiteCreatedFromModal(suite: { id: string; name: string }) {
  // Update list and select the newly created suite
  const exists = (suites.value || []).some(s => s.id === suite.id)
  // CreateSuiteModal is handed this editor's agent, so a suite made here is
  // homed on it (org-wide only when there is no agent) — tag it to match, or the
  // row it inserts would read "Org-wide" against an agent's own new shelf.
  const scope = props.agentId ? 'agent' as const : 'global' as const
  if (!exists) suites.value = [...suites.value, { id: suite.id, name: suite.name, scope }]
  selectedSuiteIdLocal.value = suite.id
}

const defaultMatcherFor = (field: FieldDescriptor): Matcher => {
  const op = field.allowed_ops[0]
  if (op === 'number.cmp') return { type: 'number.cmp', op: 'gt', value: 0 }
  if (op === 'length.cmp') return { type: 'length.cmp', op: 'gt', value: 0 }
  if (op === 'text.regex') return { type: 'text.regex', pattern: '' }
  if (op === 'list.contains_any') return { type: 'list.contains_any', values: [] }
  if (op === 'list.contains_all') return { type: 'list.contains_all', values: [] }
  if (op === 'list.contains') return { type: 'list.contains', value: '' }
  // text.contains / text.equals / text.not_contains
  return { type: op, value: '' }
}

const removeCategory = (key: string) => {
  categoryRules.value = categoryRules.value.filter(c => c.key !== key)
}

const removeOtherRule = (idx: number) => {
  otherRules.value = otherRules.value.filter((_, i) => i !== idx)
}

const onValuesCommaChange = (r: FieldRuleUI) => {
  const raw = (r.valuesComma || '').split(',').map(s => s.trim()).filter(Boolean)
  ;(r.matcher as any).values = raw
}

const defaultMatcherForOp = (op: AllowedOp) => {
  if (op === 'number.cmp') return { type: 'number.cmp', op: 'gt', value: 0 }
  if (op === 'length.cmp') return { type: 'length.cmp', op: 'gt', value: 0 }
  if (op === 'text.regex') return { type: 'text.regex', pattern: '' }
  if (op === 'list.contains_any') return { type: 'list.contains_any', values: [] }
  if (op === 'list.contains_all') return { type: 'list.contains_all', values: [] }
  if (op === 'list.contains') return { type: 'list.contains', value: '' }
  // text.contains / text.equals / text.not_contains
  return { type: op, value: '' }
}

function makeFieldRuleFor(cat: CategoryDescriptor, field: FieldDescriptor): FieldRuleUI {
  return {
    key: `${cat.id}:${field.key}:${Date.now()}:${Math.random().toString(36).slice(2, 6)}`,
    categoryKind: cat.kind,
    target: { category: cat.id, field: field.key },
    allowedOps: field.allowed_ops,
    matcher: defaultMatcherFor(field),
    valuesComma: '',
  }
}

const addCategory = async () => {
  if (!categories.value.length) await loadCatalog()
  // Judge is the default expectation for a new rule.
  const cat = categories.value.find(c => c.id === 'judge') || categories.value[0]
  if (!cat) return
  const firstField = cat.fields[0]
  if (!firstField) return
  const fieldRule = makeFieldRuleFor(cat, firstField)
  const entry: CategoryRuleUI = {
    key: `${cat.id}:${Date.now()}:${Math.random().toString(36).slice(2, 6)}`,
    categoryId: cat.id,
    categoryKind: cat.kind,
    fieldRules: [fieldRule],
  }
  categoryRules.value.push(entry)
}

const addField = (cat: CategoryRuleUI) => {
  const meta = categoryById.value[cat.categoryId]
  if (!meta) return
  const firstField = meta.fields[0]
  if (!firstField) return
  cat.fieldRules.push(makeFieldRuleFor(meta, firstField))
}

const removeField = (cat: CategoryRuleUI, fieldKey: string) => {
  cat.fieldRules = cat.fieldRules.filter(fr => fr.key !== fieldKey)
}

// Ensure a judge field rule exists and return it
const getJudgeRule = (cat: CategoryRuleUI, fieldKey: 'prompt' | 'model_id'): FieldRuleUI => {
  let found = cat.fieldRules.find(fr => fr.target.field === fieldKey)
  if (found) return found
  const meta = categoryById.value[cat.categoryId]
  const field = meta?.fields.find(f => f.key === fieldKey)
  if (meta && field) {
    const created = makeFieldRuleFor(meta, field)
    cat.fieldRules.push(created)
    return created
  }
  // Fallback placeholder rule
  const placeholder: FieldRuleUI = {
    key: `${cat.categoryId}:${fieldKey}:${Date.now()}`,
    categoryKind: cat.categoryKind,
    target: { category: cat.categoryId, field: fieldKey },
    allowedOps: ['text.equals'] as any,
    matcher: { type: 'text.equals', value: '' },
  }
  cat.fieldRules.push(placeholder)
  return placeholder
}

async function loadJudgeModels() {
  try {
    const { data } = await useMyFetch('/api/llm/models?is_enabled=true')
    // The judge grades text; image-generation models can't (server options exclude them too).
    judgeModels.value = ((data as any)?.value || []).filter((m: any) => !m?.supports_image_generation)
  } catch (e) {
    judgeModels.value = []
  }
}

function judgeSelectedModelLabel(cat: CategoryRuleUI): string {
  const val = (getJudgeRule(cat, 'model_id').matcher as any).value
  if (!val) return t('evals.editor.judgeDefault')
  const m = (judgeModels.value || []).find((x: any) => x.id === val || x.model_id === val)
  return m?.name || m?.model_id || val
}

function setJudgeModel(cat: CategoryRuleUI, m: any) {
  (getJudgeRule(cat, 'model_id').matcher as any).value = m?.model_id || m?.value || ''
}

const onChangeCategory = (cat: CategoryRuleUI) => {
  const meta = categoryById.value[cat.categoryId]
  if (!meta) return
  // Special-case judge: create prompt + model_id rules and hide operators in UI
  if (meta.id === 'judge') {
    const promptField = meta.fields.find(f => f.key === 'prompt') || meta.fields[0]
    const modelField = meta.fields.find(f => f.key === 'model_id') || meta.fields[1] || meta.fields[0]
    const rules: FieldRuleUI[] = []
    if (promptField) rules.push(makeFieldRuleFor(meta, promptField))
    if (modelField && modelField !== promptField) rules.push(makeFieldRuleFor(meta, modelField))
    cat.categoryKind = meta.kind
    cat.fieldRules = rules
    return
  }
  const firstField = meta.fields[0]
  if (!firstField) return
  // Reset fields for simplicity when changing category
  cat.categoryKind = meta.kind
  cat.fieldRules = [makeFieldRuleFor(meta, firstField)]
}

const onChangeField = (cat: CategoryRuleUI, r: FieldRuleUI) => {
  const meta = categoryById.value[cat.categoryId]
  const field = meta?.fields.find(f => f.key === r.target.field)
  if (!field) return
  r.allowedOps = field.allowed_ops
  r.matcher = defaultMatcherFor(field)
  r.valuesComma = ''
}

const onChangeOp = (r: FieldRuleUI) => {
  const op = (r.matcher as any)?.type as AllowedOp
  r.matcher = defaultMatcherForOp(op)
  r.valuesComma = ''
}

const normalizeMatcher = (m: any) => {
  // Ensure numeric values are numbers
  if (m?.type === 'number.cmp') return { type: m.type, op: m.op, value: Number(m.value ?? 0) }
  if (m?.type === 'length.cmp') return { type: m.type, op: m.op, value: Number(m.value ?? 0) }
  if (m?.type === 'text.regex') return { type: m.type, pattern: String(m.pattern ?? '') }
  if (m?.type === 'list.contains_any' || m?.type === 'list.contains_all') return { type: m.type, values: Array.isArray(m.values) ? m.values : [] }
  if (m?.type === 'list.contains') return { type: m.type, value: m.value }
  if (m?.type?.startsWith('text.')) return { type: m.type, value: String(m.value ?? '') }
  return m
}

// Emit rules in the shapes the backend expects, in the case's own order, each
// keeping whatever this editor does not show (phase, turn, a target's extras):
//   - judge category UI -> {type:"judge", prompt, model}
//   - other categories  -> {type:"field", target, matcher}
//   - `otherRules` (tool.calls / ordering / phase / unknown) as they are.
const serializeRules = (): any[] => {
  const out: { order: number, rule: any }[] = []
  const last = Number.MAX_SAFE_INTEGER
  for (const cat of categoryRules.value) {
    if (cat.categoryId === 'judge') {
      const prompt = cat.fieldRules.find(fr => fr.target.field === 'prompt')
      const model = (cat.fieldRules.find(fr => fr.target.field === 'model_id')?.matcher as any)?.value
      const { target: _target, matcher: _matcher, ...kept } = prompt?.src || {}
      const rule: any = { ...kept, type: 'judge', prompt: String((prompt?.matcher as any)?.value || '') }
      if (model) rule.model = String(model)
      else delete rule.model
      out.push({ order: prompt?.order ?? last, rule })
      continue
    }
    for (const r of cat.fieldRules) {
      const sameTarget = r.src?.target?.category === r.target.category && r.src?.target?.field === r.target.field
      const sameOp = r.src?.matcher?.type === (r.matcher as any)?.type
      out.push({ order: r.order ?? last, rule: {
        ...r.src,
        type: 'field',
        target: { ...(sameTarget ? r.src.target : {}), ...r.target },
        matcher: { ...(sameOp ? r.src.matcher : {}), ...normalizeMatcher(r.matcher) },
      } })
    }
  }
  return out.concat(otherRules.value).sort((a, b) => a.order - b.order).map(e => e.rule)
}

// ---- What was edited ----------------------------------------------------

async function namedFiles(c: any): Promise<{ id: string, filename?: string }[]> {
  const ids = (c.prompt_json?.files || []).map((f: any) => String(f?.id || f)).filter(Boolean)
  if (!ids.length) return []
  // The folder's case list carries no file names; the case itself does.
  let named = c.prompt_files
  if (!named) named = ((await useMyFetch<any>(`/api/tests/cases/${c.id}`)).data.value as any)?.prompt_files
  const names = Object.fromEntries((named || []).map((f: any) => [String(f.id), f.filename]))
  return ids.map((id: string) => ({ id, filename: names[id] }))
}

const MENTION_GROUPS: [string, string][] = [['DATA SOURCES', 'data_source'], ['TABLES', 'datasource_table'], ['FILES', 'file'], ['ENTITIES', 'entity']]
// Mentions as the prompt box stores them: one group per kind. A saved mention
// goes only when its name was taken out of the text.
function currentMentions(): { name: string, items: any[] }[] {
  const saved: any[] = loadedCase.value?.prompt_json?.mentions || []
  const before = String(loadedCase.value?.prompt_json?.content || '')
  const keep = (m: any) => {
    const label = String(m?.name || m?.filename || m?.title || '')
    return !label || !before.includes(label) || promptText.value.includes(label)
  }
  const added = testMentions.value || []
  const flat = saved.filter(g => g && !Array.isArray(g.items))
  const groups = MENTION_GROUPS.map(([name, type]) => {
    const kept = [...(saved.find(g => g?.name === name)?.items || []), ...flat.filter(m => m.type === type)].filter(keep)
    const ids = new Set(kept.map((m: any) => String(m.id)))
    return { name, items: [...kept, ...added.filter((m: any) => m.type === type && !ids.has(String(m.id)))] }
  })
  return groups
}

// Everything this editor can change, comparable field by field.
const currentState = () => ({
  name: caseName.value.trim(),
  content: promptText.value.trim(),
  model_id: testSelectedModelId.value || '',
  reasoning_effort: testSelectedEffort.value || '',
  files: [...new Set([...keptFiles.value, ...(testUploadedFiles.value || [])].map((f: any) => String(f.id || '')).filter(Boolean))],
  mentions: currentMentions(),
  agents: (testSelectedDataSources.value || []).map((ds: any) => String(ds.id)).sort(),
  suite: selectedSuiteIdLocal.value || '',
  rules: serializeRules(),
})
type EditorState = ReturnType<typeof currentState>
const savedState = ref<EditorState | null>(null)
const markSaved = () => { savedState.value = JSON.parse(JSON.stringify(currentState())) }
const edited = (field: keyof EditorState, now: EditorState) =>
  JSON.stringify(now[field]) !== JSON.stringify(savedState.value?.[field])
const canSave = computed(() => !initialLoading.value && !loadError.value)
const isDirty = computed(() => {
  if (!canSave.value || !savedState.value) return false
  const now = currentState()
  return (Object.keys(now) as (keyof EditorState)[]).some(field => edited(field, now))
})
/** True when closing loses nothing, or the user agreed to lose it. */
const canLeave = () => !isDirty.value || confirm(t('evals.editor.discardConfirm'))
onBeforeRouteLeave(() => canLeave())
const warnBeforeUnload = (e: BeforeUnloadEvent) => { if (isDirty.value) e.preventDefault() }
onMounted(() => window.addEventListener('beforeunload', warnBeforeUnload))
onBeforeUnmount(() => window.removeEventListener('beforeunload', warnBeforeUnload))

// Both signals: a modal host listens for update:modelValue, a pane for close.
const close = () => { emit('update:modelValue', false); emit('close') }
const requestClose = () => { if (canLeave()) close() }

// Default the "Agents" selection. An explicit in-context agent (modal opened
// from an agent's panel) wins; otherwise inherit the globally-selected agents,
// which are themselves empty under Auto. Empty stays empty: that IS Auto.
//
// Seeded synchronously at setup, not from onMounted — the prompt box mounts in
// the same tick, and anything it reads after four awaited API calls arrives too
// late to be the selector's initial value.
function seedAgentSelection() {
  if (props.folderId) { testSelectedDataSources.value = []; return }
  const agentSelection = selectedAgentObjects.value || []
  if (props.agentId) {
    const match = agentSelection.find((a: any) => a.id === props.agentId)
    testSelectedDataSources.value = [match ? { id: match.id, name: match.name, type: match.type } : { id: props.agentId }]
  } else {
    testSelectedDataSources.value = agentSelection.map((a: any) => ({ id: a.id, name: a.name, type: a.type }))
  }
}

function resetFormForCreate() {
  promptText.value = ''
  seedAgentSelection()
  testSelectedModelId.value = ''
  testSelectedEffort.value = ''
  testUploadedFiles.value = []
  testMentions.value = []
  selectedSuiteIdLocal.value = props.suiteId || ''
  savedCaseId.value = null
  loadedCase.value = null
  loadError.value = ''
  caseName.value = ''
  promptMode.value = ''
  keptFiles.value = []
  // New cases default the expectation to a Judge rule (not create_data).
  categoryRules.value = []
  otherRules.value = []
  void addCategory().then(markSaved)
}

const folderCasesPath = computed(() => `/folders/${props.folderId}/knowledge/evals/${selectedSuiteIdLocal.value || props.suiteId}/cases`)

// Both give back the whole saved case: a folder's endpoints answer with its
// name only, and the next save builds on what this one sent.
async function createCase(now: EditorState): Promise<any> {
  const suiteId = await ensureSuiteId()
  const body = {
    name: now.name || now.content.slice(0, 60),
    prompt_json: {
      content: now.content, model_id: now.model_id || undefined, reasoning_effort: now.reasoning_effort || undefined,
      mentions: now.mentions, files: now.files,
    },
    expectations_json: { spec_version: 1, rules: now.rules },
    data_source_ids_json: now.agents,
  }
  const res: any = await useMyFetch(props.folderId ? folderCasesPath.value : `/api/tests/suites/${suiteId}/cases`, { method: 'POST', body })
  if (res?.error?.value) throw res.error.value
  return { ...body, ...res.data.value }
}

// Sends only what was edited, so a save can't undo what this editor does not show.
async function updateCase(now: EditorState): Promise<any | null> {
  const body: any = {}
  if (edited('name', now)) body.name = now.name || now.content.slice(0, 60)
  const prompt = (['content', 'model_id', 'reasoning_effort', 'files', 'mentions'] as const).filter(f => edited(f, now))
  if (prompt.length) {
    body.prompt_json = { ...(loadedCase.value?.prompt_json || {}) }
    for (const f of prompt) body.prompt_json[f] = now[f] || (f === 'content' ? '' : undefined)
  }
  if (edited('rules', now)) body.expectations_json = { ...(loadedCase.value?.expectations_json || { spec_version: 1 }), rules: now.rules }
  if (!props.folderId) {
    if (edited('agents', now)) body.data_source_ids_json = now.agents
    if (edited('suite', now)) body.suite_id = await ensureSuiteId()
  }
  if (!Object.keys(body).length) return null
  const id = persistedCaseId.value
  const res: any = await useMyFetch(props.folderId ? `${folderCasesPath.value}/${id}` : `/api/tests/cases/${id}`, { method: 'PATCH', body })
  if (res?.error?.value) throw res.error.value
  return { ...loadedCase.value, ...body, ...res.data.value }
}

/** Save what changed and return the case's id. Throws the server's refusal. */
async function persist(): Promise<string> {
  const now = currentState()
  if (persistedCaseId.value) {
    const updated = await updateCase(now)
    if (updated) {
      loadedCase.value = updated
      savedState.value = JSON.parse(JSON.stringify(now))
      emit('updated', updated)
    }
    return String(persistedCaseId.value)
  }
  const created = await createCase(now)
  savedCaseId.value = String(created.id)
  loadedCase.value = created
  savedState.value = JSON.parse(JSON.stringify(now))
  emit('created', created)
  return savedCaseId.value
}

const save = async () => {
  if (isSaving.value || isRunning.value || !canSave.value) return
  isSaving.value = true
  try {
    await persist()
    close()
  } catch (e: any) {
    // Say why: a rejected save keeps the editor open with everything in it.
    toast.add({ title: t('evals.tests.saveFailed'), description: getErrorMessage(e, e?.message), color: 'red' })
  } finally {
    isSaving.value = false
  }
}

const runNow = async () => {
  if (isRunning.value || isSaving.value || !canSave.value) return
  isRunning.value = true
  try {
    let caseId: string
    try {
      caseId = await persist()
    } catch (e: any) {
      toast.add({ title: t('evals.tests.saveFailed'), description: getErrorMessage(e, e?.message), color: 'red' })
      return
    }
    const buildId = selectedBuildId.value === 'latest' ? null : selectedBuildId.value
    const runRes: any = await useMyFetch('/api/tests/runs', {
      method: 'POST',
      body: { case_ids: [caseId], folder_id: props.folderId, trigger_reason: 'manual', build_id: buildId }
    })
    if (runRes?.error?.value) throw runRes.error.value
    await router.push(`/evals/runs/${runRes.data.value.id}`)
    close()
  } catch (e: any) {
    // The case is saved at this point; only the run failed.
    toast.add({ title: t('evals.tests.runFailed'), description: getErrorMessage(e, e?.message), color: 'red' })
  } finally {
    isRunning.value = false
  }
}

// Status only: unsaved edits stay in the editor for Save.
async function promote() {
  const id = persistedCaseId.value
  if (!id || isPromoting.value) return
  isPromoting.value = true
  try {
    const res: any = await useMyFetch(`/api/tests/cases/${id}/status`, { method: 'PATCH', body: { status: 'active' } })
    if (res?.error?.value) throw res.error.value
    caseStatus.value = res?.data?.value?.status || 'active'
    emit('promoted', { id, status: caseStatus.value })
    toast.add({ title: t('evals.tests.toastPromoted'), color: 'green' })
  } catch (e: any) {
    toast.add({ title: t('evals.tests.toastPromoteFailed'), description: getErrorMessage(e), color: 'red' })
  } finally {
    isPromoting.value = false
  }
}

async function loadCaseForEdit(caseId: string) {
  caseLoading.value = true
  loadError.value = ''
  try {
    const res: any = await useMyFetch(props.folderId ? folderCasesPath.value : `/api/tests/cases/${caseId}`)
    const c = props.folderId ? res?.data?.value?.find((item:any) => item.id === caseId) : res?.data?.value
    if (res?.error?.value) throw res.error.value
    if (!c) throw new Error(t('evals.tests.caseNotFound'))
    loadedCase.value = c
    caseName.value = c.name || ''
    promptMode.value = c.prompt_json?.mode || ''
    caseStatus.value = c.status || ''
    caseAgentIds.value = (c.data_source_ids_json || []).map(String)
    // Suite
    selectedSuiteIdLocal.value = c.suite_id || selectedSuiteIdLocal.value
    await ensureSuiteListed(selectedSuiteIdLocal.value)
    // Prompt
    promptText.value = (c.prompt_json?.content || '').trim()
    testUploadedFiles.value = []
    testMentions.value = []
    keptFiles.value = await namedFiles(c)
    testSelectedModelId.value = c.prompt_json?.model_id || ''
    testSelectedEffort.value = c.prompt_json?.reasoning_effort || ''
    // Data sources (best-effort; PromptBox does not accept initial props)
    testSelectedDataSources.value = Array.isArray(c.data_source_ids_json) ? c.data_source_ids_json.map((id: string) => ({ id })) : []
    // Rules → UI
    const rules = Array.isArray(c.expectations_json?.rules) ? c.expectations_json.rules : []
    const groupedByCategory: Record<string, CategoryRuleUI[]> = {}
    const ensureGroup = (catId: string, catMeta: CategoryDescriptor, forceNew: boolean = false) => {
      if (!groupedByCategory[catId]) groupedByCategory[catId] = []
      if (!forceNew && groupedByCategory[catId].length > 0) return groupedByCategory[catId][groupedByCategory[catId].length - 1]
      const group: CategoryRuleUI = {
        key: `${catId}:${Date.now()}:${Math.random().toString(36).slice(2,6)}`,
        categoryId: catId,
        categoryKind: catMeta.kind,
        fieldRules: []
      }
      groupedByCategory[catId].push(group)
      return group
    }

    const findJudgeGroupForModel = () => {
      const arr = groupedByCategory['judge'] || []
      return arr.find(g => !g.fieldRules.some(fr => fr.target.field === 'model_id'))
    }

    // Reset preserved-other rules; we'll repopulate from this case's payload
    otherRules.value = []
    for (const [order, r] of rules.entries()) {
      if (r?.type !== 'field') {
        // create_eval (and any new authoring path) emits non-field rule
        // shapes: tool.calls / judge / ordering / phase. The legacy
        // field-only loop dropped them on the floor and the modal showed
        // "No rules yet". Convert judge into the existing UI; preserve the
        // rest verbatim so save round-trips them.
        if (r?.type === 'judge' && typeof r?.prompt === 'string') {
          const judgeMeta = categoryById.value['judge']
          if (judgeMeta) {
            const promptField = judgeMeta.fields.find((f: any) => f.key === 'prompt') || judgeMeta.fields[0]
            const modelField = judgeMeta.fields.find((f: any) => f.key === 'model_id') || judgeMeta.fields[1]
            const group = ensureGroup('judge', judgeMeta, true)
            if (promptField) {
              const fr = makeFieldRuleFor(judgeMeta, promptField)
              ;(fr.matcher as any) = { type: 'text.equals', value: r.prompt }
              fr.src = r
              fr.order = order
              group.fieldRules.push(fr)
            }
            if (modelField) {
              const fr = makeFieldRuleFor(judgeMeta, modelField)
              ;(fr.matcher as any) = { type: 'text.equals', value: r.model || '' }
              group.fieldRules.push(fr)
            }
          } else {
            otherRules.value.push({ rule: r, order })
          }
        } else if (r && typeof r === 'object') {
          otherRules.value.push({ rule: r, order })
        }
        continue
      }
      const catId = r?.target?.category
      const fieldKey = r?.target?.field
      if (!catId || !fieldKey) continue
      // Ensure catalog has this category/field even if backend catalog doesn't include it (legacy/custom)
      ensureDynamicCategoryAndField(String(catId), String(fieldKey), r?.matcher?.type)
      const catMeta = categoryById.value[catId]
      const field = catMeta?.fields.find((f: any) => f.key === fieldKey)
      if (!catMeta || !field) continue

      let group: CategoryRuleUI
      if (catId === 'judge') {
        if (fieldKey === 'prompt') {
          group = ensureGroup(catId, catMeta, true)
        } else if (fieldKey === 'model_id') {
          group = findJudgeGroupForModel() || ensureGroup(catId, catMeta, true)
        } else {
          group = ensureGroup(catId, catMeta, true)
        }
      } else {
        group = ensureGroup(catId, catMeta, false)
      }

      const fr = makeFieldRuleFor(catMeta, field)
      // Overwrite matcher and target occurrence if present
      fr.src = r
      fr.order = order
      fr.matcher = r.matcher ? { ...r.matcher } : fr.matcher
      // Prefill comma input for list.contains_any/all for proper display
      if (fr.matcher?.type === 'list.contains_any' || fr.matcher?.type === 'list.contains_all') {
        const vals = Array.isArray((fr.matcher as any).values) ? (fr.matcher as any).values : []
        fr.valuesComma = vals.join(', ')
      }
      if (typeof r?.target?.occurrence === 'number') fr.target.occurrence = r.target.occurrence
      group.fieldRules.push(fr)
    }
    categoryRules.value = Object.values(groupedByCategory).flat()
    markSaved()
  } catch (e: any) {
    console.error('Failed to load case for edit', e)
    loadedCase.value = null
    loadError.value = getErrorMessage(e, e?.message)
  } finally {
    caseLoading.value = false
  }
}

// The host owns the footer — a modal renders Cancel/Save/Save-and-Run, the
// right-hand pane renders its own — so the actions and their pending state are
// exposed rather than duplicated in both.
defineExpose({ canSave, isDirty, canLeave, requestClose, save, runNow, promote, isSaving, isRunning, isPromoting, isDraft, canPromote, initialLoading, isEditing })
</script>
