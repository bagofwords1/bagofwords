<template>
  <div>
      <!-- Full-page empty state (no tasks, no active search) -->
      <div v-if="!isLoading && visibleTasks.length === 0 && published.length === 0 && sharedWithMe.length === 0 && !searchTerm && statusFilter === 'all' && sourceFilter === 'all'" class="flex flex-col items-center justify-center text-center py-20 px-4">
        <img src="/assets/empty-states/empty-pond.png" alt="" class="w-full max-w-sm opacity-90 select-none pointer-events-none" />
        <h3 class="mt-2 text-sm font-medium text-gray-900 dark:text-white">{{ $t('scheduled.empty') }}</h3>
        <p class="mt-1 max-w-xs text-xs leading-relaxed text-gray-500 dark:text-gray-400">{{ $t('scheduled.emptyDescription') }}</p>
        <button
          @click="openNewTask"
          :disabled="creatingTask"
          class="mt-5 inline-flex items-center gap-1.5 h-8 px-3 rounded-md bg-blue-600 text-white text-xs font-medium hover:bg-blue-700 transition-colors disabled:opacity-50"
        >
          <Spinner v-if="creatingTask" class="w-3 h-3 animate-spin" />
          <UIcon v-else name="heroicons-plus" class="w-3.5 h-3.5" />
          {{ creatingTask ? $t('scheduled.creating') : $t('scheduled.newTask') }}
        </button>
      </div>

      <template v-else>
      <div class="mb-5">
        <div class="flex items-center justify-between">
          <div class="text-xs text-gray-500 dark:text-gray-400">{{ $t('automations.scheduledDescription') }}</div>
          <button
            @click="openNewTask"
            :disabled="creatingTask"
            class="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium text-white bg-blue-600 hover:bg-blue-700 rounded-md transition-colors disabled:opacity-50"
          >
            <Spinner v-if="creatingTask" class="w-3 h-3 animate-spin" />
            <UIcon v-else name="heroicons-plus" class="w-3.5 h-3.5" />
            {{ creatingTask ? $t('scheduled.creating') : $t('scheduled.newTask') }}
          </button>
        </div>

        <div class="mt-3 flex items-center gap-2">
          <input v-model="searchTerm" type="text" :placeholder="$t('scheduled.searchPlaceholder')" class="w-full text-sm border rounded px-3 py-2 dark:bg-gray-800 dark:border-gray-700 dark:text-gray-100 dark:placeholder-gray-500" />
        </div>

        <!-- Source chips (with counts) and status chips, styled like the dashboards list -->
        <div class="mt-3 flex flex-wrap items-center gap-1" data-testid="scheduled-source-filter">
          <button
            v-for="f in sourceFilters"
            :key="f.value"
            type="button"
            class="inline-flex items-center px-2.5 py-1 text-xs rounded-full border transition-colors"
            :class="sourceFilter === f.value ? CHIP_ON : CHIP_OFF"
            :aria-pressed="sourceFilter === f.value ? 'true' : 'false'"
            :data-testid="`scheduled-source-${f.value}`"
            @click="setSource(f.value)"
          >
            {{ f.label }}
            <span class="ms-1.5 text-2xs text-ink-muted nums">{{ sourceCounts[f.value] }}</span>
          </button>
          <div class="ms-auto flex items-center gap-1">
            <button
              v-for="f in statusFilters"
              :key="f.value"
              type="button"
              class="px-2.5 py-1 text-xs rounded-full border transition-colors"
              :class="statusFilter === f.value ? CHIP_ON : CHIP_OFF"
              :aria-pressed="statusFilter === f.value ? 'true' : 'false'"
              :data-testid="`scheduled-status-${f.value}`"
              @click="statusFilter = f.value"
            >
              {{ f.label }}
            </button>
          </div>
        </div>
      </div>

      <!-- Loading -->
      <div v-if="isLoading" class="text-xs text-gray-500 dark:text-gray-400 inline-flex items-center">
        <Spinner class="me-1" /> {{ $t('scheduled.loading') }}
      </div>

      <!-- No matches for the current search (page chrome stays visible) -->
      <div v-else-if="visibleTasks.length === 0 && published.length === 0 && sharedWithMe.length === 0" class="py-12 text-center text-xs text-gray-500 dark:text-gray-400">
        {{ $t('scheduled.empty') }}
      </div>

      <!-- Task cards -->
      <div v-else class="space-y-3">
        <!-- Shared with me: off until I turn it on; then it runs as me -->
        <div
          v-for="task in sharedWithMe"
          :key="`with-me-${task.id}`"
          class="group border border-gray-100 dark:border-gray-800 bg-white dark:bg-gray-900 rounded-lg p-4"
          :data-testid="`shared-task-${task.id}`"
        >
          <div class="flex items-start justify-between gap-3">
            <div class="min-w-0 flex-1">
              <div class="text-sm font-medium text-gray-900 dark:text-white mb-1 line-clamp-2" :class="{ 'opacity-50': !task.enrollment?.is_active }">
                {{ task.title }}
              </div>
              <div class="flex flex-wrap items-center gap-2">
                <span class="text-2xs text-ink-muted">{{ getCronLabel(effectiveCron(task), null) }}</span>
                <span class="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-violet-50 dark:bg-violet-950/40 text-2xs text-violet-700 dark:text-violet-300"
                      :data-testid="`shared-task-by-${task.id}`">
                  <UIcon name="heroicons-user-group" class="w-3 h-3" />
                  {{ task.shared_by ? $t('sharedTasks.sharedBy', { name: task.shared_by }) : $t('sharedTasks.sharedByAdmin') }}
                </span>
                <span v-if="task.enrollment?.last_run_at" class="text-2xs text-ink-muted">
                  &middot; {{ $t('scheduled.lastRun', { time: formatRelativeTime(task.enrollment.last_run_at) }) }}
                </span>
                <!-- The admin changed what runs for me since I last looked -->
                <UTooltip v-if="task.enrollment?.updated" :text="$t('sharedTasks.markSeen')">
                  <button
                    type="button"
                    class="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-amber-50 dark:bg-amber-950/40 text-2xs text-amber-800 dark:text-amber-200 hover:bg-amber-100 dark:hover:bg-amber-900/50"
                    :disabled="togglingId === task.id"
                    :data-testid="`shared-task-updated-${task.id}`"
                    @click="markSeen(task)"
                  >
                    <UIcon name="heroicons-sparkles" class="w-3 h-3" />
                    {{ $t('sharedTasks.updatedBadge', { time: formatRelativeTime(task.revised_at) }) }}<template v-if="revisedLabel(task)"> &middot; {{ revisedLabel(task) }}</template>
                  </button>
                </UTooltip>
              </div>
              <div class="text-2xs text-ink-muted line-clamp-2 mt-1">{{ task.prompt?.content }}</div>
              <!-- My own time, once it runs for me -->
              <div v-if="task.enrollment?.is_active" class="mt-2 flex flex-wrap items-center gap-3">
                <label class="inline-flex items-center gap-1.5 text-2xs text-gray-600 dark:text-gray-300">
                  {{ $t('sharedTasks.runAt') }}
                  <input
                    type="time"
                    :value="task.enrollment.personal_time || task.default_time"
                    :disabled="togglingId === task.id"
                    class="text-2xs border rounded px-1.5 py-0.5 dark:bg-gray-800 dark:border-gray-700 dark:text-gray-100"
                    :data-testid="`shared-task-time-${task.id}`"
                    @change="setSharedTime(task, ($event.target as HTMLInputElement).value)"
                  />
                </label>
                <button
                  v-if="task.enrollment.personal_time"
                  class="text-2xs text-ink-muted hover:text-gray-700 dark:hover:text-gray-200 underline"
                  @click="setSharedTime(task, null)"
                >
                  {{ $t('sharedTasks.resetTime', { time: task.default_time }) }}
                </button>
                <NuxtLink :to="`/reports/${task.enrollment.report_id}`" class="text-2xs text-blue-500 hover:text-blue-600 inline-flex items-center gap-1">
                  <UIcon name="heroicons-chat-bubble-left-right" class="w-3 h-3" />
                  {{ $t('sharedTasks.openRuns') }}
                </NuxtLink>
              </div>
            </div>
            <div class="shrink-0 flex items-center gap-2">
              <UTooltip :text="$t('sharedTasks.duplicate')">
                <UButton
                  color="gray"
                  variant="ghost"
                  size="2xs"
                  icon="i-heroicons-document-duplicate"
                  :aria-label="$t('sharedTasks.duplicate')"
                  :data-testid="`shared-task-duplicate-${task.id}`"
                  @click="askDuplicate(task)"
                />
              </UTooltip>
              <UTooltip :text="task.enrollment?.is_active ? $t('sharedTasks.turnOff') : $t('sharedTasks.turnOn')">
                <button
                  @click="toggleShared(task)"
                  :disabled="togglingId === task.id"
                  class="relative inline-flex h-4 w-7 items-center rounded-full transition-colors disabled:opacity-50"
                  :class="task.enrollment?.is_active ? 'bg-blue-500' : 'bg-gray-300 dark:bg-gray-700'"
                  :aria-pressed="!!task.enrollment?.is_active"
                  :aria-label="task.enrollment?.is_active ? $t('sharedTasks.turnOff') : $t('sharedTasks.turnOn')"
                  :data-testid="`shared-task-toggle-${task.id}`"
                >
                  <span class="inline-block h-3 w-3 rounded-full bg-surface transition-transform"
                        :class="task.enrollment?.is_active ? 'translate-x-3.5 rtl:-translate-x-3.5' : 'translate-x-0.5 rtl:-translate-x-0.5'" />
                </button>
              </UTooltip>
            </div>
          </div>
        </div>

        <!-- Tasks I published for others: mine, like a dashboard I shared -->
        <div
          v-for="task in published"
          :key="`shared-${task.id}`"
          class="border border-gray-100 dark:border-gray-800 bg-white dark:bg-gray-900 rounded-lg p-4 hover:shadow-md hover:border-gray-200 dark:hover:border-gray-700 transition-all cursor-pointer"
          :data-testid="`published-task-${task.id}`"
          @click="openPublished(task)"
        >
          <div class="group flex items-start justify-between gap-3">
            <div class="min-w-0 flex-1">
              <div class="text-sm font-medium text-gray-900 dark:text-white mb-1 line-clamp-2">{{ task.title }}</div>
              <div class="flex flex-wrap items-center gap-2">
                <span class="text-2xs text-ink-muted">{{ getCronLabel(task.cron_schedule, null) }}</span>
                <span class="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-blue-50 dark:bg-blue-950/40 text-2xs text-blue-600 dark:text-blue-300">
                  <UIcon name="heroicons-user-group" class="w-3 h-3" />
                  {{ $t('sharedTasks.badge') }} · {{ $t('sharedTasks.enrolledCount', { n: task.enrolled_count || 0 }) }}
                </span>
                <span class="text-2xs text-ink-muted">
                  {{ task.visibility === 'internal' ? $t('share.visibilityInternal') : $t('share.visibilityShared') }}
                </span>
              </div>
              <div class="text-2xs text-ink-muted line-clamp-2 mt-1">{{ task.prompt?.content }}</div>
            </div>
            <div class="shrink-0 flex items-center gap-2">
              <UTooltip :text="task.enrollment?.is_active ? $t('sharedTasks.turnOff') : $t('sharedTasks.turnOn')">
                <button
                  @click.stop="togglePublished(task)"
                  :disabled="togglingId === task.id"
                  class="relative inline-flex h-4 w-7 items-center rounded-full transition-colors disabled:opacity-50"
                  :class="task.enrollment?.is_active ? 'bg-blue-500' : 'bg-gray-300 dark:bg-gray-700'"
                  :aria-pressed="!!task.enrollment?.is_active"
                  :aria-label="task.enrollment?.is_active ? $t('sharedTasks.turnOff') : $t('sharedTasks.turnOn')"
                  :data-testid="`published-task-toggle-${task.id}`"
                >
                  <span class="inline-block h-3 w-3 rounded-full bg-surface transition-transform"
                        :class="task.enrollment?.is_active ? 'translate-x-3.5 rtl:-translate-x-3.5' : 'translate-x-0.5 rtl:-translate-x-0.5'" />
                </button>
              </UTooltip>
              <UTooltip :text="$t('scheduled.delete')">
                <button
                  @click.stop="deletePublished(task)"
                  class="p-1 rounded text-ink-subtle hover:text-red-600 hover:bg-red-50 dark:hover:bg-red-950/40 opacity-0 group-hover:opacity-100 focus:opacity-100 transition-all"
                >
                  <UIcon name="heroicons-trash" class="w-3.5 h-3.5" />
                </button>
              </UTooltip>
            </div>
          </div>
        </div>

        <div
          v-for="task in visibleTasks"
          :key="task.id"
          class="border border-gray-100 dark:border-gray-800 bg-white dark:bg-gray-900 rounded-lg p-4 hover:shadow-md hover:border-gray-200 dark:hover:border-gray-700 transition-all cursor-pointer"
          @click="openTask(task)"
        >
          <div class="group flex items-start justify-between gap-3">
            <div class="min-w-0 flex-1">
              <div class="text-sm font-medium text-gray-900 dark:text-white mb-1 line-clamp-2" :class="{ 'opacity-50': !task.is_active }">
                {{ task.title || task.prompt?.content || $t('scheduled.untitledTask') }}
              </div>
              <div class="flex items-center gap-2">
                <span class="text-2xs text-ink-muted">{{ getCronLabel(task.cron_schedule, task.run_once_at) }}</span>
                <!-- A schedule whose last run died reads as healthy here unless
                     the row says otherwise — the same blind spot the failure
                     alert closes for the inbox. -->
                <span
                    v-if="task.last_run_at"
                    class="inline-flex items-center gap-1 text-2xs"
                    :class="task.last_run_status === 'error' ? 'text-red-500' : 'text-ink-muted'"
                    :data-testid="`task-last-run-${task.id}`"
                >
                    <span class="text-ink-subtle">&middot;</span>
                    <UIcon v-if="task.last_run_status === 'error'" name="i-heroicons-exclamation-triangle" class="w-3 h-3 shrink-0" />
                    {{ task.last_run_status === 'error'
                        ? $t('scheduled.lastRunFailed', { time: formatRelativeTime(task.last_run_at) })
                        : $t('scheduled.lastRun', { time: formatRelativeTime(task.last_run_at) }) }}
                </span>
              </div>
              <div class="flex items-center gap-3 mt-2">
                <NuxtLink
                  :to="`/reports/${task.report_id}`"
                  class="text-2xs text-blue-500 hover:text-blue-600 flex items-center gap-1"
                  @click.stop
                >
                  <UIcon name="heroicons-chat-bubble-left-right" class="w-3 h-3" />
                  {{ task.report?.title || $t('scheduled.untitledReport') }}
                </NuxtLink>
                <span v-if="task.user_name" class="text-2xs text-ink-muted">{{ $t('scheduled.by', { name: task.user_name }) }}</span>
              </div>
            </div>
            <div class="shrink-0 flex items-center gap-2">
              <UTooltip :text="isSpentOnce(task) ? $t('scheduled.onceSpent') : (task.is_active ? $t('scheduled.pause') : $t('scheduled.resume'))">
                <button
                  @click.stop="toggleActive(task)"
                  :disabled="togglingId === task.id || isSpentOnce(task)"
                  class="relative inline-flex h-4 w-7 items-center rounded-full transition-colors disabled:opacity-50"
                  :class="task.is_active ? 'bg-blue-500' : 'bg-gray-300 dark:bg-gray-700'"
                  :aria-pressed="task.is_active"
                >
                  <span class="inline-block h-3 w-3 rounded-full bg-surface transition-transform" :class="task.is_active ? 'translate-x-3.5 rtl:-translate-x-3.5' : 'translate-x-0.5 rtl:-translate-x-0.5'" />
                </button>
              </UTooltip>
              <UTooltip :text="$t('scheduled.delete')">
                <button
                  @click.stop="deleteTask(task)"
                  :disabled="deletingId === task.id"
                  class="p-1 rounded text-ink-subtle hover:text-red-600 hover:bg-red-50 dark:hover:bg-red-950/40 opacity-0 group-hover:opacity-100 focus:opacity-100 transition-all disabled:opacity-50"
                >
                  <Spinner v-if="deletingId === task.id" class="w-3.5 h-3.5 animate-spin" />
                  <UIcon v-else name="heroicons-trash" class="w-3.5 h-3.5" />
                </button>
              </UTooltip>
            </div>
          </div>
        </div>
      </div>

      <!-- Results summary -->
      <div v-if="!isLoading && shownCount > 0" class="mt-6 text-center text-2xs text-gray-500 dark:text-gray-400">
        {{ $t(shownTotal === 1 ? 'scheduled.showingOne' : 'scheduled.showingMany', { shown: shownCount, total: shownTotal }) }}
      </div>

      <!-- Load more -->
      <div v-if="pagination.has_next && sourceFilter !== 'shared'" class="mt-4 text-center">
        <button
          @click="loadMore"
          :disabled="isLoadingMore"
          class="text-xs px-3 py-1.5 rounded border border-gray-200 dark:border-gray-800 hover:bg-gray-50 dark:hover:bg-gray-800/50 text-gray-600 dark:text-gray-400 disabled:opacity-50"
        >
          <template v-if="isLoadingMore"><Spinner class="w-3 h-3 inline me-1" /> {{ $t('scheduled.loading') }}</template>
          <template v-else>{{ $t('scheduled.loadMore') }}</template>
        </button>
      </div>
      </template>

    <!-- Scheduled Prompt Modal -->
    <!-- Duplicate a shared task as an ordinary task of my own -->
    <UModal v-model="duplicateOpen" :ui="{ width: 'sm:max-w-md' }">
      <div v-if="duplicating" class="p-5 space-y-3" data-testid="duplicate-dialog">
        <h3 class="text-sm font-medium text-ink">{{ $t('sharedTasks.duplicateTitle') }}</h3>
        <p class="text-xs text-ink-muted">{{ $t('sharedTasks.duplicateHelp') }}</p>
        <UInput v-model="duplicateName" size="sm" :aria-label="$t('sharedTasks.duplicateName')" data-testid="duplicate-name" />
        <UCheckbox
          v-if="duplicating.enrollment?.is_active"
          v-model="duplicateStopShared"
          :label="$t('sharedTasks.duplicateStopShared')"
          data-testid="duplicate-stop-shared"
        />
        <div class="flex justify-end gap-2 pt-1">
          <UButton color="gray" variant="ghost" size="xs" @click="duplicateOpen = false">{{ $t('common.cancel') }}</UButton>
          <UButton color="blue" size="xs" :loading="duplicateBusy" data-testid="duplicate-confirm" @click="confirmDuplicate">
            {{ $t('sharedTasks.duplicate') }}
          </UButton>
        </div>
      </div>
    </UModal>

    <ScheduledPromptModal
      v-if="modalReportId"
      v-model="showModal"
      :report-id="modalReportId"
      :scheduled-prompt="editingTask"
      :shared-task="editingSharedDef"
      @saved="onTaskSaved"
      @keep-report="onKeepReport"
    />
  </div>
