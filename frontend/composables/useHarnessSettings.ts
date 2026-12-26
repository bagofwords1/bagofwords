// Labels and value helpers for harness settings, shared by the full editor
// (pages/settings/harnesses) and the prompt box's quick edit.

export interface HarnessSetting {
  key: string
  group: string
  type: 'boolean' | 'integer' | 'choice' | 'text'
  minimum: number | null
  maximum: number | null
  choices: string[]
  zero_is_unlimited: boolean
  max_length?: number | null
  name: string
  description: string
  organization_value: any
  locked: boolean
  // 'system': fixed by the deployment or licence; 'organization': an admin's lock.
  lock?: 'system' | 'organization' | null
  // The setting has a strict side: tightening is open, loosening is an admin's.
  strict?: string | null
  // Superseded: still honoured where set, no longer offered elsewhere.
  retired?: boolean
  // 'decision_model': the value is a decision model's id.
  picker?: string | null
}

export function useHarnessSettings() {
  const { t, te } = useI18n()

  // Same labels as the AI settings page: keyed off the setting, falling back
  // to the server's text for a setting no locale names yet.
  const settingLabel = (setting: HarnessSetting): string => {
    const path = `settings.aiSettingsPage.features.${setting.key}.name`
    return te(path) ? t(path) : (setting.name || setting.key)
  }
  const settingDescription = (setting: HarnessSetting): string => {
    const path = `settings.aiSettingsPage.features.${setting.key}.description`
    return te(path) ? t(path) : (setting.description || '')
  }
  const choiceLabel = (value: string): string => {
    const path = `harnesses.choices.${value}`
    return te(path) ? t(path) : value
  }
  const { modelName } = useHarnessModels()
  const formatValue = (setting: HarnessSetting, value: any): string => {
    if (setting.picker === 'decision_model') return modelName(value) || t('harnesses.settings.notSet')
    if (setting.type === 'boolean') return value ? t('harnesses.settings.on') : t('harnesses.settings.off')
    if (setting.type === 'choice') return choiceLabel(String(value ?? ''))
    if (setting.type === 'text') return String(value || '').trim() || t('harnesses.settings.notSet')
    if (setting.zero_is_unlimited && !Number(value)) return t('harnesses.settings.noLimit')
    return value === null || value === undefined ? '—' : String(value)
  }
  // Where a change starts from: the organization's value; a switch starts
  // flipped, since changing it is the only reason to override one.
  const startValue = (setting: HarnessSetting): any => {
    if (setting.type === 'boolean') return !setting.organization_value
    if (setting.type === 'choice') return setting.organization_value ?? setting.choices[0]
    if (setting.type === 'text') return String(setting.organization_value || '')
    return Number(setting.organization_value ?? setting.minimum ?? 0)
  }
  // What is sent: an emptied field means "not changed", not zero or "".
  const cleanConfig = (config: Record<string, any>): Record<string, any> => {
    const out: Record<string, any> = {}
    for (const [key, value] of Object.entries(config)) {
      if (value === '' || value === null || value === undefined || (typeof value === 'number' && Number.isNaN(value))) continue
      out[key] = value
    }
    return out
  }
  const lockHint = (setting: HarnessSetting): string =>
    setting.lock === 'organization' ? t('harnesses.settings.lockedByAdmin') : t('harnesses.settings.locked')

  // A retired setting is shown only where it is in use: the organization
  // turned it on, or this harness sets it.
  function isOffered(setting: HarnessSetting, config: Record<string, any> = {}): boolean {
    if (!setting.retired) return true
    if (setting.key in config) return true
    const value = setting.organization_value
    return !!value && value !== 'off'
  }

  return { settingLabel, settingDescription, choiceLabel, formatValue, startValue, cleanConfig, lockHint, isOffered }
}
