<template>
    <!-- How to reach a provider: its name, where it is and how to sign in, and
         the settings few people need under Advanced. The same fields for every
         place a provider can be set up. -->
    <div class="space-y-4" data-testid="provider-connection">
        <LLMFormField v-slot="{ id }" :label="$t('onboarding.llm.name')" required>
            <input :id="id" v-model="form.name" type="text" maxlength="120" class="bow-native-control w-full" data-testid="provider-name" />
        </LLMFormField>

        <!-- Azure -->
        <LLMFormField v-if="form.type === 'azure'" v-slot="{ id }" :label="$t('onboarding.llm.endpointUrl')" :hint="$t('settings.llms.azureFoundryHint')" required>
            <input :id="id" v-model="creds.endpoint_url" type="text" dir="ltr" :placeholder="$t('settings.llms.azureEndpointPlaceholder')" class="bow-native-control w-full" data-testid="provider-endpoint_url" />
        </LLMFormField>

        <!-- Custom and LiteLLM -->
        <LLMFormField v-if="isOpenAICompatible(form.type)" v-slot="{ id }" :label="$t('settings.llms.form.baseUrl')" :hint="isLiteLLM(form.type) ? $t('settings.llms.litellm.baseUrlHint') : $t('settings.llms.form.baseUrlHint')" required>
            <input :id="id" v-model="creds.base_url" type="text" dir="ltr" :placeholder="isLiteLLM(form.type) ? 'https://litellm.example.com' : 'http://localhost:11434/v1'" class="bow-native-control w-full" data-testid="provider-base_url" />
        </LLMFormField>

        <!-- Bedrock -->
        <LLMFormField v-if="form.type === 'bedrock'" v-slot="{ id }" :label="$t('onboarding.llm.region')" required>
            <input :id="id" v-model="creds.region" type="text" dir="ltr" :placeholder="$t('onboarding.llm.regionPlaceholder')" class="bow-native-control w-full" data-testid="provider-region" />
        </LLMFormField>

        <!-- Vertex -->
        <template v-if="form.type === 'vertex'">
            <LLMFormField v-slot="{ id }" :label="$t('onboarding.llm.projectId')" :required="needs('project_id')">
                <input :id="id" v-model="creds.project_id" type="text" dir="ltr" :placeholder="$t('onboarding.llm.projectIdPlaceholder')" class="bow-native-control w-full" data-testid="provider-project_id" />
            </LLMFormField>
            <LLMFormField v-slot="{ id }" :label="$t('onboarding.llm.vertexLocation')" :hint="$t('onboarding.llm.vertexLocationHint')">
                <input :id="id" v-model="creds.location" type="text" dir="ltr" :placeholder="$t('onboarding.llm.vertexLocationPlaceholder')" class="bow-native-control w-full" data-testid="provider-location" />
            </LLMFormField>
        </template>

        <!-- How to sign in, where there is a choice -->
        <div v-if="modes.length" role="group" :aria-label="$t('onboarding.llm.authentication')">
            <div class="text-sm font-medium text-ink-2 mb-1.5">{{ $t('onboarding.llm.authentication') }}</div>
            <!-- A row where the column is wide enough, else one under the other -->
            <div class="grid gap-1.5" :class="modes.length > 2 ? 'auth-modes' : 'grid-cols-2'">
                <button
                    v-for="option in modes"
                    :key="option.value"
                    type="button"
                    :aria-pressed="mode === option.value"
                    :data-testid="`provider-auth-${option.value}`"
                    class="min-h-8 rounded-md border px-2 py-1 text-xs transition-colors"
                    :class="mode === option.value ? 'border-blue-500 bg-blue-50 text-blue-700 dark:bg-blue-950 dark:text-blue-300' : 'border-line-strong bg-surface text-ink-2 hover:bg-surface-muted'"
                    @click="creds.auth_mode = option.value"
                >{{ option.label }}</button>
            </div>
            <p v-if="modeHint" class="text-xs text-ink-muted mt-1.5">{{ modeHint }}</p>
        </div>

        <template v-if="mode === 'entra_client_secret'">
            <LLMFormField v-slot="{ id }" :label="$t('settings.llms.form.tenantId')" required>
                <input :id="id" v-model="creds.tenant_id" type="text" dir="ltr" class="bow-native-control w-full" data-testid="provider-tenant_id" />
            </LLMFormField>
            <LLMFormField v-slot="{ id }" :label="$t('settings.llms.form.clientId')" required>
                <input :id="id" v-model="creds.client_id" type="text" dir="ltr" class="bow-native-control w-full" data-testid="provider-client_id" />
            </LLMFormField>
            <LLMFormField v-slot="{ id }" :label="$t('settings.llms.form.clientSecret')" required>
                <LLMSecretInput :id="id" v-model="creds.client_secret" :placeholder="secretPlaceholder" data-testid="provider-client_secret" />
            </LLMFormField>
        </template>

        <template v-if="mode === 'access_keys'">
            <LLMFormField v-slot="{ id }" :label="$t('onboarding.llm.awsAccessKeyId')" required>
                <input :id="id" v-model="creds.aws_access_key_id" type="text" dir="ltr" autocomplete="off" :placeholder="form.isNew ? $t('onboarding.llm.awsAccessKeyIdPlaceholder') : secretPlaceholder" class="bow-native-control w-full" data-testid="provider-aws_access_key_id" />
            </LLMFormField>
            <LLMFormField v-slot="{ id }" :label="$t('onboarding.llm.awsSecretAccessKey')" required>
                <LLMSecretInput :id="id" v-model="creds.aws_secret_access_key" :placeholder="secretPlaceholder" data-testid="provider-aws_secret_access_key" />
            </LLMFormField>
            <LLMFormField v-slot="{ id }" :label="$t('settings.llms.bedrockSessionTokenLabel')" :hint="$t('settings.llms.bedrockSessionTokenHint')">
                <LLMSecretInput :id="id" v-model="creds.aws_session_token" :placeholder="$t('settings.llms.bedrockSessionTokenPlaceholder')" data-testid="provider-aws_session_token" />
            </LLMFormField>
        </template>

        <LLMFormField v-if="mode === 'service_account'" v-slot="{ id }" :label="$t('onboarding.llm.vertexServiceAccountJson')" :hint="$t('onboarding.llm.vertexServiceAccountJsonHint')" required>
            <textarea :id="id" v-model="creds.service_account_json" rows="4" dir="ltr" autocomplete="off" spellcheck="false" :placeholder="form.isNew ? $t('onboarding.llm.vertexServiceAccountJsonPlaceholder') : secretPlaceholder" class="bow-native-control w-full !h-auto !py-2 font-mono !text-xs" data-testid="provider-service_account_json"></textarea>
        </LLMFormField>

        <LLMFormField v-if="mode === 'api_key'" v-slot="{ id }" :label="$t('onboarding.llm.apiKey')" :hint="form.type === 'bedrock' ? $t('settings.llms.form.bedrockApiKeyHint') : undefined" :required="needs('api_key')">
            <LLMSecretInput :id="id" v-model="creds.api_key" :placeholder="secretPlaceholder" data-testid="provider-api_key" />
        </LLMFormField>

        <!-- Advanced -->
        <div>
            <button
                type="button"
                class="flex items-center gap-1.5 text-start text-sm font-medium text-ink-2"
                :aria-expanded="advancedOpen"
                data-testid="provider-advanced"
                @click="advancedOpen = !advancedOpen"
            >
                <Icon name="heroicons:chevron-right" class="w-3.5 h-3.5 transition-transform rtl:-scale-x-100" :class="advancedOpen ? 'rotate-90 rtl:!scale-x-100' : ''" />
                {{ $t('settings.llms.form.advanced') }}
                <span class="font-normal text-xs text-ink-muted">{{ advancedSummary }}</span>
            </button>
            <div v-if="advancedOpen" class="mt-3 space-y-4">
                <LLMFormField v-if="form.type === 'openai'" v-slot="{ id }" :label="$t('onboarding.llm.baseUrl')">
                    <input :id="id" v-model="creds.base_url" type="text" dir="ltr" :placeholder="$t('onboarding.llm.baseUrlPlaceholder')" class="bow-native-control w-full" data-testid="provider-base_url" />
                </LLMFormField>

                <template v-if="form.type === 'bedrock' && mode !== 'api_key'">
                    <LLMFormField v-slot="{ id }" :label="$t('settings.llms.bedrockAssumeRoleTitle')" :hint="$t('settings.llms.bedrockAssumeRoleHint')">
                        <input :id="id" v-model="creds.role_arn" type="text" dir="ltr" placeholder="arn:aws:iam::123456789012:role/bedrock-role" class="bow-native-control w-full" data-testid="provider-role_arn" />
                    </LLMFormField>
                    <template v-if="creds.role_arn">
                        <LLMFormField v-slot="{ id }" :label="$t('settings.llms.bedrockExternalIdLabel')">
                            <input :id="id" v-model="creds.external_id" type="text" dir="ltr" class="bow-native-control w-full" data-testid="provider-external_id" />
                        </LLMFormField>
                        <LLMFormField v-slot="{ id }" :label="$t('settings.llms.bedrockRoleSessionNameLabel')">
                            <input :id="id" v-model="creds.role_session_name" type="text" dir="ltr" placeholder="bow-llm" class="bow-native-control w-full" data-testid="provider-role_session_name" />
                        </LLMFormField>
                    </template>
                </template>

                <UCheckbox v-if="isOpenAICompatible(form.type)" v-model="creds.verify_ssl" :label="$t('onboarding.llm.verifySsl')" data-testid="provider-verify_ssl" />

                <UCheckbox
                    v-if="form.type === 'azure' || isOpenAICompatible(form.type)"
                    v-model="creds.use_responses_api"
                    :label="$t('settings.llms.form.useResponsesApi')"
                    :help="form.type === 'azure' ? `${$t('settings.llms.responsesApiHint')} ${$t('settings.llms.responsesApiFoundryHint')}` : $t('settings.llms.responsesApiCustomHint')"
                    :ui="{ help: 'text-xs text-ink-muted mt-0.5' }"
                    data-testid="provider-use_responses_api"
                />
                <UCheckbox
                    v-if="form.type === 'openai' || (form.type === 'azure' && creds.use_responses_api)"
                    v-model="creds.enable_web_search"
                    :label="$t('settings.llms.form.enableWebSearch')"
                    :help="form.type === 'openai' && creds.base_url ? $t('settings.llms.form.webSearchBaseUrlNote') : $t('settings.llms.form.webSearchHint')"
                    :ui="{ help: 'text-xs text-ink-muted mt-0.5' }"
                    data-testid="provider-enable_web_search"
                />
                <LLMProviderHeaders :form="form" />
            </div>
        </div>
    </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { LlmProviderForm } from '~/composables/useLlmProviderForm'
