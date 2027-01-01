<template>
    <div>
        <SettingsLoading v-if="loading" />

        <UAlert v-if="error" color="red" variant="soft" icon="i-heroicons-exclamation-triangle" :title="error" />

        <!-- One list, one row per section; a section expands in place. -->
        <div v-if="!loading && !error" class="space-y-4">
            <UInput
                v-model="query"
                icon="i-heroicons-magnifying-glass"
                :placeholder="$t('settings.aiSettingsPage.searchPlaceholder')"
                color="gray"
                class="w-full"
                data-testid="ai-settings-search"
            >
                <template v-if="query" #trailing>
                    <button
                        type="button"
                        class="text-ink-muted hover:text-ink"
                        :aria-label="$t('settings.aiSettingsPage.clearSearch')"
                        @click="query = ''"
                    >
                        <Icon name="heroicons:x-mark" class="w-4 h-4" />
                    </button>
                </template>
            </UInput>

            <div v-if="visibleSections.length" class="rounded-lg border border-line divide-y divide-line overflow-hidden">
                <div
                    v-for="section in visibleSections"
                    :key="section.id"
                    :data-testid="`ai-section-${section.id}`"
                >
                    <button
                        type="button"
                        class="w-full flex items-center justify-between gap-4 px-5 py-4 text-start hover:bg-ink/[0.03] transition-colors"
                        :aria-expanded="isOpen(section.id)"
                        @click="toggleSection(section.id)"
                    >
                        <div class="min-w-0">
                            <div class="text-sm font-semibold text-ink flex items-center">
                                {{ $t(`settings.aiSettingsPage.sections.${section.id}.title`) }}
                                <Icon v-if="section.hasLocked" name="heroicons:lock-closed" class="ms-2 w-3.5 h-3.5 text-ink-muted" />
                            </div>
                            <div class="mt-0.5 text-sm text-ink-muted truncate">
                                {{ $t(`settings.aiSettingsPage.sections.${section.id}.description`) }}
                            </div>
                        </div>
                        <div class="flex items-center gap-3 shrink-0">
                            <span v-if="!isOpen(section.id)" class="hidden sm:inline text-xs text-ink-muted tabular-nums">
                                {{ sectionSummary(section) }}
                            </span>
                            <Icon
                                name="heroicons:chevron-down"
                                :class="['w-4 h-4 text-ink-muted transition-transform duration-fast', isOpen(section.id) ? 'rotate-180' : '']"
                            />
                        </div>
                    </button>

                    <div v-if="isOpen(section.id)" class="px-5 pb-6 pt-2 space-y-6">
                        <div v-if="section.id === 'retention'" class="space-y-1.5" data-testid="retention-notice">
                            <p class="flex items-center gap-1.5 text-xs font-medium text-amber-700 dark:text-amber-400">
                                <Icon name="heroicons:exclamation-triangle" class="w-3.5 h-3.5 shrink-0" />
                                {{ $t('settings.aiSettingsPage.retention.warning') }}
                            </p>
                            <p v-if="!retentionLicensed" class="flex items-center gap-1.5 text-xs text-ink-muted" data-testid="retention-enterprise">
                                <Icon name="heroicons:lock-closed" class="w-3.5 h-3.5 shrink-0" />
                                {{ $t('settings.aiSettingsPage.retention.enterpriseRequired') }}
                            </p>
                            <p v-if="retentionPreviewText" class="text-xs text-ink-muted tabular-nums" data-testid="retention-preview">
                                {{ retentionPreviewText }}
                            </p>
                        </div>
                        <template v-for="key in section.keys" :key="key">
                            <!-- Allow LLM See Data - highlighted, confirmation-gated -->
                            <div v-if="key === 'allow_llm_see_data'" data-testid="ai-setting-allow_llm_see_data" class="flex flex-col p-4 rounded-lg border border-amber-200 bg-amber-50/70 dark:border-amber-900/60 dark:bg-amber-950/40">
                                <div class="flex items-center justify-between gap-4">
                                    <div class="text-sm font-medium text-ink flex items-center">
                                        <Icon name="heroicons:shield-exclamation" class="me-2 w-4 h-4 text-amber-600 dark:text-amber-400" />
                                        {{ featureLabel('allow_llm_see_data', configFeatures.allow_llm_see_data.name) }}
                                        <UTooltip v-if="configFeatures.allow_llm_see_data.state === 'locked'" :text="$t('settings.aiSettingsPage.locked')">
                                            <Icon name="heroicons:lock-closed" class="ms-2 w-3.5 h-3.5 text-ink-muted" />
                                        </UTooltip>
                                    </div>
                                    <UToggle
                                        v-model="configFeatures.allow_llm_see_data.value"
                                        :disabled="!configFeatures.allow_llm_see_data.editable || configFeatures.allow_llm_see_data.state === 'locked'"
                                        @change="handleAllowLlmSeeDataChange"
                                    />
                                </div>
                                <p class="mt-1.5 text-sm text-ink-2 leading-relaxed">{{ featureDescription('allow_llm_see_data', configFeatures.allow_llm_see_data.description) }}</p>
                                <p class="mt-2 flex items-center gap-1.5 text-xs font-medium text-amber-700 dark:text-amber-400">
                                    <Icon name="heroicons:exclamation-triangle" class="w-3.5 h-3.5 shrink-0" />
                                    {{ $t('settings.aiSettingsPage.llmAccessWarning') }}
                                </p>
                            </div>
                            <!-- Permission mode: several fields in one setting -->
                            <ToolPermissionModeSetting
                                v-else-if="key === 'tool_permission_mode'"
                                :feature="configFeatures.tool_permission_mode"
                                :disabled="!configFeatures.tool_permission_mode.editable || configFeatures.tool_permission_mode.state === 'locked'"
                                @updated="(f: any) => { configFeatures.tool_permission_mode = f }"
                            />
                            <!-- Context profile and per-tool availability: one setting -->
                            <ContextProfileSetting
                                v-else-if="key === 'context_profile'"
                                :feature="configFeatures.context_profile"
                                :overrides-feature="configFeatures.context_tool_overrides"
                                :disabled="!configFeatures.context_profile.editable || configFeatures.context_profile.state === 'locked'"
                                @updated="(k: string, f: any) => { configFeatures[k] = f }"
                            />
                            <!-- Default decision model: a picker of the org's decision models -->
                            <DefaultDecisionModelSetting
                                v-else-if="key === 'default_decision_model_id'"
                                :feature="configFeatures.default_decision_model_id"
                                :label="featureLabel(key, configFeatures[key].name)"
                                :description="featureDescription(key, configFeatures[key].description)"
                                :child="!!FEATURE_PARENT[key]"
                                :disabled="!configFeatures.default_decision_model_id.editable || configFeatures.default_decision_model_id.state === 'locked'"
                                @updated="(f: any) => { configFeatures.default_decision_model_id = f }"
                            />
                            <!-- The judge's two models: one control -->
                            <JudgeModelsSetting
                                v-else-if="key === 'judge_first_model_id'"
                                :features="configFeatures as any"
                                :label-of="featureLabel"
                                :description-of="featureDescription"
                                @updated="(k: string, f: any) => { configFeatures[k] = f }"
                            />
                            <AiSettingRow
                                v-else
                                :setting-key="key"
                                :feature="configFeatures[key]"
                                :label="featureLabel(key, configFeatures[key].name)"
                                :description="featureDescription(key, configFeatures[key].description)"
                                :child="!!FEATURE_PARENT[key]"
                                :retention="RETENTION_KEYS.has(key)"
                                :min="NUMBER_BOUNDS[key]?.min"
                                :max="NUMBER_BOUNDS[key]?.max"
                                :no-limit="NO_LIMIT_KEYS.has(key) || SERVER_DEFAULT_KEYS.has(key)"
                                :empty-label="SERVER_DEFAULT_KEYS.has(key) ? $t('settings.aiSettingsPage.serverDefault') : undefined"
                                :options="SELECT_OPTIONS[key]?.map(v => ({ value: v, label: $t(`settings.aiSettingsPage.choices.${v}`) }))"
                                @change="updateConfigFeature(key, configFeatures[key])"
                            />
                        </template>
                        <JudgeChecks v-if="section.id === 'judge' && configFeatures.enable_llm_judgement?.value === true" />
                    </div>
                </div>
            </div>

            <SettingsEmpty
                v-else
                icon="i-heroicons-magnifying-glass"
                :title="query ? $t('settings.aiSettingsPage.noSearchResults') : $t('settings.aiSettingsPage.noSettings')"
                compact
            />
        </div>

        <!-- Confirmation Modal for Allow LLM See Data -->
        <UModal v-model="showLlmConfirmModal" :ui="{ width: 'sm:max-w-lg' }">
            <UCard :ui="{ body: { padding: 'p-6' }, header: { padding: 'px-6 py-4' }, footer: { padding: 'px-6 py-4' } }">
                <template #header>
                    <h3 class="text-lg font-semibold text-ink">
                        {{ pendingLlmValue ? $t('settings.aiSettingsPage.llmModalTitleEnable') : $t('settings.aiSettingsPage.llmModalTitleDisable') }}
                    </h3>
                </template>

                <div class="space-y-4">
                    <!-- Enable message -->
                    <p v-if="pendingLlmValue" class="text-sm text-ink-muted">
                        {{ $t('settings.aiSettingsPage.llmEnableMessage') }}
                    </p>

                    <!-- Disable message with impact list -->
                    <template v-else>
                        <p class="text-sm text-ink-muted">
                            {{ $t('settings.aiSettingsPage.llmDisableIntro') }}
                        </p>
                        <ul class="text-sm text-ink-muted space-y-2 ms-1">
                            <li class="flex items-start gap-2">
                                <Icon name="heroicons:x-circle" class="w-4 h-4 text-red-500 mt-0.5 flex-shrink-0" />
                                <i18n-t keypath="settings.aiSettingsPage.llmImpactInspect" tag="span">
                                    <template #tool><strong>{{ $t('settings.aiSettingsPage.llmImpactInspectTool') }}</strong></template>
                                </i18n-t>
                            </li>
                            <li class="flex items-start gap-2">
                                <Icon name="heroicons:arrow-trending-down" class="w-4 h-4 text-amber-500 mt-0.5 flex-shrink-0" />
                                <span>{{ $t('settings.aiSettingsPage.llmImpactAccuracy') }}</span>
                            </li>
                            <li class="flex items-start gap-2">
                                <Icon name="heroicons:eye-slash" class="w-4 h-4 text-ink-muted mt-0.5 flex-shrink-0" />
                                <span>{{ $t('settings.aiSettingsPage.llmImpactColumns') }}</span>
                            </li>
                            <li class="mt-2 text-xs">
                            <UAlert :description="$t('settings.aiSettingsPage.llmFileUploadsNote')" class="text-xs" />
                        </li>
                        </ul>
                    </template>

                    <div class="pt-2">
                        <i18n-t keypath="settings.aiSettingsPage.llmConfirmLabel" tag="label" class="block text-sm text-ink-muted mb-2">
                            <template #phrase><span class="font-mono bg-surface-muted px-1.5 py-0.5 rounded">{{ $t('settings.aiSettingsPage.llmConfirmPhrase') }}</span></template>
                        </i18n-t>
                        <UInput
                            v-model="llmConfirmText"
                            :placeholder="$t('settings.aiSettingsPage.llmConfirmPlaceholder')"
                            color="blue"
                            class="w-full"
                            @keyup.enter="confirmLlmChange"
                        />
                    </div>
                </div>

                <template #footer>
                    <div class="flex justify-end gap-3">
                        <UButton color="gray" variant="ghost" @click="cancelLlmChange">
                            {{ $t('settings.aiSettingsPage.cancel') }}
                        </UButton>
                        <UButton
                            :color="pendingLlmValue ? 'blue' : 'red'"
                            :disabled="llmConfirmText !== $t('settings.aiSettingsPage.llmConfirmPhrase')"
                            @click="confirmLlmChange"
                        >
                            {{ $t('settings.aiSettingsPage.confirm') }}
                        </UButton>
                    </div>
                </template>
            </UCard>
        </UModal>
    </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, watch } from 'vue'
