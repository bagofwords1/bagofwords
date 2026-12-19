<template>
    <div data-testid="branding-page">
        <SettingsLoading v-if="loading" />

        <UAlert v-if="error" color="red" variant="soft" icon="i-heroicons-exclamation-triangle" :title="error" />

        <form v-if="!loading && !error" novalidate @submit.prevent="save">
            <!-- The whole app is the preview: the draft is painted as it is
                 edited, for this admin only, until it is saved or discarded. -->
            <div
                v-if="dirty"
                class="mb-8 flex items-start gap-2 rounded-lg border border-line bg-surface-subtle px-3 py-2.5 text-sm text-ink-2"
                role="status"
                data-testid="branding-preview-note"
            >
                <UIcon name="i-heroicons-eye" class="mt-0.5 h-4 w-4 shrink-0 text-ink-muted" />
                <span>{{ $t('branding.previewNote') }}</span>
            </div>

            <!-- Starter themes: one click fills the look below, which the admin
                 then edits. Nothing is saved until Save, and the tagline, the
                 home page and the logo option are left as they are. -->
            <SettingsSection :title="$t('branding.presets.title')" :description="$t('branding.presets.hint')">
                <div class="grid grid-cols-2 gap-3 sm:grid-cols-4" role="group" :aria-label="$t('branding.presets.title')">
                    <button
                        v-for="preset in presets"
                        :key="preset.key"
                        type="button"
                        :aria-pressed="activePreset === preset.key"
                        :data-testid="`branding-preset-${preset.key}`"
                        class="no-press group flex flex-col overflow-hidden rounded-lg border text-start transition-colors"
                        :class="activePreset === preset.key ? 'border-blue-500 ring-1 ring-blue-500' : 'border-line hover:border-line-strong'"
                        @click="usePreset(preset)"
                    >
                        <!-- A sketch of the theme, in the theme's own colours:
                             inline styles on purpose, so a card shows its preset
                             whatever theme the page itself is wearing.
                             `data-bow-stock` tells tools/agent/branding_leaks.mjs
                             these literals are meant. -->
                        <span class="flex h-14 items-end gap-1.5 px-3 pb-2.5" :style="{ backgroundColor: preset.page }" aria-hidden="true" data-bow-stock>
                            <span class="h-2 w-10" :style="{ backgroundColor: preset.ink, borderRadius: preset.corner }"></span>
                            <span class="h-2 w-5 opacity-50" :style="{ backgroundColor: preset.ink, borderRadius: preset.corner }"></span>
                            <span class="ms-auto h-5 w-9" :style="{ backgroundColor: preset.accent, borderRadius: preset.corner }"></span>
                        </span>
                        <span class="flex items-center justify-between gap-2 border-t border-line bg-surface px-3 py-2">
                            <span class="truncate text-sm font-medium text-ink">{{ $t(preset.label) }}</span>
                            <UIcon v-if="activePreset === preset.key" name="i-heroicons-check" class="h-4 w-4 shrink-0 text-blue-600 dark:text-blue-400" />
                        </span>
                    </button>
                </div>
            </SettingsSection>

            <SettingsSection :title="$t('branding.sections.appearance')" :description="$t('branding.sections.appearanceHint')">
                <SettingsRow :label="$t('branding.mode.label')" :description="$t('branding.mode.description')" stacked>
                    <div class="inline-flex rounded-md border border-line-strong p-0.5 bg-surface" role="radiogroup" :aria-label="$t('branding.mode.label')">
                        <button
                            v-for="option in modeOptions"
                            :key="option.value"
                            type="button"
                            role="radio"
                            :aria-checked="draft.mode === option.value"
                            :data-testid="`branding-mode-${option.value}`"
                            class="no-press inline-flex items-center gap-1.5 rounded px-3 py-1.5 text-sm transition-colors"
                            :class="draft.mode === option.value ? 'bg-surface-muted text-ink font-medium' : 'text-ink-muted hover:text-ink'"
                            @click="draft.mode = option.value"
                        >
                            <UIcon :name="option.icon" class="h-4 w-4" />
                            {{ option.label }}
                        </button>
                    </div>
                </SettingsRow>

                <SettingsRow :label="$t('branding.accent.label')" :description="$t('branding.accent.description')" stacked>
                    <BrandColorField
                        v-model="draft.accent"
                        :label="$t('branding.accent.label')"
                        :clear-label="$t('branding.useDefault')"
                        fallback="#2563eb"
                        test-id="branding-accent"
                        @update:invalid="invalidAccent = $event"
                    />
                    <p v-if="invalidAccent" class="mt-1.5 text-xs text-red-600 dark:text-red-400" data-testid="branding-accent-error">{{ $t('branding.invalidColor') }}</p>
                </SettingsRow>

                <SettingsRow
                    :label="$t('branding.background.label')"
                    :description="draft.mode === 'dark' ? $t('branding.background.description') : $t('branding.background.needsDark')"
                    stacked
                >
                    <BrandColorField
                        v-model="draft.background"
                        :label="$t('branding.background.label')"
                        :clear-label="$t('branding.useDefault')"
                        fallback="#111827"
                        :disabled="draft.mode !== 'dark'"
                        test-id="branding-background"
                        @update:invalid="invalidBackground = $event"
                    />
                    <p v-if="invalidBackground" class="mt-1.5 text-xs text-red-600 dark:text-red-400">{{ $t('branding.invalidColor') }}</p>
                    <p v-else-if="backgroundTooLight" class="mt-1.5 text-xs text-red-600 dark:text-red-400" data-testid="branding-background-error">{{ $t('branding.background.tooLight') }}</p>
                </SettingsRow>

                <SettingsRow :label="$t('branding.radius.label')" stacked>
                    <div class="inline-flex rounded-md border border-line-strong p-0.5 bg-surface" role="radiogroup" :aria-label="$t('branding.radius.label')">
                        <button
                            v-for="option in radiusOptions"
                            :key="option.value"
                            type="button"
                            role="radio"
                            :aria-checked="draft.radius === option.value"
                            :data-testid="`branding-radius-${option.value}`"
                            class="no-press rounded px-3 py-1.5 text-sm transition-colors"
                            :class="draft.radius === option.value ? 'bg-surface-muted text-ink font-medium' : 'text-ink-muted hover:text-ink'"
                            @click="draft.radius = option.value"
                        >
                            {{ option.label }}
                        </button>
                    </div>
                </SettingsRow>
            </SettingsSection>

            <SettingsSection :title="$t('branding.sections.typography')" :description="$t('branding.sections.typographyHint')">
                <div class="grid grid-cols-1 gap-5 sm:grid-cols-2">
                    <SettingsRow :label="$t('branding.font.label')" stacked>
                        <USelect v-model="fontModel" :options="fontOptions" option-attribute="label" value-attribute="value" data-testid="branding-font" />
                    </SettingsRow>
                    <SettingsRow :label="$t('branding.headingFont.label')" stacked>
                        <USelect v-model="headingFontModel" :options="headingFontOptions" option-attribute="label" value-attribute="value" data-testid="branding-heading-font" />
                    </SettingsRow>
                </div>
            </SettingsSection>

            <SettingsSection :title="$t('branding.sections.sidebar')" :description="$t('branding.sections.sidebarHint')">
                <SettingsRow :label="$t('branding.logo.label')" :description="$t('branding.logo.description')">
                    <UButton to="/settings/general" color="gray" size="sm" trailing-icon="i-heroicons-arrow-right" :ui="{ icon: { base: 'rtl-flip' } }">
                        {{ $t('branding.logo.link') }}
                    </UButton>
                </SettingsRow>
                <SettingsRow
                    :label="$t('branding.orgName.label')"
                    :description="hasLogo ? $t('branding.orgName.description') : $t('branding.orgName.needsLogo')"
                >
                    <UToggle
                        v-model="draft.show_org_name"
                        :disabled="!hasLogo"
                        :aria-label="$t('branding.orgName.label')"
                        data-testid="branding-show-org-name"
                    />
                </SettingsRow>
                <SettingsRow :label="$t('branding.tagline.label')" :description="$t('branding.tagline.description')" stacked optional for-id="branding-tagline">
                    <UInput
                        id="branding-tagline"
                        v-model="taglineModel"
                        v-text-dir
                        :maxlength="BRAND_LIMITS.tagline"
                        :placeholder="$t('branding.tagline.placeholder')"
                        data-testid="branding-tagline"
                    />
                </SettingsRow>
            </SettingsSection>

            <SettingsSection :title="$t('branding.sections.home')" :description="$t('branding.sections.homeHint')">
                <SettingsRow :label="$t('branding.picture.label')" :description="$t('branding.picture.description')" stacked>
                    <div class="flex items-center gap-4">
                        <div
                            class="h-20 w-36 shrink-0 overflow-hidden rounded-lg border border-line bg-surface-subtle bg-cover flex items-center justify-center"
                            :style="pictureStyle"
                            data-testid="branding-picture-preview"
                        >
                            <UIcon v-if="!pictureUrl" name="i-heroicons-photo" class="h-6 w-6 text-ink-subtle" />
                        </div>
                        <div class="flex items-center gap-2">
                            <UButton type="button" size="sm" color="gray" icon="i-heroicons-arrow-up-tray" :loading="uploading" :disabled="uploading" data-testid="branding-picture-upload" @click="pickPicture">
                                {{ pictureUrl ? $t('branding.picture.replace') : $t('branding.picture.upload') }}
                            </UButton>
                            <UButton v-if="pictureUrl" type="button" size="sm" color="red" variant="ghost" :disabled="uploading" data-testid="branding-picture-remove" @click="removePicture">
                                {{ $t('common.remove') }}
                            </UButton>
                            <input ref="fileInput" type="file" accept="image/png,image/jpeg,image/webp" class="hidden" data-testid="branding-picture-input" @change="onPictureSelected" />
                        </div>
                    </div>
                </SettingsRow>

                <template v-if="pictureUrl">
                    <SettingsRow :label="$t('branding.focus.label')" :description="$t('branding.focus.description')" stacked>
                        <div class="inline-flex rounded-md border border-line-strong p-0.5 bg-surface" role="radiogroup" :aria-label="$t('branding.focus.label')">
                            <button
                                v-for="option in focusOptions"
                                :key="option.value"
                                type="button"
                                role="radio"
                                :aria-checked="draft.home.background_focus === option.value"
                                :data-testid="`branding-focus-${option.value}`"
                                class="no-press rounded px-3 py-1.5 text-sm transition-colors"
                                :class="draft.home.background_focus === option.value ? 'bg-surface-muted text-ink font-medium' : 'text-ink-muted hover:text-ink'"
                                @click="draft.home.background_focus = option.value"
                            >
                                {{ option.label }}
                            </button>
                        </div>
                    </SettingsRow>
                    <SettingsRow :label="$t('branding.mirror.label')" :description="$t('branding.mirror.description')">
                        <UToggle v-model="draft.home.background_mirror_rtl" :aria-label="$t('branding.mirror.label')" data-testid="branding-mirror" />
                    </SettingsRow>
                </template>

                <SettingsRow :label="$t('branding.textLanguage.label')" :description="$t('branding.textLanguage.description')" stacked>
                    <USelect v-model="textLocale" :options="textLocaleOptions" option-attribute="label" value-attribute="value" class="sm:max-w-xs" data-testid="branding-text-locale" />
                </SettingsRow>
                <SettingsRow :label="$t('branding.greeting.label')" :description="$t('branding.greeting.description', { token: NAME_TOKEN })" stacked optional for-id="branding-greeting">
                    <UInput
                        id="branding-greeting"
                        :key="`greeting-${textLocale}`"
                        v-text-dir
                        :model-value="draft.home.greeting[textLocale] || ''"
                        :maxlength="BRAND_LIMITS.greeting"
                        :placeholder="$t('branding.greeting.placeholder', { token: NAME_TOKEN })"
                        data-testid="branding-greeting"
                        @update:model-value="setText('greeting', $event)"
                    />
                </SettingsRow>
                <SettingsRow :label="$t('branding.subtitle.label')" stacked optional for-id="branding-subtitle">
                    <UInput
                        id="branding-subtitle"
                        :key="`subtitle-${textLocale}`"
                        v-text-dir
                        :model-value="draft.home.subtitle[textLocale] || ''"
                        :maxlength="BRAND_LIMITS.subtitle"
                        :placeholder="$t('branding.subtitle.placeholder')"
                        data-testid="branding-subtitle"
                        @update:model-value="setText('subtitle', $event)"
                    />
                </SettingsRow>
                <SettingsRow :label="$t('branding.footer.label')" :description="$t('branding.footer.description')" stacked optional for-id="branding-footer">
                    <UInput
                        id="branding-footer"
                        :key="`footer-${textLocale}`"
                        v-text-dir
                        :model-value="draft.home.footer[textLocale] || ''"
                        :maxlength="BRAND_LIMITS.footer"
                        :placeholder="$t('branding.footer.placeholder')"
                        data-testid="branding-footer"
                        @update:model-value="setText('footer', $event)"
                    />
                </SettingsRow>
            </SettingsSection>

            <SettingsSection :title="$t('branding.sections.dashboards')" :description="$t('branding.sections.dashboardsHint')">
                <SettingsRow :label="$t('branding.dashboards.label')" :description="$t('branding.dashboards.description')">
                    <UToggle
                        v-model="draft.apply_to_artifacts"
                        :aria-label="$t('branding.dashboards.label')"
                        data-testid="branding-apply-to-artifacts"
                    />
                </SettingsRow>
            </SettingsSection>

            <SettingsFooter>
                <template #note>
                    <UButton
                        v-if="isCustomized"
                        type="button"
                        color="gray"
                        variant="ghost"
                        size="sm"
                        icon="i-heroicons-arrow-uturn-left"
                        :disabled="busy"
                        data-testid="branding-reset"
                        @click="confirmReset = true"
                    >
                        {{ $t('branding.actions.reset') }}
                    </UButton>
                </template>
                <UButton v-if="dirty" type="button" color="gray" :disabled="busy" data-testid="branding-discard" @click="discard">
                    {{ $t('branding.actions.discard') }}
                </UButton>
                <UButton type="submit" color="blue" :loading="saving" :disabled="!canSave" data-testid="branding-save">
                    {{ saving ? $t('branding.actions.saving') : $t('common.save') }}
                </UButton>
            </SettingsFooter>
        </form>

        <UModal v-model="confirmReset">
            <div class="p-5" data-testid="branding-reset-dialog">
                <h3 class="text-base font-semibold text-ink">{{ $t('branding.reset.title') }}</h3>
                <p class="mt-2 text-sm text-ink-muted">{{ $t('branding.reset.body') }}</p>
                <div class="mt-5 flex justify-end gap-2">
                    <UButton color="gray" :disabled="resetting" @click="confirmReset = false">{{ $t('common.cancel') }}</UButton>
                    <UButton color="red" :loading="resetting" data-testid="branding-reset-confirm" @click="reset">{{ $t('branding.reset.confirm') }}</UButton>
                </div>
            </div>
        </UModal>
    </div>
