<template>
  <!-- A folder's page (dashfold01): what it is for, its folders, and the
       published dashboards in it the reader may open. The reader's view of a
       folder -- for app users too, who have only /apps and what is shared
       with them. Its own shell, as the launcher's: no workspace sidebar.
       Without access, it says so and offers to ask for it, never the
       folder's name. -->
  <div class="min-h-dvh bg-surface-subtle text-ink" data-testid="folder-page" :data-state="state">
    <UNotifications />

    <header class="mx-auto flex w-full max-w-6xl items-center gap-3 px-5 pt-5 sm:px-8">
      <UButton :to="backTo" color="gray" variant="ghost" size="sm" icon="i-heroicons-arrow-left"
               :ui="{ icon: { base: 'rtl-flip' } }" data-testid="folder-page-back">
        {{ workspace ? t('dashboards.title') : t('apps.title') }}
      </UButton>
      <UButton v-if="workspace && folder" :to="`/dashboards?folder=${folder.id}${folder.root === 'shared' ? '&tab=shared' : ''}`"
               color="gray" variant="ghost" size="sm" class="ms-auto" trailing-icon="i-heroicons-arrow-top-right-on-square"
               data-testid="folder-page-open-in-dashboards">
        {{ t('dashboardFolders.page.openInDashboards') }}
      </UButton>
    </header>

    <main class="mx-auto w-full max-w-6xl px-5 pb-16 pt-8 sm:px-8 sm:pt-10">
      <!-- Loading -->
      <div v-if="state === 'loading'" class="space-y-6">
        <div class="h-7 w-64 rounded bow-shimmer" />
        <div class="grid grid-cols-1 gap-5 sm:grid-cols-2 lg:grid-cols-3">
          <div v-for="n in 3" :key="n" class="aspect-[16/10] rounded-xl bow-shimmer" />
        </div>
      </div>

      <!-- No access (or no such folder: the same to the reader) -->
      <div v-else-if="state === 'denied'" class="mt-12 flex flex-col items-center text-center" data-testid="folder-page-denied">
        <div class="flex h-14 w-14 items-center justify-center rounded-2xl bg-surface-muted">
          <UIcon name="i-heroicons-lock-closed" class="h-7 w-7 text-ink-muted" aria-hidden="true" />
        </div>
        <h1 class="mt-5 text-base font-medium text-ink">{{ t('dashboardFolders.page.noAccessTitle') }}</h1>
        <p class="mt-1 max-w-sm text-sm text-ink-muted">{{ t('dashboardFolders.page.noAccessBody') }}</p>
        <template v-if="!requested">
          <UTextarea v-model="note" :rows="2" maxlength="500" class="mt-5 w-full max-w-sm"
                     :placeholder="t('dashboardFolders.page.requestNote')" />
          <UButton class="mt-3" color="primary" size="sm" :loading="requesting" data-testid="folder-page-request" @click="requestAccess">
            {{ t('dashboardFolders.page.requestAccess') }}
          </UButton>
        </template>
        <p v-else class="mt-5 text-sm text-emerald-700 dark:text-emerald-300" data-testid="folder-page-requested">
          {{ t('dashboardFolders.page.requested') }}
        </p>
      </div>

      <div v-else-if="state === 'failed'" class="mt-16 text-center" data-testid="folder-page-failed">
        <p class="text-sm text-ink-2">{{ t('dashboardFolders.page.loadFailed') }}</p>
        <UButton class="mt-4" color="gray" size="sm" @click="load">{{ t('apps.retry') }}</UButton>
      </div>

      <template v-else-if="folder">
        <!-- Where it is -->
        <nav v-if="folder.breadcrumbs?.length" class="mb-2 flex flex-wrap items-center gap-1 text-xs text-ink-muted" :aria-label="t('dashboardFolders.breadcrumbs')">
          <template v-for="(crumb, i) in folder.breadcrumbs" :key="crumb.id">
            <UIcon v-if="i" name="i-heroicons-chevron-right" class="w-3 h-3 rtl-flip" aria-hidden="true" />
            <NuxtLink :to="`/f/${crumb.id}`" class="hover:text-ink hover:underline"><bdi>{{ crumb.name }}</bdi></NuxtLink>
          </template>
        </nav>
        <div class="flex items-start gap-3">
          <UIcon name="i-heroicons-folder-open-solid" class="mt-0.5 h-8 w-8 shrink-0 text-amber-400" aria-hidden="true" />
          <div class="min-w-0">
            <h1 class="text-2xl font-semibold tracking-tight text-ink" data-testid="folder-page-title"><bdi>{{ folder.name }}</bdi></h1>
            <p v-if="folder.description" class="mt-1 max-w-3xl whitespace-pre-line text-sm text-ink-muted" v-text-dir data-testid="folder-page-description">{{ folder.description }}</p>
            <p v-if="folder.owner?.name" class="mt-1 text-xs text-ink-muted">{{ t('dashboards.card.by', { name: folder.owner.name }) }}</p>
          </div>
        </div>

        <!-- Its folders -->
        <section v-if="subfolders.length" class="mt-8" :aria-label="t('dashboardFolders.folders')">
          <h2 class="mb-3 text-xs font-medium uppercase tracking-wide text-ink-muted">{{ t('dashboardFolders.folders') }}</h2>
          <ul class="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <li v-for="sub in subfolders" :key="sub.id">
              <NuxtLink :to="`/f/${sub.id}`" data-testid="folder-page-subfolder"
                        class="flex items-center gap-3 rounded-xl bg-surface px-3 py-2.5 shadow-sm ring-1 ring-black/5 transition hover:shadow-md dark:ring-white/10">
                <UIcon name="i-heroicons-folder-solid" class="h-7 w-7 shrink-0 text-amber-400" aria-hidden="true" />
                <span class="min-w-0">
                  <bdi class="block truncate text-sm font-medium text-ink">{{ sub.name }}</bdi>
                  <span class="block truncate text-xs text-ink-muted">{{ t('dashboardFolders.count.dashboards', { n: sub.counts.dashboards }, sub.counts.dashboards) }}</span>
                </span>
              </NuxtLink>
            </li>
          </ul>
        </section>

        <!-- Its dashboards -->
        <section class="mt-8" :aria-label="t('dashboardFolders.dashboardsHeading')">
          <h2 v-if="subfolders.length && dashboards.length" class="mb-3 text-xs font-medium uppercase tracking-wide text-ink-muted">
            {{ t('dashboardFolders.dashboardsHeading') }}
          </h2>
          <p v-if="!dashboards.length && !subfolders.length" class="mt-8 text-center text-sm text-ink-muted" data-testid="folder-page-empty">
            {{ t('dashboardFolders.page.empty') }}
          </p>
          <ul v-else-if="dashboards.length" class="grid grid-cols-1 gap-5 sm:grid-cols-2 lg:grid-cols-3" data-testid="folder-page-grid">
            <li v-for="d in dashboards" :key="d.id">
              <NuxtLink :to="`/d/${d.slug || d.id}`" data-testid="folder-page-dashboard"
                        class="group block overflow-hidden rounded-xl bg-surface shadow-sm ring-1 ring-black/5 transition hover:-translate-y-0.5 hover:shadow-md dark:ring-white/10">
                <div class="relative aspect-[16/10] overflow-hidden bg-surface-muted">
                  <DashboardThumbnail v-if="d.thumbnail_url && !broken[d.id]" :url="d.thumbnail_url" :alt="d.title || ''"
                                      class="h-full w-full object-cover object-top" @error="broken[d.id] = true" />
                  <div v-else class="flex h-full w-full items-center justify-center bg-blue-50 dark:bg-blue-950">
                    <UIcon :name="d.mode === 'doc' ? 'i-heroicons-document-text' : 'i-heroicons-chart-bar-square'" class="h-10 w-10 text-blue-300" aria-hidden="true" />
                  </div>
                </div>
                <div class="p-4 text-start">
                  <h3 class="truncate text-sm font-medium text-ink"><bdi>{{ d.title || t('dashboardCollab.page.untitled') }}</bdi></h3>
                  <p class="mt-0.5 truncate text-xs text-ink-muted">{{ d.description || (d.owner?.name ? t('dashboards.card.by', { name: d.owner.name }) : '') }}</p>
                </div>
              </NuxtLink>
            </li>
          </ul>
          <div v-if="hasNext" class="mt-8 flex justify-center">
            <UButton color="gray" size="sm" :loading="loadingMore" @click="loadMore">{{ t('dashboardFolders.page.more') }}</UButton>
          </div>
        </section>
      </template>
    </main>
  </div>