import { useToast } from '#imports'
import AiSettingRow from '~/components/settings/AiSettingRow.vue'
import ToolPermissionModeSetting from '~/components/settings/ToolPermissionModeSetting.vue'
import ContextProfileSetting from '~/components/settings/ContextProfileSetting.vue'
import DefaultDecisionModelSetting from '~/components/settings/DefaultDecisionModelSetting.vue'
import JudgeChecks from '~/components/settings/JudgeChecks.vue'
import JudgeModelsSetting from '~/components/settings/JudgeModelsSetting.vue'
import SettingsLoading from '~/components/settings/SettingsLoading.vue'
import SettingsEmpty from '~/components/settings/SettingsEmpty.vue'

// Define feature interface matching backend FeatureConfig
interface Feature {
    name: string
    description: string
    value: any
    state: 'enabled' | 'disabled' | 'locked'
    editable: boolean
    is_lab: boolean
}

// Define response interface for better type safety
interface SettingsResponse {
    config?: {
        [key: string]: any
    }
}

definePageMeta({ auth: true, permissions: ['manage_settings'] })

const { t, te } = useI18n()

// Feature labels come from the backend as English literals (and are persisted
// into organization_settings.config on save, so a stored row can hold a stale
// English string). Translate off the stable setting KEY instead, and fall back
// to whatever the API sent when a locale has no entry yet — that keeps new
// backend settings readable instead of blank.
const featureLabel = (key: string, fallback?: string): string => {
    const path = `settings.aiSettingsPage.features.${key}.name`
    return te(path) ? t(path) : (fallback || key)
}
const featureDescription = (key: string, fallback?: string): string => {
    const path = `settings.aiSettingsPage.features.${key}.description`
    return te(path) ? t(path) : (fallback || '')
}
// Server-enforced ranges of number settings, mirrored on the input.
const NUMBER_BOUNDS: Record<string, { min: number, max: number }> = {
    llm_preview_max_cell_chars: { min: 100, max: 48000 },
    sandbox_llm_max_values: { min: 1, max: 50000 },
    sandbox_llm_max_values_background: { min: 1, max: 2000000 },
    sandbox_llm_cache_days: { min: 0, max: 3650 },
    broadcast_whatsapp_wait_days: { min: 1, max: 30 },
    judge_recheck_percent: { min: 0, max: 100 },
}
// Last value the server accepted per setting (restored when a save fails).
const savedValues = ref<Record<string, any>>({})
const loading = ref(true)
const error = ref('')

