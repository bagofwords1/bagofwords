<template>
  <!-- Excel compact mode -->
  <div v-if="isExcel" class="flex flex-col h-screen bg-white dark:bg-gray-900">
    <div class="flex items-center justify-between p-3 border-b border-gray-100 dark:border-gray-800">
      <NuxtLink to="/">
        <img :src="orgIconUrl || '/assets/logo-128.png'" alt="BOW" class="h-8 max-w-[120px] object-contain cursor-pointer" />
      </NuxtLink>
      <UDropdown :items="menuItems" :popper="{ placement: 'bottom-end' }">
        <UButton color="white" trailing-icon="i-heroicons-bars-3" />
        <template #monitoring="{ item }">
          <ActivityIcon class="w-4 h-4 text-ink-muted" />
          <span class="truncate">{{ item.label }}</span>
        </template>
        <template #mcp="{ item }">
          <McpIcon class="w-4 h-4 text-ink-muted" />
          <span class="truncate">{{ item.label }}</span>
        </template>
      </UDropdown>
    </div>
    <div class="flex-1 flex flex-col justify-center px-3">
      <div class="ps-4">
        <h2 class="text-3xl font-bold text-gray-900 dark:text-white text-start">{{ orgAIAnalystName || $t('home.title') }}</h2>
        <p class="text-base text-gray-500 dark:text-gray-400 text-start mt-1">
          {{ $t('home.subtitle') }}
        </p>
      </div>
      <div class="mt-4">
        <PromptBoxV2 @update:available-folders="scopeFolders = $event" @update:available-data-sources="scopeAgents = $event" allow-folder-scope :initial-folder-ids="[...selectedFolders]" @update:folder-ids="selectFolders"
          :textareaContent="textareaContent"
          :initialSelectedDataSources="selectedDataSources"
          :compact="true"
          @update:modelValue="handlePromptUpdate"
          @update:selectedDataSources="onAgentScopeChanged"
          @openInstructions="showInstructionsModal = true"
        />
      </div>
    </div>
  </div>

  <!-- Normal mode -->
  <div v-else class="flex flex-col min-h-screen bg-white dark:bg-gray-900 relative">

    <!-- The organization's own picture (Settings → Branding), along the
         bottom of the page and faded into the page colour so the composer
         above it stays readable whatever the picture is. It replaces the
         stock grid and glow rather than sitting under them. -->
    <div
      v-if="brandPicture"
      class="brand-home-picture"
      :class="{ 'brand-home-picture--mirrored': brandPictureMirrored }"
      :style="brandPictureStyle"
      aria-hidden="true"
      data-testid="home-brand-picture"
    ></div>

    <!-- Add background div with grid -->
    <div v-if="!brandPicture" class="absolute inset-0 pointer-events-none"
         style="background-image: linear-gradient(to right, rgb(15 23 42 / 0.04) 1px, transparent 1px),
                linear-gradient(to bottom, rgb(15 23 42 / 0.04) 1px, transparent 1px);
                background-size: 24px 24px;
                mask-image: linear-gradient(to bottom, transparent, black);
                -webkit-mask-image: linear-gradient(to bottom, transparent, black);">
    </div>
    <!-- Mobile navigation is provided by the global mobile top bar in the
         default layout; the home page no longer renders its own duplicate. -->

    <!-- Phones only: on larger screens the same invite is the bar at the top
         of every page (layouts/default.vue). -->
    <div v-if="!isLoading" class="sm:hidden relative z-10 px-4 pt-5">
      <SharedTaskInvites />
    </div>

    <div v-if="isLoading" class="flex flex-col items-center justify-center flex-grow py-20">
      <Spinner class="h-4 w-4 text-ink-muted" />
      <p class="text-sm text-gray-500 dark:text-gray-400 mt-2">{{ $t('common.loading') }}</p>
    </div>

    <div v-else class="flex flex-col justify-center p-4 flex-grow md:w-2/3 text-center md:mx-auto">
      <div v-if="showSetupComplete" class="mb-10">
        <div class="mx-auto max-w-xl bg-green-50 dark:bg-green-950 border border-green-200 text-green-800 dark:text-green-300 text-sm rounded-lg px-3 py-2 flex items-center justify-center">
          <span class="me-2 flex items-center">
            <Icon name="heroicons-check" />
          </span>
          <span class="flex items-center">{{ $t('home.setupComplete') }}</span>
        </div>
      </div>
      <div class="w-full md:w-full mx-auto text-center mt-5 px-4">
        <img :src="orgIconUrl || '/assets/logo-128.png'" alt="BOW" class="h-14 max-w-[140px] object-contain mx-auto" />
        <!-- An organization's own greeting replaces the built-in one whole:
             it is a sentence the organization wrote, not a prefix. -->
        <!-- `dir="auto"`, not `v-text-dir`: that directive start-aligns its
             text, and these three lines are centred like the stock greeting.
             Each is a leaf with text in it, which is where `auto` is safe. -->
        <h1 v-if="brandGreeting" dir="auto" class="text-3xl mt-8 font-normal text-gray-900 dark:text-white" data-testid="home-greeting">
          {{ brandGreeting }}
        </h1>
        <h1 v-else class="text-3xl mt-8 font-normal text-gray-900 dark:text-white">
          {{ greeting }} {{ $t('home.whatCanIHelpWith') }}
        </h1>
        <p v-if="brandSubtitle" dir="auto" class="mt-3 text-base text-ink-muted" data-testid="home-subtitle">{{ brandSubtitle }}</p>
      </div>
      <!-- Same measure as the conversation the first prompt creates. This was
           `md:w-4/5` of a `md:w-2/3` parent and therefore uncapped — ~53% of
           the viewport, so the composer was ~1024px on a 1920px screen and
           then snapped to the report column the moment the report existed.
           The box you type into should not resize when you press enter. -->
      <div class="w-full max-w-chat mx-auto mt-5 rounded-lg relative z-20">
          <PromptBoxV2 @update:available-folders="scopeFolders = $event" @update:available-data-sources="scopeAgents = $event" allow-folder-scope :initial-folder-ids="[...selectedFolders]" @update:folder-ids="selectFolders"
              :textareaContent="textareaContent"
              :initialSelectedDataSources="selectedDataSources"
              @update:modelValue="handlePromptUpdate"
              @update:selectedDataSources="onAgentScopeChanged"
              @openInstructions="showInstructionsModal = true"
          />
      </div>
      <!-- Connectors this person still has to sign in to, before the starters:
           the AI can't use one until they do. z-[15]: its lists open over
           what follows, but under the prompt box's own menus (z-20). -->
      <div class="w-full max-w-chat mx-auto px-1 relative z-[15]">
        <ConnectorsSignInStrip />
      </div>
      <!-- Starter questions align to the composer's edges, not the page's. -->
      <div class="w-full max-w-chat mx-auto mt-0 space-x-3 space-y-3" v-if="resolvedDataSources">
        <DataSourceQuestionsHome
            :data_sources="resolvedDataSources"
            @update-content="updateTextarea"
        />
      </div>
      <p v-if="brandFooter" dir="auto" class="w-full max-w-chat mx-auto mt-6 px-4 text-xs text-ink-muted relative z-10" data-testid="home-footer">{{ brandFooter }}</p>

    </div>

    <!-- Existing content -->
    <div v-if="!isLoading" class="flex flex-col p-4 flex-grow md:w-1/3 md:mx-auto relative z-10">

      <div class="flex cursor-pointer flex-col text-sm w-full text-start mt-4 p-2 bg-white dark:bg-gray-900 rounded-md border border-gray-200 dark:border-gray-700 hover:shadow-md hover:border-blue-300"
        v-if="models.length === 0"
        @click="router.push('/settings/models')"
      >
        <div class="flex">
          <div class="w-4/5 pe-4">
            <p class="text-sm text-ink flex ">
              <LLMProviderIcon provider="openai" class="h-3 inline-block " />
              <LLMProviderIcon provider="anthropic" class="h-2 inline-block ms-2" />
              <span class="inline-block ms-2">{{ $t('home.connectYourLLM') }}</span>
            </p>
          </div>
          <div class="w-1/5 text-end">
            <button class="">
              <UIcon name="i-heroicons-arrow-right" />
            </button>
          </div>
        </div>
      </div>

        <div
        @click="router.push('/agents')"
        class="flex hidden cursor-pointer flex-col text-sm w-full text-start mt-4 p-2 bg-white dark:bg-gray-900 rounded-md border border-gray-200 dark:border-gray-700 hover:shadow-md hover:border-blue-300">
            <div class="flex">

                <div class="w-4/5 pe-4">
                    <p class="text-sm text-ink">
                        <DataSourceIcon type="snowflake" class="h-5 inline me-2" />
                        <DataSourceIcon type="salesforce" class="h-5 inline me-2" />
                        <span v-if="useCan('create_data_source')">
                          {{ $t('home.manageIntegrations') }}
                      </span>
                      <span v-else>
                          {{ $t('home.viewIntegrations') }}
                      </span>
                    </p>
                    <!-- Existing reports list can go here -->
                </div>
                <div class="w-1/5 text-end">
                    <button class="">
                        <UIcon name="i-heroicons-arrow-right" />
                    </button>
                </div>
            </div>
        </div>


    </div>



    <div v-if="!brandPicture" class="gradient-glow"></div>
  </div>

  <McpModal v-model="showMcpModal" />

  <!-- Instructions: the agent panel scoped to the prompt box's selection
       (auto-mode selects every agent, so it shows all), plus an always-present
       Global entry for instructions attached to no agent. -->
  <UModal v-model="showInstructionsModal" :ui="{ width: 'sm:max-w-3xl' }">
    <div class="h-[78vh] flex flex-col">
      <ReportAgentPanel
        :agents="instructionPanelAgents"
        :show-close="true"
        @close="showInstructionsModal = false"
        @starter-click="onInstructionStarter"
      />
    </div>
  </UModal>
