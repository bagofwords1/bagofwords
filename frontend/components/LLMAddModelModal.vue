<template>
    <UModal v-model="open" :ui="{ width: 'sm:max-w-md' }">
        <div class="p-5" data-testid="add-model-modal">
            <button @click="open = false" class="absolute top-2 end-2 text-gray-500 dark:text-gray-400 hover:text-gray-700 dark:hover:text-gray-300">
                <Icon name="heroicons:x-mark" class="w-5 h-5" />
            </button>

            <!-- Header (mirrors the model card) -->
            <div class="flex items-center gap-3">
                <div class="flex-shrink-0 h-9 w-9 flex items-center justify-center">
                    <LLMProviderIcon v-if="selectedProvider" :provider="selectedProvider.provider_type" :model="modelId" :icon="true" class="h-7 w-7" />
                    <UIcon v-else name="i-heroicons-cpu-chip" class="h-7 w-7 text-ink-muted" />
                </div>
                <div class="leading-tight min-w-0">
                    <div class="text-base font-semibold text-gray-900 dark:text-white">{{ $t('settings.llms.addModelTitle') }}</div>
                    <div class="text-xs text-gray-500 dark:text-gray-400 truncate">{{ selectedProvider?.name || '—' }}</div>
                </div>
            </div>

            <div class="mt-4 divide-y divide-gray-100 dark:divide-gray-800 border-y border-gray-100 dark:border-gray-800">
                <!-- Kind: chat model, or decision model (typed questions in,
                     probabilities out — used by the Auto router, never chat). -->
                <div class="flex items-center justify-between py-2.5">
                    <UTooltip :text="$t('settings.llms.decision.kindTooltip')">
                        <span class="text-sm text-gray-700 dark:text-gray-300 underline decoration-dotted decoration-gray-300 underline-offset-2">{{ $t('settings.llms.decision.kindLabel') }}</span>
                    </UTooltip>
                    <div class="inline-flex rounded-lg border border-gray-300 dark:border-gray-600 overflow-hidden text-sm" data-testid="add-model-kind">
                        <button
                            type="button"
                            class="px-3 py-1"
                            :class="kind === 'chat' ? 'bg-blue-600 text-white' : 'text-gray-700 dark:text-gray-300'"
                            data-testid="add-model-kind-chat"
                            @click="kind = 'chat'"
                        >{{ $t('settings.llms.decision.kindChat') }}</button>
                        <button
                            type="button"
                            class="px-3 py-1"
                            :class="kind === 'decision' ? 'bg-blue-600 text-white' : 'text-gray-700 dark:text-gray-300'"
                            data-testid="add-model-kind-decision"
                            @click="kind = 'decision'"
                        >{{ $t('settings.llms.decision.kindDecision') }}</button>
                        <button
                            type="button"
                            class="px-3 py-1"
                            :class="kind === 'transcription' ? 'bg-blue-600 text-white' : 'text-gray-700 dark:text-gray-300'"
                            data-testid="add-model-kind-transcription"
                            @click="kind = 'transcription'"
                        >{{ $t('settings.llms.transcription.badge') }}</button>
                    </div>
                </div>
                <!-- Transcription: what it is, and that only some providers have it. -->
                <div v-if="kind === 'transcription'" class="py-2.5 text-xs text-gray-600 dark:text-gray-300" data-testid="add-model-transcription-note">
                    {{ visibleProviders.length ? $t('settings.llms.transcription.addNote') : $t('settings.llms.transcription.noProvider') }}
                </div>
                <!-- Provider (select with provider icon) -->
                <div class="flex items-center justify-between py-2.5">
                    <span class="text-sm text-gray-700 dark:text-gray-300">{{ $t('settings.llms.providerLabel') }}</span>
                    <div class="relative">
                        <button
                            type="button"
                            data-testid="add-model-provider-select"
                            class="inline-flex items-center gap-2 border border-gray-300 dark:border-gray-600 dark:bg-gray-800 rounded-lg ps-2.5 pe-2 py-1.5 text-sm text-gray-800 dark:text-gray-200 hover:border-blue-400 focus:outline-none focus:border-blue-500 min-w-[10rem] justify-between"
                            @click="providerListOpen = !providerListOpen"
                        >
                            <span class="inline-flex items-center gap-2 min-w-0">
                                <LLMProviderIcon v-if="selectedProvider" :provider="selectedProvider.provider_type" :icon="true" class="h-4 w-4" />
                                <span class="truncate">{{ selectedProvider?.name || '—' }}</span>
                            </span>
                            <UIcon name="i-heroicons-chevron-down" class="w-4 h-4 text-ink-muted flex-shrink-0" />
                        </button>
                        <div
                            v-if="providerListOpen"
                            class="absolute end-0 z-20 mt-1 w-full min-w-[10rem] bg-white dark:bg-gray-800 border border-gray-200 dark:border-gray-700 rounded-lg shadow-lg py-1"
                            data-testid="add-model-provider-options"
                        >
                            <button
                                v-for="p in visibleProviders"
                                :key="p.id"
                                type="button"
                                class="w-full flex items-center gap-2 px-2.5 py-1.5 text-sm text-start text-gray-800 dark:text-gray-200 hover:bg-gray-50 dark:hover:bg-gray-700"
                                @click="selectProvider(p.id)"
                            >
                                <LLMProviderIcon :provider="p.provider_type" :icon="true" class="h-4 w-4" />
                                <span class="truncate">{{ p.name }}</span>
                                <UIcon v-if="p.id === selectedProviderId" name="i-heroicons-check" class="w-4 h-4 ms-auto text-blue-500 flex-shrink-0" />
                            </button>
                        </div>
                    </div>
                </div>
                <!-- Model ID -->
                <div class="flex items-center justify-between py-2.5 gap-4">
                    <span class="text-sm text-gray-700 dark:text-gray-300 flex-shrink-0">{{ $t('settings.llms.modelIdLabel') }}</span>
                    <input
                        v-model="modelId"
                        type="text"
                        :placeholder="$t('settings.llms.addModelCustomPlaceholder')"
                        data-testid="add-model-custom-input"
                        class="border border-gray-300 dark:border-gray-600 dark:bg-gray-800 rounded-lg px-2.5 py-1.5 w-56 text-sm text-end focus:outline-none focus:border-blue-500"
                    />
                </div>
                <!-- Known transcription models of the selected provider: one click fills the form. -->
                <div v-if="kind === 'transcription' && suggestions.length" class="flex items-center justify-end flex-wrap gap-1.5 py-2" data-testid="add-model-suggestions">
                    <button
                        v-for="s in suggestions"
                        :key="s.model_id"
                        type="button"
                        class="font-mono text-xs px-2 py-0.5 rounded-md border"
                        :class="modelId.trim() === s.model_id
                            ? 'border-blue-500 text-blue-700 bg-blue-50 dark:bg-blue-950 dark:text-blue-300'
                            : 'border-gray-300 dark:border-gray-600 text-gray-700 dark:text-gray-300 hover:border-blue-400'"
                        :data-testid="`add-model-suggestion-${s.model_id}`"
                        @click="applySuggestion(s)"
                    >{{ s.model_id }}</button>
                </div>
                <!-- Display name. Optional: blank keeps the old behavior of showing
                     the model_id as the name. Uses displayNameHint, not
                     displayNameTooltip: everything added through this dialog is a
                     custom model (is_custom: true) whatever provider is selected —
                     a fine-tuned OpenAI id belongs here too — so the "custom models
                     only" caveat would just confuse. -->
                <div class="flex items-center justify-between py-2.5 gap-4">
                    <UTooltip :text="$t('settings.llms.displayNameHint')">
                        <span class="text-sm text-gray-700 dark:text-gray-300 underline decoration-dotted decoration-gray-300 underline-offset-2">{{ $t('settings.llms.displayNameLabel') }}</span>
                    </UTooltip>
                    <input
                        v-model="displayName"
                        type="text"
                        maxlength="120"
                        :placeholder="modelId.trim() || $t('settings.llms.displayNamePlaceholder')"
                        data-testid="add-model-name-input"
                        class="border border-gray-300 dark:border-gray-600 dark:bg-gray-800 rounded-lg px-2.5 py-1.5 w-56 text-sm text-end focus:outline-none focus:border-blue-500"
                    />
                </div>
                <!-- Decision wire format (decision models only) -->
                <div v-if="kind === 'decision'" class="flex items-center justify-between py-2.5">
                    <UTooltip :text="$t('settings.llms.decision.formatTooltip')">
                        <span class="text-sm text-gray-700 dark:text-gray-300 underline decoration-dotted decoration-gray-300 underline-offset-2">{{ $t('settings.llms.decision.formatLabel') }}</span>
                    </UTooltip>
                    <select v-model="decisionFormat" class="bow-native-control w-56" data-testid="add-model-decision-format">
                        <option value="openai">{{ $t('settings.llms.decision.formatOpenai') }}</option>
                        <option value="systemone">{{ $t('settings.llms.decision.formatSystemone') }}</option>
                        <!-- Azure: Microsoft-Decision-1 on Foundry (System One on
                             /providers/microsoft/v1/systemone), for deployments
                             whose name doesn't say "decision-1". -->
                        <option v-if="selectedProvider?.provider_type === 'azure'" value="foundry_decision_1">{{ $t('settings.llms.decision.formatFoundryDecision1') }}</option>
                    </select>
                </div>
                <!-- Vision -->
                <div v-if="kind !== 'transcription'" class="flex items-center justify-between py-2.5">
                    <UTooltip :text="$t('settings.llms.visionTooltip')">
                        <span class="text-sm text-gray-700 dark:text-gray-300 underline decoration-dotted decoration-gray-300 underline-offset-2">{{ $t('settings.llms.colVision') }}</span>
                    </UTooltip>
                    <UToggle v-model="supportsVision" data-testid="add-model-vision-toggle" />
                </div>
                <!-- Image generation -->
                <div v-if="kind === 'chat'" class="flex items-center justify-between py-2.5">
                    <UTooltip :text="$t('settings.llms.imageGenTooltip')">
                        <span class="text-sm text-gray-700 dark:text-gray-300 underline decoration-dotted decoration-gray-300 underline-offset-2">{{ $t('settings.llms.colImageGen') }}</span>
                    </UTooltip>
                    <UToggle v-model="supportsImageGeneration" data-testid="add-model-imagegen-toggle" />
                </div>
                <!-- Context window -->
                <div v-if="kind !== 'transcription'" class="flex items-center justify-between py-2.5">
                    <UTooltip :text="$t('settings.llms.contextTooltip')">
                        <span class="text-sm text-gray-700 dark:text-gray-300 underline decoration-dotted decoration-gray-300 underline-offset-2">{{ $t('settings.llms.colContext') }}</span>
                    </UTooltip>
                    <input
                        v-model.number="contextWindowTokens"
                        type="number" min="1" step="1000"
                        :placeholder="$t('settings.llms.contextPlaceholder')"
                        data-testid="add-model-context-input"
                        class="border border-gray-300 dark:border-gray-600 dark:bg-gray-800 rounded px-2 py-1 w-36 text-sm text-end focus:outline-none focus:border-blue-500"
                    />
                </div>
                <!-- Temperature. Tri-state on purpose: empty = no temperature
                     parameter is ever sent (provider default). Never pre-fill.
                     Decision models have no temperature at all. -->
                <div v-if="kind === 'chat'" class="flex items-center justify-between py-2.5">
                    <UTooltip :text="$t('settings.llms.temperatureTooltip')">
                        <span class="text-sm text-gray-700 dark:text-gray-300 underline decoration-dotted decoration-gray-300 underline-offset-2">{{ $t('settings.llms.colTemperature') }}</span>
                    </UTooltip>
                    <input
                        v-model="temperature"
                        type="number" min="0" max="2" step="0.1"
                        :placeholder="$t('settings.llms.temperaturePlaceholder')"
                        data-testid="add-model-temperature-input"
                        class="border border-gray-300 dark:border-gray-600 dark:bg-gray-800 rounded px-2 py-1 w-36 text-sm text-end focus:outline-none focus:border-blue-500"
                    />
                </div>
                <!-- Transcription is billed per minute of audio. -->
                <div v-if="kind === 'transcription'" class="flex items-center justify-between py-2.5">
                    <UTooltip :text="$t('settings.llms.transcription.priceTooltip')">
                        <span class="text-sm text-gray-700 dark:text-gray-300 underline decoration-dotted decoration-gray-300 underline-offset-2">{{ $t('settings.llms.transcription.priceLabel') }}</span>
                    </UTooltip>
                    <input
                        v-model.number="pricePerMinute"
                        type="number" min="0" step="0.001"
                        placeholder="0.009"
                        data-testid="add-model-price-per-minute"
                        class="border border-gray-300 dark:border-gray-600 dark:bg-gray-800 rounded px-2 py-1 w-36 text-sm text-end focus:outline-none focus:border-blue-500"
                    />
                </div>
                <!-- Try it before saving: a short built-in recording is transcribed. -->
                <div v-if="kind === 'transcription'" class="py-2.5" data-testid="add-model-transcription-test">
                    <div class="flex items-center justify-between gap-3">
                        <span class="text-sm text-gray-700 dark:text-gray-300">{{ $t('settings.llms.transcription.testLabel') }}</span>
                        <UButton size="xs" color="gray" :disabled="!canSubmit || testing" :loading="testing" data-testid="add-model-test-button" @click="runTest">
                            {{ $t('settings.llms.transcription.testButton') }}
                        </UButton>
                    </div>
                    <p
                        v-if="testResult"
                        class="mt-1.5 text-xs"
                        :class="testResult.success ? 'text-green-700 dark:text-green-400' : 'text-red-600 dark:text-red-400'"
                        data-testid="add-model-test-result"
                    >
                        {{ testResult.success ? $t('settings.llms.transcription.testHeard', { text: testResult.transcript }) : testResult.message }}
                    </p>
                </div>
                <!-- Cost -->
                <div v-if="kind !== 'transcription'" class="flex items-center justify-between py-2.5">
                    <UTooltip :text="$t('settings.llms.costEditTooltip')">
                        <span class="text-sm text-gray-700 dark:text-gray-300 underline decoration-dotted decoration-gray-300 underline-offset-2">{{ $t('settings.llms.colCost') }}</span>
                    </UTooltip>
                    <div class="flex items-center gap-2">
                        <label class="flex items-center gap-1 text-2xs text-ink-muted uppercase tracking-wide">
                            {{ $t('settings.llms.costInput') }}
                            <input v-model.number="costIn" type="number" min="0" step="0.01"
                                data-testid="add-model-cost-input"
                                class="border border-gray-300 dark:border-gray-600 dark:bg-gray-800 rounded px-1.5 py-1 w-16 text-xs text-gray-700 dark:text-gray-200 text-end normal-case focus:outline-none focus:border-blue-500" />
                        </label>
                        <label v-if="kind === 'chat'" class="flex items-center gap-1 text-2xs text-ink-muted uppercase tracking-wide">
                            {{ $t('settings.llms.costOutput') }}
                            <input v-model.number="costOut" type="number" min="0" step="0.01"
                                data-testid="add-model-cost-output"
                                class="border border-gray-300 dark:border-gray-600 dark:bg-gray-800 rounded px-1.5 py-1 w-16 text-xs text-gray-700 dark:text-gray-200 text-end normal-case focus:outline-none focus:border-blue-500" />
                        </label>
                    </div>
                </div>
            </div>

            <!-- Footer -->
            <div class="mt-4 flex justify-end space-x-2">
                <UButton color="gray" variant="soft" size="sm" @click="open = false">{{ $t('settings.llms.cancel') }}</UButton>
                <UButton
                    size="sm"
                    class="!bg-blue-600 !text-white"
                    :disabled="!canSubmit || isSubmitting"
                    :loading="isSubmitting"
                    data-testid="add-model-submit"
                    @click="submit"
                >
                    {{ $t('settings.llms.addModelSubmit') }}
                </UButton>
            </div>
        </div>
    </UModal>