</template>

<script setup lang="ts">
import Spinner from '~/components/Spinner.vue'
import ScheduledPromptModal from '~/components/ScheduledPromptModal.vue'

const toast = useToast()
const { t } = useI18n()
const { selectedAgentObjects } = useAgent()

const tasks = ref<any[]>([])
const isLoading = ref(true)
const isLoadingMore = ref(false)
const currentPage = ref(1)
const pagination = ref({ total: 0, page: 1, limit: 20, total_pages: 0, has_next: false, has_prev: false })
const searchTerm = ref('')

// Status filter tabs: All | Active | Paused
type StatusFilter = 'all' | 'active' | 'paused'
const statusFilter = ref<StatusFilter>('all')
const statusFilters = computed(() => [
  { value: 'all' as const, label: t('scheduled.filterAll') },
  { value: 'active' as const, label: t('scheduled.filterOn') },
  { value: 'paused' as const, label: t('scheduled.filterOff') },
])

// Source: my own tasks (incl. those I published) or tasks shared with me.
type SourceFilter = 'all' | 'mine' | 'shared'
const route = useRoute()
const sourceFilter = ref<SourceFilter>(route.query.filter === 'shared' ? 'shared' : 'all')
const sourceFilters = computed(() => [
  { value: 'all' as const, label: t('scheduled.filterAll') },
  { value: 'mine' as const, label: t('scheduled.sourceMine') },
  { value: 'shared' as const, label: t('scheduled.sourceShared') },
])