// Free-text filter over the settings. Matches a setting's translated name or
// description, or a section's title/description (which shows the whole
// section). Matching sections are force-expanded while a query is active.
const query = ref('')
const q = computed(() => query.value.trim().toLowerCase())

const keyMatches = (key: string): boolean => {
    if (!q.value) return true
    const f = configFeatures.value[key]
    return featureLabel(key, f?.name).toLowerCase().includes(q.value)
        || featureDescription(key, f?.description).toLowerCase().includes(q.value)
}
const sectionMatches = (id: string): boolean => {
    if (!q.value) return false
    const titlePath = `settings.aiSettingsPage.sections.${id}.title`
    const descPath = `settings.aiSettingsPage.sections.${id}.description`
    const title = te(titlePath) ? t(titlePath) : ''
    const desc = te(descPath) ? t(descPath) : ''
    return title.toLowerCase().includes(q.value) || desc.toLowerCase().includes(q.value)
}

// Confirmation modal state
const showLlmConfirmModal = ref(false)
const llmConfirmText = ref('')
const pendingLlmValue = ref(false)

// Settings that only apply while a parent toggle is on. They are hidden while
// the parent is off and rendered right after it, indented, when it is on.
const FEATURE_PARENT: Record<string, string> = {
    enable_artifact_verification: 'allow_llm_see_data',
    enable_demo_data_generation: 'enable_training_mode',
    custom_table_max_rows: 'enable_custom_queries',
    custom_table_max_gb: 'enable_custom_queries',
    custom_table_max_scan_gb: 'enable_custom_queries',
    custom_table_max_requests: 'enable_custom_queries',
    custom_table_max_minutes: 'enable_custom_queries',
    ml_training_row_limit: 'enable_ml_training',
    judge_first_model_id: 'enable_llm_judgement',
    judge_recheck_percent: 'enable_llm_judgement',
    sandbox_web_fetch_max_urls: 'enable_sandbox_web_fetch',
    sandbox_browser_allow_mutating_requests: 'enable_sandbox_browser',
    sandbox_browser_max_pages: 'enable_sandbox_browser',
    sandbox_lists_max_rows: 'enable_sandbox_lists',
    sandbox_llm_max_values: 'enable_sandbox_llm',
    sandbox_llm_max_values_background: 'enable_sandbox_llm',
    sandbox_llm_cache_days: 'enable_sandbox_llm',
    background_tools_max_per_report: 'enable_background_tools',
    background_tools_max_per_org: 'enable_background_tools',
    checkins_max_per_user_per_week: 'enable_agent_checkins',
    checkins_max_runs_per_org_per_day: 'enable_agent_checkins',
    ai_suggestion_expiry_days: 'enable_agent_dreaming',
    max_webhooks: 'allow_report_webhooks',
    webhook_rate_limit_per_min: 'allow_report_webhooks',
    webhook_rate_limit_per_hour: 'allow_report_webhooks',
    broadcast_max_recipients: 'enable_broadcasts',
    broadcast_max_per_day: 'enable_broadcasts',
    broadcast_second_approver_above: 'enable_broadcasts',
    broadcast_allow_email: 'enable_broadcasts',
    broadcast_allow_slack: 'enable_broadcasts',
    broadcast_allow_whatsapp: 'enable_broadcasts',
    watch_min_interval_minutes: 'enable_watches',
    watch_max_active_per_user: 'enable_watches',
    watch_shared_min_interval_minutes: 'enable_watches',
    watch_max_people_per_shared: 'enable_watches',
    watch_max_runs_per_day: 'enable_watches',
    watch_history_days: 'enable_watches',
    broadcast_whatsapp_wait_days: 'enable_broadcasts',
    broadcast_allow_external: 'enable_broadcasts',
    broadcast_external_domains: 'enable_broadcasts',
    broadcast_allow_auto_send: 'enable_broadcasts',
    broadcast_allow_ai: 'enable_broadcasts',
    broadcast_model: 'enable_broadcasts',
    broadcast_monthly_budget_usd: 'enable_broadcasts',
    broadcast_max_attachment_mb: 'enable_broadcasts',
    broadcast_send_window: 'enable_broadcasts',
    broadcast_retention_days: 'enable_broadcasts',
    broadcast_require_source_access: 'enable_broadcasts',
}

