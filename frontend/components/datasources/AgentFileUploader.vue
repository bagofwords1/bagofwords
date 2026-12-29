<template>
  <UModal :model-value="!!pending" :ui="{ width: 'sm:max-w-lg' }" @update:model-value="(v) => { if (!v) answer('skip') }">
    <div v-if="pending" class="p-6 space-y-4" data-testid="replace-file-dialog">
      <div>
        <h2 class="text-lg font-semibold text-ink">{{ $t('files.replace.title') }}</h2>
        <p class="text-sm text-ink-2 mt-1 break-all"><bdi>{{ pending.existing.filename }}</bdi></p>
      </div>

      <div v-if="!pending.usage" class="text-xs text-ink-muted">{{ $t('common.loading') }}</div>
      <template v-else>
        <div v-if="pending.usage.can_replace" class="text-sm text-ink-2 space-y-2">
          <p>{{ $t('files.replace.replaceHint') }}</p>
          <div v-if="usedBy.length" class="rounded-md border border-line bg-surface-subtle px-3 py-2" data-testid="replace-file-usage">
            <p class="text-xs text-ink-muted">{{ $t('files.replace.usedBy') }}</p>
            <ul class="mt-1 text-xs space-y-0.5"><li v-for="line in usedBy" :key="line">{{ line }}</li></ul>
          </div>
          <p class="text-xs text-ink-muted">{{ $t('files.replace.sameStructure') }}</p>
        </div>
        <p v-else class="text-sm text-ink-2" data-testid="replace-file-refused">{{ $t('files.replace.shared') }}</p>
        <p class="text-xs text-ink-muted">{{ $t('files.replace.keepBothHint') }}</p>
      </template>

      <div class="flex justify-end gap-2 pt-2">
        <UButton color="gray" variant="ghost" size="sm" data-testid="replace-file-cancel" @click="answer('skip')">{{ $t('common.cancel') }}</UButton>
        <UButton color="gray" variant="outline" size="sm" data-testid="replace-file-keep-both" @click="answer('keep')">{{ $t('files.replace.keepBoth') }}</UButton>
        <UButton v-if="pending.usage?.can_replace" color="blue" size="sm" data-testid="replace-file-confirm" @click="answer('replace')">{{ $t('files.replace.confirm') }}</UButton>
      </div>
    </div>
  </UModal>
</template>

<script setup lang="ts">
// Uploads to an agent's Files. A file whose name is already there is asked
// about: saved queries read files by id, so only a replace reaches them.
type Usage = { broadcasts: number; dashboards: number; other_agents: number; can_replace: boolean }
type Answer = 'replace' | 'keep' | 'skip'
export type UploadOutcome = { added: any[]; replaced: any[]; failed: { name: string; error: any }[] }

const { t } = useI18n()
const pending = ref<{ existing: any; usage: Usage | null } | null>(null)
let resolveAnswer: ((a: Answer) => void) | null = null

const usedBy = computed(() => {
  const u = pending.value?.usage
  if (!u) return []
  return [
    u.broadcasts && t('files.replace.usedByBroadcasts', { n: u.broadcasts }),
    u.dashboards && t('files.replace.usedByDashboards', { n: u.dashboards }),
    u.other_agents && t('files.replace.usedByAgents', { n: u.other_agents }),
  ].filter(Boolean) as string[]
})

function answer(a: Answer) {
  pending.value = null
  resolveAnswer?.(a)
  resolveAnswer = null
}
onBeforeUnmount(() => answer('skip'))

async function ask(dsId: string, existing: any): Promise<Answer> {
  const answered = new Promise<Answer>((resolve) => { resolveAnswer = resolve })
  pending.value = { existing, usage: null }
  const mine = pending.value
  const { data } = await useMyFetch<Usage>(`/data_sources/${dsId}/files/${existing.id}/usage`, { method: 'GET' })
  // Without the counts the server still decides whether a replace is allowed.
  if (pending.value === mine) mine.usage = data.value || { broadcasts: 0, dashboards: 0, other_agents: 0, can_replace: true }
  return answered
}

// The same name typed on two systems can differ only in Unicode form.
const sameName = (a: string, b: string) => (a || '').normalize('NFC') === (b || '').normalize('NFC')

async function upload(dsId: string, selected: File[]): Promise<UploadOutcome> {
  const out: UploadOutcome = { added: [], replaced: [], failed: [] }
  // Read now: another view or person may have changed the list.
  const { data } = await useMyFetch<any[]>(`/data_sources/${dsId}/files`, { method: 'GET' })
  const known = [...(data.value || [])]
  for (const file of selected) {
    // Several of that name: the newest is the one in use.
    const existing = known.filter((f) => sameName(f.filename, file.name))
      .sort((a, b) => String(b.created_at).localeCompare(String(a.created_at)))[0]
    const choice = existing ? await ask(dsId, existing) : 'keep'
    if (choice === 'skip') continue
    const fd = new FormData(); fd.append('file', file)
    const replace = choice === 'replace'
    const { data: saved, error } = await useMyFetch<any>(
      `/data_sources/${dsId}/files` + (replace ? `/${existing.id}/content` : ''), { method: replace ? 'PUT' : 'POST', body: fd })
    if (error.value || !saved.value) { out.failed.push({ name: file.name, error: error.value }); continue }
    if (replace) out.replaced.push(saved.value)
    else { out.added.push(saved.value); known.push(saved.value) }
  }
  return out
}
defineExpose({ upload })
</script>