// Scheduled prompt modal (shared for create + edit)
const showModal = ref(false)
const modalReportId = ref<string | null>(null)
const editingTask = ref<any | null>(null)
const creatingTask = ref(false)
const deletingId = ref<string | null>(null)
const togglingId = ref<string | null>(null)

const { toDate } = useFormatDate()
// A one-time task that already ran (or whose time passed) cannot be resumed —
// the server refuses it; a new time is picked in the edit form instead.
const isSpentOnce = (task: any) =>
  !task.is_active && !!task.run_once_at && toDate(task.run_once_at).getTime() < Date.now()

// Pause/resume in place. Optimistic: flip locally, revert on failure. A task
// that no longer matches the current status tab drops out of the list.
const toggleActive = async (task: any) => {
  if (togglingId.value) return
  togglingId.value = task.id
  const next = !task.is_active
  task.is_active = next
  try {
    const response = await useMyFetch(`/reports/${task.report_id}/scheduled-prompts/${task.id}`, {
      method: 'PUT',
      body: JSON.stringify({ is_active: next }),
    })
    if ((response as any).error?.value) throw new Error('Update failed')
    if (statusFilter.value !== 'all' && (statusFilter.value === 'active') !== next) {
      tasks.value = tasks.value.filter((t: any) => t.id !== task.id)
      pagination.value.total = Math.max(0, (pagination.value.total || 1) - 1)
    }
  } catch (error) {
    console.error('Error toggling scheduled task:', error)
    task.is_active = !next
    toast.add({ title: t('common.error'), description: t('scheduled.updateFailed'), color: 'red' })
  } finally {
    togglingId.value = null
  }
}

