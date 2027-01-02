<template>
  <div class="w-full" :class="{ 'connection-form-minimal': embedded }">
    <div v-if="selectedType" class="bg-white dark:bg-gray-900 rounded-lg p-4">
      <div v-if="!hideHeader" class="flex items-center gap-2 mb-3">
        <DataSourceIcon :type="selectedType" class="h-5" />
        <span class="text-sm text-gray-800 dark:text-gray-200">{{ selectedTitle }}</span>
      </div>

      <fieldset class="min-w-0" :disabled="readOnly" :inert="readOnly || undefined" data-testid="connection-settings-fields">
      <form ref="formElement" @submit.prevent="onSubmit" :class="embedded ? 'connection-fields' : 'space-y-3'">
        <h4 v-if="embedded" class="connection-heading">{{ $t('data.formSectionConnection') }}</h4>
        <div v-if="props.allowNameEdit !== false" class="connection-section p-3 rounded border border-gray-200 dark:border-gray-700 dark:bg-gray-800/40">
          <label for="connection-name" class="text-sm font-medium text-gray-700 dark:text-gray-300 mb-1 block">{{ $t('data.connectionName') }}</label>
          <input id="connection-name" v-model="name" type="text" :placeholder="$t('data.connectionNamePlaceholder')" class="border border-gray-300 dark:border-gray-600 rounded-lg px-3 py-1.5 w-full text-sm focus:outline-none focus:border-blue-500 bg-white dark:bg-gray-800 text-gray-900 dark:text-gray-100 placeholder:text-ink-subtle dark:placeholder:text-gray-500" />
        </div>

        <SetupGuide v-if="!embedded" :type="selectedType" :steps="fields?.setup_guide" />

        <!-- `orderedGroups` is the field groups plus, in the embedded layout, a
             trailing `credentials` slot: there the sign-in section follows the
             optional settings instead of sitting between the two groups. -->
        <template v-for="group in orderedGroups" :key="group.name">
        <div v-if="fields.config && group.name !== 'credentials' && group.fields.length" class="connection-section p-3 rounded border border-gray-200 dark:border-gray-700 dark:bg-gray-800/40" :class="{ 'connection-divided': embedded && group.name === 'advanced' }">
          <button
            v-if="group.name === 'advanced' && embedded"
            type="button"
            class="connection-disclosure"
            :aria-expanded="advancedOpen"
            data-testid="connection-optional-toggle"
            @click="advancedOpen = !advancedOpen"
          >
            <span class="connection-heading">{{ $t('data.formSectionOptional') }}</span>
            <span class="connection-disclosure-count nums">{{ group.fields.length }}</span>
            <span v-if="!advancedOpen" class="connection-disclosure-names">{{ group.fields.map(f => f.title || f.field_name).join(', ') }}</span>
            <UIcon :name="advancedOpen ? 'i-heroicons-chevron-up' : 'i-heroicons-chevron-down'" class="connection-disclosure-icon" />
          </button>
          <UButton v-else-if="group.name === 'advanced'" color="gray" variant="ghost" :aria-expanded="advancedOpen" :icon="advancedOpen ? 'i-heroicons-chevron-up' : 'i-heroicons-chevron-down'" @click="advancedOpen = !advancedOpen">{{ $t('data.advancedSettings') }}</UButton>
          <div v-else-if="!embedded" class="text-sm font-medium text-ink mb-2">{{ $t('data.configuration') }}</div>

          <div v-show="group.name !== 'advanced' || advancedOpen" class="connection-config-grid" :class="{ 'mt-3': group.name === 'advanced' }">
          <div v-for="field in group.fields" :key="field.field_name" class="mb-2" :class="{ 'connection-field-port': field.field_name === 'port', 'connection-field-host': field.field_name === 'host', 'connection-field-boolean': isToggleField(field) }" @input="clearTestResult()">
            <div class="mb-1">
              <label :for="field.field_name" class="text-xs text-gray-700 dark:text-gray-300">{{ field.title || field.field_name }}</label>
              <span v-if="field.description && !embedded" class="text-xs text-ink-muted ms-3">{{ field.description }}</span>
            </div>
            <div v-if="uiType(field) === 'checkboxes'" class="space-y-2 py-1" :id="field.field_name" role="group" :aria-label="field.title || field.field_name">
              <UCheckbox v-for="option in field.items?.enum || []" :key="option"
                :label="schemaTranslation(field['ui:enumLabelKeys']?.[option]) || option"
                :model-value="(formData.config[field.field_name] || []).includes(option)"
                @update:model-value="setArrayOption(field.field_name, option, $event)" />
            </div>
            <select v-else-if="fieldOptions(field).length" v-model="formData.config[field.field_name]" :id="field.field_name" class="block w-full px-3 py-1.5 border border-gray-300 dark:border-gray-600 rounded-md focus:outline-none focus:border-blue-500 text-sm bg-white dark:bg-gray-800 text-gray-900 dark:text-gray-100">
              <option v-for="opt in fieldOptions(field)" :key="String(opt.value)" :value="opt.value">{{ opt.label }}</option>
            </select>
            <input v-else-if="field.type === 'string' && uiType(field) !== 'textarea' && uiType(field) !== 'password'" type="text" v-model="formData.config[field.field_name]" :id="field.field_name" class="block w-full px-3 py-1.5 border border-gray-300 dark:border-gray-600 rounded-md focus:outline-none focus:border-blue-500 text-sm bg-white dark:bg-gray-800 text-gray-900 dark:text-gray-100 placeholder:text-ink-subtle dark:placeholder:text-gray-500" :placeholder="field.title || field.field_name" />
            <input v-else-if="field.type === 'integer' || field.type === 'number' || uiType(field) === 'number'" type="number" v-model.number="formData.config[field.field_name]" :id="field.field_name" class="block w-full px-3 py-1.5 border border-gray-300 dark:border-gray-600 rounded-md focus:outline-none focus:border-blue-500 text-sm bg-white dark:bg-gray-800 text-gray-900 dark:text-gray-100 placeholder:text-ink-subtle dark:placeholder:text-gray-500" :placeholder="field.title || field.field_name" :min="field.minimum" :max="field.maximum" />
            <UToggle v-else-if="field.type === 'boolean' || uiType(field) === 'boolean' || uiType(field) === 'toggle'" v-model="formData.config[field.field_name]" :id="field.field_name" :size="embedded ? 'sm' : 'xs'" color="blue" />
            <textarea v-else-if="uiType(field) === 'textarea'" v-model="formData.config[field.field_name]" :id="field.field_name" class="mt-1 block w-full px-3 py-2 border border-gray-300 dark:border-gray-600 rounded-md shadow-sm focus:outline-none focus:ring-blue-500 focus:border-blue-500 sm:text-sm bg-white dark:bg-gray-800 text-gray-900 dark:text-gray-100 placeholder:text-ink-subtle dark:placeholder:text-gray-500" :placeholder="field.title || field.field_name" rows="3" />
            <input v-else-if="uiType(field) === 'password' || field.type === 'password'" type="password" v-model="formData.config[field.field_name]" :id="field.field_name" class="block w-full px-3 py-1.5 border border-gray-300 dark:border-gray-600 rounded-md focus:outline-none focus:border-blue-500 text-sm bg-white dark:bg-gray-800 text-gray-900 dark:text-gray-100 placeholder:text-ink-subtle dark:placeholder:text-gray-500" :placeholder="field.title || field.field_name" />
            <div v-else-if="uiType(field) === 'keyvalue'" class="space-y-1.5">
              <div v-for="(row, idx) in (kvRowsMap[field.field_name] || [])" :key="idx" class="flex items-center gap-2">
                <input type="text" v-model="row.k" @input="kvSync(field.field_name)" :placeholder="$t('data.kvParameter')" class="block w-1/2 px-3 py-1.5 border border-gray-300 dark:border-gray-600 rounded-md focus:outline-none focus:border-blue-500 text-sm" />
                <span class="text-ink-muted text-sm">=</span>
                <input type="text" v-model="row.v" @input="kvSync(field.field_name)" :placeholder="$t('data.kvValue')" class="block w-1/2 px-3 py-1.5 border border-gray-300 dark:border-gray-600 rounded-md focus:outline-none focus:border-blue-500 text-sm" />
                <button type="button" @click="kvRemove(field.field_name, idx)" class="text-ink-muted hover:text-red-500 text-sm px-1" :title="$t('data.kvRemove')">✕</button>
              </div>
              <button type="button" @click="kvAdd(field.field_name)" class="text-xs text-blue-600 hover:text-blue-700 font-medium">{{ $t('data.kvAdd') }}</button>
            </div>
            <!-- Secret key/values (gateway headers): the server never sends a saved
                 value back, so a saved row shows its name and an empty value box;
                 leaving the box empty keeps what is saved. -->
            <div v-else-if="uiType(field) === 'secret_keyvalue'" class="space-y-1.5" :data-test="`secret-kv-${field.field_name}`">
              <div v-for="(row, idx) in (kvRowsMap[field.field_name] || [])" :key="idx" class="flex items-center gap-2">
                <UInput v-model="row.k" class="w-1/2" size="sm" autocomplete="off" spellcheck="false"
                  :placeholder="$t('data.kvHeaderName')" :aria-label="$t('data.kvHeaderName')"
                  @update:model-value="kvSync(field.field_name)" />
                <UInput v-model="row.v" class="w-1/2" size="sm" type="password" autocomplete="new-password"
                  :placeholder="kvRowSaved(row) ? $t('data.kvSecretSaved') : $t('data.kvSecretValue')"
                  :aria-label="$t('data.kvSecretValue')"
                  @update:model-value="kvSync(field.field_name)" />
                <UButton color="gray" variant="ghost" size="xs" icon="i-heroicons-x-mark"
                  :aria-label="$t('data.kvRemoveHeader')" :title="$t('data.kvRemoveHeader')"
                  @click="kvRemove(field.field_name, idx)" />
              </div>
              <UButton color="blue" variant="link" size="xs" :padded="false" @click="kvAdd(field.field_name)">{{ $t('data.kvAddHeader') }}</UButton>
            </div>
            <!-- Object/array config (e.g. custom headers, endpoint definitions): edit the
                 actual JSON instead of rendering "[object Object]" into a text input. -->
            <div v-else-if="isJsonField(field)">
              <textarea
                v-model="jsonTextMap[field.field_name]"
                @input="jsonSync(field)"
                :id="field.field_name"
                rows="4"
                spellcheck="false"
                :placeholder="field.type === 'array' ? '[ ... ]' : '{ ... }'"
                class="block w-full px-3 py-1.5 border rounded-md focus:outline-none text-xs font-mono bg-white dark:bg-gray-800 text-gray-900 dark:text-gray-100 placeholder:text-ink-subtle dark:placeholder:text-gray-500"
                :class="jsonErrorMap[field.field_name] ? 'border-red-400 focus:border-red-500' : 'border-gray-300 dark:border-gray-600 focus:border-blue-500'"
              />
              <p v-if="jsonErrorMap[field.field_name]" class="mt-1 text-2xs text-red-500">{{ $t('data.invalidJson') }}</p>
            </div>
            <input v-else type="text" v-model="formData.config[field.field_name]" :id="field.field_name" class="block w-full px-3 py-1.5 border border-gray-300 dark:border-gray-600 rounded-md focus:outline-none focus:border-blue-500 text-sm bg-white dark:bg-gray-800 text-gray-900 dark:text-gray-100 placeholder:text-ink-subtle dark:placeholder:text-gray-500" :placeholder="field.title || field.field_name" />
            <FieldHint v-if="embedded" :text="field.description" class="connection-hint" />
          </div>
        </div>


        </div>
        <div v-if="group.name === credentialsAfter && (!embedded || coreCredentialFields.length || authOptions.length > 1 || showRequireUserAuth || fields?.setup_guide?.length)" class="connection-credentials connection-section p-3 rounded border border-gray-200 dark:border-gray-700 dark:bg-gray-800/40" :class="{ 'connection-divided': embedded }" data-testid="connection-sign-in">
          <h4 v-if="embedded" class="connection-heading">{{ $t('data.formSectionSignIn') }}</h4>
          <SetupGuide v-if="embedded" :type="selectedType" :steps="fields?.setup_guide" :default-open="!isEditMode" />
          <div v-if="(!embedded || hasExistingCredentials) && showSystemCredentialFields" class="flex items-center justify-between mb-2">
            <div class="text-sm font-medium text-gray-700 dark:text-gray-300">{{ $t('data.systemCredentials') }}</div>
            <div class="flex items-center gap-2">
              <span v-if="credentialsLocked" class="text-xs text-green-600">✓ {{ $t('data.credentialsSet') }}</span>
              <button
                v-if="credentialsLocked"
                type="button"
                @click="unlockCredentials"
                class="text-xs text-blue-600 hover:text-blue-700 font-medium"
              >
                {{ $t('data.change') }}
              </button>
              <button
                v-if="hasExistingCredentials && !credentialsLocked && !unifiedEdit"
                type="button"
                @click="lockCredentials"
                class="text-xs text-gray-500 dark:text-gray-400 hover:text-gray-700 dark:hover:text-gray-300"
              >
                {{ $t('data.cancel') }}
              </button>
            </div>
          </div>

          <!-- A handful of sign-in methods read better as a list to pick from
               than hidden in a dropdown; past four, the dropdown keeps the form short. -->
          <div v-if="embedded && authOptions.length > 1 && authOptions.length <= 4 && showSystemCredentialFields" role="radiogroup" :aria-label="$t('data.authMethod')" class="connection-auth-radios" data-testid="connection-auth-options">
            <label v-for="opt in authOptions" :key="opt.value" class="connection-auth-radio" :class="{ 'is-selected': selectedAuth === opt.value }">
              <input v-model="selectedAuth" type="radio" name="connection-auth" :value="opt.value" @change="handleAuthChange" />
              <span>{{ opt.label }}</span>
            </label>
          </div>
          <div v-else-if="authOptions.length > 1 && showSystemCredentialFields" class="connection-auth-selector w-72 max-w-full mb-2">
            <USelectMenu v-model="selectedAuth" :options="authOptions" option-attribute="label" value-attribute="value" @change="handleAuthChange" />
          </div>
          <p v-if="authDescription && authOptions.length > 1 && showSystemCredentialFields" class="text-xs text-ink-muted mb-2" data-testid="auth-description">{{ authDescription }}</p>

          <!-- Locked state: show masked fields -->
          <div v-if="credentialsLocked && showSystemCredentialFields">
            <div v-for="field in coreCredentialFields" :key="field.field_name" class="mb-2">
              <label class="block text-xs text-gray-700 dark:text-gray-300 mb-1">{{ field.title || field.field_name }}</label>
              <input type="text" :id="field.field_name" disabled :value="isSecretField(field) ? '••••••••' : formData.credentials[field.field_name]" class="block w-full px-3 py-1.5 border border-gray-200 dark:border-gray-700 rounded-md bg-gray-50 dark:bg-gray-900 text-sm text-ink-muted cursor-not-allowed" />
            </div>
          </div>

          <!-- Unlocked state: editable fields -->
          <div v-if="!credentialsLocked && showSystemCredentialFields" class="connection-credential-grid">
            <template v-for="field in coreCredentialFields" :key="field.field_name">
              <div class="connection-field mb-2" @input="clearTestResult()">
                <label :for="field.field_name" class="block text-xs text-gray-700 dark:text-gray-300 mb-1">{{ field.title || field.field_name }}</label>
                <select v-if="fieldOptions(field).length" v-model="formData.credentials[field.field_name]" :id="field.field_name" class="block w-full px-3 py-1.5 border border-gray-300 dark:border-gray-600 rounded-md focus:outline-none focus:border-blue-500 text-sm bg-white dark:bg-gray-800 text-gray-900 dark:text-gray-100">
                  <option v-for="opt in fieldOptions(field)" :key="String(opt.value)" :value="opt.value">{{ opt.label }}</option>
                </select>
                <input v-else-if="uiType(field) === 'string'" type="text" v-model="formData.credentials[field.field_name]" :id="field.field_name" class="block w-full px-3 py-1.5 border border-gray-300 dark:border-gray-600 rounded-md focus:outline-none focus:border-blue-500 text-sm bg-white dark:bg-gray-800 text-gray-900 dark:text-gray-100 placeholder:text-ink-subtle dark:placeholder:text-gray-500" :placeholder="credentialPlaceholder(field)" />
                <UToggle v-else-if="field.type === 'boolean' || uiType(field) === 'boolean' || uiType(field) === 'toggle'" v-model="formData.credentials[field.field_name]" size="xs" color="blue" />
                <textarea v-else-if="uiType(field) === 'textarea'" v-model="formData.credentials[field.field_name]" :id="field.field_name" class="block w-full px-3 py-1.5 border border-gray-300 dark:border-gray-600 rounded-md focus:outline-none focus:border-blue-500 text-sm bg-white dark:bg-gray-800 text-gray-900 dark:text-gray-100 placeholder:text-ink-subtle dark:placeholder:text-gray-500" :placeholder="credentialPlaceholder(field)" rows="3" />
                <input v-else-if="uiType(field) === 'password' || field.type === 'password'" type="password" v-model="formData.credentials[field.field_name]" :id="field.field_name" class="block w-full px-3 py-1.5 border border-gray-300 dark:border-gray-600 rounded-md focus:outline-none focus:border-blue-500 text-sm bg-white dark:bg-gray-800 text-gray-900 dark:text-gray-100 placeholder:text-ink-subtle dark:placeholder:text-gray-500" :placeholder="credentialPlaceholder(field)" />
                <!-- Fallback for schemas without ui:type — without this the field
                     would not render at all. Secret-looking names get masked. -->
                <input v-else :type="isPasswordField(field.field_name) ? 'password' : 'text'" v-model="formData.credentials[field.field_name]" :id="field.field_name" class="block w-full px-3 py-1.5 border border-gray-300 dark:border-gray-600 rounded-md focus:outline-none focus:border-blue-500 text-sm bg-white dark:bg-gray-800 text-gray-900 dark:text-gray-100 placeholder:text-ink-subtle dark:placeholder:text-gray-500" :placeholder="credentialPlaceholder(field)" />
                <FieldHint v-if="embedded" :text="field.description" class="connection-hint" />
                <div v-if="selectedType === 'remote_ssh' && field.field_name === 'private_key'" class="mt-2">
                  <UButton color="gray" variant="soft" size="xs" @click="privateKeyFileInput?.click()">{{ $t('data.sshSetup.upload') }}</UButton>
                  <input :ref="el => { privateKeyFileInput = el as HTMLInputElement }" type="file" class="hidden" :aria-label="$t('data.sshSetup.upload')" @change="uploadPrivateKey" />
                  <p v-if="keyUploadError" role="alert" class="mt-1 text-xs text-red-600">{{ keyUploadError }}</p>
                </div>
              </div>
            </template>
          </div>

          <p v-if="signInOnly && (isCreateMode || isCreateConnectionOnly || isConnectionEdit)" class="text-xs text-ink-muted mb-2 mt-4" data-testid="sign-in-only-hint">{{ signsMembersInByEmail ? $t('data.memberEmailHint') : $t('data.signInOnlyHint') }}</p>
          <div v-if="signsMembersInByEmail && (isCreateMode || isCreateConnectionOnly || isConnectionEdit)" class="mb-3" data-testid="test-as-email">
            <label for="test_as_email" class="block text-sm font-medium text-ink mb-1">{{ $t('data.testAsEmail') }}</label>
            <p class="text-xs text-ink-muted mb-2">{{ $t('data.testAsEmailHint') }}</p>
            <input id="test_as_email" v-model="testAsEmail" type="email" autocomplete="off" :placeholder="$t('data.testAsEmailPlaceholder')" class="block w-full rounded-md border border-line bg-surface px-3 py-2 text-sm text-ink" />
          </div>
          <div v-if="showRequireUserAuth && (isCreateMode || isCreateConnectionOnly || isConnectionEdit)" class="connection-auth-toggle flex items-center gap-2 mb-2" :class="showSystemCredentialFields ? 'mt-4' : ''">
            <UToggle color="blue" v-model="require_user_auth" @change="clearTestResult()" />
            <span class="text-xs text-gray-700 dark:text-gray-300">{{ $t('data.requireUserAuth') }}</span>
          </div>
          <p v-if="userAuthWithoutSystemCredentials" class="text-xs text-ink-muted mb-2" data-testid="user-auth-no-system-credentials-hint">{{ $t('data.userAuthNoSystemCredentialsHint') }}</p>

          <!-- Per-user auth for a shared secret that can act as any account
               (Qlik certificate): bind identity fields to member attributes. -->
          <MemberIdentityBindings
            v-if="showMemberBindings"
            v-model="memberBindings"
            :fields="bindableFields"
            :fixed-values="formData.credentials"
            :connection-id="isConnectionEdit ? props.connectionId : undefined"
            :read-only="readOnly"
            @valid="memberBindingsValid = $event"
          />

          <!-- OAuth credential overrides (only visible when user auth is enabled) -->
          <template v-if="!credentialsLocked && require_user_auth && oauthCredentialFields.length">
            <div class="border-t border-gray-200 dark:border-gray-700 mt-3 pt-3">
              <div class="text-xs font-medium text-gray-500 dark:text-gray-400 mb-2">{{ $t('data.oauthCredentialsOptional') }}</div>
              <p class="text-xs text-ink-muted mb-2">{{ $t('data.oauthCredentialsHint') }}</p>
              <template v-for="field in oauthCredentialFields" :key="field.field_name">
                <div class="mb-2" @input="clearTestResult()">
                  <label :for="field.field_name" class="block text-xs text-gray-700 dark:text-gray-300 mb-1">{{ field.title || field.field_name }}</label>
                  <input v-if="uiType(field) === 'string'" type="text" v-model="formData.credentials[field.field_name]" :id="field.field_name" class="block w-full px-3 py-1.5 border border-gray-300 dark:border-gray-600 rounded-md focus:outline-none focus:border-blue-500 text-sm bg-white dark:bg-gray-800 text-gray-900 dark:text-gray-100 placeholder:text-ink-subtle dark:placeholder:text-gray-500" :placeholder="credentialPlaceholder(field)" />
                  <input v-else-if="uiType(field) === 'password' || field.type === 'password'" type="password" v-model="formData.credentials[field.field_name]" :id="field.field_name" class="block w-full px-3 py-1.5 border border-gray-300 dark:border-gray-600 rounded-md focus:outline-none focus:border-blue-500 text-sm bg-white dark:bg-gray-800 text-gray-900 dark:text-gray-100 placeholder:text-ink-subtle dark:placeholder:text-gray-500" :placeholder="credentialPlaceholder(field)" />
                </div>
              </template>
            </div>
          </template>

        </div>

        <SSHServerVerification v-if="group.name === credentialsAfter && selectedType === 'remote_ssh'"
          :connection-id="isConnectionEdit ? props.connectionId : undefined" :host="formData.config.host" :port="formData.config.port || 22" v-model="formData.config.host_public_key" />
        </template>

        <div v-if="!embedded" class="pt-1">
          <div v-if="showLLMToggle !== false" class="flex items-center gap-2 mb-2">
            <UToggle color="blue" v-model="use_llm_onboarding" />
            <span class="text-xs text-gray-700 dark:text-gray-300">{{ $t('data.useLlmToLearn') }}</span>
          </div>
          <div v-if="testResultLevel !== null" class="mb-2">
            <div
              :class="{
                'text-green-600': testResultLevel === 'success',
                'text-amber-600': testResultLevel === 'warning',
                'text-red-600': testResultLevel === 'error',
              }"
              class="text-xs break-words line-clamp-3"
            >
              {{ testResultMessage }}
            </div>
          </div>
          <div class="flex items-center justify-end gap-2 mt-3">
            <UTooltip v-if="showTestButton !== false" :text="$t('data.testCharges')">
              <UButton variant="soft" color="gray" class="bg-white dark:bg-gray-900 border border-gray-300 dark:border-gray-600 rounded-lg px-3 py-1.5 text-xs hover:bg-gray-50 dark:hover:bg-gray-800" :disabled="isTestingConnection" @click="testConnection">
                <template v-if="isTestingConnection">
                  <Spinner />
                  {{ $t('data.testing') }}
                </template>
                <template v-else>
                  {{ $t('data.testConnection') }}
                </template>
              </UButton>
            </UTooltip>

            <UTooltip :text="!connectionTestPassed ? $t('data.passTestFirst') : ''">
              <UButton type="submit" :disabled="submitting || !connectionTestPassed">
                <span v-if="submitting">{{ $t('data.saving') }}</span>
                <span v-else>{{ $t('data.saveAndContinue') }}</span>
              </UButton>
            </UTooltip>
          </div>
        </div>
      </form>
      </fieldset>
    </div>
  </div>

