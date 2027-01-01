<template>
  <!-- In the side panel the preview owns the pane's height: a flex column so
       the document frame / picture takes whatever the page strip leaves,
       instead of a fixed viewport fraction with dead space beneath it. -->
  <div ref="rootEl" class="w-full relative group/preview" :class="{ 'h-full min-h-0 flex flex-col': expanded }">
    <!-- Opens the same file in the side panel. Hidden where no panel exists
         (the share view), so the card never offers an action that does
         nothing — `canExpand` is opt-in per host page. Always visible: the
         inline frame hides the viewer's toolbar, so this is the one
         affordance for reading the document at full size. -->
    <button
      v-if="canExpand && !expanded"
      type="button"
      class="absolute top-2 end-2 z-10 p-1 rounded-md bg-white/90 dark:bg-gray-800/90 border border-gray-200 dark:border-gray-700 text-gray-500 dark:text-gray-400 shadow-sm transition-colors hover:text-gray-700 dark:hover:text-gray-200"
      :title="$t('filePreview.openInPanel')"
      :aria-label="$t('filePreview.openInPanel')"
      @click="$emit('expand')"
    >
      <Icon name="heroicons:arrows-pointing-out" class="w-3.5 h-3.5" />
    </button>

    <!-- Document, opened at the page that was read. Office files reach here
         only once converted server-side. Our own viewer, except in the desktop
         side panel: there the browser's viewer fits the width itself and adds
         search and print. -->
    <template v-if="kind === 'pdf'">
      <!-- Placeholder only while the token is still being minted. When the
           mint failed outright, render nothing: the card's text path still
           exists, and a permanent frame-sized "unavailable" box is worse
           than no preview. -->
      <div
        v-if="!embedUrl && (pending || !visible)"
        class="flex items-center justify-center rounded-lg border border-gray-200 dark:border-gray-700 bg-gray-50 dark:bg-gray-900/50"
        :class="{ 'flex-1 min-h-0': expanded }"
        :style="expanded ? undefined : { height: frameHeight }"
      >
        <Spinner class="w-4 h-4 text-ink-muted" />
      </div>
      <PdfViewer
        v-else-if="embedUrl && ownViewer"
        :key="fileId || src || ''"
        :src="embedUrl"
        :target-page="targetPage"
        :name="name"
        :fill="expanded"
        :max-height="inlineHeight"
        :class="{ 'flex-1 min-h-0': expanded }"
        @failed="viewerFailed = true"
      />
      <iframe
        v-else-if="embedUrl"
        :src="frameSrc"
        :title="name || $t('filePreview.document')"
        class="w-full rounded-lg border border-gray-200 dark:border-gray-700 bg-surface"
        :class="{ 'flex-1 min-h-0': expanded }"
        :style="expanded ? undefined : { height: frameHeight }"
      />
    </template>

    <!-- A STEP file, as a 3D model the reader can turn. -->
    <template v-else-if="kind === 'model'">
      <div
        v-if="!modelUrl"
        class="flex items-center justify-center rounded-lg border border-gray-200 dark:border-gray-700 bg-gray-50 dark:bg-gray-900/50 text-xs text-ink-muted"
        :class="{ 'flex-1 min-h-0': expanded }"
        :style="expanded ? undefined : { height: frameHeight }"
        data-testid="model-placeholder"
      >
        <span v-if="modelFailed">{{ $t('filePreview.modelFailed') }}</span>
        <Spinner v-else class="w-4 h-4 text-ink-muted" />
      </div>
      <LazyModelViewer
        v-else
        :src="modelUrl"
        :name="name"
        :fill="expanded"
        :height="wholePage ? inlineHeight : 260"
        :class="{ 'flex-1 min-h-0': expanded }"
      />
    </template>

    <!-- Pictures, and page renders of a document we could not show natively. -->
    <template v-else-if="kind === 'image'">
      <div class="flex flex-col gap-1.5" :class="{ 'h-full min-h-0': expanded }">
        <img v-if="src" :src="src" :alt="name || ''" :class="imageClass" />
        <AuthenticatedImage
          v-else-if="visible && activeImageId"
          :key="activeImageId"
          :file-id="activeImageId"
          :alt="name || ''"
          :img-class="`${imageClass} cursor-zoom-in`"
          @click="$emit('open', activeImageId)"
        />

        <!-- Page strip: only when there is more than one page to move between. -->
        <div
          v-if="!visible && !src"
          class="flex items-center justify-center rounded-lg border border-gray-200 dark:border-gray-700 bg-gray-50 dark:bg-gray-900/50 h-40"
        >
          <Spinner class="w-4 h-4 text-ink-muted" />
        </div>

        <div v-if="images.length > 1" class="flex items-center gap-1 flex-wrap">
          <button
            v-for="(id, i) in images"
            :key="id"
            type="button"
            class="px-1.5 py-0.5 rounded text-2xs border transition-colors"
            :class="id === activeImageId
              ? 'border-blue-400 text-blue-600 dark:text-blue-300 bg-blue-50 dark:bg-blue-900/30'
              : 'border-gray-200 dark:border-gray-700 text-gray-500 dark:text-gray-400 hover:bg-gray-50 dark:hover:bg-gray-800'"
            @click="activeIndex = i"
          >
            {{ $t('filePreview.pageN', { n: i + 1 }) }}
          </button>
          <span v-if="truncated && pagesTotal" class="text-2xs text-ink-muted ms-1">
            {{ $t('filePreview.ofTotalPages', { n: images.length, total: pagesTotal }) }}
          </span>
        </div>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import Spinner from '~/components/Spinner.vue'
