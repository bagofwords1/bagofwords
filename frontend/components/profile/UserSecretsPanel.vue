<template>
  <div class="space-y-4" data-testid="secrets-panel">
    <div>
      <h3 class="text-base font-semibold text-ink">{{ $t('profile.secrets.title') }}</h3>
      <p class="text-xs text-ink-muted mt-0.5">{{ $t('profile.secrets.subtitle') }}</p>
    </div>

    <div v-if="loading" class="py-6 flex justify-center">
      <Spinner class="w-5 h-5 text-ink-muted" />
    </div>

    <template v-else>
      <!-- Yours -->
      <section class="space-y-2">
        <div class="flex items-end justify-between gap-3">
          <div>
            <h4 class="text-sm font-semibold text-ink">{{ $t('profile.secrets.yours') }}</h4>
            <p class="text-xs text-ink-muted mt-0.5">{{ $t('profile.secrets.yoursHint') }}</p>
          </div>
          <UButton v-if="!adding" size="sm" color="gray" icon="i-heroicons-plus" data-testid="secret-personal-add" @click="startAdd">
            {{ $t('profile.secrets.add') }}
          </UButton>
        </div>

        <form v-if="adding" class="rounded-md border border-line bg-surface-subtle px-3 py-3 space-y-3" data-testid="secret-personal-form" @submit.prevent="create">
          <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div class="space-y-1.5">
              <label for="personal-secret-name" class="text-xs font-medium text-ink-2">{{ $t('secrets.fields.name') }}</label>
              <UInput id="personal-secret-name" v-model="draft.name" maxlength="64" class="font-mono" autocomplete="off"
                      :placeholder="$t('secrets.fields.namePlaceholder')" data-testid="secret-personal-name" @blur="draft.name = normalizeSecretName(draft.name)" />
            </div>
            <div class="space-y-1.5">
              <label for="personal-secret-value" class="text-xs font-medium text-ink-2">{{ $t('secrets.fields.value') }}</label>
              <UInput id="personal-secret-value" v-model="draft.value" type="password" autocomplete="new-password"
                      :placeholder="$t('secrets.fields.valuePlaceholder')" data-testid="secret-personal-value" />
            </div>
          </div>
          <div class="space-y-1.5">
            <label for="personal-secret-description" class="text-xs font-medium text-ink-2">{{ $t('secrets.fields.description') }}</label>
            <UInput id="personal-secret-description" v-model="draft.description" maxlength="500"
                    :placeholder="$t('secrets.fields.descriptionPlaceholder')" data-testid="secret-personal-description" />
          </div>
          <div class="flex items-center justify-between gap-3">
            <p class="text-xs text-ink-muted">{{ $t('secrets.fields.valueHint') }}</p>
            <div class="flex items-center gap-2 shrink-0">
              <UButton size="sm" color="gray" variant="ghost" @click="adding = false">{{ $t('common.cancel') }}</UButton>
              <UButton type="submit" size="sm" color="blue" :loading="saving" :disabled="!draft.name.trim() || !draft.value" data-testid="secret-personal-save">
                {{ $t('profile.secrets.save') }}
              </UButton>
            </div>
          </div>
        </form>

        <ul v-if="personal.length" class="rounded-md border border-line divide-y divide-line-subtle" data-testid="secret-personal-list">
          <li v-for="s in personal" :key="s.id" class="px-3 py-2.5" :data-testid="`secret-personal-${s.name}`">
            <div class="flex items-center justify-between gap-3">
              <div class="min-w-0">
                <div class="flex items-center gap-2 min-w-0">
                  <span class="font-mono text-sm font-medium text-ink truncate">{{ s.name }}</span>
                  <UBadge v-if="shadows(s.name)" color="blue" variant="subtle" size="xs">{{ $t('profile.secrets.overridesOrg') }}</UBadge>
                </div>
                <div class="text-xs text-ink-muted truncate">
                  <bdi>{{ s.description || $t('secrets.noDescription') }}</bdi> · {{ lastUsed(s) }}
                </div>
              </div>
              <div class="flex items-center gap-1.5 shrink-0">
                <UButton size="xs" color="gray" :data-testid="`secret-personal-replace-${s.name}`" @click="startReplace(s)">
                  {{ $t('profile.secrets.replace') }}
                </UButton>
                <UButton size="xs" color="gray" variant="ghost" icon="i-heroicons-trash"
                         :aria-label="$t('profile.secrets.deleteLabel', { name: s.name })"
                         :data-testid="`secret-personal-delete-${s.name}`" @click="confirming = s" />
              </div>
            </div>
            <form v-if="replacingId === s.id" class="mt-2 flex items-center gap-2" @submit.prevent="replace(s)">
              <label :for="`personal-secret-replace-${s.id}`" class="sr-only">{{ $t('secrets.fields.value') }}</label>
              <UInput :id="`personal-secret-replace-${s.id}`" v-model="replaceValue" type="password" autocomplete="new-password" class="flex-1" size="sm"
                      :placeholder="$t('secrets.fields.valuePlaceholder')" :data-testid="`secret-personal-replace-value-${s.name}`" />
              <UButton size="sm" color="gray" variant="ghost" @click="replacingId = null">{{ $t('common.cancel') }}</UButton>
              <UButton type="submit" size="sm" color="blue" :loading="saving" :disabled="!replaceValue">{{ $t('common.save') }}</UButton>
            </form>
          </li>
        </ul>
        <p v-else-if="!adding" class="rounded-md border border-dashed border-line px-3 py-4 text-sm text-ink-muted text-center" data-testid="secret-personal-empty">
          {{ $t('profile.secrets.empty') }}
        </p>
      </section>

      <!-- From your organization -->
      <section v-if="shared.length" class="space-y-2" data-testid="secret-shared-section">
        <div>
          <h4 class="text-sm font-semibold text-ink">{{ $t('profile.secrets.fromOrg') }}</h4>
          <p class="text-xs text-ink-muted mt-0.5">{{ $t('profile.secrets.fromOrgHint') }}</p>
        </div>
        <ul class="rounded-md border border-line divide-y divide-line-subtle" data-testid="secret-shared-list">
          <li v-for="s in shared" :key="s.id" class="flex items-center justify-between gap-3 px-3 py-2.5" :data-testid="`secret-shared-${s.name}`">
            <div class="min-w-0">
              <div class="flex items-center gap-2 min-w-0">
                <span class="font-mono text-sm font-medium text-ink truncate">{{ s.name }}</span>
                <UBadge v-if="s.shadowed" color="gray" variant="subtle" size="xs">{{ $t('profile.secrets.shadowed') }}</UBadge>
              </div>
              <div class="text-xs text-ink-muted truncate"><bdi>{{ s.description || $t('secrets.noDescription') }}</bdi></div>
            </div>
            <span class="text-xs text-ink-muted shrink-0">{{ viaLabel(s) }}</span>
          </li>
        </ul>
      </section>

      <p v-if="canCreateOrg" class="text-xs text-ink-muted">
        <NuxtLink to="/settings/secrets" class="text-blue-600 dark:text-blue-400 hover:underline" data-testid="secret-manage-org-link" @click="emit('navigate')">
          {{ $t('profile.secrets.manageOrg') }}
        </NuxtLink>
      </p>
    </template>

    <UModal v-model="showConfirm" :ui="{ width: 'sm:max-w-md' }">
      <div class="p-6" data-testid="secret-personal-delete-modal">
        <h3 class="text-base font-semibold text-ink">{{ $t('secrets.delete') }}</h3>
        <p class="mt-2 text-sm text-ink-muted leading-relaxed">{{ $t('secrets.deleteConfirm', { name: confirming?.name || '' }) }}</p>
        <div class="mt-6 flex justify-end gap-2">
          <UButton color="gray" variant="ghost" @click="confirming = null">{{ $t('common.cancel') }}</UButton>
          <UButton color="red" :loading="saving" data-testid="secret-personal-confirm-delete" @click="remove">{{ $t('common.delete') }}</UButton>
        </div>
      </div>
    </UModal>
  </div>
