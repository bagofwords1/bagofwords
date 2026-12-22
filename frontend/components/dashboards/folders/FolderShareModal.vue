<template>
    <!-- Share a folder, laid out as the dashboard share dialog (ShareModal):
         add people and groups with a role; "People with access" -- the owner,
         each person or group with a role menu that also removes them, then
         who has it from the folders above; limited access; Copy link / Done.
         Changes save at once. Its editors see the list read-only; only its
         managers change it; the owner (or the org admin) hands it on. -->
    <UModal v-model="isOpen" :ui="{ width: 'sm:max-w-lg' }">
        <div class="flex flex-col" data-testid="folder-share-modal">
            <!-- Header -->
            <div class="flex items-start justify-between gap-3 px-6 pt-5 pb-1">
                <h2 class="text-lg font-normal text-gray-900 dark:text-white min-w-0 truncate">
                    {{ $t('dashboardCollab.share.shareNamed', { name: folder?.name || '' }) }}
                </h2>
                <button :aria-label="$t('common.close')" @click="isOpen = false"
                    class="p-1.5 -me-1.5 -mt-0.5 rounded-full text-ink-muted hover:text-gray-600 hover:bg-gray-100 dark:hover:bg-gray-800 dark:hover:text-gray-300 outline-none">
                    <UIcon name="i-heroicons-x-mark" class="w-5 h-5" />
                </button>
            </div>
            <p class="px-6 text-xs text-ink-muted mb-3">{{ $t('dashboardFolders.share.desc') }}</p>

            <div v-if="loading" class="px-6 py-10 flex justify-center"><UIcon name="i-heroicons-arrow-path" class="w-5 h-5 animate-spin text-ink-muted" /></div>
            <p v-else-if="loadError" class="px-6 py-6 text-sm text-red-600" role="alert">{{ loadError }}</p>

            <div v-else-if="sharing" class="px-6 pt-1">
                <!-- Add people and groups (managers) -->
                <div v-if="canManage" class="mb-1" data-testid="folder-share-add">
                    <div class="flex items-start gap-2">
                        <div class="relative flex-1 min-w-0 flex flex-wrap items-center gap-1.5 border border-gray-300 dark:border-gray-600 rounded-md px-3 py-2 min-h-[44px] focus-within:ring-2 focus-within:ring-blue-600 focus-within:border-transparent bg-white dark:bg-gray-900">
                            <span v-for="(p, idx) in picked" :key="p.key"
                                class="inline-flex items-center gap-1.5 bg-white dark:bg-gray-800 border border-gray-300 dark:border-gray-600 text-gray-800 dark:text-gray-200 text-xs ps-1 pe-1.5 py-0.5 rounded-full whitespace-nowrap">
                                <span class="w-5 h-5 rounded-full flex items-center justify-center text-2xs font-medium text-white" :class="avatarColor(p.id)">
                                    <UIcon v-if="p.type === 'group'" name="i-heroicons-user-group" class="w-3 h-3" />
                                    <template v-else>{{ initial(p.label) }}</template>
                                </span>
                                <bdi>{{ p.label }}</bdi>
                                <button class="text-ink-muted hover:text-gray-700 dark:hover:text-gray-200 outline-none" :aria-label="$t('dashboardCollab.share.removeAccess')" @click="picked.splice(idx, 1)">
                                    <UIcon name="i-heroicons-x-mark" class="w-3.5 h-3.5" />
                                </button>
                            </span>
                            <input v-model="query" type="text" data-testid="folder-share-input"
                                class="flex-1 min-w-[140px] border-none outline-none text-sm bg-transparent p-0 placeholder:text-ink-muted"
                                :placeholder="picked.length ? '' : $t('dashboardCollab.share.addPeopleAndGroups')"
                                @focus="dropdown = true" @blur="dropdown = false"
                                @keydown.enter.prevent="matches[0] && pick(matches[0])"
                                @keydown.backspace="!query && picked.pop()" />
                            <div v-if="dropdown && matches.length"
                                class="absolute start-0 end-0 top-full mt-1 bg-white dark:bg-gray-900 border border-gray-200 dark:border-gray-700 rounded-lg shadow-lg z-50 max-h-56 overflow-y-auto py-1">
                                <button v-for="o in matches" :key="o.key" type="button" data-testid="folder-share-option"
                                    class="w-full text-start px-3 py-2 text-sm hover:bg-gray-50 dark:hover:bg-gray-800 flex items-center gap-3"
                                    @mousedown.prevent="pick(o)">
                                    <div class="w-8 h-8 rounded-full flex items-center justify-center text-sm font-medium text-white flex-shrink-0" :class="avatarColor(o.id)">
                                        <UIcon v-if="o.type === 'group'" name="i-heroicons-user-group" class="w-4 h-4" />
                                        <template v-else>{{ initial(o.label) }}</template>
                                    </div>
                                    <div class="flex flex-col min-w-0">
                                        <bdi class="text-gray-900 dark:text-white truncate">{{ o.label }}</bdi>
                                        <span v-if="o.sub" class="text-xs text-ink-muted truncate"><bdi>{{ o.sub }}</bdi></span>
                                    </div>
                                </button>
                            </div>
                        </div>
                        <FolderRoleSelect v-if="picked.length" v-model="pickedRole" boxed class="mt-1" :disabled="saving" />
                    </div>
                </div>

                <!-- A creator-run dashboard inside would reach new people: confirm. -->
                <div v-if="pendingConfirm" class="mt-3 flex gap-2 rounded-lg bg-amber-50 dark:bg-amber-950/40 border border-amber-200 dark:border-amber-900 px-3 py-2 text-xs text-amber-800 dark:text-amber-200"
                    role="alert" data-testid="folder-share-creator-confirm">
                    <UIcon name="i-heroicons-exclamation-triangle" class="w-4 h-4 shrink-0 mt-0.5" aria-hidden="true" />
                    <span class="flex-1">{{ $t('dashboardFolders.audience.creatorShare', { n: pendingConfirm.count }, pendingConfirm.count) }}</span>
                    <button class="font-medium underline shrink-0" data-testid="folder-share-confirm" @click="confirmPending">{{ $t('dashboardFolders.audience.confirmSave') }}</button>
                </div>
                <p v-if="saveError" class="mt-2 text-xs text-red-600" role="alert">{{ saveError }}</p>

                <!-- People with access -->
                <section class="mt-5" data-testid="folder-share-list">
                    <h3 class="text-sm font-medium text-gray-900 dark:text-white mb-1">{{ $t('dashboardCollab.share.peopleWithAccess') }}</h3>
                    <p v-if="!canManage" class="text-xs text-ink-muted mb-1 flex items-start gap-1.5" data-testid="folder-share-read-only">
                        <UIcon name="i-heroicons-lock-closed" class="w-3.5 h-3.5 flex-shrink-0 mt-px" />
                        <span>{{ $t('dashboardCollab.share.readOnly') }}</span>
                    </p>
                    <div class="-mx-2">
                        <!-- The owner -->
                        <div class="flex items-center justify-between gap-3 py-2 px-2 rounded-lg" data-testid="folder-share-owner">
                            <div class="flex items-center gap-3 min-w-0">
                                <div class="w-8 h-8 flex-shrink-0 rounded-full flex items-center justify-center text-sm font-medium text-white" :class="avatarColor(sharing.owner.id)">
                                    {{ initial(sharing.owner.name || sharing.owner.email) }}
                                </div>
                                <div class="flex flex-col min-w-0">
                                    <bdi class="text-sm text-gray-900 dark:text-gray-100 truncate">{{ sharing.owner.name || sharing.owner.email }}</bdi>
                                    <bdi v-if="sharing.owner.email && sharing.owner.name" class="text-xs text-ink-muted truncate">{{ sharing.owner.email }}</bdi>
                                </div>
                            </div>
                            <UDropdown v-if="canTransfer" :items="ownerMenu" :popper="{ placement: 'bottom-end' }">
                                <button type="button" class="flex items-center gap-1 text-sm text-ink-muted rounded-md px-2 py-1 hover:bg-gray-100 dark:hover:bg-gray-800" data-testid="folder-share-owner-menu">
                                    {{ $t('dashboardCollab.share.owner') }}
                                    <UIcon name="i-heroicons-chevron-down" class="w-3.5 h-3.5" />
                                </button>
                            </UDropdown>
                            <span v-else class="text-sm text-ink-muted flex-shrink-0 pe-2">{{ $t('dashboardCollab.share.owner') }}</span>
                        </div>

                        <!-- People and groups given a role here -->
                        <div v-for="row in rows" :key="row.key"
                            class="flex items-center justify-between gap-3 py-2 px-2 rounded-lg hover:bg-gray-50 dark:hover:bg-gray-800/60"
                            data-testid="folder-share-row">
                            <div class="flex items-center gap-3 min-w-0">
                                <div class="w-8 h-8 flex-shrink-0 rounded-full flex items-center justify-center text-sm font-medium text-white" :class="avatarColor(row.id)">
                                    <UIcon v-if="row.type === 'group'" name="i-heroicons-user-group" class="w-4 h-4" />
                                    <template v-else>{{ initial(row.name || row.email) }}</template>
                                </div>
                                <div class="flex flex-col min-w-0">
                                    <bdi class="text-sm text-gray-900 dark:text-gray-100 truncate">{{ row.name || row.email || $t('dashboardFolders.share.unknown') }}</bdi>
                                    <bdi v-if="row.type === 'user' && row.name && row.email" class="text-xs text-ink-muted truncate">{{ row.email }}</bdi>
                                    <span v-else-if="row.type === 'group'" class="text-xs text-ink-muted truncate">{{ $t('share.groupMembers', groupCount(row.id), groupCount(row.id)) }}</span>
                                </div>
                            </div>
                            <FolderRoleSelect v-if="canManage" :model-value="row.role" removable :disabled="saving"
                                @update:model-value="role => changeRole(row, role)" @remove="removeRow(row)" />
                            <span v-else class="text-sm text-ink-muted pe-2">{{ $t(`dashboardFolders.roles.${row.role}`) }}</span>
                        </div>

                        <!-- From the folders above -->
                        <template v-if="!sharing.limited_access && sharing.inherited.length">
                            <div class="px-2 pt-3 pb-1 text-xs font-medium text-ink-muted">{{ $t('dashboardFolders.share.inherited') }}</div>
                            <div v-for="p in sharing.inherited" :key="`${p.type}:${p.id}:${p.from_folder?.id}`"
                                class="flex items-center justify-between gap-3 py-2 px-2" data-testid="folder-share-inherited">
                                <div class="flex items-center gap-3 min-w-0">
                                    <div class="w-8 h-8 flex-shrink-0 rounded-full flex items-center justify-center text-sm font-medium text-white opacity-70" :class="avatarColor(p.id)">
                                        <UIcon v-if="p.type === 'group'" name="i-heroicons-user-group" class="w-4 h-4" />
                                        <template v-else>{{ initial(p.name || p.email) }}</template>
                                    </div>
                                    <div class="flex flex-col min-w-0">
                                        <bdi class="text-sm text-gray-700 dark:text-gray-300 truncate">{{ p.name || p.email || $t('dashboardFolders.share.unknown') }}</bdi>
                                        <span class="text-xs text-ink-muted truncate">
                                            <template v-if="p.from_folder?.name">{{ $t('dashboardFolders.share.via', { folder: p.from_folder.name }) }}</template>
                                            <template v-else>{{ $t('dashboardFolders.share.viaHidden') }}</template>
                                        </span>
                                    </div>
                                </div>
                                <span class="text-sm text-ink-muted pe-2">{{ $t(`dashboardFolders.roles.${p.role}`) }}</span>
                            </div>
                        </template>
                    </div>
                </section>

                <!-- General access: the people listed, or everyone in the organization (view). -->
                <section class="mt-5" data-testid="folder-share-general">
                    <h3 class="text-sm font-medium text-gray-900 dark:text-white mb-2">{{ $t('dashboardCollab.share.generalAccess') }}</h3>
                    <div class="flex items-start gap-3">
                        <div class="w-8 h-8 flex-shrink-0 rounded-full flex items-center justify-center"
                            :class="orgOpen ? 'bg-green-100 dark:bg-green-900/40 text-green-700 dark:text-green-400' : 'bg-gray-100 dark:bg-gray-800 text-gray-600 dark:text-gray-300'">
                            <UIcon :name="orgOpen ? 'i-heroicons-building-office' : 'i-heroicons-lock-closed'" class="w-4 h-4" />
                        </div>
                        <div class="min-w-0 flex-1">
                            <USelectMenu
                                v-if="canManage"
                                :model-value="sharing.org_access"
                                :options="generalOptions"
                                value-attribute="value"
                                option-attribute="label"
                                variant="none"
                                size="sm"
                                :disabled="saving"
                                :popper="{ placement: 'bottom-start' }"
                                :ui="{ base: 'w-auto', padding: { sm: 'ps-1.5 pe-7 py-1' }, rounded: 'rounded-md' }"
                                :ui-menu="{ width: 'w-72' }"
                                class="-ms-1.5 inline-flex hover:bg-gray-100 dark:hover:bg-gray-800 rounded-md"
                                data-testid="folder-share-general-select"
                                @update:model-value="v => setOrgAccess(v)"
                            >
                                <template #label>
                                    <span class="text-sm font-medium text-gray-900 dark:text-white">{{ generalOption.label }}</span>
                                </template>
                                <template #option="{ option }">
                                    <div class="flex items-start gap-2.5 py-0.5">
                                        <UIcon :name="option.icon" class="w-4 h-4 flex-shrink-0 mt-0.5 text-ink-muted" />
                                        <div class="flex flex-col">
                                            <span class="text-sm">{{ option.label }}</span>
                                            <span class="text-xs text-ink-muted whitespace-normal">{{ option.description }}</span>
                                        </div>
                                    </div>
                                </template>
                            </USelectMenu>
                            <div v-else class="text-sm font-medium text-gray-900 dark:text-white">{{ generalOption.label }}</div>
                            <p class="text-xs text-ink-muted mt-0.5">{{ generalOption.description }}</p>
                            <!-- Open to everyone from a folder above (and not limited here). -->
                            <p v-if="!orgOwn && sharing.org_access_from && !sharing.limited_access" class="text-xs text-ink-muted mt-1 flex items-start gap-1.5"
                                data-testid="folder-share-general-inherited">
                                <UIcon name="i-heroicons-building-office" class="w-3.5 h-3.5 flex-shrink-0 mt-px" />
                                <span v-if="sharing.org_access_from.name">{{ $t('dashboardFolders.share.generalFromAbove', { folder: sharing.org_access_from.name }) }}</span>
                                <span v-else>{{ $t('dashboardFolders.share.generalFromAboveHidden') }}</span>
                            </p>
                        </div>
                    </div>
                </section>

                <!-- Limited access (a folder inside another one) -->
                <section v-if="canLimit" class="mt-5">
                    <h3 class="text-sm font-medium text-gray-900 dark:text-white mb-2">{{ $t('dashboardFolders.share.accessFromAbove') }}</h3>
                    <div class="flex items-center gap-3">
                        <div class="w-8 h-8 flex-shrink-0 rounded-full flex items-center justify-center"
                            :class="limited ? 'bg-gray-100 text-gray-600 dark:bg-gray-800 dark:text-gray-300' : 'bg-green-100 text-green-700 dark:bg-green-900/40 dark:text-green-400'">
                            <UIcon :name="limited ? 'i-heroicons-lock-closed' : 'i-heroicons-arrow-down-right'" class="w-4 h-4" />
                        </div>
                        <div class="flex-1 min-w-0">
                            <div class="text-sm text-gray-900 dark:text-gray-100">{{ limited ? $t('dashboardFolders.share.limited') : $t('dashboardFolders.share.inheritsTitle') }}</div>
                            <div class="text-xs text-ink-muted">{{ limited ? $t('dashboardFolders.share.limitedHint') : $t('dashboardFolders.share.inheritsHint') }}</div>
                        </div>
                        <UToggle :model-value="limited" :disabled="saving" :aria-label="$t('dashboardFolders.share.limited')"
                            data-testid="folder-share-limited" @update:model-value="v => setLimited(v)" />
                    </div>
                </section>

                <!-- Hand it on -->
                <section v-if="transferOpen" class="mt-5 rounded-lg border border-gray-200 dark:border-gray-700 p-3 space-y-2" data-testid="folder-transfer">
                    <h3 class="text-sm font-medium text-gray-900 dark:text-white">{{ $t('dashboardFolders.share.transfer') }}</h3>
                    <p class="text-xs text-ink-muted">{{ $t('dashboardFolders.share.transferHint') }}</p>
                    <p v-if="transferConfirm" class="text-xs text-amber-800 dark:text-amber-200" role="alert">
                        {{ $t('dashboardFolders.audience.creatorShare', { n: transferConfirm }, transferConfirm) }}
                    </p>
                    <div class="flex items-center gap-2">
                        <USelectMenu v-model="newOwner" :options="people" searchable option-attribute="label" by="key"
                            class="flex-1 min-w-0" :placeholder="$t('dashboardFolders.share.transferTo')" data-testid="folder-transfer-picker" />
                        <UButton color="primary" size="sm" :disabled="!newOwner" :loading="transferring" :ui="{ rounded: 'rounded-full' }"
                            data-testid="folder-transfer-submit" @click="transfer">
                            {{ transferConfirm ? $t('dashboardFolders.audience.confirmSave') : $t('dashboardFolders.share.transferConfirm') }}
                        </UButton>
                    </div>
                </section>

                <p class="mt-4 text-xs text-ink-muted" data-testid="folder-share-count">
                    {{ $t('dashboardFolders.share.people', { n: sharing.people_count }, sharing.people_count) }}
                </p>
            </div>

            <CopyLinkFallback v-if="copyFailed && folderUrl && !picked.length" :url="folderUrl" class="px-6 mt-2" />

            <!-- Footer: Cancel / Share while people are picked; else Copy link / Done. -->
            <div class="flex items-center justify-between gap-2 px-6 py-4 mt-2">
                <template v-if="picked.length">
                    <span></span>
                    <div class="flex items-center gap-2">
                        <button :disabled="saving" class="h-9 px-4 text-sm font-medium rounded-full text-blue-700 dark:text-blue-400 hover:bg-blue-50 dark:hover:bg-blue-950"
                            @click="picked = []">{{ $t('common.cancel') }}</button>
                        <button :disabled="saving" data-testid="folder-share-submit"
                            class="inline-flex items-center gap-1.5 h-9 px-5 text-sm font-medium rounded-full text-white bg-blue-600 hover:bg-blue-700 disabled:opacity-40"
                            @click="invite">
                            <UIcon v-if="saving" name="i-heroicons-arrow-path" class="w-3.5 h-3.5 animate-spin" />
                            {{ $t('share.share') }}
                        </button>
                    </div>
                </template>
                <template v-else>
                    <button data-testid="folder-share-copy-link" @click="copyLink"
                        class="inline-flex items-center gap-2 h-9 px-4 text-sm font-medium rounded-full border border-gray-300 dark:border-gray-600 text-blue-700 dark:text-blue-400 hover:bg-blue-50 dark:hover:bg-blue-950">
                        <UIcon :name="copied ? 'i-heroicons-check' : 'i-heroicons-link'" class="w-4 h-4" />
                        {{ copied ? $t('share.copied') : $t('share.copyLink') }}
                    </button>
                    <button data-testid="folder-share-done" class="h-9 px-6 text-sm font-medium rounded-full text-white bg-blue-600 hover:bg-blue-700"
                        @click="isOpen = false">{{ $t('dashboardCollab.share.done') }}</button>
                </template>
            </div>
        </div>
    </UModal>
