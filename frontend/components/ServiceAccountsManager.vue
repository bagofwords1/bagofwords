<template>
    <div>
        <!-- Title + description come from the settings shell; the primary
             action lives in its header. -->
        <Teleport to="#settings-page-actions" defer>
            <UButton
                v-if="useCan('manage_service_accounts')"
                color="blue" icon="i-heroicons-plus"
                @click="openCreateModal"
            >
                {{ $t('serviceAccounts.newAccount') }}
            </UButton>
        </Teleport>

        <!-- Table -->
        <div class="bow-table-card">
            <div class="overflow-x-auto">
                <table class="bow-table">
                    <thead v-if="accounts.length">
                        <tr>
                            <th>{{ $t('serviceAccounts.colName') }}</th>
                            <th>{{ $t('serviceAccounts.colRole') }}</th>
                            <th>{{ $t('serviceAccounts.colKeys') }}</th>
                            <th>{{ $t('serviceAccounts.colStatus') }}</th>
                            <th class="text-end"></th>
                        </tr>
                    </thead>
                    <tbody>
                        <tr v-for="sa in accounts" :key="sa.id">
                            <td>
                                <div class="bow-cell-primary">{{ sa.name }}</div>
                                <div v-if="sa.description" class="bow-cell-secondary">{{ sa.description }}</div>
                            </td>
                            <td>
                                <UBadge v-for="r in sa.roles" :key="r.id" size="xs" color="gray" variant="subtle" class="me-1">{{ r.name }}</UBadge>
                                <span v-if="!sa.roles.length" class="bow-cell-empty">{{ $t('serviceAccounts.noRole') }}</span>
                            </td>
                            <td class="tabular-nums">{{ sa.key_count }}</td>
                            <td>
                                <UBadge v-if="sa.disabled" size="xs" color="red" variant="subtle">{{ $t('serviceAccounts.disabled') }}</UBadge>
                                <UBadge v-else size="xs" color="green" variant="subtle">{{ $t('serviceAccounts.active') }}</UBadge>
                            </td>
                            <td class="text-end">
                                <UDropdown :items="rowActions(sa)" v-if="useCan('manage_service_accounts')" class="bow-row-actions" :popper="{ placement: 'bottom-end' }">
                                    <UButton color="gray" variant="ghost" size="xs" icon="i-heroicons-ellipsis-horizontal" />
                                </UDropdown>
                            </td>
                        </tr>
                        <tr v-if="!accounts.length" class="bow-table-static">
                            <td colspan="5">
                                <SettingsEmpty icon="i-heroicons-command-line" :title="$t('serviceAccounts.empty')" />
                            </td>
                        </tr>
                    </tbody>
                </table>
            </div>
        </div>

        <!-- Create modal -->
        <UModal v-model="showCreateModal">
            <div class="p-5">
                <h3 class="text-base font-semibold mb-4">{{ $t('serviceAccounts.newAccount') }}</h3>
                <form @submit.prevent="createAccount" class="space-y-4">
                    <div>
                        <label class="block text-xs font-medium text-ink-2 mb-1">{{ $t('serviceAccounts.colName') }}</label>
                        <UInput v-model="form.name" required maxlength="255" placeholder="CI Pipeline" />
                    </div>
                    <div>
                        <label class="block text-xs font-medium text-ink-2 mb-1">{{ $t('serviceAccounts.description') }}</label>
                        <UInput v-model="form.description" placeholder="Automated report generation" />
                    </div>
                    <div>
                        <label class="block text-xs font-medium text-ink-2 mb-1">{{ $t('serviceAccounts.colRole') }}</label>
                        <USelectMenu
                            v-model="form.role_id"
                            :options="roleOptions"
                            value-attribute="value"
                            option-attribute="label"
                            :placeholder="$t('serviceAccounts.selectRole')"
                        />
                        <p class="text-xs text-ink-muted mt-1">{{ $t('serviceAccounts.roleHint') }}</p>
                    </div>
                    <div class="flex justify-end gap-2 pt-2">
                        <UButton variant="ghost" type="button" @click="showCreateModal = false">{{ $t('common.cancel') }}</UButton>
                        <UButton type="submit" color="blue" :loading="saving" :disabled="!form.name.trim()">{{ $t('serviceAccounts.create') }}</UButton>
                    </div>
                </form>
            </div>
        </UModal>

        <!-- Keys / detail modal -->
        <UModal v-model="showKeysModal" :ui="{ width: 'sm:max-w-2xl' }">
            <div class="p-5" v-if="activeAccount">
                <h3 class="text-base font-semibold mb-4">{{ activeAccount.name }} — {{ $t('serviceAccounts.apiKeys') }}</h3>
                <form class="flex gap-2 mb-4" @submit.prevent="createKey">
                    <UInput
                        v-model="keyName"
                        class="flex-1 min-w-0"
                        maxlength="255"
                        :placeholder="$t('serviceAccounts.keyNamePlaceholder')"
                        :aria-label="$t('serviceAccounts.keyNamePlaceholder')"
                        data-testid="service-account-key-name"
                    />
                    <UButton type="submit" color="blue" icon="i-heroicons-plus" :disabled="!keyName.trim()" :loading="creatingKey">{{ $t('serviceAccounts.newKey') }}</UButton>
                </form>

                <!-- Newly-minted key (shown once) -->
                <div v-if="newKey" class="mb-4 p-3 rounded-md bg-amber-50 dark:bg-amber-900/20 border border-amber-200 dark:border-amber-800">
                    <p class="text-xs text-amber-800 dark:text-amber-300 mb-2">{{ $t('serviceAccounts.keyOnce') }}</p>
                    <div class="flex items-center gap-2">
                        <input
                            ref="keyInput"
                            :value="newKey"
                            readonly
                            class="flex-1 text-xs font-mono bg-white dark:bg-gray-800 rounded px-2 py-1.5 border border-amber-200 dark:border-amber-800 select-all"
                            @focus="(e) => (e.target as HTMLInputElement).select()"
                        />
                        <UButton size="xs" color="blue" icon="i-heroicons-clipboard" @click="copy(newKey)">{{ $t('serviceAccounts.copy') }}</UButton>
                    </div>
                </div>

                <table class="bow-table">
                    <thead>
                        <tr>
                            <th>{{ $t('serviceAccounts.keyName') }}</th>
                            <th>{{ $t('serviceAccounts.keyPrefix') }}</th>
                            <th>{{ $t('serviceAccounts.keyLastUsed') }}</th>
                            <th></th>
                        </tr>
                    </thead>
                    <tbody>
                        <tr v-for="k in activeAccount.keys" :key="k.id">
                            <td>{{ k.name }}</td>
                            <td class="font-mono">{{ k.key_prefix }}…</td>
                            <td>{{ k.last_used_at ? _df.formatDateTime(k.last_used_at) : $t('serviceAccounts.never') }}</td>
                            <td class="text-end">
                                <UButton size="xs" color="red" variant="ghost" icon="i-heroicons-trash" :aria-label="$t('common.delete')" @click="revokeKey(k)" />
                            </td>
                        </tr>
                        <tr v-if="!activeAccount.keys.length">
                            <td colspan="4" class="text-center text-ink-muted">{{ $t('serviceAccounts.noKeys') }}</td>
                        </tr>
                    </tbody>
                </table>
            </div>
        </UModal>
    </div>
