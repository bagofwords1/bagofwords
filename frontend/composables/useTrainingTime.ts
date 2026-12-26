// API timestamps without an offset are in UTC.
export function useTrainingTime() {
  const { locale } = useI18n()
  return (timestamp: string, short = false) => {
    const zoned = /(?:Z|[+-]\d\d:\d\d)$/i.test(timestamp) ? timestamp : timestamp + 'Z'
    return new Intl.DateTimeFormat(locale.value, {
      month: 'short', day: 'numeric', year: short ? undefined : 'numeric', hour: 'numeric', minute: '2-digit',
    }).format(new Date(zoned))
  }
}
