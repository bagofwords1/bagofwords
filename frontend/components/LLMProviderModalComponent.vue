<template>
    <UModal v-model="providerModalOpen" :ui="{ width: 'sm:max-w-xl' }">
        <div class="p-4 relative">
            <button @click="providerModalOpen = false" class="absolute top-2 end-2 text-gray-500 dark:text-gray-400 hover:text-gray-700 dark:hover:text-gray-300">
                <Icon name="heroicons:x-mark" class="w-5 h-5" />
            </button>
            <h1 class="text-lg font-semibold">Integrate Models</h1>
            <p class="text-sm text-gray-500 dark:text-gray-400">Configure and manage LLM models and providers</p>
            <hr class="my-4" />

            <form @submit.prevent class="space-y-4">
                <!-- Providers list (always open) -->
                <div v-if="!selectedProvider" class="flex flex-col gap-2">
                    <div
                        v-for="option in providersWithNewOption"
                        :key="option.name"
                        @click="selectOption(option)"
                        class="flex items-center gap-3 px-3 py-2 border border-gray-200 dark:border-gray-700 rounded-md hover:bg-gray-50 dark:hover:bg-gray-800 cursor-pointer"
                    >
                        <Icon v-if="option.type === 'new_provider'" name="heroicons:plus-circle" class="w-5 h-5 text-blue-600" />
                        <LLMProviderIcon v-else :icon="true" :provider="option.type" class="w-6 h-6" />
                        <span class="text-sm" :class="option.type === 'new_provider' ? 'text-blue-600' : 'text-gray-800 dark:text-gray-200'">{{ option.name }}</span>
                    </div>
                </div>

                <!-- Back to providers + details -->
                <div v-if="selectedProvider">
                    <div class="flex items-center gap-2 mb-2">
                        <button type="button" @click="goBackToProviderList" class="flex items-center gap-1 text-sm text-gray-500 dark:text-gray-400 hover:text-gray-700 dark:hover:text-gray-300">
                            <Icon name="heroicons:chevron-left" class="w-4 h-4" />
                            Providers
                        </button>
                        <span class="text-sm text-gray-800 dark:text-gray-200">/
                            <span v-if="selectedProvider.type !== 'new_provider'">{{ selectedProvider.name }}</span>
                            <span v-else>New Provider</span>
                        </span>
                    </div>
                    <div v-if="selectedProvider.type !== 'new_provider'" class="space-y-4">
                        <div class="" v-if="selectedProvider?.provider_type !== 'bedrock' && selectedProvider?.type !== 'bedrock' && selectedProvider?.provider_type !== 'vertex' && selectedProvider?.type !== 'vertex' && !(isAzureSelected && selectedProvider.credentials.auth_mode && selectedProvider.credentials.auth_mode !== 'api_key')">
                            <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">
                                API Key
                            </label>
                            <input
                                v-model="selectedProvider.credentials.api_key"
                                type="text"
                                placeholder="Keep blank to use stored key"
                                class="mt-2 border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full h-9 text-sm focus:outline-none focus:border-blue-500"
                            />
                        </div>
                        <div class="" v-if="isAzureSelected">
                            <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">
                                Endpoint URL
                            </label>
                            <input
                                v-model="selectedProvider.credentials.endpoint_url"
                                type="text"
                                :placeholder="$t('settings.llms.azureEndpointPlaceholder')"
                                class="mt-2 border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full h-9 text-sm focus:outline-none focus:border-blue-500"
                            />
                            <p class="text-xs text-gray-500 dark:text-gray-400 mt-1">
                                {{ $t('settings.llms.azureFoundryHint') }}
                            </p>
                        </div>
                        <!-- Azure: authentication mode (API key vs Microsoft Entra ID) -->
                        <div v-if="isAzureSelected">
                            <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">Authentication</label>
                            <div class="flex gap-2 mt-2">
                                <button type="button" @click="selectedProvider.credentials.auth_mode = 'api_key'"
                                    :class="['px-3 py-1.5 text-sm rounded-lg border cursor-pointer', (!selectedProvider.credentials.auth_mode || selectedProvider.credentials.auth_mode === 'api_key') ? 'border-blue-500 bg-blue-50 dark:bg-blue-950 text-blue-700 dark:text-blue-300' : 'border-gray-300 dark:border-gray-600 text-gray-600 dark:text-gray-400 hover:bg-gray-50 dark:hover:bg-gray-800']">
                                    API Key
                                </button>
                                <button type="button" @click="selectedProvider.credentials.auth_mode = 'entra_client_secret'"
                                    :class="['px-3 py-1.5 text-sm rounded-lg border cursor-pointer', selectedProvider.credentials.auth_mode === 'entra_client_secret' ? 'border-blue-500 bg-blue-50 dark:bg-blue-950 text-blue-700 dark:text-blue-300' : 'border-gray-300 dark:border-gray-600 text-gray-600 dark:text-gray-400 hover:bg-gray-50 dark:hover:bg-gray-800']">
                                    Entra ID (Service Principal)
                                </button>
                                <button type="button" @click="selectedProvider.credentials.auth_mode = 'entra_default'"
                                    :class="['px-3 py-1.5 text-sm rounded-lg border cursor-pointer', selectedProvider.credentials.auth_mode === 'entra_default' ? 'border-blue-500 bg-blue-50 dark:bg-blue-950 text-blue-700 dark:text-blue-300' : 'border-gray-300 dark:border-gray-600 text-gray-600 dark:text-gray-400 hover:bg-gray-50 dark:hover:bg-gray-800']">
                                    Entra ID (Default)
                                </button>
                            </div>
                            <p v-if="selectedProvider.credentials.auth_mode === 'entra_default'" class="text-xs text-gray-500 dark:text-gray-400 mt-1.5">Uses DefaultAzureCredential (managed identity, workload identity, env vars, Azure CLI).</p>
                            <template v-if="selectedProvider.credentials.auth_mode === 'entra_client_secret'">
                                <div class="mt-2">
                                    <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">Tenant ID <span class="text-red-500">*</span></label>
                                    <input v-model="selectedProvider.credentials.tenant_id" type="text" placeholder="Directory (tenant) ID"
                                        class="mt-2 border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full h-9 text-sm focus:outline-none focus:border-blue-500" />
                                </div>
                                <div class="mt-2">
                                    <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">Client ID <span class="text-red-500">*</span></label>
                                    <input v-model="selectedProvider.credentials.client_id" type="text" placeholder="Application (client) ID"
                                        class="mt-2 border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full h-9 text-sm focus:outline-none focus:border-blue-500" />
                                </div>
                                <div class="mt-2">
                                    <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">Client Secret <span class="text-red-500">*</span></label>
                                    <input v-model="selectedProvider.credentials.client_secret" type="password" placeholder="Keep blank to use stored secret"
                                        class="mt-2 border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full h-9 text-sm focus:outline-none focus:border-blue-500" />
                                </div>
                            </template>
                        </div>
                        <div class="" v-if="isOpenAICompatible(selectedProvider?.provider_type || selectedProvider?.type)">
                            <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">
                                Base URL <span class="text-red-500">*</span>
                            </label>
                            <input
                                v-model="selectedProvider.credentials.base_url"
                                type="text"
                                :placeholder="isLiteLLM(selectedProvider?.provider_type || selectedProvider?.type) ? LITELLM_BASE_URL_PLACEHOLDER : 'http://localhost:11434/v1'"
                                class="mt-2 border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full h-9 text-sm focus:outline-none focus:border-blue-500"
                            />
                            <p v-if="isLiteLLM(selectedProvider?.provider_type || selectedProvider?.type)" class="text-xs text-gray-500 dark:text-gray-400 mt-1">{{ $t('settings.llms.litellm.baseUrlHint') }}</p>
                            <p v-else class="text-xs text-gray-500 dark:text-gray-400 mt-1">OpenAI-compatible endpoint (Ollama, Groq, Together AI, LM Studio, vLLM, etc.)</p>
                            <div class="flex items-center gap-2 mt-3">
                                <UCheckbox v-model="selectedProvider.credentials.verify_ssl" />
                                <label class="text-sm text-gray-700 dark:text-gray-300">Verify SSL</label>
                            </div>
                            <div class="flex items-center gap-2 mt-3">
                                <UCheckbox v-model="selectedProvider.credentials.use_responses_api" />
                                <label class="text-sm text-gray-700 dark:text-gray-300">Use Responses API</label>
                            </div>
                            <p class="text-xs text-gray-500 dark:text-gray-400 mt-1">{{ $t('settings.llms.responsesApiCustomHint') }}</p>
                        </div>
                        <!-- Vertex: existing provider edit -->
                        <template v-if="selectedProvider?.provider_type === 'vertex' || selectedProvider?.type === 'vertex'">
                            <div>
                                <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">Project ID <span class="text-red-500">*</span></label>
                                <input
                                    v-model="selectedProvider.credentials.project_id"
                                    type="text"
                                    placeholder="e.g. my-project-123456"
                                    class="mt-2 border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full h-9 text-sm focus:outline-none focus:border-blue-500"
                                />
                            </div>
                            <div>
                                <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">Location</label>
                                <input
                                    v-model="selectedProvider.credentials.location"
                                    type="text"
                                    placeholder="global"
                                    class="mt-2 border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full h-9 text-sm focus:outline-none focus:border-blue-500"
                                />
                                <p class="text-xs text-gray-500 dark:text-gray-400 mt-1">Leave as <span class="font-mono">global</span> unless you need a specific region — newer Gemini models and all third-party models are served only there.</p>
                            </div>
                            <div>
                                <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">Authentication</label>
                                <div class="flex gap-2 mt-2">
                                    <button type="button" @click="selectedProvider.credentials.auth_mode = 'adc'"
                                        :class="['px-3 py-1.5 text-sm rounded-lg border cursor-pointer', (!selectedProvider.credentials.auth_mode || selectedProvider.credentials.auth_mode === 'adc') ? 'border-blue-500 bg-blue-50 dark:bg-blue-950 text-blue-700 dark:text-blue-300' : 'border-gray-300 dark:border-gray-600 text-gray-600 dark:text-gray-400 hover:bg-gray-50 dark:hover:bg-gray-800']">
                                        Default Credentials
                                    </button>
                                    <button type="button" @click="selectedProvider.credentials.auth_mode = 'service_account'"
                                        :class="['px-3 py-1.5 text-sm rounded-lg border cursor-pointer', selectedProvider.credentials.auth_mode === 'service_account' ? 'border-blue-500 bg-blue-50 dark:bg-blue-950 text-blue-700 dark:text-blue-300' : 'border-gray-300 dark:border-gray-600 text-gray-600 dark:text-gray-400 hover:bg-gray-50 dark:hover:bg-gray-800']">
                                        Service Account Key
                                    </button>
                                </div>
                                <p v-if="!selectedProvider.credentials.auth_mode || selectedProvider.credentials.auth_mode === 'adc'" class="text-xs text-gray-500 dark:text-gray-400 mt-1.5">Uses Application Default Credentials (Workload Identity, GCE metadata, GOOGLE_APPLICATION_CREDENTIALS)</p>
                            </div>
                            <template v-if="selectedProvider.credentials.auth_mode === 'service_account'">
                                <div>
                                    <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">Service Account Key JSON <span class="text-red-500">*</span></label>
                                    <textarea v-model="selectedProvider.credentials.service_account_json" rows="5"
                                        placeholder="Keep blank to use stored key"
                                        class="mt-2 border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full text-xs font-mono focus:outline-none focus:border-blue-500"></textarea>
                                    <p class="text-xs text-gray-500 dark:text-gray-400 mt-1">Needs the <span class="font-mono">roles/aiplatform.user</span> role.</p>
                                </div>
                            </template>
                        </template>
                        <!-- Bedrock: existing provider edit -->
                        <template v-if="selectedProvider?.provider_type === 'bedrock' || selectedProvider?.type === 'bedrock'">
                            <div>
                                <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">Region <span class="text-red-500">*</span></label>
                                <input
                                    v-model="selectedProvider.credentials.region"
                                    type="text"
                                    placeholder="e.g. us-east-1"
                                    class="mt-2 border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full h-9 text-sm focus:outline-none focus:border-blue-500"
                                />
                            </div>
                            <div>
                                <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">Authentication</label>
                                <div class="flex gap-2 mt-2">
                                    <button type="button" @click="selectedProvider.credentials.auth_mode = 'iam'"
                                        :class="['px-3 py-1.5 text-sm rounded-lg border cursor-pointer', (!selectedProvider.credentials.auth_mode || selectedProvider.credentials.auth_mode === 'iam') ? 'border-blue-500 bg-blue-50 dark:bg-blue-950 text-blue-700 dark:text-blue-300' : 'border-gray-300 dark:border-gray-600 text-gray-600 dark:text-gray-400 hover:bg-gray-50 dark:hover:bg-gray-800']">
                                        IAM (from environment)
                                    </button>
                                    <button type="button" @click="selectedProvider.credentials.auth_mode = 'access_keys'"
                                        :class="['px-3 py-1.5 text-sm rounded-lg border cursor-pointer', selectedProvider.credentials.auth_mode === 'access_keys' ? 'border-blue-500 bg-blue-50 dark:bg-blue-950 text-blue-700 dark:text-blue-300' : 'border-gray-300 dark:border-gray-600 text-gray-600 dark:text-gray-400 hover:bg-gray-50 dark:hover:bg-gray-800']">
                                        Access Keys
                                    </button>
                                    <button type="button" @click="selectedProvider.credentials.auth_mode = 'api_key'"
                                        :class="['px-3 py-1.5 text-sm rounded-lg border cursor-pointer', selectedProvider.credentials.auth_mode === 'api_key' ? 'border-blue-500 bg-blue-50 dark:bg-blue-950 text-blue-700 dark:text-blue-300' : 'border-gray-300 dark:border-gray-600 text-gray-600 dark:text-gray-400 hover:bg-gray-50 dark:hover:bg-gray-800']">
                                        API Key
                                    </button>
                                </div>
                                <p v-if="!selectedProvider.credentials.auth_mode || selectedProvider.credentials.auth_mode === 'iam'" class="text-xs text-gray-500 dark:text-gray-400 mt-1.5">Uses the AWS credential chain (IRSA, env vars, instance role, etc.)</p>
                            </div>
                            <template v-if="selectedProvider.credentials.auth_mode === 'api_key'">
                                <div>
                                    <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">Bedrock API Key <span class="text-red-500">*</span></label>
                                    <input v-model="selectedProvider.credentials.api_key" type="password" placeholder="Keep blank to use stored key"
                                        class="mt-2 border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full h-9 text-sm focus:outline-none focus:border-blue-500" />
                                    <p class="text-xs text-gray-500 dark:text-gray-400 mt-1">Use a long-term API key — short-term keys expire within 12 hours.</p>
                                </div>
                            </template>
                            <template v-if="selectedProvider.credentials.auth_mode === 'access_keys'">
                                <div>
                                    <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">AWS Access Key ID <span class="text-red-500">*</span></label>
                                    <input v-model="selectedProvider.credentials.aws_access_key_id" type="text" placeholder="Keep blank to use stored key"
                                        class="mt-2 border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full h-9 text-sm focus:outline-none focus:border-blue-500" />
                                </div>
                                <div>
                                    <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">AWS Secret Access Key <span class="text-red-500">*</span></label>
                                    <input v-model="selectedProvider.credentials.aws_secret_access_key" type="password" placeholder="Keep blank to use stored key"
                                        class="mt-2 border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full h-9 text-sm focus:outline-none focus:border-blue-500" />
                                </div>
                                <div>
                                    <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">{{ $t('settings.llms.bedrockSessionTokenLabel') }}</label>
                                    <input v-model="selectedProvider.credentials.aws_session_token" type="password" autocomplete="off" :placeholder="$t('settings.llms.bedrockSessionTokenPlaceholder')"
                                        class="mt-2 border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full h-9 text-sm focus:outline-none focus:border-blue-500" />
                                    <p class="text-xs text-gray-500 dark:text-gray-400 mt-1">{{ $t('settings.llms.bedrockSessionTokenHint') }}</p>
                                </div>
                            </template>
                            <template v-if="selectedProvider.credentials.auth_mode !== 'api_key'">
                                <div class="mt-3">
                                    <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">{{ $t('settings.llms.bedrockAssumeRoleTitle') }}</label>
                                    <p class="text-xs text-gray-500 dark:text-gray-400 mt-1">{{ $t('settings.llms.bedrockAssumeRoleHint') }}</p>
                                </div>
                                <div class="mt-3">
                                    <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">{{ $t('settings.llms.bedrockRoleArnLabel') }}</label>
                                    <input v-model="selectedProvider.credentials.role_arn" type="text" dir="ltr" placeholder="arn:aws:iam::123456789012:role/bedrock-role"
                                        class="mt-2 border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full h-9 text-sm focus:outline-none focus:border-blue-500" />
                                </div>
                                <div class="grid grid-cols-1 sm:grid-cols-2 gap-3 mt-3" v-if="selectedProvider.credentials.role_arn">
                                    <div>
                                        <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">{{ $t('settings.llms.bedrockExternalIdLabel') }}</label>
                                        <input v-model="selectedProvider.credentials.external_id" type="text" dir="ltr"
                                            class="mt-2 border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full h-9 text-sm focus:outline-none focus:border-blue-500" />
                                    </div>
                                    <div>
                                        <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">{{ $t('settings.llms.bedrockRoleSessionNameLabel') }}</label>
                                        <input v-model="selectedProvider.credentials.role_session_name" type="text" dir="ltr" placeholder="bow-llm"
                                            class="mt-2 border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full h-9 text-sm focus:outline-none focus:border-blue-500" />
                                    </div>
                                </div>
                            </template>
                        </template>
                        <div class="" v-if="selectedProvider?.provider_type === 'openai' || selectedProvider?.type === 'openai'">
                            <div class="mt-1">
                                <button type="button" @click="toggleBaseUrl" class="text-xs text-blue-600 hover:underline">
                                    {{ showBaseUrl ? 'Use default base URL' : 'Set custom base URL' }}
                                </button>
                            </div>
                            <div v-if="showBaseUrl" class="mt-2">
                                <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">
                                    Base URL (optional)
                                </label>
                                <input
                                    v-model="selectedProvider.credentials.base_url"
                                    type="text"
                                    placeholder="e.g. https://my-openai-proxy.example.com/v1"
                                    class="mt-2 border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full h-9 text-sm focus:outline-none focus:border-blue-500"
                                />
                            </div>
                        </div>
                        <!-- Azure: Responses API opt-in (gates web search) -->
                        <div class="" v-if="selectedProvider?.provider_type === 'azure' || selectedProvider?.type === 'azure'">
                            <div class="flex items-center gap-2">
                                <UCheckbox v-model="selectedProvider.credentials.use_responses_api" />
                                <label class="text-sm font-medium text-gray-700 dark:text-gray-300">Use Responses API</label>
                            </div>
                            <p class="text-xs text-gray-500 dark:text-gray-400 mt-1">
                                {{ $t('settings.llms.responsesApiHint') }}
                            </p>
                            <p class="text-xs text-gray-500 dark:text-gray-400 mt-1">
                                {{ $t('settings.llms.responsesApiFoundryHint') }}
                            </p>
                            <div v-if="selectedProvider.credentials.use_responses_api" class="mt-3 ms-1">
                                <div class="flex items-center gap-2">
                                    <UCheckbox v-model="selectedProvider.credentials.enable_web_search" />
                                    <label class="text-sm font-medium text-gray-700 dark:text-gray-300">Enable web search</label>
                                </div>
                                <p class="text-xs text-gray-500 dark:text-gray-400 mt-1">
                                    Native, provider-executed web search for facts not in your connected data. Requires the org-level Web Fetch setting to also be on.
                                </p>
                            </div>
                        </div>
                        <!-- OpenAI: Responses API is the default, so web search needs no extra toggle -->
                        <div class="" v-if="selectedProvider?.provider_type === 'openai' || selectedProvider?.type === 'openai'">
                            <div class="flex items-center gap-2">
                                <UCheckbox v-model="selectedProvider.credentials.enable_web_search" />
                                <label class="text-sm font-medium text-gray-700 dark:text-gray-300">Enable web search</label>
                            </div>
                            <p class="text-xs text-gray-500 dark:text-gray-400 mt-1">
                                Lets the agent run native, provider-executed web searches for facts not in your connected data. Requires the org-level Web Fetch setting to also be on.
                            </p>
                            <p v-if="selectedProvider.credentials.base_url" class="text-xs text-gray-500 dark:text-gray-400 mt-1">
                                Note: a custom base URL uses the Chat Completions API, which does not support web search. Clear it to use web search.
                            </p>
                        </div>
                        <!-- Custom headers + identity forwarding (all providers) -->
                        <div>
                            <button type="button" class="flex items-center gap-2 text-sm font-medium text-gray-700 dark:text-gray-300 mb-1" @click="showHeadersSection = !showHeadersSection">
                                <span class="transform transition-transform mt-1" :class="{ 'rotate-90': showHeadersSection }">
                                    <Icon name="heroicons:chevron-right" class="w-3" />
                                </span>
                                Custom headers
                                <span v-if="headerRows.length + forwardRows.length > 0" class="text-xs text-ink-muted">({{ headerRows.length + forwardRows.length }})</span>
                            </button>
                            <div v-if="showHeadersSection" class="mt-2 space-y-4 ps-1">
                                <div>
                                    <label class="text-xs font-medium text-gray-700 dark:text-gray-300">Static headers</label>
                                    <p class="text-xs text-gray-500 dark:text-gray-400">Sent on every request to this provider (e.g. a gateway routing key or cost-center tag).</p>
                                    <div v-for="(row, index) in headerRows" :key="`hdr-${index}`" class="flex items-center gap-2 mt-2">
                                        <input v-model="row.key" type="text" placeholder="Header name" data-testid="static-header-key"
                                            class="flex-1 min-w-0 text-sm border border-gray-300 dark:border-gray-600 rounded px-2 py-1 focus:outline-none focus:border-blue-500" />
                                        <input v-model="row.value" type="text" placeholder="Value" data-testid="static-header-value"
                                            class="flex-1 min-w-0 text-sm border border-gray-300 dark:border-gray-600 rounded px-2 py-1 focus:outline-none focus:border-blue-500" />
                                        <button type="button" @click="removeHeaderRow(index)" class="text-red-500 hover:text-red-700">
                                            <Icon name="heroicons:trash" class="w-4 h-4" />
                                        </button>
                                    </div>
                                    <button type="button" @click="addHeaderRow" data-testid="add-static-header" class="text-xs text-blue-500 hover:text-blue-700 underline flex items-center gap-1 mt-2">
                                        <Icon name="heroicons:plus-circle" class="w-3.5 h-3.5" />
                                        Add header
                                    </button>
                                </div>
                                <div>
                                    <label class="text-xs font-medium text-gray-700 dark:text-gray-300">Identity forwarding</label>
                                    <p class="text-xs text-gray-500 dark:text-gray-400">Forward the signed-in user's identity as headers so your gateway can attribute cost per user.</p>
                                    <div v-for="(row, index) in forwardRows" :key="`fwd-${index}`" class="flex items-center gap-2 mt-2">
                                        <input v-model="row.header" type="text" placeholder="Header name" data-testid="forward-header-name"
                                            class="flex-1 min-w-0 text-sm border border-gray-300 dark:border-gray-600 rounded px-2 py-1 focus:outline-none focus:border-blue-500" />
                                        <select v-model="row.kind" data-testid="forward-source-kind"
                                            class="text-sm border border-gray-300 dark:border-gray-600 rounded px-2 py-1 bg-white dark:bg-gray-900 focus:outline-none focus:border-blue-500">
                                            <option v-for="kind in FORWARD_KINDS" :key="kind.value" :value="kind.value">{{ kind.label }}</option>
                                        </select>
                                        <input v-if="row.kind === 'membership.attr' || row.kind === 'static'" v-model="row.extra" type="text"
                                            :placeholder="row.kind === 'membership.attr' ? 'Attribute key' : 'Value ({user.email} allowed)'" data-testid="forward-source-extra"
                                            class="flex-1 min-w-0 text-sm border border-gray-300 dark:border-gray-600 rounded px-2 py-1 focus:outline-none focus:border-blue-500" />
                                        <button type="button" @click="removeForwardRow(index)" class="text-red-500 hover:text-red-700">
                                            <Icon name="heroicons:trash" class="w-4 h-4" />
                                        </button>
                                    </div>
                                    <button type="button" @click="addForwardRow" data-testid="add-forward-rule" class="text-xs text-blue-500 hover:text-blue-700 underline flex items-center gap-1 mt-2">
                                        <Icon name="heroicons:plus-circle" class="w-3.5 h-3.5" />
                                        Add forwarding rule
                                    </button>
                                </div>
                            </div>
                        </div>
                        <div v-if="isLiteLLM(selectedProvider?.provider_type || selectedProvider?.type)" class="space-y-3">
                            <LLMLiteLLMAutoSync :provider="selectedProvider" :can-manage="orgAdmin" @updated="onLiteLLMAutoSyncUpdated" />
                            <LLMLiteLLMModelsPanel
                                v-if="orgAdmin"
                                :provider-id="selectedProvider.id"
                                :credentials="selectedProvider.credentials || {}"
                                :provider-name="selectedProvider.name"
                                :before-load="serializeSelectedHeaders"
                                @update:selection="litellmSelection = $event"
                                @loaded="litellmLoaded = true"
                                @unloaded="litellmLoaded = false"
                            />
                        </div>
                        <div class="">
                            <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">
                                Models
                            </label>
                            <div class="space-y-2">
                                <!-- Existing Models -->
                                <div v-for="model in selectedProvider.models" :key="model.id" class="flex items-center gap-2 p-2 border border-gray-200 dark:border-gray-700 rounded-lg">
                                    <UCheckbox v-model="model.is_enabled" />
                                    <div class="flex-1">
                                        <div class="text-sm font-medium text-gray-900 dark:text-white">{{ model.name }}</div>
                                        <div class="text-xs text-gray-500 dark:text-gray-400">Model ID: {{ model.model_id }}</div>
                                    </div>
                                    <UTooltip :text="$t('settings.llms.visionTooltip')">
                                        <label class="flex items-center gap-1.5 text-xs text-gray-600 dark:text-gray-300 cursor-pointer">
                                            <UToggle size="xs" v-model="model.supports_vision" @change="onVisionChange(model)" />
                                            <span>{{ $t('settings.llms.colVision') }}</span>
                                        </label>
                                    </UTooltip>
                                    <UTooltip :text="$t('settings.llms.contextTooltip')">
                                        <label class="flex items-center gap-1.5 text-xs text-gray-600 dark:text-gray-300">
                                            <span>{{ $t('settings.llms.colContext') }}</span>
                                            <input
                                                v-model.number="model.context_window_tokens"
                                                type="number" min="1" step="1"
                                                :placeholder="$t('settings.llms.contextPlaceholder')"
                                                class="w-24 text-xs border border-gray-300 dark:border-gray-600 rounded px-1.5 py-0.5 focus:outline-none focus:border-blue-500"
                                                @change="onContextWindowChange(model)"
                                            />
                                        </label>
                                    </UTooltip>
                                    <button
                                        v-if="model.is_custom"
                                        type="button"
                                        @click="removeExistingCustomModel(model.id)"
                                        class="text-red-500 hover:text-red-700 hidden"
                                    >
                                        <Icon name="heroicons:trash" class="w-4 h-4" />
                                    </button>
                                </div>

                                <!-- Custom Models for existing provider -->
                                <div v-for="(customModel, index) in existingProviderCustomModels" :key="`existing-custom-${index}`" class="flex items-center gap-2 p-2 border border-blue-200 rounded-lg bg-blue-50 dark:bg-blue-950">
                                    <UCheckbox v-model="customModel.is_enabled" />
                                    <div class="flex-1 flex items-center gap-2 min-w-0">
                                        <input
                                            v-model="customModel.model_id"
                                            type="text"
                                            placeholder="Model ID"
                                            class="flex-1 min-w-0 text-sm border border-gray-300 dark:border-gray-600 rounded px-2 py-1 focus:outline-none focus:border-blue-500"
                                        />
                                        <!-- Optional display label; blank falls back to the
                                             model_id on save, as it always did. Short static
                                             placeholder because this row already carries six
                                             controls in a max-w-xl modal — anything longer
                                             (or echoing the typed model_id) gets clipped.
                                             The full hint is on the title attribute, which
                                             also avoids a UTooltip wrapper interfering with
                                             the input's flex sizing. -->
                                        <input
                                            v-model="customModel.name"
                                            type="text"
                                            maxlength="120"
                                            :title="$t('settings.llms.displayNameHint')"
                                            :placeholder="$t('settings.llms.displayNameShort')"
                                            class="flex-1 min-w-0 text-sm border border-gray-300 dark:border-gray-600 rounded px-2 py-1 focus:outline-none focus:border-blue-500"
                                        />
                                    </div>
                                    <UTooltip :text="$t('settings.llms.visionTooltip')">
                                        <label class="flex items-center gap-1.5 text-xs text-gray-600 dark:text-gray-300 cursor-pointer">
                                            <UToggle size="xs" v-model="customModel.supports_vision" />
                                            <span>{{ $t('settings.llms.colVision') }}</span>
                                        </label>
                                    </UTooltip>
                                    <UTooltip :text="$t('settings.llms.contextTooltip')">
                                        <label class="flex items-center gap-1.5 text-xs text-gray-600 dark:text-gray-300">
                                            <span>{{ $t('settings.llms.colContext') }}</span>
                                            <input
                                                v-model.number="customModel.context_window_tokens"
                                                type="number" min="1" step="1"
                                                :placeholder="$t('settings.llms.contextPlaceholder')"
                                                class="w-24 text-xs border border-gray-300 dark:border-gray-600 rounded px-1.5 py-0.5 focus:outline-none focus:border-blue-500"
                                            />
                                        </label>
                                    </UTooltip>
                                    <button
                                        type="button"
                                        @click="removeExistingProviderCustomModel(index)"
                                        class="text-red-500 hover:text-red-700"
                                    >
                                        <Icon name="heroicons:trash" class="w-4 h-4" />
                                    </button>
                                </div>

                                <!-- Add Custom Model Button for existing provider
                                     (adding models is an org LLM admin's call) -->
                                <div v-if="orgAdmin" class="pt-2">
                                    <button
                                        type="button"
                                        @click="addExistingProviderCustomModel"
                                        class="text-sm text-blue-500 hover:text-blue-700 underline flex items-center gap-1"
                                    >
                                        <Icon name="heroicons:plus-circle" class="w-4 h-4" />
                                        Add Custom Model
                                    </button>
                                </div>
                            </div>
                        </div>
                        <LLMProviderManagers
                            v-if="orgAdmin && selectedProvider?.id && selectedProvider?.type !== 'new_provider' && hasFeature('llm_access_control')"
                            :provider-id="selectedProvider.id"
                        />
                        <div class="" v-if="orgAdmin && selectedProvider?.type !== 'new_provider'">
                            <div>
                                <button
                                    type="button"
                                    class="flex items-center gap-2 text-sm font-medium text-gray-700 dark:text-gray-300 mb-2"
                                    @click="showDangerZone = !showDangerZone" >
                                    <span class="transform transition-transform mt-1" :class="{ 'rotate-90': showDangerZone }">
                                        <Icon name="heroicons:chevron-right" class="w-3" />
                                    </span>
                                    Danger Zone
                                </button>
                                <div v-if="showDangerZone" class="mt-2">
                                    <UButton
                                        type="button"
                                        color="red"
                                        variant="soft"
                                        class="inline-block"
                                        @click="deleteProvider(selectedProvider.id)"
                                    >
                                        Delete Provider
                                    </UButton>
                                </div>
                            </div>
                        </div>
                    </div>

                    <div v-else class="space-y-4">
                        <div class="flex flex-col">
                            <div class="grid grid-cols-3 gap-2 mt-2">
                                <button v-for="provider in providers"
                                    @click="providerForm.provider_type = provider.type"
                                    :key="provider.type"
                                    class="bg-white dark:bg-gray-900 hover:border-blue-300 border border-gray-200 dark:border-gray-700 rounded-lg flex items-center justify-center py-4 transition-colors"
                                    type="button"
                                    :class="{ '!border-blue-500 border-2': providerForm.provider_type === provider.type }"
                                >
                                    <!-- LiteLLM: icon + name inline (no logo asset is shipped) -->
                                    <template v-if="provider.type === 'litellm'">
                                        <div class="flex items-center gap-1.5" data-testid="provider-tile-litellm">
                                            <Icon name="heroicons:arrows-right-left" class="w-6 h-6 text-gray-500 dark:text-gray-400" />
                                            <span class="text-base text-gray-600 dark:text-gray-400 font-medium">LiteLLM</span>
                                        </div>
                                    </template>
                                    <!-- Custom provider: show icon + text inline -->
                                    <template v-else-if="provider.type === 'custom'">
                                        <div class="flex items-center gap-1.5">
                                            <Icon name="heroicons-cpu-chip" class="w-6 h-6 text-gray-500 dark:text-gray-400" />
                                            <span class="text-base text-gray-600 dark:text-gray-400 font-medium">Custom</span>
                                        </div>
                                    </template>
                                    <!-- TypeSafe: logo plus a hint that it serves decision models only. -->
                                    <template v-else-if="provider.type === 'typesafe'">
                                        <div class="flex flex-col items-center leading-tight" data-testid="provider-tile-typesafe">
                                            <LLMProviderIcon provider="typesafe" class="w-24 h-6" />
                                            <span class="text-2xs text-ink-muted mt-1">{{ $t('settings.llms.decision.providerTileHint') }}</span>
                                        </div>
                                    </template>
                                    <!-- Other providers: show logo -->
                                    <LLMProviderIcon v-else :provider="provider.type" class="w-20 h-10" />
                                </button>
                            </div>
                        </div>

                        <div v-if="providerForm.provider_type">
                            <div class="flex flex-col mb-4">
                                <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">Name</label>
                                <input v-model="providerForm.name" type="text" required
                                    :placeholder="`Provider Name (e.g. ${providerForm.provider_type} production)`"
                                    class="border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full h-9 text-sm focus:outline-none focus:border-blue-500" />
                            </div>
                            <div v-for="(field, index) in credentialFieldsForNewProvider" :key="field.key">
                                <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2 mt-2">{{ field.title }}</label>
                                <input v-model="providerForm.credentials[field.key]" type="text" :required="!!field.required"
                                    :placeholder="getFieldPlaceholder(field)"
                                    class="border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full h-9 text-sm focus:outline-none focus:border-blue-500" />
                                <p v-if="providerForm.provider_type === 'azure' && field.key === 'endpoint_url'" class="text-xs text-gray-500 dark:text-gray-400 mt-1">
                                    {{ $t('settings.llms.azureFoundryHint') }}
                                </p>
                            </div>
                            <!-- Vertex: auth mode for new provider -->
                            <template v-if="providerForm.provider_type === 'vertex'">
                                <div class="mt-3">
                                    <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">Authentication</label>
                                    <div class="flex gap-2 mt-2">
                                        <button type="button" @click="providerForm.credentials.auth_mode = 'adc'"
                                            :class="['px-3 py-1.5 text-sm rounded-lg border cursor-pointer', (!providerForm.credentials.auth_mode || providerForm.credentials.auth_mode === 'adc') ? 'border-blue-500 bg-blue-50 dark:bg-blue-950 text-blue-700 dark:text-blue-300' : 'border-gray-300 dark:border-gray-600 text-gray-600 dark:text-gray-400 hover:bg-gray-50 dark:hover:bg-gray-800']">
                                            Default Credentials
                                        </button>
                                        <button type="button" @click="providerForm.credentials.auth_mode = 'service_account'"
                                            :class="['px-3 py-1.5 text-sm rounded-lg border cursor-pointer', providerForm.credentials.auth_mode === 'service_account' ? 'border-blue-500 bg-blue-50 dark:bg-blue-950 text-blue-700 dark:text-blue-300' : 'border-gray-300 dark:border-gray-600 text-gray-600 dark:text-gray-400 hover:bg-gray-50 dark:hover:bg-gray-800']">
                                            Service Account Key
                                        </button>
                                    </div>
                                    <p v-if="!providerForm.credentials.auth_mode || providerForm.credentials.auth_mode === 'adc'" class="text-xs text-gray-500 dark:text-gray-400 mt-1.5">Uses Application Default Credentials (Workload Identity, GCE metadata, GOOGLE_APPLICATION_CREDENTIALS)</p>
                                </div>
                                <template v-if="providerForm.credentials.auth_mode === 'service_account'">
                                    <div class="mt-3">
                                        <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">Service Account Key JSON <span class="text-red-500">*</span></label>
                                        <textarea v-model="providerForm.credentials.service_account_json" rows="5"
                                            placeholder='Paste the service-account JSON key (project_id, private_key, ...)'
                                            class="mt-2 border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full text-xs font-mono focus:outline-none focus:border-blue-500"></textarea>
                                        <p class="text-xs text-gray-500 dark:text-gray-400 mt-1">Paste the whole key file. Needs the <span class="font-mono">roles/aiplatform.user</span> role. Project ID is taken from the key if left blank above.</p>
                                    </div>
                                </template>
                            </template>
                            <!-- Bedrock: auth info for new provider -->
                            <template v-if="providerForm.provider_type === 'bedrock'">
                                <div class="mt-3">
                                    <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">Authentication</label>
                                    <div class="flex gap-2 mt-2">
                                        <button type="button" @click="providerForm.credentials.auth_mode = 'iam'"
                                            :class="['px-3 py-1.5 text-sm rounded-lg border cursor-pointer', (!providerForm.credentials.auth_mode || providerForm.credentials.auth_mode === 'iam') ? 'border-blue-500 bg-blue-50 dark:bg-blue-950 text-blue-700 dark:text-blue-300' : 'border-gray-300 dark:border-gray-600 text-gray-600 dark:text-gray-400 hover:bg-gray-50 dark:hover:bg-gray-800']">
                                            IAM (from environment)
                                        </button>
                                        <button type="button" @click="providerForm.credentials.auth_mode = 'access_keys'"
                                            :class="['px-3 py-1.5 text-sm rounded-lg border cursor-pointer', providerForm.credentials.auth_mode === 'access_keys' ? 'border-blue-500 bg-blue-50 dark:bg-blue-950 text-blue-700 dark:text-blue-300' : 'border-gray-300 dark:border-gray-600 text-gray-600 dark:text-gray-400 hover:bg-gray-50 dark:hover:bg-gray-800']">
                                            Access Keys
                                        </button>
                                        <button type="button" @click="providerForm.credentials.auth_mode = 'api_key'"
                                            :class="['px-3 py-1.5 text-sm rounded-lg border cursor-pointer', providerForm.credentials.auth_mode === 'api_key' ? 'border-blue-500 bg-blue-50 dark:bg-blue-950 text-blue-700 dark:text-blue-300' : 'border-gray-300 dark:border-gray-600 text-gray-600 dark:text-gray-400 hover:bg-gray-50 dark:hover:bg-gray-800']">
                                            API Key
                                        </button>
                                    </div>
                                    <p v-if="!providerForm.credentials.auth_mode || providerForm.credentials.auth_mode === 'iam'" class="text-xs text-gray-500 dark:text-gray-400 mt-1.5">Uses the AWS credential chain (IRSA, env vars, instance role, etc.)</p>
                                </div>
                                <template v-if="providerForm.credentials.auth_mode === 'api_key'">
                                    <div>
                                        <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">Bedrock API Key <span class="text-red-500">*</span></label>
                                        <input v-model="providerForm.credentials.api_key" type="password" placeholder="Enter Bedrock API key"
                                            class="border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full h-9 text-sm focus:outline-none focus:border-blue-500" />
                                        <p class="text-xs text-gray-500 dark:text-gray-400 mt-1">Use a long-term API key — short-term keys expire within 12 hours.</p>
                                    </div>
                                </template>
                                <template v-if="providerForm.credentials.auth_mode === 'access_keys'">
                                    <div>
                                        <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">AWS Access Key ID <span class="text-red-500">*</span></label>
                                        <input v-model="providerForm.credentials.aws_access_key_id" type="text" placeholder="AKIA..."
                                            class="border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full h-9 text-sm focus:outline-none focus:border-blue-500" />
                                    </div>
                                    <div>
                                        <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">AWS Secret Access Key <span class="text-red-500">*</span></label>
                                        <input v-model="providerForm.credentials.aws_secret_access_key" type="password" placeholder="Enter secret access key"
                                            class="border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full h-9 text-sm focus:outline-none focus:border-blue-500" />
                                    </div>
                                    <div>
                                        <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">{{ $t('settings.llms.bedrockSessionTokenLabel') }}</label>
                                        <input v-model="providerForm.credentials.aws_session_token" type="password" autocomplete="off" :placeholder="$t('settings.llms.bedrockSessionTokenPlaceholder')"
                                            class="border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full h-9 text-sm focus:outline-none focus:border-blue-500" />
                                        <p class="text-xs text-gray-500 dark:text-gray-400 mt-1">{{ $t('settings.llms.bedrockSessionTokenHint') }}</p>
                                    </div>
                                </template>
                                <template v-if="providerForm.credentials.auth_mode !== 'api_key'">
                                    <div class="mt-3">
                                        <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">{{ $t('settings.llms.bedrockAssumeRoleTitle') }}</label>
                                        <p class="text-xs text-gray-500 dark:text-gray-400 mt-1">{{ $t('settings.llms.bedrockAssumeRoleHint') }}</p>
                                    </div>
                                    <div class="mt-3">
                                        <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">{{ $t('settings.llms.bedrockRoleArnLabel') }}</label>
                                        <input v-model="providerForm.credentials.role_arn" type="text" dir="ltr" placeholder="arn:aws:iam::123456789012:role/bedrock-role"
                                            class="border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full h-9 text-sm focus:outline-none focus:border-blue-500" />
                                    </div>
                                    <div class="grid grid-cols-1 sm:grid-cols-2 gap-3 mt-3" v-if="providerForm.credentials.role_arn">
                                        <div>
                                            <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">{{ $t('settings.llms.bedrockExternalIdLabel') }}</label>
                                            <input v-model="providerForm.credentials.external_id" type="text" dir="ltr"
                                                class="border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full h-9 text-sm focus:outline-none focus:border-blue-500" />
                                        </div>
                                        <div>
                                            <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">{{ $t('settings.llms.bedrockRoleSessionNameLabel') }}</label>
                                            <input v-model="providerForm.credentials.role_session_name" type="text" dir="ltr" placeholder="bow-llm"
                                                class="border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full h-9 text-sm focus:outline-none focus:border-blue-500" />
                                        </div>
                                    </div>
                                </template>
                            </template>
                            <div v-if="isOpenAICompatible(providerForm.provider_type)" class="flex items-center gap-2 mt-3">
                                <UCheckbox v-model="providerForm.credentials.verify_ssl" />
                                <label class="text-sm text-gray-700 dark:text-gray-300">Verify SSL</label>
                            </div>
                            <div v-if="isOpenAICompatible(providerForm.provider_type)" class="mt-3">
                                <div class="flex items-center gap-2">
                                    <UCheckbox v-model="providerForm.credentials.use_responses_api" />
                                    <label class="text-sm text-gray-700 dark:text-gray-300">Use Responses API</label>
                                </div>
                                <p class="text-xs text-gray-500 dark:text-gray-400 mt-1">{{ $t('settings.llms.responsesApiCustomHint') }}</p>
                            </div>
                            <div v-if="providerForm.provider_type === 'openai'" class="mt-1">
                                <button type="button" @click="toggleBaseUrlNewProvider" class="text-xs text-blue-600 hover:underline">
                                    {{ showBaseUrlNew ? 'Use default base URL' : 'Set custom base URL' }}
                                </button>
                                <div v-if="showBaseUrlNew" class="mt-2">
                                    <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">Base URL (optional)</label>
                                    <input v-model="providerForm.credentials.base_url" type="text"
                                        placeholder="e.g. https://my-openai-proxy.example.com/v1"
                                        class="border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full h-9 text-sm focus:outline-none focus:border-blue-500" />
                                </div>
                            </div>
                            <!-- Azure: Responses API opt-in gates web search -->
                            <div v-if="providerForm.provider_type === 'azure'" class="mt-3">
                                <div class="flex items-center gap-2">
                                    <UCheckbox v-model="providerForm.credentials.use_responses_api" />
                                    <label class="text-sm text-gray-700 dark:text-gray-300">Use Responses API</label>
                                </div>
                                <p class="text-xs text-gray-500 dark:text-gray-400 mt-1">{{ $t('settings.llms.responsesApiHint') }}</p>
                                <p class="text-xs text-gray-500 dark:text-gray-400 mt-1">{{ $t('settings.llms.responsesApiFoundryHint') }}</p>
                                <div v-if="providerForm.credentials.use_responses_api" class="mt-3 ms-1">
                                    <div class="flex items-center gap-2">
                                        <UCheckbox v-model="providerForm.credentials.enable_web_search" />
                                        <label class="text-sm text-gray-700 dark:text-gray-300">Enable web search</label>
                                    </div>
                                    <p class="text-xs text-gray-500 dark:text-gray-400 mt-1">Native, provider-executed web search for external facts. Requires the org-level Web Fetch setting to also be on.</p>
                                </div>
                            </div>
                            <div v-if="providerForm.provider_type === 'openai'" class="mt-3">
                                <div class="flex items-center gap-2">
                                    <UCheckbox v-model="providerForm.credentials.enable_web_search" />
                                    <label class="text-sm text-gray-700 dark:text-gray-300">Enable web search</label>
                                </div>
                                <p class="text-xs text-gray-500 dark:text-gray-400 mt-1">Native, provider-executed web search for external facts. Requires the org-level Web Fetch setting to also be on.</p>
                            </div>
                            <!-- Azure: authentication mode for new provider -->
                            <template v-if="providerForm.provider_type === 'azure'">
                                <div class="mt-3">
                                    <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">Authentication</label>
                                    <div class="flex gap-2 mt-2">
                                        <button type="button" @click="providerForm.credentials.auth_mode = 'api_key'"
                                            :class="['px-3 py-1.5 text-sm rounded-lg border cursor-pointer', (!providerForm.credentials.auth_mode || providerForm.credentials.auth_mode === 'api_key') ? 'border-blue-500 bg-blue-50 dark:bg-blue-950 text-blue-700 dark:text-blue-300' : 'border-gray-300 dark:border-gray-600 text-gray-600 dark:text-gray-400 hover:bg-gray-50 dark:hover:bg-gray-800']">
                                            API Key
                                        </button>
                                        <button type="button" @click="providerForm.credentials.auth_mode = 'entra_client_secret'"
                                            :class="['px-3 py-1.5 text-sm rounded-lg border cursor-pointer', providerForm.credentials.auth_mode === 'entra_client_secret' ? 'border-blue-500 bg-blue-50 dark:bg-blue-950 text-blue-700 dark:text-blue-300' : 'border-gray-300 dark:border-gray-600 text-gray-600 dark:text-gray-400 hover:bg-gray-50 dark:hover:bg-gray-800']">
                                            Entra ID (Service Principal)
                                        </button>
                                        <button type="button" @click="providerForm.credentials.auth_mode = 'entra_default'"
                                            :class="['px-3 py-1.5 text-sm rounded-lg border cursor-pointer', providerForm.credentials.auth_mode === 'entra_default' ? 'border-blue-500 bg-blue-50 dark:bg-blue-950 text-blue-700 dark:text-blue-300' : 'border-gray-300 dark:border-gray-600 text-gray-600 dark:text-gray-400 hover:bg-gray-50 dark:hover:bg-gray-800']">
                                            Entra ID (Default)
                                        </button>
                                    </div>
                                    <p v-if="providerForm.credentials.auth_mode === 'entra_default'" class="text-xs text-gray-500 dark:text-gray-400 mt-1.5">Uses DefaultAzureCredential (managed identity, workload identity, env vars, Azure CLI).</p>
                                </div>
                                <template v-if="!providerForm.credentials.auth_mode || providerForm.credentials.auth_mode === 'api_key'">
                                    <div class="mt-2">
                                        <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">API Key <span class="text-red-500">*</span></label>
                                        <input v-model="providerForm.credentials.api_key" type="password" placeholder="Enter Azure OpenAI API key"
                                            class="border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full h-9 text-sm focus:outline-none focus:border-blue-500" />
                                    </div>
                                </template>
                                <template v-if="providerForm.credentials.auth_mode === 'entra_client_secret'">
                                    <div class="mt-2">
                                        <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">Tenant ID <span class="text-red-500">*</span></label>
                                        <input v-model="providerForm.credentials.tenant_id" type="text" placeholder="Directory (tenant) ID"
                                            class="border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full h-9 text-sm focus:outline-none focus:border-blue-500" />
                                    </div>
                                    <div class="mt-2">
                                        <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">Client ID <span class="text-red-500">*</span></label>
                                        <input v-model="providerForm.credentials.client_id" type="text" placeholder="Application (client) ID"
                                            class="border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full h-9 text-sm focus:outline-none focus:border-blue-500" />
                                    </div>
                                    <div class="mt-2">
                                        <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">Client Secret <span class="text-red-500">*</span></label>
                                        <input v-model="providerForm.credentials.client_secret" type="password" placeholder="Enter client secret"
                                            class="border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 w-full h-9 text-sm focus:outline-none focus:border-blue-500" />
                                    </div>
                                </template>
                            </template>
                            <!-- Custom headers + identity forwarding (all providers, new form) -->
                            <div class="mt-3">
                                <button type="button" class="flex items-center gap-2 text-sm font-medium text-gray-700 dark:text-gray-300 mb-1" @click="showHeadersSection = !showHeadersSection">
                                    <span class="transform transition-transform mt-1" :class="{ 'rotate-90': showHeadersSection }">
                                        <Icon name="heroicons:chevron-right" class="w-3" />
                                    </span>
                                    Custom headers
                                    <span v-if="headerRows.length + forwardRows.length > 0" class="text-xs text-ink-muted">({{ headerRows.length + forwardRows.length }})</span>
                                </button>
                                <div v-if="showHeadersSection" class="mt-2 space-y-4 ps-1">
                                    <div>
                                        <label class="text-xs font-medium text-gray-700 dark:text-gray-300">Static headers</label>
                                        <p class="text-xs text-gray-500 dark:text-gray-400">Sent on every request to this provider (e.g. a gateway routing key or cost-center tag).</p>
                                        <div v-for="(row, index) in headerRows" :key="`hdr-new-${index}`" class="flex items-center gap-2 mt-2">
                                            <input v-model="row.key" type="text" placeholder="Header name" data-testid="static-header-key"
                                                class="flex-1 min-w-0 text-sm border border-gray-300 dark:border-gray-600 rounded px-2 py-1 focus:outline-none focus:border-blue-500" />
                                            <input v-model="row.value" type="text" placeholder="Value" data-testid="static-header-value"
                                                class="flex-1 min-w-0 text-sm border border-gray-300 dark:border-gray-600 rounded px-2 py-1 focus:outline-none focus:border-blue-500" />
                                            <button type="button" @click="removeHeaderRow(index)" class="text-red-500 hover:text-red-700">
                                                <Icon name="heroicons:trash" class="w-4 h-4" />
                                            </button>
                                        </div>
                                        <button type="button" @click="addHeaderRow" data-testid="add-static-header" class="text-xs text-blue-500 hover:text-blue-700 underline flex items-center gap-1 mt-2">
                                            <Icon name="heroicons:plus-circle" class="w-3.5 h-3.5" />
                                            Add header
                                        </button>
                                    </div>
                                    <div>
                                        <label class="text-xs font-medium text-gray-700 dark:text-gray-300">Identity forwarding</label>
                                        <p class="text-xs text-gray-500 dark:text-gray-400">Forward the signed-in user's identity as headers so your gateway can attribute cost per user.</p>
                                        <div v-for="(row, index) in forwardRows" :key="`fwd-new-${index}`" class="flex items-center gap-2 mt-2">
                                            <input v-model="row.header" type="text" placeholder="Header name" data-testid="forward-header-name"
                                                class="flex-1 min-w-0 text-sm border border-gray-300 dark:border-gray-600 rounded px-2 py-1 focus:outline-none focus:border-blue-500" />
                                            <select v-model="row.kind" data-testid="forward-source-kind"
                                                class="text-sm border border-gray-300 dark:border-gray-600 rounded px-2 py-1 bg-white dark:bg-gray-900 focus:outline-none focus:border-blue-500">
                                                <option v-for="kind in FORWARD_KINDS" :key="kind.value" :value="kind.value">{{ kind.label }}</option>
                                            </select>
                                            <input v-if="row.kind === 'membership.attr' || row.kind === 'static'" v-model="row.extra" type="text"
                                                :placeholder="row.kind === 'membership.attr' ? 'Attribute key' : 'Value ({user.email} allowed)'" data-testid="forward-source-extra"
                                                class="flex-1 min-w-0 text-sm border border-gray-300 dark:border-gray-600 rounded px-2 py-1 focus:outline-none focus:border-blue-500" />
                                            <button type="button" @click="removeForwardRow(index)" class="text-red-500 hover:text-red-700">
                                                <Icon name="heroicons:trash" class="w-4 h-4" />
                                            </button>
                                        </div>
                                        <button type="button" @click="addForwardRow" data-testid="add-forward-rule" class="text-xs text-blue-500 hover:text-blue-700 underline flex items-center gap-1 mt-2">
                                            <Icon name="heroicons:plus-circle" class="w-3.5 h-3.5" />
                                            Add forwarding rule
                                        </button>
                                    </div>
                                </div>
                            </div>
                        </div>
                    </div>
                </div>

                                        <div v-if="providerForm.provider_type">
                            <label class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-2">
                                Models
                            </label>
                            <div class="space-y-2">
                                <LLMLiteLLMModelsPanel
                                    v-if="isLiteLLM(providerForm.provider_type)"
                                    :credentials="providerForm.credentials"
                                    :provider-name="providerForm.name"
                                    :before-load="serializeNewHeaders"
                                    @update:selection="litellmSelection = $event"
                                    @loaded="litellmLoaded = true"
                                    @unloaded="litellmLoaded = false"
                                />
                                <!-- Preset Models (if any) -->
                                <template v-if="filteredModels.length > 0">
                                    <div v-for="model in filteredModels" :key="model.id" class="flex items-center gap-2 p-2 border border-gray-200 dark:border-gray-700 rounded-lg">
                                        <UCheckbox v-model="model.is_enabled" />
                                        <div class="flex-1">
                                            <div class="text-sm font-medium text-gray-900 dark:text-white">{{ model.name }}</div>
                                            <div class="text-xs text-gray-500 dark:text-gray-400">Model ID: {{ model.model_id }}</div>
                                        </div>
                                        <UTooltip :text="$t('settings.llms.visionTooltip')">
                                            <label class="flex items-center gap-1.5 text-xs text-gray-600 dark:text-gray-300 cursor-pointer">
                                                <UToggle size="xs" v-model="model.supports_vision" @change="onVisionChange(model)" />
                                                <span>{{ $t('settings.llms.colVision') }}</span>
                                            </label>
                                        </UTooltip>
                                        <UTooltip :text="$t('settings.llms.contextTooltip')">
                                            <label class="flex items-center gap-1.5 text-xs text-gray-600 dark:text-gray-300">
                                                <span>{{ $t('settings.llms.colContext') }}</span>
                                                <input
                                                    v-model.number="model.context_window_tokens"
                                                    type="number" min="1" step="1"
                                                    :placeholder="$t('settings.llms.contextPlaceholder')"
                                                    class="w-24 text-xs border border-gray-300 dark:border-gray-600 rounded px-1.5 py-0.5 focus:outline-none focus:border-blue-500"
                                                    @change="onContextWindowChange(model)"
                                                />
                                            </label>
                                        </UTooltip>
                                    </div>
                                </template>
                                <template v-else-if="!isLiteLLM(providerForm.provider_type)">
                                    <div class="text-xs text-gray-500 dark:text-gray-400 italic">No preset models available for this provider. Add a custom model below.</div>
                                </template>

                                <!-- Custom Models -->
                                <div v-for="(customModel, index) in customModels" :key="`custom-${index}`" class="flex items-center gap-2 p-2 border border-blue-200 rounded-lg bg-blue-50 dark:bg-blue-950">
                                    <UCheckbox v-model="customModel.is_enabled" />
                                    <div class="flex-1 flex items-center gap-2 min-w-0">
                                        <input
                                            v-model="customModel.model_id"
                                            type="text"
                                            placeholder="Model ID"
                                            class="flex-1 min-w-0 text-sm border border-gray-300 dark:border-gray-600 rounded px-2 py-1 focus:outline-none focus:border-blue-500"
                                        />
                                        <!-- Optional display label; blank falls back to the
                                             model_id on save, as it always did. Short static
                                             placeholder because this row already carries six
                                             controls in a max-w-xl modal — anything longer
                                             (or echoing the typed model_id) gets clipped.
                                             The full hint is on the title attribute, which
                                             also avoids a UTooltip wrapper interfering with
                                             the input's flex sizing. -->
                                        <input
                                            v-model="customModel.name"
                                            type="text"
                                            maxlength="120"
                                            :title="$t('settings.llms.displayNameHint')"
                                            :placeholder="$t('settings.llms.displayNameShort')"
                                            class="flex-1 min-w-0 text-sm border border-gray-300 dark:border-gray-600 rounded px-2 py-1 focus:outline-none focus:border-blue-500"
                                        />
                                    </div>
                                    <UTooltip :text="$t('settings.llms.visionTooltip')">
                                        <label class="flex items-center gap-1.5 text-xs text-gray-600 dark:text-gray-300 cursor-pointer">
                                            <UToggle size="xs" v-model="customModel.supports_vision" />
                                            <span>{{ $t('settings.llms.colVision') }}</span>
                                        </label>
                                    </UTooltip>
                                    <UTooltip :text="$t('settings.llms.contextTooltip')">
                                        <label class="flex items-center gap-1.5 text-xs text-gray-600 dark:text-gray-300">
                                            <span>{{ $t('settings.llms.colContext') }}</span>
                                            <input
                                                v-model.number="customModel.context_window_tokens"
                                                type="number" min="1" step="1"
                                                :placeholder="$t('settings.llms.contextPlaceholder')"
                                                class="w-24 text-xs border border-gray-300 dark:border-gray-600 rounded px-1.5 py-0.5 focus:outline-none focus:border-blue-500"
                                            />
                                        </label>
                                    </UTooltip>
                                    <button
                                        type="button"
                                        @click="removeCustomModel(index)"
                                        class="text-red-500 hover:text-red-700"
                                    >
                                        <Icon name="heroicons:trash" class="w-4 h-4" />
                                    </button>
                                </div>

                                <!-- Add Custom Model Button -->
                                <div class="pt-2">
                                    <button
                                        type="button"
                                        @click="addCustomModel"
                                        class="text-sm text-blue-500 hover:text-blue-700 underline flex items-center gap-1"
                                    >
                                        <Icon name="heroicons:plus-circle" class="w-4 h-4" />
                                        Add Custom Model
                                    </button>
                                </div>
                            </div>
                        </div>

                <div class="flex items-center pt-4">
                    <div v-if="showTestConnection">
                        <UTooltip text="Regular charges may occur">
                            <UButton
                                variant="soft"
                                color="gray"
                                class="bg-white dark:bg-gray-900 border border-gray-300 dark:border-gray-600 rounded-lg px-4 py-2 text-sm hover:bg-gray-50 dark:hover:bg-gray-800 me-2"
                                :disabled="isTestingConnection || !canTestConnection"
                                @click="testConnection"
                                title="Regular charges may occur"
                            >
                                <template v-if="isTestingConnection">
                                    <Spinner class="w-4 h-4 me-2 inline-block align-[-0.125em]" />
                                    Testing...
                                </template>
                                <template v-else>
                                    Test Connection
                                </template>
                            </UButton>
                        </UTooltip>
                    </div>
                    <div class="ms-auto space-x-2">
                        <UButton label="Cancel" color="gray" variant="soft" @click="providerModalOpen = false" />
                        <UButton
                            type="submit"
                            :label="submitLabel"
                            :disabled="submitDisabled"
                            data-testid="provider-submit"
                            class="!bg-blue-600 !text-white"
                            @click="selectedProvider?.type === 'new_provider' ? createProvider() : updateProvider()"
                        />
                    </div>
                </div>
            </form>
        </div>
    </UModal>
</template>

<script setup lang="ts">
import { ref, computed, watch, onMounted } from 'vue';
import Spinner from './Spinner.vue';
import { isLiteLLM, isOpenAICompatible } from '~/utils/llmProviderTypes';

const props = withDefaults(defineProps<{
    modelValue: boolean;
    editProviderId?: string | null;
    // Jump straight to the "New Provider" step when opening (Add Provider button).
    startWithNew?: boolean;
    // False for a provider manager: they edit their provider's settings and
    // turn its models on or off, but don't add models, delete the provider or
    // name managers (the backend refuses those too).
    orgAdmin?: boolean;
}>(), { orgAdmin: true });
const { hasFeature } = useEnterprise();

const emit = defineEmits(['update:modelValue']);

const toast = useToast();
const { t } = useI18n();
const { getErrorMessage } = useErrorMessage();

const showDangerZone = ref(false);

const providerModalOpen = computed({
    get: () => props.modelValue,
    set: (value) => emit('update:modelValue', value)
});

type OrgProvider = {
  id: string;
  name: string;
  provider_type: string;
  additional_config?: any;
  credentials?: any;
  models: any[];
};
type AvailableProvider = { type: string; name: string; credentials?: { properties?: Record<string, { title: string; description?: string }>} };
type AvailableModel = { id?: string; name: string; model_id: string; provider_type: string; is_preset?: boolean; is_enabled?: boolean; selected?: boolean; supports_vision?: boolean; supports_vision_override?: boolean | null; context_window_tokens?: number | null; context_window_tokens_override?: number | null };

type CredentialField = { key: string; title: string; description?: string; required?: boolean };
const providers = ref<AvailableProvider[]>([]);
const organizationProviders = ref<OrgProvider[]>([]);
const models = ref<AvailableModel[]>([]);

onMounted(async () => {
  try {
    const [providersRes, orgProvidersRes, modelsRes] = await Promise.all([
      useMyFetch('/api/llm/available_providers'),
      useMyFetch('/api/llm/providers'),
      useMyFetch('/api/llm/available_models')
    ]);

    providers.value = (providersRes.data.value as unknown as AvailableProvider[]) || [];
    organizationProviders.value = (orgProvidersRes.data.value as unknown as OrgProvider[]) || [];
    models.value = ((modelsRes.data.value as unknown) as AvailableModel[]).map((model: any) => ({
      ...model,
      is_enabled: false
    }));
  } catch (error) {
    console.error('Failed to fetch data:', error);
  }
});

const selectedProvider = ref<any | null>(null);
const selectedModel = ref<any | null>(null);
type CustomModelDraft = { model_id: string; name: string; is_enabled: boolean; supports_vision: boolean; context_window_tokens: number | null };
const customModels = ref<CustomModelDraft[]>([]);

// LiteLLM: what the admin ticked and removed in the proxy's model list.
const LITELLM_BASE_URL_PLACEHOLDER = 'https://litellm.example.com';
const litellmSelection = ref<{ add: string[]; remove: string[] }>({ add: [], remove: [] });
const litellmLoaded = ref(false);

function resetLiteLLM() {
    litellmSelection.value = { add: [], remove: [] };
    litellmLoaded.value = false;
}

function serializeNewHeaders() {
    serializeHeaderConfig(providerForm.value.credentials);
}

function serializeSelectedHeaders() {
    if (selectedProvider.value?.credentials) serializeHeaderConfig(selectedProvider.value.credentials);
}

function onLiteLLMAutoSyncUpdated(provider: any) {
    if (!selectedProvider.value || !provider) return;
    selectedProvider.value.additional_config = provider.additional_config;
    const stored = organizationProviders.value.find((p: OrgProvider) => p.id === provider.id);
    if (stored) stored.additional_config = provider.additional_config;
}

// After a LiteLLM provider's settings are saved: re-read its proxy, add what
// was ticked, remove what was marked. Returns the default models that were
// kept, or null when the sync failed (the error is already shown; the
// provider's own settings are saved either way).
async function syncLiteLLMSelection(): Promise<string[] | null> {
    const provider = selectedProvider.value;
    if (!provider || !props.orgAdmin || !isLiteLLM(provider.provider_type || provider.type)) return [];
    if (!litellmLoaded.value) return [];
    const response = await useMyFetch(`/api/llm/providers/${provider.id}/litellm/sync`, {
        method: 'POST',
        body: { add_model_ids: litellmSelection.value.add, remove_model_ids: litellmSelection.value.remove },
    });
    if (response.status.value !== 'success') {
        toast.add({
            title: t('settings.llms.litellm.syncFailedAfterSave'),
            description: getErrorMessage((response.error as any)?.value || response.error, t('errors.generic')),
            color: 'amber',
        });
        return null;
    }
    return ((response.data.value as any)?.kept_defaults || []) as string[];
}
const existingProviderCustomModels = ref<CustomModelDraft[]>([]);

// A model's vision toggle in the modal is an explicit admin override: mirror the
// current supports_vision into supports_vision_override so it persists across
// catalog re-syncs. Untouched models keep their existing (usually null) override.
function onVisionChange(model: any) {
    model.supports_vision_override = !!model.supports_vision;
}

// Same for the context-window input: editing it records an explicit override so
// the admin-set size (e.g. a Bedrock deployment capped at 100k) persists across
// catalog re-syncs. Clearing the input clears the override back to the catalog.
function onContextWindowChange(model: any) {
    const tokens = Number(model.context_window_tokens);
    if (Number.isFinite(tokens) && tokens > 0) {
        model.context_window_tokens = Math.floor(tokens);
        model.context_window_tokens_override = Math.floor(tokens);
    } else {
        model.context_window_tokens = null;
        model.context_window_tokens_override = null;
    }
}
const providerForm = ref<{ name: string; provider_type: string; credentials: Record<string, any>; models?: any[]}>({
    name: '',
    provider_type: '',
    credentials: {}
});

const providersWithNewOption = computed(() => {
    return [
        ...(organizationProviders.value || []).map(p => ({
            ...p,
            type: p.provider_type
        })),
        { name: 'New Provider', type: 'new_provider' }
    ];
});

const showBaseUrl = ref(false);
const showBaseUrlNew = ref(false);
const isTestingConnection = ref(false);

const isAzureSelected = computed(() =>
    selectedProvider.value?.provider_type === 'azure' || selectedProvider.value?.type === 'azure');

// --- Custom headers + identity forwarding (all providers) ---
// Rows are shared between the edit view and the new-provider form; only one is
// ever active at a time. Serialized into credentials.headers /
// credentials.header_injection on save & test (backend persists them to
// additional_config, mirroring MCP connections).
type HeaderRow = { key: string; value: string };
type ForwardRow = { header: string; kind: string; extra: string };
const showHeadersSection = ref(false);
const headerRows = ref<HeaderRow[]>([]);
const forwardRows = ref<ForwardRow[]>([]);
const FORWARD_KINDS = [
    { value: 'user.email', label: 'User email' },
    { value: 'user.name', label: 'User name' },
    { value: 'user.id', label: 'User ID' },
    { value: 'membership.role', label: 'Org role' },
    { value: 'membership.attr', label: 'Profile attribute' },
    { value: 'agent.name', label: 'Agent name' },
    { value: 'static', label: 'Static value' },
];

function addHeaderRow() { headerRows.value.push({ key: '', value: '' }); }
function removeHeaderRow(index: number) { headerRows.value.splice(index, 1); }
function addForwardRow() { forwardRows.value.push({ header: '', kind: 'user.email', extra: '' }); }
function removeForwardRow(index: number) { forwardRows.value.splice(index, 1); }

function resetHeaderRows() {
    headerRows.value = [];
    forwardRows.value = [];
    showHeadersSection.value = false;
}

function hydrateHeaderRows(cfg: any) {
    headerRows.value = Object.entries(cfg?.headers || {}).map(([key, value]) => ({ key, value: String(value ?? '') }));
    forwardRows.value = ((cfg?.header_injection || []) as any[]).map((rule: any) => {
        const source = String(rule?.source || '');
        if (source.startsWith('membership.attr:')) return { header: rule.header, kind: 'membership.attr', extra: source.slice('membership.attr:'.length) };
        if (source.startsWith('static:')) return { header: rule.header, kind: 'static', extra: source.slice('static:'.length) };
        return { header: rule.header, kind: source, extra: '' };
    });
    showHeadersSection.value = headerRows.value.length > 0 || forwardRows.value.length > 0;
}

function serializeHeaderConfig(credentials: Record<string, any>) {
    const headers: Record<string, string> = {};
    headerRows.value.forEach(row => {
        const key = row.key.trim();
        const value = row.value.trim();
        if (key && value) headers[key] = value;
    });
    const rules = forwardRows.value
        .map(row => {
            const header = row.header.trim();
            if (!header) return null;
            let source = row.kind;
            if (row.kind === 'membership.attr') {
                const attrKey = row.extra.trim();
                if (!attrKey) return null;
                source = `membership.attr:${attrKey}`;
            } else if (row.kind === 'static') {
                source = `static:${row.extra}`;
            }
            return { header, source };
        })
        .filter((rule): rule is { header: string; source: string } => !!rule);
    credentials.headers = headers;
    credentials.header_injection = rules;
}
const canTestConnection = computed(() => {
    if (selectedProvider.value && selectedProvider.value.type !== 'new_provider') {
        // Existing provider: must have provider_type and some credential (api_key may be blank to use stored)
        return !!selectedProvider.value.provider_type;
    }
    // Vertex: ADC needs no stored credential at all, only a project
    if (providerForm.value.provider_type === 'vertex') {
        const creds = providerForm.value.credentials;
        if (creds?.auth_mode === 'service_account') {
            // project_id may be omitted — it is read from the key JSON
            return !!creds.service_account_json;
        }
        return !!creds?.project_id;
    }
    // Bedrock with IAM auth doesn't require api_key
    if (providerForm.value.provider_type === 'bedrock') {
        const creds = providerForm.value.credentials;
        if (!creds?.region) return false;
        if (creds.auth_mode === 'api_key') return !!creds.api_key;
        if (creds.auth_mode === 'access_keys') return !!creds.aws_access_key_id && !!creds.aws_secret_access_key;
        return true; // IAM mode: region is enough
    }
    // Azure: Entra modes don't require api_key
    if (providerForm.value.provider_type === 'azure') {
        const creds = providerForm.value.credentials;
        if (!creds?.endpoint_url) return false;
        if (creds.auth_mode === 'entra_client_secret') return !!creds.tenant_id && !!creds.client_id && !!creds.client_secret;
        if (creds.auth_mode === 'entra_default') return true;
        return !!creds.api_key;
    }
    // New provider form: need type and at least api_key
    return !!providerForm.value.provider_type && !!providerForm.value.credentials && typeof providerForm.value.credentials.api_key !== 'undefined';
});

function fieldsForProvider(providerType: string): CredentialField[] {
    const provider = providers.value.find(p => p.type === providerType) as any;
    const props: Record<string, { title: string; description?: string }> = (provider?.credentials?.properties || {}) as any;
    const requiredKeys: string[] = (provider?.credentials?.required || []) as string[];
    return Object.entries(props).map(([key, val]: any) => ({ key, title: val.title, description: val.description, required: requiredKeys?.includes(key) }));
}

const credentialFieldsForNewProvider = computed<CredentialField[]>(() => {
    const providerType = providerForm.value.provider_type;
    const all = fieldsForProvider(providerType);
    // Exclude fields that have dedicated UI controls
    let filtered = all.filter(f => !['verify_ssl', 'enable_web_search', 'use_responses_api', 'headers', 'header_injection', 'prompt_cache_markers'].includes(f.key));
    if (providerType === 'openai') {
        filtered = filtered.filter(f => f.key !== 'base_url');
    }
    if (providerType === 'bedrock') {
        // Only show region; auth_mode and api_key are rendered as custom UI
        return filtered.filter(f => f.key === 'region');
    }
    if (providerType === 'vertex') {
        // Only show project_id / location; auth_mode and the key JSON render as custom UI
        return filtered.filter(f => f.key === 'project_id' || f.key === 'location');
    }
    if (providerType === 'azure') {
        // Only show endpoint_url; auth_mode / api_key / Entra fields render as custom UI
        return filtered.filter(f => f.key === 'endpoint_url');
    }
    return filtered;
});

function getFieldPlaceholder(field: CredentialField): string {
    // Custom placeholders for specific fields
    if (isLiteLLM(providerForm.value.provider_type) && field.key === 'base_url') {
        return LITELLM_BASE_URL_PLACEHOLDER;
    }
    if (providerForm.value.provider_type === 'custom' && field.key === 'base_url') {
        return 'http://localhost:11434/v1';
    }
    if (providerForm.value.provider_type === 'bedrock' && field.key === 'region') {
        return 'e.g. us-east-1';
    }
    return field.description || '';
}

  function selectOption(option: any) {
    resetLiteLLM();
    if (option.type === 'new_provider') {
      selectedProvider.value = { type: 'new_provider', name: 'New Provider' } as any;
      providerForm.value = { name: '', provider_type: '', credentials: {}, models: [] } as any;
      customModels.value = [];
      showBaseUrlNew.value = false;
    } else {
      selectedProvider.value = option;
    }
  }

  function goBackToProviderList() {
    resetLiteLLM();
    selectedProvider.value = null;
    providerForm.value = { name: '', provider_type: '', credentials: {} } as any;
    customModels.value = [];
    existingProviderCustomModels.value = [];
    showDangerZone.value = false;
    showBaseUrl.value = false;
    showBaseUrlNew.value = false;
    resetHeaderRows();
  }

const isNewProviderSelected = computed(() => {
    return selectedProvider.value?.type === 'new_provider';
});

// A new LiteLLM provider is saved with the models ticked in the proxy's list
// (plus any hand-typed ones), so the button says how many and waits for one.
const newLiteLLMModelCount = computed(() => {
    const typed = customModels.value.filter(model => model.is_enabled && (model.model_id || '').trim()).map(model => model.model_id);
    return new Set([...litellmSelection.value.add, ...typed]).size;
});
const isNewLiteLLM = computed(() => isNewProviderSelected.value && isLiteLLM(providerForm.value.provider_type));
const submitLabel = computed(() => {
    if (isNewLiteLLM.value) return t('settings.llms.litellm.add', { count: newLiteLLMModelCount.value });
    return isNewProviderSelected.value ? 'Save Provider' : 'Update Provider';
});
const submitDisabled = computed(() => isNewLiteLLM.value && newLiteLLMModelCount.value === 0);

const showTestConnection = computed(() => {
    // New provider: show once a provider type has been picked
    if (isNewProviderSelected.value) {
        return !!providerForm.value.provider_type;
    }
    // Existing provider: show whenever a provider is selected for editing
    return !!selectedProvider.value && selectedProvider.value.type !== 'new_provider';
});

// fieldsForProvider moved above to include required keys

const filteredModels = computed<AvailableModel[]>(() => {
    const providerType = isNewProviderSelected.value
        ? providerForm.value.provider_type
        : selectedProvider.value?.type;
    return models.value.filter((model: AvailableModel) => model.provider_type === providerType);
});

const resetForm = () => {
    resetLiteLLM();
    selectedProvider.value = null;
    selectedModel.value = null;
    customModels.value = [];
    providerForm.value = {
        name: '',
        provider_type: '',
        credentials: {}
    };
    showDangerZone.value = false;
    resetHeaderRows();
    // Reset any selected models
    models.value.forEach((model: any) => {
        model.selected = false;
        model.is_enabled = false;
    });
};

watch(providerModalOpen, (newValue) => {
    if (!newValue) {
        resetForm();
    }
    if (newValue && !props.editProviderId && props.startWithNew) {
        selectOption({ type: 'new_provider' });
    }
    if (newValue && props.editProviderId) {
        // Select provider for editing
        const provider = (organizationProviders.value || []).find((p: OrgProvider) => p.id === props.editProviderId);
        if (provider) {
            selectedProvider.value = {
                ...provider,
                type: provider.provider_type
            };
            showDangerZone.value = false;
            existingProviderCustomModels.value = [];
            // Initialize credentials container and base_url toggle for OpenAI
            if (!selectedProvider.value.credentials) {
                selectedProvider.value.credentials = { api_key: null } as any;
            }
            if ((selectedProvider.value.provider_type === 'openai' || selectedProvider.value.type === 'openai')) {
                // Hydrate base_url from additional_config if present
                const existingBaseUrl = selectedProvider.value.additional_config?.base_url;
                if (existingBaseUrl && (!selectedProvider.value.credentials.base_url || selectedProvider.value.credentials.base_url === '')) {
                    (selectedProvider.value.credentials as any).base_url = existingBaseUrl;
                }
                if (selectedProvider.value.credentials.base_url === undefined) {
                    (selectedProvider.value.credentials as any).base_url = null;
                }
                showBaseUrl.value = !!selectedProvider.value.credentials.base_url;
            } else {
                showBaseUrl.value = false;
            }
            // Hydrate Azure endpoint_url for edit
            if ((selectedProvider.value.provider_type === 'azure' || selectedProvider.value.type === 'azure')) {
                const existingEndpoint = selectedProvider.value.additional_config?.endpoint_url;
                if (existingEndpoint && (!selectedProvider.value.credentials.endpoint_url || selectedProvider.value.credentials.endpoint_url === '')) {
                    (selectedProvider.value.credentials as any).endpoint_url = existingEndpoint;
                }
                if (selectedProvider.value.credentials.endpoint_url === undefined) {
                    (selectedProvider.value.credentials as any).endpoint_url = null;
                }
            }
            // Hydrate Custom base_url and verify_ssl for edit
            if (isOpenAICompatible(selectedProvider.value.provider_type || selectedProvider.value.type)) {
                const existingBaseUrl = selectedProvider.value.additional_config?.base_url;
                if (existingBaseUrl && (!selectedProvider.value.credentials.base_url || selectedProvider.value.credentials.base_url === '')) {
                    (selectedProvider.value.credentials as any).base_url = existingBaseUrl;
                }
                if (selectedProvider.value.credentials.base_url === undefined) {
                    (selectedProvider.value.credentials as any).base_url = null;
                }
                const existingVerifySsl = selectedProvider.value.additional_config?.verify_ssl;
                (selectedProvider.value.credentials as any).verify_ssl = existingVerifySsl !== undefined ? existingVerifySsl : true;
            }
            // Hydrate Bedrock region and auth_mode for edit
            if ((selectedProvider.value.provider_type === 'bedrock' || selectedProvider.value.type === 'bedrock')) {
                const cfg = selectedProvider.value.additional_config || {};
                if (cfg.region) (selectedProvider.value.credentials as any).region = cfg.region;
                (selectedProvider.value.credentials as any).auth_mode = cfg.auth_mode || 'iam';
                // Role settings are configuration and shown as saved; the session
                // token is a secret, so blank means "keep the stored token".
                (selectedProvider.value.credentials as any).role_arn = cfg.role_arn || '';
                (selectedProvider.value.credentials as any).external_id = cfg.external_id || '';
                (selectedProvider.value.credentials as any).role_session_name = cfg.role_session_name || '';
                (selectedProvider.value.credentials as any).aws_session_token = null;
                if (cfg.auth_mode === 'access_keys') {
                    (selectedProvider.value.credentials as any).aws_access_key_id = null;
                    (selectedProvider.value.credentials as any).aws_secret_access_key = null;
                } else if (cfg.auth_mode !== 'api_key') {
                    (selectedProvider.value.credentials as any).api_key = null;
                }
            }
            // Hydrate Vertex project/location/auth_mode for edit. The key JSON is
            // left blank on purpose: blank means "keep the stored key".
            if ((selectedProvider.value.provider_type === 'vertex' || selectedProvider.value.type === 'vertex')) {
                const vcfg = selectedProvider.value.additional_config || {};
                if (vcfg.project_id) (selectedProvider.value.credentials as any).project_id = vcfg.project_id;
                (selectedProvider.value.credentials as any).location = vcfg.location || 'global';
                (selectedProvider.value.credentials as any).auth_mode = vcfg.auth_mode || 'adc';
                (selectedProvider.value.credentials as any).service_account_json = null;
            }
        }
    }
});

watch(() => props.editProviderId, (newId) => {
    if (providerModalOpen.value && newId) {
        const provider = (organizationProviders.value || []).find((p: OrgProvider) => p.id === newId);
        if (provider) {
            selectedProvider.value = {
                ...provider,
                type: provider.provider_type
            };
            showDangerZone.value = false;
            existingProviderCustomModels.value = [];
            if (!selectedProvider.value.credentials) {
                selectedProvider.value.credentials = { api_key: null } as any;
            }
            if ((selectedProvider.value.provider_type === 'openai' || selectedProvider.value.type === 'openai')) {
                const existingBaseUrl = selectedProvider.value.additional_config?.base_url;
                if (existingBaseUrl && (!selectedProvider.value.credentials.base_url || selectedProvider.value.credentials.base_url === '')) {
                    (selectedProvider.value.credentials as any).base_url = existingBaseUrl;
                }
                if (selectedProvider.value.credentials.base_url === undefined) {
                    (selectedProvider.value.credentials as any).base_url = null;
                }
                showBaseUrl.value = !!selectedProvider.value.credentials.base_url;
            } else {
                showBaseUrl.value = false;
            }
            // Hydrate Azure endpoint_url for edit
            if ((selectedProvider.value.provider_type === 'azure' || selectedProvider.value.type === 'azure')) {
                const existingEndpoint = selectedProvider.value.additional_config?.endpoint_url;
                if (existingEndpoint && (!selectedProvider.value.credentials.endpoint_url || selectedProvider.value.credentials.endpoint_url === '')) {
                    (selectedProvider.value.credentials as any).endpoint_url = existingEndpoint;
                }
                if (selectedProvider.value.credentials.endpoint_url === undefined) {
                    (selectedProvider.value.credentials as any).endpoint_url = null;
                }
            }
            // Hydrate Custom base_url and verify_ssl for edit
            if (isOpenAICompatible(selectedProvider.value.provider_type || selectedProvider.value.type)) {
                const existingBaseUrl = selectedProvider.value.additional_config?.base_url;
                if (existingBaseUrl && (!selectedProvider.value.credentials.base_url || selectedProvider.value.credentials.base_url === '')) {
                    (selectedProvider.value.credentials as any).base_url = existingBaseUrl;
                }
                if (selectedProvider.value.credentials.base_url === undefined) {
                    (selectedProvider.value.credentials as any).base_url = null;
                }
                const existingVerifySsl = selectedProvider.value.additional_config?.verify_ssl;
                (selectedProvider.value.credentials as any).verify_ssl = existingVerifySsl !== undefined ? existingVerifySsl : true;
            }
            // Hydrate Bedrock region and auth_mode for edit
            if ((selectedProvider.value.provider_type === 'bedrock' || selectedProvider.value.type === 'bedrock')) {
                const cfg = selectedProvider.value.additional_config || {};
                if (cfg.region) (selectedProvider.value.credentials as any).region = cfg.region;
                (selectedProvider.value.credentials as any).auth_mode = cfg.auth_mode || 'iam';
                // Role settings are configuration and shown as saved; the session
                // token is a secret, so blank means "keep the stored token".
                (selectedProvider.value.credentials as any).role_arn = cfg.role_arn || '';
                (selectedProvider.value.credentials as any).external_id = cfg.external_id || '';
                (selectedProvider.value.credentials as any).role_session_name = cfg.role_session_name || '';
                (selectedProvider.value.credentials as any).aws_session_token = null;
                if (cfg.auth_mode === 'access_keys') {
                    (selectedProvider.value.credentials as any).aws_access_key_id = null;
                    (selectedProvider.value.credentials as any).aws_secret_access_key = null;
                } else if (cfg.auth_mode !== 'api_key') {
                    (selectedProvider.value.credentials as any).api_key = null;
                }
            }
            // Hydrate Vertex project/location/auth_mode for edit. The key JSON is
            // left blank on purpose: blank means "keep the stored key".
            if ((selectedProvider.value.provider_type === 'vertex' || selectedProvider.value.type === 'vertex')) {
                const vcfg = selectedProvider.value.additional_config || {};
                if (vcfg.project_id) (selectedProvider.value.credentials as any).project_id = vcfg.project_id;
                (selectedProvider.value.credentials as any).location = vcfg.location || 'global';
                (selectedProvider.value.credentials as any).auth_mode = vcfg.auth_mode || 'adc';
                (selectedProvider.value.credentials as any).service_account_json = null;
            }
        }
    }
});

// Bedrock: External ID and session name belong to the role, and API key auth
// never assumes one. Blank what the form hides so it isn't submitted (the
// backend drops it too).
function clearHiddenBedrockRoleFields(creds: Record<string, any> | undefined) {
    if (!creds) return;
    if (creds.auth_mode === 'api_key') creds.role_arn = '';
    if (!creds.role_arn) {
        creds.external_id = '';
        creds.role_session_name = '';
    }
}
watch(() => [selectedProvider.value?.credentials?.auth_mode, selectedProvider.value?.credentials?.role_arn],
    () => clearHiddenBedrockRoleFields(selectedProvider.value?.credentials));
watch(() => [providerForm.value.credentials?.auth_mode, providerForm.value.credentials?.role_arn],
    () => clearHiddenBedrockRoleFields(providerForm.value.credentials));

// When creating a new provider and choosing a type, default-enable all preset models for that provider.
watch(() => providerForm.value.provider_type, (providerType: string) => {
    if (isNewProviderSelected.value && providerType) {
        models.value
            .filter((m: AvailableModel) => m.provider_type === providerType)
            .forEach((m: AvailableModel) => { m.is_enabled = true; });
        // Default verify_ssl to true for new custom providers
        if (isOpenAICompatible(providerType)) {
            providerForm.value.credentials.verify_ssl = true;
        }
        resetLiteLLM();
        // Default Azure auth to API key for new providers
        if (providerType === 'azure' && !providerForm.value.credentials.auth_mode) {
            providerForm.value.credentials.auth_mode = 'api_key';
        }
        // A new provider starts with no custom headers
        resetHeaderRows();
    }
    // Reset base URL toggle for new provider on provider type changes
    if (isNewProviderSelected.value) {
        if (providerType === 'openai') {
            showBaseUrlNew.value = false;
            // ensure we don't carry over base_url unless toggled on
            if (providerForm.value.credentials && 'base_url' in providerForm.value.credentials) {
                delete (providerForm.value.credentials as any).base_url;
            }
        } else {
            showBaseUrlNew.value = false;
            if (providerForm.value.credentials && 'base_url' in providerForm.value.credentials) {
                delete (providerForm.value.credentials as any).base_url;
            }
        }
    }
});

async function createProvider() {
    // Fold the header editor rows into the credentials payload
    serializeHeaderConfig(providerForm.value.credentials);
    // Gather selected preset models
    const selectedPresetModels = models.value
        .filter((model: AvailableModel) => model.provider_type === providerForm.value.provider_type && !!model.is_enabled)
        .map((model: AvailableModel) => ({
            model_id: model.model_id,
            name: model.name,
            is_custom: false,
            is_enabled: true,
            is_preset: true,
            supports_vision: !!model.supports_vision,
            // Only send an explicit override when the admin toggled vision for this model.
            supports_vision_override: model.supports_vision_override ?? null,
            // Likewise for the context window: only an edited size becomes an override.
            context_window_tokens_override: model.context_window_tokens_override ?? null
        }));

    // Gather selected custom models
    const selectedCustomModels = customModels.value
        .filter(model => model.is_enabled)
        .map(model => ({
            model_id: model.model_id,
            // Admin-supplied display label; blank falls back to the model_id.
            name: model.name?.trim() || model.model_id,
            is_custom: true,
            is_enabled: true,
            is_preset: false,
            supports_vision: !!model.supports_vision,
            supports_vision_override: !!model.supports_vision,
            context_window_tokens: model.context_window_tokens || null,
            context_window_tokens_override: model.context_window_tokens || null
        }));

    // Models ticked in the LiteLLM list: the server reads their facts from the proxy.
    const typedIds = new Set(selectedCustomModels.map(model => model.model_id));
    const selectedProxyModels = isLiteLLM(providerForm.value.provider_type)
        ? litellmSelection.value.add
            .filter(modelId => !typedIds.has(modelId))
            .map(modelId => ({ model_id: modelId, name: modelId, is_custom: true, is_enabled: true, is_preset: false }))
        : [];

    // Combine all selected models
    providerForm.value.models = [...selectedPresetModels, ...selectedCustomModels, ...selectedProxyModels];

    const response = await useMyFetch('/api/llm/providers', {
        method: 'POST',
        body: providerForm.value
    }).then(async response => {
        if (response.status.value === 'success') {
            // Refresh providers list so future edits reflect latest data
            const orgProvidersRes = await useMyFetch('/api/llm/providers');
            organizationProviders.value = (orgProvidersRes.data.value as unknown as OrgProvider[]) || [];
            resetForm();
            providerModalOpen.value = false;
            toast.add({
                title: 'Success',
                description: `Provider ${providerForm.value.name} added successfully`,
                color: 'green'
            });
        }
        else {
            const errAny = (response.error as any)
            const err = (errAny && (errAny.value || errAny)) || {}
            const detail = err?.data?.detail || err?.data?.message || err?.message || 'Request failed'
            toast.add({ title: 'Error', description: String(detail), color: 'red' });
        }
    });
}

async function updateProvider() {
    // Prepare new custom models for creation (no ID means create new)
    const newCustomModels = existingProviderCustomModels.value
        .filter((model: CustomModelDraft) => model.is_enabled && model.model_id.trim() !== '')
        .map((model: CustomModelDraft) => ({
            // No id field - this signals to backend to create new model
            model_id: model.model_id,
            name: model.name?.trim() || model.model_id,
            is_custom: true,
            is_enabled: true,
            is_preset: false,
            supports_vision: !!model.supports_vision,
            supports_vision_override: !!model.supports_vision,
            context_window_tokens: model.context_window_tokens || null,
            context_window_tokens_override: model.context_window_tokens || null
        }));

    // Existing models keep their IDs for updates
    if (!selectedProvider.value) return;
    const existingModels = selectedProvider.value.models.map((model: any) => ({
        id: model.id, // Keep existing ID for updates
        model_id: model.model_id,
        name: model.name,
        is_custom: model.is_custom,
        is_enabled: model.is_enabled,
        is_preset: model.is_preset,
        supports_vision: !!model.supports_vision,
        // Preserve any existing override; onVisionChange sets it when the admin toggles vision.
        supports_vision_override: model.supports_vision_override ?? null,
        context_window_tokens: model.context_window_tokens ?? null,
        // Same: onContextWindowChange records an override when the admin edits the size.
        context_window_tokens_override: model.context_window_tokens_override ?? null
    }));

    // Fold the header editor rows into the credentials payload
    if (selectedProvider.value?.credentials) {
        serializeHeaderConfig(selectedProvider.value.credentials);
    }

    // Prepare update payload with existing models + new custom models
    const updatePayload = {
        name: selectedProvider.value?.name,
        provider_type: selectedProvider.value?.provider_type,
        credentials: selectedProvider.value?.credentials,
        models: [...existingModels, ...newCustomModels]
    };

    // Update selectedProvider with new models
    const response = await useMyFetch(`/api/llm/providers/${selectedProvider.value?.id}`, {
        method: 'PUT',
        body: updatePayload
    }).then(async response => {
        if (response.status.value === 'success') {
            // The save above already happened: a failed model sync is reported
            // on its own and the dialog still closes on the saved provider.
            const keptDefaults = await syncLiteLLMSelection();
            if (keptDefaults?.length) {
                toast.add({ title: t('settings.llms.litellm.keptDefaults', { models: keptDefaults.join(', ') }), color: 'amber' });
            }
            // Refresh providers list to ensure additional_config updates are reflected
            const orgProvidersRes = await useMyFetch('/api/llm/providers');
            organizationProviders.value = (orgProvidersRes.data.value as unknown as OrgProvider[]) || [];
            resetForm();
            providerModalOpen.value = false;
            toast.add({
                title: 'Success',
                description: `Provider updated successfully`,
                color: 'green'
            });
        }
        else {
            const errAny = (response.error as any)
            const err = (errAny && (errAny.value || errAny)) || {}
            const detail = err?.data?.detail || err?.data?.message || err?.message || 'Request failed'
            toast.add({ title: 'Error', description: String(detail), color: 'red' });
        }
    });
}

watch(selectedProvider, (newValue) => {
    // Reset showDangerZone when switching providers
    showDangerZone.value = false;

    if (newValue && newValue?.type !== 'new_provider') {
        // Initialize credentials if null
        if (!newValue.credentials) {
            newValue.credentials = { api_key: null } as any;
        }
        // Ensure base_url field exists for OpenAI so users can set/clear it
        if ((newValue.provider_type === 'openai' || newValue.type === 'openai')) {
            const existingBaseUrl = (newValue as any)?.additional_config?.base_url;
            if (existingBaseUrl && (!newValue.credentials.base_url || newValue.credentials.base_url === '')) {
                (newValue.credentials as any).base_url = existingBaseUrl;
            }
            if (newValue.credentials.base_url === undefined) {
                (newValue.credentials as any).base_url = null;
            }
            showBaseUrl.value = !!newValue.credentials.base_url;
        } else {
            showBaseUrl.value = false;
        }
        // Ensure endpoint_url field exists for Azure so users can view/update it
        if ((newValue.provider_type === 'azure' || newValue.type === 'azure')) {
            const existingEndpoint = (newValue as any)?.additional_config?.endpoint_url;
            if (existingEndpoint && (!newValue.credentials.endpoint_url || newValue.credentials.endpoint_url === '')) {
                (newValue.credentials as any).endpoint_url = existingEndpoint;
            }
            if (newValue.credentials.endpoint_url === undefined) {
                (newValue.credentials as any).endpoint_url = null;
            }
        }
        // Ensure Vertex fields exist so the edit form renders stored values
        if ((newValue.provider_type === 'vertex' || newValue.type === 'vertex')) {
            const cfg = (newValue as any)?.additional_config || {};
            if (cfg.project_id) (newValue.credentials as any).project_id = cfg.project_id;
            (newValue.credentials as any).location = cfg.location || 'global';
            (newValue.credentials as any).auth_mode = cfg.auth_mode || 'adc';
            (newValue.credentials as any).service_account_json = null;
        }
        // Hydrate the native web-search opt-in from additional_config (OpenAI/Azure)
        if ((newValue.provider_type === 'openai' || newValue.type === 'openai' || newValue.provider_type === 'azure' || newValue.type === 'azure')) {
            (newValue.credentials as any).enable_web_search = !!(newValue as any)?.additional_config?.enable_web_search;
        }
        // Hydrate the Azure / Custom Responses-API opt-in from additional_config
        if ((newValue.provider_type === 'azure' || newValue.type === 'azure' || isOpenAICompatible(newValue.provider_type || newValue.type))) {
            (newValue.credentials as any).use_responses_api = !!(newValue as any)?.additional_config?.use_responses_api;
        }
        // Ensure base_url and verify_ssl fields exist for Custom so users can view/update them
        if (isOpenAICompatible(newValue.provider_type || newValue.type)) {
            const existingBaseUrl = (newValue as any)?.additional_config?.base_url;
            if (existingBaseUrl && (!newValue.credentials.base_url || newValue.credentials.base_url === '')) {
                (newValue.credentials as any).base_url = existingBaseUrl;
            }
            if (newValue.credentials.base_url === undefined) {
                (newValue.credentials as any).base_url = null;
            }
            const existingVerifySsl = (newValue as any)?.additional_config?.verify_ssl;
            (newValue.credentials as any).verify_ssl = existingVerifySsl !== undefined ? existingVerifySsl : true;
        }
        // Hydrate Bedrock region and auth_mode
        if ((newValue.provider_type === 'bedrock' || newValue.type === 'bedrock')) {
            const cfg = (newValue as any)?.additional_config || {};
            if (cfg.region) (newValue.credentials as any).region = cfg.region;
            (newValue.credentials as any).auth_mode = cfg.auth_mode || 'iam';
            if (cfg.auth_mode === 'access_keys') {
                (newValue.credentials as any).aws_access_key_id = null;
                (newValue.credentials as any).aws_secret_access_key = null;
            } else if (cfg.auth_mode !== 'api_key') {
                (newValue.credentials as any).api_key = null;
            }
        }
        // Hydrate Azure auth mode + Entra service-principal identifiers
        if ((newValue.provider_type === 'azure' || newValue.type === 'azure')) {
            const cfg = (newValue as any)?.additional_config || {};
            (newValue.credentials as any).auth_mode = cfg.auth_mode || 'api_key';
            (newValue.credentials as any).tenant_id = cfg.tenant_id || null;
            (newValue.credentials as any).client_id = cfg.client_id || null;
            (newValue.credentials as any).client_secret = null;
        }
        // Hydrate custom headers + identity forwarding rows (all providers)
        hydrateHeaderRows((newValue as any)?.additional_config);
        providerForm.value = {
            name: '',
            provider_type: '',
            credentials: {}
        };
    }
});

async function deleteProvider(providerId: string) {
    if (confirm('Are you sure you want to delete this provider? This action cannot be undone.')) {
        try {
            const response = await useMyFetch(`/api/llm/providers/${providerId}`, {
                method: 'DELETE'
            });

            if (response.status.value === 'success') {
                resetForm();
                providerModalOpen.value = false;
                toast.add({
                    title: 'Success',
                    description: 'Provider deleted successfully',
                    color: 'green'
                });
                // Refresh the providers list
                const orgProvidersRes = await useMyFetch('/api/llm/providers');
                organizationProviders.value = (orgProvidersRes.data.value as unknown as OrgProvider[]) || [];
            } else {
                toast.add({
                    title: 'Error',
                    description: 'Failed to delete provider that has a default model',
                    color: 'red'
                });
            }
        } catch (error) {
            toast.add({
                title: 'Error',
                description: 'Failed to delete provider',
                color: 'red'
            });
        }
    }
}

function addCustomModel() {
    customModels.value.push({
        model_id: '',
        name: '',
        is_enabled: true,
        supports_vision: false,
        context_window_tokens: null
    });
}

function removeCustomModel(index: number) {
    customModels.value.splice(index, 1);
}

function addExistingProviderCustomModel() {
    existingProviderCustomModels.value.push({
        model_id: '',
        name: '',
        is_enabled: true,
        supports_vision: false,
        context_window_tokens: null
    });
}

function removeExistingProviderCustomModel(index: number) {
    existingProviderCustomModels.value.splice(index, 1);
}

function removeExistingCustomModel(modelId: string) {
    if (confirm('Are you sure you want to remove this custom model?')) {
        selectedProvider.value!.models = selectedProvider.value!.models.filter((model: any) => model.id !== modelId);
    }
}

function toggleBaseUrl() {
    showBaseUrl.value = !showBaseUrl.value;
    if (!showBaseUrl.value && selectedProvider.value && selectedProvider.value.credentials) {
        // Clear to signal backend to use default
        (selectedProvider.value.credentials as any).base_url = '';
    }
}

function toggleBaseUrlNewProvider() {
    showBaseUrlNew.value = !showBaseUrlNew.value;
    if (!showBaseUrlNew.value) {
        if ('base_url' in providerForm.value.credentials) {
            delete (providerForm.value.credentials as any).base_url;
        }
    } else {
        if (providerForm.value.credentials.base_url === undefined) {
            (providerForm.value.credentials as any).base_url = '';
        }
    }
}

async function testConnection() {
    try {
        isTestingConnection.value = true;
        // Fold the header editor rows into whichever credentials the test uses
        if (selectedProvider.value && selectedProvider.value.type !== 'new_provider' && selectedProvider.value.credentials) {
            serializeHeaderConfig(selectedProvider.value.credentials);
        } else {
            serializeHeaderConfig(providerForm.value.credentials);
        }
        // Build payload from either existing-selected provider (edit mode) or new form
        let payload: any;
        if (selectedProvider.value && selectedProvider.value.type !== 'new_provider') {
            // Use selectedProvider fields
            const modelsPayload = (selectedProvider.value.models || []).map((m: any) => ({
                id: m.id,
                name: m.name,
                model_id: m.model_id,
                is_preset: m.is_preset,
                is_custom: m.is_custom,
                is_enabled: m.is_enabled,
                is_default: m.is_default
            }));

            payload = {
                provider_id: selectedProvider.value.id,
                name: selectedProvider.value.name,
                provider_type: selectedProvider.value.provider_type || selectedProvider.value.type,
                credentials: selectedProvider.value.credentials || {},
                models: modelsPayload
            };
        } else {
            // Build from new provider form + selected models in UI
            const selectedPresetModels = models.value
                .filter((model: any) => model.provider_type === providerForm.value.provider_type && !!model.is_enabled)
                .map((model: any) => ({
                    model_id: model.model_id,
                    name: model.name,
                    is_custom: false,
                    is_enabled: true,
                    is_preset: true
                }));
            const selectedCustomModelsPayload = customModels.value
                .filter(model => model.is_enabled && model.model_id.trim() !== '')
                .map(model => ({
                    model_id: model.model_id,
                    name: model.model_id,
                    is_custom: true,
                    is_enabled: true,
                    is_preset: false
                }));

            payload = {
                name: providerForm.value.name || `${providerForm.value.provider_type} (temp)` ,
                provider_type: providerForm.value.provider_type,
                credentials: providerForm.value.credentials,
                models: [...selectedPresetModels, ...selectedCustomModelsPayload]
            };
        }

        const res = await useMyFetch('/api/llm/test_connection', {
            method: 'POST',
            body: payload
        });
        if (res.status.value === 'success') {
            const data = (res.data as any)?.value as any;
            const ok = data?.success;
            toast.add({
                title: ok ? 'Connection successful' : 'Connection failed',
                description: data?.message || (ok ? 'Connected' : 'No response'),
                color: ok ? 'green' : 'red'
            });
        } else {
            const errAny = (res.error as any)
            const err = (errAny && (errAny.value || errAny)) || {}
            const detail = err?.data?.detail || err?.data?.message || err?.message || 'Request failed'
            toast.add({ title: 'Error', description: String(detail), color: 'red' });
        }
    } catch (e: any) {
        toast.add({ title: 'Error', description: String(e?.message || e), color: 'red' });
    } finally {
        isTestingConnection.value = false;
    }
}
</script>
