const MIN_KEY_LENGTH = 16

export function isTooShortForKey(key: string): boolean {
  const length = key.trim().length
  return length > 0 && length < MIN_KEY_LENGTH
}
