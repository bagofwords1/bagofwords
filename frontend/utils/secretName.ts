// What the server stores a secret under (app/services/secret_service.py,
// normalize_name): capital letters, digits and underscores. Applied as the
// person leaves the field, so they see the name the agent will write.
export function normalizeSecretName(raw: string): string {
  return (raw || '')
    .trim()
    .replace(/[^A-Za-z0-9_]+/g, '_')
    .replace(/^_+|_+$/g, '')
    .toUpperCase()
    .slice(0, 64)
}
