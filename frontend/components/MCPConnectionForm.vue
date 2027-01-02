<template>
  <div>
    <!-- Use existing connection (create mode only) -->
    <div v-if="!isEditMode && existingConnections.length > 0" class="mb-4">
      <label class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">{{ $t('settings.mcpModal.useExistingLabel') }}</label>
      <USelectMenu
        v-model="selectedExisting"
        :options="existingConnectionOptions"
        option-attribute="name"
        :placeholder="$t('settings.mcpModal.selectExistingPlaceholder')"
        size="sm"
        class="w-full"
      />
      <div v-if="!selectedExistingId && canCreate" class="relative my-4">
        <div class="absolute inset-0 flex items-center"><div class="w-full border-t border-gray-200 dark:border-gray-700" /></div>
        <div class="relative flex justify-center"><span class="bg-white dark:bg-gray-900 px-2 text-xs text-ink-muted">{{ $t('settings.mcpModal.orCreateNew') }}</span></div>
      </div>
    </div>

    <form @submit.prevent="handleSubmit" class="space-y-4">
      <template v-if="!selectedExistingId && canCreate">
        <!-- Connector header: description + example tools, as clean text (no box). -->
        <div v-if="presetDescription || sampleTools.length" class="-mt-2 space-y-2">
          <p v-if="presetDescription" class="text-sm text-gray-500 dark:text-gray-400">{{ presetDescription }}</p>
          <div v-if="sampleTools.length">
            <div class="text-2xs uppercase tracking-wide text-ink-muted mb-1">{{ $t('data.exampleTools') }}</div>
            <div class="flex flex-wrap gap-1 items-center">
              <span v-for="tool in sampleTools.slice(0, 8)" :key="tool" class="text-2xs font-mono px-1.5 py-0.5 rounded bg-gray-50 dark:bg-gray-800 border border-gray-200 dark:border-gray-700 text-gray-600 dark:text-gray-300">{{ tool }}</span>
              <span v-if="sampleTools.length > 8" class="text-2xs text-ink-muted">+{{ sampleTools.length - 8 }}</span>
            </div>
            <p class="mt-1 text-2xs text-ink-muted">{{ $t('data.toolsDiscoveredHint') }}</p>
          </div>
        </div>

        <h4 class="connection-heading">{{ $t('data.formSectionConnection') }}</h4>
        <div>
          <label class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">{{ $t('settings.mcpModal.nameLabel') }}</label>
          <input v-model="form.name" type="text" data-test="mcp-name" :placeholder="$t('settings.mcpModal.namePlaceholder')" class="w-full border border-gray-300 dark:border-gray-600 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-1 focus:ring-blue-500" />
        </div>

        <!-- Server URL + Transport are shown inline only for a custom (non-preset)
             MCP URL. For a known preset they live under Advanced (below). -->
        <template v-if="!isPreset">
          <div>
            <label class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">{{ $t('settings.mcpModal.urlLabel') }}</label>
            <input v-model="form.server_url" type="text" data-test="mcp-url" :placeholder="$t('settings.mcpModal.urlPlaceholder')" class="w-full border border-gray-300 dark:border-gray-600 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-1 focus:ring-blue-500" />
          </div>
          <div>
            <label class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">{{ $t('settings.mcpModal.transportLabel') }}</label>
            <select v-model="form.transport" data-test="mcp-transport" class="bg-white dark:bg-gray-900 w-full border border-gray-300 dark:border-gray-600 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-1 focus:ring-blue-500">
              <option value="sse">{{ $t('settings.mcpModal.transportSse') }}</option>
              <option value="streamable_http">{{ $t('settings.mcpModal.transportHttp') }}</option>
            </select>
          </div>
        </template>

        <h4 class="connection-heading connection-divided">{{ $t('data.formSectionSignIn') }}</h4>
        <SetupGuide v-if="presetSpec?.key" :type="presetSpec.key" :steps="presetSpec.setup_guide" :default-open="!isEditMode" />
        <div>
          <label class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">{{ $t('settings.mcpModal.authLabel') }}</label>
          <select v-model="form.auth_type" class="bg-white dark:bg-gray-900 w-full border border-gray-300 dark:border-gray-600 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-1 focus:ring-blue-500">
            <option v-if="authAllowed('none')" value="none">{{ $t('settings.mcpModal.authNone') }}</option>
            <option v-if="authAllowed('bearer')" value="bearer">{{ $t('settings.mcpModal.authBearer') }}</option>
            <option v-if="authAllowed('api_key')" value="api_key">{{ $t('settings.mcpModal.authApiKey') }}</option>
            <option v-if="authAllowed('basic')" value="basic">{{ $t('settings.mcpModal.authBasic') }}</option>
            <option v-if="authAllowed('dcr')" value="dcr">{{ $t('data.mcpAuthDcr') }}</option>
            <option v-if="authAllowed('oauth_app')" value="oauth_app">{{ $t('data.mcpAuthOauthApp') }}</option>
          </select>
        </div>

        <div v-if="form.auth_type === 'dcr'" class="space-y-3">
          <div class="text-xs text-gray-600 dark:text-gray-400 border border-gray-200 dark:border-gray-700 rounded-md p-3 bg-gray-50 dark:bg-gray-900">
            {{ $t('data.mcpDcrHintA') }} <strong>{{ $t('data.mcpDcrHintB') }}</strong>
          </div>
          <!-- Scopes are discovered from the server (its 401 challenge, then its
               resource metadata). The field is an override for servers whose
               metadata is wrong or missing; Verify shows what was detected. -->
          <div>
            <label class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">{{ $t('data.mcpDcrScopesLabel') }}</label>
            <input v-model="form.scopes" type="text" data-test="mcp-dcr-scopes" :placeholder="detectedScopes || $t('data.mcpDcrScopesPlaceholder')" class="w-full border border-gray-300 dark:border-gray-600 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-1 focus:ring-blue-500" />
            <p v-if="detectedScopes" class="mt-1 text-2xs text-gray-500 dark:text-gray-400" data-test="mcp-dcr-detected">
              {{ $t('data.mcpDcrDetectedScopes', { scopes: detectedScopes }) }}<template v-if="scopesSourceLabel"> · {{ scopesSourceLabel }}</template>
            </p>
            <p v-else-if="scopesSource === 'none'" class="mt-1 text-2xs text-gray-500 dark:text-gray-400" data-test="mcp-dcr-detected">
              {{ $t('data.mcpDcrDetectedNone') }}
            </p>
            <p v-else class="mt-1 text-2xs text-gray-500 dark:text-gray-400">{{ $t('data.mcpDcrScopesHint') }}</p>
          </div>
        </div>

        <div v-if="form.auth_type === 'bearer'">
          <label class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">{{ $t('settings.mcpModal.bearerLabel') }}</label>
          <input v-model="form.token" type="password" :placeholder="isEditMode ? $t('settings.mcpModal.unchanged') : $t('settings.mcpModal.bearerPlaceholder')" class="w-full border border-gray-300 dark:border-gray-600 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-1 focus:ring-blue-500" />
          <p class="mt-1 text-xs text-gray-500 dark:text-gray-400">{{ $t('data.mcpTokenSharedHint') }}</p>
        </div>

        <div v-if="form.auth_type === 'basic'" class="space-y-3" data-test="mcp-basic">
          <div>
            <label class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">{{ $t('settings.mcpModal.basicUsernameLabel') }}</label>
            <input v-model="form.username" type="text" autocomplete="off" data-test="mcp-basic-username" :placeholder="isEditMode ? $t('settings.mcpModal.unchanged') : $t('settings.mcpModal.basicUsernamePlaceholder')" class="w-full border border-gray-300 dark:border-gray-600 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-1 focus:ring-blue-500" />
          </div>
          <div>
            <label class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">{{ $t('settings.mcpModal.basicPasswordLabel') }}</label>
            <input v-model="form.password" type="password" autocomplete="new-password" data-test="mcp-basic-password" :placeholder="isEditMode ? $t('settings.mcpModal.unchanged') : $t('settings.mcpModal.basicPasswordPlaceholder')" class="w-full border border-gray-300 dark:border-gray-600 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-1 focus:ring-blue-500" />
          </div>
          <p class="text-xs text-gray-500 dark:text-gray-400">{{ $t('settings.mcpModal.basicHint') }}</p>
        </div>

        <div v-if="form.auth_type === 'api_key'" class="space-y-3">
          <div>
            <label class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">{{ $t('settings.mcpModal.apiKeyLabel') }}</label>
            <input v-model="form.api_key" type="password" :placeholder="isEditMode ? $t('settings.mcpModal.unchanged') : $t('settings.mcpModal.apiKeyPlaceholder')" class="w-full border border-gray-300 dark:border-gray-600 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-1 focus:ring-blue-500" />
          </div>
          <div>
            <label class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">{{ $t('settings.mcpModal.headerNameLabel') }}</label>
            <input v-model="form.api_key_header" type="text" placeholder="X-API-Key" class="w-full border border-gray-300 dark:border-gray-600 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-1 focus:ring-blue-500" />
          </div>
        </div>

        <div v-if="form.auth_type === 'oauth_app'" class="space-y-3">
          <p class="text-xs text-gray-600 dark:text-gray-400">
            {{ $t('data.mcpOauthAppHint') }}
            <template v-if="isPreset && hasOauthDefaults">{{ $t('data.mcpOauthPrefilledHint') }}</template>
          </p>
          <!-- Endpoints inline for a custom URL; presets keep them under Advanced. -->
          <template v-if="!isPreset">
            <div>
              <label class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">{{ $t('data.authorizeUrl') }}</label>
              <input v-model="form.authorize_url" type="text" placeholder="https://idp.example.com/oauth/authorize" class="w-full border border-gray-300 dark:border-gray-600 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-1 focus:ring-blue-500" />
            </div>
            <div>
              <label class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">{{ $t('data.tokenUrl') }}</label>
              <input v-model="form.token_url" type="text" placeholder="https://idp.example.com/oauth/token" class="w-full border border-gray-300 dark:border-gray-600 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-1 focus:ring-blue-500" />
            </div>
          </template>
          <div>
            <label class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">{{ $t('data.clientId') }}</label>
            <input v-model="form.client_id" type="text" class="w-full border border-gray-300 dark:border-gray-600 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-1 focus:ring-blue-500" />
          </div>
          <div>
            <label class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">{{ $t('data.clientSecret') }}</label>
            <input v-model="form.client_secret" type="password" :placeholder="isEditMode ? $t('settings.mcpModal.unchanged') : ''" class="w-full border border-gray-300 dark:border-gray-600 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-1 focus:ring-blue-500" />
          </div>
          <template v-if="!isPreset">
            <div>
              <label class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">{{ $t('data.scopes') }}</label>
              <input v-model="form.scopes" type="text" placeholder="openid, profile, offline_access" class="w-full border border-gray-300 dark:border-gray-600 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-1 focus:ring-blue-500" />
            </div>
            <div>
              <label class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">{{ $t('data.audienceOptional') }}</label>
              <input v-model="form.audience" type="text" placeholder="https://mcp.example.com" class="w-full border border-gray-300 dark:border-gray-600 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-1 focus:ring-blue-500" />
            </div>
          </template>
        </div>

        <!-- Advanced: prefilled endpoint fields (presets) + user-context
             forwarding. Collapsed by default. -->
        <div>
          <button type="button" data-test="mcp-advanced-toggle" @click="advancedOpen = !advancedOpen" class="flex items-center gap-1 text-xs font-medium text-gray-500 dark:text-gray-400 hover:text-gray-700 dark:hover:text-gray-200">
            <UIcon :name="advancedOpen ? 'i-heroicons-chevron-down' : 'i-heroicons-chevron-right'" class="w-3.5 h-3.5" />
            {{ $t('data.advanced') }}
          </button>
          <div v-if="advancedOpen" class="mt-2 space-y-4 border border-gray-200 dark:border-gray-700 rounded-md p-3 bg-gray-50 dark:bg-gray-900">
            <template v-if="isPreset">
              <p class="text-2xs text-ink-muted">{{ $t('data.mcpKnownEndpointsHint') }}</p>
              <div>
                <label class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">{{ $t('settings.mcpModal.urlLabel') }}</label>
                <input v-model="form.server_url" type="text" class="w-full border border-gray-300 dark:border-gray-600 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-1 focus:ring-blue-500" />
              </div>
              <div>
                <label class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">{{ $t('settings.mcpModal.transportLabel') }}</label>
                <select v-model="form.transport" class="bg-white dark:bg-gray-900 w-full border border-gray-300 dark:border-gray-600 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-1 focus:ring-blue-500">
                  <option value="sse">{{ $t('settings.mcpModal.transportSse') }}</option>
                  <option value="streamable_http">{{ $t('settings.mcpModal.transportHttp') }}</option>
                </select>
              </div>
              <template v-if="form.auth_type === 'oauth_app'">
                <div>
                  <label class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">{{ $t('data.authorizeUrl') }}</label>
                  <input v-model="form.authorize_url" type="text" class="w-full border border-gray-300 dark:border-gray-600 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-1 focus:ring-blue-500" />
                </div>
                <div>
                  <label class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">{{ $t('data.tokenUrl') }}</label>
                  <input v-model="form.token_url" type="text" class="w-full border border-gray-300 dark:border-gray-600 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-1 focus:ring-blue-500" />
                </div>
                <div>
                  <label class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">{{ $t('data.scopes') }}</label>
                  <input v-model="form.scopes" type="text" class="w-full border border-gray-300 dark:border-gray-600 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-1 focus:ring-blue-500" />
                </div>
                <div>
                  <label class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">{{ $t('data.audienceOptional') }}</label>
                  <input v-model="form.audience" type="text" placeholder="https://mcp.example.com" class="w-full border border-gray-300 dark:border-gray-600 rounded-md px-3 py-2 text-sm focus:outline-none focus:ring-1 focus:ring-blue-500" />
                </div>
              </template>
              <div class="border-t border-gray-200 dark:border-gray-700"></div>
            </template>

