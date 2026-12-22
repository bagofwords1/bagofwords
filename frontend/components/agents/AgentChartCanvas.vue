<template>
  <div ref="host" class="chart-canvas absolute inset-0 touch-none select-none overflow-hidden outline-none" :class="panning ? 'cursor-grabbing' : 'cursor-grab'"
    data-testid="agent-chart" @pointerdown="down" @pointermove="move" @pointerup="up" @pointercancel="up" @wheel.prevent="wheel"
    @click.capture="swallowClick" @click.self="$emit('select', null)" @scroll="pinScroll" @keydown="keyboard">
    <div ref="layer" class="absolute left-0 top-0 origin-top-left" dir="ltr" role="tree" :aria-label="t('agentChart.mapLabel')">
      <svg class="pointer-events-none absolute left-0 top-0 overflow-visible" width="1" height="1" aria-hidden="true">
        <path v-for="link in links" :key="link.id" :ref="el => bind(linkEls, link.id, el)" class="chart-link" pathLength="1" />
        <path v-for="(link, i) in litLinks" :key="link.id" :ref="el => bind(litEls, link.id, el)" class="chart-link chart-link-lit" pathLength="1"
          :style="{ animationDelay: i * 70 + 'ms' }" />
      </svg>
      <div v-for="item in nodes" :key="item.id" :ref="el => bind(nodeEls, item.id, el)" class="absolute left-0 top-0"
        :data-node="item.id" :dir="rtl ? 'rtl' : 'ltr'" :style="{ width: item.w + 'px', height: item.h + 'px', zIndex: 100 - item.node.depth }">
        <button v-if="item.kind === 'more'" type="button" class="flex h-full w-full items-center justify-center gap-1.5 rounded-lg border border-dashed border-line-strong bg-surface-subtle text-xs text-ink-muted transition-colors hover:bg-surface-muted hover:text-ink"
          :class="matches && 'opacity-30'" data-testid="chart-more" @click="anchor = item.node.id; $emit('full', item.node.id)">
          <UIcon :name="item.hidden ? 'i-heroicons-plus' : 'i-heroicons-minus'" class="size-3" />
          {{ item.hidden ? t('agentChart.showMore', { n: item.hidden }) : t('agentChart.showLess') }}
        </button>
        <div v-else class="chart-node group absolute inset-0 cursor-pointer rounded-xl" :class="{ 'chart-node-dim': matches && !matches.has(item.id) && !trail.has(item.id) }"
          role="treeitem" :tabindex="item.id === tabStop ? 0 : -1" :aria-label="`${item.node.name}, ${item.node.kind === 'agent' ? t('agentChart.agent') : chartSummary(item.node, t)}${access[item.id] ? ', ' + audienceLabel(access[item.id]!, t).title : ''}`"
          :aria-level="item.node.depth + 1" :aria-selected="marked === item.id" :aria-expanded="item.kind === 'folder' || item.kind === 'group' ? isOpen(item.id) : undefined"
          @click="pick(item.id)"
          @pointerenter="hovered = item.id" @pointerleave="hovered = null" @focus="focused = item.id; reveal([item.id])">
          <AgentChartCard :node="item.node" :open="isOpen(item.id)" :top="item.id === root.id" :selected="marked === item.id" :matched="!!matches?.has(item.id)" :far="far" :root-icon="rootIcon" :access="access[item.id]" @toggle="toggle(item.id)" />
          <!-- Sits where the chart grows from: on the card's lower edge. -->
          <button v-if="addable(item.node)" type="button" tabindex="-1" class="chart-add" :class="[(marked === item.id || isBare(item.node)) && 'chart-add-on', isBare(item.node) && 'chart-add-named']"
            data-testid="chart-add" :title="t('agentChart.addTo', { name: item.node.name })" :aria-label="t('agentChart.addTo', { name: item.node.name })" @click.stop="add(item.node, $event)">
            <UIcon name="i-heroicons-plus" class="size-3.5" /><span v-if="isBare(item.node)">{{ t('agentChart.add') }}</span>
          </button>
        </div>
      </div>
    </div>

    <div class="absolute bottom-4 start-4 flex cursor-default items-center gap-0.5 rounded-lg border border-line bg-surface-elevated p-1 shadow-md" @pointerdown.stop @click.stop>
      <UButton color="gray" variant="ghost" size="xs" icon="i-heroicons-minus" :title="t('agentChart.zoomOut')" :aria-label="t('agentChart.zoomOut')" @click="zoomBy(1 / 1.3)" />
      <span ref="zoomLabel" class="nums w-10 text-center text-2xs text-ink-muted">100%</span>
      <UButton color="gray" variant="ghost" size="xs" icon="i-heroicons-plus" :title="t('agentChart.zoomIn')" :aria-label="t('agentChart.zoomIn')" @click="zoomBy(1.3)" />
      <span class="mx-1 h-4 border-s border-line" />
      <UButton color="gray" variant="ghost" size="xs" icon="i-heroicons-arrows-pointing-out" :title="t('agentChart.fit')" :aria-label="t('agentChart.fit')" data-testid="chart-fit" @click="fit()" />
      <slot name="controls" />
    </div>
  </div>