</template>

<script setup lang="ts">
import SettingsSection from '~/components/settings/SettingsSection.vue'
import SettingsRow from '~/components/settings/SettingsRow.vue'
import SettingsFooter from '~/components/settings/SettingsFooter.vue'
import SettingsLoading from '~/components/settings/SettingsLoading.vue'
import BrandColorField from '~/components/settings/BrandColorField.vue'
import {
    BACKGROUND_MIN_CONTRAST,
    BRAND_LIMITS,
    contrast,
    hexToRgb,
    isDefaultBrandTheme,
    isHexColor,
    safeBackgroundUrl,
    type BrandFocus,
    type BrandMode,
    type BrandRadius,
    type BrandTheme,
} from '~/utils/brandTheme'
import { BRAND_PRESETS, applyBrandPreset, matchingBrandPreset, type BrandPreset } from '~/utils/brandPresets'
import { cloneBrandTheme } from '~/composables/useBrandTheme'

definePageMeta({ auth: true, permissions: ['manage_settings'] })

const { t, locale } = useI18n()
const toast = useToast()
const { getErrorMessage } = useErrorMessage()
const brand = useBrandTheme()
const { organization } = useOrganization()
const { data: currentUser } = useAuth()

// The name beside the logo can only be hidden when there is a logo: the
// same source the sidebar reads (layouts/default.vue).
const hasLogo = computed(() => {
    const orgs = (currentUser.value as any)?.organizations || []
    const org = orgs.find((o: any) => o.id === organization.value?.id) || orgs[0]
    return !!org?.icon_url
})

