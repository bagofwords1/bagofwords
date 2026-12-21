/**
 * A chart as an image for a chat channel (WhatsApp, Slack).
 *
 * Bundled to public/libs/chart-image.js (`node scripts/build-chart-image.mjs`)
 * and run by the backend in a headless browser
 * (backend/app/services/chart_image_service.py), next to the vendored ECharts.
 * Bars, columns and lines are the figure of a report answer
 * (utils/figureChart), sized for a phone. A report hands other types to its
 * interactive renderer; the ones that read well as a still image are drawn
 * here, and the rest return false: the caller sends a link instead.
 */
import { figureModel, formatFigureValue, type FigureModel } from '../composables/figureModel'
import { alpha, barsHeight, buildFigureOption, figureLegend, SERIES_LIGHT, type FigureInk } from './figureChart'

export interface ChartImageInput {
  title: string
  view: any
  dataModel: any
  data: { rows: any[]; columns?: any[] }
  /** The organization's language; the title's own script wins. */
  locale: string
}

const WIDTH = 520
const PADDING = 24
const SCALE = 1.3
const MAX_BARS = 20
// A few over are drawn too, rather than cutting two bars out of 22.
const BARS_SLACK = 4
const MAX_SLICES = 7
const FONT = "Inter, Heebo, 'Noto Sans Hebrew', ui-sans-serif, system-ui, sans-serif"
const INK: FigureInk = { text: '#374151', muted: '#667085', grid: 'rgba(17,24,39,0.10)', bg: '#ffffff' }

// [top N of M, everything else]
const WORDS: Record<string, [string, string]> = {
  en: ['Top {shown} of {total}', 'Other'],
  es: ['Los {shown} primeros de {total}', 'Otros'],
  he: ['{shown} המובילים מתוך {total}', 'אחר'],
  fr: ['{shown} premiers sur {total}', 'Autres'],
  sv: ['Topp {shown} av {total}', 'Övrigt'],
  ar: ['أعلى {shown} من {total}', 'أخرى'],
  ru: ['Первые {shown} из {total}', 'Другое'],
  de: ['Top {shown} von {total}', 'Sonstige'],
  pt: ['Os {shown} primeiros de {total}', 'Outros'],
  it: ['Primi {shown} di {total}', 'Altri'],
}

/** Right-to-left when the first letter of the title (or a name) is. */
export function readsRtl(texts: string[]): boolean {
  for (const text of texts) {
    const first = /\p{L}/u.exec(String(text))?.[0]
    if (first) return /[\p{Script=Hebrew}\p{Script=Arabic}]/u.test(first)
  }
  return false
}

export function textLocale(title: string, locale: string): string {
  if (/\p{Script=Hebrew}/u.test(title)) return 'he'
  if (/\p{Script=Arabic}/u.test(title)) return 'ar'
  return WORDS[locale] ? locale : 'en'
}

export interface ChartImage { option: any; height: number; legend: { name: string; color: string }[]; note: string; rtl: boolean }

const number = (v: any) => (v == null || v === '' || !Number.isFinite(Number(v)) ? null : Number(v))

function pieOption(m: FigureModel, view: any, dm: any, locale: string, other: string) {
  const s = dm?.series?.[0] || {}
  const category = view.category || s.key
  const measure = view.value || s.value
  const totals = new Map<string, number>()
  for (const r of m.rows) {
    const v = number(r[measure])
    if (v != null && v > 0) totals.set(String(r[category] ?? ''), (totals.get(String(r[category] ?? '')) || 0) + v)
  }
  if (!category || !measure || !totals.size) return null
  const sorted = [...totals].sort((a, b) => b[1] - a[1])
  // One slice over the limit is shown, not folded into an "other" of one.
  const keep = sorted.length > MAX_SLICES + 1 ? MAX_SLICES : sorted.length
  const rest = sorted.slice(keep).reduce((sum, [, v]) => sum + v, 0)
  const palette = m.colors.length ? m.colors : [...SERIES_LIGHT, '#7FA7D6', '#B58BC9', '#A8B46A']
  const sum = sorted.reduce((t, [, v]) => t + v, 0)
  const slices = sorted.slice(0, keep).map(([name, value], i) => ({ name, value, color: m.valueColors[name] || palette[i % palette.length] }))
  if (rest) slices.push({ name: other, value: rest, color: '#C5CAD6' })
  const share = (v: number) => formatFigureValue((v / sum) * 100, 'percent', 'USD', locale)
  return {
    legend: slices.map((x) => ({ name: `${x.name} ${share(x.value)}`, color: x.color })),
    option: {
      series: [{
        type: 'pie', radius: ['48%', '88%'], startAngle: 90, label: { show: false }, labelLine: { show: false },
        itemStyle: { borderColor: INK.bg, borderWidth: 2 },
        data: slices.map((x) => ({ name: x.name, value: x.value, itemStyle: { color: x.color } })),
      }],
    },
  }
}

