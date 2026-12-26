/**
 * The ECharts option of a figure (composables/figureModel.ts).
 *
 * One drawing for two places: the figure in a report answer (ChatFigure.vue,
 * which adds its tooltip and entrance motion) and the chart image sent to
 * WhatsApp and Slack (utils/chartImage.ts, run by the backend in a headless
 * browser). Pure: no Vue, no DOM.
 */
import { formatFigureValue, type FigureModel } from '../composables/figureModel'

/** One muted accent; a small editorial set when there are several series. */
export const SERIES_LIGHT = ['#5F6AD9', '#D99A3B', '#3F8F86', '#C9677A', '#868EA3']
export const SERIES_DARK = ['#8B96F5', '#E8B25E', '#5BB3A8', '#E38A9C', '#A3AABD']

export interface FigureInk { text: string; muted: string; grid: string; bg: string }

export interface FigureChartOptions {
  ink: FigureInk
  /** Used where the chart carries no colours of its own. */
  colors: string[]
  rtl: boolean
  locale: string
  font: string
  /** Names in full colour; the rest is tinted. */
  highlight?: Set<string>
  maxBars: number
  /** 1 in a report; larger for an image read on a phone. */
  scale?: number
  /** Room for category names beside horizontal bars, in px. */
  labelWidth?: number
}

/** `#rgb` / `#rrggbb` with an opacity; any other colour is returned as is. */
export function alpha(color: string, a: number): string {
  const hex = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(color)?.[1]
  if (!hex) return color
  const n = parseInt(hex.length === 3 ? [...hex].map((c) => c + c).join('') : hex, 16)
  return `rgba(${n >> 16},${(n >> 8) & 255},${n & 255},${a})`
}

export function figureLegend(m: FigureModel, fallback: string[]): { name: string; color: string }[] {
  const palette = m.colors.length ? m.colors : fallback
  return m.series.map((s, i) => ({ name: s.name, color: m.valueColors[s.name] || palette[i % palette.length] }))
}

/** Height that keeps horizontal bars evenly spaced however many there are. */
export function barsHeight(m: FigureModel, maxBars: number, scale = 1): number {
  const rows = Math.min(m.categories.length, maxBars)
  const perRow = m.series.length > 1 && !m.stacked ? 14 + m.series.length * 14 : 28
  return Math.round(Math.max(84, rows * perRow) * scale)
}

