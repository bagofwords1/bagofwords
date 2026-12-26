<template>
    <!-- Custom decisions: yes/no checks the decision model answers before a
         turn or a step, and what a yes does (tell the agent, block, record).
         On the organization default these apply to every conversation; on a
         harness, its own come first and the organization's follow, changeable
         unless locked. -->
    <SettingsSection
        :title="$t('harnesses.decisions.title')"
        :description="$t(isOrg ? 'harnesses.decisions.descriptionOrg' : 'harnesses.decisions.descriptionHarness')"
        data-testid="harness-decisions"
    >
        <template v-if="canEdit" #actions>
            <UButton size="sm" icon="i-heroicons-plus" :disabled="own.length >= limit" data-testid="harness-decision-add" @click="openForm()">
                {{ $t('harnesses.decisions.add') }}
            </UButton>
        </template>

        <SettingsLoading v-if="loading" />
        <div v-else class="bow-table-card divide-y divide-line-subtle">
            <p v-if="!own.length && !inherited.length" class="px-4 py-6 text-sm text-ink-muted text-center" data-testid="harness-decisions-empty">
                {{ $t('harnesses.decisions.empty') }}
            </p>

            <template v-for="section in sections" :key="section.key">
                <div v-if="!isOrg" class="px-4 py-2 bg-surface-subtle text-2xs font-medium uppercase tracking-wide text-ink-muted">
                    {{ $t(`harnesses.decisions.${section.key}`) }}
                </div>
                <p v-if="!section.rows.length" class="px-4 py-3 text-sm text-ink-muted">{{ $t('harnesses.decisions.noneOwn') }}</p>
                <div
                    v-for="d in section.rows"
                    :key="d.id"
                    class="flex items-center gap-4 px-4 py-3"
                    :class="{ 'bg-surface-subtle/40': section.key === 'fromOrganization' }"
                    :data-testid="`harness-decision-${d.id}`"
                >
                    <div class="flex-1 min-w-0">
                        <div class="flex items-center gap-2 text-sm font-medium text-ink">
                            <span class="truncate" :title="d.question">{{ d.question }}</span>
                            <UTooltip v-if="d.is_locked" :text="$t('harnesses.decisions.lockedHint')">
                                <UBadge color="gray" variant="subtle" size="xs" class="shrink-0">
                                    <UIcon name="i-heroicons-lock-closed" class="w-3 h-3 me-1" />{{ $t('harnesses.decisions.locked') }}
                                </UBadge>
                            </UTooltip>
                        </div>
                        <div class="mt-0.5 text-xs text-ink-muted truncate">{{ rowDetail(d) }}</div>
                    </div>
                    <UBadge :color="actionColor(shown(d))" variant="subtle" size="xs" class="shrink-0" :data-testid="`harness-decision-action-${d.id}`">
                        {{ $t(`harnesses.decisions.actions.${shown(d)}`) }}<template v-if="d.target_name && shown(d) === d.action">: {{ d.target_name }}</template>
                    </UBadge>
                    <div class="shrink-0 w-28 flex justify-end">
                        <!-- The organization's, seen from a harness: change what it does here, unless locked. -->
                        <template v-if="section.key === 'fromOrganization'">
                            <USelectMenu
                                v-if="canEdit && !d.is_locked"
                                :model-value="shown(d)"
                                :options="overrideOptions"
                                value-attribute="value"
                                option-attribute="label"
                                size="xs"
                                class="w-28"
                                :aria-label="$t('harnesses.decisions.changeHere')"
                                :data-testid="`harness-decision-override-${d.id}`"
                                @update:model-value="(v: string) => setOverride(d, v)"
                            />
                            <span v-else class="text-xs text-ink-muted">{{ $t('harnesses.decisions.fixed') }}</span>
                        </template>
                        <UButton v-else-if="canEdit" size="xs" color="gray" variant="ghost" :data-testid="`harness-decision-edit-${d.id}`" @click="openForm(d)">
                            {{ $t('common.edit') }}
                        </UButton>
                    </div>
                </div>
            </template>
        </div>

        <UModal v-model="showForm" :ui="{ width: 'sm:max-w-xl' }">
            <form class="flex flex-col max-h-[88vh]" data-testid="harness-decision-form" @submit.prevent="save">
                <div class="shrink-0 px-5 pt-5 pb-3 flex items-start justify-between gap-4">
                    <h3 class="text-base font-semibold text-ink">{{ $t(editing ? 'harnesses.decisions.editTitle' : 'harnesses.decisions.add') }}</h3>
                    <UButton color="gray" variant="ghost" size="xs" icon="i-heroicons-x-mark" :aria-label="$t('common.close')" @click="showForm = false" />
                </div>
                <div class="flex-1 min-h-0 overflow-y-auto px-5 pb-4 space-y-4">
                    <!-- Fills the form; nothing is saved until "Add". -->
                    <div v-if="!editing" class="rounded-md border border-line-subtle bg-surface-subtle/50 px-3 py-2 space-y-2" data-testid="harness-decision-templates">
                        <div class="text-xs font-medium text-ink">{{ $t('harnesses.templates.title') }}</div>
                        <div v-for="key in DECISION_TEMPLATES" :key="key" class="flex items-start justify-between gap-3">
                            <div class="min-w-0">
                                <div class="text-xs text-ink">{{ $t(`harnesses.templates.${key}.name`) }}</div>
                                <p class="text-2xs text-ink-muted mt-0.5">{{ $t(`harnesses.templates.${key}.description`) }}</p>
                            </div>
                            <UButton size="xs" color="gray" class="shrink-0" :data-testid="`harness-decision-template-${key}`" @click="fillFrom(key)">
                                {{ $t('harnesses.templates.use') }}
                            </UButton>
                        </div>
                    </div>
                    <div>
                        <label for="decision-question" class="block text-xs font-medium text-ink mb-1">{{ $t('harnesses.decisions.form.question') }}</label>
                        <UInput id="decision-question" v-model="form.question" maxlength="300" :placeholder="$t('harnesses.decisions.form.questionPlaceholder')" data-testid="harness-decision-question" />
                        <p class="mt-1 text-xs text-ink-muted">{{ $t('harnesses.decisions.form.questionHint') }}</p>
                    </div>
                    <div>
                        <label for="decision-yes-when" class="block text-xs font-medium text-ink mb-1">
                            {{ $t('harnesses.decisions.form.yesWhen') }} <span class="font-normal text-ink-muted">{{ $t('harnesses.decisions.form.optional') }}</span>
                        </label>
                        <UTextarea id="decision-yes-when" v-model="form.yes_when" :rows="2" maxlength="1000" :placeholder="$t('harnesses.decisions.form.yesWhenPlaceholder')" data-testid="harness-decision-yes-when" />
                    </div>
                    <div class="grid grid-cols-1 sm:grid-cols-2 gap-4">
                        <div>
                            <span class="block text-xs font-medium text-ink mb-1">{{ $t('harnesses.decisions.form.when') }}</span>
                            <div class="flex rounded-md border border-line overflow-hidden" role="radiogroup" :aria-label="$t('harnesses.decisions.form.when')">
                                <button
                                    v-for="w in whens" :key="w" type="button" role="radio" :aria-checked="form.when === w"
                                    class="flex-1 px-3 py-1.5 text-xs border-s border-line first:border-s-0"
                                    :class="form.when === w ? 'bg-primary-50 text-primary-700 font-medium dark:bg-primary-950 dark:text-primary-300' : 'text-ink-muted hover:bg-surface-subtle'"
                                    :data-testid="`harness-decision-when-${w}`"
                                    @click="form.when = w"
                                >{{ $t(`harnesses.decisions.when.${w}`) }}</button>
                            </div>
                        </div>
                        <div>
                            <span class="block text-xs font-medium text-ink mb-1">{{ $t('harnesses.decisions.form.sensitivity') }}</span>
                            <USelectMenu
                                v-model="form.sensitivity" :options="sensitivityOptions" value-attribute="value" option-attribute="label"
                                size="sm" :aria-label="$t('harnesses.decisions.form.sensitivity')" data-testid="harness-decision-sensitivity"
                            />
                        </div>
                    </div>
                    <div>
                        <span class="block text-xs font-medium text-ink mb-1">{{ $t('harnesses.decisions.form.reads') }}</span>
                        <div class="rounded-md border border-line-subtle bg-surface-subtle/50 px-3 py-2 space-y-2">
                            <UCheckbox :model-value="true" disabled :label="$t('harnesses.decisions.reads.prompt')" :help="$t('harnesses.decisions.reads.promptHint')" />
                            <UCheckbox v-model="form.reads_result" :disabled="form.when !== 'step'" :label="$t('harnesses.decisions.reads.result')" :help="$t('harnesses.decisions.reads.resultHint')" data-testid="harness-decision-reads-result" />
                            <UCheckbox v-model="form.reads_instructions" :label="$t('harnesses.decisions.reads.instructions')" :help="$t('harnesses.decisions.reads.instructionsHint')" data-testid="harness-decision-reads-instructions" />
                        </div>
                    </div>
                    <div class="grid grid-cols-1 sm:grid-cols-2 gap-4">
                        <div>
                            <span class="block text-xs font-medium text-ink mb-1">{{ $t('harnesses.decisions.form.onYes') }}</span>
                            <USelectMenu
                                :model-value="form.action" :options="actionOptions" value-attribute="value" option-attribute="label"
                                size="sm" :aria-label="$t('harnesses.decisions.form.onYes')" data-testid="harness-decision-action"
                                @update:model-value="pickAction"
                            />
                        </div>
                        <div v-if="form.action === 'use_model'">
                            <span class="block text-xs font-medium text-ink mb-1">{{ $t('harnesses.decisions.form.model') }}</span>
                            <USelectMenu
                                v-model="form.target_id" :options="chatModels.map(m => ({ value: m.id, label: m.name }))"
                                value-attribute="value" option-attribute="label" size="sm"
                                :placeholder="$t('harnesses.decisions.form.choose')"
                                :aria-label="$t('harnesses.decisions.form.model')" data-testid="harness-decision-target"
                            />
                        </div>
                        <div v-else-if="form.action === 'add_agent'">
                            <span class="block text-xs font-medium text-ink mb-1">{{ $t('harnesses.decisions.form.agent') }}</span>
                            <USelectMenu
                                v-model="form.target_id" :options="agents.map(m => ({ value: m.id, label: m.name }))"
                                value-attribute="value" option-attribute="label" size="sm"
                                :placeholder="$t('harnesses.decisions.form.choose')"
                                :aria-label="$t('harnesses.decisions.form.agent')" data-testid="harness-decision-target"
                            />
                        </div>
                    </div>
                    <p class="!mt-1 text-xs text-ink-muted">{{ $t(`harnesses.decisions.actionHints.${form.action}`) }}</p>
                    <div v-if="form.action === 'clean_context'">
                        <span class="block text-xs font-medium text-ink mb-1">{{ $t('harnesses.decisions.form.clean') }}</span>
                        <div class="rounded-md border border-line-subtle bg-surface-subtle/50 px-3 py-2 grid grid-cols-1 sm:grid-cols-2 gap-2" data-testid="harness-decision-kinds">
                            <UCheckbox v-for="k in kinds" :key="k" v-model="form.clean_kinds" :value="k" :label="$t(`harnesses.decisions.kinds.${k}`)" :data-testid="`harness-decision-kind-${k}`" />
                        </div>
                    </div>
                    <div v-if="form.action === 'tell' || form.action === 'block'">
                        <label for="decision-note" class="block text-xs font-medium text-ink mb-1">
                            {{ $t(form.action === 'block' ? 'harnesses.decisions.form.blockMessage' : 'harnesses.decisions.form.note') }}
                            <span class="font-normal text-ink-muted">{{ $t('harnesses.decisions.form.optional') }}</span>
                        </label>
                        <UTextarea
                            id="decision-note" v-model="form.note" :rows="2" maxlength="500"
                            :placeholder="$t(form.action === 'block' ? 'harnesses.decisions.form.blockMessagePlaceholder' : 'harnesses.decisions.form.notePlaceholder')"
                            data-testid="harness-decision-note"
                        />
                    </div>
                    <div class="grid grid-cols-1 sm:grid-cols-2 gap-4 items-start">
                        <div>
                            <span class="block text-xs font-medium text-ink mb-1">{{ $t('harnesses.decisions.form.answeredBy') }}</span>
                            <USelect
                                v-model="form.answered_by" :options="answererOptions" value-attribute="value" option-attribute="label"
                                size="sm" :aria-label="$t('harnesses.decisions.form.answeredBy')" data-testid="harness-decision-answered-by"
                            />
                            <p v-if="answeredByChat" class="mt-1 text-xs text-ink-muted">{{ $t('harnesses.decisions.form.answeredByChatHint') }}</p>
                        </div>
                        <UCheckbox
                            v-model="form.show_in_conversation" class="sm:mt-6"
                            :label="$t('harnesses.decisions.form.show')" :help="$t('harnesses.decisions.form.showHint')"
                            data-testid="harness-decision-show"
                        />
                    </div>
                    <UCheckbox v-if="isOrg" v-model="form.is_locked" :label="$t('harnesses.decisions.form.lock')" :help="$t('harnesses.decisions.form.lockHint')" data-testid="harness-decision-lock" />
                </div>
                <div class="shrink-0 flex items-center justify-between gap-3 px-5 py-3 border-t border-line-subtle">
                    <UButton v-if="editing" color="red" variant="ghost" size="sm" :loading="saving === 'delete'" :disabled="!!saving" data-testid="harness-decision-delete" @click="remove">
                        {{ $t('common.delete') }}
                    </UButton>
                    <span v-else />
                    <div class="flex items-center gap-2">
                        <UButton color="gray" variant="ghost" size="sm" :disabled="!!saving" @click="showForm = false">{{ $t('common.cancel') }}</UButton>
                        <UButton type="submit" size="sm" :loading="saving === 'save'" :disabled="!!saving || form.question.trim().length < 3 || (needsTarget && !form.target_id) || (form.action === 'clean_context' && !form.clean_kinds.length)" data-testid="harness-decision-save">
                            {{ $t(editing ? 'common.save' : 'harnesses.decisions.add') }}
                        </UButton>
                    </div>
                </div>
            </form>
        </UModal>
    </SettingsSection>
