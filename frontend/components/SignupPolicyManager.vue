<template>
    <SettingsLoading v-if="loading" />
    <div v-else-if="loadFailed" class="py-6 text-center" role="alert">
        <p class="text-sm text-red-600 dark:text-red-400">{{ $t('signupPolicy.loadFailed') }}</p>
        <UButton color="gray" size="sm" class="mt-4" @click="loadPolicy">{{ $t('common.retry') }}</UButton>
    </div>
    <div v-else>
        <!-- Page title + description come from the settings shell. -->
        <div
            v-if="globalUninvitedDisabled && form.enabled"
            class="mb-6 rounded-lg border border-amber-200 bg-amber-50/70 dark:border-amber-900/60 dark:bg-amber-950/40 px-4 py-3 text-sm text-amber-800 dark:text-amber-300"
        >
            <b>{{ $t('signupPolicy.headsUpPrefix') }}</b> {{ $t('signupPolicy.headsUpMiddle') }}
            <code class="font-mono text-xs">allow_uninvited_signups</code> {{ $t('signupPolicy.headsUpFlagOff') }} <b>{{ $t('signupPolicy.headsUpOff') }}</b>{{ $t('signupPolicy.headsUpSuffix') }}
        </div>

        <SettingsSection>
            <SettingsRow :label="$t('signupPolicy.enable')" :description="$t('signupPolicy.enableHint')">
                <UToggle v-model="form.enabled" />
            </SettingsRow>
        </SettingsSection>

        <SettingsSection :title="$t('signupPolicy.title')">
            <SettingsRow :label="$t('signupPolicy.allowedDomains')" :description="$t('signupPolicy.domainsHint')" stacked for-id="signup-domain">
                <div class="flex items-center gap-2">
                    <UInput
                        id="signup-domain"
                        v-model="domainInput"
                        class="flex-1"
                        :placeholder="$t('signupPolicy.domainPlaceholder')"
                        @keydown.enter.prevent="addDomain"
                        @keydown.,.prevent="addDomain"
                    />
                    <UButton color="gray" icon="i-heroicons-plus" @click="addDomain">{{ $t('signupPolicy.add') }}</UButton>
                </div>
                <div v-if="form.allowed_domains.length" class="flex flex-wrap gap-2 mt-3">
                    <span
                        v-for="d in form.allowed_domains"
                        :key="d"
                        class="inline-flex items-center gap-1 text-xs font-medium bg-surface-muted text-ink-2 rounded-md ps-2.5 pe-1 py-1"
                    >
                        {{ d }}
                        <button
                            type="button"
                            class="flex items-center justify-center w-4 h-4 rounded text-ink-muted hover:text-ink hover:bg-surface-subtle"
                            @click="removeDomain(d)"
                            :aria-label="$t('signupPolicy.removeDomainAria')"
                        >
                            <Icon name="heroicons:x-mark" class="h-3 w-3" />
                        </button>
                    </span>
                </div>
            </SettingsRow>

            <SettingsRow :label="$t('signupPolicy.autoInviteRole')" :description="$t('signupPolicy.roleHint')" stacked>
                <!-- '' = no override: signups get the org default member role
                     (Members page). Any other value overrides it. -->
                <USelectMenu
                    v-if="roles.length"
                    v-model="autoInviteChoice"
                    :options="roleOptions"
                    option-attribute="label"
                    value-attribute="value"
                    class="w-80"
                />
                <UInput v-else v-model="form.auto_invite_role" class="w-64" />
            </SettingsRow>
        </SettingsSection>

        <SettingsFooter>
            <template #note>{{ $t('signupPolicy.removeHint') }}</template>
            <UButton color="blue" :loading="saving" :disabled="!isDirty" @click="save">
                {{ $t('signupPolicy.save') }}
            </UButton>
        </SettingsFooter>
    </div>
</template>

<script setup lang="ts">
import { useAppSettings } from '~/composables/useAppSettings'
import SettingsSection from '~/components/settings/SettingsSection.vue'
import SettingsRow from '~/components/settings/SettingsRow.vue'
import SettingsFooter from '~/components/settings/SettingsFooter.vue'
import SettingsLoading from '~/components/settings/SettingsLoading.vue'
import { useI18n } from 'vue-i18n'

const { t } = useI18n()