<!-- Verify SSL: custom server URLs only. A preset is a public SaaS
                 endpoint, which always verifies. -->
            <label v-if="!isPreset" class="flex items-start gap-2 cursor-pointer">
              <input type="checkbox" v-model="form.verify_ssl" data-test="mcp-verify-ssl" class="mt-0.5" />
              <span>
                <span class="block text-xs font-medium text-gray-700 dark:text-gray-300">{{ $t('data.verifySslLabel') }}</span>
                <span class="block text-2xs text-ink-muted">{{ $t('data.verifySslHint') }}</span>
              </span>
            </label>

            <!-- User context forwarding -->
            <div class="space-y-4" data-test="mcp-forwarding">
              <div>
                <div class="text-xs font-semibold text-gray-700 dark:text-gray-200">{{ $t('data.mcpForwardingTitle') }}</div>
                <p class="text-2xs text-ink-muted mt-0.5">{{ $t('data.mcpForwardingHint') }}</p>
              </div>

              <!-- Headers -->
              <div>
                <div class="text-2xs uppercase tracking-wide text-ink-muted mb-1.5">{{ $t('data.mcpHttpHeaders') }} <span class="normal-case tracking-normal">· {{ $t('data.mcpHttpHeadersHint') }}</span></div>
                <div class="space-y-2">
                  <!-- On a phone the name takes its own row; beside the source and its
                       key it shrank to 18px and the row ran past the panel. -->
                  <div v-for="(r, i) in headerRules" :key="'h'+i" class="flex flex-wrap sm:flex-nowrap items-center gap-1.5" :data-test="'header-row-'+i">
                    <input v-model="r.header" type="text" placeholder="Header-Name" data-test="header-name" class="w-full sm:w-auto sm:flex-1 min-w-0 border border-gray-300 dark:border-gray-600 rounded-md px-2 py-1.5 text-xs focus:outline-none focus:ring-1 focus:ring-blue-500" />
                    <span class="text-ink-muted text-xs inline-block rtl-flip">←</span>
                    <select v-model="r.kind" data-test="header-source" class="bg-white dark:bg-gray-900 border border-gray-300 dark:border-gray-600 rounded-md px-2 py-1.5 text-xs focus:outline-none focus:ring-1 focus:ring-blue-500">
                      <option v-for="s in SOURCE_KINDS" :key="s.value" :value="s.value">{{ s.label }}</option>
                    </select>
                    <input v-if="needsKey(r.kind)" v-model="r.key" :list="r.kind === 'membership.attr' ? 'mcp-attr-suggestions' : undefined" :placeholder="keyPlaceholder(r.kind)" data-test="header-key" class="w-28 border border-gray-300 dark:border-gray-600 rounded-md px-2 py-1.5 text-xs focus:outline-none focus:ring-1 focus:ring-blue-500" />
                    <button type="button" @click="headerRules.splice(i, 1)" class="text-ink-muted hover:text-red-500 px-1"><UIcon name="i-heroicons-x-mark" class="w-4 h-4" /></button>
                  </div>
                </div>
                <button type="button" data-test="add-header" @click="headerRules.push({ header: '', kind: 'user.email', key: '' })" class="mt-2 text-xs font-medium text-blue-600 hover:text-blue-800">{{ $t('data.addHeader') }}</button>
              </div>

              <!-- Metadata -->
              <div>
                <div class="text-2xs uppercase tracking-wide text-ink-muted mb-1.5">{{ $t('data.mcpToolMetadata') }} <span class="normal-case tracking-normal">· {{ $t('data.mcpToolMetadataHint', { key: metaArgKey }) }}</span></div>
                <div class="space-y-2">
                  <div v-for="(f, i) in metaFields" :key="'m'+i" class="flex flex-wrap sm:flex-nowrap items-center gap-1.5" :data-test="'meta-row-'+i">
                    <input v-model="f.name" type="text" placeholder="field name" data-test="meta-name" class="w-full sm:w-auto sm:flex-1 min-w-0 border border-gray-300 dark:border-gray-600 rounded-md px-2 py-1.5 text-xs focus:outline-none focus:ring-1 focus:ring-blue-500" />
                    <span class="text-ink-muted text-xs inline-block rtl-flip">←</span>
                    <select v-model="f.kind" data-test="meta-source" class="bg-white dark:bg-gray-900 border border-gray-300 dark:border-gray-600 rounded-md px-2 py-1.5 text-xs focus:outline-none focus:ring-1 focus:ring-blue-500">
                      <option v-for="s in SOURCE_KINDS" :key="s.value" :value="s.value">{{ s.label }}</option>
                    </select>
                    <input v-if="needsKey(f.kind)" v-model="f.key" :list="f.kind === 'membership.attr' ? 'mcp-attr-suggestions' : undefined" :placeholder="keyPlaceholder(f.kind)" data-test="meta-key" class="w-24 border border-gray-300 dark:border-gray-600 rounded-md px-2 py-1.5 text-xs focus:outline-none focus:ring-1 focus:ring-blue-500" />
                    <button type="button" data-test="meta-mode" @click="f.mode = f.mode === 'ai' ? 'locked' : 'ai'" :title="f.mode === 'ai' ? $t('data.mcpModeAiTip') : $t('data.mcpModeLockedTip')" :class="['text-2xs font-semibold rounded-md px-2 py-1.5 border whitespace-nowrap', f.mode === 'ai' ? 'text-blue-600 dark:text-blue-300 border-blue-200 bg-blue-50 dark:bg-blue-950' : 'text-gray-600 border-line-strong bg-gray-100 dark:bg-gray-800 dark:text-gray-300']">
                      {{ f.mode === 'ai' ? '✨ ' + $t('data.mcpModeAi') : '🔒 ' + $t('data.mcpModeLocked') }}
                    </button>
                    <button type="button" @click="metaFields.splice(i, 1)" class="text-ink-muted hover:text-red-500 px-1"><UIcon name="i-heroicons-x-mark" class="w-4 h-4" /></button>
                  </div>
                </div>
                <button type="button" data-test="add-meta" @click="metaFields.push({ name: '', kind: 'user.email', key: '', mode: 'locked', on_missing: 'empty' })" class="mt-2 text-xs font-medium text-blue-600 hover:text-blue-800">{{ $t('data.mcpAddMetaField') }}</button>

                <!-- Dynamic params: allow-list {key: default} of the per-question
                     values the caller sends as prompt.metadata (a row above wins). -->
                <div class="mt-3" data-test="dyn-params">
                  <label class="flex items-center gap-2 text-xs font-medium text-gray-700 dark:text-gray-200">
                    <UToggle v-model="dynEnabled" data-test="dyn-params-toggle" />
                    {{ $t('data.mcpDynamicParams') }}
                  </label>
                  <template v-if="dynEnabled">
                    <p class="text-2xs text-ink-muted mt-1.5">
                      {{ $t('data.mcpDynamicParamsHint', { key: metaArgKey }) }}
                      <code dir="ltr" class="font-mono">prompt.metadata</code>
                    </p>
                    <textarea
                      v-model="dynText"
                      rows="5"
                      dir="ltr"
                      spellcheck="false"
                      :placeholder="DYN_PLACEHOLDER"
                      data-test="dyn-params-json"
                      :class="['mt-1.5 w-full font-mono border rounded-md px-2 py-1.5 text-xs focus:outline-none focus:ring-1 focus:ring-blue-500', dynError ? 'border-red-400' : 'border-gray-300 dark:border-gray-600']"
                    />
                    <p v-if="dynError" class="text-2xs text-red-600 mt-1" data-test="dyn-params-error">{{ dynError }}</p>
                  </template>
                </div>
              </div>

              <datalist id="mcp-attr-suggestions">
                <option v-for="a in attrSuggestions" :key="a" :value="a" />
              </datalist>
            </div>
          </div>
        </div>

        <!-- OBO connections (per-user OAuth/DCR): offer to spin up a public
             org-wide agent so users can sign in and use it immediately. -->
        <CreatePublicAgentToggle
          v-if="!isEditMode && isPerUser"
          v-model:enabled="createAgent"
          v-model:name="agentName"
          :title="form.name"
          noun="connection"
        />

        <div v-if="testResult" :class="['text-xs px-3 py-2 rounded', testResult.success ? 'bg-green-50 dark:bg-green-950 text-green-700 dark:text-green-300' : 'bg-red-50 dark:bg-red-950 text-red-700 dark:text-red-300']">
          {{ testResult.message }}
        </div>

        <div v-if="submitError" class="text-xs px-3 py-2 rounded bg-red-50 dark:bg-red-950 text-red-700 dark:text-red-300">
          {{ submitError }}
        </div>
      </template>

      <div class="connection-form-actions flex items-center justify-between pt-2">
        <button v-if="!selectedExistingId && canCreate" type="button" @click="testConnection" :disabled="testing || !form.server_url" class="text-xs text-blue-600 hover:text-blue-800 disabled:opacity-50">
          <Spinner v-if="testing" class="w-3 h-3 inline me-1" />
          {{ testLabel }}
        </button>
        <span v-else />
        <div class="flex items-center gap-2">
          <UButton color="gray" variant="ghost" size="sm" @click="emit('cancel')">{{ $t('settings.mcpModal.cancel') }}</UButton>
          <UButton type="submit" color="blue" size="sm" :loading="submitting" :disabled="selectedExistingId ? false : (!canCreate || !form.server_url || !form.name || !!dynError)">
            {{ submitLabel }}
          </UButton>
        </div>
      </div>
    </form>
  </div>
