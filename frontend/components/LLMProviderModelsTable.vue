<template>
    <!-- The models a provider is saved with. Rows typed in by hand come first
         and are editable; the rest are the catalog's, or already saved. -->
    <div data-testid="provider-models">
        <div class="flex items-center gap-2 mb-2">
            <h3 class="text-sm font-medium text-ink">{{ $t('onboarding.llm.models') }}</h3>
            <span class="nums text-xs text-ink-muted" data-testid="provider-models-count">{{ $t('settings.llms.form.selectedCount', { count: selectedCount }) }}</span>
            <UButton
                v-if="canAdd"
                type="button"
                size="xs"
                variant="link"
                color="blue"
                :padded="false"
                icon="i-heroicons-plus"
                class="ms-auto"
                data-testid="provider-add-model"
                @click="add"
            >{{ $t('settings.llms.addModel') }}</UButton>
        </div>

        <slot />

        <div v-if="rows.length" class="rounded-lg border border-line bg-surface divide-y divide-line-subtle">
            <div :class="GRID" class="hidden sm:grid px-3 py-1.5 text-2xs font-medium text-ink-muted">
                <span />
                <span>{{ $t('settings.llms.colModel') }}</span>
                <UTooltip :text="$t('settings.llms.decision.kindTooltip')" :ui="{ width: 'max-w-xs', base: 'h-auto whitespace-normal' }">{{ $t('settings.llms.form.colKind') }}</UTooltip>
                <UTooltip :text="$t('settings.llms.contextTooltip')" :ui="{ width: 'max-w-xs', base: 'h-auto whitespace-normal' }">{{ $t('settings.llms.colContext') }}</UTooltip>
                <UTooltip :text="$t('settings.llms.visionTooltip')" :ui="{ width: 'max-w-xs', base: 'h-auto whitespace-normal' }">{{ $t('settings.llms.colVision') }}</UTooltip>
                <span />
            </div>

            <div
                v-for="row in rows"
                :key="row.key"
                :class="GRID"
                class="px-3 py-2"
                data-testid="provider-model-row"
                :data-model-id="row.model_id"
            >
                <UCheckbox v-model="row.is_enabled" :aria-label="$t('settings.llms.form.useModel', { model: row.name || row.model_id })" data-testid="model-enabled" />

                <div v-if="row.draft" class="min-w-0 space-y-1.5">
                    <input
                        :ref="(el) => trackInput(row.key, el)"
                        v-model="row.model_id"
                        type="text"
                        dir="ltr"
                        spellcheck="false"
                        :placeholder="$t('onboarding.llm.modelIdPlaceholder')"
                        :aria-label="$t('onboarding.llm.modelIdPlaceholder')"
                        class="bow-native-control w-full"
                        data-testid="model-id"
                    />
                    <input
                        v-model="row.name"
                        type="text"
                        maxlength="120"
                        :title="$t('settings.llms.displayNameHint')"
                        :placeholder="$t('settings.llms.form.displayNameOptional')"
                        :aria-label="$t('settings.llms.displayNameLabel')"
                        class="bow-native-control w-full"
                        data-testid="model-name"
                    />
                </div>
                <div v-else class="min-w-0">
                    <div class="text-sm text-ink truncate" :title="row.name">{{ row.name }}</div>
                    <div v-if="row.name !== row.model_id" class="text-xs text-ink-muted truncate" dir="ltr" :title="row.model_id">{{ row.model_id }}</div>
                </div>

                <!-- Under the name on a phone, in columns from there up. -->
                <div class="col-start-2 col-span-2 flex flex-wrap items-center gap-2 sm:contents">
                    <div v-if="row.draft" class="space-y-1.5 sm:self-start">
                        <select
                            v-if="form.kinds.length > 1"
                            v-model="row.kind"
                            class="bow-native-control w-full !ps-2 !pe-1"
                            :aria-label="$t('settings.llms.form.colKind')"
                            data-testid="model-kind"
                        >
                            <option v-for="kind in form.kinds" :key="kind" :value="kind">{{ kindLabels[kind] }}</option>
                        </select>
                        <UBadge v-else size="xs" variant="subtle" :color="KIND_COLORS[row.kind]" class="sm:mt-1.5" data-testid="model-kind">{{ kindLabels[row.kind] }}</UBadge>
                        <UTooltip v-if="row.kind === 'decision' && formats.length > 1" :text="$t('settings.llms.decision.formatTooltip')" class="w-full" :ui="{ width: 'max-w-xs', base: 'h-auto whitespace-normal' }">
                            <select v-model="row.decisionFormat" class="bow-native-control w-full !ps-2 !pe-1" :aria-label="$t('settings.llms.decision.formatLabel')" data-testid="model-decision-format">
                                <option v-for="format in formats" :key="format" :value="format">{{ formatLabels[format] }}</option>
                            </select>
                        </UTooltip>
                    </div>
                    <div v-else>
                        <UBadge size="xs" variant="subtle" :color="row.image ? 'pink' : KIND_COLORS[row.kind]" data-testid="model-kind">{{ row.image ? $t('settings.llms.form.kindImage') : kindLabels[row.kind] }}</UBadge>
                    </div>

                    <template v-if="answersText(row)">
                        <input
                            :value="row.context_window_tokens ?? ''"
                            type="number"
                            min="1"
                            step="1"
                            :placeholder="$t('settings.llms.colContext')"
                            :aria-label="$t('settings.llms.colContext')"
                            class="bow-native-control nums w-28 sm:w-full !px-2"
                            :class="row.draft ? 'sm:self-start' : ''"
                            data-testid="model-context"
                            @change="form.setContextWindow(row, ($event.target as HTMLInputElement).value)"
                        />
                        <UToggle
                            size="sm"
                            :model-value="row.supports_vision"
                            :aria-label="$t('settings.llms.colVision')"
                            :class="row.draft ? 'sm:self-start sm:mt-1.5' : ''"
                            data-testid="model-vision"
                            @update:model-value="(value: boolean) => form.setVision(row, value)"
                        />
                        <span class="text-xs text-ink-muted sm:hidden">{{ $t('settings.llms.colVision') }}</span>
                    </template>
                    <template v-else>
                        <span class="hidden sm:block text-ink-muted">–</span>
                        <span class="hidden sm:block text-ink-muted">–</span>
                    </template>
                </div>

                <button
                    v-if="row.draft"
                    type="button"
                    class="col-start-3 row-start-1 text-ink-muted hover:text-red-600 sm:col-start-auto sm:row-start-auto sm:self-start sm:mt-2"
                    :aria-label="$t('settings.llms.form.removeModel')"
                    data-testid="model-remove"
                    @click="form.removeModel(row)"
                >
                    <Icon name="heroicons:trash" class="w-4 h-4 block" />
                </button>
                <span v-else class="hidden sm:block" />
            </div>
        </div>
        <p v-else-if="!isLiteLLM(form.type)" class="rounded-lg border border-dashed border-line px-3 py-6 text-center text-sm text-ink-muted" data-testid="provider-models-empty">
            {{ canAdd ? $t('settings.llms.form.noModels') : $t('settings.llms.emptyTitle') }}
        </p>
    </div>