</template>

<script setup lang="ts">
import { OPENAI_COMPATIBLE_PROVIDER_TYPES } from '~/utils/llmProviderTypes'
// Add a model to an existing provider. Same minimal card layout as the model
// settings modal: provider (icon select), model id, vision/image-gen toggles,
// context window and cost. Creates via POST /llm/models.
type OrgProvider = { id: string; name: string; provider_type: string };

const props = defineProps<{
    modelValue: boolean;
    providers: OrgProvider[];
    // Installed models — used to catch duplicates client-side before the 409.
    models: any[];
    // Opened from the Auto-router modal's "Add a decision model" link.
    initialKind?: 'chat' | 'decision' | 'transcription';
}>();

const emit = defineEmits(['update:modelValue', 'added']);

const { t } = useI18n();
const toast = useToast();

const open = computed({
    get: () => props.modelValue,
    set: (value: boolean) => emit('update:modelValue', value),
});

const selectedProviderId = ref<string | null>(null);
const providerListOpen = ref(false);
const modelId = ref('');
// Optional display label. Blank falls back to the model_id at submit time,
// which is what custom models were always named before this field existed.
const displayName = ref('');
const supportsVision = ref(false);
const supportsImageGeneration = ref(false);
const contextWindowTokens = ref<number | null>(null);
// String draft so "" (provider default) stays distinct from 0 (explicit).
const temperature = ref<string>('');
const costIn = ref<number | null>(null);
const costOut = ref<number | null>(null);
const isSubmitting = ref(false);
const kind = ref<'chat' | 'decision' | 'transcription'>('chat');
// Transcription: price per minute of audio, known model ids, and a test call.
type Suggestion = { model_id: string; name: string; price_per_minute_usd: number | null };
const pricePerMinute = ref<number | null>(null);
const suggestionsByProvider = ref<Record<string, Suggestion[]>>({});
const testing = ref(false);
const testResult = ref<{ success: boolean; transcript?: string | null; message?: string } | null>(null);
// Providers with a speech-to-text API wired (see voice_transcription.py).
const TRANSCRIPTION_PROVIDER_TYPES = ['openai', 'azure'];
const decisionFormat = ref<'openai' | 'systemone' | 'foundry_decision_1'>('systemone');
const FOUNDRY_DECISION_PATH = '/providers/microsoft/v1/systemone';
// Providers with a decision API (Bedrock, Anthropic, Google and Vertex have none).
const DECISION_PROVIDER_TYPES = ['openai', 'azure', ...OPENAI_COMPATIBLE_PROVIDER_TYPES, 'typesafe'];
// Providers that serve decision models only — never offered for a chat model.
const DECISION_ONLY_PROVIDER_TYPES = ['typesafe'];
const visibleProviders = computed(() => {
    if (kind.value === 'decision') return props.providers.filter(p => DECISION_PROVIDER_TYPES.includes(p.provider_type));
    if (kind.value === 'transcription') return props.providers.filter(p => TRANSCRIPTION_PROVIDER_TYPES.includes(p.provider_type));
    return props.providers.filter(p => !DECISION_ONLY_PROVIDER_TYPES.includes(p.provider_type));
});
// Suggested ids the selected provider does not have yet.
const suggestions = computed<Suggestion[]>(() => {
    const provider = selectedProvider.value;
    if (!provider) return [];
    return (suggestionsByProvider.value[provider.provider_type] || []).filter(s =>
        !props.models.some((m: any) => m.provider?.id === provider.id && m.model_id === s.model_id));
});
const applySuggestion = (s: Suggestion) => {
    modelId.value = s.model_id;
    displayName.value = s.name;
    pricePerMinute.value = s.price_per_minute_usd;
};
const loadSuggestions = async () => {
    const res = await useMyFetch('/llm/voice', { method: 'GET' });
    if (res.status.value === 'success') suggestionsByProvider.value = (res.data.value as any)?.suggestions || {};
};
const requestError = (response: any): string => {
    const errAny = (response.error as any);
    const err = (errAny && (errAny.value || errAny)) || {};
    return String(err?.data?.detail || err?.data?.message || err?.message || 'Request failed');
};
const runTest = async () => {
    const provider = selectedProvider.value;
    if (!provider || !modelId.value.trim()) return;
    testing.value = true;
    testResult.value = null;
    try {
        const response = await useMyFetch('/llm/transcription/test', {
            method: 'POST',
            body: { provider_id: provider.id, model_id: modelId.value.trim() },
        });
        testResult.value = response.status.value === 'success'
            ? (response.data.value as any)
            : { success: false, message: requestError(response) };
    } finally {
        testing.value = false;
    }
};
// A result belongs to the id and provider it was run for.
watch([modelId, selectedProviderId, kind], () => { testResult.value = null; });