</template>

<script setup lang="ts">
import Spinner from '~/components/Spinner.vue'
import SetupGuide from '~/components/datasources/SetupGuide.vue'

const { t } = useI18n()
const props = defineProps<{
  editConnection?: any
  existingConnections?: any[]
  // Prefill the create form from a catalog entry. `allowed_auth` gates which
  // auth modes the dropdown offers; `oauth_defaults` pre-fills the provider's
  // (invariant) OAuth endpoints/scopes so the admin only supplies client id/secret.
  prefill?: {
    name?: string; server_url?: string; transport?: string; auth_type?: string
    allowed_auth?: string[] | null
    oauth_defaults?: { authorize_url?: string; token_url?: string; scopes?: string; audience?: string; token_endpoint_auth_method?: string } | null
    description?: string
    sample_tools?: string[] | null
    key?: string
    setup_guide?: any[] | null
  } | null
}>()
const emit = defineEmits<{
  // meta.existing marks the "use existing connection" path: nothing was created
  // or updated here — the parent still has to link the connection and owns the
  // outcome feedback.
  (e: 'saved', connection: any, meta?: { existing?: boolean }): void
  (e: 'cancel'): void
}>()

const selectedExisting = ref<any>(null)
const existingConnections = computed(() => props.existingConnections || [])
const existingConnectionOptions = computed(() =>
  existingConnections.value.map((c: any) => ({ id: c.id, name: c.name }))
)
const selectedExistingId = computed(() => selectedExisting.value?.id || '')
const isEditMode = computed(() => !!props.editConnection)
// Without it a new connection is refused: only existing ones are offered.
const canCreate = computed(() => isEditMode.value || useCan('create_connections'))