</template>

<script setup lang="ts">
import { tryCopyText } from '~/utils/clipboard'
import SettingsEmpty from '~/components/settings/SettingsEmpty.vue'
import { useCan } from '~/composables/usePermissions'

interface Role { id: string; name: string }
interface ApiKeyRow { id: string; name: string; key_prefix: string; last_used_at?: string | null }
interface ServiceAccount {
    id: string; name: string; description?: string; disabled: boolean;
    roles: Role[]; key_count: number; keys?: ApiKeyRow[]
}

const props = defineProps<{ organization: { id: string; name?: string } }>()
const organizationId = props.organization.id
const { t } = useI18n()
const _df = useFormatDate()
const toast = useToast()
const { getErrorMessage } = useErrorMessage()

const accounts = ref<ServiceAccount[]>([])
const roles = ref<Role[]>([])
const saving = ref(false)

const showCreateModal = ref(false)
const showKeysModal = ref(false)
const activeAccount = ref<(ServiceAccount & { keys: ApiKeyRow[] }) | null>(null)
const newKey = ref<string | null>(null)
const keyName = ref('')
const creatingKey = ref(false)
const keyInput = ref<HTMLInputElement | null>(null)
const form = ref<{ name: string; description: string; role_id: string | undefined }>({ name: '', description: '', role_id: undefined })

const roleOptions = computed(() => roles.value.map(r => ({ label: r.name, value: r.id })))

async function loadAccounts() {
    const { data, error } = await useMyFetch('/service_accounts')
    if (!error.value && data.value) accounts.value = data.value as ServiceAccount[]
}

async function loadRoles() {
    const { data, error } = await useMyFetch(`/organizations/${organizationId}/roles`)
    if (!error.value && data.value) roles.value = (data.value as any[]).map(r => ({ id: r.id, name: r.name }))
}

