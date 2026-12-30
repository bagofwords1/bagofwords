<template>
  <UModal v-model="open" :ui="{ width: 'sm:max-w-md' }">
    <div class="space-y-4 p-5" data-testid="watch-share-dialog">
      <h3 class="text-sm font-semibold text-ink">{{ $t('watches.shareTitle', { title: watch.title }) }}</h3>
      <div>
        <div class="mb-1.5 text-xs text-ink-muted">{{ $t('watches.shareWho') }}</div>
        <AudiencePicker v-model:mode="mode" v-model:user-ids="userIds" v-model:group-ids="groupIds" :member-options="members" :group-options="groups" testid-prefix="watch-share" />
      </div>
      <p class="text-xs leading-relaxed text-ink-muted">{{ $t(mode !== 'private' ? 'watches.shareNote' : watch.shared ? 'watches.shareStopNote' : 'watches.sharePrivate') }}</p>
      <p v-if="mode !== 'private' && watch.action === 'prompt'" class="text-xs leading-relaxed text-ink-muted">{{ $t('watches.sharePromptNote') }}</p>
      <TransferOwnership v-if="watch.shared" automation-type="watch" :automation-id="watch.id" :owner-id="watch.user_id" :shared="true" />
      <div class="flex justify-end gap-2">
        <UButton color="gray" variant="ghost" size="xs" @click="open = false">{{ $t('common.cancel') }}</UButton>
        <UButton color="blue" size="xs" :loading="saving" :disabled="mode === 'shared' && !userIds.length && !groupIds.length" data-testid="watch-share-save" @click="save">{{ $t('common.save') }}</UButton>
      </div>
    </div>
  </UModal>
</template>

<script setup lang="ts">
import AudiencePicker, { type AudienceMode } from '~/components/automations/AudiencePicker.vue'
import TransferOwnership from '~/components/automations/TransferOwnership.vue'

const props = defineProps<{ watch: any }>()
const emit = defineEmits<{ (e: 'saved', watch: any): void }>()
const open = defineModel<boolean>({ default: false })

const { act, request } = useWatches()
const mode = ref<AudienceMode>('private')
const userIds = ref<string[]>([])
const groupIds = ref<string[]>([])
const members = ref<{ id: string; label: string }[]>([])
const groups = ref<{ id: string; label: string }[]>([])
const saving = ref(false)

watch(open, async (v) => {
  if (!v) return
  const s = props.watch.shared
  mode.value = s ? (s.visibility === 'internal' ? 'internal' : 'shared') : 'private'
  userIds.value = [...(s?.user_ids || [])]
  groupIds.value = [...(s?.group_ids || [])]
  const [m, g] = await Promise.all([
    request<any[]>('/organization/members').catch(() => []), request<any[]>('/organization/groups').catch(() => [])])
  members.value = (m || []).filter((x) => x.user && String(x.user.id) !== String(props.watch.user_id))
    .map((x) => ({ id: String(x.user.id), label: x.user.name ? `${x.user.name} (${x.user.email})` : x.user.email }))
  groups.value = (g || []).map((x) => ({ id: String(x.id), label: x.name || '' }))
}, { immediate: true })

async function save() {
  saving.value = true
  const w = await act<any>(`/watches/${props.watch.id}/sharing`, 'PUT', {
    visibility: mode.value, user_ids: mode.value === 'shared' ? userIds.value : [], group_ids: mode.value === 'shared' ? groupIds.value : [] })
  saving.value = false
  if (w) { emit('saved', w); open.value = false }
}
</script>
