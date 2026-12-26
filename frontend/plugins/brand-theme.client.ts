/*
 * Applies the organization's branding to the document.
 *
 * Client-only: the theme is painted onto <html>, and its cached copy lives
 * in localStorage. Runs before the app's first render, so a returning reader
 * starts in their organization's colours; the request that confirms them
 * follows as soon as the session and organization are known.
 *
 * Signed-out pages keep the stock look: there is no organization to brand
 * them for, and the sign-in form should look like the product it is.
 */
export default defineNuxtPlugin(() => {
  const brand = useBrandTheme()
  const { status, token } = useAuth()
  const { organization } = useOrganization()
  const colorMode = useColorMode()
  const router = useRouter()

  const onAuthPage = () => router.currentRoute.value.path.startsWith('/users/') || window.location.pathname.startsWith('/users/')

  if (token.value && !onAuthPage()) {
    let persisted: string | null = null
    try { persisted = localStorage.getItem('bow.selectedOrganizationId') } catch {}
    brand.hydrate(persisted)
  }

  /*
   * A fixed appearance. `forced` is the colour-mode module's own switch: it
   * stops the reader's stored choice from being applied (and from being
   * overwritten — it is still theirs if the organization later lets go).
   */
  const systemScheme = () => (window.matchMedia?.('(prefers-color-scheme: dark)').matches ? 'dark' : 'light')
  const applyMode = () => {
    const forced = brand.forcedMode.value
    if (forced) {
      colorMode.forced = true
      if (colorMode.value !== forced) colorMode.value = forced
    } else if (colorMode.forced) {
      colorMode.forced = false
      colorMode.value = colorMode.preference === 'system' ? systemScheme() : colorMode.preference
    }
  }

  watch(() => brand.built.value, (built) => {
    paintBrandTheme(built)
    applyMode()
  }, { immediate: true })

  // The colour-mode module clears `forced` on every navigation (it only
  // knows about page-level forcing); put it back before anything repaints.
  router.afterEach(() => { if (brand.forcedMode.value) applyMode() })

  watch(
    () => [status.value, organization.value?.id] as const,
    ([state, org]) => {
      // Forget the cached copy only on a real sign-out: on a sign-in page,
      // in the top window. See `deactivate`.
      if (state === 'unauthenticated') brand.deactivate(onAuthPage() && window.top === window.self)
      else if (state === 'authenticated' && org && brand.loadedFor.value !== org) brand.refresh()
    },
    { immediate: true },
  )
})
