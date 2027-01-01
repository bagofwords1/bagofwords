<!--
  Clone agent: name + description for the new agent, and four choices —
  instructions (own copy / shared / none), saved queries and evals (own copy /
  none) and access (same people / only me).
  Settings, tables, tool policies, prompts and files always come along
  (server side); one line under each row says what the current choice does.
-->
<template>
  <UModal :model-value="modelValue" :ui="{ width: 'sm:max-w-lg' }" @update:model-value="v => emit('update:modelValue', v)">
    <form class="p-5" data-testid="agent-clone-modal" @submit.prevent="submit">
      <div class="flex items-center gap-2">
        <UIcon name="i-heroicons-document-duplicate" class="w-4 h-4 text-gray-400 dark:text-gray-500" />
        <h2 dir="auto" class="text-sm font-semibold text-gray-900 dark:text-white truncate">{{ $t('agentClone.titleFor', { name: agent?.name }) }}</h2>
      </div>

      <label class="block mt-4 text-xs font-medium text-gray-700 dark:text-gray-300" for="agent-clone-name">{{ $t('agentClone.name') }}</label>
      <input
        id="agent-clone-name"
        ref="nameInput"
        v-model="name"
        dir="auto"
        type="text"
        maxlength="255"
        data-testid="agent-clone-name"
        class="mt-1 w-full h-9 text-sm border dark:bg-gray-800 dark:text-gray-100 rounded-md px-2.5 focus:outline-none focus:ring-2 focus:ring-blue-200 dark:focus:ring-blue-500/40"
        :class="nameError ? 'border-red-400' : 'border-gray-200 dark:border-gray-700'"
      />
      <p v-if="nameError" class="mt-1 text-[11px] text-red-600 dark:text-red-400">{{ nameError }}</p>

      <label class="block mt-3 text-xs font-medium text-gray-700 dark:text-gray-300" for="agent-clone-description">{{ $t('agentClone.description') }}</label>
      <textarea
        id="agent-clone-description"
        v-model="description"
        dir="auto"
        rows="2"
        class="mt-1 w-full text-sm border border-gray-200 dark:border-gray-700 dark:bg-gray-800 dark:text-gray-100 rounded-md px-2.5 py-1.5 focus:outline-none focus:ring-2 focus:ring-blue-200 dark:focus:ring-blue-500/40"
      />

      <!-- What always comes along, so the rows below are only the real choices. -->
      <div class="mt-3 flex flex-wrap items-center gap-1.5 text-[11px] text-gray-500 dark:text-gray-400" data-testid="agent-clone-always">
        <span>{{ $t('agentClone.alwaysIncluded') }}</span>
        <span v-for="k in ALWAYS" :key="k" class="inline-flex items-center gap-1 rounded-full border border-gray-200 dark:border-gray-700 px-2 py-px">
          <UIcon name="i-heroicons-check" class="w-3 h-3 text-emerald-600 dark:text-emerald-400" />{{ $t(`agentClone.always.${k}`) }}
        </span>
      </div>

      <div class="mt-3 border-t border-gray-100 dark:border-gray-800">
        <div v-for="row in ROWS" :key="row.key" class="flex items-center gap-2.5 py-2.5 border-b border-gray-100 dark:border-gray-800" :data-testid="`agent-clone-row-${row.key}`">
          <LibraryIcon v-if="row.key === 'queries'" class="w-4 h-4 shrink-0 text-gray-400 dark:text-gray-500" />
          <UIcon v-else-if="row.icon" :name="row.icon" class="w-4 h-4 shrink-0 text-gray-400 dark:text-gray-500" />
          <div class="flex-1 min-w-0">
            <div :id="`agent-clone-label-${row.key}`" class="text-[13px] font-medium text-gray-800 dark:text-gray-200">{{ $t(`agentClone.parts.${row.key}`) }}</div>
            <div class="text-[11px] text-gray-500 dark:text-gray-400 truncate" :data-testid="`agent-clone-hint-${row.key}`">{{ $t(`agentClone.hints.${row.key}.${choice[row.key]}`) }}</div>
          </div>
          <div role="radiogroup" :aria-labelledby="`agent-clone-label-${row.key}`" class="flex shrink-0 gap-0.5 p-0.5 bg-gray-100 dark:bg-gray-800 rounded-md">
            <button
              v-for="opt in row.options"
              :key="opt.value"
              type="button"
              role="radio"
              :aria-checked="choice[row.key] === opt.value"
              :data-testid="`agent-clone-${row.key}-${opt.value}`"
              class="px-2 py-1 text-[11px] rounded whitespace-nowrap transition-colors"
              :class="choice[row.key] === opt.value ? 'bg-white dark:bg-gray-900 text-gray-900 dark:text-white shadow-sm font-medium' : 'text-gray-500 hover:text-gray-700 dark:hover:text-gray-300'"
              @click="choice[row.key] = opt.value"
            >{{ $t(`agentClone.choices.${opt.label}`) }}</button>
          </div>
        </div>
      </div>

      <p class="mt-3 text-[11px] text-gray-500 dark:text-gray-400">{{ $t('agentClone.footnote') }}</p>

      <div v-if="blocked.length" class="mt-3 rounded-md bg-red-50 dark:bg-red-950/30 px-3 py-2 text-[11px] text-red-700 dark:text-red-300" data-testid="agent-clone-blocked">
        <p>{{ blockedMessage }}</p>
        <ul class="mt-1 list-disc ps-4">
          <li v-for="b in blocked" :key="b" dir="auto">{{ b }}</li>
        </ul>
      </div>

      <div class="flex justify-end gap-2 mt-4">
        <button type="button" class="px-3 py-1.5 text-xs border border-gray-300 dark:border-gray-700 text-gray-700 dark:text-gray-300 rounded-lg hover:bg-gray-50 dark:hover:bg-gray-800/50" @click="emit('update:modelValue', false)">{{ $t('agentsPage.cancel') }}</button>
        <button
          type="submit"
          data-testid="agent-clone-submit"
          :disabled="busy || !name.trim()"
          class="px-3 py-1.5 text-xs rounded-lg text-white bg-blue-600 hover:bg-blue-700 disabled:opacity-50 inline-flex items-center gap-1.5"
        ><Spinner v-if="busy" class="w-3 h-3" />{{ busy ? $t('agentClone.cloning') : $t('agentClone.submit') }}</button>
      </div>
    </form>
  </UModal>
