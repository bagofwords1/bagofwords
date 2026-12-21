export type CellTextAlign = 'start' | 'center' | 'right'

/**
 * `text-align` for a markdown table cell. The parser reports `left` both for a
 * column with no alignment (`---`) and for an explicit `:---`, so `left` is
 * read as "the side the table starts on": left in an English table, right in a
 * Hebrew one. `---:` stays physically right, where numbers line up by their
 * last digit in either direction.
 */
export function markdownCellAlign(align?: string | null): CellTextAlign {
  return align === 'center' || align === 'right' ? align : 'start'
}