</template>

<script setup lang="ts">
import Spinner from '@/components/Spinner.vue'
import SSHServerVerification from './SSHServerVerification.vue'
import SetupGuide from './SetupGuide.vue'
import FieldHint from '~/components/connections/FieldHint.vue'
import MemberIdentityBindings from '@/components/datasources/MemberIdentityBindings.vue'
import { useEnterprise } from '~/ee/composables/useEnterprise'
import { catalogMessage, useErrorMessage } from '~/composables/useErrorMessage'

const { isLicensed } = useEnterprise()

const props = defineProps<{
  readOnly?: boolean,
  unifiedEdit?: boolean,
  mode?: 'onboarding'|'create'|'edit'|'create_connection_only',
  initialType?: string,
  initialName?: string,
  dataSourceId?: string,
  connectionId?: string,
  initialValues?: any,
  showTestButton?: boolean,
  showLLMToggle?: boolean,
  allowNameEdit?: boolean,
  forceShowSystemCredentials?: boolean,
  showRequireUserAuthToggle?: boolean,
  initialRequireUserAuth?: boolean,
  embedded?: boolean,
  hideHeader?: boolean
}>()
const emit = defineEmits<{ (e: 'state', state: { busy: boolean; error: string; warning: string; message: string; settingsChanged: boolean }): void; (e: 'submitted', payload: any): void; (e: 'success', dataSource: any): void; (e: 'change:type', type: string): void; (e: 'change:auth', authType: string | null): void }>()