</template>

<script setup lang="ts">
import { CARD, OPENING_ZOOM, ROOT_ID, chartLinkPath, chartPath, chartSummary, layoutAgentChart, type ChartLink, type ChartNode, type PlacedNode } from '~/utils/agentChart'
import { audienceLabel, type Audience } from '~/utils/accessShare'
import AgentChartCard from './AgentChartCard.vue'

const props = defineProps<{
  root: ChartNode; byId: Map<string, ChartNode>; open: Set<string>; full: Set<string>
  selected: string | null; matches: Set<string> | null; current: string | null; rootIcon?: string | null
  /** Pixels covered by the details panel at the inline end. */
  panelInset: number
  /** Who can use each card, by card id. */
  access: Record<string, Audience>
  /** Whether the reader can create something in a folder, or at the root. */
  addable: (node: ChartNode) => boolean
}>()
const emit = defineEmits<{ toggle: [id: string]; full: [id: string]; select: [id: string | null]; enter: [id: string]; up: []; add: [node: ChartNode, at: { x: number; y: number }] }>()
const { t, locale } = useI18n()

const DURATION = 520
const MIN_ZOOM = 0.12, MAX_ZOOM = 2
const PAD = { x: 40, top: 68, bottom: 76 }
const ease = (p: number) => 1 - (1 - p) ** 4

const host = ref<HTMLDivElement>(), layer = ref<HTMLDivElement>()
// Element registries and motion state stay out of Vue's reactivity: an
// animation frame writes transforms and path data straight to the DOM.
const nodeEls = new Map<string, HTMLElement>(), linkEls = new Map<string, SVGPathElement>(), litEls = new Map<string, SVGPathElement>()
function bind(map: Map<string, any>, id: string, el: any) { el ? map.set(id, el) : map.delete(id) }

type Point = { x: number; y: number; o: number }
type Motion = Point & { w: number; h: number; from: Point; to: Point; start: number; leaving: boolean }
const motion = new Map<string, Motion>()
const nodes = shallowRef<PlacedNode[]>([]), links = shallowRef<ChartLink[]>([])
const rtl = computed(() => { locale.value; return document.documentElement.dir === 'rtl' })
let reduced = false

const layout = computed(() => {
  const next = layoutAgentChart(props.root, props.open, props.full)
  return rtl.value ? { ...next, nodes: next.nodes.map(n => ({ ...n, x: -n.x - n.w })) } : next
})

// ── Camera ──────────────────────────────────────────────────────────────
type Camera = { x: number; y: number; k: number }
const camera: Camera = { x: 0, y: 0, k: 1 }
let flight: { from: Camera; to: Camera; start: number; duration: number } | null = null
const zoomLabel = ref<HTMLElement>()
/** Zoomed out too far for small print: cards drop to a large name only. */
const far = ref(false)
const size = { w: 0, h: 0 }
let touched = false // the reader has moved the camera: stop refitting on resize