// Page layout: settings grouped by what an admin is deciding, in display
// order. Keys are top-level FeatureConfig fields on OrganizationSettingsConfig.
// Dependents (FEATURE_PARENT) are placed automatically after their parent.
// A backend setting not listed here lands in "other" so it never disappears.
const SECTIONS: { id: string, keys: string[] }[] = [
    { id: 'data', keys: ['allow_llm_see_data', 'enable_web_fetch', 'enforce_private_connectors', 'allow_admin_private_content'] },
    { id: 'capabilities', keys: ['enable_training_mode', 'model_training', 'enable_bow_help', 'enable_agent_notes', 'enable_custom_queries', 'enable_artifact_resources', 'enable_follow_ups', 'enable_voice_input', 'show_world'] },
    // What generated code (create_data) may do beyond querying. All off by default.
    { id: 'sandbox', keys: ['enable_sandbox_web_fetch', 'enable_sandbox_browser', 'enable_sandbox_lists', 'enable_sandbox_llm', 'enable_load_step', 'enable_ml_training', 'landlock'] },
    { id: 'judge', keys: ['enable_llm_judgement'] },
    { id: 'learning', keys: ['enable_user_memory', 'suggest_instructions', 'auto_suggest_evals', 'enable_agent_dreaming', 'enable_agent_checkins'] },
    { id: 'tools', keys: ['default_decision_model_id', 'context_profile', 'enable_mcp_tools', 'tools_max', 'defer_builtin_tools', 'tool_permission_mode', 'enable_background_tools'] },
    { id: 'sub_agents', keys: ['enable_sub_agents', 'sub_agent_posture', 'sub_agent_max_steps', 'sub_agent_max_tokens', 'sub_agent_deadline_minutes', 'sub_agent_concurrency', 'sub_agent_max_per_wave', 'sub_agent_model', 'sub_agent_allow_model_override'] },
    // How many prompts each user may send (each user has their own budget).
    { id: 'rate_limits', keys: ['prompt_rate_limit_per_minute', 'prompt_rate_limit_per_hour', 'prompt_rate_limit_per_day'] },
    { id: 'limits', keys: ['limit_row_count', 'mcp_create_data_preview_rows', 'llm_preview_max_cell_chars', 'agent_max_steps', 'agent_loop_retries', 'limit_code_retries', 'ai_tool_concurrency', 'query_timeout_seconds', 'max_concurrent_queries_per_connection', 'enable_query_cost_check', 'max_instructions_in_context', 'smart_instructions_on_demand', 'top_k_schema', 'top_k_schema_columns', 'top_k_metadata_resources', 'agent_roster_top_k'] },
    // One message to many people, each with their own numbers (broadcasts).
    { id: 'broadcasts', keys: ['enable_broadcasts'] },
    // Queries checked on a schedule against a rule.
    { id: 'watches', keys: ['enable_watches'] },
    { id: 'workspace', keys: ['allow_public_sharing', 'allow_access_requests', 'allow_user_api_keys', 'allow_report_webhooks', 'allow_forks', 'dashboard_prerun_with_user_signins', 'dashboard_prerun_max_people'] },
    // Nightly deletes, for good. The *_retention_days in RETENTION_KEYS show
    // 0 (off) as an empty "Keep forever" field; see app/services/retention/.
    { id: 'retention', keys: ['report_retention_days', 'artifact_retention_days', 'file_retention_days', 'step_retention_days'] },
]

