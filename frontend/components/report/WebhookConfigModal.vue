<template>
	<UModal v-model="isOpen" :ui="{ width: 'sm:max-w-xl' }">
		<UCard :ui="{ body: { padding: 'px-6 py-5 sm:p-6' }, header: { padding: 'px-6 py-4 sm:px-6 sm:py-4' } }">
			<template #header>
				<div class="flex items-start justify-between">
					<div>
						<h3 class="text-base font-semibold text-gray-900 dark:text-white">{{ $t('reportWebhooks.title') }}</h3>
						<p class="text-sm text-ink-muted mt-0.5">{{ $t('reportWebhooks.subtitle') }}</p>
					</div>
					<UButton color="gray" variant="ghost" icon="i-heroicons-x-mark-20-solid" size="xs" @click="isOpen = false" />
				</div>
			</template>

			<!-- Existing webhooks -->
			<section v-if="webhooks.length" class="mb-6">
				<h4 class="text-xs font-medium text-ink-muted uppercase tracking-wide mb-2">{{ $t('reportWebhooks.active') }}</h4>
				<div class="space-y-1.5">
					<div
						v-for="w in webhooks"
						:key="w.id"
						class="flex items-center gap-3 px-3 py-2.5 rounded-lg border border-gray-200 dark:border-gray-700"
					>
						<Icon :name="sourceIcon(w.source)" class="w-4 h-4 flex-shrink-0 text-ink-muted" />
						<div class="flex-1 min-w-0">
							<div class="text-sm text-gray-800 dark:text-gray-200 truncate">{{ w.name }}</div>
							<div class="text-2xs text-ink-muted">{{ w.source }} · {{ authLabel(w.auth_mode) }}<span v-if="w.classify_enabled"> · AI</span></div>
							<div v-if="w.needs_signing_key" class="text-2xs text-amber-600 dark:text-amber-400" :data-testid="`webhook-needs-key-${w.id}`">{{ $t('triggers.providerKeyPlaceholder', { service: sourceLabel(w.source) }) }}</div>
						</div>
						<UTooltip v-if="bringsOwnKey(w.source)" :text="$t('triggers.providerKeyPlaceholder', { service: sourceLabel(w.source) })">
							<button class="text-gray-300 dark:text-gray-600 hover:text-gray-600 p-1" :data-testid="`webhook-key-${w.id}`" @click="showReveal(w)"><Icon name="heroicons-key" class="w-4 h-4" /></button>
						</UTooltip>
						<UTooltip v-if="!usesProviderKey(w)" :text="$t('reportWebhooks.rotate')">
							<button class="text-gray-300 dark:text-gray-600 hover:text-gray-600 p-1" @click="rotate(w)"><Icon name="heroicons-arrow-path" class="w-4 h-4" /></button>
						</UTooltip>
						<UTooltip :text="$t('reportWebhooks.delete')">
							<button class="text-gray-300 dark:text-gray-600 hover:text-red-500 p-1" @click="remove(w)"><Icon name="heroicons-trash" class="w-4 h-4" /></button>
						</UTooltip>
					</div>
				</div>
			</section>

			<!-- Secret reveal (shown once after create / rotate) -->
			<section v-if="reveal" class="mb-6">
				<h4 v-if="reveal.secret" class="text-xs font-medium text-green-600 uppercase tracking-wide mb-2">{{ $t('reportWebhooks.copyOnce') }}</h4>
				<div class="space-y-2">
					<div class="flex items-center gap-2 rounded-lg border border-gray-200 dark:border-gray-700 bg-gray-50 dark:bg-gray-900 px-3 py-2">
						<span class="text-2xs font-medium uppercase tracking-wide text-ink-muted w-10">URL</span>
						<code class="flex-1 text-xs text-gray-700 dark:text-gray-300 truncate">{{ reveal.delivery_url }}</code>
						<button class="text-ink-muted hover:text-gray-700 dark:hover:text-gray-300" @click="copy(reveal.delivery_url)"><Icon name="heroicons-clipboard-document" class="w-4 h-4" /></button>
					</div>
					<div v-if="bringsOwnKey(reveal.source)">
						<p class="text-2xs text-ink-muted mb-1.5">{{ $t('triggers.authHintProviderKey', { service: sourceLabel(reveal.source) }) }}</p>
						<div class="flex items-center gap-2">
							<input v-model="providerKey" type="password" autocomplete="off" data-testid="webhook-provider-key"
								:aria-label="$t('triggers.providerKeyPlaceholder', { service: sourceLabel(reveal.source) })"
								:placeholder="usesProviderKey(reveal) && !reveal.needs_signing_key ? $t('triggers.providerKeySaved') : $t('triggers.providerKeyPlaceholder', { service: sourceLabel(reveal.source) })"
								class="flex-1 rounded-lg border border-gray-200 dark:border-gray-700 px-3 py-2 text-xs text-gray-800 dark:text-gray-200 bg-white dark:bg-gray-900 focus:outline-none focus:ring-2 focus:ring-blue-100 focus:border-blue-300" />
							<UButton size="xs" color="gray" :disabled="!providerKey.trim() || isTooShortForKey(providerKey)" :loading="savingKey" data-testid="webhook-save-key" @click="saveProviderKey">{{ $t('triggers.save') }}</UButton>
						</div>
						<p v-if="isTooShortForKey(providerKey)" class="mt-1 text-2xs text-red-500">{{ $t('triggers.providerKeyTooShort') }}</p>
					</div>
					<div v-else class="flex items-center gap-2 rounded-lg border border-gray-200 dark:border-gray-700 bg-gray-50 dark:bg-gray-900 px-3 py-2">
						<span class="text-2xs font-medium uppercase tracking-wide text-ink-muted w-10">{{ $t('reportWebhooks.secretKey') }}</span>
						<code class="flex-1 text-xs text-gray-700 dark:text-gray-300 truncate">{{ reveal.secret }}</code>
						<button class="text-ink-muted hover:text-gray-700 dark:hover:text-gray-300" @click="copy(reveal.secret)"><Icon name="heroicons-clipboard-document" class="w-4 h-4" /></button>
					</div>
				</div>
			</section>

			<!-- New webhook -->
			<section>
				<h4 class="text-xs font-medium text-ink-muted uppercase tracking-wide mb-3">{{ $t('reportWebhooks.newWebhook') }}</h4>

				<div class="space-y-4">
					<div>
						<label class="block text-xs text-gray-500 dark:text-gray-400 mb-1.5">{{ $t('reportWebhooks.name') }}</label>
						<input v-model="form.name" type="text" :placeholder="$t('reportWebhooks.namePlaceholder')"
							class="w-full rounded-lg border border-gray-200 dark:border-gray-700 px-3 py-2 text-sm text-gray-800 dark:text-gray-200 focus:outline-none focus:ring-2 focus:ring-blue-100 focus:border-blue-300" />
					</div>

					<div class="grid grid-cols-2 gap-3">
						<div>
							<label class="block text-xs text-gray-500 dark:text-gray-400 mb-1.5">{{ $t('reportWebhooks.source') }}</label>
							<select v-model="form.source"
								class="w-full rounded-lg border border-gray-200 dark:border-gray-700 px-3 py-2 text-sm text-gray-800 dark:text-gray-200 bg-white dark:bg-gray-900 focus:outline-none focus:ring-2 focus:ring-blue-100 focus:border-blue-300">
								<option v-for="s in sources" :key="s.source" :value="s.source">{{ s.label }}</option>
							</select>
						</div>
						<div v-if="!bringsOwnKey(form.source)">
							<label class="block text-xs text-gray-500 dark:text-gray-400 mb-1.5">{{ $t('reportWebhooks.auth') }}</label>
							<select v-model="form.auth_mode"
								class="w-full rounded-lg border border-gray-200 dark:border-gray-700 px-3 py-2 text-sm text-gray-800 dark:text-gray-200 bg-white dark:bg-gray-900 focus:outline-none focus:ring-2 focus:ring-blue-100 focus:border-blue-300">
								<option value="token">{{ $t('reportWebhooks.authToken') }}</option>
								<option value="hmac">{{ $t('reportWebhooks.authHmac') }}</option>
								<option value="url_token">{{ $t('reportWebhooks.authUrlToken') }}</option>
							</select>
						</div>
					</div>

					<label class="flex items-center gap-2 text-sm text-gray-700 dark:text-gray-300 cursor-pointer">
						<input v-model="form.classify_enabled" type="checkbox" class="rounded border-gray-300 dark:border-gray-600 text-blue-600 focus:ring-blue-200" />
						{{ $t('reportWebhooks.letAiDecide') }}
					</label>

					<div v-if="form.classify_enabled">
						<label class="block text-xs text-gray-500 dark:text-gray-400 mb-1.5">{{ $t('reportWebhooks.guidance') }}</label>
						<textarea v-text-dir.align v-model="form.classifier_prompt" rows="2" :placeholder="$t('reportWebhooks.guidancePlaceholder')"
							class="w-full rounded-lg border border-gray-200 dark:border-gray-700 px-3 py-2 text-sm text-gray-800 dark:text-gray-200 focus:outline-none focus:ring-2 focus:ring-blue-100 focus:border-blue-300"></textarea>
					</div>

					<div class="flex justify-end pt-1">
						<button
							:disabled="creating"
							class="inline-flex items-center gap-2 rounded-lg bg-gray-900 px-4 py-2 text-sm font-medium text-white hover:bg-gray-800 disabled:opacity-60 disabled:cursor-not-allowed transition-colors"
							@click="create"
						>
							<Spinner v-if="creating" class="w-4 h-4" />
							{{ $t('reportWebhooks.createButton') }}
						</button>
					</div>
				</div>
			</section>
		</UCard>
	</UModal>