import AuthenticatedImage from '~/components/AuthenticatedImage.vue'
import PdfViewer from '~/components/PdfViewer.vue'

const props = withDefaults(defineProps<{
  /** What to render. Comes from the backend's `preview.kind` — never inferred. */
  kind: 'pdf' | 'image' | 'model'
  /** File to show. For 'image' this is the first of `imageFileIds`. */
  fileId?: string | null
  /** Content already in hand (a typed blob: URL), shown instead of loading
   *  `fileId`. For files BOW doesn't store — the agent file browser previews
   *  connection files live, so there is no file id to mint a token for. */
  src?: string | null
  imageFileIds?: string[] | null
  /** 1-based page the document viewer should open at. */
  targetPage?: number | null
  pagesTotal?: number | null
  /** Fewer pages rendered than the document has. */
  truncated?: boolean
  name?: string | null
  expanded?: boolean
  /** Show the "open in side panel" affordance. Off unless the host page has
   *  a panel to open into. */
  canExpand?: boolean
  /** Inline only: a taller frame, so a page placed in an answer as evidence
   *  (ChatFileFigure) shows well past its top strip — often blank margin.
   *  The page still fits the frame's WIDTH: fitting the whole page shrank it
   *  to under half the chat column on desktop, too small to read. */
  wholePage?: boolean
}>(), {
  fileId: null,
  src: null,
  imageFileIds: null,
  targetPage: 1,
  pagesTotal: null,
  truncated: false,
  name: '',
  expanded: false,
  canExpand: false,
  wholePage: false,
})

defineEmits<{
  (e: 'open', fileId: string): void
  (e: 'expand'): void
}>()

const { getEmbedUrl, msUntilRefresh } = useFileEmbedUrl()

const embedUrl = ref('')
const pending = ref(false)

const images = computed<string[]>(() => props.imageFileIds || (props.fileId ? [props.fileId] : []))
const activeIndex = ref(0)
const activeImageId = computed(() => images.value[activeIndex.value] || images.value[0] || '')
const imageClass = computed(() => [
  'rounded-lg border border-gray-200 dark:border-gray-700 object-contain bg-white',
  props.expanded ? 'flex-1 min-h-0 max-w-full w-auto self-start object-left-top' : 'max-h-60 w-auto',
].join(' '))

// Inline (card) frames are a compact glance at the document; the side panel
// (`expanded`) fills its height via flex, so this only sizes the inline card.
const modelUrl = ref('')
const modelFailed = ref(false)
let ownModelUrl = ''
let modelSeq = 0
function dropModel() {
  modelSeq++
  if (ownModelUrl) URL.revokeObjectURL(ownModelUrl)
  ownModelUrl = ''
  modelUrl.value = ''
  modelFailed.value = false
}
async function loadModel() {
  dropModel()
  if (props.kind !== 'model') return
  if (props.src) { modelUrl.value = props.src; return }
  if (!visible.value || !props.fileId) return
  const mine = modelSeq
  const { data, error } = await useMyFetch<any>(`/api/files/${props.fileId}/cad`, { method: 'GET', responseType: 'blob' as any })
  if (mine !== modelSeq) return
  if (error.value || !data.value) { modelFailed.value = true; return }
  ownModelUrl = URL.createObjectURL(data.value as Blob)
  modelUrl.value = ownModelUrl
}

