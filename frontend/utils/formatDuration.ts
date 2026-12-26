// The one way the app writes a measured length of time: compact, in the two
// largest units, with the unit letters of the reader's language.
//
//   350ms · 1.5s · 45s · 2m 5s · 1h 5m        (en)
//
// Under a second it is whole milliseconds; under ten seconds one decimal
// (dropped when it is zero, so a ticking counter reads 3s, not 3.0s); from
// there whole seconds, then minutes and seconds, then hours and minutes.
// Exactly nothing elapsed is 0s. Nothing to show (null, undefined, not a
// number) is '', and a negative length counts as zero.
//
// For a setting such as "every 5 minutes" use words, not this.

type Unit = 'millisecond' | 'second' | 'minute' | 'hour'

function unit(value: number, name: Unit, locale: string, digits = 0): string {
  return new Intl.NumberFormat(locale, {
    style: 'unit', unit: name, unitDisplay: 'narrow', maximumFractionDigits: digits,
  }).format(value)
}

export function formatDurationMs(ms: number | null | undefined, locale = 'en'): string {
  if (ms === null || ms === undefined || !Number.isFinite(Number(ms))) return ''
  const total = Math.max(0, Number(ms))
  if (total === 0) return unit(0, 'second', locale)
  if (total < 1000) return unit(Math.round(total), 'millisecond', locale)
  if (total < 10_000) return unit(Math.round(total / 100) / 10, 'second', locale, 1)
  const seconds = Math.floor(total / 1000)
  if (seconds < 60) return unit(seconds, 'second', locale)
  if (seconds < 3600) return `${unit(Math.floor(seconds / 60), 'minute', locale)} ${unit(seconds % 60, 'second', locale)}`
  return `${unit(Math.floor(seconds / 3600), 'hour', locale)} ${unit(Math.floor((seconds % 3600) / 60), 'minute', locale)}`
}

/** The same, for a length given in seconds. */
export function formatDurationSeconds(seconds: number | null | undefined, locale = 'en'): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(Number(seconds))) return ''
  return formatDurationMs(Number(seconds) * 1000, locale)
}