const form = reactive({
  name: '',
  server_url: '',
  // What current MCP servers speak. SSE, its deprecated predecessor, stays selectable.
  transport: 'streamable_http',
  auth_type: 'none',
  token: '',
  api_key: '',
  api_key_header: 'X-API-Key',
  // HTTP Basic (auth_type === 'basic'), e.g. Atlassian email + API token
  username: '',
  password: '',
  // OAuth app fields (used when auth_type === 'oauth_app')
  authorize_url: '',
  token_url: '',
  client_id: '',
  client_secret: '',
  scopes: '',
  audience: '',
  // Provider constant (client_secret_basic for X, client_secret_post for
  // Microsoft/Google). Carried through, not shown as an input.
  token_endpoint_auth_method: '',
  // Verify SSL (custom URLs only): off only for a self-hosted server with an
  // internal-CA certificate.
  verify_ssl: true,
})

// --- User context forwarding (headers + custom_metadata) -----------------
// Whitelisted identity sources. `membership.attr` and `static` take a key/value.
// Computed so the labels re-render in the active locale.
const SOURCE_KINDS = computed(() => [
  { value: 'user.email', label: t('data.srcUserEmail') },
  { value: 'user.name', label: t('data.srcUserName') },
  { value: 'user.id', label: t('data.srcUserId') },
  { value: 'membership.role', label: t('data.srcMembershipRole') },
  { value: 'membership.attr', label: t('data.srcDirectoryAttr') },
  { value: 'static', label: t('data.srcStaticValue') },
])
function needsKey(kind: string): boolean { return kind === 'membership.attr' || kind === 'static' }
function keyPlaceholder(kind: string): string { return kind === 'static' ? t('data.srcValuePh') : t('data.srcAttributePh') }