function fly(to: Camera, duration = DURATION) {
  if (reduced || !duration) { Object.assign(camera, to); flight = null }
  else flight = { from: { ...camera }, to, start: performance.now(), duration }
  run()
}
/** Screen area not covered by the details panel or the controls. */
function safeArea() {
  const left = PAD.x + (rtl.value ? props.panelInset : 0), right = size.w - PAD.x - (rtl.value ? 0 : props.panelInset)
  return { left, right, top: PAD.top, bottom: size.h - PAD.bottom }
}
function bounds(ids?: Set<string>) {
  const box = { left: Infinity, right: -Infinity, top: Infinity, bottom: -Infinity }
  for (const n of layout.value.nodes) {
    if (ids && !ids.has(n.id)) continue
    box.left = Math.min(box.left, n.x); box.right = Math.max(box.right, n.x + n.w)
    box.top = Math.min(box.top, n.y); box.bottom = Math.max(box.bottom, n.y + n.h)
  }
  return box
}
function fit(floor = MIN_ZOOM, duration = DURATION) {
  if (!size.w || !size.h) return
  const box = bounds(), area = safeArea()
  const w = box.right - box.left, h = box.bottom - box.top
  const k = Math.max(floor, Math.min(1, (area.right - area.left) / w, (area.bottom - area.top) / h))
  // Too wide even at the floor: open on the root rather than on the middle.
  const cx = w * k > area.right - area.left + 1 ? 0 : (box.left + box.right) / 2
  const slack = Math.max(0, area.bottom - area.top - h * k) / 2
  fly({ k, x: (area.left + area.right) / 2 - cx * k, y: area.top + Math.min(slack, 64) - box.top * k }, duration)
}
/** Pan just enough to bring `ids` into view, starting from `base`. */
function reveal(ids: Iterable<string>, base: Camera = flight?.to || camera) {
  const set = new Set(ids), box = bounds(set), area = safeArea()
  if (box.left === Infinity) return
  const to = { ...base }, k = base.k
  const shift = (lo: number, hi: number, min: number, max: number) => hi - lo > max - min || lo < min ? min - lo : hi > max ? max - hi : 0
  if ((box.right - box.left) * k > area.right - area.left) {
    // Wider than the screen: center on its first card, the parent.
    const lead = layout.value.nodes.find(n => set.has(n.id))!
    to.x = (area.left + area.right) / 2 - (lead.x + lead.w / 2) * k
  } else to.x += shift(box.left * k + base.x, box.right * k + base.x, area.left, area.right)
  to.y += shift(box.top * k + base.y, box.bottom * k + base.y, area.top, area.bottom)
  if (to.x !== camera.x || to.y !== camera.y || to.k !== camera.k) fly(to)
}
/** Center one card at a readable size. */
function focusOn(id: string) {
  const n = layout.value.nodes.find(n => n.id === id)
  if (!n) return
  const area = safeArea(), k = Math.max(flight?.to.k ?? camera.k, 0.85)
  touched = true
  fly({ k, x: (area.left + area.right) / 2 - (n.x + n.w / 2) * k, y: (area.top + area.bottom) / 2 - (n.y + n.h / 2) * k })
}
function zoomAt(k: number, px: number, py: number, duration = 0) {
  touched = true
  const base = flight?.to || camera
  const next = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, k)), ratio = next / base.k
  fly({ k: next, x: px - (px - base.x) * ratio, y: py - (py - base.y) * ratio }, duration)
}
function zoomBy(factor: number) {
  const area = safeArea()
  zoomAt((flight?.to.k ?? camera.k) * factor, (area.left + area.right) / 2, size.h / 2, 240)
}