</template>

<script setup lang="ts">
import { copyText } from '~/utils/clipboard'
import FolderRoleSelect from '~/components/dashboards/folders/FolderRoleSelect.vue'
import { folderErrorCode, folderErrorParams, useDashboardFolders, type DashboardFolder, type FolderRole, type FolderSharing } from '~/composables/useDashboardFolders'
import { sharesPayload } from '~/utils/dashboardFolders'

const props = defineProps<{
    folder: DashboardFolder | null
    // From an access request's link: this person is offered, ready to share.
    inviteUserId?: string | null
}>()
const isOpen = defineModel<boolean>({ default: false })
const emit = defineEmits<{ (e: 'changed'): void }>()

const { t } = useI18n()
const toast = useToast()
const { getErrorMessage } = useErrorMessage()
const api = useDashboardFolders()

interface Row { key: string; type: 'user' | 'group'; id: string; name?: string | null; email?: string | null; role: FolderRole }
interface Option { key: string; type: 'user' | 'group'; id: string; label: string; sub?: string; email?: string }

const loading = ref(false)
const loadError = ref('')
const sharing = ref<FolderSharing | null>(null)
const rows = ref<Row[]>([])
const limited = ref(false)
const members = ref<Option[]>([])
const groups = ref<Option[]>([])
const groupSizes = ref<Record<string, number>>({})
const picked = ref<Option[]>([])
const pickedRole = ref<FolderRole>('view')
const query = ref('')
const dropdown = ref(false)
const saving = ref(false)
const saveError = ref('')
// The server asked to confirm (creator-run dashboards reach new people): what to resend.
const pendingConfirm = ref<{ count: number; retry: () => Promise<void> } | null>(null)
const copied = ref(false)
// The clipboard refused the link: show it to copy by hand.
const copyFailed = ref(false)
const folderUrl = computed(() => props.folder ? `${window.location.origin}/f/${props.folder.id}` : '')
const transferOpen = ref(false)
const newOwner = ref<Option | null>(null)
const transferring = ref(false)
const transferConfirm = ref(0)
watch(newOwner, () => { transferConfirm.value = 0 })