// UI rows carry the source split as {kind, key}; serialized to the backend's
// source-string grammar (e.g. "membership.attr:department", "static:BagOfWords").
const headerRules = reactive<Array<{ header: string; kind: string; key: string }>>([])
const metaArgKey = ref('custom_metadata')
const metaFields = reactive<Array<{ name: string; kind: string; key: string; mode: string; on_missing: string }>>([])
// Dynamic params: the allow-list {key: default} edited as JSON text. Kept when
// the toggle is off, so switching it back on restores what the admin wrote.
const dynEnabled = ref(false)
const dynText = ref('')
const DYN_PLACEHOLDER = '{\n  "chat_id": null,\n  "message_id": null,\n  "env": "prod"\n}'

// The parsed object, or null when the text is not a JSON object. Blank = {}.
function parseDynParams(): Record<string, any> | null {
  const text = dynText.value.trim()
  if (!text) return {}
  try {
    const v = JSON.parse(text)
    return v && typeof v === 'object' && !Array.isArray(v) ? v : null
  } catch {
    return null
  }
}
const dynError = computed<string | null>(() => {
  if (!dynEnabled.value || parseDynParams() !== null) return null
  try { JSON.parse(dynText.value) } catch { return t('data.mcpDynamicParamsInvalid') }
  return t('data.mcpDynamicParamsNotObject')
})
const attrSuggestions = ref<string[]>([])

