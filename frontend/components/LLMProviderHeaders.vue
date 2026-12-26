<template>
    <!-- Extra headers sent to a provider: fixed ones, and ones that name the
         person whose request it is. -->
    <div class="space-y-4">
        <div>
            <div class="text-sm font-medium text-ink-2">{{ $t('settings.llms.form.staticHeaders') }}</div>
            <p class="text-xs text-ink-muted mt-0.5">{{ $t('settings.llms.form.staticHeadersHint') }}</p>
            <div v-for="(row, index) in form.headers" :key="`header-${index}`" class="flex items-center gap-2 mt-2">
                <input v-model="row.key" type="text" dir="ltr" :placeholder="$t('settings.llms.form.headerName')" :aria-label="$t('settings.llms.form.headerName')" data-testid="static-header-key" class="bow-native-control flex-1 min-w-0" />
                <input v-model="row.value" type="text" dir="ltr" :placeholder="$t('settings.llms.form.headerValue')" :aria-label="$t('settings.llms.form.headerValue')" data-testid="static-header-value" class="bow-native-control flex-1 min-w-0" />
                <button type="button" class="shrink-0 text-ink-muted hover:text-red-600" :aria-label="$t('settings.llms.form.removeHeader')" @click="form.headers.splice(index, 1)">
                    <Icon name="heroicons:trash" class="w-4 h-4 block" />
                </button>
            </div>
            <UButton type="button" size="xs" variant="link" color="blue" :padded="false" icon="i-heroicons-plus" class="mt-2" data-testid="add-static-header" @click="form.headers.push({ key: '', value: '' })">
                {{ $t('settings.llms.form.addHeader') }}
            </UButton>
        </div>
        <div>
            <div class="text-sm font-medium text-ink-2">{{ $t('settings.llms.form.identityForwarding') }}</div>
            <p class="text-xs text-ink-muted mt-0.5">{{ $t('settings.llms.form.identityForwardingHint') }}</p>
            <div v-for="(row, index) in form.forwards" :key="`forward-${index}`" class="flex items-start gap-2 mt-2">
                <div class="grid flex-1 min-w-0 gap-2">
                    <input v-model="row.header" type="text" dir="ltr" :placeholder="$t('settings.llms.form.headerName')" :aria-label="$t('settings.llms.form.headerName')" data-testid="forward-header-name" class="bow-native-control min-w-0" />
                    <select v-model="row.kind" :aria-label="$t('settings.llms.form.forwardSource')" data-testid="forward-source-kind" class="bow-native-control min-w-0">
                        <option v-for="kind in FORWARD_KINDS" :key="kind" :value="kind">{{ sourceLabels[kind] }}</option>
                    </select>
                    <input
                        v-if="forwardNeedsExtra(row.kind)"
                        v-model="row.extra"
                        type="text"
                        dir="ltr"
                        :placeholder="row.kind === 'static' ? $t('settings.llms.form.staticValueHint', { example: '{user.email}' }) : $t('settings.llms.form.attributeKey')"
                        :aria-label="sourceLabels[row.kind as ForwardKind]"
                        data-testid="forward-source-extra"
                        class="bow-native-control min-w-0"
                    />
                </div>
                <button type="button" class="mt-2 shrink-0 text-ink-muted hover:text-red-600" :aria-label="$t('settings.llms.form.removeHeader')" @click="form.forwards.splice(index, 1)">
                    <Icon name="heroicons:trash" class="w-4 h-4 block" />
                </button>
            </div>
            <UButton type="button" size="xs" variant="link" color="blue" :padded="false" icon="i-heroicons-plus" class="mt-2" data-testid="add-forward-rule" @click="form.forwards.push({ header: '', kind: 'user.email', extra: '' })">
                {{ $t('settings.llms.form.addForwardRule') }}
            </UButton>
        </div>
    </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import type { LlmProviderForm } from '~/composables/useLlmProviderForm'
import { FORWARD_KINDS, forwardNeedsExtra } from '~/utils/llmProviderForm'

type ForwardKind = typeof FORWARD_KINDS[number]

const props = defineProps<{ form: LlmProviderForm }>()
const form = props.form
const { t } = useI18n()

const sourceLabels = computed<Record<ForwardKind, string>>(() => ({
    'user.email': t('settings.llms.form.source.userEmail'),
    'user.name': t('settings.llms.form.source.userName'),
    'user.id': t('settings.llms.form.source.userId'),
    'membership.role': t('settings.llms.form.source.orgRole'),
    'membership.attr': t('settings.llms.form.source.profileAttribute'),
    'agent.name': t('settings.llms.form.source.agentName'),
    static: t('settings.llms.form.source.staticValue'),
}))
</script>