const router = useRouter()

function setSource(value: SourceFilter) {
  sourceFilter.value = value
  const query: Record<string, any> = { ...route.query }
  if (value === 'shared') query.filter = 'shared'
  else delete query.filter
  router.replace({ query })
}
watch(() => route.query.filter, (f) => { sourceFilter.value = f === 'shared' ? 'shared' : sourceFilter.value === 'shared' ? 'all' : sourceFilter.value })

// ── Shared tasks I published (admins) ──
// They are mine, the way a dashboard I shared stays under "My dashboards":
// listed here with who turned them on, edited here. The switch says whether
// it also runs for me; my own copy is then hidden from the list below.
const permissions = usePermissions()
const isAdmin = computed(() => permissions.value.includes('full_admin_access'))
const publishedAll = ref<any[]>([])
// The shared task behind the copy open in the edit window (null: an ordinary task).
const editingSharedDef = ref<any | null>(null)

// Search and the On/Off filter apply to the shared rows here (they are not
// paged); the server applies them to my own tasks.
function matchesFilters(task: any) {
  const q = searchTerm.value.trim().toLowerCase()
  if (q && !String(task.title || '').toLowerCase().includes(q)) return false
  const on = !!task.enrollment?.is_active
  if (statusFilter.value === 'active') return on
  if (statusFilter.value === 'paused') return !on
  return true
}

