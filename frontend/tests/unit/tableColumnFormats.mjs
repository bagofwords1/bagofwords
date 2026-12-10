// Table number display the user asked for (create_data column_formats →
// view.columnFormats): thousands separators, digits after the decimal point,
// currency, percent. Only the cell text changes — the value stays the raw
// number (sort / filter / export) — and a table with no formats reads exactly
// as before. The chat grid, dashboard grid, doc grid and doc paper (PDF) table
// all use the same formats.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import ts from 'typescript';

const root = new URL('../../', import.meta.url);
const read = (p) => fs.readFileSync(new URL(p, root), 'utf8');
const m = { exports: {} };
new Function('exports', 'module', ts.transpileModule(read('utils/gridColumns.ts'), { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText)(m.exports, m);
const { columnValueFormatter, buildGridColumns, tableColumnFormats } = m.exports;

// ---- the formatter -------------------------------------------------------
assert.equal(columnValueFormatter(undefined), undefined, 'no format: shown as is');
assert.equal(columnValueFormatter(null), undefined);

const whole = columnValueFormatter({ format: 'number', decimals: 0 });
assert.equal(whole(1234567.891), '1,234,568', 'commas, no decimals');
assert.equal(whole(-9876.5), '-9,877');
assert.equal(whole('1234.5'), '1,235', 'a numeric string (Decimal) is formatted too');

const two = columnValueFormatter({ format: 'number', decimals: 2 });
assert.equal(two(1234), '1,234.00', 'fixed digits after the point');
assert.equal(columnValueFormatter({ format: 'number' })(1234.5678), '1,234.57', 'no decimals given: up to 2');
assert.equal(columnValueFormatter({ format: 'number', decimals: 0, grouping: false })(2024), '2024', 'grouping off (years, ids)');

assert.equal(columnValueFormatter({ format: 'currency', currency: 'ils', decimals: 0 })(1234.4).includes('₪'), true);
assert.equal(columnValueFormatter({ format: 'currency', decimals: 0 })(1234.4), '$1,234', 'no code: USD, like charts');
assert.equal(columnValueFormatter({ format: 'percent', decimals: 1 })(12.5), '12.5%', 'percent: already a percentage');

for (const fmt of [whole, two]) {
  assert.equal(fmt(null), '', 'empty cell stays empty');
  assert.equal(fmt(undefined), '');
  assert.equal(fmt(''), '');
  assert.equal(fmt('n/a'), 'n/a', 'non-numeric text is left alone');
}
assert.equal(columnValueFormatter({ decimals: 99 })(1.123456789), '1.123457', 'decimals capped at 6');

// ---- reading formats off a stored view -----------------------------------
const formats = { revenue: { format: 'number', decimals: 0 } };
assert.deepEqual(tableColumnFormats({ version: 'v2', view: { type: 'table', columnFormats: formats } }), formats);
assert.deepEqual(tableColumnFormats({ type: 'table', columnFormats: formats }), formats, 'flat view shape');
assert.equal(tableColumnFormats({ view: { type: 'table' } }), null);
assert.equal(tableColumnFormats(null), null);

// ---- grid columns ---------------------------------------------------------
const data = {
  columns: [{ field: 'revenue', headerName: 'Revenue' }, { field: 'name', headerName: 'Name' }],
  info: { column_info: { revenue: { dtype: 'float64' }, name: { dtype: 'object' } } },
};
const plain = buildGridColumns(data, {});
assert.equal(plain[0].valueFormatter, undefined, 'no formats: grid unchanged');
const shaped = buildGridColumns(data, {}, formats);
assert.equal(shaped[0].valueFormatter({ value: 1234567.891 }), '1,234,568');
assert.equal(shaped[0].valueGetter({ data: { revenue: 1234567.891 } }), 1234567.891, 'the cell value stays the raw number');
assert.equal(shaped[0].type, 'numericColumn');
assert.equal(shaped[1].valueFormatter, undefined, 'only the named column changes');

// ---- the grid's default cell renderer shows the formatted text -------------
// (seen live: the URL-link renderer returned params.value, so every
// valueFormatter was silently ignored and the doc table showed 523.06)
assert.match(read('components/AgGridComponent.vue'), /return params\.valueFormatted \?\? value \?\? ''/);

// ---- every table surface passes the formats -------------------------------
assert.match(read('components/RenderTable.vue'), /buildGridColumns\(step\.value\.data, tokens\.value, props\.columnFormats\)/);
assert.match(read('components/dashboard/table/TableAgGrid.vue'), /buildGridColumns\(data, tokens\.value, tableColumnFormats\(props\.view\)\)/);
const doc = read('components/dashboard/DocVizEmbed.vue');
assert.match(doc, /<RenderTable[^>]*:column-formats="columnFormats"/, 'doc grid');
assert.match(doc, /col\.format \? col\.format\(row\[col\.field\]\)/, 'doc paper (PDF) table');
assert.match(read('components/tools/ToolWidgetPreview.vue'), /<RenderTable[^>]*:column-formats="tableColumnFormats\(normalizedView\)"/, 'chat table');

console.log('tableColumnFormats: ok');