const toast = useToast()
const route = useRoute()
const { t, te } = useI18n()
const { getErrorMessage } = useErrorMessage()

const available_ds = ref<any[]>([])
const selectedType = ref<string>(String(props.initialType || (typeof route.query.type === 'string' ? route.query.type : '')))
const name = ref(String(props.initialName || ''))
const fields = ref<any>({ config: null, credentials: null, auth: null, credentials_by_auth: null })

const formData = reactive<{ config: Record<string, any>; credentials: Record<string, any> }>({ config: {}, credentials: {} })
// Editable rows backing any `ui:type: keyvalue` config field, keyed by field name.
// The flat object in formData.config stays the source of truth that gets submitted;
// these rows are just the UI representation we sync back on every edit.
// `savedName` marks a row of a `secret_keyvalue` field that is saved on the
// server: its value never comes back, and an empty value box keeps it.
const kvRowsMap = reactive<Record<string, Array<{ k: string; v: string; savedName?: string }>>>({})

// Names saved on the server per `secret_keyvalue` field, taken from the
// connection as loaded (the API returns each saved name with an empty value).
const savedSecretNames = reactive<Record<string, string[]>>({})

function captureSavedSecretNames(savedConfig: Record<string, any>) {
  const configProps = fields.value?.config?.properties || {}
  for (const [fieldName, schema] of Object.entries<any>(configProps)) {
    if (schema?.['ui:type'] !== 'secret_keyvalue') continue
    const saved = savedConfig?.[fieldName]
    savedSecretNames[fieldName] = saved && typeof saved === 'object' && !Array.isArray(saved) ? Object.keys(saved) : []
  }
}

