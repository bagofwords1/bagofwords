/**
 * Cut `text` to `maxLength` characters and mark the cut.
 *
 * Text that already fits comes back unchanged; an empty or missing value gives
 * an empty string. The marker is three dots by default; pass `'…'` for a
 * single ellipsis character.
 */
export function truncateText(text: string | null | undefined, maxLength: number, ellipsis = '...'): string {
  if (!text) return ''
  if (text.length <= maxLength) return text
  return text.substring(0, maxLength) + ellipsis
}