const RETENTION_KEYS = new Set(['report_retention_days', 'artifact_retention_days', 'file_retention_days'])
// Rate limits where 0 means "no limit" and shows as an empty "No limit" field.
const NO_LIMIT_KEYS = new Set([
    'prompt_rate_limit_per_minute', 'prompt_rate_limit_per_hour', 'prompt_rate_limit_per_day',
    'webhook_rate_limit_per_min', 'webhook_rate_limit_per_hour',
])
// Settings where 0 means "use the server's default" and shows as an empty
// field labelled so (the cache refresh timeout; see fast/limits.py OPTIONAL).
const SERVER_DEFAULT_KEYS = new Set(['custom_table_max_minutes'])
// Settings picked from a fixed set of choices (labels: aiSettingsPage.choices.*).
const SELECT_OPTIONS: Record<string, string[]> = {
    landlock: ['default', 'yes', 'no'],
}
// Report and dashboard retention are enterprise (license feature
// `data_retention`, enforced by the backend too); file retention is not.
// The license loads after a hard reload, so the lock is watched, not set once.
const ENTERPRISE_RETENTION_KEYS = ['report_retention_days', 'artifact_retention_days']
const { hasFeature } = useEnterprise()
const retentionLicensed = computed(() => hasFeature('data_retention'))
const applyRetentionLock = () => {
    for (const key of ENTERPRISE_RETENTION_KEYS) {
        const f = configFeatures.value[key]
        if (!f) continue
        if (!retentionLicensed.value) f.state = 'locked'
        else if (f.state === 'locked') f.state = f.value ? 'enabled' : 'disabled'
    }
}

