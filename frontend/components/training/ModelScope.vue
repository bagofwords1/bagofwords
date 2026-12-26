<template>
  <section class="space-y-3 rounded-xl border border-line bg-surface p-4 text-sm">
    <header class="flex flex-wrap items-center gap-2">
      <span class="font-medium text-ink">{{ t('agentsPage.title') }}</span>
      <span v-if="ready" class="text-xs text-ink-muted">{{ t(run.general ? 'modelTraining.tuned' : 'modelTraining.scoped') }}</span>
      <div class="ms-auto flex gap-2" v-if="run.can_manage && run.recipe.provider === 'tinker'">
        <UButton v-if="['trained','retired'].includes(run.status)" color="blue" size="xs" @click="choose('deploy')">{{ t('modelTraining.deploy') }}</UButton>
        <template v-if="ready">
          <UButton v-if="useCan('manage_llm')" color="gray" size="xs" @click="choose('promotion')">{{ t(run.general ? 'modelTraining.limit' : 'modelTraining.promote') }}</UButton>
          <UButton color="gray" variant="ghost" size="xs" @click="choose('undeploy')">{{ t('modelTraining.retire') }}</UButton>
        </template>
      </div>
    </header>
    <div class="flex flex-wrap gap-2">
      <button v-for="item in targets" :key="item.id" type="button" :disabled="!ready || !run.can_manage || item.can_manage === false"
        :class="[item.active ? 'border-emerald-500/40 text-emerald-700 dark:text-emerald-300' : 'border-line text-ink-2', ready && run.can_manage && item.can_manage !== false && 'hover:bg-surface-muted']"
        class="flex max-w-full items-center gap-1.5 rounded-md border px-2 py-1.5 text-xs"
        @click="choose(item.active ? 'remove' : 'assign', item)">
        <UIcon class="size-4 shrink-0" :name="item.folder ? 'i-heroicons-folder' : 'i-heroicons-cube'" />
        <bdi class="truncate">{{ item.name }}</bdi>
        <span v-if="run.metrics?.source_counts?.[item.id] != null" class="tabular-nums" :class="run.metrics.source_counts[item.id] ? 'text-ink-muted' : 'text-amber-600'">· {{ run.metrics.source_counts[item.id] }} {{ t('connectionIndexing.runsTitle') }}</span>
        <UIcon v-if="item.active" name="i-heroicons-check-circle-solid" class="size-4 shrink-0" />
        <UIcon v-else-if="ready && run.can_manage && item.can_manage !== false" name="i-heroicons-plus" class="size-3 shrink-0" />
      </button>
    </div>
    <p v-if="run.trained_at" class="text-xs text-ink-muted">{{ t('modelTraining.lastTrain') }} · {{ trainingTime(run.trained_at) }}</p>
    <UModal v-model="open" :prevent-close="busy">
      <div class="space-y-4 p-6">
        <h3 class="text-base font-semibold text-ink">{{ title }}</h3>
        <p class="break-words text-sm text-ink-2"><bdi>{{ run.name }}</bdi> <template v-if="target"> · <bdi>{{ target.name }}</bdi></template></p>
        <p v-if="action === 'promotion' && !run.general" class="text-sm text-ink-muted">{{ t('modelTraining.promotionNote') }}</p>
        <p v-if="action === 'assign'" class="text-sm text-ink-muted">{{ t('modelTraining.replaceNote') }}</p>
        <p v-if="error" role="alert" class="text-sm text-red-600">{{ error }}</p>
        <div class="flex justify-end gap-2">
          <UButton color="gray" :disabled="busy" @click="open = false">{{ t('common.cancel') }}</UButton>
          <UButton :color="['remove','undeploy'].includes(action) ? 'red' : 'blue'" :loading="busy" @click="apply">{{ title }}</UButton>
        </div>
      </div>
    </UModal>
  </section>
</template>

<script setup lang="ts">
import { useTrainingTime } from '~/composables/useTrainingTime'
const trainingTime = useTrainingTime()
const { t } = useI18n()
const props = defineProps<{run: any}>()
const emit = defineEmits(['changed'])
type Target = {id:string, name:string, folder:boolean, active:boolean, can_manage?:boolean}
const targets = computed<Target[]>(() => [
  ...(props.run.folders || []).map((f: Target) => ({...f,folder:true})),
  ...props.run.agent_ids.map((id:string,i:number) => ({
    id, name:props.run.agent_names[i], folder:false, active:props.run.active_agents?.includes(id),
  })),
])
const ready = computed(() => props.run.status === 'ready' && props.run.recipe.provider === 'tinker')
const open = ref(false)
const busy = ref(false)
const error = ref('')
const target = ref<Target>()
const action = ref('')
const title = computed(() => {
  const key = action.value === 'promotion' ? (props.run.general ? 'limit' : 'promote') : action.value === 'undeploy' ? 'retire' : action.value
  return key ? t('modelTraining.' + key) : ''
})
function choose(kind:string, item?:Target) {
  target.value = item
  error.value = ''
  action.value = kind
  open.value = true
}
async function apply() {
  const id = props.run.id
  const item = target.value
  const remove = action.value === 'remove'
  const path = remove ? (item?.folder ? 'folder-assignments/' : 'assignments/') + item?.id + '/' + id
    : 'runs/' + id + '/' + (item ? 'assignments' : action.value)
  const body = item && !remove ? { [item.folder ? 'folder_ids' : 'agent_ids']: [item.id] }
    : action.value === 'promotion' ? {general: !props.run.general} : undefined
  busy.value = true
  try {
    const res = await useMyFetch('/model-training/' + path, {method:remove ? 'DELETE' : 'POST',body})
    if (res.error.value) throw res.error.value
    open.value = false
    emit('changed')
  } catch (e:any) {
    error.value = e?.data?.detail || t('modelTraining.refreshError')
  } finally {
    busy.value = false
  }
}
</script>