</template>

<script setup lang="ts">
import { useModelLabels } from '~/composables/useModelLabels'
import { useRouter } from 'vue-router';
import { useExcel } from '~/composables/useExcel';
import { onMounted, nextTick } from 'vue';
import Spinner from '@/components/Spinner.vue'
import PromptBoxV2 from '~/components/prompt/PromptBoxV2.vue';
import ConnectorsSignInStrip from '~/components/connectors/ConnectorsSignInStrip.vue';
import McpModal from '~/components/McpModal.vue';
import SharedTaskInvites from '~/components/automations/SharedTaskInvites.vue';
import ReportAgentPanel from '~/components/report/ReportAgentPanel.vue';
import ActivityIcon from '~/components/icons/ActivityIcon.vue';
import McpIcon from '~/components/icons/McpIcon.vue';

import { useCan } from '~/composables/usePermissions'
const router = useRouter()
const { onboarding, fetchOnboarding } = useOnboarding()
const { selectedAgentObjects, selectedAgents, selectAgents, selectedFolders, selectFolders } = useAgent()
const previous_reports = ref<any[]>([])
const models = ref<any[]>([])
const isLoading = ref(true)
const hasLoadedModels = ref(false)

// What the prompt box opens with: the agents the user pinned, which under Auto
// is nothing at all. Handing it the resolved roster instead would render Auto
// as "all agents selected" and pin them onto the report this page creates.
const selectedDataSources = computed(() => selectedAgentObjects.value)
// What the selection resolves to today — for panels that need concrete agents
// to fetch/render against rather than a scope to send to the backend.
const scopeFolders = ref<import('~/composables/useAgentFolderOptions').AgentFolderOption[]>([])
const scopeAgents = ref<any[]>([])
const resolvedDataSources = computed(() => agentsInSelection(scopeAgents.value, selectedAgents.value, selectedFolders.value, scopeFolders.value))