// ── Layout changes ──────────────────────────────────────────────────────
// The card that must not move on screen while the chart rearranges around it.
let anchor: string | null = null
/** The card the chart was last drawn from. */
let top: string | null = null
function nearest(id: string | null, map: Map<string, unknown>) {
  let node = id ? props.byId.get(id) : undefined
  while (node && !map.has(node.id)) node = node.parent ? props.byId.get(node.parent) : undefined
  return node?.id
}
function apply() {
  const next = layout.value, now = performance.now(), first = !motion.size
  const target = new Map(next.nodes.map(n => [n.id, n]))
  const stepped = !first && top !== props.root.id
  if (stepped) {
    // Stepping in or out of a folder: put the old picture into the new one's
    // coordinates around the card they share, so nothing jumps and the camera
    // glides from one to the other.
    const shared = [props.root.id, top!].find(id => target.has(id) && motion.has(id) && !motion.get(id)!.leaving)
    if (shared) {
      const at = motion.get(shared)!, to = target.get(shared)!
      const dx = to.x - at.x, dy = to.y - at.y
      for (const m of motion.values()) for (const p of [m, m.from, m.to]) { p.x += dx; p.y += dy }
      camera.x -= dx * camera.k
      camera.y -= dy * camera.k
      flight = null
    }
  }
  const left = top
  top = props.root.id
  // Cards enter from, and leave into, the closest card that stays on screen.
  const tuck = (at: { x: number; y: number; w: number; h: number }, w: number, h: number) => ({ x: at.x + (at.w - w) / 2, y: at.y + at.h - h - 4, o: 0 })
  const before = new Map([...motion].filter(([, m]) => !m.leaving).map(([id, m]) => [id, { ...m }]))
  const anchored = anchor ? motion.get(anchor) : undefined
  const pinned = anchored && { x: anchored.x * camera.k + camera.x, y: anchored.y * camera.k + camera.y, id: anchor! }

  for (const n of next.nodes) {
    const to = { x: n.x, y: n.y, o: 1 }
    const known = motion.get(n.id)
    if (known) { Object.assign(known, { from: { x: known.x, y: known.y, o: known.o }, to, start: now, leaving: false, w: n.w, h: n.h }); continue }
    const origin = before.get(nearest(n.kind === 'more' ? n.node.id : n.node.parent, before) || '')
    const from = origin ? tuck(origin, n.w, n.h) : { x: n.x, y: n.y - 20, o: 0 }
    motion.set(n.id, { ...from, from, to, w: n.w, h: n.h, leaving: false, start: now + (first ? n.node.depth * 110 + (n.kind === 'agent' ? 60 : 0) : 0) })
  }
  const leavers: PlacedNode[] = []
  for (const n of nodes.value) {
    if (target.has(n.id)) continue
    const m = motion.get(n.id)
    const home = m && target.get(nearest(n.kind === 'more' ? n.node.id : n.node.parent, target) || '')
    if (!m) continue
    // With no card left to return to, it fades where it stands.
    if (!m.leaving) Object.assign(m, { from: { x: m.x, y: m.y, o: m.o }, to: home ? tuck(home, n.w, n.h) : { x: m.x, y: m.y, o: 0 }, start: now, leaving: true })
    leavers.push(n)
  }
  const ids = new Set(next.links.map(l => l.id))
  links.value = [...next.links, ...links.value.filter(l => !ids.has(l.id) && motion.has(l.from) && motion.has(l.to))]
  nodes.value = [...next.nodes, ...leavers]

  if (first) {
    fit(OPENING_ZOOM, 0)
    // Opened from a link: the card the pane is about may be off to the side.
    if (props.selected) reveal([props.selected])
  }
  else if (stepped) {
    touched = false
    fit(OPENING_ZOOM)
    // Going up, the folder just left stays in sight.
    if (left && target.has(left)) reveal([left])
  }
  else if (pinned && target.has(pinned.id)) {
    const at = target.get(pinned.id)!, k = camera.k
    const base = { k, x: pinned.x - at.x * k, y: pinned.y - at.y * k }
    flight = null
    fly(base)
    if (props.open.has(pinned.id)) reveal(next.nodes.filter(n => chartPath(props.byId, n.node.id).includes(pinned.id)).map(n => n.id), base)
  }
  anchor = null
  run()
}
const isOpen = (id: string) => id === props.root.id || props.open.has(id)
const canEnter = (node: ChartNode) => node.kind === 'folder' && node.id !== props.root.id && node.folders.length + node.agents.length > 0
function toggle(id: string) { anchor = id; touched = true; emit('toggle', id) }
const marked = computed(() => props.selected)
function pick(id: string) {
  if (id === ROOT_ID) { emit('select', null); fit() }
  else if (props.byId.get(id)?.kind === 'group') toggle(id)
  else emit('select', id)
}
const isBare = (node: ChartNode) => node.kind === 'folder' && !node.folders.length && !node.agents.length
function add(node: ChartNode, e: MouseEvent) {
  const button = (e.currentTarget as HTMLElement).getBoundingClientRect(), box = host.value!.getBoundingClientRect()
  emit('add', node, { x: button.left + button.width / 2 - box.left, y: button.bottom - box.top })
}