function openCreateModal() {
    form.value = { name: '', description: '', role_id: undefined }
    showCreateModal.value = true
}

async function createAccount() {
    saving.value = true
    try {
        const { data, error } = await useMyFetch('/service_accounts', {
            method: 'POST',
            body: { name: form.value.name.trim(), description: form.value.description || null, role_id: form.value.role_id || null },
        })
        if (error.value) throw error.value
        toast.add({ title: t('serviceAccounts.created'), color: 'green' })
        showCreateModal.value = false
        await loadAccounts()
        // Open the detail modal so the admin can immediately mint a key.
        if (data.value) await openKeys(data.value as ServiceAccount)
    } catch (e: any) {
        toast.add({ title: t('serviceAccounts.createFailed'), description: getErrorMessage(e), color: 'red' })
    } finally {
        saving.value = false
    }
}

async function openKeys(sa: ServiceAccount) {
    newKey.value = null
    keyName.value = ''
    const { data, error } = await useMyFetch(`/service_accounts/${sa.id}`)
    if (!error.value && data.value) {
        activeAccount.value = data.value as any
        showKeysModal.value = true
    }
}

async function createKey() {
    const name = keyName.value.trim()
    if (!activeAccount.value || !name || creatingKey.value) return
    const said = activeAccount.value.id
    creatingKey.value = true
    const { data, error } = await useMyFetch(`/service_accounts/${said}/keys`, {
        method: 'POST', body: { name },
    })
    creatingKey.value = false
    if (error.value) {
        toast.add({ title: t('serviceAccounts.keyFailed'), description: getErrorMessage(error.value), color: 'red' })
        return
    }
    keyName.value = ''
    const minted = (data.value as any).key
    // Refresh the keys list WITHOUT going through openKeys() — it resets
    // newKey, which would wipe the one-time secret before it can be shown.
    const { data: detail, error: derr } = await useMyFetch(`/service_accounts/${said}`)
    if (!derr.value && detail.value) activeAccount.value = detail.value as any
    // Set after the refresh so the full key stays visible (shown only once).
    newKey.value = minted
    showKeysModal.value = true
    await loadAccounts()
}

// Don't leak a previously-minted secret if the modal is reopened later.
watch(showKeysModal, (open) => { if (!open) newKey.value = null })

// Runs one change and says whether it worked; the lists are re-read either way.
async function change(path: string, options: Record<string, unknown>, done: string | null, failed: string) {
    const { error } = await useMyFetch(`/service_accounts/${path}`, options)
    if (error.value) toast.add({ title: failed, description: getErrorMessage(error.value), color: 'red' })
    else if (done) toast.add({ title: done, color: 'green' })
    await loadAccounts()
}

async function revokeKey(key: ApiKeyRow) {
    const account = activeAccount.value
    if (!account || !confirm(t('serviceAccounts.confirmRevokeKey', { name: key.name }))) return
    await change(`${account.id}/keys/${key.id}`, { method: 'DELETE' },
        t('serviceAccounts.keyRevoked'), t('serviceAccounts.keyRevokeFailed'))
    await openKeys(account)
}

async function setDisabled(sa: ServiceAccount, disabled: boolean) {
    await change(sa.id, { method: 'PATCH', body: { disabled } }, null, t('serviceAccounts.updateFailed'))
}

async function deleteAccount(sa: ServiceAccount) {
    if (!confirm(t('serviceAccounts.confirmDelete', { name: sa.name }))) return
    await change(sa.id, { method: 'DELETE' }, t('serviceAccounts.deleted'), t('serviceAccounts.deleteFailed'))
}

function rowActions(sa: ServiceAccount) {
    return [[
        { label: t('serviceAccounts.manageKeys'), icon: 'i-heroicons-key', click: () => openKeys(sa) },
        sa.disabled
            ? { label: t('serviceAccounts.enable'), icon: 'i-heroicons-play', click: () => setDisabled(sa, false) }
            : { label: t('serviceAccounts.disable'), icon: 'i-heroicons-pause', click: () => setDisabled(sa, true) },
        { label: t('serviceAccounts.delete'), icon: 'i-heroicons-trash', click: () => deleteAccount(sa) },
    ]]
}

async function copy(text: string | null) {
    if (!text) return
    const ok = await tryCopyText(text)
    toast.add(
        ok
            ? { title: t('serviceAccounts.copied'), color: 'green' }
            : { title: t('serviceAccounts.copyManual'), color: 'orange' }
    )
}

onMounted(async () => {
    await Promise.all([loadAccounts(), loadRoles()])
})
</script>