</template>

<script setup lang="ts">
import { DECISION_TEMPLATES, decisionFromTemplate, type DecisionTemplateKey } from '~/utils/harnessTemplates'

type Action = 'tell' | 'block' | 'record' | 'use_model' | 'add_agent' | 'start_fresh' | 'clean_context'
type Kind = 'tables' | 'files' | 'searches' | 'instructions'
type Shown = Action | 'off'
interface Decision {
    id: string
    source: 'organization' | 'harness'
    question: string
    yes_when: string | null
    when: 'turn' | 'step'
    sensitivity: 'low' | 'medium' | 'high'
    action: Action
    note: string | null
    reads_result: boolean
    reads_instructions: boolean
    is_locked: boolean
    override: Shown | null
    effective_action: Shown | null
    target_id: string | null
    target_name: string | null
    answered_by: string | null
    show_in_conversation: boolean
    clean_kinds: Kind[] | null
}

// 'default' is the organization's own decisions; anything else is a harness.
const props = defineProps<{ harnessId: string }>()

const { t } = useI18n()
const toast = useToast()
const { getErrorMessage } = useErrorMessage()

const isOrg = computed(() => props.harnessId === 'default')
const loading = ref(true)
const own = ref<Decision[]>([])
const inherited = ref<Decision[]>([])
const canEdit = ref(false)
const limit = ref(20)