// Written literally into a greeting; passed to the catalogue as a parameter
// because braces are interpolation syntax there.
const NAME_TOKEN = '{name}'

const LOCALE_NATIVE_LABELS: Record<string, string> = {
    en: 'English', es: 'Español', he: 'עברית', fr: 'Français', sv: 'Svenska',
    ar: 'العربية', ru: 'Русский', de: 'Deutsch', pt: 'Português (Brasil)', it: 'Italiano',
}

const loading = ref(true)
const error = ref('')
const saving = ref(false)
const resetting = ref(false)
const uploading = ref(false)
const confirmReset = ref(false)
const invalidAccent = ref(false)
const invalidBackground = ref(false)
const enabledLocales = ref<string[]>(['en'])
const textLocale = ref('en')
const fileInput = ref<HTMLInputElement | null>(null)

// The draft is the preview: assigning it to `brand.preview` makes the plugin
// paint it, and because it is the same reactive object every edit repaints.
const draft = ref<BrandTheme>(cloneBrandTheme(brand.saved.value))

// Each card sketches its preset in the preset's own colours. A preset with
// no page colour shows the stock page of its appearance (white, or the
// stock dark page); one with no accent shows the stock blue.
const presets = BRAND_PRESETS.map((preset) => {
    const dark = preset.look.mode === 'dark'
    return {
        ...preset,
        page: preset.look.background || (dark ? '#111827' : '#ffffff'),
        ink: dark ? '#f9fafb' : '#111827',
        accent: preset.look.accent || '#2563eb',
        corner: preset.look.radius === 'sharp' ? '1px' : preset.look.radius === 'round' ? '9999px' : '4px',
    }
})
const activePreset = computed(() => matchingBrandPreset(draft.value)?.key || null)
const usePreset = (preset: BrandPreset) => applyBrandPreset(draft.value, preset)