</template>

<script setup lang="ts">
import { copyText } from '~/utils/clipboard'
import { isTooShortForKey } from '~/utils/webhookKey'
import { ref, computed, watch } from 'vue'
import Spinner from '~/components/Spinner.vue'

const { t } = useI18n()
const toast = useToast()

const props = defineProps<{ modelValue: boolean; reportId: string }>()
const emit = defineEmits(['update:modelValue', 'changed'])

const isOpen = computed({
	get: () => props.modelValue,
	set: (v: boolean) => emit('update:modelValue', v),
})

const webhooks = ref<any[]>([])
const sources = ref<any[]>([
	{ source: 'github', label: 'GitHub' },
	{ source: 'jira', label: 'Jira' },
	{ source: 'generic', label: t('reportWebhooks.sourceGeneric') },
])
const creating = ref(false)
const reveal = ref<any>(null)

// Token header is the default auth mode (simplest for most senders).
const defaultForm = () => ({ name: t('reportWebhooks.defaultName'), source: 'github', auth_mode: 'token', classify_enabled: true, classifier_prompt: '' })
const form = ref(defaultForm())

function sourceIcon(s: string): string {
	switch ((s || '').toLowerCase()) {
		case 'github': return 'heroicons-code-bracket-square'
		case 'jira': return 'heroicons-bug-ant'
		case 'linear': return 'heroicons-view-columns'
		default: return 'heroicons-bolt'
	}
}
function authLabel(a: string): string {
	return a === 'token' ? t('reportWebhooks.authTokenShort') : a === 'url_token' ? t('reportWebhooks.authUrlTokenShort') : t('reportWebhooks.authHmacShort')
}