</template>

<script setup lang="ts">
import Spinner from '~/components/Spinner.vue'
import { useRelativeTime } from '~/composables/useRelativeTime'
import { normalizeSecretName } from '~/utils/secretName'

// A person's own secrets (anyone keeps theirs, no permission needed) and the
// organization's they may use. No request returns a value: a secret can be
// replaced or deleted, never read back.

interface PersonalSecret { id: string; name: string; description?: string | null; last_used_at?: string | null }
interface SharedSecret { id: string; name: string; description?: string | null; via: string; via_name?: string | null; shadowed: boolean }

const emit = defineEmits<{ (e: 'navigate'): void }>()
const { t } = useI18n()
const toast = useToast()
const { getErrorMessage } = useErrorMessage()
const { relativeTime } = useRelativeTime()

const loading = ref(true)
const saving = ref(false)
const personal = ref<PersonalSecret[]>([])
const shared = ref<SharedSecret[]>([])
const canCreateOrg = ref(false)

const adding = ref(false)
const draft = reactive({ name: '', value: '', description: '' })
const replacingId = ref<string | null>(null)
const replaceValue = ref('')
const confirming = ref<PersonalSecret | null>(null)
const showConfirm = computed({
  get: () => confirming.value !== null,
  set: (open: boolean) => { if (!open) confirming.value = null },
})

