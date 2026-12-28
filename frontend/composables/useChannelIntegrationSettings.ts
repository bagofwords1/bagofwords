import { ref, watch } from 'vue'

// What the channel integration modals (Slack, Teams, Google Chat, WhatsApp,
// Email) repeated word for word: the two per-platform organization settings
// and the auto-link toggle stored on the integration itself. Each modal keeps
// its own connect form, its own texts and its own layout.

const K = 'settings.integrations.channels.common'

function failedToUpdate(toast: any, t: (key: string) => string, res: any) {
  toast.add({
    title: t(`${K}.failedToUpdateSetting`),
    description: (res.error.value as any)?.data?.detail || (res.error.value as any)?.message,
    color: 'red',
  })
}

/**
 * Organization settings kept per platform under `<platform>_announce_new_report`
 * and `<platform>_session_max_age_hours`. A modal uses the ones it shows.
 *
 * `sessionDefaultHours` mirrors the backend schema default for the platform
 * (120 h for Teams and Google Chat, 24 h for WhatsApp).
 */
export function useChannelOrgSettings(platform: string, sessionDefaultHours = 120) {
  const toast = useToast()
  const { t } = useI18n()

  // "New conversation report" announcement. Default mirrors the backend
  // schema default (on).
  const announceNewReport = ref<boolean>(true)
  const savingAnnounce = ref(false)

  // Conversation session staleness, in hours.
  const sessionMaxAgeHours = ref<number>(sessionDefaultHours)
  const savingSessionMaxAge = ref(false)

  // How often linked people must verify again, in days (0 = never). Read-only
  // here: it is edited with the other sign-in lifetimes on Admin > Security.
  const reverifyDays = ref<number>(0)

  async function loadOrgSettings() {
    const res = await useMyFetch('/api/organization/settings')
    if (res.status.value === 'success') {
      const config = (res.data.value as any)?.config
      const r = config?.[`${platform}_reverify_days`]
      reverifyDays.value = Number.isInteger(r) && r > 0 ? r : 0
      const v = config?.[`${platform}_session_max_age_hours`]
      if (typeof v === 'number' && v > 0) sessionMaxAgeHours.value = v
      const a = config?.[`${platform}_announce_new_report`]
      if (typeof a === 'boolean') announceNewReport.value = a
    }
  }

  async function saveAnnounceNewReport() {
    savingAnnounce.value = true
    const res = await useMyFetch('/api/organization/settings', {
      method: 'PUT',
      body: { config: { [`${platform}_announce_new_report`]: announceNewReport.value } },
    })
    savingAnnounce.value = false
    if (res.status.value === 'success') {
      toast.add({
        title: announceNewReport.value ? t(`${K}.announceNewReportEnabled`) : t(`${K}.announceNewReportDisabled`),
        color: 'green',
      })
    } else {
      announceNewReport.value = !announceNewReport.value
      failedToUpdate(toast, t, res)
    }
  }

  async function saveSessionMaxAge() {
    const v = sessionMaxAgeHours.value
    if (!Number.isInteger(v) || v < 1 || v > 720) {
      toast.add({ title: t(`${K}.sessionStalenessInvalid`), color: 'amber' })
      return
    }
    savingSessionMaxAge.value = true
    const res = await useMyFetch('/api/organization/settings', {
      method: 'PUT',
      body: { config: { [`${platform}_session_max_age_hours`]: v } },
    })
    savingSessionMaxAge.value = false
    if (res.status.value === 'success') {
      toast.add({ title: t(`${K}.sessionStalenessSaved`), color: 'green' })
    } else {
      failedToUpdate(toast, t, res)
    }
  }

  return {
    announceNewReport, savingAnnounce, sessionMaxAgeHours, savingSessionMaxAge, reverifyDays,
    loadOrgSettings, saveAnnounceNewReport, saveSessionMaxAge,
  }
}

/**
 * The "link users by email" toggle stored in the integration's
 * `platform_config`. On for a new connection; follows the stored value of an
 * existing one. `onUpdated` runs after a successful save.
 */
export function useChannelAutoLink(props: { integrationData?: any }, onUpdated: () => void) {
  const toast = useToast()
  const { t } = useI18n()

  const autoLinkByEmail = ref<boolean>(props.integrationData?.platform_config?.auto_link_by_email ?? true)
  const savingAutoLink = ref(false)

  watch(() => props.integrationData?.platform_config?.auto_link_by_email, (v) => {
    if (v !== undefined) autoLinkByEmail.value = !!v
  })

  async function saveAutoLinkByEmail() {
    if (!props.integrationData?.id) return
    savingAutoLink.value = true
    const nextConfig = {
      ...(props.integrationData?.platform_config || {}),
      auto_link_by_email: autoLinkByEmail.value,
    }
    const res = await useMyFetch(`/api/settings/integrations/${props.integrationData.id}`, {
      method: 'PUT',
      body: { platform_config: nextConfig },
    })
    savingAutoLink.value = false
    if (res.status.value === 'success') {
      toast.add({
        title: autoLinkByEmail.value ? t(`${K}.autoLinkEnabled`) : t(`${K}.autoLinkDisabled`),
        color: 'green',
      })
      onUpdated()
    } else {
      autoLinkByEmail.value = !autoLinkByEmail.value
      failedToUpdate(toast, t, res)
    }
  }

  return { autoLinkByEmail, savingAutoLink, saveAutoLinkByEmail }
}

/** "Connected at" and similar dates in the modals: the app's date-and-time format; "N/A" when missing. */
export function useChannelDateFormat() {
  const { t } = useI18n()
  const df = useFormatDate()
  return (dateString: string | undefined) => df.formatDateTime(dateString) || t(`${K}.na`)
}