// ── Frame loop: runs only while something moves ─────────────────────────
let frame = 0
function run() { if (!frame) frame = requestAnimationFrame(tick) }
function tick() {
  frame = 0
  if (draw()) run()
}
function draw(): boolean {
  const now = performance.now()
  let busy = false
  if (flight) {
    const p = Math.min(1, Math.max(0, now - flight.start) / flight.duration), e = ease(p)
    for (const key of ['x', 'y', 'k'] as const) camera[key] = flight.from[key] + (flight.to[key] - flight.from[key]) * e
    if (p < 1) busy = true; else flight = null
  }
  const gone = new Set<string>()
  for (const [id, m] of motion) {
    const p = reduced ? 1 : Math.min(1, Math.max(0, now - m.start) / (m.leaving ? DURATION * 0.7 : DURATION)), e = ease(p)
    m.x = m.from.x + (m.to.x - m.from.x) * e
    m.y = m.from.y + (m.to.y - m.from.y) * e
    m.o = m.from.o + (m.to.o - m.from.o) * e
    if (p < 1) busy = true
    else if (m.leaving) { gone.add(id); continue }
    const el = nodeEls.get(id)
    if (!el) continue
    el.style.transform = `translate(${m.x}px, ${m.y}px)`
    el.style.opacity = String(m.o)
    el.style.pointerEvents = m.leaving ? 'none' : ''
  }
  for (const link of links.value) {
    const from = motion.get(link.from), to = motion.get(link.to)
    if (!from || !to) continue
    const d = chartLinkPath(from, to, link.kind, link.lone, rtl.value)
    const el = linkEls.get(link.id)
    if (el) {
      el.setAttribute('d', d)
      // The line draws itself toward the card as the card arrives.
      el.style.strokeDasharray = to.o < 1 ? '1' : 'none'
      el.style.strokeDashoffset = String(1 - to.o)
      el.style.opacity = String(from.o)
    }
    const lit = litEls.get(link.id)
    if (lit) { lit.setAttribute('d', d); lit.style.opacity = String(from.o) }
  }
  const x = Math.round(camera.x), y = Math.round(camera.y)
  if (layer.value) layer.value.style.transform = `translate(${x}px, ${y}px) scale(${camera.k})`
  // The dot grid is the canvas background, so it moves with the camera.
  const step = 24 * camera.k * (camera.k < 0.5 ? 2 : 1)
  host.value?.style.setProperty('--grid', `${step}px`)
  host.value?.style.setProperty('--grid-at', `${x}px ${y}px`)
  if (zoomLabel.value) zoomLabel.value.textContent = `${Math.round(camera.k * 100)}%`
  far.value = camera.k < 0.5
  if (gone.size) {
    gone.forEach(id => motion.delete(id))
    nodes.value = nodes.value.filter(n => !gone.has(n.id))
    links.value = links.value.filter(l => !gone.has(l.to) && !gone.has(l.from))
  }
  return busy
}

// ── Lineage: the path from the root to the card in question ─────────────
const hovered = ref<string | null>(null), focused = ref<string | null>(null)
const litLinks = computed(() => {
  const id = hovered.value || props.current || marked.value
  if (!id || id === ROOT_ID) return []
  const path = chartPath(props.byId, id)
  return path.slice(1).map(to => links.value.find(l => l.to === to)).filter((l): l is ChartLink => !!l)
})
/** Cards that stay readable while a search dims the rest. */
const trail = computed(() => new Set([ROOT_ID, ...(props.current ? chartPath(props.byId, props.current) : [])]))
const tabStop = computed(() => [focused.value, props.selected].find(id => id && nodes.value.some(n => n.id === id)) || props.root.id)

watch(layout, apply)
// Newly rendered cards and lines get their geometry before the first paint.
watch([nodes, links, litLinks], () => { draw(); run() }, { flush: 'post' })
watch(() => props.selected, id => { if (id) nextTick(() => reveal([id])) })
// The pane is gone: take the room back, unless the reader framed the view.
watch(() => props.panelInset, inset => {
  if (!inset && !touched) fit(OPENING_ZOOM)
  else if (inset && props.selected) reveal([props.selected])
})