</template>

<script setup lang="ts">
import { nextTick, reactive, ref, watch } from 'vue'
import Spinner from '~/components/Spinner.vue'
import LibraryIcon from '~/components/icons/LibraryIcon.vue'
import { useMyFetch } from '~/composables/useMyFetch'

type Part = 'instructions' | 'queries' | 'evals' | 'access'

const props = defineProps<{ modelValue: boolean; agent: { id: string; name: string; description?: string | null } | null }>()
const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  (e: 'finished', id: string): void
}>()
const { t } = useI18n()
const toast = useToast()

// Icons match the agent tree's rows for the same things (queries: LibraryIcon).
const ROWS: { key: Part; icon?: string; options: { value: string; label: string }[] }[] = [
  { key: 'instructions', icon: 'i-heroicons-document-text', options: [
    { value: 'copy', label: 'copy' }, { value: 'link', label: 'link' }, { value: 'none', label: 'none' },
  ] },
  // No "Share": a query on two agents is visible only to people who can use both.
  { key: 'queries', options: [
    { value: 'copy', label: 'copy' }, { value: 'none', label: 'none' },
  ] },
  // No "Share": one eval on two agents runs against both together.
  { key: 'evals', icon: 'i-heroicons-check-circle', options: [
    { value: 'copy', label: 'copy' }, { value: 'none', label: 'none' },
  ] },
  { key: 'access', icon: 'i-heroicons-user-group', options: [
    { value: 'same', label: 'sameAccess' }, { value: 'only_me', label: 'onlyMe' },
  ] },
]
const ALWAYS = ['settings', 'tables', 'tools', 'prompts', 'files']
const DEFAULTS: Record<Part, string> = { instructions: 'copy', queries: 'copy', evals: 'copy', access: 'only_me' }

const name = ref('')
const description = ref('')
const choice = reactive<Record<Part, string>>({ ...DEFAULTS })
const busy = ref(false)
const nameError = ref('')
const blocked = ref<string[]>([])
const blockedMessage = ref('')
const nameInput = ref<HTMLInputElement | null>(null)