function scatterOption(m: FigureModel, view: any, dm: any, locale: string, rtl: boolean) {
  const s = dm?.series?.[0] || {}
  const x = view.x || s.x || s.key
  const y = view.y || s.y || s.value
  const points = m.rows.map((r) => [number(r[x]), number(r[y])]).filter((p) => p[0] != null && p[1] != null)
  if (!points.length) return null
  const label = (field: string) => m.columns.find((c) => c.field === field)?.label || field
  const axis = (field: string, extra: any) => ({
    type: 'value', scale: true, splitNumber: 4, name: label(field), nameLocation: 'middle', nameTextStyle: { color: INK.muted, fontSize: 14 },
    axisLabel: { color: INK.muted, fontSize: 14, hideOverlap: true, formatter: (v: number) => formatFigureValue(v, 'number', 'USD', locale, true) },
    splitLine: { lineStyle: { color: INK.grid, type: [2, 4] } }, ...extra,
  })
  return {
    grid: { left: 28, right: 28, top: 12, bottom: 28, containLabel: true },
    xAxis: axis(x, { inverse: rtl, nameGap: 34 }),
    yAxis: axis(y, { position: rtl ? 'right' : 'left', nameGap: 52 }),
    series: [{ type: 'scatter', symbolSize: 9, data: points, itemStyle: { color: alpha(m.colors[0] || SERIES_LIGHT[0], 0.7) } }],
  }
}

const HEAT: Record<string, string> = { blue: '#5F6AD9', green: '#3F8F86', red: '#C9677A', violet: '#8B6AD9', orange: '#D99A3B' }

function heatmapOption(m: FigureModel, view: any, dm: any, locale: string, rtl: boolean) {
  const s = dm?.series?.[0] || {}
  const [x, y, v] = [view.x || s.x || s.key, view.y || s.y, view.value || s.value]
  if (!x || !y || !v) return null
  const xs = [...new Set(m.rows.map((r) => String(r[x] ?? '')))]
  const ys = [...new Set(m.rows.map((r) => String(r[y] ?? '')))]
  const xi = new Map(xs.map((c, i) => [c, i]))
  const yi = new Map(ys.map((c, i) => [c, i]))
  const cells = m.rows.map((r) => [xi.get(String(r[x] ?? '')), yi.get(String(r[y] ?? '')), number(r[v])]).filter((c) => c[2] != null) as number[][]
  if (!cells.length) return null
  const values = cells.map((c) => c[2])
  const [min, max] = values.reduce(([lo, hi], n) => [Math.min(lo, n), Math.max(hi, n)], [Infinity, -Infinity])
  const color = m.colors[0] || HEAT[view.colorScheme || s.colorScheme] || HEAT.blue
  // White on the darker cells.
  const strong = (n: number) => max > min && (n - min) / (max - min) > 0.6
  const names = { color: INK.muted, fontSize: 13, width: 110, overflow: 'truncate' }
  return {
    height: Math.min(640, Math.max(200, ys.length * 34 + 40)),
    option: {
      grid: { left: 8, right: 8, top: 4, bottom: 4, containLabel: true },
      xAxis: { type: 'category', data: xs, inverse: rtl, axisLine: { show: false }, axisTick: { show: false }, axisLabel: { ...names, hideOverlap: true } },
      yAxis: { type: 'category', data: ys, inverse: true, position: rtl ? 'right' : 'left', axisLine: { show: false }, axisTick: { show: false }, axisLabel: names },
      visualMap: { show: false, min, max: max === min ? min + 1 : max, inRange: { color: [alpha(color, 0.08), color] } },
      series: [{
        type: 'heatmap', data: cells.map((value) => ({ value, label: { color: strong(value[2]) ? '#ffffff' : INK.text } })), itemStyle: { borderColor: INK.bg, borderWidth: 2, borderRadius: 3 },
        label: { show: view.showValues !== false && xs.length <= 9, fontSize: 12, formatter: (p: any) => formatFigureValue(p.value[2], 'number', 'USD', locale, true) },
      }],
    },
  }
}