function isKeyValueType(t: any): boolean {
  return t === 'keyvalue' || t === 'secret_keyvalue'
}

function kvRowSaved(row: { k: string; v: string; savedName?: string }): boolean {
  return !!row.savedName && row.savedName === String(row.k || '').trim()
}

function kvInit(fieldName: string, secret: boolean = false) {
  const cur = (formData.config as any)[fieldName]
  const rows: Array<{ k: string; v: string; savedName?: string }> = []
  if (cur && typeof cur === 'object' && !Array.isArray(cur)) {
    for (const [k, v] of Object.entries(cur)) {
      const value = v == null ? '' : String(v)
      const saved = secret && value === '' && (savedSecretNames[fieldName] || []).includes(k)
      rows.push(saved ? { k, v: '', savedName: k } : { k, v: value })
    }
  }
  // Start collapsed (just the "+ Add parameter" button) when there's nothing to show.
  kvRowsMap[fieldName] = rows
  kvSync(fieldName)
}

function kvSync(fieldName: string) {
  const obj: Record<string, string> = {}
  for (const row of kvRowsMap[fieldName] || []) {
    const key = String(row.k || '').trim()
    if (key) obj[key] = row.v == null ? '' : String(row.v)
  }
  ;(formData.config as any)[fieldName] = obj
}

function kvAdd(fieldName: string) {
  if (!kvRowsMap[fieldName]) kvRowsMap[fieldName] = []
  kvRowsMap[fieldName].push({ k: '', v: '' })
}

function kvRemove(fieldName: string, idx: number) {
  const rows = kvRowsMap[fieldName] || []
  rows.splice(idx, 1)
  kvSync(fieldName)
  clearTestResult()
}

// Initialize key-value editors for any keyvalue config fields in the active schema.
function initKeyValueFields() {
  const configProps = fields.value?.config?.properties || {}
  for (const [fieldName, schema] of Object.entries<any>(configProps)) {
    if (isKeyValueType(schema?.['ui:type'])) kvInit(fieldName, schema?.['ui:type'] === 'secret_keyvalue')
  }
}

// JSON editors for object/array config fields (custom headers, endpoints, …).
// formData.config stays the source of truth; jsonTextMap is the editable string
// representation we parse back on every edit.
const jsonTextMap = reactive<Record<string, string>>({})
const jsonErrorMap = reactive<Record<string, boolean>>({})

function isJsonField(field: any): boolean {
  const t = field?.type
  return ((t === 'object' || t === 'array') || uiType(field) === 'json') && !isKeyValueType(uiType(field))
}

function jsonInit(field: any) {
  const fn = field.field_name
  const cur = (formData.config as any)[fn]
  jsonTextMap[fn] = (cur == null || cur === '') ? '' : JSON.stringify(cur, null, 2)
  jsonErrorMap[fn] = false
}

function jsonSync(field: any) {
  const fn = field.field_name
  const txt = jsonTextMap[fn] ?? ''
  if (!txt.trim()) {
    ;(formData.config as any)[fn] = field.type === 'array' ? [] : {}
    jsonErrorMap[fn] = false
    clearTestResult()
    return
  }
  try {
    ;(formData.config as any)[fn] = JSON.parse(txt)
    jsonErrorMap[fn] = false
  } catch {
    jsonErrorMap[fn] = true
  }
  clearTestResult()
}

function initJsonFields() {
  const configProps = fields.value?.config?.properties || {}
  for (const [fieldName, schema] of Object.entries<any>(configProps)) {
    const field = { field_name: fieldName, ...schema }
    if (isJsonField(field)) jsonInit(field)
  }
}
const selectedAuth = ref<string | undefined>(undefined)
const is_public = ref(false)
const require_user_auth = ref(Boolean(props.initialRequireUserAuth))
const use_llm_onboarding = ref(true)
const submitting = ref(false)
const isTestingConnection = ref(false)
const connectionTestPassed = ref(false)
// The settings for which the "your own sign-in was refused, save anyway?" warning is on screen.
const refusedSignInShownFor = ref('')
// Optional: the email one connection test signs in as, for an admin who has no
// account on a source that signs members in by email. Sent with the test only.
const testAsEmail = ref('')
const testResultMessage = ref('')
// null = untested, 'success' = fully OK, 'warning' = savable but service
// account can't query (per-user connections rely on each user's own sign-in),
// 'error' = not savable.
const testResultLevel = ref<'success' | 'warning' | 'error' | null>(null)
const preserveOnNextFetch = ref(false)

const auth_policy = computed(() => (require_user_auth.value ? 'user_required' : 'system_only'))
const isEditMode = computed(() => props.mode === 'edit')
const isCreateMode = computed(() => props.mode === 'create')
const isCreateConnectionOnly = computed(() => props.mode === 'create_connection_only')
const isConnectionEdit = computed(() => isEditMode.value && !!props.connectionId)

// Credentials lock state: locked by default in edit mode when credentials already exist
const hasExistingCredentials = computed(() => isConnectionEdit.value && props.initialValues?.has_credentials)
const credentialsLocked = ref(false)
const savedCredentialValues = ref<Record<string, any>>({})
const savedCredentialAuth = ref<string | undefined>()
const testedSettings = ref('')
// The settings as loaded from the server; an unchanged edit form tests these.
const savedSettings = ref('')
const settingsSignature = () => JSON.stringify([formData.config, formData.credentials, selectedAuth.value, require_user_auth.value])
const settingsChanged = computed(() => !!testedSettings.value && testedSettings.value !== settingsSignature())

function unlockCredentials() {
  savedCredentialAuth.value = selectedAuth.value
  credentialsLocked.value = false
}

function lockCredentials() {
  selectedAuth.value = savedCredentialAuth.value
  credentialsLocked.value = true
  formData.credentials = { ...savedCredentialValues.value }
  clearTestResult()
}

// Hidden when the type has no user-scoped auth variant (e.g. Kubernetes: one
// system service-account token) — `supports_user_auth` from the fields
// response; missing (older backend) means "don't hide".
const typeSupportsUserAuth = computed(() => fields.value?.supports_user_auth !== false)
// An auth method only users can sign in through (GitLab's OAuth application)
// makes the connection per-user by construction: no toggle, always on. The
// backend enforces the same rule whatever the form sends.
const signInOnly = computed(() => !!selectedAuth.value && (fields.value?.sign_in_only_auth || []).includes(selectedAuth.value))
// Such a variant may sign each member in by their own BOW login email (KMS
// Lighthouse secret key): nobody signs in at all, so the hint says that.
const signsMembersInByEmail = computed(() => !!selectedAuth.value && fields.value?.member_identity_auth?.[selectedAuth.value] === 'email')
const showRequireUserAuth = computed(() => (props.showRequireUserAuthToggle !== false) && isLicensed.value && typeSupportsUserAuth.value && !signInOnly.value)
watch(typeSupportsUserAuth, (ok) => { if (!ok) require_user_auth.value = false })
watch(signInOnly, (on, was) => {
  if (on) require_user_auth.value = true
  else if (was) require_user_auth.value = Boolean(props.initialRequireUserAuth)
}, { immediate: true })

// Preserve catalog fallback to English, then use the schema's readable label
// when the backend knows a field that this frontend catalog does not yet know.
function schemaTranslation(key?: string): string | undefined {
  return key && (te(key) || te(key, 'en')) ? t(key) : undefined
}

// `ui:showWhen: {config_field: value}` — a field that only applies while
// another setting has that value (AppDynamics Analytics settings appear once
// Analytics is switched on). Works for config and credential fields alike.
function shownByConfig(field: any): boolean {
  const when = field?.['ui:showWhen']
  if (!when || typeof when !== 'object') return true
  // `auth_type` is the selected authentication method, which the form keeps
  // outside the config: a setting that belongs to one method (the KMS hash
  // formula of the secret key sign-in) shows only while that method is picked.
  return Object.entries(when).every(([key, expected]) => key === 'auth_type'
    ? selectedAuth.value === expected
    : (formData.config[key] ?? false) === expected)
}

const configFields = computed(() => {
  if (!fields.value?.config?.properties) return [] as any[]
  return Object.entries(fields.value.config.properties)
    .map(([field_name, schema]: any) => ({
      field_name, ...schema,
      title: schemaTranslation(schema['ui:titleKey']) ?? schema.title,
      description: schemaTranslation(schema['ui:descriptionKey']) ?? schema.description,
    }))
    // Hide fields explicitly marked ui:hidden (e.g. deprecated/back-compat).
    .filter((f: any) => !(f['ui:hidden'] === true))
    .filter(shownByConfig)
    .sort((a: any, b: any) => (a['ui:order'] ?? 0) - (b['ui:order'] ?? 0))
})