// ── Shared with me: in the same list, off until I turn it on ──
const sharedWithMeAll = ref<any[]>([])
const sharedWithMe = computed(() => sourceFilter.value === 'mine' ? [] : sharedWithMeAll.value.filter(matchesFilters))

// A task turned on from the top bar or the home page: refresh what's shown.
const { turnedOnVersion } = useSharedTaskInvites()
watch(turnedOnVersion, () => { fetchSharedWithMe(); fetchTasks(1, searchTerm.value) })

async function fetchSharedWithMe() {
  try {
    const res = await useMyFetch('/shared-scheduled-tasks', { query: { view: 'shared_with_me' } })
    sharedWithMeAll.value = ((res.data.value as any)?.tasks) || []
  } catch {
    sharedWithMeAll.value = []
  }
}

// The schedule as it runs for me: the task's days, my own time.
function effectiveCron(task: any): string {
  const time = task.enrollment?.is_active ? task.enrollment?.personal_time : null
  if (!time) return task.cron_schedule
  const [h, m] = time.split(':')
  const parts = String(task.cron_schedule).split(' ')
  parts[0] = String(Number(m))
  parts[1] = String(Number(h))
  return parts.join(' ')
}

async function saveEnrollment(task: any, body: Record<string, any>) {
  togglingId.value = task.id
  try {
    const res = await useMyFetch(`/shared-scheduled-tasks/${task.id}/enrollment`, { method: 'PUT', body })
    if ((res as any).error?.value) throw new Error('Update failed')
    task.enrollment = ((res.data.value as any)?.enrollment) ?? null
  } catch {
    toast.add({ title: t('common.error'), description: t('scheduled.updateFailed'), color: 'red' })
  } finally {
    togglingId.value = null
  }
}