const inlineHeight = computed(() => (props.wholePage ? 440 : 200))
const frameHeight = computed(() => `${inlineHeight.value}px`)

// Phones and tablets have no usable built-in viewer inside a page: iOS ignores
// the fit-width hint below and cuts the page off, Android shows no page at all.
const touchScreen = typeof window !== 'undefined' && !!window.matchMedia?.('(pointer: coarse)').matches
const viewerFailed = ref(false)
const ownViewer = computed(() => !viewerFailed.value && (!props.expanded || touchScreen))
watch(() => [props.fileId, props.src], () => { viewerFailed.value = false })

// PDF Open Parameters, read by the browser's built-in viewer:
//   page      open at the page the model actually read
//   view=FitH fit the page WIDTH to the frame, not a zoomed-in corner
//   navpanes=0 hide the thumbnail rail — it opens by default and eats roughly
//             half a panel-sized frame, squeezing the document into what is
//             left. Useless for the single-page documents this mostly shows,
//             and the toolbar already carries page navigation.
//   toolbar=0 (inline only) the card is a glance, not a reader — the zoom /
//             rotate / summarize bar dominates a 200px frame. The side panel
//             keeps it. Chromium honors this; other viewers ignore it.
const frameSrc = computed(() =>
  embedUrl.value
    ? `${embedUrl.value}#page=${props.targetPage || 1}&view=FitH&navpanes=0`
      + (props.expanded ? '' : '&toolbar=0')
    : ''
)

// Lazy: a 30-turn conversation must not open 30 PDF frames on load. The frame
// is only fetched once its card is near the viewport.
const rootEl = ref<HTMLElement | null>(null)
const visible = ref(false)
let observer: IntersectionObserver | null = null

function stopObserving() {
  observer?.disconnect()
  observer = null
}

onMounted(() => {
  if (!rootEl.value || typeof IntersectionObserver === 'undefined') {
    visible.value = true
    return
  }
  observer = new IntersectionObserver(
    (entries) => {
      if (entries.some((e) => e.isIntersecting)) {
        visible.value = true
        stopObserving()
      }
    },
    { rootMargin: '300px' },
  )
  observer.observe(rootEl.value)
})

// A mounted iframe keeps whatever token URL it was given, and `visible` never
// flips back to false — so without this timer nothing would ever re-run load()
// and a tab left open past the token's TTL showed a dead 403 frame. Re-mint
// just after the cache's freshness window closes; the iframe src swaps
// reactively through frameSrc.
let refreshTimer: ReturnType<typeof setTimeout> | null = null

function clearRefreshTimer() {
  if (refreshTimer) {
    clearTimeout(refreshTimer)
    refreshTimer = null
  }
}

onUnmounted(() => {
  stopObserving()
  dropModel()
  clearRefreshTimer()
})

async function load() {
  clearRefreshTimer()
  if (props.kind !== 'pdf') return
  // Already loaded by the host: nothing to mint, nothing to defer or refresh.
  if (props.src) { embedUrl.value = props.src; return }
  if (!visible.value || !props.fileId) return
  pending.value = true
  try {
    embedUrl.value = await getEmbedUrl(props.fileId)
  } finally {
    pending.value = false
  }
  if (embedUrl.value && props.fileId) {
    // +1s past the freshness cutoff so getEmbedUrl sees a stale entry and
    // mints a new token instead of serving the same one back.
    refreshTimer = setTimeout(load, msUntilRefresh(props.fileId) + 1000)
  }
}

watch([visible, () => props.fileId, () => props.kind, () => props.src], load, { immediate: true })
watch([visible, () => props.fileId, () => props.kind, () => props.src], loadModel, { immediate: true })
watch(() => props.imageFileIds, () => { activeIndex.value = 0 })
</script>