watch(() => props.modelValue, async (open) => {
  if (!open) return
  name.value = t('agentClone.defaultName', { name: props.agent?.name || '' })
  description.value = props.agent?.description || ''
  Object.assign(choice, DEFAULTS)
  nameError.value = ''
  blocked.value = []
  busy.value = false
  await nextTick()
  nameInput.value?.select()
})

async function submit() {
  if (!props.agent || !name.value.trim()) return
  busy.value = true
  nameError.value = ''
  blocked.value = []
  try {
    const { data, error } = await useMyFetch<any>(`/api/data_sources/${props.agent.id}/clone`, {
      method: 'POST',
      // Empty = no description (NULL), not an empty string.
      body: { name: name.value.trim(), description: description.value.trim() || null, ...choice },
    })
    if (error.value) {
      const status = (error.value as any)?.statusCode ?? (error.value as any)?.status
      const detail = (error.value as any)?.data?.detail
      if (status === 409 && detail?.code === 'instructions_changed') throw new Error(t('agentClone.instructionsChanged'))
      if (detail && typeof detail === 'object' && Array.isArray(detail.instructions)) {
        blocked.value = detail.instructions
        blockedMessage.value = t(detail.code === 'instructions_pending' ? 'agentClone.linkPending' : 'agentClone.linkBlocked')
        return
      }
      if (status === 409) { nameError.value = t('agentClone.nameTaken'); return }
      throw new Error(typeof detail === 'string' ? detail : t('agentClone.failed'))
    }
    // The cloner now manages the clone: refresh per-agent permissions, or it
    // opens read-only until the page reloads.
    try { await useAuth().getSession() } catch {}
    // What a clone can leave behind: its folder, when the cloner doesn't
    // manage it (the clone then sits at the top level), instruction changes
    // waiting for approval that couldn't come along, and saved queries that
    // also use agents where the cloner can't create queries. Copied queries
    // whose code may still look for the original agent. And evals that also
    // test agents whose evals they can't manage (they can't see those: counted,
    // not named). Copied evals that wait as drafts, or may still look for the
    // original agent, are named.
    const notes: string[] = []
    const summary = data.value?.summary
    if (summary?.folder?.skipped?.length) notes.push(t('agentClone.notInFolder', { name: props.agent.name }))
    const skipped: { reason: string }[] = summary?.instructions?.skipped || []
    for (const [reason, key] of [['pending_hidden', 'pendingHidden'], ['pending_not_shared', 'pendingNotShared']]) {
      const count = skipped.filter(s => s.reason === reason).length
      if (count) notes.push(t(`agentClone.${key}`, { count }))
    }
    const listed = (items: { name?: string | null }[]) =>
      items.slice(0, 5).map(i => i.name).join(', ') + (items.length > 5 ? ` +${items.length - 5}` : '')
    const queries = summary?.queries
    if (queries?.skipped?.length) notes.push(t('agentClone.queriesSkipped', { names: listed(queries.skipped) }))
    if (queries?.to_check?.length) notes.push(t('agentClone.queriesToCheck', { agent: props.agent.name, names: listed(queries.to_check) }))
    const evalsSkipped = summary?.evals?.skipped?.length
    if (evalsSkipped) notes.push(t('agentClone.evalsSkipped', { count: evalsSkipped }))
    const evalsToCheck: { reason: string; name?: string | null }[] = summary?.evals?.to_check || []
    for (const [reason, key] of [['also_tests_other_agents', 'evalsDrafted'], ['names_source_agent', 'evalsToCheck']]) {
      const items = evalsToCheck.filter(e => e.reason === reason)
      if (items.length) notes.push(t(`agentClone.${key}`, { agent: props.agent.name, names: listed(items) }))
    }
    toast.add({
      title: t('agentClone.done', { name: data.value?.data_source?.name }),
      description: notes.join(' ') || undefined,
      color: 'green',
    })
    emit('update:modelValue', false)
    emit('finished', data.value.data_source.id)
  } catch (e: any) {
    toast.add({ title: t('agentClone.failed'), description: e?.message, color: 'red' })
  } finally {
    busy.value = false
  }
}
</script>