const advancedOpen = ref(false)
function isToggleField(field: any): boolean {
  return field?.type === 'boolean' || uiType(field) === 'boolean' || uiType(field) === 'toggle'
}
// The embedded form (the add / manage dialogs) keeps a long schema short: what
// a connection cannot be made without stays in view, the rest folds under
// "Optional settings". A connector with only a couple of optional fields keeps
// them in view: a fold that hides two inputs costs more than it saves.
const OPTIONAL_FOLD_MIN = 3
const configGroups = computed(() => {
  if (!fields.value?.config) return [{ name: 'main', fields: [] }]
  if (!['remote_ssh', 'remote_smb'].includes(selectedType.value)) {
    if (props.embedded) {
      const required = new Set<string>(fields.value.config.required || [])
      const needed = (f: any) => required.has(f.field_name) || (f.field_name === 'port' && required.has('host'))
      const marked = configFields.value.filter((f: any) => f['ui:advanced'] === true)
      const optional = configFields.value.filter((f: any) => f['ui:advanced'] !== true && !needed(f))
      const hasNeeded = configFields.value.some(needed)
      const fold = hasNeeded && optional.length >= OPTIONAL_FOLD_MIN ? [...optional, ...marked] : marked
      if (!fold.length) return [{ name: 'main', fields: configFields.value }]
      return [
        { name: 'main', fields: configFields.value.filter((f: any) => !fold.includes(f)) },
        { name: 'advanced', fields: configFields.value.filter((f: any) => fold.includes(f)) },
      ]
    }
    // Fields a connector marks `ui:advanced` fold under "Advanced settings".
    const advanced = configFields.value.filter((f: any) => f['ui:advanced'] === true)
    if (!advanced.length) return [{ name: 'main', fields: configFields.value }]
    return [
      { name: 'main', fields: configFields.value.filter((f: any) => f['ui:advanced'] !== true) },
      { name: 'advanced', fields: advanced },
    ]
  }
  const main = ['host', 'port', 'operating_system', 'share']
  return [
    { name: 'main', fields: main.flatMap(name => configFields.value.filter(f => f.field_name === name)) },
    { name: 'advanced', fields: configFields.value.filter(f => !main.includes(f.field_name) && (f.field_name !== 'reader_path' || formData.config.inspection_mode === 'restricted_reader')) },
  ]
})

// Where the sign-in section goes: after the main fields (the page layout), or
// after every group (the embedded layout, through a trailing slot).
const credentialsAfter = computed(() => (props.embedded ? 'credentials' : 'main'))
const orderedGroups = computed<Array<{ name: string; fields: any[] }>>(() =>
  props.embedded ? [...configGroups.value, { name: 'credentials', fields: [] }] : configGroups.value)

// A saved connection with an optional setting changed from its default opens
// with the fold expanded: what is in effect should not be hidden.
function openFoldForSavedValues() {
  const folded = configGroups.value.find(g => g.name === 'advanced')?.fields || []
  const properties = fields.value?.config?.properties || {}
  advancedOpen.value = folded.some((f: any) => {
    const value = (formData.config as any)[f.field_name]
    const fallback = properties[f.field_name]?.default
    if (value === undefined || value === null || value === '') return false
    return JSON.stringify(value) !== JSON.stringify(fallback ?? '')
  })
}

const authOptions = computed(() => {
  const authMeta = fields.value?.auth
  if (!authMeta) return [] as Array<{ label: string; value: string }>
  const opts: Array<{ label: string; value: string }> = []
  const byAuth = authMeta.by_auth || {}
  for (const key of Object.keys(byAuth)) {
    const label = (byAuth[key]?.title as string) || key
    opts.push({ label, value: key })
  }
  return opts
})

// Per-user connections of some types (Exchange Server) hold no shared account:
// each member signs in with their own, so there is nothing to enter here.
const userAuthWithoutSystemCredentials = computed(() =>
  !!fields.value?.user_auth_without_system_credentials && require_user_auth.value)
const showSystemCredentialFields = computed(() =>
  !!props.forceShowSystemCredentials && !userAuthWithoutSystemCredentials.value)
// Under such a policy the method must be one members can sign in with.
watch(userAuthWithoutSystemCredentials, (on) => {
  if (!on) return
  const byAuth = fields.value?.auth?.by_auth || {}
  if (selectedAuth.value && (byAuth[selectedAuth.value]?.scopes || []).includes('user')) return
  const member = Object.keys(byAuth).find((k) => (byAuth[k]?.scopes || []).includes('user'))
  if (member && member !== selectedAuth.value) {
    selectedAuth.value = member
    handleAuthChange()
  }
}, { immediate: true })

const credentialFields = computed(() => {
  const byAuth = fields.value?.credentials_by_auth
  const active = byAuth && selectedAuth.value ? byAuth[selectedAuth.value] : null
  const credsSchema = active || fields.value?.credentials
  if (!credsSchema?.properties) return [] as any[]
  return Object.entries(credsSchema.properties).map(([field_name, schema]: any) => ({
    field_name, ...schema,
    title: schemaTranslation(schema['ui:titleKey']) ?? schema.title,
  }))
})

// Core credential fields (exclude oauth_* fields). A field marked ui:hidden is
// a fixed marker the auth method carries (e.g. "use the server's identity"):
// it is still sent with its schema default, there is just nothing to edit.
const coreCredentialFields = computed(() => {
  return credentialFields.value.filter((f: any) => !f.field_name.startsWith('oauth_') && f['ui:hidden'] !== true && shownByConfig(f))
})

// A credential that belongs to a switched-off setting is not sent: clear what
// was typed when its field goes away. When one appears on a saved connection,
// open the credentials for editing — the locked view would show a mask for a
// secret that was never entered.
const gatedAtLoad = ref<string[]>([])
const gatedCredentialNames = computed(() => credentialFields.value
  .filter((f: any) => f['ui:showWhen'] && shownByConfig(f)).map((f: any) => f.field_name).join(','))
watch(gatedCredentialNames, (now, before) => {
  const visible = new Set(now ? now.split(',') : [])
  for (const field of credentialFields.value) {
    if (field['ui:showWhen'] && !visible.has(field.field_name)) delete (formData.credentials as any)[field.field_name]
  }
  const appeared = [...visible].some(name => !(before || '').split(',').includes(name))
  if (appeared && credentialsLocked.value && ![...visible].every(name => gatedAtLoad.value.includes(name))) unlockCredentials()
})

// One line of help for auth methods that are set up outside this form. The
// server sends an English default; the locale catalog wins when it has
// `data.authDescriptions.<type>.<auth>`.
const authDescription = computed(() => {
  const auth = selectedAuth.value
  if (!auth) return ''
  const k = `data.authDescriptions.${selectedType.value}.${auth}`
  return te(k) ? t(k) : String(fields.value?.auth?.by_auth?.[auth]?.description || '')
})

// Fields an admin may bind to a member attribute under per-user auth.
const bindableFields = computed(() => credentialFields.value.filter((f: any) => f['ui:memberBindable'] === true))
const showMemberBindings = computed(() => showRequireUserAuth.value && require_user_auth.value && bindableFields.value.length > 0
  && (isCreateMode.value || isCreateConnectionOnly.value || isConnectionEdit.value))
const memberBindings = ref<Record<string, string>>({})
const memberBindingsValid = ref(true)
function withMemberBindings(payload: any) {
  if (bindableFields.value.length) payload.member_bindings = { ...memberBindings.value }
  return payload
}

// OAuth override fields (only oauth_* fields, shown separately when user auth is enabled)
const oauthCredentialFields = computed(() => {
  return credentialFields.value.filter((f: any) => f.field_name.startsWith('oauth_'))
})

const selectedTitle = computed(() => {
  const match = (available_ds.value || []).find((x: any) => String(x.type) === String(selectedType.value))
  return match?.title || selectedType.value
})

function setArrayOption(name: string, option: string, enabled: boolean) {
  const values = new Set<string>(formData.config[name] || [])
  if (enabled) values.add(option)
  else values.delete(option)
  formData.config[name] = [...values]
  clearTestResult()
}

function fieldOptions(field: any): Array<{ value: string | number | boolean; label: string }> {
  const options = [field.enum, field['ui:options'], field.options]
    .find(value => Array.isArray(value) && value.length) || []
  return options.map((option: any) => {
    const value = typeof option === 'object' && option !== null ? option.value : option
    const labelKey = field['ui:enumLabelKeys']?.[String(value)]
    const label = schemaTranslation(labelKey)
      ?? field['ui:enumLabels']?.[String(value)]
      ?? (typeof option === 'object' && option !== null ? option.label : undefined)
      ?? String(value)
    return { value, label }
  })
}

function isSecretField(field: any) {
  return uiType(field) === 'password' || field.type === 'password' || isPasswordField(field.field_name)
}

function credentialPlaceholder(field: any) {
  if (props.readOnly && hasExistingCredentials.value && isSecretField(field)) return '••••••••'
  return hasExistingCredentials.value && isSecretField(field) ? t('data.keepSavedSecret') : field.title || field.field_name
}