const whens = ['turn', 'step'] as const
const actions: Action[] = ['tell', 'block', 'record', 'use_model', 'add_agent', 'start_fresh', 'clean_context']
const kinds: Kind[] = ['tables', 'files', 'searches', 'instructions']
// A block is only its message and a record is for the trace: neither shows
// in the conversation unless someone asks for it. A cleaning has its own row.
const showsByDefault = (a: Action) => a !== 'block' && a !== 'record' && a !== 'clean_context'

const { decisionModels, chatModels, agents, load: loadModels } = useHarnessModels()
onMounted(loadModels)

// A harness shows its own first, then the organization's. The organization
// default has one unlabelled list.
const sections = computed(() => {
    if (isOrg.value) return own.value.length ? [{ key: 'own', rows: own.value }] : []
    const out = [{ key: 'thisHarness', rows: own.value }]
    if (inherited.value.length) out.push({ key: 'fromOrganization', rows: inherited.value })
    return own.value.length || inherited.value.length ? out : []
})

const shown = (d: Decision): Shown => (d.source === 'organization' && !isOrg.value ? (d.effective_action || d.action) : d.action)
const actionColor = (a: Shown) =>
    ({ block: 'red', tell: 'blue', record: 'amber', off: 'gray', use_model: 'violet', add_agent: 'violet', start_fresh: 'violet', clean_context: 'violet' } as const)[a]

