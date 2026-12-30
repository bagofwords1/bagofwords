<template>
  <div
    ref="frameEl"
    class="relative w-full overflow-hidden rounded-lg border border-line bg-surface-muted"
    :style="fill ? undefined : { height: frameHeight }"
    data-testid="pdf-viewer"
  >
    <!-- Laid out left to right whatever the chat's direction: this scrolls a
         drawing of the page, and scrollLeft means one thing only in LTR. -->
    <div
      ref="scrollEl"
      dir="ltr"
      class="h-full w-full overflow-x-auto overflow-y-scroll focus-visible:outline focus-visible:outline-1 focus-visible:outline-blue-500"
      tabindex="0"
      role="document"
      :aria-label="name || $t('filePreview.document')"
      data-testid="pdf-viewer-scroll"
    >
      <div
        v-for="(size, i) in sizes"
        :key="i"
        :ref="(el) => setPageEl(i, el as HTMLElement | null)"
        class="pdf-page relative mx-auto bg-white"
        :class="{ 'mt-2': i > 0 }"
        :data-index="i"
        :style="pageStyle(size)"
      />
    </div>

    <div v-if="!sizes.length" class="absolute inset-0 flex items-center justify-center">
      <Spinner class="h-4 w-4 text-ink-muted" />
    </div>

    <div
      v-else
      dir="ltr"
      class="absolute bottom-2 end-2 z-10 flex items-center rounded-md border border-line bg-surface-elevated text-ink-2 shadow-sm"
      role="group"
      :aria-label="$t('filePreview.zoom')"
    >
      <button
        type="button"
        class="flex h-8 w-8 items-center justify-center rounded-md hover:text-ink disabled:text-ink-subtle"
        :disabled="stepPdfZoom(zoom, -1) === zoom"
        :title="$t('filePreview.zoomOut')"
        :aria-label="$t('filePreview.zoomOut')"
        data-testid="pdf-zoom-out"
        @click="setZoom(stepPdfZoom(zoom, -1))"
      >
        <Icon name="heroicons:minus" class="h-4 w-4" />
      </button>
      <button
        type="button"
        class="nums h-8 min-w-[2.75rem] text-2xs hover:text-ink"
        :title="$t('filePreview.zoomReset')"
        :aria-label="`${$t('filePreview.zoomReset')} (${Math.round(zoom * 100)}%)`"
        data-testid="pdf-zoom-reset"
        @click="setZoom(1)"
      >{{ Math.round(zoom * 100) }}%</button>
      <button
        type="button"
        class="flex h-8 w-8 items-center justify-center rounded-md hover:text-ink disabled:text-ink-subtle"
        :disabled="stepPdfZoom(zoom, 1) === zoom"
        :title="$t('filePreview.zoomIn')"
        :aria-label="$t('filePreview.zoomIn')"
        data-testid="pdf-zoom-in"
        @click="setZoom(stepPdfZoom(zoom, 1))"
      >
        <Icon name="heroicons:plus" class="h-4 w-4" />
      </button>
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * A PDF drawn by us, so its size does not depend on the browser.
 *
 * The browser's own viewer takes "fit the width" as a URL hint (#view=FitH)
 * that only Chromium on desktop honors: iOS shows the page at its natural size,
 * cut off at the frame's edge, and offers no zoom. Here a page always opens
 * fitted to the frame's width, with zoom buttons.
 *
 * Only pages near the visible part are drawn; the rest are empty boxes of the
 * right size. Emits `failed` when the document cannot be opened (a password, a
 * damaged file, no pdf.js) so the host can fall back to the browser's viewer.
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import Spinner from '~/components/Spinner.vue'
import { pdfPixelRatio, stepPdfZoom } from '~/utils/pdfZoom'

const props = withDefaults(defineProps<{
  src: string
  /** 1-based page to open at. */
  targetPage?: number | null
  name?: string | null
  /** Take the height the host gives, instead of sizing to the page. */
  fill?: boolean
  /** Tallest the frame may be when not `fill`, in px. */
  maxHeight?: number
}>(), { targetPage: 1, name: '', fill: false, maxHeight: 440 })
const emit = defineEmits<{ (e: 'failed'): void }>()

interface PageSize { width: number; height: number }

// Above this many pages, sizes are taken from the first page and corrected as
// pages are drawn, rather than asking for every page before showing any.
const MEASURE_ALL_LIMIT = 100
// A frame this narrow is a phone: let the page use the height the screen has.
const NARROW_PX = 640

