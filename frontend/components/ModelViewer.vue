<template>
  <div
    ref="frameEl"
    class="relative w-full overflow-hidden rounded-lg border border-line bg-surface-muted"
    :style="fill ? undefined : { height: `${height}px` }"
    data-testid="model-viewer"
    :data-state="state"
  >
    <canvas
      :key="canvasKey"
      ref="canvasEl"
      class="block h-full w-full cursor-grab touch-none active:cursor-grabbing focus-visible:outline focus-visible:outline-1 focus-visible:outline-blue-500"
      :class="{ invisible: state !== 'ready' }"
      tabindex="0"
      role="img"
      :aria-label="$t('filePreview.modelLabel', { name: name || $t('filePreview.document') })"
      @keydown="onKey"
    />

    <div v-if="state === 'loading'" class="absolute inset-0 flex items-center justify-center">
      <Spinner class="h-4 w-4 text-ink-muted" />
    </div>
    <div v-else-if="state === 'failed'" class="absolute inset-0 flex items-center justify-center px-4 text-center text-xs text-ink-muted" data-testid="model-viewer-failed">
      {{ $t('filePreview.modelFailed') }}
    </div>

    <template v-else>
      <div v-if="size" dir="ltr" class="pointer-events-none absolute bottom-2 left-2 rounded-md bg-surface-elevated/90 px-1.5 py-1 text-2xs text-ink-2 nums" data-testid="model-viewer-size">
        {{ size }}
      </div>
      <div dir="ltr" class="absolute bottom-2 right-2 z-10 flex items-center rounded-md border border-line bg-surface-elevated text-ink-2 shadow-sm" role="group" :aria-label="$t('filePreview.zoom')">
        <button v-for="b in buttons" :key="b.id" type="button" class="flex h-8 w-8 items-center justify-center rounded-md hover:text-ink"
                :title="b.label" :aria-label="b.label" :data-testid="`model-${b.id}`" @click="b.run">
          <Icon :name="b.icon" class="h-4 w-4" />
        </button>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
/**
 * A STEP file as a 3D model the reader can turn, drawn from the GLB the server
 * converts it to. three.js loads only when a model is first shown.
 *
 * Draws on demand (a turn, a resize), never in a loop: a conversation can hold
 * many of these and an idle one must cost nothing. A browser keeps only about
 * sixteen WebGL contexts alive, so one that is scrolled far away gives its
 * context back and is drawn again when it returns.
 */
import Spinner from '~/components/Spinner.vue'

const props = withDefaults(defineProps<{
  /** URL of a GLB; a blob: URL, since the endpoints need an auth header. */
  src: string
  name?: string | null
  /** Fill the parent's height instead of `height`. */
  fill?: boolean
  height?: number
}>(), { name: '', fill: false, height: 260 })
const emit = defineEmits<{ (e: 'failed'): void }>()

const { t } = useI18n()
const frameEl = ref<HTMLElement | null>(null)
const canvasEl = ref<HTMLCanvasElement | null>(null)
const state = ref<'loading' | 'ready' | 'failed'>('loading')
const size = ref('')

const buttons = computed(() => [
  { id: 'zoom-out', icon: 'heroicons:minus', label: t('filePreview.zoomOut'), run: () => zoomBy(1.25) },
  { id: 'reset', icon: 'heroicons:arrow-path', label: t('filePreview.modelReset'), run: () => resetView() },
  { id: 'zoom-in', icon: 'heroicons:plus', label: t('filePreview.zoomIn'), run: () => zoomBy(0.8) },
])

let teardown: (() => void) | null = null
let resetView = () => {}
let zoomBy = (_factor: number) => {}
let turnBy = (_azimuth: number, _polar: number) => {}

function onKey(e: KeyboardEvent) {
  const step = Math.PI / 18
  const turns: Record<string, [number, number]> = {
    ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step],
  }
  if (turns[e.key]) turnBy(...turns[e.key])
  else if (e.key === '+' || e.key === '=') zoomBy(0.8)
  else if (e.key === '-') zoomBy(1.25)
  else return
  e.preventDefault()
}

const formatMm = (metres: number) => {
  const mm = metres * 1000
  return mm.toLocaleString('en-US', { maximumFractionDigits: mm < 100 ? 2 : 1, useGrouping: false })
}

// A canvas whose context was given back can't be drawn on again; a new key makes a new one.
const canvasKey = ref(0)
let seq = 0
function release() {
  seq++
  if (!teardown) return
  teardown()
  teardown = null
  canvasKey.value++
}

