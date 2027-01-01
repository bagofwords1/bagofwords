<template>
  <!-- bar: one 40px row fixed at the top of every page (layouts/default.vue),
       showing the first task and "+N more". card: the rows on the home page
       (phones, where the fixed top bars are hidden). Both stay until the
       person answers: Turn on for me, or Not now. -->
  <div
    v-if="shown.length"
    :class="variant === 'bar'
      ? 'h-10 px-4 flex items-center justify-center border-b border-blue-100 bg-blue-50 dark:border-blue-900/60 dark:bg-blue-950'
      : 'w-full max-w-chat mx-auto text-start space-y-1.5'"
    data-testid="shared-task-invites"
    :data-variant="variant"
  >
    <div
      v-for="inv in shown"
      :key="inv.task.id"
      :class="variant === 'bar'
        ? 'flex items-center gap-2 min-w-0 max-w-4xl w-full text-xs text-gray-600 dark:text-gray-300'
        : 'flex items-center gap-2 rounded-lg border border-blue-100 bg-blue-50/60 dark:border-blue-900/60 dark:bg-blue-950/30 px-3 py-2 text-xs text-gray-600 dark:text-gray-300'"
      :data-testid="`shared-task-invite-${inv.task.id}`"
    >
      <UIcon v-if="variant !== 'bar'" name="i-heroicons-user-group" class="w-4 h-4 shrink-0 text-blue-500" />
      <!-- Names sit in <bdi> so an English task title reads right inside
           a Hebrew/Arabic sentence (and the other way round). -->
      <span class="min-w-0 flex-1 truncate" :class="variant === 'bar' ? 'text-center' : ''">
        <UIcon v-if="variant === 'bar'" name="i-heroicons-user-group" class="w-4 h-4 me-1.5 align-[-3px] text-blue-500" />
        <template v-if="inv.done">
          <UIcon name="i-heroicons-check" class="w-3 h-3 align-[-2px] text-green-600" />
          <i18n-t keypath="sharedTasks.invite.turnedOn" tag="span">
            <template #task><bdi class="font-medium text-gray-800 dark:text-gray-200">{{ inv.task.title }}</bdi></template>
          </i18n-t>
        </template>
        <template v-else>
          <i18n-t :keypath="inv.kind === 'watch' ? 'watches.inviteLine' : 'sharedTasks.invite.line'" tag="span">
            <template #actor><bdi>{{ inv.task.shared_by || $t('sharedTasks.invite.anAdmin') }}</bdi></template>
            <template #[slotOf(inv)]><bdi class="font-medium text-gray-800 dark:text-gray-200">{{ inv.task.title }}</bdi></template>
          </i18n-t>
          <span class="text-ink-subtle"> &middot; {{ inv.kind === 'watch' ? watchSchedule(inv.task) : getCronLabel(inv.task.cron_schedule, null) }}</span>
          <NuxtLink
            v-if="variant === 'bar' && moreCount > 0"
            :to="invites.some((i) => !i.done && i !== shown[0] && i.kind === 'task') ? '/automations?tab=scheduled&filter=shared' : '/automations?tab=watches'"
            class="ms-2 text-blue-600 hover:underline dark:text-blue-400"
            data-testid="shared-task-invites-more"
          >{{ $t('sharedTasks.invite.more', { n: moreCount }) }}</NuxtLink>
        </template>
      </span>
      <template v-if="!inv.done">
        <button
          type="button"
          class="shrink-0 px-1.5 py-0.5 rounded text-2xs text-gray-500 hover:text-gray-700 dark:text-gray-400 dark:hover:text-gray-200"
          :disabled="busyId === inv.task.id"
          :data-testid="`shared-task-invite-later-${inv.task.id}`"
          @click="notNow(inv)"
        >{{ $t('sharedTasks.invite.notNow') }}</button>
        <button
          type="button"
          class="shrink-0 px-2 py-0.5 rounded-md text-2xs font-medium text-white bg-blue-600 hover:bg-blue-700 disabled:opacity-50"
          :disabled="busyId === inv.task.id"
          :data-testid="`shared-task-invite-on-${inv.task.id}`"
          @click="turnOn(inv)"
        >{{ $t('sharedTasks.turnOn') }}</button>
      </template>
    </div>
  </div>
</template>

<script setup lang="ts">
const props = withDefaults(defineProps<{ variant?: 'bar' | 'card' }>(), { variant: 'card' })

const { getCronLabel } = useCronLabel()
const watchSchedule = useWatchSchedule()
const slotOf = (inv: { kind: string }) => (inv.kind === 'watch' ? 'title' : 'task')
const { invites, busyId, load, turnOn, notNow } = useSharedTaskInvites()

// The bar has room for one task; the rest are a link to the filtered list.
const shown = computed(() => props.variant === 'bar' ? invites.value.slice(0, 1) : invites.value.slice(0, 3))
const moreCount = computed(() => Math.max(0, invites.value.filter((inv) => !inv.done).length - 1))

onMounted(() => { if (!invites.value.length) load() })
</script>