const modeOptions = computed(() => [
    { value: 'system' as BrandMode, label: t('branding.mode.system'), icon: 'i-heroicons-user' },
    { value: 'light' as BrandMode, label: t('branding.mode.light'), icon: 'i-heroicons-sun' },
    { value: 'dark' as BrandMode, label: t('branding.mode.dark'), icon: 'i-heroicons-moon' },
])
const radiusOptions = computed(() => [
    { value: 'sharp' as BrandRadius, label: t('branding.radius.sharp') },
    { value: 'default' as BrandRadius, label: t('branding.radius.default') },
    { value: 'round' as BrandRadius, label: t('branding.radius.round') },
])
const focusOptions = computed(() => [
    { value: 'left' as BrandFocus, label: t('branding.focus.left') },
    { value: 'center' as BrandFocus, label: t('branding.focus.center') },
    { value: 'right' as BrandFocus, label: t('branding.focus.right') },
])
const fontOptions = computed(() => [
    { value: '', label: t('branding.font.default') },
    ...brand.fonts.value.map(f => ({ value: f.key, label: f.label })),
])
const headingFontOptions = computed(() => [
    { value: '', label: t('branding.headingFont.same') },
    ...brand.fonts.value.map(f => ({ value: f.key, label: f.label })),
])
const textLocaleOptions = computed(() => enabledLocales.value.map(code => ({ value: code, label: LOCALE_NATIVE_LABELS[code] || code })))

