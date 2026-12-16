// Column definitions for a query result shown in the shared data grid
// (RenderTable for chat / editor / panels, TableAgGrid for dashboards).
//
// `column_info` comes from the backend's pandas profile of the result:
// numeric dtypes get ag-grid's `numericColumn` type (cells align to the end
// edge, so digits line up; the column filter offers From / To when there are
// too many values to list). The stats line becomes part of the header tooltip.
//
// `columnFormats` is the per-column number display the user asked for
// (create_data `column_formats`, stored on the table view). It only changes
// how a cell reads: the cell value stays the raw number, so sorting,
// filtering and export are unchanged. A column without one shows as before.

const NUMERIC_DTYPE = /^(u?int|float|decimal)\d*$/i

export function isNumericDtype(dtype: unknown): boolean {
  return typeof dtype === 'string' && NUMERIC_DTYPE.test(dtype)
}

export interface ColumnFormat {
  format?: 'number' | 'currency' | 'percent' | string | null
  decimals?: number | null
  currency?: string | null
  grouping?: boolean | null
}

/** The stored per-column formats of a table view, in either view shape
 *  ({ view: { columnFormats } } or a flat { columnFormats }). */
export function tableColumnFormats(view: any): Record<string, ColumnFormat> | null {
  const f = view?.view?.columnFormats ?? view?.columnFormats
  return f && typeof f === 'object' && !Array.isArray(f) ? f : null
}

/** A cell formatter for one column's format, or undefined to show it as is. */
export function columnValueFormatter(spec?: ColumnFormat | null): ((v: unknown) => string) | undefined {
  if (!spec || typeof spec !== 'object') return undefined
  const fmt = String(spec.format || 'number').toLowerCase()
  const decimals = Number.isInteger(spec.decimals) ? Math.max(0, Math.min(6, Number(spec.decimals))) : null
  const currency = /^[A-Za-z]{3}$/.test(String(spec.currency || '')) ? String(spec.currency).toUpperCase() : 'USD'
  const opts: Intl.NumberFormatOptions = { useGrouping: spec.grouping !== false }
  if (fmt === 'currency') Object.assign(opts, { style: 'currency', currency })
  else if (fmt === 'percent') opts.style = 'percent'
  if (decimals !== null) {
    opts.minimumFractionDigits = decimals
    opts.maximumFractionDigits = decimals
  } else {
    opts.minimumFractionDigits = 0
    opts.maximumFractionDigits = 2
  }
  let nf: Intl.NumberFormat
  try {
    nf = new Intl.NumberFormat('en-US', opts)
  } catch {
    return undefined
  }
  return (v: unknown): string => {
    if (v === null || v === undefined || v === '') return ''
    const n = typeof v === 'number' ? v : typeof v === 'string' ? Number(v.trim()) : NaN
    if (!Number.isFinite(n)) return String(v)
    // percent: the value is already a percentage (12.5 → 12.5%), as on cards and charts
    return nf.format(fmt === 'percent' ? n / 100 : n)
  }
}

function statsFor(info: any): string {
  if (!info) return ''
  if (isNumericDtype(info.dtype)) {
    return `${info.dtype}\nmin: ${info.min}\nmax: ${info.max}\nmean: ${Number(info.mean).toFixed(2)}`
  }
  if (info.dtype === 'object') {
    return `${info.dtype}\nunique: ${info.unique_count}/${info.count}`
  }
  return ''
}

export function buildGridColumns(
  data: any,
  themeTokens: Record<string, any>,
  columnFormats?: Record<string, ColumnFormat> | null,
): any[] {
  const columns = Array.isArray(data?.columns) ? data.columns : []
  return columns.map((col: any) => {
    const info = data?.info?.column_info?.[col.field]
    const numeric = isNumericDtype(info?.dtype)
    const format = columnValueFormatter(columnFormats?.[col.field])
    return {
      field: col.field,
      headerName: col.headerName,
      sortable: true,
      filter: true,
      ...(numeric || format ? { type: 'numericColumn' } : {}),
      ...(format ? { valueFormatter: (params: any) => format(params.value) } : {}),
      headerComponentParams: {
        statsText: statsFor(info),
        themeTokens,
      },
      // Read the field as one literal key: result columns can be named
      // "a.b", which ag-grid's `field` would treat as a nested path.
      valueGetter: (params: any) => params.data?.[col.field],
    }
  })
}