// ── Pointer, wheel and keyboard ─────────────────────────────────────────
const pointers = new Map<number, { x: number; y: number }>()
const panning = ref(false)
let grab: { x: number; y: number; cx: number; cy: number } | null = null
let pinch = 0
let suppressClick = false
function at(e: PointerEvent | WheelEvent) { const r = host.value!.getBoundingClientRect(); return { x: e.clientX - r.left, y: e.clientY - r.top } }
function down(e: PointerEvent) {
  if (e.pointerType === 'mouse' && e.button !== 0) return
  suppressClick = false
  pointers.set(e.pointerId, at(e))
  const p = at(e)
  grab = pointers.size === 1 ? { ...p, cx: camera.x, cy: camera.y } : null
  pinch = 0
}
function move(e: PointerEvent) {
  if (!pointers.has(e.pointerId)) return
  const p = at(e)
  pointers.set(e.pointerId, p)
  if (pointers.size === 2) {
    const [a, b] = [...pointers.values()] as [{ x: number; y: number }, { x: number; y: number }]
    const distance = Math.hypot(a.x - b.x, a.y - b.y)
    if (pinch) zoomAt(camera.k * distance / pinch, (a.x + b.x) / 2, (a.y + b.y) / 2)
    pinch = distance
    suppressClick = true
    return
  }
  if (!grab) return
  // Dragging works from anywhere, cards included; a small move stays a click.
  if (!panning.value) {
    if (Math.hypot(p.x - grab.x, p.y - grab.y) < 5) return
    panning.value = suppressClick = touched = true
    host.value!.setPointerCapture(e.pointerId)
  }
  flight = null
  camera.x = grab.cx + p.x - grab.x
  camera.y = grab.cy + p.y - grab.y
  run()
}
function up(e: PointerEvent) {
  pointers.delete(e.pointerId)
  panning.value = false
  grab = null
  pinch = 0
  // The click that ends a drag fires right after this; nothing later should be lost.
  setTimeout(() => { suppressClick = false })
}
function swallowClick(e: MouseEvent) {
  if (!suppressClick) return
  e.stopPropagation()
}
function wheel(e: WheelEvent) {
  const p = at(e)
  const delta = e.deltaY * (e.deltaMode === 1 ? 16 : 1)
  zoomAt(camera.k * Math.exp(-delta * (e.ctrlKey ? 0.01 : 0.0015)), p.x, p.y)
}
// Focusing an off-screen card makes the browser scroll the clipped canvas; the
// camera is what moves here.
function pinScroll() { host.value!.scrollTop = 0; host.value!.scrollLeft = 0 }

const ARROWS: Record<string, [number, number]> = { ArrowUp: [0, -1], ArrowDown: [0, 1], ArrowLeft: [-1, 0], ArrowRight: [1, 0] }
function keyboard(e: KeyboardEvent) {
  if (e.metaKey || e.ctrlKey) return
  const id = (e.target as HTMLElement).closest('[role=treeitem]')?.closest<HTMLElement>('[data-node]')?.dataset.node
  if (e.altKey) {
    if (e.key === 'ArrowUp') emit('up')
    else if (e.key === 'ArrowDown' && id && canEnter(props.byId.get(id)!)) emit('enter', id)
    else return
  } else if (e.key === 'Escape') emit('select', null)
  else if (e.key === '+' || e.key === '=') zoomBy(1.3)
  else if (e.key === '-') zoomBy(1 / 1.3)
  else if (e.key === '0') fit()
  else if (id && e.key === 'Enter') pick(id)
  else if (id && e.key === ' ') canEnter(props.byId.get(id)!) ? toggle(id) : pick(id)
  else if (id && ARROWS[e.key]) step(id, ARROWS[e.key]!)
  else return
  e.preventDefault()
}
/**
 * Up and down follow the structure (along a stack, then to the parent or into
 * the first child); left and right move to the closest card on the same row.
 */