// What tonight's retention run would delete with the saved settings.
interface RetentionPreview { reports: number, artifacts: number, files: number }
const retentionPreview = ref<RetentionPreview | null>(null)
const loadRetentionPreview = async () => {
    try {
        const { data, status } = await useMyFetch('/api/organization/retention/preview', { method: 'GET' })
        if (status.value === 'success') retentionPreview.value = data.value as RetentionPreview
    } catch {
        retentionPreview.value = null
    }
}
const retentionPreviewText = computed(() => {
    const p = retentionPreview.value
    if (!p) return ''
    if (!p.reports && !p.artifacts && !p.files) return t('settings.aiSettingsPage.retention.previewNone')
    return t('settings.aiSettingsPage.retention.preview', { reports: p.reports, artifacts: p.artifacts, files: p.files })
})

// Org settings that have a dedicated control elsewhere (LLM page: router and
// fallback, with their license gate; Integrations: MCP endpoint and Excel
// add-in). Not repeated here so there is one place to change each.
const MANAGED_ELSEWHERE = new Set(['model_routing', 'model_routing_decision', 'llm_fallback', 'mcp_enabled', 'enable_excel_addin'])

// Settings with no UI for now. enable_file_upload is not enforced yet (the
// upload routes and the attach button ignore it), so a switch here would
// promise a control it does not provide.
const HIDDEN = new Set(['enable_file_upload', 'model_training'])

// Settings rendered inside another setting's control (ContextProfileSetting
// shows the per-tool overrides under the profile; JudgeModelsSetting shows
// both of the judge's models).
const RENDERED_WITH = new Set(['context_tool_overrides', 'judge_second_model_id'])

const configFeatures = ref<Record<string, Feature>>({})
watch(retentionLicensed, applyRetentionLock)

interface Section { id: string, keys: string[], total: number, on: number, booleans: number, hasLocked: boolean }