function rowDetail(d: Decision): string {
    const reads = [t('harnesses.decisions.reads.prompt')]
    if (d.reads_result) reads.push(t('harnesses.decisions.reads.result'))
    if (d.reads_instructions) reads.push(t('harnesses.decisions.reads.instructions'))
    const parts = [t(`harnesses.decisions.when.${d.when}`), t('harnesses.decisions.readsList', { list: reads.join(', ') })]
    if (shown(d) === 'clean_context') {
        parts.push(t('harnesses.decisions.cleansList', {
            list: (d.clean_kinds || kinds).map(k => t(`harnesses.decisions.kinds.${k}`)).join(', '),
        }))
    }
    if (d.yes_when) parts.push(d.yes_when)
    return parts.join(' · ')
}

const overrideOptions = computed(() =>
    (['block', 'tell', 'record', 'off'] as Shown[]).map(value => ({ value, label: t(`harnesses.decisions.actions.${value}`) })))
const actionOptions = computed(() => actions.map(value => ({ value, label: t(`harnesses.decisions.actionChoices.${value}`) })))
// "" = whatever answers this harness's decisions (its decision model, else the conversation's model).
const answererOptions = computed(() => [
    { value: '', label: t('harnesses.decisions.form.answeredByDefault') },
    ...decisionModels.value.map(m => ({ value: m.id, label: m.name })),
    ...chatModels.value.map(m => ({ value: m.id, label: m.name })),
])
const answeredByChat = computed(() => chatModels.value.some(m => m.id === form.answered_by))
const needsTarget = computed(() => form.action === 'use_model' || form.action === 'add_agent')
const sensitivityOptions = computed(() =>
    (['low', 'medium', 'high'] as const).map(value => ({ value, label: t(`harnesses.decisions.sensitivity.${value}`) })))

