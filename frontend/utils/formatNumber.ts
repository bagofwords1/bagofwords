// The one way the app writes a plain count or amount: digits grouped the way
// the reader's language groups them (12,345 · 12.345 · 12 345), with at most
// three decimals. Nothing to show (null, undefined, not a number) is ''.
//
// KPI values with a currency, percent or compact style have their own
// formatter in the dashboard cards; this is for plain numbers.
export function formatNumber(value: number | null | undefined, locale = 'en'): string {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return ''
  return new Intl.NumberFormat(locale).format(Number(value))
}