// Picking agents in the prompt box IS the user's scope choice, so it feeds the
// shared selection and persists to their membership. Guarded against the round
// trip: the box mirrors `selectedDataSources` back on every prop sync, and
// re-setting the same ids would re-save on each keystroke-driven re-render.
const onAgentScopeChanged = (list: any[]) => {
  const ids = (list || []).map((ds: any) => String(ds.id))
  const current = [...selectedAgents.value]
  if (ids.length === current.length && ids.every((id, i) => id === current[i])) return
  selectAgents(ids)
}

// Instructions modal: the agents the panel shows = what the prompt box's scope
// resolves to (under Auto that's every agent) followed by an always-present
// "Global" entry for instructions attached to no agent.
const showInstructionsModal = ref(false)
const instructionPanelAgents = computed(() => [
  ...(resolvedDataSources.value || []),
  { id: '__global__', name: 'Global', isGlobal: true },
])
const onInstructionStarter = (starter: string) => {
  const nl = (starter || '').indexOf('\n')
  updateTextarea(nl === -1 ? starter : starter.slice(nl + 1).trim())
  showInstructionsModal.value = false
}

const { rememberModels } = useModelLabels()

const getModels = async () => {
  try {
    const response = await useMyFetch('/llm/models', {
        method: 'GET',
    });

    if (response.error.value) {
        throw new Error(`Could not fetch models: ${response.error.value}`);
    }

    const modelsData = (response.data.value as any[]) || [];
    models.value = modelsData;
    rememberModels(modelsData);
    return modelsData;
  } catch (error) {
    console.error('Failed to fetch models:', error);
    models.value = [];
    throw error;
  }
}

const { signIn, signOut, data: currentUser, status, lastRefreshedAt, getSession } = useAuth()
const { organization, ensureOrganization } = useOrganization()
const orgIconUrl = computed(() => {
  const orgId = organization.value?.id
  const orgs = (currentUser.value as any)?.organizations || []
  const org = orgs.find((o: any) => o.id === orgId) || orgs[0]
  return org?.icon_url || null
})

