<template>
  <UModal v-model="open" :ui="{ width: 'sm:max-w-md' }" @close="answer(false)">
    <div class="p-5 flex flex-col gap-3" data-testid="entity-dashboards-warning">
      <div class="text-sm font-medium text-gray-900 dark:text-white">{{ heading }}</div>
      <p v-if="body" class="text-xs text-gray-500 dark:text-gray-400">{{ body }}</p>
      <template v-if="info.total">
        <p class="text-xs text-amber-700 dark:text-amber-300">
          {{ $t('entityDashboards.usedBy', { n: info.total }) }}
        </p>
        <ul v-if="info.dashboards.length" class="flex flex-col gap-1 text-xs">
          <li v-for="d in info.dashboards" :key="d.id" class="flex flex-col">
            <a :href="d.link" target="_blank" class="font-medium text-gray-800 dark:text-gray-200 hover:underline" dir="auto">{{ d.title }}</a>
            <span v-if="d.queries.length" class="text-2xs text-gray-500 dark:text-gray-400" dir="auto">{{ d.queries.join(', ') }}</span>
          </li>
        </ul>
        <p v-if="info.hidden" class="text-2xs text-ink-muted">{{ $t('entityDashboards.hidden', { n: info.hidden }) }}</p>
        <p class="text-2xs text-gray-500 dark:text-gray-400">{{ $t('entityDashboards.ownersTold') }}</p>
      </template>
      <div class="flex justify-end gap-2 mt-2">
        <button class="h-8 px-3 rounded-lg border border-gray-200 dark:border-gray-800 text-gray-700 dark:text-gray-300 text-xs font-medium hover:bg-gray-50 dark:hover:bg-gray-800/50"
          data-testid="entity-dashboards-cancel" @click="answer(false)">
          {{ $t('entityDashboards.cancel') }}
        </button>
        <button :class="['h-8 px-3 rounded-lg text-white text-xs font-medium', action === 'delete' ? 'bg-red-600 hover:bg-red-700' : 'bg-blue-600 hover:bg-blue-700']"
          data-testid="entity-dashboards-continue" @click="answer(true)">
          {{ $t(`entityDashboards.confirm.${action}`) }}
        </button>
      </div>
    </div>
  </UModal>
</template>

<script setup lang="ts">
// Before a saved query is edited, unpublished, sent for approval or deleted:
// "used by N published dashboards" (names only of those the reader may open,
// a count for the rest). A warning, never a block: the change goes ahead on
// Continue. With nothing reading it, ask() answers at once without showing
// anything, except for a delete, which always confirms.
type Action = 'edit' | 'unpublish' | 'suggest' | 'delete'
interface Info { dashboards: { id: string; title: string; link: string; queries: string[] }[]; hidden: number; total: number }

const { t } = useI18n()
const open = ref(false)
const action = ref<Action>('edit')
const info = ref<Info>({ dashboards: [], hidden: 0, total: 0 })
let resolver: ((ok: boolean) => void) | null = null

const heading = computed(() => t(`entityDashboards.heading.${action.value}`))
const body = computed(() => (action.value === 'delete' ? t('queries.detail.deleteConfirm') : ''))

function answer(ok: boolean) {
  open.value = false
  const r = resolver
  resolver = null
  r?.(ok)
}

async function ask(entityId: string, kind: Action): Promise<boolean> {
  action.value = kind
  info.value = { dashboards: [], hidden: 0, total: 0 }
  try {
    const { data } = await useMyFetch<Info>(`/api/entities/${encodeURIComponent(entityId)}/dashboards`)
    if (data.value) info.value = data.value
  } catch { /* no list: the change still goes ahead */ }
  if (!info.value.total && kind !== 'delete') return true
  open.value = true
  return new Promise(resolve => { resolver = resolve })
}

defineExpose({ ask })
</script>