const toggleShared = (task: any) => {
  if (togglingId.value) return
  saveEnrollment(task, { is_active: !task.enrollment?.is_active }).then(() => fetchTasks(1, searchTerm.value))
}

// "Updated" badge: which parts the admin changed, and marking it seen.
const REVISED_KEYS: Record<string, string> = {
  title: 'sharedTasks.revisedTitle', prompt: 'sharedTasks.revisedPrompt',
  schedule: 'sharedTasks.revisedSchedule', agents: 'sharedTasks.revisedAgents',
}
function revisedLabel(task: any): string {
  return (task.revised_fields || []).filter((f: string) => REVISED_KEYS[f]).map((f: string) => t(REVISED_KEYS[f])).join(', ')
}
function markSeen(task: any) {
  if (togglingId.value) return
  saveEnrollment(task, { seen: true })
}

// Duplicate as mine: an ordinary task of my own, off until I turn it on.
const duplicateOpen = ref(false)
const duplicating = ref<any | null>(null)
const duplicateName = ref('')
const duplicateStopShared = ref(true)
const duplicateBusy = ref(false)
function askDuplicate(task: any) {
  duplicating.value = task
  duplicateName.value = t('sharedTasks.copyTitle', { title: task.title })
  duplicateStopShared.value = true
  duplicateOpen.value = true
}
async function confirmDuplicate() {
  const task = duplicating.value
  if (!task || duplicateBusy.value) return
  duplicateBusy.value = true
  try {
    const res = await useMyFetch(`/shared-scheduled-tasks/${task.id}/duplicate`, {
      method: 'POST',
      body: { title: duplicateName.value.trim() || task.title, stop_shared: !!task.enrollment?.is_active && duplicateStopShared.value },
    })
    if ((res as any).error?.value) throw new Error('Duplicate failed')
    const sp = res.data.value as any
    duplicateOpen.value = false
    toast.add({ title: t('sharedTasks.duplicated'), color: 'green' })
    await Promise.all([fetchSharedWithMe(), fetchTasks(1, searchTerm.value)])
    // Straight into my own edit window: it is mine to change and turn on.
    editingSharedDef.value = null
    editingTask.value = sp
    modalReportId.value = sp.report_id
    showModal.value = true
  } catch {
    toast.add({ title: t('common.error'), description: t('sharedTasks.duplicateFailed'), color: 'red' })
  } finally {
    duplicateBusy.value = false
  }
}