const greeting = computed(() => {
  const firstName = ((currentUser.value as any)?.name || '').trim().split(' ')[0]
  const hour = new Date().getHours()
  let timeOfDay = 'evening'
  if (hour < 12) timeOfDay = 'morning'
  else if (hour < 18) timeOfDay = 'afternoon'
  return firstName
    ? t(`home.greeting.${timeOfDay}`, { name: firstName })
    : t(`home.greetingNoName.${timeOfDay}`)
})

const orgAIAnalystName = computed(() => {
  const orgId = organization.value?.id
  const orgs = (currentUser.value as any)?.organizations || []
  const org = orgs.find((o: any) => o.id === orgId) || orgs[0]
  return org?.ai_analyst_name || t('home.title')
})

definePageMeta({
  layout: 'default',
  auth: true,
  permissions: ['view_reports']
})

const textContent = ref('')
const showOnboardingBanner = computed(() => {
  // If onboarding info not yet fetched, fallback to model/data heuristics below
  const steps = (onboarding.value as any)?.steps || {}
  const llmStatus = steps.llm_configured?.status
  const dataStatus = steps.data_source_created?.status
  // Show when not both done: (no llm and no data) OR (llm yes but data not done)
  if (llmStatus || dataStatus) {
    const llmDone = llmStatus === 'done'
    const dataDone = dataStatus === 'done'
    return !(llmDone && dataDone)
  }
  // Heuristic fallback: if no enabled models → prompt onboarding
  if (hasLoadedModels.value && models.value.filter(m => m.is_enabled).length === 0) return true
  return false
})


const { t, locale } = useI18n()
const { isMcpEnabled } = useOrgSettings()

// Organization branding (Settings → Branding). All of it is absent — and the
// page renders exactly as before — unless the organization set it.
const brand = useBrandTheme()
const brandGreeting = computed(() => {
  const firstName = ((currentUser.value as any)?.name || '').trim().split(' ')[0]
  return brand.greeting(locale.value, firstName)
})
const brandSubtitle = computed(() => brand.subtitle(locale.value))
const brandFooter = computed(() => brand.footer(locale.value))
const brandPicture = computed(() => brand.backgroundUrl.value)
const BRAND_PICTURE_POSITION = { left: 'left bottom', center: 'center bottom', right: 'right bottom' } as const
const brandPictureStyle = computed(() => ({
  backgroundImage: `url("${brandPicture.value}")`,
  backgroundPosition: BRAND_PICTURE_POSITION[brand.theme.value.home.background_focus] || BRAND_PICTURE_POSITION.center,
}))
// Mirroring flips the element, so the side kept in view flips with it.
const brandPictureMirrored = computed(() =>
  brand.theme.value.home.background_mirror_rtl && ['he', 'ar', 'fa', 'ur'].includes(locale.value))
const isAdmin = computed<boolean>(() => useCan('full_admin_access'))

const menuItems = computed(() => {
  const main: any[] = [
    { label: t('nav.reports'), icon: 'i-heroicons-chat-bubble-left-right', to: '/reports' },
    { label: t('nav.dashboards'), icon: 'i-heroicons-chart-bar-square', to: '/dashboards' },
    { label: t('nav.scheduled'), icon: 'i-heroicons-clock', to: '/scheduled-tasks' },
    { label: t('nav.instructions'), icon: 'i-heroicons-cube', to: '/agents' },
  ]
  if (isAdmin.value) {
    main.push({ label: t('nav.monitoring'), slot: 'monitoring', to: '/monitoring' })
  }

  const bottom: any[] = [
    { label: t('nav.dataAgents'), icon: 'i-heroicons-circle-stack', to: '/agents' },
    { label: t('nav.settings'), icon: 'i-heroicons-cog-6-tooth', to: '/settings' },
    { label: t('nav.documentation'), icon: 'i-heroicons-book-open', click: () => window.open('https://docs.bow.ai', '_blank') },
  ]
  if (isMcpEnabled.value && useCan('manage_settings')) {
    bottom.push({ label: t('nav.mcpServer'), slot: 'mcp', click: () => { showMcpModal.value = true } })
  }

  const identity: any[] = [
    { label: (currentUser.value as any)?.name, icon: 'i-heroicons-user' },
    { label: organization.value?.name, icon: 'i-heroicons-building-office' },
  ]

  return [
    main,
    bottom,
    identity,
    [{ label: t('auth.logout'), icon: 'i-heroicons-arrow-right-on-rectangle', click: () => { signOff() } }],
  ]
})