function isPasswordField(fieldName: string) {
  const s = String(fieldName).toLowerCase()
  return s.includes('password') || s.includes('secret') || s.includes('token') || s.includes('key')
}

// Normalize UI type across schema variants: supports `ui:type`, `uiType`, `ui_type`, and `ui`.
function uiType(field: any): string | undefined {
  try {
    const raw: any = (field && (field['ui:type'] ?? field.uiType ?? field.ui_type ?? field.ui))
    if (raw == null) return undefined
    const val = String(raw).trim().toLowerCase()
    return val || undefined
  } catch {
    return undefined
  }
}

async function fetchAvailable() {
  const res = await useMyFetch('/available_data_sources', { method: 'GET' })
  available_ds.value = (res.data as any)?.value || []
  if (!selectedType.value && available_ds.value.length) selectedType.value = String(available_ds.value[0]?.type || '')
  if (selectedType.value) await fetchFields()
}

async function fetchFields() {
  if (!selectedType.value) return
  try {
    // Admin connection setup always shows system-scoped auth variants (service principal,
    // username/password, etc.) regardless of the "require user auth" toggle. The toggle
    // only determines what gets persisted on the connection (auth_policy/allowed_user_auth_modes);
    // admins still need to configure the system credentials the app uses for OAuth app registration.
    const res = await useMyFetch(`/data_sources/${selectedType.value}/fields?auth_policy=system_only` as any, { method: 'GET' })
    fields.value = (res.data as any)?.value || { config: null, credentials: null }
    // set default auth
    const authMeta = fields.value?.auth
    if (authMeta && !selectedAuth.value) selectedAuth.value = authMeta.default || undefined
    const shouldSkipHydration = preserveOnNextFetch.value
    initFormDefaults(preserveOnNextFetch.value)
    initKeyValueFields()
    initJsonFields()
    preserveOnNextFetch.value = false
    emit('change:type', selectedType.value)
    // hydrate initial values in edit mode (skip if user just toggled auth policy)
    if (isEditMode.value && props.initialValues && !shouldSkipHydration) {
      try {
        const iv = props.initialValues || {}
        name.value = iv.name || name.value
        is_public.value = typeof iv.is_public === 'boolean' ? iv.is_public : is_public.value
        require_user_auth.value = (iv.auth_policy === 'user_required')
        selectedAuth.value = iv.config?.auth_type || selectedAuth.value
        // The saved method may no longer be offered (one the operator has
        // since turned off). Fall back to the default so the fields shown and
        // the method sent agree, and the admin can move the connection off it.
        if (authMeta?.by_auth && selectedAuth.value && !(selectedAuth.value in authMeta.by_auth)) selectedAuth.value = authMeta.default || undefined
        memberBindings.value = { ...(iv.member_bindings || {}) }
        // Exclude auth_type from hydrated config to avoid sending it during tests
        const { auth_type: _ignoredAuthType, ...restConfig } = (iv.config || {})
        formData.config = { ...formData.config, ...restConfig }
        captureSavedSecretNames(restConfig)
        initKeyValueFields()
        initJsonFields()
        formData.credentials = { ...formData.credentials, ...(iv.credentials_meta || {}), ...(iv.credentials || {}) }
        savedCredentialValues.value = { ...formData.credentials }
        gatedAtLoad.value = gatedCredentialNames.value ? gatedCredentialNames.value.split(',') : []
        testedSettings.value = settingsSignature()
        savedSettings.value = testedSettings.value
        connectionTestPassed.value = true
        // Lock credentials if they already exist on the server
        if (iv.has_credentials && !props.unifiedEdit) {
          credentialsLocked.value = true
        }
        if (props.embedded) openFoldForSavedValues()
      } catch {}
    }
  } catch (e) {
    fields.value = { config: null, credentials: null }
  }
}

function initFormDefaults(preserveExisting: boolean = false) {
  const previousConfig = preserveExisting ? { ...(formData.config as any) } : {}
  const previousCredentials = preserveExisting ? { ...(formData.credentials as any) } : {}

  const nextConfig: Record<string, any> = {}
  const configProps = fields.value?.config?.properties || null
  if (configProps) {
    Object.entries(configProps).forEach(([k, v]: any) => {
      if (isKeyValueType(v?.['ui:type'])) nextConfig[k] = (v?.default && typeof v.default === 'object') ? { ...v.default } : {}
      else if (v?.type === 'object' || v?.type === 'array' || v?.['ui:type'] === 'json') nextConfig[k] = (v?.default != null) ? v.default : (v?.type === 'object' ? {} : [])
      else nextConfig[k] = v?.default ?? ''
    })
    if (preserveExisting) {
      Object.keys(configProps).forEach((k: string) => {
        if (Object.prototype.hasOwnProperty.call(previousConfig, k)) nextConfig[k] = previousConfig[k]
      })
    }
  }
  formData.config = nextConfig as any

  const byAuth = fields.value?.credentials_by_auth
  const active = byAuth && selectedAuth.value ? byAuth[selectedAuth.value] : null
  const credsSchema = active || fields.value?.credentials
  const nextCreds: Record<string, any> = {}
  const credProps = credsSchema?.properties || null
  if (credProps) {
    Object.entries(credProps).forEach(([k, v]: any) => {
      const t = v?.type
      if (t === 'boolean') nextCreds[k] = typeof v.default === 'boolean' ? v.default : false
      else if (t === 'integer' || v?.['ui:type'] === 'number') nextCreds[k] = typeof v.default === 'number' ? v.default : undefined
      else nextCreds[k] = v?.default ?? ''
    })
    if (preserveExisting) {
      Object.keys(credProps).forEach((k: string) => {
        if (Object.prototype.hasOwnProperty.call(previousCredentials, k)) nextCreds[k] = previousCredentials[k]
      })
    }
  }
  formData.credentials = nextCreds as any
}

function handleAuthChange() {
  // Preserve config values while resetting credentials for the new auth mode
  const keepConfig = { ...(formData.config as any) }
  formData.credentials = {} as any
  initFormDefaults(false)
  // Restore config so only credentials are reset
  formData.config = keepConfig as any
  clearTestResult()
  emit('change:auth', selectedAuth.value ?? null)
}

// Strip empty-string credential values (e.g., optional oauth_client_id left blank)
function cleanCredentials(creds: Record<string, any>): Record<string, any> {
  return Object.fromEntries(Object.entries(creds).filter(([_, v]) => v != null && v !== ''))
}

function editedCredentials() {
  const edited: Record<string, any> = Object.fromEntries(Object.entries(cleanCredentials(formData.credentials)).filter(([key, value]) => value !== savedCredentialValues.value[key]))
  // A blank box normally means "keep what is saved" (that is how secrets stay
  // untouched). A visible, non-secret field the admin emptied is different: it
  // had a value on screen and they removed it, so say so with an explicit null.
  for (const field of coreCredentialFields.value) {
    const key = field.field_name
    const saved = savedCredentialValues.value[key]
    const current = (formData.credentials as any)[key]
    if (!isSecretField(field) && typeof saved === 'string' && saved !== '' && (current == null || current === '')) edited[key] = null
  }
  return edited
}

// Blank inputs are stripped by cleanCredentials, so a required-but-empty field
// reaches the API as a *missing* key and comes back as a 422 listing it by
// name. That is precise information; showing only "Connection failed" for it
// sent people hunting through Salesforce for a credential problem when the
// real answer was an empty box on this form. Turn the field paths back into
// the labels rendered above.
function fieldLabel(name: string): string {
  const match = [...credentialFields.value, ...configFields.value]
    .find((f: any) => f.field_name === name)
  return match?.title || name
}

function describeApiError(err: any): string | null {
  const payload = err?.data ?? err?.response?._data
  const localized = payload ? catalogMessage(payload, t, te) : null
  if (localized) return localized
  const detail = payload?.detail
  if (!detail) return null
  // A server error is deliberately generic ("Internal server error"); its
  // request id is what lets an operator find the real cause in the logs.
  const requestId = err?.data?.request_id ?? err?.response?._data?.request_id
  if (typeof detail === 'string') return requestId ? t('data.errorWithReference', { message: detail, id: requestId }) : detail
  if (!Array.isArray(detail)) return null
  const parts = detail.map((d: any) => {
    const loc = Array.isArray(d?.loc) ? d.loc : []
    const name = loc.length ? String(loc[loc.length - 1]) : ''
    const msg = String(d?.msg || '').replace(/^Value error,\s*/, '')
    if (!name || name === 'body') return msg
    return `${fieldLabel(name)}: ${msg}`
  }).filter(Boolean)
  return parts.length ? parts.join('; ') : null
}