function setSharedTime(task: any, value: string | null) {
  // Picking the task's own time is the same as having no time of my own.
  const personal = value && value !== task.default_time ? value : null
  if (personal === (task.enrollment?.personal_time || null)) return
  saveEnrollment(task, { personal_time: personal })
}

const published = computed(() => sourceFilter.value === 'shared' ? [] : publishedAll.value.filter(matchesFilters))
// Copies of shared tasks never reach this list (fetchTasks asks the server to
// leave them out): each is shown through its shared task's own card above.
const visibleTasks = computed(() => sourceFilter.value === 'shared' ? [] : tasks.value)
// Chip styling shared with the dashboards list.
const CHIP_ON = 'border-blue-200 bg-blue-50 text-blue-700 dark:bg-blue-950 dark:border-blue-900 dark:text-blue-300'
const CHIP_OFF = 'border-gray-200 dark:border-gray-700 text-ink-muted hover:bg-gray-50 dark:hover:bg-gray-800'

// Count per source chip, under the current search and On/Off filter.
const sourceCounts = computed(() => {
  const mine = (pagination.value.total || 0) + publishedAll.value.filter(matchesFilters).length
  const shared = sharedWithMeAll.value.filter(matchesFilters).length
  return { all: mine + shared, mine, shared }
})
const shownCount = computed(() => visibleTasks.value.length + published.value.length + sharedWithMe.value.length)
const shownTotal = computed(() => (sourceFilter.value === 'shared' ? 0 : (pagination.value.total || 0))
  + published.value.length + sharedWithMe.value.length)

async function fetchPublished() {
  if (!isAdmin.value) { publishedAll.value = []; return }
  try {
    const res = await useMyFetch('/shared-scheduled-tasks', { query: { view: 'mine' } })
    publishedAll.value = ((res.data.value as any)?.tasks) || []
  } catch {
    publishedAll.value = []
  }
}

// A task I shared opens in the same edit window as any task of mine: the
// window edits my copy and, through it, the shared task.
async function openPublished(task: any) {
  let enrollment = task.enrollment
  if (!enrollment) {
    // Mine but never turned on: get my copy (switched off) to open it with.
    const res = await useMyFetch(`/shared-scheduled-tasks/${task.id}/enrollment`, { method: 'PUT', body: { is_active: false } })
    enrollment = ((res.data.value as any)?.enrollment) || null
    task.enrollment = enrollment
  }
  if (!enrollment) return
  const res = await useMyFetch(`/reports/${enrollment.report_id}/scheduled-prompts`)
  const sp = ((res.data.value as any[]) || []).find((x: any) => x.id === enrollment.scheduled_prompt_id)
  if (!sp) return
  editingSharedDef.value = task
  editingTask.value = sp
  modalReportId.value = enrollment.report_id
  showModal.value = true
}


async function togglePublished(task: any) {
  if (togglingId.value) return
  togglingId.value = task.id
  try {
    const res = await useMyFetch(`/shared-scheduled-tasks/${task.id}/enrollment`, {
      method: 'PUT', body: { is_active: !task.enrollment?.is_active },
    })
    if ((res as any).error?.value) throw new Error('Update failed')
    await fetchPublished()
    fetchTasks(1, searchTerm.value)
  } catch {
    toast.add({ title: t('common.error'), description: t('scheduled.updateFailed'), color: 'red' })
  } finally {
    togglingId.value = null
  }
}

async function deletePublished(task: any) {
  if (!confirm(t('sharedTasks.deleteConfirm'))) return
  const res = await useMyFetch(`/shared-scheduled-tasks/${task.id}`, { method: 'DELETE' })
  if ((res as any).error?.value) {
    toast.add({ title: t('common.error'), description: t('scheduled.deleteFailed'), color: 'red' })
    return
  }
  publishedAll.value = publishedAll.value.filter((x: any) => x.id !== task.id)
  fetchTasks(1, searchTerm.value)
  toast.add({ title: t('scheduled.toastDeleted'), color: 'green' })
}

const openTask = (task: any) => {
  editingSharedDef.value = null
  editingTask.value = task
  modalReportId.value = task.report_id
  showModal.value = true
}