const visibleSections = computed<Section[]>(() => {
    const cfg = configFeatures.value
    const placed = new Set<string>([...MANAGED_ELSEWHERE, ...HIDDEN, ...RENDERED_WITH, ...Object.keys(FEATURE_PARENT)])
    const groups = SECTIONS.map(s => ({ id: s.id, keys: s.keys.filter(k => cfg[k] && (k !== 'model_training' || hasFeature('model_training'))) }))
    for (const g of groups) g.keys.forEach(k => placed.add(k))
    const other = Object.keys(cfg).filter(k => !placed.has(k))
    if (other.length) groups.push({ id: 'other', keys: other })

    return groups.map(g => {
        const keys: string[] = []
        const all: string[] = []
        const sMatch = sectionMatches(g.id)
        for (const key of g.keys) {
            // Dependents present for this parent, under the current on/off rule.
            const childKeys: string[] = []
            for (const child in FEATURE_PARENT) {
                if (FEATURE_PARENT[child] !== key || !cfg[child]) continue
                all.push(child)
                // Dependents follow their parent, only while the parent is on.
                if (cfg[key].value === true) childKeys.push(child)
            }
            // When searching: a matching section (or parent) shows all its
            // settings; otherwise only the settings that match stay.
            const parentShown = sMatch || keyMatches(key)
            const shownChildren = childKeys.filter(c => parentShown || keyMatches(c))
            if (q.value && !parentShown && shownChildren.length === 0) continue
            keys.push(key)
            all.push(key)
            keys.push(...shownChildren)
        }
        // The collapsed-header summary counts the section's own settings;
        // dependents only matter for the lock hint.
        const top = g.keys.map(k => cfg[k])
        const booleans = top.filter(f => typeof f.value === 'boolean')
        return {
            id: g.id,
            keys,
            total: top.length,
            on: booleans.filter(f => f.value === true).length,
            booleans: booleans.length,
            hasLocked: all.some(k => cfg[k].state === 'locked'),
        }
    }).filter(g => g.keys.length > 0)
})

const sectionSummary = (s: Section): string => s.booleans > 0
    ? t('settings.aiSettingsPage.sectionSummaryOn', { n: s.total, on: s.on })
    : t('settings.aiSettingsPage.sectionSummary', { n: s.total })

// Which sections are expanded. Data access starts open (it holds the risky
// toggle); the choice is a per-browser convenience, so storage is optional.
const OPEN_STORAGE_KEY = 'bow.aiSettings.openSections'
const openSections = ref<string[]>(['data'])
// A query force-expands every section still showing, so matches are visible
// without a click; the saved per-browser open state returns once it clears.
const isOpen = (id: string) => q.value ? true : openSections.value.includes(id)
const toggleSection = (id: string) => {
    openSections.value = isOpen(id) ? openSections.value.filter(s => s !== id) : [...openSections.value, id]
    try { localStorage.setItem(OPEN_STORAGE_KEY, JSON.stringify(openSections.value)) } catch {}
}

const toast = useToast()

// The app-wide settings cache (useOrgSettings) is fetched once per session and
// drives what other pages show (e.g. the World switch on Agents). Write each
// saved feature into it so the change shows up without a reload.
const { settings: orgSettings } = useOrgSettings()

// Fetch organization settings
const fetchSettings = async () => {
    loading.value = true
    error.value = ''
    try {
        const response = await useMyFetch('/api/organization/settings')

        if (response.status.value !== 'success') {
            const errorData = response.error?.value?.data || { message: t('settings.aiSettingsPage.fetchError') }
            throw new Error(errorData.message || errorData.detail || t('settings.aiSettingsPage.fetchError'))
        }

        const data = response.data.value as SettingsResponse

        // Top-level FeatureConfig entries. ai_features is a legacy dict of
        // agent toggles with no UI.
        const allConfig = data.config || {}
        const generalConfig: Record<string, Feature> = {}

        for (const key in allConfig) {
            if (key !== 'ai_features' && typeof allConfig[key] === 'object' && allConfig[key]?.name) {
                generalConfig[key] = allConfig[key] as Feature
            }
        }
        configFeatures.value = generalConfig
        savedValues.value = Object.fromEntries(Object.entries(generalConfig).map(([k, f]) => [k, f.value]))
        applyRetentionLock()

    } catch (err: any) {
        error.value = err.message || t('settings.aiSettingsPage.fetchErrorGeneric')
        toast.add({
            title: t('settings.aiSettingsPage.toastFetchTitle'),
            description: error.value,
            color: 'red',
            timeout: 5000,
            icon: 'i-heroicons-exclamation-circle'
        })
    } finally {
        loading.value = false
    }
}

