<template>
  <!-- Who else may turn an automation on for themselves: only me, these
       people and groups, or the whole organization. Shared by the scheduled
       task editor and the trigger editor, so both read and behave the same. -->
  <div>
    <div class="flex gap-0.5 p-0.5 bg-gray-100 dark:bg-gray-800 rounded w-fit">
      <button
        v-for="opt in modes"
        :key="opt.value"
        type="button"
        class="inline-flex items-center gap-1 px-2 py-0.5 text-2xs rounded transition-colors"
        :class="mode === opt.value ? 'bg-white dark:bg-gray-900 text-gray-900 dark:text-white shadow-sm font-medium' : 'text-ink-muted hover:text-ink-2'"
        :data-testid="`${testidPrefix}-mode-${opt.value}`"
        @click="mode = opt.value"
      >
        <Icon :name="opt.icon" class="w-3 h-3" />
        {{ opt.label }}
      </button>
    </div>
    <div v-if="mode === 'shared'" class="mt-2 space-y-2">
      <USelectMenu v-model="userIds" :options="memberOptions" multiple searchable
                   value-attribute="id" option-attribute="label" size="sm"
                   :placeholder="$t('sharedTasks.peoplePlaceholder')" :data-testid="`${testidPrefix}-people`">
        <template #label>
          <span class="truncate text-xs">{{ userIds.length ? labelsFor(userIds, memberOptions) : $t('sharedTasks.peoplePlaceholder') }}</span>
        </template>
      </USelectMenu>
      <USelectMenu v-if="groupOptions.length" v-model="groupIds" :options="groupOptions" multiple searchable
                   value-attribute="id" option-attribute="label" size="sm"
                   :placeholder="$t('sharedTasks.groupsPlaceholder')">
        <template #label>
          <span class="truncate text-xs">{{ groupIds.length ? labelsFor(groupIds, groupOptions) : $t('sharedTasks.groupsPlaceholder') }}</span>
        </template>
      </USelectMenu>
    </div>
  </div>
</template>

<script setup lang="ts">
type Option = { id: string; label: string }
export type AudienceMode = 'private' | 'shared' | 'internal'

withDefaults(defineProps<{
  memberOptions: Option[]
  groupOptions: Option[]
  testidPrefix?: string
}>(), { testidPrefix: 'share' })

const mode = defineModel<AudienceMode>('mode', { required: true })
const userIds = defineModel<string[]>('userIds', { default: () => [] })
const groupIds = defineModel<string[]>('groupIds', { default: () => [] })

const { t } = useI18n()
const modes = computed(() => [
  { value: 'private' as const, label: t('sharedTasks.audiencePrivate'), icon: 'heroicons:lock-closed' },
  { value: 'shared' as const, label: t('sharedTasks.audienceShared'), icon: 'heroicons:user-group' },
  { value: 'internal' as const, label: t('share.visibilityInternal'), icon: 'heroicons:building-office' },
])

function labelsFor(ids: string[], options: Option[]) {
  return ids.map((id) => options.find((o) => o.id === id)?.label || id).join(', ')
}
</script>