// USelect and UInput speak strings; the theme stores "not set" as null.
const fontModel = computed({
    get: () => draft.value.font || '',
    set: (value: string) => { draft.value.font = value || null },
})
const headingFontModel = computed({
    get: () => draft.value.heading_font || '',
    set: (value: string) => { draft.value.heading_font = value || null },
})
const taglineModel = computed({
    get: () => draft.value.tagline || '',
    set: (value: string) => { draft.value.tagline = value || null },
})

type TextField = 'greeting' | 'subtitle' | 'footer'
const setText = (field: TextField, value: string | number) => {
    const text = String(value ?? '')
    const next = { ...draft.value.home[field] }
    if (text.trim()) next[textLocale.value] = text
    else delete next[textLocale.value]
    draft.value.home[field] = next
}

const backgroundTooLight = computed(() =>
    draft.value.mode === 'dark'
    && isHexColor(draft.value.background)
    && contrast(hexToRgb(draft.value.background), [255, 255, 255]) < BACKGROUND_MIN_CONTRAST,
)

const pictureUrl = computed(() => safeBackgroundUrl(draft.value.home.background_url))
const pictureStyle = computed(() => (pictureUrl.value
    ? { backgroundImage: `url("${pictureUrl.value}")`, backgroundPosition: 'center' }
    : {}))