const canManage = computed(() => !!sharing.value?.can_manage)
const canLimit = computed(() => canManage.value && !!props.folder?.capabilities.includes('limit_access') && !!props.folder?.nested)
const canTransfer = computed(() => !!props.folder?.capabilities.includes('transfer'))
const taken = computed(() => new Set([...rows.value.map(r => r.key), ...picked.value.map(p => p.key), `user:${sharing.value?.owner.id}`]))
const matches = computed(() => {
    const q = query.value.trim().toLocaleLowerCase()
    return [...members.value, ...groups.value]
        .filter(o => !taken.value.has(o.key))
        .filter(o => !q || o.label.toLocaleLowerCase().includes(q) || (o.email || '').toLocaleLowerCase().includes(q))
        .slice(0, 50)
})
const people = computed(() => members.value.filter(o => o.id !== sharing.value?.owner.id))
// General access: this folder's own setting; open to everyone from above counts for the icon.
const orgOwn = computed(() => sharing.value?.org_access === 'view')
const orgOpen = computed(() => orgOwn.value || (!!sharing.value?.org_access_from && !sharing.value?.limited_access))
const generalOptions = computed(() => [
    { value: 'none', label: t('dashboardCollab.share.restricted'), description: t('dashboardFolders.share.generalRestrictedDesc'), icon: 'i-heroicons-lock-closed' },
    { value: 'view', label: t('share.visibilityInternal'), description: t('dashboardFolders.share.generalOrgDesc'), icon: 'i-heroicons-building-office' },
])
const generalOption = computed(() => generalOptions.value.find(o => o.value === (sharing.value?.org_access || 'none'))!)
const ownerMenu = computed(() => [[{ label: t('dashboardFolders.share.transfer'), icon: 'i-heroicons-arrow-path-rounded-square', click: () => { transferOpen.value = true } }]])

