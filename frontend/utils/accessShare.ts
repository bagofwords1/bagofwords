/** What the Share window is open on. */
export type ShareTarget = {
  kind: 'folder' | 'agent'; id: string; name: string
  isPublic: boolean
  /** Name of the folder above that makes it public, if one does. */
  publicVia?: string
  /** Sits in a folder whose access can carry over; `limited` when it does not. */
  parented: boolean; limited: boolean
}

/** One item of GET /folders/access: who can use a folder or an agent. */
export type Audience = {
  scope: 'everyone' | 'shared' | 'private'
  /** False for an agent that simply follows its folder. */
  differs: boolean
  /** The first few people and groups, the caller aside; `others` counts them all. */
  principals: { type: string; name: string }[]
  others: number
  you: boolean
  /** People exist whom the caller may not see. */
  hidden: boolean
}
export type AudienceMap = { folders: Record<string, Audience>; agents: Record<string, Audience> }

/** "Everyone", "Finance team +2", "Only you": an audience in a few words. */
export function audienceLabel(audience: Audience, t: (key: string, params?: any) => string): { icon: string; text: string; title: string } {
  const { scope, principals, others, you, hidden } = audience
  if (scope === 'everyone') return { icon: 'i-heroicons-globe-alt', text: t('audience.everyone'), title: t('agentAccess.everyone') }
  if (scope === 'private') {
    const text = t(you ? 'audience.onlyYou' : 'audience.nobody')
    return { icon: 'i-heroicons-lock-closed', text, title: text }
  }
  if (hidden || !principals.length) return { icon: 'i-heroicons-user-group', text: t('audience.shared'), title: t('audience.sharedHint') }
  const first = principals[0]!, names = principals.map(p => p.name).join(', ') + (others > principals.length ? '…' : '')
  return {
    icon: others === 1 && first.type === 'user' ? 'i-heroicons-user' : 'i-heroicons-user-group',
    text: others > 1 ? t('audience.more', { name: first.name, n: others - 1 }) : first.name,
    title: t('audience.canUse', { names }),
  }
}