const openNewTask = async () => {
  if (creatingTask.value) return
  creatingTask.value = true
  try {
    // Empty under Auto: a scheduled task inherits the same scope semantics as
    // any other new report, and the modal lets the user pin agents explicitly.
    const dataSourceIds = selectedAgentObjects.value.map((a: any) => a.id)
    const response = await useMyFetch('/reports', {
      method: 'POST',
      body: JSON.stringify({
        title: t('scheduled.defaultTitle'),
        files: [],
        data_sources: dataSourceIds,
      }),
    })
    if ((response as any).error?.value) throw new Error('Report creation failed')
    const data = ((response as any).data?.value) as any
    editingTask.value = null
    editingSharedDef.value = null
    modalReportId.value = data.id
    draftReportId = data.id
    // Left the page while the report was being created.
    if (unmounted) { discardDraftReport(); return }
    showModal.value = true
  } catch {
    toast.add({ title: t('common.error'), description: t('scheduled.createFailed'), color: 'red' })
  } finally {
    creatingTask.value = false
  }
}

// "New task" needs a report before the form opens (the composer attaches agents
// and files to it). Closing the form without saving a task removes it again, so
// an abandoned attempt leaves nothing in the conversations list.
let draftReportId: string | null = null
let unmounted = false

function discardDraftReport(keepalive = false) {
  const id = draftReportId
  if (!id) return
  draftReportId = null
  // Best effort: if it fails the empty conversation stays, deletable by hand.
  useMyFetch(`/reports/${id}`, { method: 'DELETE', keepalive } as any).catch(() => {})
}

// A save under way owns the report, even if the form is closed meanwhile.
function onKeepReport(keep: boolean) {
  if (keep) draftReportId = null
  else if (!editingTask.value) {
    draftReportId = modalReportId.value || null
    if (!showModal.value || unmounted) discardDraftReport()
  }
}

watch(showModal, (open) => { if (!open) discardDraftReport() })
// Closing the browser tab or reloading: no unmount runs then.
const onPageHide = () => discardDraftReport(true)
onMounted(() => window.addEventListener('pagehide', onPageHide))
onBeforeUnmount(() => {
  unmounted = true
  window.removeEventListener('pagehide', onPageHide)
  discardDraftReport()
})

const onTaskSaved = () => {
  showModal.value = false
  currentPage.value = 1
  fetchTasks(1, searchTerm.value)
  fetchPublished()
  fetchSharedWithMe()
}

const deleteTask = async (task: any) => {
  if (deletingId.value) return
  if (!confirm(t('scheduled.deleteConfirm'))) return
  deletingId.value = task.id
  try {
    const response = await useMyFetch(`/reports/${task.report_id}/scheduled-prompts/${task.id}`, {
      method: 'DELETE',
    })
    if ((response as any).error?.value) throw new Error('Delete failed')
    // Drop it locally so the list updates without a full refetch.
    tasks.value = tasks.value.filter((t: any) => t.id !== task.id)
    pagination.value.total = Math.max(0, (pagination.value.total || 1) - 1)
    toast.add({ title: t('scheduled.toastDeleted'), color: 'green' })
  } catch (error) {
    console.error('Error deleting scheduled task:', error)
    toast.add({ title: t('common.error'), description: t('scheduled.deleteFailed'), color: 'red' })
  } finally {
    deletingId.value = null
  }
}

const fetchTasks = async (page: number = 1, search: string = '') => {
  if (page === 1) isLoading.value = true
  try {
    const response = await useMyFetch('/scheduled-prompts', {
      method: 'GET',
      query: {
        page,
        limit: pagination.value.limit,
        filter: 'my',
        // Copies of shared tasks are shown through the shared task's own card.
        include_shared_copies: false,
        search: search?.trim() || undefined,
        status: statusFilter.value,
      },
    })
    if (response.status.value === 'success' && response.data.value) {
      const data = response.data.value as any
      if (page === 1) {
        tasks.value = data.scheduled_prompts
      } else {
        tasks.value = [...tasks.value, ...data.scheduled_prompts]
      }
      pagination.value = data.meta
    } else {
      throw new Error('Could not fetch scheduled tasks')
    }
  } catch (error) {
    console.error('Error fetching scheduled tasks:', error)
    if (page === 1) tasks.value = []
  } finally {
    isLoading.value = false
    isLoadingMore.value = false
  }
}

const loadMore = async () => {
  isLoadingMore.value = true
  currentPage.value++
  await fetchTasks(currentPage.value, searchTerm.value)
}

const { relativeTime: formatRelativeTime } = useRelativeTime()

const { getCronLabel } = useCronLabel()

let _searchTimer: any = null
watch(searchTerm, () => {
  if (_searchTimer) clearTimeout(_searchTimer)
  _searchTimer = setTimeout(() => {
    currentPage.value = 1
    fetchTasks(1, searchTerm.value)
  }, 300)
})

watch(statusFilter, () => {
  currentPage.value = 1
  fetchTasks(1, searchTerm.value)
})

onMounted(async () => {
  await nextTick()
  await Promise.all([fetchTasks(1, ''), fetchPublished(), fetchSharedWithMe()])
})
</script>

<style scoped>
.line-clamp-2 {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
</style>
