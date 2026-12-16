<template>
  <!-- The owner's view of who else gets this trigger, and handing it over.
       Sharing (admins): people it reaches can turn it on for themselves and
       get a run of their own per event; they never see the URL or secret.
       Handing it over: TransferOwnership. -->
  <div class="space-y-4" data-testid="trigger-ownership">
    <section v-if="isAdmin" data-testid="trigger-sharing">
      <h4 class="text-xs font-semibold text-gray-700 dark:text-gray-300">{{ $t('sharedTriggers.sharingSection') }}</h4>
      <p class="text-2xs text-ink-muted mt-0.5 mb-2">{{ $t('sharedTriggers.sharingHint') }}</p>
      <AutomationsAudiencePicker
        v-model:mode="mode"
        v-model:user-ids="userIds"
        v-model:group-ids="groupIds"
        :member-options="memberOptions"
        :group-options="groupOptions"
        testid-prefix="trigger-share"
      />
      <div class="mt-2 flex items-center gap-2">
        <UButton size="2xs" color="blue" variant="soft" :loading="savingShare" :disabled="!shareDirty"
                 data-testid="trigger-share-save" @click="saveSharing">
          {{ $t('sharedTriggers.saveSharing') }}
        </UButton>
        <span v-if="saved.visibility !== 'private'" class="text-2xs text-ink-muted" data-testid="trigger-share-count">
          {{ $t('sharedTriggers.turnedOnCount', { n: saved.turned_on || 0 }) }}
        </span>
      </div>
    </section>

    <AutomationsTransferOwnership
      automation-type="trigger"
      :automation-id="trigger.id"
      :owner-id="trigger.user_id"
      :shared="saved.visibility !== 'private'"
      testid-prefix="trigger-transfer"
    />
  </div>
</template>

<script setup lang="ts">
import type { AudienceMode } from '~/components/automations/AudiencePicker.vue'

const props = defineProps<{ trigger: any }>()
const emit = defineEmits<{ (e: 'sharing', visibility: string): void }>()

const { t } = useI18n()
const toast = useToast()
const permissions = usePermissions()
const isAdmin = computed(() => permissions.value.includes('full_admin_access'))
const { data: currentUser } = useAuth()

type Option = { id: string; label: string }
const members = ref<Option[]>([])
const groupOptions = ref<Option[]>([])
const myId = computed(() => String((currentUser.value as any)?.id || ''))
const memberOptions = computed(() => members.value.filter((m) => m.id !== myId.value))

const mode = ref<AudienceMode>('private')
const userIds = ref<string[]>([])
const groupIds = ref<string[]>([])
const saved = ref<{ visibility: AudienceMode; user_ids: string[]; group_ids: string[]; turned_on: number }>(
  { visibility: 'private', user_ids: [], group_ids: [], turned_on: 0 })
const savingShare = ref(false)
const sameSet = (a: string[], b: string[]) => a.length === b.length && a.every((x) => b.includes(x))
const shareDirty = computed(() => mode.value !== saved.value.visibility
  || (mode.value === 'shared' && (!sameSet(userIds.value, saved.value.user_ids) || !sameSet(groupIds.value, saved.value.group_ids))))

function applySharing(s: any) {
  saved.value = { visibility: s.visibility || 'private', user_ids: s.user_ids || [], group_ids: s.group_ids || [], turned_on: s.turned_on || 0 }
  mode.value = saved.value.visibility
  userIds.value = [...saved.value.user_ids]
  groupIds.value = [...saved.value.group_ids]
}

async function load() {
  const id = props.trigger?.id
  if (!id) return
  const [m, s] = await Promise.all([
    useMyFetch('/organization/members'),
    useMyFetch(`/triggers/${id}/sharing`),
  ])
  members.value = ((m.data.value as any[]) || []).map((u: any) => ({ id: String(u.id), label: u.name ? `${u.name} (${u.email})` : u.email }))
  if (s.data.value) applySharing(s.data.value)
  if (isAdmin.value) {
    const g = await useMyFetch('/organization/groups')
    groupOptions.value = ((g.data.value as any[]) || []).map((x: any) => ({ id: x.id, label: x.name || '' }))
  }
}

async function saveSharing() {
  savingShare.value = true
  try {
    const res = await useMyFetch(`/triggers/${props.trigger.id}/sharing`, {
      method: 'PUT',
      body: { visibility: mode.value, user_ids: mode.value === 'shared' ? userIds.value : [], group_ids: mode.value === 'shared' ? groupIds.value : [] },
    })
    if ((res as any).error?.value) throw (res as any).error.value
    applySharing(res.data.value)
    emit('sharing', saved.value.visibility)
    toast.add({ title: t('sharedTriggers.sharingSaved') })
  } catch (e: any) {
    toast.add({ title: t('common.error'), description: e?.data?.detail || t('sharedTriggers.sharingFailed'), color: 'red' })
  } finally { savingShare.value = false }
}

watch(() => props.trigger?.id, () => load(), { immediate: true })
</script>