/** The chart to draw, or null when this result has no still image. */
export function chartImage(input: ChartImageInput): ChartImage | null {
  const te = { created_step: { data: input.data, data_model: input.dataModel }, created_visualizations: [{ view: input.view }] }
  const m = figureModel(te, input.data)
  const view = input.view?.view || input.view || {}
  const dm = input.dataModel || {}
  const rtl = readsRtl([input.title, ...m.categories.slice(0, 5)])
  const locale = textLocale(input.title, input.locale)
  const [topOf, other] = WORDS[locale]
  if (m.kind === 'bars' || m.kind === 'columns' || m.kind === 'line') {
    const cut = m.kind === 'bars' && m.categories.length > MAX_BARS + BARS_SLACK
    const maxBars = cut ? MAX_BARS : MAX_BARS + BARS_SLACK
    const legend = figureLegend(m, SERIES_LIGHT)
    return {
      rtl,
      height: m.kind === 'bars' ? barsHeight(m, maxBars, m.categories.length > 12 ? 0.95 : 1.15) : 320,
      legend: legend.length > 1 ? legend : [],
      note: cut ? topOf.replace('{shown}', String(MAX_BARS)).replace('{total}', String(m.categories.length)) : '',
      option: buildFigureOption(m, { ink: INK, colors: SERIES_LIGHT, rtl, locale, font: FONT, maxBars, scale: SCALE, labelWidth: 190 }),
    }
  }
  const base = { rtl, legend: [], note: '', height: 340 }
  if (m.type === 'pie_chart') {
    const pie = pieOption(m, view, dm, locale, other)
    return pie && { ...base, ...pie, height: 260 }
  }
  if (m.type === 'scatter_plot') {
    const option = scatterOption(m, view, dm, locale, rtl)
    return option && { ...base, option }
  }
  if (m.type === 'heatmap') {
    const heat = heatmapOption(m, view, dm, locale, rtl)
    return heat && { ...base, ...heat }
  }
  return null
}

/** Draw into `#chart-image`. False: nothing to draw, send a link. */
export async function renderChartImage(echarts: any, input: ChartImageInput): Promise<boolean> {
  const image = chartImage(input)
  if (!image) return false
  const root = document.getElementById('chart-image')!
  root.dir = image.rtl ? 'rtl' : 'ltr'
  root.style.cssText = `box-sizing:border-box;width:${WIDTH}px;padding:${PADDING}px;background:${INK.bg};color:${INK.text};font-family:${FONT}`
  const add = (css: string, text = '', parent: HTMLElement = root) => {
    const el = document.createElement('div')
    el.style.cssText = css
    el.textContent = text // never markup: titles and names are data
    parent.appendChild(el)
    return el
  }
  if (input.title) add('font-size:20px;line-height:1.3;font-weight:600;color:#111827;overflow-wrap:anywhere', input.title)
  if (image.note) add(`font-size:14px;margin-top:4px;color:${INK.muted}`, image.note)
  if (image.legend.length) {
    const box = add('display:flex;flex-wrap:wrap;gap:6px 16px;margin-top:12px;font-size:14px')
    for (const { name, color } of image.legend.slice(0, 12)) {
      const key = add('display:flex;align-items:center;gap:6px', '', box)
      add('width:10px;height:10px;border-radius:2px;flex:none', '', key).style.background = color
      add('', name, key)
    }
  }
  // ECharts measures and paints text on a canvas: the faces must be ready.
  const sample = [input.title, ...(image.option.yAxis?.data || image.option.xAxis?.data || []), '0123456789'].join(' ')
  await Promise.all(['400', '600'].map((w) => document.fonts.load(`${w} 16px ${FONT}`, sample))).catch(() => {})
  const plot = add(`width:${WIDTH - 2 * PADDING}px;height:${image.height}px;margin-top:18px;direction:ltr`)
  const chart = echarts.init(plot, null, { renderer: 'canvas' })
  const finished = new Promise<void>((resolve) => { chart.on('finished', () => resolve()) })
  chart.setOption({ animation: false, textStyle: { fontFamily: FONT }, ...image.option })
  await finished
  return true
}