function step(id: string, [dx, dy]: [number, number]) {
  const cards = layout.value.nodes.filter(n => n.kind !== 'more')
  const current = cards.find(n => n.id === id)
  if (!current) return
  const closest = (list: PlacedNode[], distance: (n: PlacedNode) => number) => list.sort((a, b) => distance(a) - distance(b))[0]
  let next: PlacedNode | undefined
  if (dx) {
    const along = (n: PlacedNode) => (n.x + n.w / 2 - current.x - current.w / 2) * dx
    const across = (n: PlacedNode) => Math.abs(n.y + n.h / 2 - current.y - current.h / 2)
    next = closest(cards.filter(n => along(n) > 0 && across(n) < CARD.agent.h / 2), along)
  } else {
    const along = (n: PlacedNode) => (n.y - current.y) * dy
    next = closest(cards.filter(n => n.node.parent === current.node.parent && n.x === current.x && along(n) > 0), along)
      || cards.find(n => dy < 0 ? n.id === current.node.parent : n.node.parent === id)
  }
  if (next) nodeEls.get(next.id)?.querySelector<HTMLElement>('[role=treeitem]')?.focus({ preventScroll: true })
}

let observer: ResizeObserver | undefined, motionQuery: MediaQueryList | undefined
const readMotion = () => { reduced = !!motionQuery?.matches }
onMounted(() => {
  motionQuery = matchMedia('(prefers-reduced-motion: reduce)')
  readMotion()
  motionQuery.addEventListener('change', readMotion)
  size.w = host.value!.clientWidth; size.h = host.value!.clientHeight
  apply()
  observer = new ResizeObserver(() => {
    if (host.value!.clientWidth === size.w && host.value!.clientHeight === size.h) return
    size.w = host.value!.clientWidth; size.h = host.value!.clientHeight
    if (touched) return
    fit(OPENING_ZOOM, 0)
    if (props.selected) reveal([props.selected])
  })
  observer.observe(host.value!)
})
onBeforeUnmount(() => {
  observer?.disconnect()
  motionQuery?.removeEventListener('change', readMotion)
  cancelAnimationFrame(frame)
})
/** Whether a card is on the chart now, not tucked into a closed folder or stack. */
const has = (id: string) => layout.value.nodes.some(n => n.id === id)
defineExpose({ fit, focusOn, has })
</script>

<style scoped>
.chart-canvas {
  background-color: rgb(var(--bow-bg-subtle-rgb));
  background-image: radial-gradient(circle at 1px 1px, rgb(var(--bow-line-strong-rgb) / 0.55) 1px, transparent 0);
  background-size: var(--grid, 24px) var(--grid, 24px);
  background-position: var(--grid-at, 0 0);
}
.chart-link { fill: none; stroke: rgb(var(--bow-line-strong-rgb)); stroke-width: 1.5; stroke-linecap: round; }
.chart-link-lit { stroke: rgb(var(--bow-accent-500)); stroke-width: 2; stroke-dasharray: 1; animation: chart-trace 320ms var(--bow-ease-out) both; }
@keyframes chart-trace { from { stroke-dashoffset: 1; } to { stroke-dashoffset: 0; } }
.chart-node { transition: opacity var(--bow-duration-slow) var(--bow-ease); }
.chart-add {
  position: absolute; bottom: -12px; left: 50%; display: flex; align-items: center; justify-content: center; gap: 3px; min-width: 24px; height: 24px; border-radius: 9999px;
  font-size: var(--bow-text-2xs, 11px); white-space: nowrap;
  color: rgb(var(--bow-ink-muted-rgb)); background: rgb(var(--bow-bg-elevated-rgb)); border: 1px solid rgb(var(--bow-line-strong-rgb)); box-shadow: var(--bow-shadow-sm);
  opacity: 0; transform: translate(-50%, -4px) scale(0.85); pointer-events: none;
  transition: opacity var(--bow-duration-base) var(--bow-ease-out), transform var(--bow-duration-base) var(--bow-ease-out), color var(--bow-duration-base), background var(--bow-duration-base);
}
.chart-add-named { bottom: -18px; padding-inline: 7px 10px; }
.group:hover > .chart-add, .group:focus-visible > .chart-add, .chart-add-on { opacity: 1; transform: translate(-50%, 0); pointer-events: auto; }
.chart-add:hover { color: #fff; background: rgb(var(--bow-accent-600)); border-color: transparent; }
.chart-node-dim { opacity: 0.3; }
.chart-node:focus-visible { outline: 2px solid rgb(var(--bow-accent-500)); outline-offset: 3px; }
@media (prefers-reduced-motion: reduce) { .chart-link-lit { animation: none; } .chart-node { transition: none; } }
</style>