async function show() {
  release()
  const mine = seq
  state.value = 'loading'
  try {
    const [THREE, { GLTFLoader }, { OrbitControls }] = await Promise.all([
      import('three'),
      import('three/examples/jsm/loaders/GLTFLoader.js'),
      import('three/examples/jsm/controls/OrbitControls.js'),
    ])
    const { scene: model } = await new GLTFLoader().loadAsync(props.src)
    if (mine !== seq || !canvasEl.value || !frameEl.value) return

    // A converted file can carry loose curves next to its solids; they would
    // stretch the framing and draw over the part.
    model.traverse((o: any) => { if (o.isLine || o.isPoints) o.visible = false })
    const box = new THREE.Box3()
    model.updateMatrixWorld(true)
    model.traverse((o: any) => { if (o.isMesh) box.expandByObject(o, true) })
    if (box.isEmpty()) throw new Error('nothing to draw')
    const extent = box.getSize(new THREE.Vector3())
    const centre = box.getCenter(new THREE.Vector3())
    const radius = Math.max(extent.length() / 2, 1e-6)
    size.value = `≈ ${formatMm(extent.x)} × ${formatMm(extent.y)} × ${formatMm(extent.z)} mm`

    const renderer = new THREE.WebGLRenderer({ canvas: canvasEl.value, antialias: true, alpha: true })
    teardown = () => { renderer.dispose(); renderer.forceContextLoss() }
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2))
    const world = new THREE.Scene()
    world.add(model)
    const camera = new THREE.PerspectiveCamera(35, 1, radius / 100, radius * 100)
    // CAD files point Z up.
    camera.up.set(0, 0, 1)
    world.add(new THREE.HemisphereLight(0xffffff, 0x8d99a8, 2.2))
    // The key light rides with the camera so no side is ever unlit.
    const key = new THREE.DirectionalLight(0xffffff, 1.8)
    key.position.set(0.5, 0.8, 1)
    camera.add(key)
    world.add(camera)

    // Edges read as a drawing does; skipped where they would cost more than
    // they show.
    const added: any[] = []
    let triangles = 0
    const meshes: any[] = []
    model.traverse((o: any) => {
      if (!o.isMesh) return
      meshes.push(o)
      // Converted materials carry a colour but no finish; read as bare metal
      // they would draw almost black without an environment to reflect.
      for (const m of [o.material].flat()) { m.metalness = 0; m.roughness = 0.65 }
      triangles += (o.geometry.index?.count ?? o.geometry.attributes.position.count) / 3
    })
    if (triangles < 400_000) {
      const line = new THREE.LineBasicMaterial({ color: 0x334155, transparent: true, opacity: 0.55 })
      added.push(line)
      for (const mesh of meshes) {
        const edges = new THREE.EdgesGeometry(mesh.geometry, 30)
        added.push(edges)
        mesh.add(new THREE.LineSegments(edges, line))
        for (const m of [mesh.material].flat()) { m.polygonOffset = true; m.polygonOffsetFactor = 1; m.polygonOffsetUnits = 1 }
      }
    }

    const controls = new OrbitControls(camera, canvasEl.value)
    controls.minDistance = radius * 0.2
    controls.maxDistance = radius * 20
    let queued = 0
    const draw = () => {
      if (queued) return
      queued = requestAnimationFrame(() => { queued = 0; renderer.render(world, camera) })
    }
    controls.addEventListener('change', draw)

    const distance = () => {
      const half = THREE.MathUtils.degToRad(camera.fov / 2)
      const narrow = Math.atan(Math.tan(half) * Math.min(1, camera.aspect))
      return (radius / Math.sin(narrow)) * 1.02
    }
    resetView = () => {
      controls.target.copy(centre)
      camera.position.copy(centre).add(new THREE.Vector3(1, -1.3, 0.9).normalize().multiplyScalar(distance()))
      controls.update()
      draw()
    }
    const orbit = (factor: number, azimuth: number, polar: number) => {
      // OrbitControls keeps Z up by measuring angles about it; do the same.
      const offset = camera.position.clone().sub(controls.target)
      const around = new THREE.Quaternion().setFromUnitVectors(camera.up, new THREE.Vector3(0, 1, 0))
      const s = new THREE.Spherical().setFromVector3(offset.applyQuaternion(around))
      s.theta += azimuth
      s.phi = THREE.MathUtils.clamp(s.phi + polar, 0.01, Math.PI - 0.01)
      s.radius = THREE.MathUtils.clamp(s.radius * factor, controls.minDistance, controls.maxDistance)
      camera.position.copy(controls.target).add(new THREE.Vector3().setFromSpherical(s).applyQuaternion(around.invert()))
      controls.update()
      draw()
    }
    zoomBy = (factor) => orbit(factor, 0, 0)
    turnBy = (azimuth, polar) => orbit(1, azimuth, polar)

    const resize = () => {
      const { clientWidth: w, clientHeight: h } = frameEl.value || { clientWidth: 0, clientHeight: 0 }
      if (!w || !h) return
      renderer.setSize(w, h, false)
      camera.aspect = w / h
      camera.updateProjectionMatrix()
      draw()
    }
    const observer = new ResizeObserver(resize)
    observer.observe(frameEl.value)
    resize()
    resetView()

    teardown = () => {
      observer.disconnect()
      cancelAnimationFrame(queued)
      controls.dispose()
      for (const o of added) o.dispose()
      for (const mesh of meshes) { mesh.geometry.dispose(); for (const m of [mesh.material].flat()) m.dispose() }
      renderer.dispose()
      renderer.forceContextLoss()
    }
    state.value = 'ready'
  } catch (e) {
    if (mine !== seq) return
    // No WebGL here, or a model that will not load.
    console.warn('[ModelViewer] could not show the model', e)
    release()
    state.value = 'failed'
    emit('failed')
  }
}

let nearby: IntersectionObserver | null = null
onMounted(() => {
  const near = ref(typeof IntersectionObserver === 'undefined')
  if (!near.value && frameEl.value) {
    nearby = new IntersectionObserver((entries) => { near.value = entries[entries.length - 1].isIntersecting }, { rootMargin: '600px' })
    nearby.observe(frameEl.value)
  }
  watch([near, () => props.src], ([isNear]) => {
    if (isNear) show()
    else { release(); state.value = 'loading' }
  }, { immediate: true })
})
onBeforeUnmount(() => { nearby?.disconnect(); release() })
</script>