const shadows = (name: string) => shared.value.some(s => s.name === name)
const lastUsed = (s: PersonalSecret) =>
  s.last_used_at ? t('secrets.usedAgo', { when: relativeTime(s.last_used_at) }) : t('secrets.neverUsed')

function viaLabel(s: SharedSecret): string {
  if (s.via === 'everyone') return t('profile.secrets.via.everyone')
  if ((s.via === 'group' || s.via === 'role') && s.via_name) return t('profile.secrets.via.through', { name: s.via_name })
  if (s.via === 'admin') return t('profile.secrets.via.admin')
  return t('profile.secrets.via.direct')
}

async function load() {
  try {
    const { data, error } = await useMyFetch('/secrets/mine', { method: 'GET' })
    if (error.value) throw error.value
    const payload = (data.value || {}) as any
    personal.value = payload.personal || []
    shared.value = payload.shared || []
    canCreateOrg.value = !!payload.can_create_org
  } catch (e) {
    toast.add({ title: t('secrets.loadFailed'), description: getErrorMessage(e), color: 'red' })
  } finally {
    loading.value = false
  }
}

function startAdd() {
  draft.name = ''
  draft.value = ''
  draft.description = ''
  replacingId.value = null
  adding.value = true
}

function startReplace(s: PersonalSecret) {
  adding.value = false
  replaceValue.value = ''
  replacingId.value = replacingId.value === s.id ? null : s.id
}

async function create() {
  if (saving.value) return
  saving.value = true
  try {
    const { error } = await useMyFetch('/secrets', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        scope: 'personal',
        name: normalizeSecretName(draft.name),
        value: draft.value,
        description: draft.description.trim() || null,
      }),
    })
    if (error.value) throw error.value
    draft.value = ''
    adding.value = false
    toast.add({ title: t('secrets.saved'), color: 'green' })
    await load()
  } catch (e) {
    toast.add({ title: t('secrets.saveFailed'), description: getErrorMessage(e), color: 'red' })
  } finally {
    saving.value = false
  }
}

async function replace(s: PersonalSecret) {
  if (saving.value || !replaceValue.value) return
  saving.value = true
  try {
    const { error } = await useMyFetch(`/secrets/${s.id}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ value: replaceValue.value }),
    })
    if (error.value) throw error.value
    replaceValue.value = ''
    replacingId.value = null
    toast.add({ title: t('profile.secrets.replaced'), color: 'green' })
    await load()
  } catch (e) {
    toast.add({ title: t('secrets.saveFailed'), description: getErrorMessage(e), color: 'red' })
  } finally {
    saving.value = false
  }
}

async function remove() {
  const target = confirming.value
  if (!target || saving.value) return
  saving.value = true
  try {
    const { error } = await useMyFetch(`/secrets/${target.id}`, { method: 'DELETE' })
    if (error.value) throw error.value
    confirming.value = null
    toast.add({ title: t('secrets.deleted'), color: 'green' })
    await load()
  } catch (e) {
    toast.add({ title: t('secrets.deleteFailed'), description: getErrorMessage(e), color: 'red' })
  } finally {
    saving.value = false
  }
}

onMounted(load)
</script>