import { AUTH_MODES, authMode } from '~/utils/llmProviderForm'
import { isLiteLLM, isOpenAICompatible } from '~/utils/llmProviderTypes'

const props = defineProps<{ form: LlmProviderForm }>()
const form = props.form
const { t } = useI18n()

const creds = computed(() => form.credentials)
const mode = computed(() => authMode(form.type, form.credentials))
const needs = (field: string) => form.required.includes(field)

const modeLabels = computed<Record<string, string>>(() => ({
    api_key: t('onboarding.llm.apiKey'),
    entra_client_secret: t('settings.llms.form.entraClientSecret'),
    entra_default: t('settings.llms.form.entraDefault'),
    iam: t('onboarding.llm.iam'),
    access_keys: t('onboarding.llm.accessKeys'),
    adc: t('onboarding.llm.vertexAdc'),
    service_account: t('onboarding.llm.vertexServiceAccount'),
}))
const modes = computed(() => (AUTH_MODES[form.type] || []).map(value => ({ value, label: modeLabels.value[value] })))
const modeHint = computed(() => ({
    entra_default: t('settings.llms.form.entraDefaultHint'),
    iam: t('onboarding.llm.iamHint'),
    adc: t('onboarding.llm.vertexAdcHint'),
}[mode.value] || ''))

