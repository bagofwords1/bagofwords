<template>
  <section class="pb-10">
    <header class="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
      <div>
        <h3 class="text-base font-semibold text-gray-900 dark:text-white">
          {{ $t(application ? 'connectedApps.oauth' : 'settings.integrations.channels.oauth.title') }}
        </h3>
        <p class="mt-1 max-w-2xl text-sm leading-6 text-gray-500 dark:text-gray-400">
          {{ $t('settings.integrations.channels.oauth.subtitle') }}
        </p>
      </div>
      <div class="flex shrink-0 items-center gap-2">
        <UButton color="gray" variant="ghost" size="sm" @click="showEndpointsModal = true">
          {{ $t('settings.integrations.channels.oauth.endpointReference') }}
        </UButton>
        <UButton v-if="!application || !clients.length" color="blue" size="sm" icon="i-heroicons-plus" @click="openCreate">
          {{ $t(application ? 'connectedApps.configureOAuth' : 'settings.integrations.channels.oauth.registerApp') }}
        </UButton>
      </div>
    </header>

    <div v-if="loading" class="flex items-center justify-center py-20">
      <Spinner class="h-6 w-6 text-ink-muted" />
    </div>

    <template v-else>
      <div v-if="clients.length > 5" class="mt-6 max-w-sm">
        <div class="relative">
          <UIcon name="i-heroicons-magnifying-glass" class="pointer-events-none absolute start-3 top-2.5 h-4 w-4 text-ink-muted" />
          <input
            v-model="search"
            type="search"
            class="w-full rounded-lg border border-gray-200 bg-white py-2 pe-3 ps-9 text-sm outline-none focus:border-blue-500 focus:ring-2 focus:ring-blue-100 dark:border-gray-800 dark:bg-gray-900 dark:focus:ring-blue-950"
            :placeholder="$t('settings.integrations.channels.oauth.searchPlaceholder')"
          />
        </div>
      </div>

      <div v-if="clients.length === 0" class="mt-6 rounded-xl border border-dashed border-gray-300 px-6 py-12 text-center dark:border-gray-700">
        <UIcon name="i-heroicons-key" class="mx-auto h-6 w-6 text-ink-muted" />
        <h4 class="mt-3 text-sm font-medium text-gray-900 dark:text-white">
          {{ $t(application ? 'connectedApps.oauthEmpty' : 'settings.integrations.channels.oauth.noneYet') }}
        </h4>
        <p class="mx-auto mt-1 max-w-sm text-xs leading-5 text-gray-500 dark:text-gray-400">
          {{ $t('settings.integrations.channels.oauth.emptyHelp') }}
        </p>
        <UButton class="mt-4" color="blue" variant="soft" size="sm" icon="i-heroicons-plus" @click="openCreate">
          {{ $t(application ? 'connectedApps.configureOAuth' : 'settings.integrations.channels.oauth.registerApp') }}
        </UButton>
      </div>

      <div v-else-if="filteredClients.length === 0" class="mt-6 rounded-xl border border-gray-200 py-10 text-center text-sm text-gray-500 dark:border-gray-800 dark:text-gray-400">
        {{ $t('settings.integrations.channels.oauth.noMatches') }}
      </div>

      <div v-else class="mt-6 overflow-hidden rounded-xl border border-gray-200 bg-white dark:border-gray-800 dark:bg-gray-900">
        <article
          v-for="client in filteredClients"
          :key="client.id"
          class="flex items-center gap-3 border-b border-gray-100 px-4 py-3 last:border-b-0 dark:border-gray-800"
        >
          <div class="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-gray-100 text-xs font-semibold text-gray-600 dark:bg-gray-800 dark:text-gray-300">
            {{ initials(client.name) }}
          </div>

          <div class="min-w-0 flex-1">
            <div class="flex min-w-0 flex-wrap items-center gap-1.5">
              <h4 class="truncate text-sm font-medium text-gray-900 dark:text-white">{{ client.name }}</h4>
              <span
                v-for="scopeName in client.scopes"
                :key="scopeName"
                class="rounded px-1.5 py-0.5 text-2xs font-medium ring-1"
                :class="scopeName === 'app'
                  ? 'bg-blue-50 text-blue-700 ring-blue-200 dark:bg-blue-950/40 dark:text-blue-300 dark:ring-blue-900'
                  : 'bg-violet-50 text-violet-700 ring-violet-200 dark:bg-violet-950/40 dark:text-violet-300 dark:ring-violet-900'"
              >
                {{ scopeLabel(scopeName) }}
              </span>
              <span v-if="client.id_jag" class="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-2xs font-medium text-emerald-700 ring-1 ring-emerald-200 dark:text-emerald-300 dark:ring-emerald-900">
                <UIcon name="i-heroicons-building-office-2" class="h-3 w-3" />
                {{ $t('settings.integrations.channels.oauth.emaBadge') }}
              </span>
              <span v-if="client.trusted" class="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-2xs font-medium text-amber-700 ring-1 ring-amber-200 dark:text-amber-300 dark:ring-amber-900">
                <UIcon name="i-heroicons-bolt" class="h-3 w-3" />
                {{ $t('settings.integrations.channels.oauth.trusted') }}
              </span>
            </div>

            <div class="mt-1 flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-2xs text-gray-500 dark:text-gray-400">
              <button type="button" class="inline-flex min-w-0 items-center gap-1 hover:text-gray-800 dark:hover:text-gray-200" @click="copy(client.client_id)">
                <code class="max-w-48 truncate font-mono">{{ client.client_id }}</code>
                <UIcon name="i-heroicons-clipboard-document" class="h-3 w-3 shrink-0" />
              </button>
              <span aria-hidden="true" class="text-gray-300 dark:text-gray-700">·</span>
              <span>{{ $t('settings.integrations.channels.oauth.activeTokenCount', { count: client.active_token_count || 0 }, client.active_token_count || 0) }}</span>
              <span aria-hidden="true" class="hidden text-gray-300 sm:inline dark:text-gray-700">·</span>
              <span class="hidden sm:inline">{{ lastUsedLabel(client) }}</span>
            </div>
          </div>

          <UDropdown :items="clientActionItems[client.id]" :popper="{ placement: 'bottom-end', strategy: 'fixed' }">
            <UButton
              color="gray"
              variant="ghost"
              size="xs"
              :icon="rotatingId === client.id ? 'i-heroicons-arrow-path' : 'i-heroicons-ellipsis-horizontal'"
              :class="rotatingId === client.id ? '[&_svg]:animate-spin' : ''"
              :disabled="rotatingId === client.id"
              :aria-label="$t('settings.integrations.channels.oauth.actions')"
            />
            <template #item="{ item }">
              <span class="truncate" :class="item.danger ? 'text-red-600 dark:text-red-400' : ''">{{ item.label }}</span>
              <UIcon v-if="item.icon" :name="item.icon" class="ms-auto h-4 w-4 shrink-0" :class="item.danger ? 'text-red-500' : 'text-ink-muted'" />
            </template>
          </UDropdown>
        </article>
      </div>
    </template>

    <UModal v-model="showAppModal" :prevent-close="submitting" :ui="{ width: 'sm:max-w-xl' }">
      <UCard :ui="{ body: { padding: 'px-5 py-5' }, header: { padding: 'px-5 py-4' }, footer: { padding: 'px-5 py-3' } }">
        <template #header>
          <div class="flex items-start justify-between gap-4">
            <div>
              <h3 class="text-base font-semibold text-gray-900 dark:text-white">
                {{ formMode === 'create' ? $t(application ? 'connectedApps.configureOAuth' : 'settings.integrations.channels.oauth.createTitle') : $t('settings.integrations.channels.oauth.editApp') }}
              </h3>
              <p v-if="formMode === 'create'" class="mt-1 text-xs leading-5 text-gray-500 dark:text-gray-400">
                {{ $t('settings.integrations.channels.oauth.createHelp') }}
              </p>
            </div>
            <UButton color="gray" variant="ghost" size="xs" icon="i-heroicons-x-mark" :aria-label="$t('settings.integrations.channels.common.close')" :disabled="submitting" @click="showAppModal = false" />
          </div>
        </template>

        <form id="oauth-app-form" class="space-y-5" @submit.prevent="submitApp">
          <div v-if="!application">
            <label class="mb-1.5 block text-sm font-medium text-gray-800 dark:text-gray-200">
              {{ $t('settings.integrations.channels.oauth.appName') }}
            </label>
            <input
              v-model="formName"
              type="text"
              required
              autofocus
              class="w-full rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm shadow-sm outline-none focus:border-blue-500 focus:ring-2 focus:ring-blue-100 dark:border-gray-700 dark:bg-gray-900 dark:focus:ring-blue-950"
              :placeholder="$t('settings.integrations.channels.oauth.appNamePlaceholder')"
            />
          </div>

          <fieldset>
            <legend class="text-sm font-medium text-gray-800 dark:text-gray-200">
              {{ $t('settings.integrations.channels.oauth.scopes') }}
            </legend>
            <div class="mt-2 grid gap-2 sm:grid-cols-2">
              <label
                v-for="item in scopeOptions"
                :key="item.value"
                class="flex cursor-pointer gap-3 rounded-lg border p-3 transition-colors"
                :class="formScopes.includes(item.value)
                  ? 'border-blue-400 bg-blue-50/50 ring-1 ring-blue-100 dark:border-blue-700 dark:bg-blue-950/20 dark:ring-blue-950'
                  : 'border-gray-200 dark:border-gray-700'"
              >
                <input v-model="formScopes" type="checkbox" :value="item.value" class="mt-0.5 h-4 w-4 rounded border-line-strong text-blue-600 focus:ring-blue-500" />
                <span>
                  <span class="block text-sm font-medium text-gray-800 dark:text-gray-200">{{ item.label }}</span>
                  <span class="mt-0.5 block text-xs leading-4 text-gray-500 dark:text-gray-400">{{ item.description }}</span>
                </span>
              </label>
            </div>
            <p v-if="!formScopes.length" class="mt-1.5 text-xs text-red-600">
              {{ $t('settings.integrations.channels.oauth.scopesRequired') }}
            </p>
            <p v-else-if="formMode === 'edit' && scopesChanged" class="mt-1.5 text-xs leading-5 text-amber-700 dark:text-amber-300">
              {{ $t('settings.integrations.channels.oauth.scopeChangeRevokes') }}
            </p>
          </fieldset>

          <div>
            <label class="mb-1.5 block text-sm font-medium text-gray-800 dark:text-gray-200">
              {{ $t('settings.integrations.channels.oauth.redirectUris') }}
            </label>
            <textarea
              v-model="formRedirectUris"
              rows="3"
              :required="!formEntraEnabled && !formEmaEnabled"
              class="w-full rounded-lg border border-gray-300 bg-white px-3 py-2 font-mono text-xs shadow-sm outline-none focus:border-blue-500 focus:ring-2 focus:ring-blue-100 dark:border-gray-700 dark:bg-gray-900 dark:focus:ring-blue-950"
              :placeholder="$t('settings.integrations.channels.oauth.redirectUriPlaceholder')"
            />
            <p class="mt-1 text-xs text-gray-500 dark:text-gray-400">
              {{ $t('settings.integrations.channels.oauth.oneUriPerLine') }}
            </p>
          </div>

          <fieldset class="space-y-3 rounded-lg border border-gray-200 p-3 dark:border-gray-700">
            <label class="flex items-start justify-between gap-4">
              <span>
                <span class="block text-sm font-medium">{{ $t('settings.integrations.channels.oauth.entraTitle') }}</span>
                <span class="mt-1 block text-xs leading-5 text-ink-muted">{{ $t('settings.integrations.channels.oauth.entraHelp') }}</span>
              </span>
              <UToggle v-model="formEntraEnabled" :aria-label="$t('settings.integrations.channels.oauth.entraTitle')" />
            </label>
            <template v-if="formEntraEnabled">
              <p v-if="!entraProviders.length" class="text-xs text-amber-700">{{ $t('settings.integrations.channels.oauth.entraUnavailable') }}</p>
              <label class="block text-sm">
                {{ $t('settings.integrations.channels.oauth.entraProvider') }}
                <select v-model="formEntraProvider" required class="mt-1 block w-full rounded-lg border border-line-strong bg-white p-2 dark:bg-gray-900">
                  <option v-for="provider in entraProviders" :key="provider.name" :value="provider.name">{{ provider.label }}</option>
                </select>
              </label>
              <label class="block text-sm">
                {{ $t('settings.integrations.channels.oauth.externalEntraClient') }}
                <input v-model="formExternalClient" required dir="ltr" type="text" class="mt-1 block w-full rounded-lg border border-line-strong bg-white p-2 font-mono text-xs dark:bg-gray-900" />
              </label>
              <p class="text-xs leading-5 text-ink-muted">{{ $t('settings.integrations.channels.oauth.externalEntraHelp') }}</p>
              <div v-if="selectedEntraProvider" class="space-y-2 text-xs">
                <div v-for="field in entraReferenceFields" :key="field.key">
                  <span class="block text-ink-muted">{{ field.label }}</span>
                  <div class="flex items-center gap-2">
                    <code dir="ltr" class="min-w-0 flex-1 break-all">{{ selectedEntraProvider[field.key] }}</code>
                    <UButton color="gray" variant="ghost" size="xs" icon="i-heroicons-clipboard-document" :aria-label="$t('settings.integrations.channels.oauth.copy')" @click="copy(selectedEntraProvider[field.key])" />
                  </div>
                </div>
              </div>
              <p class="text-xs leading-5 text-ink-muted">{{ $t('settings.integrations.channels.oauth.entraRequirements') }}</p>
            </template>
          </fieldset>

          <fieldset class="space-y-3 rounded-lg border border-line p-3" data-testid="ema-section">
            <label class="flex items-start justify-between gap-4">
              <span>
                <span class="block text-sm font-medium text-ink">{{ $t('settings.integrations.channels.oauth.emaTitle') }}</span>
                <span class="mt-1 block text-xs leading-5 text-ink-muted">{{ $t('settings.integrations.channels.oauth.emaHelp') }}</span>
              </span>
              <UToggle v-model="formEmaEnabled" class="mt-0.5 shrink-0" :aria-label="$t('settings.integrations.channels.oauth.emaTitle')" />
            </label>
            <template v-if="formEmaEnabled">
              <p v-if="!formScopes.includes('mcp')" class="text-xs text-amber-700 dark:text-amber-300">
                {{ $t('settings.integrations.channels.oauth.emaNeedsMcp') }}
              </p>

              <div class="space-y-2 rounded-lg bg-surface-subtle p-3">
                <span class="block text-xs font-medium uppercase tracking-wide text-ink-muted">{{ $t('settings.integrations.channels.oauth.emaIdpHeading') }}</span>
                <p v-if="!emaProviders.length" class="text-xs leading-5 text-ink-muted">{{ $t('settings.integrations.channels.oauth.emaNoIdp') }}</p>
                <div v-for="provider in emaProviders" :key="provider.name" class="space-y-2">
                  <UCheckbox
                    :model-value="formEmaIdps.includes(provider.name)"
                    :label="$t('settings.integrations.channels.oauth.emaTrustIdp', { name: provider.label })"
                    @update:model-value="toggleEmaIdp(provider.name, $event)"
                  />
                  <div v-if="formEmaIdps.includes(provider.name)" class="ps-6">
                    <code dir="ltr" class="block break-all text-2xs text-ink-muted">{{ provider.issuer }}</code>
                    <label class="mt-2 block text-xs text-ink-2">
                      {{ $t('settings.integrations.channels.oauth.emaIdpDomains') }}
                      <UInput v-model="formEmaIdpDomains[provider.name]" dir="ltr" size="sm" class="mt-1" :placeholder="$t('settings.integrations.channels.oauth.emaDomainsPlaceholder')" />
                    </label>
                    <p class="mt-1 text-xs leading-5 text-ink-muted">{{ $t('settings.integrations.channels.oauth.emaIdpDomainsHelp') }}</p>
                  </div>
                </div>
              </div>

              <div class="space-y-2 rounded-lg bg-surface-subtle p-3">
                <span class="block text-xs font-medium uppercase tracking-wide text-ink-muted">{{ $t('settings.integrations.channels.oauth.emaClaudeHeading') }}</span>
                <UCheckbox v-model="formEmaClaude" :label="$t('settings.integrations.channels.oauth.emaTrustClaude')" />
                <div v-if="formEmaClaude" class="space-y-3 ps-6">
                  <div
                    v-for="(entry, index) in formEmaClaudeIssuers"
                    :key="index"
                    class="space-y-2"
                    :class="index > 0 ? 'border-t border-line pt-3' : ''"
                    data-testid="ema-claude-issuer"
                  >
                    <div class="flex items-end gap-2">
                      <label class="block min-w-0 flex-1 text-xs text-ink-2">
                        {{ $t('settings.integrations.channels.oauth.emaClaudeIssuer') }}
                        <UInput v-model="entry.issuer" dir="ltr" size="sm" class="mt-1" :placeholder="`${claudeIssuerPrefix}…`" />
                      </label>
                      <UButton
                        v-if="formEmaClaudeIssuers.length > 1"
                        color="gray"
                        variant="ghost"
                        size="xs"
                        icon="i-heroicons-trash"
                        :aria-label="$t('settings.integrations.channels.oauth.emaRemoveClaudeIssuer')"
                        @click="formEmaClaudeIssuers.splice(index, 1)"
                      />
                    </div>
                    <p v-if="index === 0" class="text-xs leading-5 text-ink-muted">{{ $t('settings.integrations.channels.oauth.emaClaudeIssuerHelp') }}</p>
                    <label class="block text-xs text-ink-2">
                      {{ $t('settings.integrations.channels.oauth.emaClaudeDomains') }}
                      <UInput v-model="entry.domains" dir="ltr" size="sm" class="mt-1" :placeholder="$t('settings.integrations.channels.oauth.emaDomainsPlaceholder')" />
                    </label>
                    <p v-if="index === 0" class="text-xs leading-5 text-ink-muted">{{ $t('settings.integrations.channels.oauth.emaClaudeDomainsHelp') }}</p>
                  </div>
                  <UButton
                    v-if="formEmaClaudeIssuers.length < maxClaudeIssuers"
                    color="gray"
                    variant="ghost"
                    size="xs"
                    icon="i-heroicons-plus"
                    @click="formEmaClaudeIssuers.push({ issuer: '', domains: '' })"
                  >
                    {{ $t('settings.integrations.channels.oauth.emaAddClaudeIssuer') }}
                  </UButton>
                </div>
              </div>

              <div class="space-y-2 text-xs">
                <span class="block font-medium text-ink-2">{{ $t('settings.integrations.channels.oauth.emaReference') }}</span>
                <div v-for="field in emaReferenceFields" :key="field.label">
                  <span class="block text-ink-muted">{{ field.label }}</span>
                  <div class="flex items-center gap-2">
                    <code dir="ltr" class="min-w-0 flex-1 break-all">{{ field.value }}</code>
                    <UButton color="gray" variant="ghost" size="xs" icon="i-heroicons-clipboard-document" :aria-label="$t('settings.integrations.channels.oauth.copy')" @click="copy(field.value)" />
                  </div>
                </div>
              </div>
              <p class="text-xs leading-5 text-ink-muted">{{ $t('settings.integrations.channels.oauth.emaMembersOnly') }}</p>
            </template>
            <!-- Outside the enabled block: turning the setting off signs people out too. -->
            <p v-if="formMode === 'edit' && emaChanged" class="text-xs leading-5 text-amber-700 dark:text-amber-300" data-testid="ema-change-warning">
              {{ formEmaEnabled
                ? $t('settings.integrations.channels.oauth.emaChangeRevokes')
                : $t('settings.integrations.channels.oauth.emaDisableRevokes') }}
            </p>
          </fieldset>

          <label class="flex items-start justify-between gap-4 rounded-lg border border-gray-200 p-3 dark:border-gray-700">
            <span>
              <span class="flex items-center gap-2 text-sm font-medium text-gray-800 dark:text-gray-200">
                {{ $t('settings.integrations.channels.oauth.trusted') }}
                <span class="rounded bg-amber-50 px-1.5 py-0.5 text-2xs font-medium uppercase tracking-wide text-amber-700 dark:bg-amber-950/40 dark:text-amber-300">
                  {{ $t('settings.integrations.channels.oauth.internalOnly') }}
                </span>
              </span>
              <span class="mt-1 block max-w-md text-xs leading-5 text-gray-500 dark:text-gray-400">
                {{ $t('settings.integrations.channels.oauth.trustedHelp') }}
              </span>
            </span>
            <UToggle v-model="formTrusted" class="mt-0.5 shrink-0" />
          </label>
        </form>

        <template #footer>
          <div class="flex justify-end gap-2">
            <UButton color="gray" variant="ghost" size="sm" :disabled="submitting" @click="showAppModal = false">
              {{ $t('settings.integrations.channels.common.cancel') }}
            </UButton>
            <UButton form="oauth-app-form" type="submit" color="blue" size="sm" :loading="submitting" :disabled="!canSubmit">
              {{ formMode === 'create' ? $t(application ? 'connectedApps.configureOAuth' : 'settings.integrations.channels.oauth.registerApp') : $t('settings.integrations.channels.common.save') }}
            </UButton>
          </div>
        </template>
      </UCard>
    </UModal>

    <UModal v-model="showSecretModal" :ui="{ width: 'sm:max-w-lg' }">
      <UCard :ui="{ body: { padding: 'px-5 py-5' }, header: { padding: 'px-5 py-4' }, footer: { padding: 'px-5 py-3' } }">
        <template #header>
          <div class="flex items-center justify-between gap-4">
            <h3 class="text-base font-semibold text-gray-900 dark:text-white">
              {{ $t('settings.integrations.channels.oauth.clientSecretOnce') }}
            </h3>
            <UButton color="gray" variant="ghost" size="xs" icon="i-heroicons-x-mark" :aria-label="$t('settings.integrations.channels.common.close')" @click="showSecretModal = false" />
          </div>
        </template>

        <div class="space-y-4">
          <div>
            <div class="mb-1 text-xs font-medium text-gray-500 dark:text-gray-400">
              {{ $t('settings.integrations.channels.oauth.clientIdLabel') }}
            </div>
            <div class="flex items-center gap-2 rounded-lg bg-gray-50 px-3 py-2 dark:bg-gray-950/60">
              <code class="min-w-0 flex-1 break-all font-mono text-xs text-gray-700 dark:text-gray-300">{{ revealedClientId }}</code>
              <UButton color="gray" variant="ghost" size="xs" icon="i-heroicons-clipboard-document" :aria-label="$t('settings.integrations.channels.oauth.copyClientId')" @click="copy(revealedClientId)" />
            </div>
          </div>
          <div>
            <div class="mb-1 text-xs font-medium text-gray-500 dark:text-gray-400">
              {{ $t('settings.integrations.channels.oauth.clientSecretOnce') }}
            </div>
            <div class="flex items-center gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 dark:border-amber-900 dark:bg-amber-950/40">
              <code class="min-w-0 flex-1 break-all font-mono text-xs text-amber-950 dark:text-amber-100">{{ revealedSecret }}</code>
              <UButton color="amber" variant="ghost" size="xs" icon="i-heroicons-clipboard-document" :aria-label="$t('settings.integrations.channels.oauth.copy')" @click="copy(revealedSecret)" />
            </div>
            <p class="mt-2 text-xs text-amber-700 dark:text-amber-300">
              {{ $t('settings.integrations.channels.oauth.secretHelp') }}
            </p>
          </div>
        </div>

        <template #footer>
          <div class="flex justify-end">
            <UButton color="blue" size="sm" @click="showSecretModal = false">
              {{ $t('settings.integrations.channels.common.close') }}
            </UButton>
          </div>
        </template>
      </UCard>
    </UModal>

    <UModal v-model="showEndpointsModal" :ui="{ width: 'sm:max-w-xl' }">
      <UCard :ui="{ body: { padding: 'px-5 py-5' }, header: { padding: 'px-5 py-4' } }">
        <template #header>
          <div class="flex items-center justify-between gap-4">
            <h3 class="text-base font-semibold text-gray-900 dark:text-white">
              {{ $t('settings.integrations.channels.oauth.endpointReference') }}
            </h3>
            <UButton color="gray" variant="ghost" size="xs" icon="i-heroicons-x-mark" :aria-label="$t('settings.integrations.channels.common.close')" @click="showEndpointsModal = false" />
          </div>
        </template>
        <dl class="space-y-3">
          <div v-for="endpoint in endpoints" :key="endpoint.label">
            <dt class="mb-1 text-xs font-medium text-gray-500 dark:text-gray-400">{{ endpoint.label }}</dt>
            <dd class="flex items-center gap-2 rounded-lg bg-gray-50 px-3 py-2 dark:bg-gray-950/60">
              <code class="min-w-0 flex-1 truncate font-mono text-xs text-gray-700 dark:text-gray-300">{{ endpoint.value }}</code>
              <UButton color="gray" variant="ghost" size="xs" icon="i-heroicons-clipboard-document" :aria-label="$t('settings.integrations.channels.oauth.copy')" @click="copy(endpoint.value)" />
            </dd>
          </div>
        </dl>
      </UCard>
    </UModal>
  </section>