async function load() {
    loading.value = true
    try {
        const { data, error } = await useMyFetch(`/harnesses/${props.harnessId}/decisions`, { method: 'GET' })
        if (error.value) throw error.value
        const body = (data.value || {}) as any
        own.value = body.own || []
        inherited.value = body.inherited || []
        canEdit.value = !!body.can_edit
        limit.value = body.limit || 20
    } catch (e) {
        toast.add({ title: t('harnesses.decisions.loadFailed'), description: getErrorMessage(e), color: 'red' })
    } finally {
        loading.value = false
    }
}

// ── the form ────────────────────────────────────────────────────────────────
const blank = () => ({
    question: '', yes_when: '', when: 'turn' as 'turn' | 'step', sensitivity: 'medium' as 'low' | 'medium' | 'high',
    action: 'tell' as Action, note: '', reads_result: false, reads_instructions: true, is_locked: false,
    target_id: '', answered_by: '', show_in_conversation: true, clean_kinds: [...kinds] as Kind[],
})
const form = reactive(blank())
const editing = ref<Decision | null>(null)
const showForm = ref(false)
const saving = ref<'' | 'save' | 'delete'>('')

function openForm(d?: Decision) {
    editing.value = d || null
    Object.assign(form, blank(), d ? {
        question: d.question, yes_when: d.yes_when || '', when: d.when, sensitivity: d.sensitivity, action: d.action,
        note: d.note || '', reads_result: d.reads_result, reads_instructions: d.reads_instructions, is_locked: d.is_locked,
        target_id: d.target_id || '', answered_by: d.answered_by || '', show_in_conversation: d.show_in_conversation,
        clean_kinds: [...(d.clean_kinds || kinds)],
    } : {})
    showForm.value = true
}

