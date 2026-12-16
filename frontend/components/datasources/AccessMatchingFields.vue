<template>
  <!-- How people are matched, shared by every access rule on a connection:
       who the reader is, and the optional grant table rules can look up.
       Used on the Access rules list and inside a grant-table rule. -->
  <fieldset :disabled="disabled" class="m-0 min-w-0 space-y-5 border-0 p-0 text-sm" data-testid="access-matching-fields">
    <div class="grid gap-3 sm:grid-cols-2">
      <label class="field">
        <span>{{ t('accessRules.matching.identity') }}</span>
        <USelect :model-value="policy.reader_source" :options="identityOptions" data-testid="access-matching-identity"
          @update:model-value="update({ reader_source: $event, tenant_id: $event === 'entra' ? policy.tenant_id : null })" />
      </label>
      <label v-if="policy.reader_source === 'entra'" class="field">
        <span>{{ t('accessRules.matching.tenant') }}</span>
        <UInput :model-value="policy.tenant_id || ''" dir="ltr" placeholder="00000000-0000-0000-0000-000000000000"
          @update:model-value="update({ tenant_id: $event.trim() || null })" />
        <small v-if="problem('tenant_id')" class="error">{{ problem('tenant_id') }}</small>
      </label>
    </div>

    <div class="border-t border-line pt-4">
      <div class="font-medium text-ink">{{ t('accessRules.matching.grantTitle') }}</div>
      <p class="mt-0.5 text-xs text-ink-muted">{{ t('accessRules.matching.grantHelp') }}</p>
      <div class="mt-3 grid gap-3 sm:grid-cols-2">
        <label class="field sm:col-span-2">
          <span>{{ t('accessRules.matching.grantTable') }}</span>
          <USelectMenu :model-value="policy.grants_table || undefined" :searchable="search" :placeholder="t('accessRules.matching.choose')"
            :debounce="250" data-testid="access-matching-grant-table"
            @update:model-value="update({ grants_table: $event || null })" />
          <small v-if="problem('grants_table')" class="error">{{ problem('grants_table') }}</small>
        </label>
        <label class="field">
          <span>{{ t('accessRules.matching.personProperty') }}</span>
          <USelect :model-value="policy.grant_principal" :options="properties" @update:model-value="update({ grant_principal: $event })" />
        </label>
        <label class="field">
          <span>{{ t('accessRules.matching.personColumn') }}</span>
          <USelect v-if="grantColumns.length" :model-value="policy.employee_column || ''" :options="grantColumns"
            :placeholder="t('accessRules.matching.choose')" data-testid="access-matching-person-column"
            @update:model-value="update({ employee_column: $event || null })" />
          <UInput v-else :model-value="policy.employee_column || ''" dir="ltr" @update:model-value="update({ employee_column: $event.trim() || null })" />
          <small v-if="problem('employee_column')" class="error">{{ problem('employee_column') }}</small>
        </label>
        <label class="field">
          <span>{{ t('accessRules.matching.valueColumn') }}</span>
          <USelect v-if="grantColumns.length" :model-value="policy.company_column || ''" :options="grantColumns"
            :placeholder="t('accessRules.matching.choose')" data-testid="access-matching-value-column"
            @update:model-value="update({ company_column: $event || null })" />
          <UInput v-else :model-value="policy.company_column || ''" dir="ltr" @update:model-value="update({ company_column: $event.trim() || null })" />
          <small v-if="problem('company_column')" class="error">{{ problem('company_column') }}</small>
        </label>
      </div>
      <UCheckbox class="mt-3" :model-value="policy.source_column != null" :label="t('accessRules.matching.useType')" @update:model-value="toggleType" />
      <label v-if="policy.source_column != null" class="field mt-3 sm:w-1/2">
        <span>{{ t('accessRules.matching.typeColumn') }}</span>
        <USelect v-if="grantColumns.length" :model-value="policy.source_column || ''" :options="grantColumns"
          :placeholder="t('accessRules.matching.choose')" @update:model-value="update({ source_column: $event || '' })" />
        <UInput v-else :model-value="policy.source_column || ''" dir="ltr" @update:model-value="update({ source_column: $event.trim() })" />
        <small v-if="problem('source_column')" class="error">{{ problem('source_column') }}</small>
      </label>
    </div>
  </fieldset>
</template>

<script setup lang="ts">
import { rowMode, shortName, type AccessPolicy, type Problem } from '~/utils/accessRules'

const props = defineProps<{
  modelValue: AccessPolicy
  properties: { value: string, label: string }[]
  problems: Problem[]
  searchTables: (term: string) => Promise<string[]>
  loadColumns: (table: string) => Promise<string[]>
  disabled?: boolean
}>()
const emit = defineEmits<{ (e: 'update:modelValue', value: AccessPolicy): void }>()
const { t } = useI18n()

const policy = computed(() => props.modelValue)
const identityOptions = computed(() => [
  { value: 'verified_email', label: t('accessRules.matching.email') },
  { value: 'entra', label: t('accessRules.matching.entra') },
])
const grantColumns = ref<string[]>([])
watch(() => props.modelValue.grants_table, async table => {
  grantColumns.value = []
  const columns = table ? await props.loadColumns(table) : []
  if (table === props.modelValue.grants_table) grantColumns.value = columns
}, { immediate: true })

function update(patch: Partial<AccessPolicy>) {
  emit('update:modelValue', { ...props.modelValue, ...patch })
}
// Turning the table-name column on gives each grant-table rule its table's
// short name, which is what most grant tables use.
function toggleType(on: boolean) {
  emit('update:modelValue', {
    ...props.modelValue,
    source_column: on ? '' : null,
    tables: props.modelValue.tables.map(rule => rowMode(rule) === 'grant'
      ? { ...rule, source: on ? (rule.source || shortName(rule.table)) : null }
      : rule),
  })
}
function search(term: string) {
  return props.searchTables(term || '')
}
function problem(field: string) {
  const found = props.problems.find(p => p.field === field)
  return found ? t(found.key) : ''
}
</script>

<style scoped>
.field { @apply flex min-w-0 flex-col gap-1.5 text-xs font-medium text-ink-2; }
.error { @apply text-xs font-normal text-red-600 dark:text-red-400; }
</style>