watch(kind, (k) => {
    if (selectedProvider.value && !visibleProviders.value.some(p => p.id === selectedProvider.value?.id)) {
        selectedProviderId.value = visibleProviders.value[0]?.id ?? null;
    }
    if (k === 'decision') {
        const t = selectedProvider.value?.provider_type;
        decisionFormat.value = t === 'openai' || t === 'azure' ? 'openai' : 'systemone';
    }
    if (k === 'transcription' && !Object.keys(suggestionsByProvider.value).length) loadSuggestions();
});

// The format a new decision model starts with follows its provider.
watch(selectedProviderId, () => {
    if (kind.value !== 'decision') return;
    const t = selectedProvider.value?.provider_type;
    decisionFormat.value = t === 'openai' || t === 'azure' ? 'openai' : 'systemone';
});

watch(open, (isOpen) => {
    if (isOpen) {
        kind.value = props.initialKind || 'chat';
        modelId.value = '';
        displayName.value = '';
        supportsVision.value = false;
        supportsImageGeneration.value = false;
        contextWindowTokens.value = null;
        temperature.value = '';
        costIn.value = null;
        costOut.value = null;
        pricePerMinute.value = null;
        testResult.value = null;
        providerListOpen.value = false;
        if (kind.value === 'transcription') loadSuggestions();
        if (!selectedProviderId.value || !visibleProviders.value.some(p => p.id === selectedProviderId.value)) {
            selectedProviderId.value = visibleProviders.value[0]?.id ?? null;
        }
    }
});