// What a save would send: the page keeps a background colour typed under the
// dark appearance while the admin tries another one, but only the dark
// appearance stores it.
const payloadOf = (theme: BrandTheme) => {
    const clean = (values: Record<string, string>) =>
        Object.fromEntries(Object.entries(values).map(([k, v]) => [k, v.trim().replace(/\s+/g, ' ')]).filter(([, v]) => v))
    return {
        mode: theme.mode,
        accent: theme.accent || null,
        background: theme.mode === 'dark' ? (theme.background || null) : null,
        font: theme.font || null,
        heading_font: theme.heading_font || null,
        radius: theme.radius,
        tagline: (theme.tagline || '').trim().replace(/\s+/g, ' ') || null,
        show_org_name: theme.show_org_name !== false,
        apply_to_artifacts: !!theme.apply_to_artifacts,
        home: {
            background_focus: theme.home.background_focus,
            background_mirror_rtl: theme.home.background_mirror_rtl,
            greeting: clean(theme.home.greeting),
            subtitle: clean(theme.home.subtitle),
            footer: clean(theme.home.footer),
        },
    }
}
const dirty = computed(() => JSON.stringify(payloadOf(draft.value)) !== JSON.stringify(payloadOf(brand.saved.value)))
const busy = computed(() => saving.value || resetting.value || uploading.value)
const canSave = computed(() => dirty.value && !busy.value && !invalidAccent.value && !invalidBackground.value && !backgroundTooLight.value)
const isCustomized = computed(() => !isDefaultBrandTheme(brand.saved.value))

const startPreview = () => {
    draft.value = cloneBrandTheme(brand.saved.value)
    brand.preview.value = draft.value
}

const send = async (url: string, method: 'PUT' | 'POST' | 'DELETE', body?: unknown) => {
    const response = await useMyFetch(url, {
        method,
        ...(body instanceof FormData
            ? { body }
            : body !== undefined ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {}),
    })
    if (response.status.value !== 'success') throw new Error(getErrorMessage(response.error.value, t('branding.saveFailed')))
    return response.data.value as any
}

