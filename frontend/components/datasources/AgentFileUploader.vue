<template>
  <UModal :model-value="!!pending" :ui="{ width: 'sm:max-w-lg' }" @update:model-value="(v) => { if (!v) answer('skip') }">
    <div v-if="pending" class="p-6 space-y-4" data-testid="replace-file-dialog">
      <div>
        <h2 class="text-lg font-semibold text-ink">{{ $t('files.replace.title') }}</h2>
        <p class="text-sm text-ink-2 mt-1 break-all"><bdi>{{ pending.filename }}</bdi></p>
      </div>

      <div v-if="!pending.ready" class="text-xs text-ink-muted">{{ $t('common.loading') }}</div>
      <template v-else>
        <fieldset v-if="pending.options.length > 1" class="space-y-1.5" data-testid="replace-file-options">
          <legend class="text-sm text-ink-2 mb-1.5">{{ $t('files.replace.chooseWhich') }}</legend>
          <label v-for="o in pending.options" :key="o.file.id" class="flex items-start gap-2 rounded-md border border-line px-3 py-2 text-xs cursor-pointer">
            <input v-model="pending.chosen" type="radio" name="replace-file" :value="o.file.id" class="mt-0.5" :data-testid="`replace-file-option-${o.file.id}`" />
            <span>
              <span class="block text-ink-2">{{ $t('files.replace.addedOn', { date: addedOn(o.file) }) }}</span>
              <span class="block text-ink-muted">{{ summary(o) }}</span>
            </span>
          </label>
        </fieldset>
        <div v-if="canReplace" class="text-sm text-ink-2 space-y-2">
          <p>{{ $t('files.replace.replaceHint') }}</p>
          <p v-if="!chosen?.usage" class="text-xs text-amber-700 dark:text-amber-300" data-testid="replace-file-usage-unknown">{{ $t('files.replace.usageUnknown') }}</p>
          <div v-else-if="usedBy(chosen.usage).length" class="rounded-md border border-line bg-surface-subtle px-3 py-2" data-testid="replace-file-usage">
            <p class="text-xs text-ink-muted">{{ $t('files.replace.usedBy') }}</p>
            <ul class="mt-1 text-xs space-y-0.5"><li v-for="line in usedBy(chosen.usage)" :key="line">{{ line }}</li></ul>
          </div>
          <p class="text-xs text-ink-muted">{{ $t('files.replace.sameStructure') }}</p>
        </div>
        <p v-else class="text-sm text-ink-2" data-testid="replace-file-refused">{{ $t('files.replace.shared') }}</p>
        <p class="text-xs text-ink-muted">{{ $t('files.replace.keepBothHint') }}</p>
      </template>

      <div class="flex justify-end gap-2 pt-2">
        <UButton color="gray" variant="ghost" size="sm" data-testid="replace-file-cancel" @click="answer('skip')">{{ $t('common.cancel') }}</UButton>
        <UButton color="gray" variant="outline" size="sm" data-testid="replace-file-keep-both" @click="answer('keep')">{{ $t('files.replace.keepBoth') }}</UButton>
        <UButton v-if="pending.ready && canReplace" color="blue" size="sm" data-testid="replace-file-confirm" @click="answer('replace')">{{ $t('files.replace.confirm') }}</UButton>
      </div>
    </div>
  </UModal>
</template>

<script setup lang="ts">
// Uploads to an agent's Files. A file whose name is already there is asked
// about: saved queries read files by id, so only a replace reaches them.
type Usage = { broadcasts: number; dashboards: number; other_agents: number; can_replace: boolean }
// `usage` is null when it could not be read.
type Option = { file: any; usage: Usage | null }
type Answer = 'replace' | 'keep' | 'skip'
export type UploadOutcome = { added: any[]; replaced: any[]; failed: { name: string; error: any }[] }

const { t, locale } = useI18n()
const pending = ref<{ filename: string; options: Option[]; chosen: string; ready: boolean } | null>(null)
let resolveAnswer: ((a: Answer) => void) | null = null

const chosen = computed(() => pending.value?.options.find((o) => o.file.id === pending.value?.chosen))
// Without the counts the server still decides whether a replace is allowed.
const canReplace = computed(() => chosen.value?.usage?.can_replace ?? true)

function usedBy(u: Usage): string[] {
  return [
    u.broadcasts && t('files.replace.usedByBroadcasts', { n: u.broadcasts }),
    u.dashboards && t('files.replace.usedByDashboards', { n: u.dashboards }),
    u.other_agents && t('files.replace.usedByAgents', { n: u.other_agents }),
  ].filter(Boolean) as string[]
}
function summary(o: Option): string {
  if (!o.usage) return t('files.replace.usageUnknown')
  return usedBy(o.usage).join(' · ') || t('files.replace.notUsed')
}
const addedOn = (f: any) => new Intl.DateTimeFormat(locale.value, { dateStyle: 'medium', timeStyle: 'short' })
  .format(new Date(/Z|[+-]\d\d:\d\d$/.test(f.created_at) ? f.created_at : f.created_at + 'Z'))

function answer(a: Answer) {
  pending.value = null
  resolveAnswer?.(a)
  resolveAnswer = null
}
onBeforeUnmount(() => answer('skip'))

/** `sameNamed` newest first. Returns the answer and the file it is about. */
async function ask(dsId: string, sameNamed: any[]): Promise<{ choice: Answer; id: string }> {
  const answered = new Promise<Answer>((resolve) => { resolveAnswer = resolve })
  pending.value = { filename: sameNamed[0].filename, options: [], chosen: sameNamed[0].id, ready: false }
  const mine = pending.value
  mine.options = await Promise.all(sameNamed.map(async (file) => {
    const { data } = await useMyFetch<Usage>(`/data_sources/${dsId}/files/${file.id}/usage`, { method: 'GET' })
    return { file, usage: data.value || null }
  }))
  // The one saved queries read is the one a new version is meant for.
  const readers = (o: Option) => (o.usage ? o.usage.broadcasts + o.usage.dashboards : 0)
  mine.chosen = [...mine.options].sort((a, b) => readers(b) - readers(a))[0].file.id
  mine.ready = true
  const choice = await answered
  return { choice, id: mine.chosen }
}

// The same name typed on two systems can differ only in Unicode form.
const sameName = (a: string, b: string) => (a || '').normalize('NFC') === (b || '').normalize('NFC')

async function upload(dsId: string, selected: File[]): Promise<UploadOutcome> {
  const out: UploadOutcome = { added: [], replaced: [], failed: [] }
  // Read now: another view or person may have changed the list.
  const { data } = await useMyFetch<any[]>(`/data_sources/${dsId}/files`, { method: 'GET' })
  const known = [...(data.value || [])]
  for (const file of selected) {
    const sameNamed = known.filter((f) => sameName(f.filename, file.name))
      .sort((a, b) => String(b.created_at).localeCompare(String(a.created_at)))
    const { choice, id } = sameNamed.length ? await ask(dsId, sameNamed) : { choice: 'keep', id: '' }
    if (choice === 'skip') continue
    const fd = new FormData(); fd.append('file', file)
    const replace = choice === 'replace'
    const { data: saved, error } = await useMyFetch<any>(
      `/data_sources/${dsId}/files` + (replace ? `/${id}/content` : ''), { method: replace ? 'PUT' : 'POST', body: fd })
    if (error.value || !saved.value) { out.failed.push({ name: file.name, error: error.value }); continue }
    if (replace) out.replaced.push(saved.value)
    else { out.added.push(saved.value); known.push(saved.value) }
  }
  return out
}
defineExpose({ upload })
</script>