function toSource(kind: string, key: string): string {
  if (kind === 'membership.attr') return `membership.attr:${(key || '').trim()}`
  if (kind === 'static') return `static:${key || ''}`
  return kind
}
function fromSource(source: string): { kind: string; key: string } {
  if (!source) return { kind: 'user.email', key: '' }
  if (source.startsWith('membership.attr:')) return { kind: 'membership.attr', key: source.slice('membership.attr:'.length) }
  if (source.startsWith('static:')) return { kind: 'static', key: source.slice('static:'.length) }
  return { kind: source, key: '' }
}

// Verify SSL is stored only when off (on is the backend default), and never
// for a preset: a preset is a public endpoint that always verifies.
function tlsConfig(): Record<string, any> {
  return !isPreset.value && !form.verify_ssl ? { verify_ssl: false } : {}
}

// Serialize the editor rows into the connection config's forwarding blocks.
// Empty-name rows are dropped so a blank row never reaches the backend.
function buildForwarding(): Record<string, any> {
  const out: Record<string, any> = {}
  const header_injection = headerRules
    .filter(r => (r.header || '').trim())
    .map(r => ({ header: r.header.trim(), source: toSource(r.kind, r.key) }))
  if (header_injection.length) out.header_injection = header_injection

  const fields = metaFields
    .filter(f => (f.name || '').trim())
    .map(f => ({ name: f.name.trim(), source: toSource(f.kind, f.key), mode: f.mode || 'locked', on_missing: f.on_missing || 'empty' }))
  const dyn = parseDynParams() || {}
  const hasDyn = dynEnabled.value || Object.keys(dyn).length > 0
  if (fields.length || hasDyn) {
    const mi: Record<string, any> = { argument_key: (metaArgKey.value || 'custom_metadata').trim() || 'custom_metadata', fields }
    if (hasDyn) {
      mi.dynamic_params_enabled = dynEnabled.value
      mi.dynamic_params = dyn
    }
    out.metadata_injection = mi
  }
  return out
}

function hydrateForwarding(config: any) {
  headerRules.splice(0)
  metaFields.splice(0)
  for (const r of (config?.header_injection || [])) {
    const s = fromSource(r.source || '')
    headerRules.push({ header: r.header || '', kind: s.kind, key: s.key })
  }
  const mi = config?.metadata_injection || {}
  if (mi.argument_key) metaArgKey.value = mi.argument_key
  dynEnabled.value = !!mi.dynamic_params_enabled
  const dp = mi.dynamic_params
  dynText.value = dp && typeof dp === 'object' && Object.keys(dp).length ? JSON.stringify(dp, null, 2) : ''
  for (const f of (mi.fields || [])) {
    const s = fromSource(f.source || '')
    metaFields.push({ name: f.name || '', kind: s.kind, key: s.key, mode: f.mode || 'locked', on_missing: f.on_missing || 'empty' })
  }
}

// Best-effort: suggest the org's synced directory attributes for the attribute
// picker. Falls back to a free-text input if the endpoint is unavailable.
onMounted(async () => {
  try {
    const r = await useMyFetch('/organization/identity/entra-profile-sync', { method: 'GET' })
    const cfg = r.data.value as any
    if (cfg?.fields?.length) attrSuggestions.value = cfg.fields
  } catch {}
})

watch(() => props.editConnection, async (conn) => {
  if (conn) {
    try {
      const response = await useMyFetch(`/connections/${conn.id}`, { method: 'GET' })
      const detail = response.data.value as any
      if (detail) {
        const config = detail.config || {}
        form.name = detail.name || ''
        form.server_url = config.server_url || ''
        form.transport = config.transport || 'sse'
        form.auth_type = config.auth_type || (detail.has_credentials ? 'bearer' : 'none')
        form.token = ''
        form.api_key = ''
        form.api_key_header = config.api_key_header || 'X-API-Key'
        form.username = ''
        form.password = ''
        // OAuth app fields — non-secret values come back from the backend in
        // the `credentials_meta` blob so the admin can edit them without
        // re-entering everything. Secrets stay blank (unchanged-placeholder).
        const meta = detail.credentials_meta || {}
        form.authorize_url = meta.authorize_url || ''
        form.token_url = meta.token_url || ''
        form.client_id = meta.client_id || ''
        form.client_secret = ''
        form.scopes = meta.scopes || ''
        form.audience = meta.audience || ''
        form.token_endpoint_auth_method = meta.token_endpoint_auth_method || ''
        // For DCR: what discovery derived from the server on the last
        // registration / sign-in, shown as "Detected" next to the override.
        detectedScopes.value = meta.discovered_scopes || ''
        scopesSource.value = meta.scopes_source || ''
        hydrateForwarding(config)
        form.verify_ssl = config.verify_ssl !== false
        if (!form.verify_ssl) advancedOpen.value = true
        return
      }
    } catch {}
    form.name = conn.name || ''
    form.auth_type = 'none'
  }
}, { immediate: true })