</template>

<script setup lang="ts">
import { copyText } from '~/utils/clipboard'
import { computed, onMounted, ref } from 'vue'
import Spinner from '~/components/Spinner.vue'

const props = defineProps<{ application?: Record<string, any> }>()
const emit = defineEmits<{ updated: [] }>()

interface OAuthClient {
  id: string
  client_id: string
  client_secret?: string
  name: string
  redirect_uris: string[]
  scopes: string[]
  entra_exchange?: { provider: string; external_client_id: string } | null
  id_jag?: { issuers: EmaIssuer[] } | null
  trusted: boolean
  active_token_count: number
  last_used_at: string | null
  last_issued_at: string | null
  created_at: string
}

const toast = useToast()
const { t } = useI18n()
const loading = ref(true)
const clients = ref<OAuthClient[]>([])
const search = ref('')
const showAppModal = ref(false)
const showSecretModal = ref(false)
const showEndpointsModal = ref(false)
const formMode = ref<'create' | 'edit'>('create')
const editingClient = ref<OAuthClient | null>(null)
const submitting = ref(false)
const rotatingId = ref<string | null>(null)
const revealedClientId = ref('')
const revealedSecret = ref('')
const baseUrl = ref('')

const formName = ref('')
const formRedirectUris = ref('')
const formScopes = ref<string[]>(['app'])
const formTrusted = ref(false)
interface EntraProvider { name: string; label: string; tenant_id: string; audience: string; scope: string }
const entraProviders = ref<EntraProvider[]>([])
const formEntraEnabled = ref(false)
const formEntraProvider = ref('')
const formExternalClient = ref('')
const selectedEntraProvider = computed(() => entraProviders.value.find(p => p.name === formEntraProvider.value))
const entraReferenceFields = computed(() => [
  { key: 'tenant_id' as const, label: t('settings.integrations.channels.oauth.entraTenant') },
  { key: 'audience' as const, label: t('settings.integrations.channels.oauth.entraAudience') },
  { key: 'scope' as const, label: t('settings.integrations.channels.oauth.entraScope') },
])
interface EmaIssuer { type: 'oidc_provider' | 'claude'; provider?: string; issuer?: string; email_domains?: string[] }
interface EmaProvider { name: string; label: string; issuer: string }
const emaProviders = ref<EmaProvider[]>([])
const claudeIssuerPrefix = ref('https://identity.anthropic.com/issuers/')
const formEmaEnabled = ref(false)
const formEmaIdps = ref<string[]>([])
const formEmaIdpDomains = ref<Record<string, string>>({})
const formEmaClaude = ref(false)
// Every Claude organization the application trusts (one issuer each).
const formEmaClaudeIssuers = ref<{ issuer: string; domains: string }[]>([{ issuer: '', domains: '' }])
const maxClaudeIssuers = 10
const parseDomains = (value?: string) => (value || '').split(/[\s,]+/).map(d => d.trim().replace(/^@/, '').toLowerCase()).filter(Boolean)
function toggleEmaIdp(name: string, on: boolean) {
  formEmaIdps.value = on ? [...new Set([...formEmaIdps.value, name])] : formEmaIdps.value.filter(n => n !== name)
}
const emaPayload = computed(() => {
  if (!formEmaEnabled.value) return null
  const issuers: EmaIssuer[] = formEmaIdps.value.map(name => ({
    type: 'oidc_provider', provider: name, email_domains: parseDomains(formEmaIdpDomains.value[name]),
  }))
  if (formEmaClaude.value) {
    for (const entry of formEmaClaudeIssuers.value) {
      issuers.push({ type: 'claude', issuer: entry.issuer.trim(), email_domains: parseDomains(entry.domains) })
    }
  }
  return { issuers }
})
const emaValid = computed(() => {
  const payload = emaPayload.value
  if (!payload) return true
  if (!payload.issuers.length || !formScopes.value.includes('mcp')) return false
  if (!formEmaClaude.value) return true
  const seen = new Set<string>()
  return formEmaClaudeIssuers.value.every(({ issuer: raw, domains }) => {
    const issuer = raw.trim()
    const rest = issuer.startsWith(claudeIssuerPrefix.value) ? issuer.slice(claudeIssuerPrefix.value.length) : ''
    if (!rest || /[/?#\s]/.test(rest) || !parseDomains(domains).length || seen.has(issuer)) return false
    seen.add(issuer)
    return true
  })
})
// Order-insensitive fingerprint of a trust setting (the server normalizes domains and order).
const emaFingerprint = (config?: { issuers: EmaIssuer[] } | null) => config
  ? JSON.stringify(config.issuers.map(i => [i.type, i.provider || '', i.type === 'claude' ? i.issuer || '' : '',
      [...(i.email_domains || [])].sort().join(',')].join('|')).sort())
  : 'off'
const emaChanged = computed(() => emaFingerprint(editingClient.value?.id_jag) !== emaFingerprint(emaPayload.value))
const emaReferenceFields = computed(() => [
  { label: t('settings.integrations.channels.oauth.clientIdLabel'), value: editingClient.value?.client_id || t('settings.integrations.channels.oauth.emaClientIdAfterSave') },
  { label: t('settings.integrations.channels.oauth.emaAudience'), value: endpointRoot.value },
  { label: t('settings.integrations.channels.oauth.emaResource'), value: `${endpointRoot.value}/api/mcp` },
  { label: t('settings.integrations.channels.oauth.tokenEndpoint'), value: `${endpointRoot.value}/api/oauth/token` },
])
const exchangePayload = computed(() => formEntraEnabled.value
  ? { provider: formEntraProvider.value, external_client_id: formExternalClient.value.trim() }
  : {})


const scopeOptions = computed(() => [
  { value: 'app', label: t('settings.integrations.channels.oauth.appScope'), description: t('settings.integrations.channels.oauth.appScopeDesc') },
  { value: 'mcp', label: t('settings.integrations.channels.oauth.mcpScope'), description: t('settings.integrations.channels.oauth.mcpScopeDesc') },
])

const parseUris = (value: string) => value.split('\n').map(uri => uri.trim()).filter(Boolean)
const canSubmit = computed(() => Boolean(formName.value.trim() && formScopes.value.length
  && (parseUris(formRedirectUris.value).length || formEntraEnabled.value || formEmaEnabled.value)
  && emaValid.value
  && (!formEntraEnabled.value || (selectedEntraProvider.value
    && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(formExternalClient.value.trim())))))
const scopesChanged = computed(() => {
  if (!editingClient.value) return false
  return [...formScopes.value].sort().join(' ') !== [...editingClient.value.scopes].sort().join(' ')
})

const filteredClients = computed(() => {
  const term = search.value.trim().toLowerCase()
  if (!term) return clients.value
  return clients.value.filter(client => [client.name, client.client_id, ...client.scopes, ...client.redirect_uris].some(value => value.toLowerCase().includes(term)))
})

const endpointRoot = computed(() => (baseUrl.value || (import.meta.client ? window.location.origin : '')).replace(/\/$/, ''))
const endpoints = computed(() => [
  { label: t('settings.integrations.channels.oauth.authorizationEndpoint'), value: `${endpointRoot.value}/api/oauth/authorize` },
  { label: t('settings.integrations.channels.oauth.tokenEndpoint'), value: `${endpointRoot.value}/api/oauth/token` },
  { label: t('settings.integrations.channels.oauth.discoveryEndpoint'), value: `${endpointRoot.value}/.well-known/oauth-authorization-server` },
])

const clientActionItems = computed<Record<string, any[][]>>(() => {
  const items: Record<string, any[][]> = {}
  for (const client of clients.value) {
    items[client.id] = [
      [
        { label: t('settings.integrations.channels.oauth.editApp'), icon: 'i-heroicons-pencil-square', click: () => openEdit(client) },
        { label: t('settings.integrations.channels.oauth.rotateSecret'), icon: 'i-heroicons-arrow-path', click: () => rotate(client) },
      ],
      [
        { label: t('settings.integrations.channels.oauth.delete'), icon: 'i-heroicons-trash', danger: true, click: () => remove(client) },
      ],
    ]
    if (props.application) items[client.id] = items[client.id].slice(0, 1)
  }
  return items
})

const dateFormatter = useFormatDate()
function formatDate(value: string) {
  return dateFormatter.format(value, { month: 'short', day: 'numeric', year: 'numeric' })
}

function initials(name: string) {
  return name.split(/\s+/).filter(Boolean).slice(0, 2).map(part => part[0]?.toUpperCase()).join('') || 'OA'
}

function scopeLabel(scope: string) {
  return scope === 'app' ? t('settings.integrations.channels.oauth.appScope') : t('settings.integrations.channels.oauth.mcpScope')
}

function lastUsedLabel(client: OAuthClient) {
  if (client.last_used_at) return t('settings.integrations.channels.oauth.lastUsed', { date: formatDate(client.last_used_at) })
  if (client.last_issued_at) return t('settings.integrations.channels.oauth.issued', { date: formatDate(client.last_issued_at) })
  return t('settings.integrations.channels.oauth.neverUsed')
}

async function copy(value?: string) {
  if (!value) return
  await copyText(value)
  toast.add({ title: t('settings.integrations.channels.oauth.copied'), icon: 'i-heroicons-check-circle', color: 'green' })
}

function openCreate() {
  formMode.value = 'create'
  editingClient.value = null
  formName.value = props.application?.name || ''
  formRedirectUris.value = import.meta.client ? `${window.location.origin}/oauth/callback` : ''
  formScopes.value = ['app']
  formTrusted.value = false
  formEntraEnabled.value = false
  formEntraProvider.value = entraProviders.value[0]?.name || ''
  formExternalClient.value = ''
  setEmaForm(null)
  showAppModal.value = true
}

function setEmaForm(config?: { issuers: EmaIssuer[] } | null) {
  const issuers = config?.issuers || []
  const idps = issuers.filter(i => i.type === 'oidc_provider')
  const claude = issuers.filter(i => i.type === 'claude')
  formEmaEnabled.value = Boolean(config)
  formEmaIdps.value = idps.map(i => i.provider || '')
  formEmaIdpDomains.value = Object.fromEntries(idps.map(i => [i.provider || '', (i.email_domains || []).join(', ')]))
  formEmaClaude.value = claude.length > 0
  formEmaClaudeIssuers.value = claude.length
    ? claude.map(i => ({ issuer: i.issuer || '', domains: (i.email_domains || []).join(', ') }))
    : [{ issuer: '', domains: '' }]
}

function openEdit(client: OAuthClient) {
  formMode.value = 'edit'
  editingClient.value = client
  formName.value = client.name
  formRedirectUris.value = client.redirect_uris.join('\n')
  formScopes.value = [...client.scopes]
  formTrusted.value = client.trusted
  formEntraEnabled.value = Boolean(client.entra_exchange)
  formEntraProvider.value = client.entra_exchange?.provider || entraProviders.value[0]?.name || ''
  formExternalClient.value = client.entra_exchange?.external_client_id || ''
  setEmaForm(client.id_jag)
  showAppModal.value = true
}

function revealCredentials(clientId: string, secret?: string) {
  if (!secret) return
  revealedClientId.value = clientId
  revealedSecret.value = secret
  showSecretModal.value = true
}

async function loadBaseUrl() {
  const response = await useMyFetch('/settings')
  if (response.data.value) baseUrl.value = (response.data.value as any).base_url || ''
}

async function loadEntraProviders() {
  const response = await useMyFetch('/api/oauth/entra-providers')
  entraProviders.value = (response.data.value as EntraProvider[]) || []
}

async function loadEmaProviders() {
  const response = await useMyFetch('/api/oauth/id-jag-providers')
  const data = response.data.value as { providers: EmaProvider[]; claude_issuer_prefix: string } | null
  emaProviders.value = data?.providers || []
  if (data?.claude_issuer_prefix) claudeIssuerPrefix.value = data.claude_issuer_prefix
}

async function loadClients() {
  const response = await useMyFetch('/api/oauth/clients')
  clients.value = ((response.data.value as OAuthClient[]) || []).filter(c => !props.application || c.id === props.application.id)
}

async function submitApp() {
  if (!canSubmit.value) return
  submitting.value = true
  try {
    if (formMode.value === 'create') {
      const response = await useMyFetch('/api/oauth/clients', {
        method: 'POST',
        body: {
          name: props.application?.name || formName.value.trim(),
          ...(props.application ? { application_id: props.application.id } : {}),
          redirect_uris: parseUris(formRedirectUris.value),
          scopes: formScopes.value.join(' '),
          trusted: formTrusted.value,
          entra_exchange: exchangePayload.value,
          id_jag: emaPayload.value,
        },
      })
      if (response.error.value) throw response.error.value
      const created = response.data.value as OAuthClient
      clients.value = [created, ...clients.value]
      showAppModal.value = false
      revealCredentials(created.client_id, created.client_secret)
      toast.add({ title: t('settings.integrations.channels.oauth.createdToast'), icon: 'i-heroicons-check-circle', color: 'green' })
    } else if (editingClient.value) {
      const response = await useMyFetch(`/api/oauth/clients/${editingClient.value.id}`, {
        method: 'PATCH',
        body: {
          ...(!props.application ? { name: formName.value.trim() } : {}),
          redirect_uris: parseUris(formRedirectUris.value),
          scopes: formScopes.value.join(' '),
          trusted: formTrusted.value,
          entra_exchange: exchangePayload.value,
          id_jag: emaPayload.value,
        },
      })
      if (response.error.value) throw response.error.value
      const updated = response.data.value as OAuthClient
      const index = clients.value.findIndex(item => item.id === editingClient.value?.id)
      if (index !== -1) clients.value[index] = { ...clients.value[index], ...updated }
      showAppModal.value = false
      toast.add({ title: t('settings.integrations.channels.oauth.updatedToast'), icon: 'i-heroicons-check-circle', color: 'green' })
    }
    emit('updated')
  } catch {
    toast.add({
      title: t(formMode.value === 'create' ? 'settings.integrations.channels.oauth.failedCreate' : 'settings.integrations.channels.oauth.failedUpdate'),
      icon: 'i-heroicons-x-circle',
      color: 'red',
    })
  } finally {
    submitting.value = false
  }
}

async function rotate(client: OAuthClient) {
  rotatingId.value = client.id
  try {
    const response = await useMyFetch(`/api/oauth/clients/${client.id}/rotate`, { method: 'POST' })
    if (response.error.value) throw response.error.value
    const rotated = response.data.value as OAuthClient
    revealCredentials(client.client_id, rotated.client_secret)
    toast.add({ title: t('settings.integrations.channels.oauth.rotatedToast'), icon: 'i-heroicons-check-circle', color: 'green' })
  } catch {
    toast.add({ title: t('settings.integrations.channels.oauth.failedRotate'), icon: 'i-heroicons-x-circle', color: 'red' })
  } finally {
    rotatingId.value = null
  }
}

async function remove(client: OAuthClient) {
  if (!confirm(t('settings.integrations.channels.oauth.confirmDelete', { name: client.name }))) return
  const response = await useMyFetch(`/api/oauth/clients/${client.id}`, { method: 'DELETE' })
  if (response.error.value) {
    toast.add({ title: t('settings.integrations.channels.oauth.failedDelete'), icon: 'i-heroicons-x-circle', color: 'red' })
    return
  }
  clients.value = clients.value.filter(item => item.id !== client.id)
  toast.add({ title: t('settings.integrations.channels.oauth.deletedToast'), description: t('settings.integrations.channels.oauth.deleteImpact'), icon: 'i-heroicons-check-circle', color: 'green' })
  emit('updated')
}

onMounted(async () => {
  loading.value = true
  try {
    await Promise.all([loadBaseUrl(), loadClients(), loadEntraProviders(), loadEmaProviders()])
  } finally {
    loading.value = false
  }
})
</script>
