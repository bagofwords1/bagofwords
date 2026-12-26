// The chart image sent to WhatsApp and Slack: drawn from the same figure as a
// report answer, by a bundle the backend loads (public/libs/chart-image.js).
//   cd frontend && node tests/unit/chartImage.mjs
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { bundle, OUTFILE } from '../../scripts/build-chart-image.mjs'

const fresh = await bundle(false)
assert.equal(fs.readFileSync(OUTFILE, 'utf8'), fresh, 'public/libs/chart-image.js is out of date: run `node scripts/build-chart-image.mjs`')
const { chartImage } = new Function(`${fresh}\nreturn BowChartImage`)()

const input = (type, rows, view = {}, extra = {}) => ({
  title: 'Sales', locale: 'en', data: { rows, columns: [] }, dataModel: { type, series: [{ key: 'name', value: 'n' }] },
  view: { version: 'v2', view: { type, x: 'name', y: 'n', ...view } }, ...extra,
})
const many = (n) => Array.from({ length: n }, (_, i) => ({ name: `Branch ${i}`, n: n - i }))
const barColors = (image) => image.option.series[0].data.map((d) => d.itemStyle.color)

// Long lists are cut and say so; nearly-fitting ones are drawn whole.
{
  const cut = chartImage(input('bar_chart', many(45)))
  assert.equal(cut.option.yAxis.data.length, 20)
  assert.equal(cut.note, 'Top 20 of 45')
  const whole = chartImage(input('bar_chart', many(22)))
  assert.equal(whole.option.yAxis.data.length, 22)
  assert.equal(whole.note, '')
}
// Values carry the stored unit, rounded.
{
  const image = chartImage(input('bar_chart', [{ name: 'A', n: 4.58056 }, { name: 'B', n: 0.8 }], { axisY: { format: 'percent' } }))
  const { formatter } = image.option.series[0].label
  assert.deepEqual([4.58056, 0.8].map((value) => formatter({ value })), ['4.6%', '0.8%'])
}
// The title's script sets the direction, whatever the organization's language.
{
  const image = chartImage(input('bar_chart', many(30), {}, { title: 'מכירות לפי סניף' }))
  assert.equal(image.rtl, true)
  assert.equal(image.option.yAxis.position, 'right')
  assert.equal(image.note, '20 המובילים מתוך 30')
  assert.equal(chartImage(input('bar_chart', many(3), {}, { locale: 'he' })).rtl, false)
}
// Colours: the palette for all, a named category on its own, every series kept.
{
  const image = chartImage(input('bar_chart', many(3), { palette: { custom: ['#16a34a'] }, valueColors: { 'Branch 1': '#dc2626' } }))
  assert.deepEqual(barColors(image), ['#16a34a', '#dc2626', '#16a34a'])
  const rows = ['Q1 2026', 'Q2 2026'].flatMap((name) => ['North', 'South'].map((region, i) => ({ name, region, n: i + 1 })))
  for (const horizontal of [false, true]) {
    const grouped = chartImage(input('bar_chart', rows, { groupBy: 'region', horizontal, valueColors: { South: '#dc2626' } }))
    assert.deepEqual(grouped.legend.map((l) => l.name), ['North', 'South'])
    assert.equal(grouped.legend[1].color, '#dc2626')
    assert.equal(grouped.option.series.length, 2)
  }
}
// Pie: small slices fold into one, shares add up. No image: the caller links.
{
  const pie = chartImage(input('pie_chart', many(12), { category: 'name', value: 'n' }))
  assert.equal(pie.option.series[0].data.length, 8)
  assert.equal(pie.option.series[0].data.reduce((t, d) => t + d.value, 0), 78)
}
assert.equal(chartImage(input('radar_chart', many(3))), null)
console.log('PASS: chart images follow the report figure')
