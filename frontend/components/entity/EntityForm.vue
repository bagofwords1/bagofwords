<template>
  <!-- Stacked by default (the report's Save Query); `compact` lays title,
       a one-line description, agents and status on a single row, for a
       form that sits above a code editor. -->
  <div :class="compact
    ? ['grid grid-cols-1 gap-x-3 gap-y-2', showStatus ? 'lg:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)_220px_140px]' : 'lg:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)_220px]']
    : 'max-w-2xl mx-auto space-y-4'">
    <!-- Title (a host that has its own name field hides this one) -->
    <div v-if="showTitle">
      <label class="text-xs font-medium text-gray-700 dark:text-gray-300 mb-1 block">{{ $t('entityForm.title') }}</label>
      <input v-text-dir
        v-model="localForm.title"
        type="text"
        placeholder="Revenue by month"
        class="border border-gray-300 dark:border-gray-600 rounded-lg px-3 py-1.5 w-full text-sm focus:outline-none focus:border-blue-500 bg-white dark:bg-gray-800 text-gray-900 dark:text-gray-100 placeholder:text-ink-subtle dark:placeholder:text-gray-500"
      />
    </div>

    <!-- Description -->
    <div>
      <label class="text-xs font-medium text-gray-700 dark:text-gray-300 mb-1 block">{{ $t('entityForm.description') }}</label>
      <textarea v-text-dir.align
        v-model="localForm.description"
        :rows="compact ? 1 : 4"
        placeholder="Description"
        :class="compact ? 'resize-none' : 'min-h-[100px]'"
        class="border border-gray-300 dark:border-gray-600 rounded-lg px-3 py-1.5 w-full text-sm focus:outline-none focus:border-blue-500 bg-white dark:bg-gray-800 text-gray-900 dark:text-gray-100 placeholder:text-ink-subtle dark:placeholder:text-gray-500"
      />
    </div>

    <!-- Agents (data sources) the entity is attached to -->
    <div data-testid="entity-form-agents">
      <label class="text-xs font-medium text-gray-700 dark:text-gray-300 mb-1 block">{{ $t('entityForm.agents') }}</label>
      <USelectMenu
        v-model="selectedDataSourceIds"
        :options="dataSourceOptions"
        option-attribute="name"
        value-attribute="id"
        size="xs"
        multiple
        class="w-full text-xs shadow-none"
      >
        <template #label>
          <div class="flex items-center flex-wrap gap-1">
            <span v-if="selectedDataSourceIds.length === 0" class="text-gray-500 dark:text-gray-400">{{ $t('entityForm.selectAgents') }}</span>
            <div v-else class="flex items-center flex-wrap gap-1">
              <span v-for="ds in selectedDataSourceObjects" :key="ds.id" class="flex items-center bg-blue-100 dark:bg-blue-900/50 text-blue-800 dark:text-blue-300 text-2xs px-1.5 py-0.5 rounded">
                <DataSourceIcon :type="ds.type" :icon-token="ds.icon_token" :icon="ds.icon" class="h-3 me-1" />
                {{ ds.name }}
              </span>
            </div>
          </div>
        </template>
        <template #option="{ option }">
          <div class="flex items-center justify-between w-full py-1 pe-2">
            <div class="flex items-center">
              <DataSourceIcon :type="option.type" :icon-token="option.icon_token" :icon="option.icon" class="h-3 me-2" />
              <span class="text-xs">{{ option.name }}</span>
            </div>
            <UCheckbox
              :model-value="selectedDataSourceIds.includes(String(option.id))"
              @update:model-value="toggleDataSource(String(option.id))"
              @click.stop
              class="flex-shrink-0 ms-2"
            />
          </div>
        </template>
      </USelectMenu>
    </div>

    <!-- Status -->
    <div v-if="showStatus">
      <label class="text-xs font-medium text-gray-600 dark:text-gray-400 mb-1.5 block">{{ $t('entityForm.status') }}</label>
      <USelectMenu
        size="xs"
        v-model="localForm.status"
        :options="statusOptions"
        option-attribute="label"
        value-attribute="value"
        class="w-full text-xs"
      >
        <template #label>
          <div class="inline-flex items-center text-xs">
            <span :class="getStatusClass(localForm.status)" class="inline-flex px-2 py-0.5 text-2xs font-medium rounded-full">
              {{ getCurrentStatusDisplayText() }}
            </span>
          </div>
        </template>
        <template #option="{ option }">
          <div class="flex items-center gap-2 text-xs">
            <span :class="getStatusClass(option.value)" class="inline-flex px-2 py-1 !text-xs font-medium rounded-full">
              {{ option.label }}
            </span>
          </div>
        </template>
      </USelectMenu>
    </div>

    <!-- Live data: the query runs whenever its rows are read (agent,
         dashboards, its page) instead of serving the stored result. -->
    <div
      v-if="showLive"
      :class="compact ? 'lg:col-span-full' : ''"
      class="flex flex-wrap items-center gap-x-3 gap-y-1"
      data-testid="entity-form-live"
    >
      <UToggle
        :model-value="!!localForm.auto_refresh_enabled"
        size="sm"
        :aria-label="$t('entityForm.live')"
        data-testid="entity-form-live-toggle"
        @update:model-value="setLive"
      />
      <span class="text-xs font-medium text-ink-2">{{ $t('entityForm.live') }}</span>
      <span class="text-2xs text-ink-muted basis-full sm:basis-auto sm:flex-1 min-w-0">{{ $t('entityForm.liveHelp') }}</span>
      <div v-if="localForm.auto_refresh_enabled" class="flex items-center gap-2">
        <label class="text-2xs text-ink-muted" for="entity-form-live-reuse">{{ $t('entityForm.liveReuse') }}</label>
        <USelectMenu
          id="entity-form-live-reuse"
          :model-value="maxAgeKey"
          :options="maxAgeOptions"
          option-attribute="label"
          value-attribute="value"
          size="xs"
          class="w-56 text-xs"
          data-testid="entity-form-live-reuse"
          @update:model-value="setMaxAge"
        />
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import DataSourceIcon from '~/components/DataSourceIcon.vue'
import { useMyFetch } from '~/composables/useMyFetch'

interface DataSource {
  id: string
  name: string
  type: string
  icon?: string | null
  icon_token?: string | null
}

interface EntityFormData {
  type: string
  title: string
  description: string | null
  status: string
  data_source_ids?: string[]
  global_status?: string | null
  entity_id?: string  // For checking if editing suggested entity
  // Live data (backend app/services/entity_live.py): run on every read,
  // reusing a result up to the max age (interval + unit; none = every time).
  auto_refresh_enabled?: boolean
  auto_refresh_interval?: number | null
  auto_refresh_interval_unit?: string | null
}

const props = withDefaults(defineProps<{
  modelValue: EntityFormData
  showStatus?: boolean
  compact?: boolean
  showLive?: boolean
  showTitle?: boolean
}>(), {
  showTitle: true,
  showStatus: true,
  compact: false,
  showLive: true,
})

const { t } = useI18n()

const emit = defineEmits<{
  (e: 'update:modelValue', value: EntityFormData): void
}>()

const availableDataSources = ref<DataSource[]>([])
const selectedDataSourceIds = ref<string[]>([])

const localForm = computed({
  get: () => props.modelValue,
  set: (value) => emit('update:modelValue', value)
})

const dataSourceOptions = computed(() => availableDataSources.value)

const selectedDataSourceObjects = computed(() => {
  return availableDataSources.value.filter(ds => selectedDataSourceIds.value.includes(ds.id))
})

// Make status options dynamic based on entity state
const statusOptions = computed(() => {
  const isEditingSuggested = props.modelValue.global_status === 'suggested'

  if (isEditingSuggested) {
    // For suggested entities being reviewed by admin
    return [
      { label: 'Draft - Pending Approval', value: 'draft' },
      { label: 'Published - Approve', value: 'published' },
      { label: 'Archived - Reject', value: 'archived' }
    ]
  } else {
    // For regular entities
    return [
      { label: 'Draft', value: 'draft' },
      { label: 'Published', value: 'published' },
      { label: 'Archived', value: 'archived' }
    ]
  }
})

const getCurrentStatusDisplayText = () => {
  const currentStatus = localForm.value.status
  const isEditingSuggested = props.modelValue.global_status === 'suggested'

  if (isEditingSuggested) {
    const suggestedStatusMap = {
      draft: 'Draft - Pending Approval',
      published: 'Published - Approve',
      archived: 'Archived - Reject'
    }
    return suggestedStatusMap[currentStatus as keyof typeof suggestedStatusMap] || currentStatus
  } else {
    return formatStatus(currentStatus)
  }
}

const formatStatus = (status: string) => {
  const statusMap = {
    draft: 'Draft',
    published: 'Published',
    archived: 'Archived'
  }
  return statusMap[status as keyof typeof statusMap] || status
}

const getStatusClass = (status: string) => {
  const statusClasses = {
    draft: 'bg-yellow-100 text-yellow-800',
    published: 'bg-green-100 text-green-800',
    archived: 'bg-gray-100 text-gray-800'
  }
  return statusClasses[status as keyof typeof statusClasses] || 'bg-gray-100 text-gray-800'
}

// ── Live data ──────────────────────────────────────────────────────────────
// The max age is offered as a few presets; a stored value outside them is
// still shown (as its own option) and kept unless the user picks another.
const MAX_AGE_PRESETS: Array<{ key: string; interval: number | null; unit: string | null; label: string }> = [
  { key: 'always', interval: null, unit: null, label: 'entityForm.liveReuseAlways' },
  { key: '5:minutes', interval: 5, unit: 'minutes', label: 'entityForm.liveReuse5m' },
  { key: '1:hours', interval: 1, unit: 'hours', label: 'entityForm.liveReuse1h' },
  { key: '1:days', interval: 1, unit: 'days', label: 'entityForm.liveReuse1d' },
]
const maxAgeKey = computed(() => {
  const f = localForm.value
  return f.auto_refresh_interval && f.auto_refresh_interval_unit
    ? `${f.auto_refresh_interval}:${f.auto_refresh_interval_unit}` : 'always'
})
const maxAgeOptions = computed(() => {
  const opts = MAX_AGE_PRESETS.map(p => ({ value: p.key, label: t(p.label) }))
  if (!opts.some(o => o.value === maxAgeKey.value)) {
    const [n, unit] = maxAgeKey.value.split(':')
    opts.push({ value: maxAgeKey.value, label: t('entityForm.liveReuseCustom', { n, unit }) })
  }
  return opts
})
function setLive(on: boolean) {
  emit('update:modelValue', { ...props.modelValue, auto_refresh_enabled: on })
}
function setMaxAge(key: string) {
  const preset = MAX_AGE_PRESETS.find(p => p.key === key)
  if (!preset) return
  emit('update:modelValue', {
    ...props.modelValue,
    auto_refresh_interval: preset.interval,
    auto_refresh_interval_unit: preset.unit,
  })
}

const toggleDataSource = (dataSourceId: string) => {
  if (selectedDataSourceIds.value.includes(dataSourceId)) {
    selectedDataSourceIds.value = selectedDataSourceIds.value.filter(id => id !== dataSourceId)
  } else {
    selectedDataSourceIds.value.push(dataSourceId)
  }
}

const fetchDataSources = async () => {
  try {
    const { data, error } = await useMyFetch<DataSource[]>('/data_sources/active', {
      method: 'GET'
    })

    if (error.value) {
      console.error('Failed to fetch data sources:', error.value)
    } else if (data.value) {
      availableDataSources.value = data.value
    }
  } catch (err) {
    console.error('Error fetching data sources:', err)
  }
}

// Watch for changes in selected data sources and update the parent form
watch(selectedDataSourceIds, (newIds) => {
  emit('update:modelValue', {
    ...props.modelValue,
    data_source_ids: newIds
  })
}, { deep: true })

// Initialize selected data sources from modelValue
watch(() => props.modelValue.data_source_ids, (newIds) => {
  if (newIds && JSON.stringify(newIds) !== JSON.stringify(selectedDataSourceIds.value)) {
    selectedDataSourceIds.value = [...newIds]
  }
}, { immediate: true })

onMounted(() => {
  fetchDataSources()
  // Initialize from existing data
  if (props.modelValue.data_source_ids) {
    selectedDataSourceIds.value = [...props.modelValue.data_source_ids]
  }
})
</script>