// Avatars: a stable color per person, the first letter of their name (as ShareModal).
const AVATAR_COLORS = ['bg-blue-600', 'bg-emerald-600', 'bg-violet-600', 'bg-amber-600', 'bg-rose-600', 'bg-cyan-600', 'bg-indigo-600', 'bg-teal-600']
const avatarColor = (key: string | null | undefined) => {
    let h = 0
    for (const c of key || '') h = (h * 31 + c.charCodeAt(0)) >>> 0
    return AVATAR_COLORS[h % AVATAR_COLORS.length]
}
const initial = (name?: string | null) => (Array.from((name || '?').trim())[0] || '?').toUpperCase()
const groupCount = (id: string) => groupSizes.value[id] ?? 0

const fromSharing = (share: FolderSharing) => {
    sharing.value = share
    rows.value = share.shares.map(s => ({ key: `${s.type}:${s.id}`, type: s.type, id: s.id, name: s.name, email: s.email, role: s.role }))
    limited.value = share.limited_access
}

const load = async () => {
    if (!props.folder) return
    loading.value = true
    loadError.value = ''
    saveError.value = ''
    pendingConfirm.value = null
    picked.value = []
    query.value = ''
    transferOpen.value = false
    newOwner.value = null
    try {
        const [share, mem, grp] = await Promise.all([
            api.sharing(props.folder.id),
            useMyFetch('/organization/members'),
            useMyFetch('/organization/groups'),
        ])
        fromSharing(share)
        members.value = ((mem.data.value as any[]) || []).map((u: any) => ({
            key: `user:${u.id}`, type: 'user' as const, id: u.id, label: u.name || u.email, sub: u.name ? u.email : undefined, email: u.email,
        }))
        const groupRows = (grp.data.value as any[]) || []
        groupSizes.value = Object.fromEntries(groupRows.map((g: any) => [g.id, g.member_count || 0]))
        groups.value = groupRows.map((g: any) => ({
            key: `group:${g.id}`, type: 'group' as const, id: g.id, label: g.name,
            sub: t('share.groupMembers', g.member_count || 0, g.member_count || 0),
        }))
        if (props.inviteUserId && share.can_manage) {
            const who = members.value.find(m => m.id === props.inviteUserId)
            if (who && !taken.value.has(who.key)) picked.value = [who]
        }
    } catch (e) {
        loadError.value = getErrorMessage(e)
    } finally {
        loading.value = false
    }
}
watch(isOpen, (open) => { if (open) { copyFailed.value = false; load() } })

