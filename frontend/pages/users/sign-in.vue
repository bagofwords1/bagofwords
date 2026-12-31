<template>
  <div class="min-h-screen flex items-center justify-center px-6 py-24" v-if="pageLoaded">
    <div class="w-full max-w-[360px]">
      <h1 class="text-2xl leading-tight font-semibold tracking-tight text-center text-gray-900 dark:text-white">
        {{ $t('auth.welcomeTitle') }}
      </h1>
      <p class="mt-1.5 text-sm text-center text-gray-500 dark:text-gray-400">
        {{ $t('auth.signInSubtitle') }}
      </p>

      <p v-if="error_message"
         class="mt-5 text-sm text-red-500 text-center whitespace-pre-line">{{ error_message }}</p>
      <!-- Sent here by plugins/00.session-guard while a page was open -->
      <p v-else-if="route.query.session === 'ended'" class="mt-5 text-sm text-ink-2 text-center" role="status">
        {{ $t('auth.sessionEnded') }}
      </p>

      <div v-if="showSso" class="mt-7">
        <AuthProviderButtons
          :providers="oidcProviders"
          :google-enabled="googleSignIn"
          :login-hint="loginHint"
          mode="sign-in"
          @error="onProviderError"
        />
      </div>

      <div v-if="showSso && showCredentials" class="relative my-5">
        <div class="absolute inset-0 flex items-center" aria-hidden="true">
          <div class="w-full border-t border-gray-200 dark:border-gray-800"></div>
        </div>
        <div class="relative flex justify-center">
          <span class="px-3 text-2xs uppercase tracking-widest text-ink-muted bg-white dark:bg-gray-950">
            {{ $t('auth.or') }}
          </span>
        </div>
      </div>

      <form v-if="showCredentials" @submit.prevent="signInWithCredentials()" :class="showSso ? '' : 'mt-7'">
        <div>
          <label for="email" :class="labelClass">{{ $t('auth.email') }}</label>
          <input id="email" v-model="email" type="email" autocomplete="email" :class="inputClass" />
        </div>

        <div class="mt-4">
          <div class="flex items-baseline justify-between">
            <label for="password" :class="labelClass">{{ $t('auth.password') }}</label>
            <NuxtLink
              v-if="smtpEnabled"
              to="/users/forgot-password"
              class="mb-1.5 text-sm text-gray-500 hover:text-gray-900 dark:text-gray-400 dark:hover:text-white transition-colors"
            >
              {{ $t('auth.forgotPassword') }}
            </NuxtLink>
          </div>
          <input id="password" v-model="password" type="password" autocomplete="current-password" :class="inputClass" />
        </div>

        <button type="submit" :disabled="isSubmitting" :class="primaryButtonClass">
          <template v-if="isSubmitting">
            <Spinner class="h-3.5 w-3.5 me-2" />
            {{ $t('auth.loggingIn') }}
          </template>
          <template v-else>{{ $t('auth.signIn') }}</template>
        </button>
      </form>

      <p v-if="authMode !== 'sso_only'" class="mt-6 text-sm text-center text-gray-500 dark:text-gray-400">
        {{ $t('auth.newToBow') }}
        <NuxtLink :to="signUpLink" class="font-medium text-gray-900 dark:text-white hover:underline underline-offset-4">
          {{ $t('auth.signUp') }}
        </NuxtLink>
      </p>
    </div>
  </div>
  <div v-else class="min-h-screen flex items-center justify-center"><Spinner class="h-6 w-6" /></div>
</template>

