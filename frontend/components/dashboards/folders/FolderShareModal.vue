<template>
    <!-- Who has a folder: its owner, the people and groups given a role on
         it, and what it inherits from the folders above. Its managers change
         the list; limited access stops what comes from above; the owner (or
         the organization's admin) hands it to someone else. -->
    <UModal v-model="isOpen" :ui="{ width: 'sm:max-w-xl' }">
        <div class="p-5" data-testid="folder-share-modal">
            <div class="flex items-start justify-between gap-3 mb-1">
                <h2 class="text-base font-medium text-ink min-w-0">
                    {{ $t('dashboardFolders.share.title') }} <bdi class="truncate">{{ folder?.name }}</bdi>
                </h2>
                <UButton color="gray" variant="ghost" size="xs" square icon="i-heroicons-x-mark"
                    :aria-label="$t('common.close')" @click="isOpen = false" />
            </div>
            <p class="text-xs text-ink-muted mb-4">{{ $t('dashboardFolders.share.desc') }}</p>

            <div v-if="loading" class="py-10 text-center text-xs text-ink-muted">{{ $t('dashboardFolders.loading') }}</div>
            <p v-else-if="loadError" class="py-6 text-center text-sm text-red-600" role="alert">{{ loadError }}</p>
            <template v-else-if="sharing">
                <!-- Add people or groups -->
                <div v-if="canManage" class="flex items-center gap-2 mb-4">
                    <USelectMenu
                        v-model="adding"
                        :options="candidates"
                        searchable
                        :searchable-placeholder="$t('dashboardFolders.share.searchPeople')"
                        option-attribute="label"
                        by="key"
                        class="flex-1 min-w-0"
                        :placeholder="$t('dashboardFolders.share.addPeople')"
                        data-testid="folder-share-picker"
                    >
                        <template #option="{ option }">
                            <UIcon :name="option.type === 'group' ? 'i-heroicons-user-group' : 'i-heroicons-user'" class="w-4 h-4 text-ink-muted shrink-0" />
                            <span class="min-w-0 truncate"><bdi>{{ option.label }}</bdi>
                                <span v-if="option.sub" class="text-ink-muted"> · <bdi>{{ option.sub }}</bdi></span></span>
                        </template>
                    </USelectMenu>
                    <USelect v-model="addRole" :options="roleOptions" size="sm" class="w-32" :aria-label="$t('dashboardFolders.share.role')" />
                    <UButton color="gray" size="sm" :disabled="!adding" data-testid="folder-share-add" @click="addRow">
                        {{ $t('dashboardFolders.share.add') }}
                    </UButton>
                </div>

                <ul class="rounded-lg border border-gray-200 dark:border-gray-700 divide-y divide-gray-100 dark:divide-gray-800 text-sm">
                    <li class="flex items-center gap-3 px-3 py-2">
                        <UIcon name="i-heroicons-user" class="w-4 h-4 text-ink-muted shrink-0" aria-hidden="true" />
                        <span class="min-w-0 flex-1">
                            <bdi class="block truncate text-ink">{{ sharing.owner.name || sharing.owner.email }}</bdi>
                            <bdi v-if="sharing.owner.email && sharing.owner.name" class="block truncate text-xs text-ink-muted">{{ sharing.owner.email }}</bdi>
                        </span>
                        <span class="text-xs text-ink-muted">{{ $t('dashboardFolders.share.owner') }}</span>
                    </li>
                    <li v-for="(row, i) in rows" :key="`${row.type}:${row.id}`" class="flex items-center gap-3 px-3 py-2" data-testid="folder-share-row">
                        <UIcon :name="row.type === 'group' ? 'i-heroicons-user-group' : 'i-heroicons-user'" class="w-4 h-4 text-ink-muted shrink-0" aria-hidden="true" />
                        <span class="min-w-0 flex-1">
                            <bdi class="block truncate text-ink">{{ row.name || row.email || $t('dashboardFolders.share.unknown') }}</bdi>
                            <bdi v-if="row.email && row.name" class="block truncate text-xs text-ink-muted">{{ row.email }}</bdi>
                        </span>
                        <USelect v-if="canManage" v-model="row.role" :options="roleOptions" size="xs" class="w-32"
                            :aria-label="$t('dashboardFolders.share.roleFor', { name: row.name || '' })" />
                        <span v-else class="text-xs text-ink-muted">{{ $t(`dashboardFolders.roles.${row.role}`) }}</span>
                        <UButton v-if="canManage" color="gray" variant="ghost" size="xs" square icon="i-heroicons-x-mark"
                            :aria-label="$t('dashboardFolders.share.remove', { name: row.name || '' })" @click="rows.splice(i, 1)" />
                    </li>
                    <li v-if="!rows.length" class="px-3 py-3 text-xs text-ink-muted">{{ $t('dashboardFolders.share.noShares') }}</li>
                </ul>

                <!-- What it inherits -->
                <div v-if="sharing.inherited.length && !limited" class="mt-4">
                    <h3 class="text-xs font-medium text-ink-muted mb-1.5">{{ $t('dashboardFolders.share.inherited') }}</h3>
                    <ul class="rounded-lg border border-dashed border-gray-200 dark:border-gray-700 divide-y divide-gray-100 dark:divide-gray-800 text-sm">
                        <li v-for="p in sharing.inherited" :key="`${p.type}:${p.id}:${p.from_folder?.id}`" class="flex items-center gap-3 px-3 py-1.5">
                            <UIcon :name="p.type === 'group' ? 'i-heroicons-user-group' : 'i-heroicons-user'" class="w-4 h-4 text-ink-muted shrink-0" aria-hidden="true" />
                            <bdi class="min-w-0 flex-1 truncate text-ink-2">{{ p.name || p.email || $t('dashboardFolders.share.unknown') }}</bdi>
                            <span class="text-xs text-ink-muted truncate max-w-[12rem]">
                                {{ $t(`dashboardFolders.roles.${p.role}`) }} ·
                                <template v-if="p.from_folder?.name">{{ $t('dashboardFolders.share.via', { folder: p.from_folder.name }) }}</template>
                                <template v-else>{{ $t('dashboardFolders.share.viaHidden') }}</template>
                            </span>
                        </li>
                    </ul>
                </div>

                <!-- Limited access -->
                <div v-if="canLimit" class="mt-4 flex items-start gap-3 rounded-lg bg-gray-50 dark:bg-gray-800/50 px-3 py-2.5">
                    <UToggle v-model="limited" :aria-label="$t('dashboardFolders.share.limited')" data-testid="folder-share-limited" />
                    <div class="text-xs">
                        <div class="font-medium text-ink">{{ $t('dashboardFolders.share.limited') }}</div>
                        <div class="text-ink-muted">{{ $t('dashboardFolders.share.limitedHint') }}</div>
                    </div>
                </div>

                <p class="mt-3 text-xs text-ink-muted" data-testid="folder-share-count">
                    {{ $t('dashboardFolders.share.people', { n: sharing.people_count }, sharing.people_count) }}
                </p>
                <p v-if="saveError" class="mt-2 text-xs text-red-600" role="alert">{{ saveError }}</p>
                <!-- A creator-run dashboard inside would reach new people: say so before saving. -->
                <div v-if="creatorConfirm" class="mt-3 flex gap-2 rounded-lg bg-amber-50 dark:bg-amber-950/40 border border-amber-200 dark:border-amber-900 px-3 py-2 text-xs text-amber-800 dark:text-amber-200"
                    role="alert" data-testid="folder-share-creator-confirm">
                    <UIcon name="i-heroicons-exclamation-triangle" class="w-4 h-4 shrink-0 mt-0.5" aria-hidden="true" />
                    <span>{{ $t('dashboardFolders.audience.creatorShare', { n: creatorConfirm }, creatorConfirm) }}</span>
                </div>

                <div class="mt-4 flex items-center justify-between gap-2">
                    <UButton v-if="canTransfer" color="gray" variant="link" size="xs" :padded="false"
                        icon="i-heroicons-arrow-path-rounded-square" data-testid="folder-transfer-open" @click="transferOpen = !transferOpen">
                        {{ $t('dashboardFolders.share.transfer') }}
                    </UButton>
                    <span v-else></span>
                    <div class="flex gap-2">
                        <UButton color="gray" variant="ghost" @click="isOpen = false">{{ $t('dashboardFolders.form.cancel') }}</UButton>
                        <UButton v-if="canManage || canLimit" color="primary" :loading="saving" :disabled="!dirty" data-testid="folder-share-save" @click="save">
                            {{ creatorConfirm ? $t('dashboardFolders.audience.confirmSave') : $t('dashboardFolders.form.save') }}
                        </UButton>
                    </div>
                </div>

                <!-- Hand it on -->
                <div v-if="transferOpen" class="mt-3 rounded-lg border border-gray-200 dark:border-gray-700 p-3 space-y-2">
                    <p class="text-xs text-ink-muted">{{ $t('dashboardFolders.share.transferHint') }}</p>
                    <p v-if="transferConfirm" class="text-xs text-amber-800 dark:text-amber-200" role="alert">
                        {{ $t('dashboardFolders.audience.creatorShare', { n: transferConfirm }, transferConfirm) }}
                    </p>
                    <div class="flex items-center gap-2">
                        <USelectMenu v-model="newOwner" :options="people" searchable option-attribute="label" by="key"
                            class="flex-1 min-w-0" :placeholder="$t('dashboardFolders.share.transferTo')" data-testid="folder-transfer-picker" />
                        <UButton color="primary" size="sm" :disabled="!newOwner" :loading="transferring" data-testid="folder-transfer-submit" @click="transfer">
                            {{ transferConfirm ? $t('dashboardFolders.audience.confirmSave') : $t('dashboardFolders.share.transferConfirm') }}
                        </UButton>
                    </div>
                </div>
            </template>
        </div>
    </UModal>
</template>

<script setup lang="ts">
import { folderErrorCode, folderErrorParams, useDashboardFolders, type DashboardFolder, type FolderRole, type FolderSharing } from '~/composables/useDashboardFolders'
import { FOLDER_ROLES, sharesPayload } from '~/utils/dashboardFolders'

const props = defineProps<{
    folder: DashboardFolder | null
    // From an access request's link: this person is offered, view, ready to save.
    inviteUserId?: string | null
}>()
const isOpen = defineModel<boolean>({ default: false })
const emit = defineEmits<{ (e: 'changed'): void }>()

const { t } = useI18n()
const toast = useToast()
const { getErrorMessage } = useErrorMessage()
const api = useDashboardFolders()

interface Row { type: 'user' | 'group'; id: string; name?: string | null; email?: string | null; role: FolderRole }
interface Option { key: string; type: 'user' | 'group'; id: string; label: string; sub?: string; email?: string }

const loading = ref(false)
const loadError = ref('')
const sharing = ref<FolderSharing | null>(null)
const rows = ref<Row[]>([])
const limited = ref(false)
const members = ref<Option[]>([])
const groups = ref<Option[]>([])
const adding = ref<Option | null>(null)
const addRole = ref<FolderRole>('view')
const saving = ref(false)
const saveError = ref('')
// Set when the server asked to confirm (creator-run dashboards would reach
// this many new people); the next Save confirms.
const creatorConfirm = ref(0)
const transferOpen = ref(false)
const newOwner = ref<Option | null>(null)
const transferring = ref(false)
const transferConfirm = ref(0)
watch(newOwner, () => { transferConfirm.value = 0 })
let initial = ''

const roleOptions = computed(() => FOLDER_ROLES.map(r => ({ value: r, label: t(`dashboardFolders.roles.${r}`) })))
const canManage = computed(() => !!sharing.value?.can_manage)
const canLimit = computed(() => !!props.folder?.capabilities.includes('limit_access') && !!props.folder?.nested)
const canTransfer = computed(() => !!props.folder?.capabilities.includes('transfer'))
const snapshot = () => JSON.stringify([rows.value.map(r => [r.type, r.id, r.role]), limited.value])
const dirty = computed(() => snapshot() !== initial)

const taken = computed(() => new Set([...rows.value.map(r => `${r.type}:${r.id}`), `user:${sharing.value?.owner.id}`]))
const candidates = computed(() => [...members.value, ...groups.value].filter(o => !taken.value.has(o.key)))
const people = computed(() => members.value.filter(o => o.id !== sharing.value?.owner.id))

const load = async () => {
    if (!props.folder) return
    loading.value = true
    loadError.value = ''
    saveError.value = ''
    creatorConfirm.value = 0
    transferOpen.value = false
    newOwner.value = null
    try {
        const [share, mem, grp] = await Promise.all([
            api.sharing(props.folder.id),
            useMyFetch('/organization/members'),
            useMyFetch('/organization/groups'),
        ])
        sharing.value = share
        members.value = ((mem.data.value as any[]) || []).map((u: any) => ({
            key: `user:${u.id}`, type: 'user', id: u.id, label: u.name || u.email, sub: u.name ? u.email : undefined, email: u.email,
        }))
        groups.value = ((grp.data.value as any[]) || []).map((g: any) => ({
            key: `group:${g.id}`, type: 'group', id: g.id, label: g.name,
            sub: t('dashboardSettings.access.members', { n: g.member_count || 0 }, g.member_count || 0),
        }))
        rows.value = share.shares.map(s => ({ type: s.type, id: s.id, name: s.name, email: s.email, role: s.role }))
        limited.value = share.limited_access
        initial = snapshot()
        if (props.inviteUserId && share.can_manage && !taken.value.has(`user:${props.inviteUserId}`)) {
            const who = members.value.find(m => m.id === props.inviteUserId)
            if (who) rows.value.push({ type: 'user', id: who.id, name: who.label, email: who.email, role: 'view' })
        }
    } catch (e) {
        loadError.value = getErrorMessage(e)
    } finally {
        loading.value = false
    }
}
watch(isOpen, (open) => { if (open) load() })

const addRow = () => {
    const o = adding.value
    if (!o) return
    rows.value.push({ type: o.type, id: o.id, name: o.label, email: o.email, role: addRole.value })
    adding.value = null
}

const save = async () => {
    if (!props.folder || !sharing.value) return
    saving.value = true
    saveError.value = ''
    const confirm = creatorConfirm.value > 0
    try {
        if (canManage.value) {
            const before = JSON.parse(initial)[0]
            const now = rows.value.map(r => [r.type, r.id, r.role])
            if (JSON.stringify(before) !== JSON.stringify(now)) {
                sharing.value = await api.setShares(props.folder.id, sharesPayload(rows.value, sharing.value.owner.id), confirm)
                initial = JSON.stringify([now, JSON.parse(initial)[1]])
            }
        }
        if (canLimit.value && limited.value !== sharing.value.limited_access) {
            sharing.value = await api.setLimited(props.folder.id, limited.value, confirm)
        }
        toast.add({ title: t('dashboardFolders.share.saved'), color: 'green' })
        emit('changed')
        isOpen.value = false
    } catch (e) {
        if (folderErrorCode(e) === 'dashboard_folder.audience_confirm' && !confirm) {
            creatorConfirm.value = Number(folderErrorParams(e).count) || 1
        } else {
            saveError.value = getErrorMessage(e)
        }
    } finally {
        saving.value = false
    }
}

const transfer = async () => {
    if (!props.folder || !newOwner.value) return
    transferring.value = true
    saveError.value = ''
    try {
        await api.transfer(props.folder.id, newOwner.value.id, transferConfirm.value > 0)
        toast.add({ title: t('dashboardFolders.share.transferred', { name: newOwner.value.label }), color: 'green' })
        emit('changed')
        isOpen.value = false
    } catch (e) {
        if (folderErrorCode(e) === 'dashboard_folder.audience_confirm' && !transferConfirm.value) {
            transferConfirm.value = Number(folderErrorParams(e).count) || 1
            return
        }
        saveError.value = getErrorMessage(e)
    } finally {
        transferring.value = false
    }
}
</script>