const privateKeyFileInput = ref<HTMLInputElement | null>(null)
const keyUploadError = ref('')
let uploadGeneration = 0
watch(selectedAuth, () => { uploadGeneration++; keyUploadError.value = '' })
async function uploadPrivateKey(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  const generation = ++uploadGeneration
  const auth = selectedAuth.value
  keyUploadError.value = ''
  try {
    if (file.size > 65536) throw new Error('Invalid key file')
    const value = await file.text()
    if (!/^-----BEGIN (?:(?:OPENSSH|RSA|EC|DSA|ENCRYPTED) )?PRIVATE KEY-----[\r\n]/.test(value.trim())) throw new Error('Invalid key file')
    if (generation !== uploadGeneration || selectedAuth.value !== auth || credentialsLocked.value) return
    formData.credentials.private_key = value.trim() + '\n'
    clearTestResult()
  } catch {
    if (generation === uploadGeneration) keyUploadError.value = t('data.sshSetup.uploadInvalid')
  }
}
function validateRemoteSetup(): string | null {
  if (selectedType.value !== 'remote_ssh') return null
  if (!formData.config.host_public_key?.trim()) return t('data.sshSetup.keyRequired')
  const missing = (fields.value?.config?.required || []).filter((key: string) => !String(formData.config[key] ?? '').trim())
  if (!credentialsLocked.value && showSystemCredentialFields.value) {
    const schema = fields.value?.credentials_by_auth?.[selectedAuth.value || ''] || fields.value?.credentials
    missing.push(...(schema?.required || []).filter((key: string) => !String(formData.credentials[key] ?? '').trim()))
  }
  return missing.length ? t('data.sshSetup.required', { fields: missing.map(fieldLabel).join(', ') }) : null
}

const formElement = ref<HTMLFormElement | null>(null)
const submitError = ref('')
watch([submitting, isTestingConnection, submitError, testResultMessage, testResultLevel, settingsChanged, require_user_auth], () => {
  emit('state', { busy: submitting.value || isTestingConnection.value, error: submitError.value || (testResultLevel.value === 'error' ? testResultMessage.value : ''), warning: testResultLevel.value === 'warning' ? testResultMessage.value : '', message: testResultLevel.value === 'success' ? testResultMessage.value : '', settingsChanged: settingsChanged.value, requireUserAuth: require_user_auth.value })
})
defineExpose({ connect: () => formElement.value?.requestSubmit(), test: testConnection })

async function onSubmit() {
  if (submitting.value || isTestingConnection.value || !selectedType.value) return
  submitError.value = ''
  const validation = validateRemoteSetup()
  if (validation) { submitError.value = validation; return }
  if (props.embedded) {
    // One button tests and saves. A warning the admin has to read first (the
    // source refused their own sign-in) stops the first press; pressing again
    // with the same settings saves without sending the sign-in a second time.
    const confirmed = !!refusedSignInShownFor.value && refusedSignInShownFor.value === settingsSignature()
    if (!confirmed) {
      await testConnection()
      if (!connectionTestPassed.value) return
      if (refusedSignInShownFor.value) return
    }
  }
  if (showMemberBindings.value && !memberBindingsValid.value) {
    submitError.value = t('data.memberIdentity.needOne')
    return
  }
  submitting.value = true
  try {
    const payload: any = withMemberBindings({
      name: name.value || selectedType.value,
      type: selectedType.value,
      config: { ...formData.config, auth_type: selectedAuth.value || undefined },
      credentials: showSystemCredentialFields.value ? cleanCredentials(formData.credentials) : {},
      is_public: is_public.value,
      auth_policy: auth_policy.value,
      generate_summary: use_llm_onboarding.value,
      generate_conversation_starters: use_llm_onboarding.value,
      generate_ai_rules: use_llm_onboarding.value,
      use_llm_sync: use_llm_onboarding.value
    })
    emit('submitted', payload)

    // Handle connection editing (uses /connections endpoint)
    if (isConnectionEdit.value && props.connectionId) {
      const connectionPayload: any = withMemberBindings({
        name: name.value || selectedType.value,
        config: { ...formData.config, auth_type: selectedAuth.value || undefined },
        auth_policy: auth_policy.value
      })
      // Only include credentials if user explicitly unlocked and edited them
      if (!credentialsLocked.value && showSystemCredentialFields.value) {
        const hasNewCredentials = Object.values(formData.credentials).some(v => v && String(v).trim())
        if (hasNewCredentials) {
          connectionPayload.credentials = editedCredentials()
        }
      }

      const res = await useMyFetch(`/connections/${props.connectionId}`, { method: 'PUT', body: JSON.stringify(connectionPayload), headers: { 'Content-Type': 'application/json' } })
      if ((res.status as any)?.value === 'success') {
        const updated = (res.data as any)?.value
        emit('success', updated)
      } else {
        const errAny = (res.error as any)
        const err = (errAny && (errAny.value || errAny)) || {}
        const detail = describeApiError(err) || getErrorMessage(err, err?.message || t('data.updateConnectionFailed'))
        submitError.value = detail
        toast.add({ title: t('data.updateConnectionFailed'), description: detail, icon: 'i-heroicons-x-circle', color: 'red' })
      }
    } else if (isEditMode.value && props.dataSourceId) {
      const res = await useMyFetch(`/data_sources/${props.dataSourceId}`, { method: 'PUT', body: JSON.stringify(payload), headers: { 'Content-Type': 'application/json' } })
      if ((res.status as any)?.value === 'success') {
        const updated = (res.data as any)?.value
        emit('success', updated)
      } else {
        const errAny = (res.error as any)
        const err = (errAny && (errAny.value || errAny)) || {}
        const detail = describeApiError(err) || getErrorMessage(err, err?.message || t('data.updateDataSourceFailed'))
        submitError.value = detail
        toast.add({ title: t('data.updateDataSourceFailed'), description: detail, icon: 'i-heroicons-x-circle', color: 'red' })
      }
    } else if (isCreateConnectionOnly.value) {
      // Create connection only (without agent)
      const connectionPayload = withMemberBindings({
        name: name.value || selectedType.value,
        type: selectedType.value,
        config: { ...formData.config, auth_type: selectedAuth.value || undefined },
        credentials: showSystemCredentialFields.value ? cleanCredentials(formData.credentials) : {},
        auth_policy: auth_policy.value
      })
      const res = await useMyFetch('/connections', { method: 'POST', body: JSON.stringify(connectionPayload), headers: { 'Content-Type': 'application/json' } })
      if ((res.status as any)?.value === 'success') {
        const created = (res.data as any)?.value
        emit('success', created)
      } else {
        const errAny = (res.error as any)
        const err = (errAny && (errAny.value || errAny)) || {}
        const detail = describeApiError(err) || getErrorMessage(err, err?.message || t('data.createConnectionFailed'))
        submitError.value = detail
        toast.add({ title: t('data.createConnectionFailed'), description: detail, icon: 'i-heroicons-x-circle', color: 'red' })
      }
    } else {
      const res = await useMyFetch('/data_sources', { method: 'POST', body: JSON.stringify(payload), headers: { 'Content-Type': 'application/json' } })
      if ((res.status as any)?.value === 'success') {
        const created = (res.data as any)?.value
        emit('success', created)
      } else {
        const errAny = (res.error as any)
        const err = (errAny && (errAny.value || errAny)) || {}
        const detail = describeApiError(err) || getErrorMessage(err, err?.message || t('data.createDataSourceFailed'))
        submitError.value = detail
        toast.add({ title: t('data.createDataSourceFailed'), description: detail, icon: 'i-heroicons-x-circle', color: 'red' })
      }
    }
  } catch (e: any) {
    submitError.value = describeApiError(e) || e?.message || t('data.unexpectedError')
    toast.add({ title: t('data.errorTitle'), description: describeApiError(e) || e?.message || t('data.unexpectedError'), icon: 'i-heroicons-x-circle', color: 'red' })
  } finally {
    submitting.value = false
  }
}