export function buildFigureOption(m: FigureModel, o: FigureChartOptions): Record<string, any> {
  const { ink, rtl, font } = o
  const px = (n: number) => Math.round(n * (o.scale || 1))
  const fmt = (v: any) => formatFigureValue(v, m.format, m.currency, o.locale, true)
  const legend = figureLegend(m, o.colors)
  const accent = legend[0]?.color || o.colors[0]
  const single = m.series.length === 1
  const hl = o.highlight || new Set<string>()
  const tone = (name: string, color: string, dim = 0.28) => (!hl.size || hl.has(name) ? color : alpha(color, dim))
  // One series: a category may have a colour of its own.
  const own = (category: string) => (single && m.valueColors[category]) || accent

  if (m.kind === 'bars') {
    const cats = m.categories.slice(0, o.maxBars)
    const end = rtl ? [2, 0, 0, 2] : [0, 2, 2, 0]
    const labels = m.showValues ?? !m.stacked
    return {
      grid: { left: rtl && labels ? px(52) : 8, right: rtl || !labels ? 8 : px(52), top: 0, bottom: 0, containLabel: true },
      xAxis: { type: 'value', show: false, axisLabel: { show: false }, splitLine: { show: false }, inverse: rtl },
      yAxis: {
        type: 'category', inverse: true, position: rtl ? 'right' : 'left', data: cats,
        axisLine: { show: false }, axisTick: { show: false },
        axisLabel: {
          interval: 0, color: ink.text, fontSize: px(12), margin: px(14), width: o.labelWidth || 128, overflow: 'truncate', align: rtl ? 'left' : 'right',
          formatter: (v: string) => (hl.has(v) ? `{hl|${v}}` : v),
          rich: { hl: { color: ink.text, fontWeight: 600, fontSize: px(12), fontFamily: font } },
        },
      },
      series: m.series.map((s, i) => ({
        type: 'bar', name: s.name, stack: m.stacked ? 'total' : undefined, barWidth: px(10), barGap: '40%', barMinHeight: 2,
        data: cats.map((c, ci) => ({
          value: s.values[ci],
          itemStyle: { color: single ? tone(c, own(c), 0.3) : tone(s.name, legend[i].color), borderRadius: m.stacked ? 0 : end },
          label: {
            color: hl.has(c) ? ink.text : ink.muted, fontWeight: hl.has(c) ? 600 : 400,
            // A negative bar grows the other way: keep its value past its end.
            position: ((s.values[ci] ?? 0) < 0) !== rtl ? 'left' : 'right',
          },
        })),
        label: { show: labels, position: rtl ? 'left' : 'right', distance: 8, fontSize: px(12), formatter: (x: any) => fmt(x.value) },
        emphasis: { disabled: true },
      })),
    }
  }

  const xAxis = {
    type: 'category', data: m.categories, inverse: rtl, boundaryGap: m.kind === 'columns',
    axisLine: { show: true, lineStyle: { color: ink.grid } }, axisTick: { show: false },
    axisLabel: { color: ink.muted, fontSize: px(11), margin: 10, hideOverlap: true },
  }
  const yAxis = {
    type: 'value', position: rtl ? 'right' : 'left', splitNumber: 3,
    axisLabel: { color: ink.muted, fontSize: px(11), formatter: fmt },
    splitLine: { lineStyle: { color: ink.grid, type: [2, 4] } },
  }
  const grid = { left: rtl && m.kind === 'line' ? px(56) : 8, right: !rtl && m.kind === 'line' ? px(56) : 12, top: px(12), bottom: 0, containLabel: true }

  if (m.kind === 'columns') {
    return {
      grid, xAxis, yAxis,
      series: m.series.map((s, i) => ({
        type: 'bar', name: s.name, stack: m.stacked ? 'total' : undefined,
        barMaxWidth: px(single ? 18 : 12), barGap: '30%',
        label: { show: m.showValues === true, position: m.stacked ? 'inside' : 'top', color: m.stacked ? '#ffffff' : ink.muted, fontSize: px(11), formatter: (x: any) => fmt(x.value) },
        labelLayout: { hideOverlap: true },
        data: s.values.map((v, ci) => ({
          value: v,
          itemStyle: { color: single ? tone(m.categories[ci], own(m.categories[ci])) : tone(s.name, legend[i].color), borderRadius: [2, 2, 0, 0] },
        })),
        emphasis: { disabled: true },
      })),
    }
  }

  return {
    grid, xAxis, yAxis,
    series: m.series.map((s, i) => {
      const color = tone(s.name, legend[i].color)
      const last = s.values.length - 1
      return {
        type: 'line', name: s.name, data: s.values, smooth: 0.25, showSymbol: m.showValues === true, connectNulls: true,
        lineStyle: { color, width: (hl.has(s.name) ? 2.25 : 1.75) * (o.scale || 1) }, itemStyle: { color },
        areaStyle: single ? { color: { type: 'linear', x: 0, y: 0, x2: 0, y2: 1, colorStops: [{ offset: 0, color: alpha(accent, 0.12) }, { offset: 1, color: alpha(accent, 0) }] } } : undefined,
        label: { show: m.showValues === true, position: 'top', color: ink.muted, fontSize: px(11), formatter: (x: any) => fmt(x.value) },
        labelLayout: { hideOverlap: true },
        // The latest value, labelled where its line ends.
        markPoint: m.showValues !== false && last >= 0 && s.values[last] != null ? {
          symbol: 'circle', symbolSize: px(6), itemStyle: { color, borderColor: ink.bg, borderWidth: 2 },
          label: { show: true, position: rtl ? 'left' : 'right', distance: 6, color, fontSize: px(11), fontWeight: 600, formatter: () => fmt(s.values[last]) },
          data: [{ coord: [last, s.values[last]] }],
        } : undefined,
        emphasis: { disabled: true },
      }
    }),
  }
}