const props = defineProps<{
    organization: { id: string; name: string }
}>()

const toast = useToast()

type Policy = { enabled: boolean; allowed_domains: string[]; auto_invite_role: string }
const form = reactive<Policy>({ enabled: false, allowed_domains: [], auto_invite_role: '' })
const original = ref<Policy>({ enabled: false, allowed_domains: [], auto_invite_role: '' })

const domainInput = ref('')
const saving = ref(false)
// The form is shown only once it holds the saved policy: its defaults would
// read as "off, no domains".
const loading = ref(true)
const loadFailed = ref(false)
const { getErrorMessage } = useErrorMessage()
const roles = ref<{ id: string; name: string }[]>([])
// The org-wide default member role (Members page); shown on the "no override" option.
const orgDefaultRole = ref('member')
// USelectMenu can't select an empty-string value (it renders blank), so the
// "no override" option uses a sentinel that maps to '' in the saved policy.
const ORG_DEFAULT = '__org_default__'
const autoInviteChoice = computed({
    get: () => form.auto_invite_role || ORG_DEFAULT,
    set: (v: string) => { form.auto_invite_role = v === ORG_DEFAULT ? '' : v },
})
const roleOptions = computed(() => [
    { value: ORG_DEFAULT, label: t('signupPolicy.useOrgDefault', { role: orgDefaultRole.value }) },
    ...roles.value.map((r) => ({ value: r.name, label: r.name })),
])

const { settings: appSettings, fetchSettings } = useAppSettings()
const globalUninvitedDisabled = computed(
    () => appSettings.value?.features?.allow_uninvited_signups === false,
)

const isDirty = computed(() => JSON.stringify(form) !== JSON.stringify(original.value))

async function loadPolicy() {
    loading.value = true
    loadFailed.value = false
    try {
        const { data, error } = await useMyFetch('/organization/signup-policy')
        if (error.value || !data.value) throw error.value || new Error('empty response')
        const p = data.value as Policy
        Object.assign(form, p)
        original.value = JSON.parse(JSON.stringify(p))
    } catch (e) {
        console.error('Failed to load signup policy', e)
        loadFailed.value = true
    } finally {
        loading.value = false
    }
}

async function loadOrgDefaultRole() {
    try {
        const { data } = await useMyFetch('/organization/default-member-role')
        const role = (data.value as any)?.role
        if (role) orgDefaultRole.value = role
    } catch {
        // Keep 'member' as the label fallback.
    }
}

async function loadRoles() {
    try {
        const { data } = await useMyFetch(`/organizations/${props.organization.id}/roles`)
        if (data.value) roles.value = data.value as { id: string; name: string }[]
    } catch {
        roles.value = []
    }
}

function normalizeDomain(raw: string): string | null {
    const d = (raw || '').trim().toLowerCase()
    if (!d) return null
    if (d.includes('@') || d.includes('*') || /\s/.test(d)) return null
    if (!d.includes('.') || d.length > 253) return null
    return d
}

function addDomain() {
    const parts = domainInput.value.split(',')
    for (const p of parts) {
        const d = normalizeDomain(p)
        if (!d) continue
        if (!form.allowed_domains.includes(d)) form.allowed_domains.push(d)
    }
    domainInput.value = ''
}

function removeDomain(d: string) {
    form.allowed_domains = form.allowed_domains.filter((x) => x !== d)
}

async function save() {
    if (form.enabled && form.allowed_domains.length === 0) {
        toast.add({ title: t('signupPolicy.toastAddDomain'), color: 'amber' })
        return
    }
    saving.value = true
    try {
        const { data, error } = await useMyFetch('/organization/signup-policy', {
            method: 'PUT',
            body: { ...form },
        })
        if (error.value) throw error.value
        if (data.value) {
            const p = data.value as Policy
            Object.assign(form, p)
            original.value = JSON.parse(JSON.stringify(p))
            toast.add({ title: t('signupPolicy.toastSaved'), color: 'green' })
        }
    } catch (e: any) {
        const msg = getErrorMessage(e, e?.data?.detail || e?.message || t('signupPolicy.toastFailed'))
        toast.add({ title: msg, color: 'red' })
    } finally {
        saving.value = false
    }
}

onMounted(() => {
    fetchSettings()
    loadPolicy()
    loadRoles()
    loadOrgDefaultRole()
})
</script>