const providerKey = ref('')
const savingKey = ref(false)
function bringsOwnKey(source: string): boolean {
	return !!sources.value.find(s => s.source === source)?.provider_signing_key
}
function usesProviderKey(w: any): boolean {
	return bringsOwnKey(w.source) && w.auth_mode === 'hmac'
}
function sourceLabel(source: string): string {
	return sources.value.find(s => s.source === source)?.label || source
}
function showReveal(w: any) {
	providerKey.value = ''
	reveal.value = w
}

async function saveProviderKey() {
	const webhook = reveal.value
	if (!webhook || savingKey.value) return
	savingKey.value = true
	try {
		const { error } = await useMyFetch(`/reports/${props.reportId}/webhooks/${webhook.id}`, {
			method: 'PUT', body: { auth_mode: 'hmac', secret: providerKey.value.trim(), is_active: true },
		})
		if (error.value) throw error.value
		showReveal(null)
		toast.add({ title: t('triggers.toastSaved'), color: 'green' })
		await loadWebhooks()
		emit('changed')
	} catch (e) {
		console.error('save webhook key failed', (e as any)?.statusCode)
		toast.add({ title: t('common.error'), description: t('triggers.saveFailed'), color: 'red' })
	} finally { savingKey.value = false }
}

async function loadSources() {
	try {
		const { data } = await useMyFetch('/webhooks/sources')
		if (Array.isArray(data.value) && data.value.length) sources.value = data.value as any[]
	} catch {}
}

async function loadWebhooks() {
	try {
		const { data } = await useMyFetch(`/reports/${props.reportId}/webhooks`)
		webhooks.value = (data.value as any[]) || []
	} catch { webhooks.value = [] }
}

async function create() {
	creating.value = true
	try {
		// The service issues its key only once it has this URL, so the webhook
		// starts paused and turns on when the key is pasted.
		const receiving = bringsOwnKey(form.value.source) ? { auth_mode: 'hmac', is_active: false } : {}
		const { data, error } = await useMyFetch(`/reports/${props.reportId}/webhooks`, {
			method: 'POST', body: { ...form.value, ...receiving },
		})
		if (error.value) throw error.value
		showReveal(data.value)
		form.value = defaultForm()
		await loadWebhooks()
		emit('changed')
	} catch (e) { console.error('create webhook failed', e) } finally { creating.value = false }
}

async function rotate(w: any) {
	const { data } = await useMyFetch(`/reports/${props.reportId}/webhooks/${w.id}/rotate`, { method: 'POST' })
	if (data.value) showReveal(data.value)
}

async function remove(w: any) {
	await useMyFetch(`/reports/${props.reportId}/webhooks/${w.id}`, { method: 'DELETE' })
	await loadWebhooks()
	emit('changed')
}

function copy(text: string) {
	if (text) copyText(text).catch(() => {})
}

watch(isOpen, (open) => {
	if (open) {
		showReveal(null)
		loadSources()
		loadWebhooks()
	}
})
</script>