const selectProvider = (id: string) => {
    selectedProviderId.value = id;
    providerListOpen.value = false;
};

const selectedProvider = computed(() => props.providers.find(p => p.id === selectedProviderId.value) || null);

const canSubmit = computed(() => !!selectedProvider.value && modelId.value.trim() !== '');

const submit = async () => {
    const provider = selectedProvider.value;
    if (!provider) return;
    const id = modelId.value.trim();

    const dup = props.models.some((m: any) => m.provider?.id === provider.id && m.model_id === id);
    if (dup) {
        toast.add({ title: 'Error', description: `Model '${id}' already exists on this provider`, color: 'red' });
        return;
    }

    const norm = (v: any) => (v == null || v === '' ? null : Number(v));
    const temp = norm(temperature.value);
    if (temp != null && (!Number.isFinite(temp) || temp < 0 || temp > 2)) {
        toast.add({ title: 'Error', description: 'Temperature must be between 0 and 2', color: 'red' });
        return;
    }
    const perMinute = norm(pricePerMinute.value);
    if (kind.value === 'transcription' && perMinute != null && (!Number.isFinite(perMinute) || perMinute < 0)) {
        toast.add({ title: 'Error', description: t('settings.llms.transcription.priceInvalid'), color: 'red' });
        return;
    }
    isSubmitting.value = true;
    try {
        const response = await useMyFetch('/llm/models', {
            method: 'POST',
            // A transcription model has none of the chat settings. Its rate is
            // stored per million seconds of audio (see the catalog entry).
            body: kind.value === 'transcription' ? {
                provider_id: provider.id,
                model_id: id,
                name: displayName.value.trim() || id,
                is_custom: true,
                model_kind: 'transcription',
                input_cost_per_million_tokens_usd: perMinute == null ? null : perMinute * 1_000_000 / 60,
                output_cost_per_million_tokens_usd: 0,
            } : {
                provider_id: provider.id,
                model_id: id,
                name: displayName.value.trim() || id,
                is_custom: true,
                supports_vision: supportsVision.value,
                supports_vision_override: supportsVision.value ? true : null,
                supports_image_generation: kind.value === 'chat' && supportsImageGeneration.value,
                supports_image_generation_override: kind.value === 'chat' && supportsImageGeneration.value ? true : null,
                context_window_tokens: norm(contextWindowTokens.value),
                context_window_tokens_override: norm(contextWindowTokens.value),
                input_cost_per_million_tokens_usd: norm(costIn.value),
                // Decision APIs charge input only.
                output_cost_per_million_tokens_usd: kind.value === 'decision' ? 0 : norm(costOut.value),
                model_kind: kind.value,
                // Empty field → no config key → no temperature is ever sent.
                config: kind.value === 'decision'
                    ? (decisionFormat.value === 'foundry_decision_1'
                        ? { decision_format: 'systemone', decision_path: FOUNDRY_DECISION_PATH }
                        : { decision_format: decisionFormat.value })
                    : (temp != null ? { temperature: temp } : null),
            },
        });
        if (response.status.value === 'success') {
            toast.add({ title: t('settings.llms.modelAdded'), color: 'green' });
            emit('added');
            open.value = false;
        } else {
            toast.add({ title: 'Error', description: requestError(response), color: 'red' });
        }
    } finally {
        isSubmitting.value = false;
    }
};
</script>
