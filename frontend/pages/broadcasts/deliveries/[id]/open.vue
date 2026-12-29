<template>
  <!-- Landing for a broadcast notification / email link. A recipient goes
       straight to a new conversation with the message attached; anyone else
       allowed to see it (an editor opening a test send) reads it here. -->
  <div class="h-app overflow-y-auto bg-white dark:bg-gray-900" data-testid="broadcast-open-page">
    <div class="max-w-chat mx-auto px-4 py-8">
      <div v-if="loading" class="flex justify-center py-16"><Spinner class="w-5 h-5" /></div>
      <div v-else-if="error" class="text-sm text-ink-muted text-center py-16" data-testid="broadcast-open-error">{{ error }}</div>
      <template v-else-if="d">
        <div class="flex items-center gap-2 mb-1 text-xs text-ink-muted">
          <Icon name="heroicons:megaphone" class="w-4 h-4 text-blue-500" />
          <bdi>{{ d.broadcast?.title }}</bdi>
          <span v-if="d.sender">· {{ $t('broadcasts.chip.from', { name: d.sender.name || d.sender.email }) }}</span>
        </div>
        <div v-if="isTest" class="mb-3 text-xs text-amber-700 dark:text-amber-400">{{ $t('broadcasts.open.testNotice', { name: d.display_name || d.recipient_key }) }}</div>
        <BroadcastMessagePreview :subject="d.subject" :body="d.body" :to="d.email" :attachments="d.attachments" />
        <div class="mt-2 flex flex-wrap gap-2">
          <a
            v-for="(a, i) in d.attachments || []" :key="i"
            :href="attachmentUrl(i)"
            class="text-xs text-blue-600 dark:text-blue-400 hover:underline inline-flex items-center gap-1"
            @click.prevent="download(i, a.filename)"
          ><Icon name="heroicons:arrow-down-tray" class="w-3.5 h-3.5" />{{ a.filename }}</a>
        </div>
        <div v-if="d.broadcast?.report_id && !d.is_recipient" class="mt-4">
          <NuxtLink :to="`/sessions/${d.broadcast.report_id}?broadcast=${d.broadcast.id}`" class="text-xs text-blue-600 dark:text-blue-400 hover:underline">{{ $t('broadcasts.open.openBroadcast') }}</NuxtLink>
        </div>
      </template>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import Spinner from '~/components/Spinner.vue'
import BroadcastMessagePreview from '~/components/broadcast/BroadcastMessagePreview.vue'

definePageMeta({ layout: 'default', auth: true })

const route = useRoute()
const router = useRouter()
const { t } = useI18n()
const id = computed(() => String(route.params.id || ''))
const isTest = computed(() => route.query.test === '1')
const d = ref<any>(null)
const loading = ref(true)
const error = ref('')

function attachmentUrl(i: number) { return `/api/broadcasts/deliveries/${id.value}/attachments/${i}` }
async function download(i: number, filename: string) {
  const { data } = await useMyFetch(`/broadcasts/deliveries/${id.value}/attachments/${i}`, { method: 'GET', responseType: 'blob' } as any)
  const blob: any = data.value
  if (!blob) return
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url; a.download = filename || 'attachment.xlsx'; a.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

onMounted(async () => {
  const { data, error: e } = await useMyFetch(`/broadcasts/deliveries/${id.value}`, { method: 'GET' })
  if (e?.value || !data.value) {
    error.value = t('broadcasts.open.notFound')
    loading.value = false
    return
  }
  d.value = data.value
  if (d.value.is_recipient && !isTest.value && route.query.view !== '1') {
    router.replace({ path: '/sessions/new', query: { broadcast: id.value } })
    return
  }
  loading.value = false
})
</script>