const secretPlaceholder = computed(() => form.isNew ? t('settings.llms.form.pasteKey') : t('onboarding.llm.apiKeyPlaceholder'))

// What Advanced holds for this provider, so nobody has to open it to find out.
const advancedSummary = computed(() => [
    form.type === 'openai' ? t('settings.llms.form.baseUrl') : '',
    form.type === 'bedrock' && mode.value !== 'api_key' ? t('settings.llms.form.advancedRole') : '',
    isOpenAICompatible(form.type) ? 'SSL' : '',
    form.type === 'azure' || isOpenAICompatible(form.type) ? 'API' : '',
    form.type === 'openai' || form.type === 'azure' ? t('settings.llms.form.advancedWebSearch') : '',
    t('settings.llms.form.advancedHeaders'),
].filter(Boolean).join(' · '))

const advancedOpen = ref(false)
// Settings already in use are never behind a closed section.
const advancedInUse = () => {
    const c = form.credentials
    return form.headers.length + form.forwards.length > 0 || !!c.role_arn || !!c.use_responses_api
        || !!c.enable_web_search || c.verify_ssl === false || (form.type === 'openai' && !!c.base_url)
}
watch(() => [form.type, form.saved?.id], () => { advancedOpen.value = advancedInUse() }, { immediate: true })
</script>

<style scoped>
.auth-modes {
    grid-template-columns: repeat(auto-fit, minmax(9rem, 1fr));
}
</style>