// Apply catalog prefill in create mode (no edit connection). Runs immediately so
// the form opens populated; the user only needs to add client id/secret (oauth_app)
// or just click the primary button (DCR/bearer presets).
watch(() => props.prefill, (p) => {
  if (!p || props.editConnection) return
  if (p.name) form.name = p.name
  if (p.server_url) form.server_url = p.server_url
  if (p.transport) form.transport = p.transport
  if (p.auth_type) form.auth_type = p.auth_type
  // Provider OAuth constants — pre-filled, still editable (proxy/edge cases).
  const d = p.oauth_defaults
  if (d) {
    if (d.authorize_url) form.authorize_url = d.authorize_url
    if (d.token_url) form.token_url = d.token_url
    if (d.scopes) form.scopes = d.scopes
    if (d.audience) form.audience = d.audience
    if (d.token_endpoint_auth_method) form.token_endpoint_auth_method = d.token_endpoint_auth_method
  }
}, { immediate: true })

// Resolve the catalog preset by server_url so EDIT mode (which has no prefill)
// shows the same description / tool preview / auth gating / known transport as
// the create-from-catalog flow. Create passes the full entry via `prefill`.
const catalog = ref<any[]>([])
onMounted(async () => {
  try {
    const r = await useMyFetch('/connectors/catalog', { method: 'GET' })
    if (r.data.value) catalog.value = r.data.value as any[]
  } catch {}
})
const matchedPreset = computed<any>(() =>
  (catalog.value || []).find((p: any) => p.server_url && p.server_url === form.server_url) || null
)
const presetSpec = computed<any>(() => props.prefill || matchedPreset.value)
const isPreset = computed(() => !!presetSpec.value)

const presetDescription = computed<string>(() => presetSpec.value?.description || '')
const sampleTools = computed<string[]>(() => presetSpec.value?.sample_tools || [])

// Which auth modes this tile offers (null → offer all, e.g. arbitrary URL).
const allowedAuth = computed<string[] | null>(() => presetSpec.value?.allowed_auth || null)
function authAllowed(mode: string): boolean {
  const a = allowedAuth.value
  return !a || a.includes(mode)
}
const hasOauthDefaults = computed(() => !!presetSpec.value?.oauth_defaults)

// For a known preset, the server URL / transport / OAuth endpoints are constants
// — collapse them under an "Advanced" disclosure (prefilled, still overridable
// for a proxy or self-hosted endpoint). Custom URLs show them inline.
const advancedOpen = ref(false)

const testing = ref(false)
const submitting = ref(false)
const testResult = ref<{ success: boolean; message: string } | null>(null)
// What DCR discovery derived from the server (from Verify, or from the stored
// connection in edit mode) — shown next to the scopes override so the admin
// sees what a sign-in will request instead of guessing.
const detectedScopes = ref('')
const scopesSource = ref('')
const scopesSourceLabel = computed(() => {
  switch (scopesSource.value) {
    case 'challenge': return t('data.mcpDcrScopesSourceChallenge')
    case 'resource_metadata': return t('data.mcpDcrScopesSourceResource')
    case 'authorization_server': return t('data.mcpDcrScopesSourceAs')
    default: return ''
  }
})
const submitError = ref<string | null>(null)

// Extract a human-readable message from a useMyFetch error (FetchError) or a
// thrown exception. `detail` is what FastAPI returns for HTTPException.
function errorMessage(err: any, fallback: string): string {
  return err?.data?.detail || err?.message || fallback
}

// Clear the inline submit error as soon as the user edits any field.
watch(() => ({ ...form }), () => { submitError.value = null })

function buildCredentials(): Record<string, any> | undefined {
  if (form.auth_type === 'bearer' && form.token) return { token: form.token }
  if (form.auth_type === 'api_key' && form.api_key) return { api_key: form.api_key, api_key_header: form.api_key_header }
  if (form.auth_type === 'basic' && form.username && form.password) return { username: form.username, password: form.password }
  if (form.auth_type === 'oauth_app') {
    // Don't send empty strings; backend wants either a complete OAuth app or
    // an updated subset (edit mode).
    const c: Record<string, any> = {}
    if (form.authorize_url) c.authorize_url = form.authorize_url
    if (form.token_url) c.token_url = form.token_url
    if (form.client_id) c.client_id = form.client_id
    if (form.client_secret) c.client_secret = form.client_secret
    if (form.scopes) c.scopes = form.scopes
    if (form.audience) c.audience = form.audience
    if (form.token_endpoint_auth_method) c.token_endpoint_auth_method = form.token_endpoint_auth_method
    return Object.keys(c).length ? c : undefined
  }
  if (form.auth_type === 'dcr') {
    // Optional override of the scopes discovery derives from the server. In
    // edit mode it is sent even when empty so clearing the field clears the
    // override (credentials merge on update; an empty override defers to the
    // discovered scopes again).
    if (form.scopes || isEditMode.value) return { scopes: form.scopes }
  }
  return undefined
}