</template>

<script setup lang="ts">
import { computed, nextTick } from 'vue'
import type { LlmProviderForm } from '~/composables/useLlmProviderForm'
import type { ModelRow } from '~/utils/llmProviderForm'
import { decisionFormatChoices, isLiteLLM, type DecisionFormat, type LlmModelKind } from '~/utils/llmProviderTypes'

const props = withDefaults(defineProps<{
    form: LlmProviderForm
    // Adding models is an org LLM admin's call; a provider manager turns the
    // existing ones on or off.
    canAdd?: boolean
}>(), { canAdd: true })
const form = props.form
const { t } = useI18n()

const GRID = 'grid grid-cols-[1rem_minmax(0,1fr)_1rem] sm:grid-cols-[1rem_minmax(0,1fr)_8rem_6.5rem_2.5rem_1rem] items-center gap-x-3 gap-y-2'
const KIND_COLORS: Record<LlmModelKind, string> = { chat: 'gray', decision: 'purple', transcription: 'teal' }

const kindLabels = computed<Record<LlmModelKind, string>>(() => ({
    chat: t('settings.llms.decision.kindChat'),
    decision: t('settings.llms.decision.kindDecision'),
    transcription: t('settings.llms.transcription.badge'),
}))
const formatLabels = computed<Record<DecisionFormat, string>>(() => ({
    openai: t('settings.llms.decision.formatOpenai'),
    systemone: t('settings.llms.decision.formatSystemone'),
    foundry_decision_1: t('settings.llms.decision.formatFoundryDecision1'),
}))
const formats = computed(() => decisionFormatChoices(form.type))

const rows = computed(() => [...form.models.filter(m => m.draft), ...form.models.filter(m => !m.draft)])
const selectedCount = computed(() => {
    const ticked = form.models.filter(m => m.is_enabled && m.model_id.trim()).length
    return form.isNew && isLiteLLM(form.type) ? form.proxyModelCount : ticked
})
// A context window and image input mean nothing for speech or image models.
const answersText = (row: ModelRow) => row.kind !== 'transcription' && !row.image

const inputs = new Map<string, HTMLInputElement>()
function trackInput(key: string, el: unknown) {
    if (el) inputs.set(key, el as HTMLInputElement)
    else inputs.delete(key)
}
async function add() {
    form.addModel()
    await nextTick()
    inputs.get(form.models[form.models.length - 1]!.key)?.focus()
}
</script>
