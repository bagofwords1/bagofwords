<template>
  <NuxtLink
    :to="reportLink"
    class="group block bg-white dark:bg-gray-900 rounded-xl border border-gray-200 dark:border-gray-700 overflow-hidden hover:shadow-lg hover:border-blue-300 transition-all duration-200"
  >
    <!-- Thumbnail -->
    <div class="aspect-[4/3] relative overflow-hidden" :class="!thumbnailUrl || imageError ? badgeStyle.cardBg : ''">
      <!-- Actual thumbnail -->
      <img
        v-if="thumbnailUrl && !imageError"
        :src="thumbnailUrl"
        :alt="report.title || 'Session preview'"
        class="w-full h-full object-cover group-hover:scale-105 transition-transform duration-200"
        @error="onImageError"
      />
      <!-- Placeholder when no thumbnail -->
      <div
        v-else
        class="w-full h-full flex items-center justify-center"
      >
        <Icon
          :name="reportIcon"
          class="w-12 h-12"
          :class="badgeStyle.iconColor"
        />
      </div>

      <!-- Edit button - top right -->
      <div
        v-if="isOwner"
        class="absolute top-2 end-2 opacity-0 group-hover:opacity-100 transition-opacity"
        @click.prevent="onEdit"
      >
        <div class="p-1.5 bg-white/90 rounded-full hover:bg-surface shadow-sm">
          <Icon name="heroicons:pencil-square" class="w-4 h-4 text-gray-600 dark:text-gray-400" />
        </div>
      </div>

      <!-- Mode badge - bottom left -->
      <div class="absolute bottom-2 start-2">
        <span
          :class="[
            'px-2 py-0.5 text-xs font-medium rounded-full',
            badgeStyle.bg,
            badgeStyle.text
          ]"
        >
          {{ badgeStyle.label }}
        </span>
      </div>
    </div>

    <!-- Content -->
    <div class="p-3 text-start">
      <h3 class="font-medium text-gray-900 dark:text-white truncate text-sm flex items-center gap-1.5">
        <span v-text-dir class="truncate">{{ report.title || 'Untitled' }}</span>
        <ReportStatusDot :report-id="report.id" />
      </h3>
      <p class="text-xs text-ink-muted mt-1 truncate">
        {{ report.user?.name ? `by ${report.user.name}` : '' }}
      </p>
    </div>
  </NuxtLink>
</template>

<script setup lang="ts">
interface Report {
  id: string
  title?: string
  slug: string
  status: string
  user: { id: string; name?: string; email?: string }
  artifact_modes: string[]
  conversation_share_enabled: boolean
  conversation_share_token?: string
  artifact_visibility?: string
  conversation_visibility?: string
  thumbnail_url?: string
}

const props = defineProps<{
  report: Report
  viewMode: 'org' | 'my'
  isOwner?: boolean
  // A dashboard's card (phase 8): its /d page, and its editing conversation
  // for the pencil (none: the parent opens one -- 'edit').
  to?: string
  editTo?: string | null
}>()
const emit = defineEmits<{ (e: 'edit'): void }>()

const onEdit = () => {
  if (props.to === undefined) return navigateTo(`/sessions/${props.report.id}`)
  if (props.editTo) return navigateTo(props.editTo)
  emit('edit')
}

const config = useRuntimeConfig()
const imageError = ref(false)

const hasArtifact = computed(() => props.report.artifact_modes?.length > 0)
const hasSlides = computed(() => props.report.artifact_modes?.includes('slides'))
const hasDashboard = computed(() => props.report.artifact_modes?.includes('page'))
const hasDoc = computed(() => props.report.artifact_modes?.includes('doc'))

const thumbnailUrl = computed(() => {
  if (!props.report.thumbnail_url) return null
  return `${config.public.baseURL}${props.report.thumbnail_url}`
})

const onImageError = () => {
  imageError.value = true
}

const reportLink = computed(() => {
  if (props.to) return props.to
  if (props.viewMode === 'my') {
    return `/sessions/${props.report.id}`
  }
  // Org view: published reports
  if (hasArtifact.value) {
    return `/r/${props.report.id}`
  }
  if (props.report.conversation_share_enabled && props.report.conversation_share_token) {
    return `/c/${props.report.conversation_share_token}`
  }
  return `/r/${props.report.id}`
})

const reportIcon = computed(() => {
  if (hasSlides.value) return 'heroicons:presentation-chart-bar'
  if (hasDashboard.value) return 'heroicons:chart-bar-square'
  if (hasDoc.value) return 'heroicons:document-text'
  return 'heroicons:chat-bubble-left-right'
})

const badgeStyle = computed(() => {
  if (hasSlides.value) {
    return { bg: 'bg-purple-100', text: 'text-purple-700', label: 'Slides', cardBg: 'bg-purple-50 dark:bg-purple-950', iconColor: 'text-purple-300' }
  }
  if (hasDashboard.value) {
    return { bg: 'bg-blue-100', text: 'text-blue-700', label: 'Dashboard', cardBg: 'bg-blue-50 dark:bg-blue-950', iconColor: 'text-blue-300' }
  }
  if (hasDoc.value) {
    return { bg: 'bg-emerald-100', text: 'text-emerald-700', label: 'Doc', cardBg: 'bg-emerald-50 dark:bg-emerald-950', iconColor: 'text-emerald-300' }
  }
  return { bg: 'bg-gray-100', text: 'text-gray-700', label: 'Chat', cardBg: 'bg-gray-50 dark:bg-gray-900', iconColor: 'text-gray-300 dark:text-gray-600' }
})
</script>