const load = async () => {
    loading.value = true
    error.value = ''
    try {
        const [themeResponse, localeResponse] = await Promise.all([
            useMyFetch('/api/organization/theme'),
            useMyFetch('/api/organization/locale'),
        ])
        if (themeResponse.status.value !== 'success') throw new Error(getErrorMessage(themeResponse.error.value, t('branding.loadFailed')))
        brand.accept(themeResponse.data.value as any, organization.value?.id || null)
        const locales = (localeResponse.data.value as any)?.enabled_locales as string[] | undefined
        enabledLocales.value = locales?.length ? locales : ['en']
        textLocale.value = enabledLocales.value.includes(locale.value) ? locale.value : enabledLocales.value[0]
        startPreview()
    } catch (e: any) {
        error.value = e?.message || t('branding.loadFailed')
    } finally {
        loading.value = false
    }
}

const save = async () => {
    if (!canSave.value) return
    saving.value = true
    try {
        brand.accept(await send('/api/organization/theme', 'PUT', payloadOf(draft.value)), organization.value?.id || null)
        startPreview()
        toast.add({ title: t('branding.saved'), color: 'green', timeout: 2000 })
    } catch (e: any) {
        toast.add({ title: t('common.error'), description: e?.message || t('branding.saveFailed'), color: 'red', timeout: 6000 })
    } finally {
        saving.value = false
    }
}

const discard = () => startPreview()

const reset = async () => {
    resetting.value = true
    try {
        brand.accept(await send('/api/organization/theme', 'DELETE'), organization.value?.id || null)
        startPreview()
        confirmReset.value = false
        toast.add({ title: t('branding.resetDone'), color: 'green', timeout: 2000 })
    } catch (e: any) {
        toast.add({ title: t('common.error'), description: e?.message || t('branding.saveFailed'), color: 'red', timeout: 6000 })
    } finally {
        resetting.value = false
    }
}

// The picture is stored the moment it is picked or removed, like the
// organization icon: it is a file, not a field. Unsaved edits to the rest of
// the form are kept.
const applyPicture = (response: any) => {
    const unsaved = payloadOf(draft.value)
    const wasDirty = dirty.value
    brand.accept(response, organization.value?.id || null)
    const next = cloneBrandTheme(brand.saved.value)
    if (wasDirty) {
        Object.assign(next, { ...unsaved, background: draft.value.background, home: { ...next.home, ...unsaved.home } })
    }
    draft.value = next
    brand.preview.value = draft.value
}

const pickPicture = () => fileInput.value?.click()

const onPictureSelected = async (event: Event) => {
    const input = event.target as HTMLInputElement
    const file = input.files?.[0]
    input.value = ''
    if (!file) return
    if (file.size > BRAND_LIMITS.imageBytes) {
        toast.add({ title: t('common.error'), description: t('branding.picture.tooLarge'), color: 'red', timeout: 6000 })
        return
    }
    uploading.value = true
    try {
        const form = new FormData()
        form.append('image', file)
        applyPicture(await send('/api/organization/theme/background', 'POST', form))
        toast.add({ title: t('branding.saved'), color: 'green', timeout: 2000 })
    } catch (e: any) {
        toast.add({ title: t('common.error'), description: e?.message || t('branding.picture.uploadFailed'), color: 'red', timeout: 6000 })
    } finally {
        uploading.value = false
    }
}

const removePicture = async () => {
    uploading.value = true
    try {
        applyPicture(await send('/api/organization/theme/background', 'DELETE'))
        toast.add({ title: t('branding.saved'), color: 'green', timeout: 2000 })
    } catch (e: any) {
        toast.add({ title: t('common.error'), description: e?.message || t('branding.saveFailed'), color: 'red', timeout: 6000 })
    } finally {
        uploading.value = false
    }
}

// Leaving with unsaved edits loses them, and the preview with them.
const warnBeforeUnload = (event: BeforeUnloadEvent) => {
    if (dirty.value) event.preventDefault()
}
onBeforeRouteLeave(() => {
    if (dirty.value && !window.confirm(t('branding.leaveConfirm'))) return false
})

onMounted(() => {
    window.addEventListener('beforeunload', warnBeforeUnload)
    load()
})
onBeforeUnmount(() => {
    window.removeEventListener('beforeunload', warnBeforeUnload)
    brand.preview.value = null
})
</script>