const { openPdf } = usePdfJs()

const frameEl = ref<HTMLElement | null>(null)
const scrollEl = ref<HTMLElement | null>(null)
const sizes = ref<PageSize[]>([])
const fitWidth = ref(0)
const zoom = ref(1)
const doc = shallowRef<any>(null)

let lib: any = null
let task: any = null
let disposed = false
let resizeObserver: ResizeObserver | null = null
let pageObserver: IntersectionObserver | null = null
let redrawTimer: ReturnType<typeof setTimeout> | null = null
const pageEls: (HTMLElement | null)[] = []
const near = new Set<number>()
const drawings = new Map<number, { width: number; cancel: () => void }>()

const targetIndex = computed(() => Math.min(Math.max((props.targetPage || 1) - 1, 0), Math.max(sizes.value.length - 1, 0)))

const frameHeight = computed(() => {
  const size = sizes.value[targetIndex.value]
  if (!size || !fitWidth.value) return `${props.maxHeight}px`
  const narrow = fitWidth.value < NARROW_PX && props.maxHeight >= 440
  const limit = narrow ? Math.max(props.maxHeight, window.innerHeight * 0.7) : props.maxHeight
  // +2 for the border. A floor leaves room for the zoom buttons.
  return `${Math.round(Math.max(120, Math.min(fitWidth.value * size.height / size.width + 2, limit)))}px`
})

function setPageEl(i: number, el: HTMLElement | null) {
  pageEls[i] = el
}

function pageStyle(size: PageSize) {
  const width = fitWidth.value * zoom.value
  return {
    width: `${width}px`,
    height: `${width * size.height / size.width}px`,
    '--scale-factor': String(width / size.width),
  }
}

function clearPage(i: number) {
  drawings.get(i)?.cancel()
  drawings.delete(i)
  pageEls[i]?.replaceChildren()
}

async function drawPage(i: number) {
  const pdf = doc.value
  const width = fitWidth.value * zoom.value
  if (!pdf || !width || drawings.get(i)?.width === width) return
  drawings.get(i)?.cancel()

  let cancelled = false
  let render: any = null
  let text: any = null
  const entry = { width, cancel: () => { cancelled = true; render?.cancel(); text?.cancel() } }
  drawings.set(i, entry)

  try {
    const page = await pdf.getPage(i + 1)
    if (cancelled) return
    const base = page.getViewport({ scale: 1 })
    const known = sizes.value[i]
    if (known && (known.width !== base.width || known.height !== base.height)) {
      sizes.value[i] = { width: base.width, height: base.height }
    }
    const viewport = page.getViewport({ scale: width / base.width })
    const ratio = pdfPixelRatio(viewport.width, viewport.height, window.devicePixelRatio)

    // Drawn off screen and swapped in, so zooming never flashes a blank page.
    const canvas = document.createElement('canvas')
    canvas.className = 'pdf-canvas'
    canvas.width = Math.max(1, Math.floor(viewport.width * ratio))
    canvas.height = Math.max(1, Math.floor(viewport.height * ratio))
    render = page.render({
      canvasContext: canvas.getContext('2d'),
      viewport,
      transform: [ratio, 0, 0, ratio, 0, 0],
    })
    await render.promise
    if (cancelled) return

    // The page's text, transparent over the drawing: selectable, and readable
    // by a screen reader.
    const textLayer = document.createElement('div')
    textLayer.className = 'pdf-text'
    pageEls[i]?.replaceChildren(canvas, textLayer)
    const content = await page.getTextContent()
    if (cancelled) return
    text = lib.renderTextLayer({ textContentSource: content, container: textLayer, viewport })
    await text.promise
  } catch (e) {
    if (!cancelled) console.warn('[PdfViewer] page could not be drawn', i + 1, e)
  }
}

function drawNear() {
  near.forEach((i) => { void drawPage(i) })
}

function scheduleRedraw() {
  if (redrawTimer) clearTimeout(redrawTimer)
  redrawTimer = setTimeout(drawNear, 120)
}

function observePages() {
  pageObserver?.disconnect()
  near.clear()
  pageObserver = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      const i = Number((entry.target as HTMLElement).dataset.index)
      if (entry.isIntersecting) { near.add(i); void drawPage(i) }
      else { near.delete(i); clearPage(i) }
    }
  }, { root: scrollEl.value, rootMargin: '50% 0px' })
  pageEls.forEach((el) => { if (el) pageObserver!.observe(el) })
}