async function testConnection() {
  if (!selectedType.value || isTestingConnection.value) return
  const validation = validateRemoteSetup()
  if (validation) {
    connectionTestPassed.value = false
    testResultLevel.value = 'error'
    testResultMessage.value = validation
    return
  }
  isTestingConnection.value = true
  connectionTestPassed.value = false
  try {
    let res: any

    // When editing a connection, send current form values so the backend merges
    // new credentials with saved ones (blank fields keep existing values).
    // An unchanged form sends nothing: the test then uses the saved settings,
    // which is also the only test a connection with live access rules allows.
    if (isConnectionEdit.value && props.connectionId) {
      const overrides: any = {}
      const unchanged = !!savedSettings.value && savedSettings.value === settingsSignature()
      if (!unchanged && formData.config && Object.keys(formData.config).length > 0) {
        overrides.config = { ...formData.config, auth_type: selectedAuth.value || undefined }
      }
      // Only send credential overrides if user explicitly unlocked them
      if (!unchanged && !credentialsLocked.value && showSystemCredentialFields.value && formData.credentials && Object.keys(formData.credentials).length > 0) {
        overrides.credentials = editedCredentials()
      }
      if (signsMembersInByEmail.value && testAsEmail.value.trim()) overrides.test_as_email = testAsEmail.value.trim()
      res = await useMyFetch(`/connections/${props.connectionId}/test`, {
        method: 'POST',
        body: JSON.stringify(overrides),
        headers: { 'Content-Type': 'application/json' }
      })
    } else {
      // For new connections or data sources, test with form values
      const payload = {
        name: name.value || selectedType.value,
        type: selectedType.value,
        // Include auth_type so backend can select correct credentials schema (e.g., Snowflake keypair)
        config: { ...formData.config, auth_type: selectedAuth.value || undefined },
        credentials: showSystemCredentialFields.value ? cleanCredentials(formData.credentials) : {},
        is_public: is_public.value,
        test_as_email: (signsMembersInByEmail.value && testAsEmail.value.trim()) || undefined
      }
      res = await useMyFetch('/data_sources/test_connection', { method: 'POST', body: JSON.stringify(payload), headers: { 'Content-Type': 'application/json' } })
    }

    const data: any = (res.data as any)?.value
    const requestError = (res.error as any)?.value
    if (!data && requestError) {
      connectionTestPassed.value = false
      testResultLevel.value = 'error'
      testResultMessage.value = describeApiError(requestError) || t('data.connectionFailed')
      return
    }
    const ok = !!(data?.success)
    // A per-user (delegated) connection queries with each user's own sign-in,
    // NOT the service account. So "connected & authenticated, but the service
    // account can't query the datasets" (e.g. RLS-only workspaces, where the
    // executeQueries API rejects a service principal) is a savable state — the
    // backend signals it with `connectivity: true`. Without this, such a
    // connection could never be saved even though it's correctly configured.
    const connectivityOk = !!(data?.connectivity)
    const savableViaUserAuth = !ok && require_user_auth.value && connectivityOk
    const msg = data?.message || (ok ? t('data.connectionSuccessful') : t('data.connectionFailed'))

    testedSettings.value = settingsSignature()
    refusedSignInShownFor.value = ''
    connectionTestPassed.value = ok || savableViaUserAuth
    if (ok) {
      testResultLevel.value = 'success'
      testResultMessage.value = String(msg)
    } else if (savableViaUserAuth && userAuthWithoutSystemCredentials.value) {
      // No shared account to test with: the server answering with a sign-in
      // request is the whole check, and the message says so.
      testResultLevel.value = 'success'
      testResultMessage.value = String(msg)
    } else if (savableViaUserAuth && data?.member_refused) {
      // Members are signed in by their own email and the source refused this
      // admin's: the address answered, so the connection can be saved, but
      // the secret is unproven until a member it knows checks their access.
      testResultLevel.value = 'warning'
      testResultMessage.value = testAsEmail.value.trim()
        ? t('data.memberEmailTestRefused', { email: testAsEmail.value.trim() })
        : t('data.memberEmailSavableWarning')
      refusedSignInShownFor.value = settingsSignature()
    } else if (savableViaUserAuth) {
      testResultLevel.value = 'warning'
      testResultMessage.value = t('data.userAuthSavableWarning') + ' (' + String(msg) + ')'
    } else {
      testResultLevel.value = 'error'
      testResultMessage.value = String(msg)
    }
  } catch (e: any) {
    connectionTestPassed.value = false
    testResultLevel.value = 'error'
    testResultMessage.value = describeApiError(e) || t('data.requestFailed')
  } finally {
    isTestingConnection.value = false
  }
}

function clearTestResult() {
  submitError.value = ''
  refusedSignInShownFor.value = ''
  connectionTestPassed.value = false
  testResultMessage.value = ''
  testResultLevel.value = null
}

watch([() => formData.config, () => formData.credentials, selectedAuth, require_user_auth, testAsEmail], () => {
  clearTestResult()
}, { deep: true, flush: 'sync' })

watch(
  () => props.initialName,
  (val) => {
    const next = String(val || '')
    if (!next) return
    // If the name isn't editable externally, keep it in sync with the parent.
    // If it is editable, only initialize when empty to avoid clobbering user edits.
    if (props.allowNameEdit === false || !name.value) {
      name.value = next
    }
  }
)

onMounted(() => { fetchAvailable() })
</script>

<style scoped>
/* The embedded layout: the add / manage connection dialogs. One column of
   plain labelled fields in three sections (Connection, Optional settings,
   Sign-in), with help under each field. */
.connection-form-minimal > div { padding: 0; background: transparent; }
.connection-fields { display: flex; flex-direction: column; gap: 12px; }
.connection-form-minimal .connection-section { padding: 0; margin: 0; border: 0; background: transparent; }
.connection-form-minimal .connection-divided { margin-top: 4px; padding-top: 16px; border-top: 1px solid rgb(var(--bow-line-rgb)); border-radius: 0; }
/* Label and value share one size; weight and colour tell them apart. */
.connection-form-minimal label { display: block; font-size: 12px; line-height: 16px; font-weight: 500; margin: 0 0 4px; color: rgb(var(--bow-ink-2-rgb)); }
.connection-form-minimal input:not([type='radio']):not([type='checkbox']):not([type='file']),
.connection-form-minimal select,
.connection-form-minimal textarea { min-height: 30px; border-radius: 6px; padding: 5px 9px; font-size: 12px; line-height: 18px; color: rgb(var(--bow-ink-rgb)); border-color: rgb(var(--bow-line-strong-rgb)); box-shadow: none; transition: border-color 120ms, outline-color 120ms; }
.connection-form-minimal select { padding-inline-end: 28px; }
.connection-form-minimal input:not([type='radio']):not([type='checkbox']):focus,
.connection-form-minimal select:focus,
.connection-form-minimal textarea:focus { border-color: rgb(var(--bow-accent-500)); outline: 3px solid rgb(var(--bow-accent-500) / .18); outline-offset: 0; }
.connection-form-minimal input:disabled { color: rgb(var(--bow-ink-muted-rgb)); background: transparent; }
.connection-form-minimal .connection-config-grid { display: grid; grid-template-columns: minmax(0, 1fr) 84px; gap: 12px 10px; }
.connection-form-minimal .connection-config-grid > div { grid-column: 1 / -1; margin: 0; min-width: 0; }
.connection-form-minimal .connection-config-grid > .connection-field-host { grid-column: 1; }
.connection-form-minimal .connection-config-grid > .connection-field-port { grid-column: 2; }
.connection-form-minimal .connection-config-grid > div > .mb-1 { margin: 0; }
.connection-form-minimal .connection-hint { margin-top: 4px; }
/* A switch sits beside its label, its help under the label. */
.connection-form-minimal .connection-field-boolean { display: grid; grid-template-columns: auto minmax(0, 1fr); column-gap: 10px; align-items: center; }
.connection-form-minimal .connection-field-boolean > .mb-1 { grid-column: 2; grid-row: 1; }
.connection-form-minimal .connection-field-boolean > .mb-1 label { margin: 0; cursor: pointer; }
.connection-form-minimal .connection-field-boolean > button { grid-column: 1; grid-row: 1; }
.connection-form-minimal .connection-field-boolean > .connection-hint { grid-column: 2; grid-row: 2; margin-top: 2px; }
.connection-form-minimal .connection-credentials { display: flex; flex-direction: column; gap: 12px; }
/* Sign-in fields sit two abreast where there is room (user beside password);
   anything that needs the width (a key, a certificate) takes the whole row. */
.connection-form-minimal .connection-credential-grid { display: grid; grid-template-columns: minmax(0, 1fr); gap: 12px 10px; align-items: start; }
@media (min-width: 640px) {
  .connection-form-minimal .connection-credential-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .connection-form-minimal .connection-credential-grid > *:has(textarea),
  .connection-form-minimal .connection-credential-grid > *:has(input[type='file']),
  .connection-form-minimal .connection-credential-grid > *:only-child { grid-column: 1 / -1; }
}
.connection-form-minimal .connection-field, .connection-form-minimal .connection-auth-selector, .connection-form-minimal .connection-auth-toggle { margin: 0; }
.connection-form-minimal .connection-auth-toggle span { font-size: 12px; line-height: 16px; color: rgb(var(--bow-ink-rgb)); }

/* Optional settings: one row that says what is inside before it is opened. */
.connection-disclosure { display: flex; width: 100%; align-items: center; gap: 8px; text-align: start; border-radius: 6px; }
.connection-disclosure-count { flex: none; font-size: 12px; color: rgb(var(--bow-ink-muted-rgb)); }
.connection-disclosure-names { min-width: 0; flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 12px; color: rgb(var(--bow-ink-muted-rgb)); }
.connection-disclosure-icon { flex: none; margin-inline-start: auto; height: 16px; width: 16px; color: rgb(var(--bow-ink-muted-rgb)); }

/* Sign-in methods as a list to pick from. */
.connection-auth-radios { display: flex; flex-direction: column; gap: 6px; }
.connection-form-minimal .connection-auth-radio { display: flex; align-items: center; gap: 8px; margin: 0; padding: 6px 10px; min-height: 32px; border: 1px solid rgb(var(--bow-line-strong-rgb)); border-radius: 6px; font-size: 12px; color: rgb(var(--bow-ink-rgb)); font-weight: 400; cursor: pointer; transition: border-color 120ms, background-color 120ms; }
.connection-form-minimal .connection-auth-radio:hover { border-color: rgb(var(--bow-accent-400)); }
.connection-form-minimal .connection-auth-radio.is-selected { border-color: rgb(var(--bow-accent-600)); background: rgb(var(--bow-accent-500) / .06); font-weight: 500; }
.connection-auth-radio input { flex: none; height: 14px; width: 14px; accent-color: rgb(var(--bow-accent-600)); }
.connection-auth-radio:focus-within { outline: 3px solid rgb(var(--bow-accent-500) / .18); }
</style>