// Update general config feature setting
const updateConfigFeature = async (featureKey: string, feature: Feature) => {
    // A toggle has already flipped, so its previous value is the opposite; a
    // number/text field is restored to the last value the server accepted, so
    // a refused value never changes the row's kind (number input -> toggle).
    const originalValue = typeof feature.value === 'boolean' ? !feature.value : savedValues.value[featureKey]
    try {
        const payload = {
            config: {
                [featureKey]: {
                    value: configFeatures.value[featureKey].value
                }
            }
        }

        const response = await useMyFetch('/api/organization/settings', {
            method: 'PUT',
            headers: {
                'Content-Type': 'application/json'
            },
            body: JSON.stringify(payload)
        })

        if (response.status.value !== 'success') {
            const errorData = response.error?.value?.data || { message: t('settings.aiSettingsPage.updateError') }
            throw new Error(errorData.message || errorData.detail || t('settings.aiSettingsPage.updateError'))
        }

        // Update the local state from response
        const updatedConfig = (response.data?.value as SettingsResponse)?.config
        if (RETENTION_KEYS.has(featureKey)) loadRetentionPreview()
        if (updatedConfig?.[featureKey]) {
            configFeatures.value[featureKey] = updatedConfig[featureKey] as Feature
            savedValues.value[featureKey] = (updatedConfig[featureKey] as Feature).value
            if (orgSettings.value?.config) orgSettings.value.config[featureKey] = updatedConfig[featureKey]
        } else {
            // Fallback: manually update state based on new value
            configFeatures.value[featureKey].state = configFeatures.value[featureKey].value ? 'enabled' : 'disabled'
        }

        toast.add({
            title: t('settings.aiSettingsPage.toastSuccessTitle'),
            description: t('settings.aiSettingsPage.toastSuccessBody', {
                name: featureLabel(featureKey, feature.name),
                state: feature.value ? t('settings.aiSettingsPage.stateEnabled') : t('settings.aiSettingsPage.stateDisabled')
            }),
            color: 'green',
            timeout: 3000
        })
    } catch (err: any) {
        // Revert the toggle
        configFeatures.value[featureKey].value = originalValue
        configFeatures.value[featureKey].state = originalValue ? 'enabled' : 'disabled'

        // A refused save is reported in the toast only: the page-level error
        // hides every section, leaving the admin nothing to correct.
        toast.add({
            title: t('settings.aiSettingsPage.toastUpdateTitle'),
            description: err.message || t('settings.aiSettingsPage.updateErrorGeneric'),
            color: 'red',
            timeout: 5000,
            icon: 'i-heroicons-exclamation-circle'
        })
    }
}

// Handle allow_llm_see_data toggle - requires confirmation
const handleAllowLlmSeeDataChange = () => {
    // Store the new value and revert toggle until confirmed
    pendingLlmValue.value = configFeatures.value.allow_llm_see_data.value
    // Revert the toggle visually until confirmed
    configFeatures.value.allow_llm_see_data.value = !pendingLlmValue.value
    llmConfirmText.value = ''
    showLlmConfirmModal.value = true
}

// Confirm the allow_llm_see_data change
const confirmLlmChange = async () => {
    if (llmConfirmText.value !== t('settings.aiSettingsPage.llmConfirmPhrase')) {
        toast.add({
            title: t('settings.aiSettingsPage.toastConfirmRequiredTitle'),
            description: t('settings.aiSettingsPage.toastConfirmRequiredBody'),
            color: 'amber',
            timeout: 3000,
            icon: 'i-heroicons-exclamation-triangle'
        })
        return
    }

    // Apply the pending value
    configFeatures.value.allow_llm_see_data.value = pendingLlmValue.value
    showLlmConfirmModal.value = false
    llmConfirmText.value = ''

    // Now update the setting
    await updateConfigFeature('allow_llm_see_data', configFeatures.value.allow_llm_see_data)
}

// Cancel the allow_llm_see_data change
const cancelLlmChange = () => {
    showLlmConfirmModal.value = false
    llmConfirmText.value = ''
    // Toggle stays at original value (already reverted in handleAllowLlmSeeDataChange)
}

// Fetch settings when the component is mounted
onMounted(async () => {
    try {
        const saved = JSON.parse(localStorage.getItem(OPEN_STORAGE_KEY) || 'null')
        if (Array.isArray(saved)) openSections.value = saved
    } catch {}
    await fetchSettings()
    await loadRetentionPreview()
})
</script>