function scrollToTarget() {
  const el = pageEls[targetIndex.value]
  if (el && scrollEl.value) scrollEl.value.scrollTop = targetIndex.value ? el.offsetTop : 0
}

/** Zoom around the middle of what is on screen. */
async function setZoom(next: number) {
  const el = scrollEl.value
  if (!el || next === zoom.value) return
  const x = (el.scrollLeft + el.clientWidth / 2) / el.scrollWidth
  const y = (el.scrollTop + el.clientHeight / 2) / el.scrollHeight
  zoom.value = next
  await nextTick()
  el.scrollLeft = x * el.scrollWidth - el.clientWidth / 2
  el.scrollTop = y * el.scrollHeight - el.clientHeight / 2
  scheduleRedraw()
}

function measure() {
  // 0 while the chat is hidden behind another tab: keep the last real width.
  const width = scrollEl.value?.clientWidth || 0
  if (!width || width === fitWidth.value) return
  fitWidth.value = width
  scheduleRedraw()
}

function close() {
  pageObserver?.disconnect()
  pageObserver = null
  drawings.forEach((d) => d.cancel())
  drawings.clear()
  near.clear()
  task?.destroy()
  task = null
  doc.value = null
}

async function open() {
  try {
    const response = await fetch(props.src)
    if (!response.ok) throw new Error(`file responded ${response.status}`)
    const bytes = new Uint8Array(await response.arrayBuffer())
    if (disposed) return
    const opened = await openPdf(bytes)
    if (disposed) { opened.task.destroy(); return }
    lib = opened.lib
    task = opened.task
    const pdf = await task.promise
    const count = pdf.numPages
    const measured = await Promise.all(
      Array.from({ length: count > MEASURE_ALL_LIMIT ? 1 : count }, async (_, i) => {
        const { width, height } = (await pdf.getPage(i + 1)).getViewport({ scale: 1 })
        return { width, height }
      }),
    )
    if (disposed) return
    doc.value = pdf
    sizes.value = Array.from({ length: count }, (_, i) => ({ ...(measured[i] || measured[0]) }))
    measure()
    await nextTick()
    if (disposed) return
    scrollToTarget()
    observePages()
  } catch (e) {
    if (disposed) return
    console.warn('[PdfViewer] falling back to the browser viewer', e)
    close()
    emit('failed')
  }
}

onMounted(() => {
  if (scrollEl.value) {
    resizeObserver = new ResizeObserver(measure)
    resizeObserver.observe(scrollEl.value)
  }
  measure()
  void open()
})

onBeforeUnmount(() => {
  disposed = true
  resizeObserver?.disconnect()
  if (redrawTimer) clearTimeout(redrawTimer)
  close()
})

// `src` is read once. Its token is re-minted hourly for the browser viewer's
// sake; the document here is already in memory, and reopening it would throw
// away the reader's place. A different file is a different `key` at the host.
watch(targetIndex, () => { void nextTick(scrollToTarget) })
</script>

<style scoped>
.pdf-page { overflow: hidden; }
.pdf-page :deep(.pdf-canvas) { display: block; width: 100%; height: 100%; }
/* pdf.js positions each run of text itself, from --scale-factor on the page. */
.pdf-page :deep(.pdf-text) {
  position: absolute;
  inset: 0;
  overflow: hidden;
  line-height: 1;
  text-align: initial;
  text-size-adjust: none;
  -webkit-text-size-adjust: none;
  forced-color-adjust: none;
  transform-origin: 0 0;
}
.pdf-page :deep(.pdf-text[data-main-rotation="90"]) { transform: rotate(90deg) translateY(-100%); }
.pdf-page :deep(.pdf-text[data-main-rotation="180"]) { transform: rotate(180deg) translate(-100%, -100%); }
.pdf-page :deep(.pdf-text[data-main-rotation="270"]) { transform: rotate(270deg) translateX(-100%); }
.pdf-page :deep(.pdf-text span),
.pdf-page :deep(.pdf-text br) {
  position: absolute;
  color: transparent;
  white-space: pre;
  cursor: text;
  transform-origin: 0% 0%;
}
.pdf-page :deep(.pdf-text ::selection) { background: rgb(0 100 255 / 0.25); }
</style>
