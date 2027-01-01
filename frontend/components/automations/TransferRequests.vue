<template>
  <!-- Requests to take over someone's trigger or shared task. Each stays until
       the person answers: it runs as them once they accept, so nothing is
       handed over silently. -->
  <div v-if="items.length" class="mb-4 space-y-1.5" data-testid="transfer-requests">
    <div
      v-for="req in items"
      :key="req.id"
      class="rounded-lg border border-blue-100 bg-blue-50/60 dark:border-blue-900/60 dark:bg-blue-950/30 px-3 py-2 text-xs text-gray-700 dark:text-gray-300"
      :data-testid="`transfer-request-${req.id}`"
    >
      <div class="flex items-center gap-2">
        <UIcon :name="req.automation_type === 'trigger' ? 'i-heroicons-bolt' : req.automation_type === 'watch' ? 'i-heroicons-eye' : 'i-heroicons-clock'" class="w-4 h-4 shrink-0 text-blue-500" />
        <span class="min-w-0 flex-1">
          <template v-if="req.status === 'accepted'">
            <UIcon name="i-heroicons-check" class="w-3 h-3 align-[-2px] text-green-600" />
            <i18n-t keypath="transfers.accepted" tag="span">
              <template #name><bdi class="font-medium">{{ req.automation_name }}</bdi></template>
            </i18n-t>
          </template>
          <i18n-t v-else keypath="transfers.incoming" tag="span">
            <template #actor><bdi>{{ req.requested_by_name }}</bdi></template>
            <template #name><bdi class="font-medium text-gray-900 dark:text-gray-100">{{ req.automation_name }}</bdi></template>
          </i18n-t>
        </span>
        <template v-if="req.status === 'pending'">
          <button
            type="button"
            class="shrink-0 px-1.5 py-0.5 rounded text-2xs text-gray-500 hover:text-gray-700 dark:text-gray-400 dark:hover:text-gray-200"
            :disabled="busyId === req.id"
            :data-testid="`transfer-decline-${req.id}`"
            @click="decide(req, 'decline')"
          >{{ $t('transfers.decline') }}</button>
          <button
            type="button"
            class="shrink-0 px-2 py-0.5 rounded-md text-2xs font-medium text-white bg-blue-600 hover:bg-blue-700 disabled:opacity-50"
            :disabled="busyId === req.id"
            :data-testid="`transfer-accept-${req.id}`"
            @click="decide(req, 'accept')"
          >{{ $t('transfers.accept') }}</button>
        </template>
        <button v-else type="button" class="shrink-0 text-ink-subtle hover:text-ink-2" @click="dismiss(req)">
          <UIcon name="i-heroicons-x-mark" class="w-3.5 h-3.5" />
        </button>
      </div>
      <p v-if="req.status === 'pending'" class="mt-1 ps-6 text-2xs text-ink-muted">{{ $t('transfers.incomingHint') }}</p>
      <!-- What came over without them: things they cannot use were left out. -->
      <ul v-if="req.status === 'accepted' && droppedLines(req).length" class="mt-1 ps-6 text-2xs text-amber-700 dark:text-amber-300 list-disc list-inside" :data-testid="`transfer-dropped-${req.id}`">
        <li v-for="line in droppedLines(req)" :key="line">{{ line }}</li>
      </ul>
      <div v-if="req.secret" class="mt-1.5 ms-6 flex items-center gap-2 rounded border border-green-200 dark:border-green-900 bg-green-50/50 dark:bg-green-950/30 px-2 py-1">
        <span class="text-2xs text-ink-muted shrink-0">{{ $t('transfers.newSecret') }}</span>
        <code class="flex-1 text-2xs truncate" :data-testid="`transfer-secret-${req.id}`">{{ req.secret }}</code>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
const emit = defineEmits<{ (e: 'changed', type: string): void }>()

const { t } = useI18n()
const toast = useToast()
const items = ref<any[]>([])
const busyId = ref<string | null>(null)

async function load() {
  try {
    const res = await useMyFetch('/automation-transfers', { query: { direction: 'incoming' } })
    items.value = ((res.data.value as any)?.transfers) || []
  } catch { items.value = [] }
}

async function decide(req: any, action: 'accept' | 'decline') {
  busyId.value = req.id
  try {
    const res = await useMyFetch(`/automation-transfers/${req.id}/${action}`, { method: 'POST' })
    if ((res as any).error?.value) throw (res as any).error.value
    if (action === 'accept') {
      Object.assign(req, res.data.value)
      emit('changed', req.automation_type)
    } else {
      items.value = items.value.filter((x) => x.id !== req.id)
    }
  } catch (e: any) {
    toast.add({ title: t('common.error'), description: e?.data?.detail || t('transfers.failed'), color: 'red' })
    await load()
  } finally { busyId.value = null }
}

function dismiss(req: any) { items.value = items.value.filter((x) => x.id !== req.id) }

function droppedLines(req: any): string[] {
  const d = req.dropped || {}
  const out: string[] = []
  if (d.agents?.length) out.push(t('transfers.droppedAgents', { names: d.agents.join(', ') }))
  if (d.folders) out.push(t('transfers.droppedFolders', { n: d.folders }))
  if (d.project) out.push(t('transfers.droppedProject', { name: typeof d.project === 'string' ? d.project : '' }))
  if (d.model) out.push(t('transfers.droppedModel'))
  if (d.signing_key) out.push(t('transfers.droppedSigningKey'))
  return out
}

onMounted(load)
defineExpose({ load })
</script>