<script setup lang="ts">

  import qs from 'qs';

  import { ref, computed, onMounted } from 'vue';
  import Spinner from '~/components/Spinner.vue';
  import { errorCatalogKeys } from '~/composables/useErrorMessage';
  import { beginPopupFlow, deliverPopupResult, isFramed } from '~/utils/ssoPopup';

  const { t, te } = useI18n()
  const { rawToken } = useAuthState()
  const { fetchOrganization } = useOrganization()
  const route = useRoute()
  // Shape of an entry in /api/settings -> oidc_providers. `label` and `brand`
  // are derived server-side so the sign-in button can show a real product name
  // and logo instead of the routing slug.
  interface AuthProvider {
    name: string
    enabled?: boolean
    protocol?: 'saml' | 'oidc'
    label?: string
    brand?: 'microsoft' | 'google' | 'custom'
    icon?: string | null
  }

  // Google availability comes from /api/settings, the same place the OIDC list
  // and auth mode come from — runtimeConfig never defined a googleSignIn key.
  const googleSignIn = ref(false)
  const oidcProviders = ref<AuthProvider[]>([])
  const authMode = ref<'hybrid'|'local_only'|'sso_only'>('hybrid')
  const smtpEnabled = ref(false)
  const ldapEnabled = ref(false)
  const isSubmitting = ref(false)
  // <AuthProviderButtons> tracks this for the buttons it owns, but the
  // single-provider auto-start below runs before that component is rendered
  // and drives the round trip itself, so this page needs its own copy.
  const loadingProvider = ref<string | null>(null)
  const localOverride = computed(() => route.query.local === 'true')
  // How many ways there are to sign in. When there is exactly one there is
  // nothing for the user to choose, so we can start it for them.
  const ssoProviderCount = computed(() => oidcProviders.value.length + (googleSignIn.value ? 1 : 0))
  // Set by an embedding app that already knows whose session it is opening.
  // Forwarded to the provider so a browser holding several accounts doesn't
  // stop on a chooser.
  const loginHint = computed(() => {
    const direct = (route.query.login_hint as string) || ''
    if (direct) return direct
    // The global auth middleware bounces an unauthenticated /authorize here
    // before that page's own code can run, and it forwards only the original
    // path — so on the flow that matters the hint arrives nested inside
    // `redirect` rather than beside it.
    const target = safeRedirectTarget(route.query.redirect)
    const query = target?.slice(target.indexOf('?') + 1)
    if (!target || !target.includes('?') || !query) return ''
    return new URLSearchParams(query).get('login_hint') || ''
  })
  // True only when this page was reached from the OAuth consent page: an
  // embedding app sent the browser to /authorize, the global auth middleware
  // bounced it here, and the consent URL rides along as `redirect`. That is
  // the one flow that wants a zero-click SSO hop. Every other arrival — a
  // logout landing here, an expired session, a typed URL — has no such
  // redirect and must show the button, or a signed-out user is quietly
  // signed straight back in while their provider session is still alive.
  const embeddedAuthorizeFlow = computed(() => {
    if (loginHint.value) return true
    const target = safeRedirectTarget(route.query.redirect)
    if (!target) return false
    const path = target.split('?')[0].split('#')[0].replace(/\/+$/, '')
    return path === '/authorize'
  })

  // `?local=true` is the escape hatch that lets an admin reach the password
  // form on an sso_only instance.
  const showCredentials = computed(() => authMode.value !== 'sso_only' || ldapEnabled.value || localOverride.value)
  const showSso = computed(() =>
    authMode.value !== 'local_only' && (googleSignIn.value || oidcProviders.value.length > 0))

  const labelClass = 'block text-sm font-medium text-gray-900 dark:text-gray-100 mb-1.5'

  // Monochrome controls: the only color on the page is the provider logos and
  // the one primary action.
  const inputClass =
    'w-full h-10 px-3 rounded-lg border border-gray-300 dark:border-gray-700 ' +
    'bg-white dark:bg-gray-900 text-sm text-gray-900 dark:text-white ' +
    'focus:outline-none focus:border-gray-900 dark:focus:border-white ' +
    'focus:ring-1 focus:ring-gray-900 dark:focus:ring-white transition-colors'

  const primaryButtonClass =
    'mt-5 w-full h-10 inline-flex items-center justify-center rounded-lg text-sm font-medium ' +
    'text-white bg-gray-900 hover:bg-gray-800 dark:text-gray-900 dark:bg-white dark:hover:bg-gray-100 ' +
    'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-gray-900 ' +
    'dark:focus-visible:ring-white focus-visible:ring-offset-2 dark:focus-visible:ring-offset-gray-950 ' +
    'disabled:opacity-40 disabled:cursor-not-allowed transition-colors'

  function onProviderError(message: string) {
    error_message.value = message
  }

  definePageMeta({
  auth: {
    unauthenticatedOnly: true,
  },
    layout: 'users'
})

  // Define reactive references for email and password
  const email = ref('');
  const password = ref('');

  const SSO_ERROR_CODES = ['saml_login_failed', 'invitation_required', 'oauth_email_missing', 'oauth_login_failed', 'account_link_required', 'invite_link_required', 'account.disabled']
  const error_message = ref('')
  // Extract the signIn function from useAuth
  const { getSession } = useAuth();

  // Only honor redirects to same-origin paths to avoid open-redirect bugs
  function safeRedirectTarget(value: unknown): string | null {
    if (typeof value !== 'string' || !value) return null
    if (!value.startsWith('/') || value.startsWith('//')) return null
    return value
  }

  const OAUTH_REDIRECT_STORAGE_NAME = 'bow:postSignInRedirect'

  // Sign-up keeps where the visitor was headed (e.g. an embedded artifact's
  // sign-in popup), as sign-in itself does.
  const signUpLink = computed(() => {
    const target = safeRedirectTarget(route.query.redirect)
    return target ? { path: '/users/sign-up', query: { redirect: target } } : '/users/sign-up'
  })

  // Helper to extract error message from server response
  const { getErrorMessage } = useErrorMessage()
  function extractErrorMessage(error: any, fallback: string): string {
    const data = error?.data
    if (!data) return fallback

    // Handle FastAPI validation errors (detail array)
    if (Array.isArray(data.detail)) {
      return data.detail.map((d: any) => d.msg || d.message || JSON.stringify(d)).join('\n')
    }
    // A typed AppError carries `error_code`; resolve it against the locale
    // catalog so reasons like a disabled account read in the user's language
    // rather than in the server's English fallback.
    if (data.error_code) {
      return getErrorMessage(error, fallback)
    }
    // Handle simple detail string
    if (typeof data.detail === 'string' && data.detail) {
      // fastapi-users answers with bare enum sentinels (LOGIN_BAD_CREDENTIALS,
      // LOGIN_USER_NOT_VERIFIED, ...). Showing one to a user who mistyped their
      // password is worse than saying nothing, so treat any all-caps token as
      // machine text and use the caller's localized fallback instead.
      if (/^[A-Z][A-Z0-9_]*$/.test(data.detail)) {
        return fallback
      }
      return data.detail
    }
    // Handle message field
    if (data.message) {
      return data.message
    }
    return fallback
  }
  const pageLoaded = ref(false)

  // Add this code to handle URL parameters
  onMounted(async () => {
    // Only an explicit app sign-in click opts into this handoff. Consume it
    // before any provider request so refresh/back after a failure cannot loop.
    const target = safeRedirectTarget(route.query.redirect)
    const appSignIn = route.query.app_sso === '1' && !!target && /^\/(?:d|r)\/[^/?#]+(?:[/?#]|$)/.test(target)
    if (route.query.app_sso) {
      const url = new URL(window.location.href)
      url.searchParams.delete('app_sso')
      window.history.replaceState(window.history.state, '', url.pathname + url.search + url.hash)
    }
    // This window is the sign-in popup of a framed BOW (utils/ssoPopup.ts) and
    // the provider just sent it back: the frame that opened it finishes the
    // sign-in, so hand it the result and close instead of signing in here.
    // It closes only once the frame has the result. If the frame never takes
    // it (it was removed, or it cannot be reached), say so here: this window
    // is all the user is looking at.
    const handover = await deliverPopupResult(route.query)
    if (handover === 'closing') return
    if (handover === 'undelivered' && route.query.login_code) {
      error_message.value = t('auth.popupReturnFailed')
      pageLoaded.value = true
      return
    }
    try {
      const settings = await $fetch('/api/settings')
      if (settings?.oidc_providers?.length || settings?.saml_providers?.length) {
        oidcProviders.value = [...(settings.oidc_providers || []), ...(settings.saml_providers || [])].filter((p: any) => p.enabled)
      }
      if (settings?.auth?.mode) {
        authMode.value = settings.auth.mode
      }
      googleSignIn.value = settings?.google_oauth?.enabled ?? false
      smtpEnabled.value = settings?.smtp_enabled ?? false
      ldapEnabled.value = settings?.ldap?.enabled ?? false

      // Nothing to sign in to on an unclaimed instance — the first account is
      // created through sign-up, so send visitors straight there.
      if (settings?.setup_required) {
        return navigateTo('/users/sign-up')
      }
    } catch (_) {}
    // SSO callbacks report failures as a fixed code, never free text: anything
    // in the URL is attacker-controlled, so only known codes map to a message.
    const errorCode = route.query.error_code as string
    if (errorCode && SSO_ERROR_CODES.includes(errorCode)) {
      // Dotted codes ("account.disabled") are flat catalog keys, which
      // vue-i18n only finds in bracket form — see errorCatalogKeys.
      const key = errorCatalogKeys(errorCode).find((k) => te(k)) ?? 'errors.oauth_login_failed'
      error_message.value = t(key)
    }
    // SSO hands back a single-use code, not the token — see
    // app/models/login_exchange_code.py for why the JWT must not ride in a URL.
    const login_code = route.query.login_code as string
    if (login_code) {
      let access_token = ''
      try {
        const exchanged = await $fetch<{ access_token: string }>('/api/auth/exchange', {
          method: 'POST',
          body: { login_code },
        })
        access_token = exchanged?.access_token ?? ''
      } catch (e) {
        error_message.value = t('auth.signInFailed')
        pageLoaded.value = true
        return
      }
      if (!access_token) {
        error_message.value = t('auth.signInFailed')
        pageLoaded.value = true
        return
      }
      rawToken.value = access_token
      await getSession({ force: true })
      // Check if the user has an organization (same as credentials login)
      const org = await fetchOrganization()
      if (!org || !org.id) {
        navigateTo('/organizations/new')
      } else {
        let pendingRedirect: string | null = null
        try {
          pendingRedirect = safeRedirectTarget(sessionStorage.getItem(OAUTH_REDIRECT_STORAGE_NAME))
          sessionStorage.removeItem(OAUTH_REDIRECT_STORAGE_NAME)
        } catch (_) {}
        navigateTo(pendingRedirect || '/')
      }
      return
    }

    // Opened as that popup by a framed sign-in page whose provider button was
    // clicked: start the provider it names. The click already happened in the
    // frame, so there is nothing to choose here.
    const popupFlow = authMode.value !== 'local_only' ? beginPopupFlow(route.query) : null
    if (popupFlow) {
      const provider = oidcProviders.value.find((p) => p.name === popupFlow.provider)
      if (provider || (popupFlow.provider === 'google' && googleSignIn.value)) {
        await (provider ? signInWithProvider(provider.name) : signInWithGoogle())
        if (loadingProvider.value === null) pageLoaded.value = true
        return
      }
    }

    // Single-provider SSO on the embedded flow: the button would be the only
    // thing on the page, so press it. This is what lets an embedding app open
    // BOW with no visible sign-in step when the user already has a live
    // session at the provider.
    //
    // It is scoped to OAuth consent or an explicit app sign-in click. Left
    // unscoped it fired on every visit, so signing out bounced the user here
    // and straight back into the provider, which — still holding its own
    // session — signed them in again without a prompt.
    //
    // The remaining guards are what keep it from becoming a redirect loop: a
    // failed round trip comes back with ?error and must be able to show it,
    // and ?local=true stays an escape hatch to the password form when the
    // provider is unreachable.
    if (
      ((authMode.value === 'sso_only' && embeddedAuthorizeFlow.value)
        || (authMode.value !== 'local_only' && appSignIn))
      && !localOverride.value
      && !ldapEnabled.value
      && !route.query.error_code
      && !route.query.error
      && ssoProviderCount.value === 1
      // Framed, the provider's page cannot load in place and a popup needs a
      // click: show the button, which opens one.
      && !isFramed()
    ) {
      const provider = oidcProviders.value[0]
      await (provider ? signInWithProvider(provider.name) : signInWithGoogle())
      // Both helpers swallow their own errors and clear loadingProvider when
      // the authorize call failed; on success the browser is already leaving,
      // so staying unloaded keeps the form from flashing up mid-redirect.
      if (loadingProvider.value === null) {
        pageLoaded.value = true
      }
      return
    }

    pageLoaded.value = true
  })


  // Same reason as `loadingProvider` above: <AuthProviderButtons> has its own
  // copy for the buttons it owns, but the single-provider auto-start drives the
  // round trip from this page, before that component exists.
  function persistRedirectForOAuth() {
    const target = safeRedirectTarget(route.query.redirect)
    try {
      if (target) {
        sessionStorage.setItem(OAUTH_REDIRECT_STORAGE_NAME, target)
      } else {
        sessionStorage.removeItem(OAUTH_REDIRECT_STORAGE_NAME)
      }
    } catch (_) {}
  }

  async function signInWithCredentials() {
    isSubmitting.value = true
    error_message.value = ''
    const route = useRoute();
    const redirectedFrom = safeRedirectTarget(route.query.redirect)

    const credentials = {
      username: email.value,
      password: password.value,
    };

    try {
      // A directory sign-in can create the account: inside a host
      // application's sign-in window it is sent with the host's intent or not
      // at all (utils/embedSignupIntent.ts).
      const response = await submitWithEmbedIntent(route.query.redirect, headers => $fetch('/api/auth/jwt/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/x-www-form-urlencoded', ...headers },
        body: qs.stringify(credentials),
      }));


      if (response) {
        rawToken.value = response.access_token
        await getSession({ force: true })

        // Check if the user has an organization
        const org = await fetchOrganization();
        if (!org || !org.id) {
          navigateTo('/organizations/new');
        } else {
          if (redirectedFrom) {
            navigateTo(redirectedFrom);
          } else {
            navigateTo('/');
          }
        }
      }
      else {
        error_message.value = t('auth.invalidCredentials')
        isSubmitting.value = false
      }
    } catch (error: any) {
      // Nothing was sent when the host application could not be confirmed.
      error_message.value = error instanceof EmbedIntentError
        ? t('embed.signin.intentFailed')
        : extractErrorMessage(error, t('auth.invalidCredentials'))
      isSubmitting.value = false
    }
  }

  // #1075 moved the provider buttons into <AuthProviderButtons>, which owns the
  // click path. These two helpers stay because #1064's single-provider
  // auto-start runs in onMounted, before `pageLoaded` renders that component —
  // a template ref is still null there, so the auto-start cannot delegate to it.
  // Add new function for Google sign-in
  async function signInWithGoogle() {
    try {
      loadingProvider.value = 'google'
      persistRedirectForOAuth()
      const embedHost = embedHostOfRedirect(route.query.redirect)
      const response = await $fetch('/api/auth/google/authorize', {
        method: 'GET',
        query: embedHost ? { embed_host: embedHost } : undefined,
      });

      if (response.authorization_url) {
        window.location.href = response.authorization_url;
      }
    } catch (error) {
      error_message.value = t('auth.googleInitError')
      loadingProvider.value = null
    }
  }

  async function signInWithProvider(name: string) {
    try {
      loadingProvider.value = name
      persistRedirectForOAuth()
      const provider = oidcProviders.value.find((p) => p.name === name)
      const path = provider?.protocol === 'saml' ? `saml/${name}` : name
      const embedHost = embedHostOfRedirect(route.query.redirect)
      const response = await $fetch(`/api/auth/${path}/authorize`, {
        method: 'GET',
        query: {
          ...(loginHint.value ? { login_hint: loginHint.value } : {}),
          ...(embedHost ? { embed_host: embedHost } : {}),
        },
      })
      if ((response as any)?.authorization_url) {
        window.location.href = (response as any).authorization_url
      }
    } catch (error) {
      error_message.value = t('auth.providerInitError', { provider: name })
      loadingProvider.value = null
    }
  }
  </script>