// MCP OAuth (admin app) and DCR both imply per-user authentication — each user
// signs in themselves and their access token gates tool calls. DCR needs no
// admin client (the backend registers one dynamically); oauth_app uses the
// admin-entered client.
const PER_USER_OAUTH = ['oauth_app', 'dcr']
const isPerUser = computed(() => PER_USER_OAUTH.includes(form.auth_type))
const authPolicy = computed(() => isPerUser.value ? 'user_required' : 'system_only')
const allowedUserAuthModes = computed(() => isPerUser.value ? ['oauth'] : undefined)

// "Create a public agent" — offered for per-user OAuth (OBO) connections in
// create mode. Default on: the common case is enabling the connector so the org
// can use it immediately; each user signs in individually.
const createAgent = ref(true)
const agentName = ref('')
const toast = useToast()
// Prefill the agent name from the connection name so the field shows real text
// (not just a placeholder); still editable, and won't clobber a manual edit.
watch(() => form.name, (n) => { if (n && !agentName.value) agentName.value = n }, { immediate: true })

// For per-user OAuth the admin isn't authenticating here — they're saving config
// and verifying reachability. Reflect that in the button copy.
const submitLabel = computed(() => {
  if (isEditMode.value) return t('settings.mcpModal.save')
  return isPerUser.value ? t('data.addConnection') : t('settings.mcpModal.connect')
})
const testLabel = computed(() => isPerUser.value ? t('data.verify') : t('settings.mcpModal.testConnection'))

async function testConnection() {
  testing.value = true
  testResult.value = null
  try {
    const config = { server_url: form.server_url, transport: form.transport, auth_type: form.auth_type, ...buildForwarding(), ...tlsConfig() }
    const credentials = buildCredentials()
    // A saved connection is tested through its own endpoint, which fills a
    // secret left blank ("unchanged") from the saved one; test-params would
    // test without it. Per-user OAuth has no shared secret to fill in, and its
    // test is the discovery test-params runs. verify_ssl is spelled out: an
    // override that omits a key keeps the saved value.
    const response = isEditMode.value && !isPerUser.value
      ? await useMyFetch(`/connections/${props.editConnection.id}/test`, {
          method: 'POST',
          body: { config: { ...config, verify_ssl: form.verify_ssl }, ...(credentials ? { credentials } : {}) },
        })
      : await useMyFetch('/connections/test-params', {
          method: 'POST',
          body: { name: 'test', type: 'mcp', config, credentials: credentials || {} },
        })
    // useMyFetch resolves (never throws) on HTTP errors — surface them as a
    // failed test instead of showing nothing.
    if (response.error?.value) {
      testResult.value = { success: false, message: errorMessage(response.error.value, t('settings.mcpModal.testFailed')) }
    } else {
      testResult.value = response.data.value as any
      // DCR: Verify ran discovery — surface what a sign-in will request.
      const detected = (response.data.value as any)?.detected
      if (detected) {
        detectedScopes.value = detected.scopes || ''
        scopesSource.value = detected.scopes_source || ''
      }
    }
  } catch (e: any) {
    testResult.value = { success: false, message: e?.data?.detail || t('settings.mcpModal.testFailed') }
  } finally {
    testing.value = false
  }
}

async function handleSubmit() {
  if (selectedExisting.value) {
    const conn = existingConnections.value.find((c: any) => c.id === selectedExisting.value.id)
    if (conn) emit('saved', conn, { existing: true })
    return
  }

  if (dynError.value) {
    submitError.value = dynError.value
    return
  }

  submitting.value = true
  submitError.value = null
  const fallback = isEditMode.value ? t('settings.mcpModal.failedUpdate') : t('settings.mcpModal.failedConnect')
  try {
    const config = { server_url: form.server_url, transport: form.transport, auth_type: form.auth_type, ...buildForwarding(), ...tlsConfig() }
    const credentials = buildCredentials()

    let response: any
    if (isEditMode.value && props.editConnection) {
      const body: Record<string, any> = { name: form.name, config, credentials, auth_policy: authPolicy.value }
      if (allowedUserAuthModes.value) body.allowed_user_auth_modes = allowedUserAuthModes.value
      response = await useMyFetch(`/connections/${props.editConnection.id}`, {
        method: 'PUT',
        body,
      })
    } else {
      const body: Record<string, any> = {
        name: form.name, type: 'mcp', config, credentials,
        auth_policy: authPolicy.value,
      }
      if (allowedUserAuthModes.value) body.allowed_user_auth_modes = allowedUserAuthModes.value
      response = await useMyFetch('/connections', {
        method: 'POST',
        body,
      })
    }

    // useMyFetch resolves (never throws) on HTTP errors — a non-2xx response
    // surfaces via response.error, so surface it inline instead of silently
    // doing nothing (e.g. a duplicate connection name → 409).
    if (response.error?.value) {
      submitError.value = errorMessage(response.error.value, fallback)
      return
    }
    const saved = response.data.value
    if (saved) {
      // Best-effort: for an OBO connection, optionally spin up a public org-wide
      // agent so users can sign in and use it right away. A failure here (e.g. a
      // duplicate agent name) must not block the successful connection save.
      if (!isEditMode.value && isPerUser.value && createAgent.value) {
        try {
          await createPublicAgent((saved as any).id, { name: agentName.value || form.name, type: 'mcp' })
        } catch (e: any) {
          toast.add({ title: t('data.connectionAgentFailed'), description: errorMessage(e, t('data.agentCreationFailed')), color: 'yellow' })
        }
      }
      emit('saved', saved)
    }
  } catch (e: any) {
    submitError.value = errorMessage(e, fallback)
  } finally {
    submitting.value = false
  }
}
</script>