const showMcpModal = ref(false)

const { isExcel } = useExcel()

const textareaContent = ref('')

const updateTextarea = (content: string) => {
    textareaContent.value = content
}

const handlePromptUpdate = (value: string) => {
    textareaContent.value = value
}

const route = useRoute()
const showSetupComplete = computed(() => route.query.setup === 'done')

function withTimeout<T>(promise: Promise<T>, ms = 6000, label = 'request'): Promise<T | 'timeout'> {
  return new Promise((resolve) => {
    const timer = setTimeout(() => {
      console.warn(`${label} timed out after ${ms}ms`)
      resolve('timeout')
    }, ms)
    promise
      .then((v) => { clearTimeout(timer); resolve(v) })
      .catch((e) => { console.warn(`${label} failed:`, e); clearTimeout(timer); resolve('timeout') })
  })
}

onMounted(async () => {
  try {
    // Ensure organization is loaded first before making any API calls
    await withTimeout(ensureOrganization(), 6000, 'ensureOrganization')
    // Fetch onboarding state early for banner visibility
    try { await withTimeout(fetchOnboarding(), 6000, 'fetchOnboarding') } catch {}
    // If onboarding already started and not completed, redirect to correct step
    const ob = onboarding.value as any
    if (ob && !ob.completed && !ob.dismissed) {
      const step = ob.current_step
      if (step === 'llm_configured') router.replace('/onboarding/llm')
      else if (step === 'data_source_created') router.replace('/onboarding/data')
      else if (step === 'schema_selected') router.replace('/onboarding/data/schema')
      else if (step === 'instructions_added') router.replace('/onboarding/context')
      else router.replace('/onboarding')
      return
    }

    // Only proceed with API calls if organization is available
    // Note: agents are already loaded by the layout via initAgent()
    if (organization.value?.id) {
      await Promise.allSettled([
        withTimeout(getModels(), 6000, 'getModels'),
        withTimeout(getReports(), 6000, 'getReports')
      ])
    } else {
      console.warn('Organization not available, skipping API calls')
    }
  } catch (error) {
    console.error('Error during page initialization:', error)
  } finally {
    isLoading.value = false
    hasLoadedModels.value = true
  }
})

const getReports = async () => {
  try {
    const response = await useMyFetch('/reports', {
        method: 'GET',
    });

    if (response.error.value) {
        throw new Error(`Could not fetch reports: ${response.error.value}`);
    }

    const reportsData = (response.data.value as any[]) || [];
    previous_reports.value = reportsData;
    return reportsData;
  } catch (error) {
    console.error('Failed to fetch reports:', error);
    previous_reports.value = [];
    throw error;
  }
}


const subscription = computed(() => (currentUser.value as any)?.organizations?.find((org: any) => org.id === organization.value.id)?.subscription)


// Same as layouts/default.vue: redirect even when the logout call 401s
// (session already revoked from another tab/device).
async function signOff() {
  try {
    await signOut({ redirect: false })
  } catch {
    // Already signed out server-side.
  } finally {
    window.location.href = '/users/sign-in'
  }
}
</script>

<style scoped>
.brand-home-picture {
    position: absolute;
    inset-inline: 0;
    bottom: 0;
    height: min(46vh, 30rem);
    background-size: cover;
    background-repeat: no-repeat;
    pointer-events: none;
    z-index: 0;
    /* Opaque at the bottom edge, gone by the top: the picture has no upper
       border to align with anything, and text above it sits on the page
       colour rather than on the picture. */
    -webkit-mask-image: linear-gradient(to top, #000 0%, #000 22%, transparent 100%);
    mask-image: linear-gradient(to top, #000 0%, #000 22%, transparent 100%);
}

.brand-home-picture--mirrored {
    transform: scaleX(-1);
}

.gradient-glow {
    background-image: linear-gradient(45deg, #BE93C5, #7BC6CC, #DBE6F6);
    border-radius: 9999px;
    filter: blur(60px);
    height: 160px;
    left: 50%;
    pointer-events: none;
    position: absolute;
    bottom:-180px;
    transform: translate(-50%, -50%);
    transition: all 1s ease;
    width: 160px;
    z-index: 1;
    pointer-events: none;
    position: fixed;
}

@keyframes pulse {
  0% {
    transform: translate(-50%, -50%) scale(0.8);
    opacity: 0.1;
  }
  50% {
    transform: translate(-50%, -50%) scale(1);
    opacity: 0.15;
  }
  100% {
    transform: translate(-50%, -50%) scale(0.8);
    opacity: 0.1;
  }
}
</style>