function fillFrom(key: DecisionTemplateKey) {
    Object.assign(form, blank(), decisionFromTemplate(key, t))
}

// A safety rule should not move when someone edits an instruction, so a new
// blocking decision starts without reading them. Editing keeps what was set.
function pickAction(a: Action) {
    if (a === form.action) return
    if (!editing.value && a === 'block') form.reads_instructions = false
    // What shows follows the action until someone sets it; the target
    // belongs to the action it was picked for.
    form.show_in_conversation = showsByDefault(a)
    form.target_id = ''
    // Results come in during a turn: checked once at its start, a rule would
    // only ever reach the earlier messages'.
    if (!editing.value && a === 'clean_context') form.when = 'step'
    form.action = a
}

// There is no result to read before a turn.
watch(() => form.when, (w) => { if (w !== 'step') form.reads_result = false })

async function save() {
    saving.value = 'save'
    try {
        const body = {
            ...form, question: form.question.trim(),
            note: form.action === 'tell' || form.action === 'block' ? form.note : '',
            target_id: needsTarget.value ? form.target_id : null,
            answered_by: form.answered_by || null,
            clean_kinds: form.action === 'clean_context' && form.clean_kinds.length < kinds.length ? form.clean_kinds : null,
        }
        const { error } = editing.value
            ? await useMyFetch(`/harnesses/decisions/${editing.value.id}`, { method: 'PUT', body })
            : await useMyFetch(`/harnesses/${props.harnessId}/decisions`, { method: 'POST', body })
        if (error.value) throw error.value
        showForm.value = false
        await load()
    } catch (e) {
        toast.add({ title: t('harnesses.decisions.saveFailed'), description: getErrorMessage(e), color: 'red' })
    } finally {
        saving.value = ''
    }
}

async function remove() {
    if (!editing.value) return
    saving.value = 'delete'
    try {
        const { error } = await useMyFetch(`/harnesses/decisions/${editing.value.id}`, { method: 'DELETE' })
        if (error.value) throw error.value
        showForm.value = false
        await load()
    } catch (e) {
        toast.add({ title: t('harnesses.decisions.saveFailed'), description: getErrorMessage(e), color: 'red' })
    } finally {
        saving.value = ''
    }
}

// What this harness does with one of the organization's decisions.
async function setOverride(d: Decision, action: string) {
    try {
        const { error } = await useMyFetch(`/harnesses/${props.harnessId}/decisions/${d.id}/override`, {
            method: 'PUT', body: { action: action === d.action ? null : action },
        })
        if (error.value) throw error.value
        await load()
    } catch (e) {
        toast.add({ title: t('harnesses.decisions.saveFailed'), description: getErrorMessage(e), color: 'red' })
    }
}

watch(() => props.harnessId, load, { immediate: true })
</script>