const pick = (o: Option) => {
    picked.value.push(o)
    query.value = ''
}

// Every change saves the folder's whole list; a creator-run dashboard inside
// that would reach new people asks first (pendingConfirm).
const saveRows = async (next: Row[], confirm = false) => {
    if (!props.folder || !sharing.value) return
    saving.value = true
    saveError.value = ''
    try {
        fromSharing(await api.setShares(props.folder.id, sharesPayload(next, sharing.value.owner.id), confirm))
        pendingConfirm.value = null
        picked.value = []
        emit('changed')
    } catch (e) {
        if (folderErrorCode(e) === 'dashboard_folder.audience_confirm' && !confirm) {
            pendingConfirm.value = { count: Number(folderErrorParams(e).count) || 1, retry: () => saveRows(next, true) }
        } else {
            saveError.value = getErrorMessage(e)
        }
    } finally {
        saving.value = false
    }
}
const invite = () => saveRows([...rows.value, ...picked.value.map(p => ({
    key: p.key, type: p.type, id: p.id, name: p.label, email: p.email, role: pickedRole.value,
}))])
const changeRole = (row: Row, role: FolderRole) => saveRows(rows.value.map(r => r.key === row.key ? { ...r, role } : r))
const removeRow = (row: Row) => saveRows(rows.value.filter(r => r.key !== row.key))
const confirmPending = () => pendingConfirm.value?.retry()

