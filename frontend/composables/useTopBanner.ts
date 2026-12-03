// Single source of truth for the fixed top banner (onboarding / license expiry /
// a scheduled task someone shared with me and I have not answered)
// shown above the app in layouts/default.vue. Full-height views (e.g. the Agents
// KnowledgeExplorer) need to know whether the banner is present so they can
// subtract its height — otherwise a `100vh` view sits 40px below the banner and
// its bottom (and anything pinned there) is pushed off-screen.
import { useCan } from '~/composables/usePermissions'

// Matches the layout's `top-10` / `pt-10` (Tailwind h-10 = 2.5rem = 40px).
export const TOP_BANNER_HEIGHT = '2.5rem'

export const useTopBanner = () => {
  const { onboarding } = useOnboarding()
  const { isExpired, isExpiringSoon } = useEnterprise()
  const canModifySettings = computed(() => useCan('manage_settings'))

  const showGlobalOnboardingBanner = computed<boolean>(() => {
    if (!canModifySettings.value) return false
    const ob = onboarding.value as any
    if (!ob) return false
    const steps = ob.steps || {}
    const llmDone = steps.llm_configured?.status === 'done'
    const dataDone = steps.data_source_created?.status === 'done'
    return !(llmDone && dataDone)
  })

  const showLicenseBanner = computed<boolean>(() => {
    // Never stack on top of the onboarding banner — they share the same slot.
    if (showGlobalOnboardingBanner.value) return false
    return isExpired.value || isExpiringSoon.value
  })

  // A scheduled task shared with me, not answered yet. Same slot, lowest
  // priority: onboarding and license come first and never stack with it.
  const { invites } = useSharedTaskInvites()
  const { isExcel } = useExcel()
  const showInviteBanner = computed<boolean>(() =>
    !showGlobalOnboardingBanner.value && !showLicenseBanner.value && !isExcel.value && invites.value.length > 0)

  // Any fixed top banner pushes the sidebar + content down by the same amount.
  const showTopBanner = computed<boolean>(() =>
    showGlobalOnboardingBanner.value || showLicenseBanner.value || showInviteBanner.value)

  return { showGlobalOnboardingBanner, showLicenseBanner, showInviteBanner, showTopBanner, bannerHeight: TOP_BANNER_HEIGHT }
}