</template>

<script setup lang="ts">
import DashboardThumbnail from '~/components/dashboards/DashboardThumbnail.vue'
import { folderErrorCode, useDashboardFolders, type DashboardFolder } from '~/composables/useDashboardFolders'
import { useWorkspaceAccess } from '~/composables/useWorkspaceAccess'

definePageMeta({ layout: false, auth: true })

const { t } = useI18n()
const route = useRoute()
const toast = useToast()
const { getErrorMessage } = useErrorMessage()
const api = useDashboardFolders()
const workspaceAccess = useWorkspaceAccess()

const state = ref<'loading' | 'ready' | 'denied' | 'failed'>('loading')
const folder = ref<DashboardFolder | null>(null)
const subfolders = ref<DashboardFolder[]>([])
const dashboards = ref<any[]>([])
const broken = reactive<Record<string, boolean>>({})
const page = ref(1)
const hasNext = ref(false)
const loadingMore = ref(false)
const note = ref('')
const requesting = ref(false)
const requested = ref(false)

const workspace = computed(() => workspaceAccess.value !== false)
const backTo = computed(() => workspace.value ? '/dashboards' : '/apps')
useHead(() => ({ title: folder.value?.name || t('dashboardFolders.folders') }))

const id = computed(() => String(route.params.id || ''))

async function load() {
  state.value = 'loading'
  page.value = 1
  try {
    const body = await api.items(id.value, 1)
    folder.value = body.folder
    subfolders.value = body.folders
    dashboards.value = body.dashboards
    hasNext.value = !!body.meta?.has_next
    state.value = 'ready'
  } catch (error) {
    folder.value = null
    state.value = folderErrorCode(error) === 'dashboard_folder.not_found' ? 'denied' : 'failed'
  }
}

async function loadMore() {
  loadingMore.value = true
  try {
    const body = await api.items(id.value, page.value + 1)
    page.value += 1
    dashboards.value.push(...body.dashboards)
    hasNext.value = !!body.meta?.has_next
  } catch (error) {
    toast.add({ title: getErrorMessage(error), color: 'red' })
  } finally {
    loadingMore.value = false
  }
}

async function requestAccess() {
  requesting.value = true
  try {
    await api.requestAccess(id.value, note.value.trim())
    requested.value = true
  } catch (error) {
    if (folderErrorCode(error) === 'dashboard_folder.access_request_pending') requested.value = true
    else toast.add({ title: getErrorMessage(error), color: 'red' })
  } finally {
    requesting.value = false
  }
}

watch(id, () => { requested.value = false; load() })
onMounted(load)
</script>