const setLimited = async (value: boolean, confirm = false) => {
    if (!props.folder) return
    saving.value = true
    saveError.value = ''
    try {
        fromSharing(await api.setLimited(props.folder.id, value, confirm))
        pendingConfirm.value = null
        emit('changed')
    } catch (e) {
        if (folderErrorCode(e) === 'dashboard_folder.audience_confirm' && !confirm) {
            pendingConfirm.value = { count: Number(folderErrorParams(e).count) || 1, retry: () => setLimited(value, true) }
        } else {
            saveError.value = getErrorMessage(e)
        }
    } finally {
        saving.value = false
    }
}

const setOrgAccess = async (value: 'none' | 'view', confirm = false) => {
    if (!props.folder || value === sharing.value?.org_access) return
    saving.value = true
    saveError.value = ''
    try {
        fromSharing(await api.setOrgAccess(props.folder.id, value, confirm))
        pendingConfirm.value = null
        emit('changed')
    } catch (e) {
        if (folderErrorCode(e) === 'dashboard_folder.audience_confirm' && !confirm) {
            pendingConfirm.value = { count: Number(folderErrorParams(e).count) || 1, retry: () => setOrgAccess(value, true) }
        } else {
            saveError.value = getErrorMessage(e)
        }
    } finally {
        saving.value = false
    }
}

const copyLink = async () => {
    if (!folderUrl.value) return
    try {
        await copyText(folderUrl.value)
        copyFailed.value = false
        copied.value = true
        setTimeout(() => { copied.value = false }, 2000)
    } catch {
        copyFailed.value = true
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
