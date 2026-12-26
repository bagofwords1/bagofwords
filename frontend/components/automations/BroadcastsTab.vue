<template>
  <div data-testid="automations-broadcasts">
    <div v-if="loading" class="flex justify-center py-10"><Spinner class="w-4 h-4" /></div>
    <div v-else-if="!enabled" class="text-xs text-ink-muted py-10 text-center">{{ $t('broadcasts.list.disabled') }}</div>
    <div v-else-if="!items.length" class="text-xs text-ink-muted py-10 text-center" data-testid="broadcasts-empty">{{ $t('broadcasts.list.empty') }}</div>
    <ul v-else class="divide-y divide-gray-100 dark:divide-gray-800">
      <li v-for="b in items" :key="b.id" class="py-2.5 px-1 -mx-1 flex items-center gap-3 rounded-md cursor-pointer hover:bg-gray-50 dark:hover:bg-gray-800/50" data-testid="broadcast-row" @click="openDetails(b.id)">
        <Icon name="heroicons:megaphone" class="w-4 h-4 text-blue-500 flex-shrink-0" />
        <div class="min-w-0 flex-1">
          <button type="button" class="text-sm text-start text-gray-900 dark:text-gray-100 hover:underline truncate block max-w-full" dir="auto" data-testid="broadcast-row-title" @click.stop="openDetails(b.id)">{{ b.title }}</button>
          <div class="text-xs text-ink-muted flex flex-wrap gap-x-2">
            <span>{{ b.owner?.name || b.owner?.email }}</span>
            <span>· {{ (b.channels || []).map((c: string) => $t(`broadcasts.channels.${c}`)).join(', ') }}</span>
            <span v-if="b.schedule?.cron">· <Icon name="heroicons:clock" class="w-3 h-3" /> {{ getCronLabel(b.schedule.cron) }}</span>
            <span v-if="b.latest_run">· {{ $t(`broadcasts.runStatus.${b.latest_run.status}`) }}<template v-if="b.latest_run.sent"> ({{ b.latest_run.sent }}/{{ b.latest_run.to_send }})</template></span>
          </div>
        </div>
        <span
          class="text-xs px-1.5 py-0.5 rounded-full flex-shrink-0"
          :class="b.status === 'paused' ? 'bg-gray-100 dark:bg-gray-800 text-ink-muted' : b.status === 'draft' ? 'bg-blue-50 dark:bg-blue-950/40 text-blue-700 dark:text-blue-300' : 'bg-emerald-50 dark:bg-emerald-950/40 text-emerald-700 dark:text-emerald-400'"
        >{{ $t(`broadcasts.status.${b.status}`) }}</span>
        <span v-if="b.latest_run?.status === 'waiting_approval' && b.can_approve" class="text-xs px-1.5 py-0.5 rounded-full bg-amber-50 dark:bg-amber-950/40 text-amber-700 dark:text-amber-300 flex-shrink-0" data-testid="broadcast-needs-approval">{{ $t('broadcasts.list.needsApproval') }}</span>
      </li>
    </ul>
    <BroadcastDetailsModal v-model="detailsOpen" :broadcast-id="detailsId" @changed="onChanged" />
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import Spinner from '~/components/Spinner.vue'
import BroadcastDetailsModal from '~/components/automations/BroadcastDetailsModal.vue'
import { useBroadcasts } from '~/composables/useBroadcasts'

const api = useBroadcasts()
const items = ref<any[]>([])
const loading = ref(true)
const enabled = ref(true)
const { getCronLabel } = useCronLabel()
// A row opens what the broadcast is set up to do; its conversation is one
// click further, from the details (and only for those who can open it).
const detailsOpen = ref(false)
const detailsId = ref<string | null>(null)
function openDetails(id: string) { detailsId.value = id; detailsOpen.value = true }
function onChanged(b: any) {
  const i = items.value.findIndex((x) => x.id === b.id)
  if (i >= 0) items.value[i] = { ...items.value[i], status: b.status }
}
onMounted(async () => {
  const [p, l] = await Promise.all([api.permissions(), api.list()])
  enabled.value = !!p.data?.enabled
  items.value = l.data?.items || []
  loading.value = false
})
</script>
