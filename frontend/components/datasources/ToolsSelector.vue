<template>
  <div class="w-full">
    <!-- Header -->
    <div v-if="showHeader" class="mb-4 flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
      <div class="min-w-0">
        <h1 class="text-lg font-semibold">{{ $t('toolsSelector.title') }}</h1>
        <p class="text-ink-muted text-sm">{{ $t('toolsSelector.subtitle') }}</p>
      </div>
      <div v-if="(canAddMcp || canAddApi) && connections.length" class="flex flex-wrap items-center gap-2">
        <UButton v-if="canAddMcp" color="blue" variant="solid" size="xs" icon="i-heroicons-plus" data-testid="tools-add-mcp" @click="dialogs?.openAdd('mcp')">
          {{ $t('toolsSelector.addMcp') }}
        </UButton>
        <UButton v-if="canAddApi" color="blue" variant="outline" size="xs" icon="i-heroicons-plus" data-testid="tools-add-api" @click="dialogs?.openAdd('custom_api')">
          {{ $t('toolsSelector.addCustomApi') }}
        </UButton>
      </div>
    </div>

    <!-- Loading -->
    <div v-if="loading" class="text-sm text-ink-muted py-10 flex items-center justify-center">
      <Spinner class="w-4 h-4 me-2" />
      {{ $t('toolsSelector.loading') }}
    </div>

    <!-- Could not load: never shown as "this agent has no tools". -->
    <div v-else-if="loadFailed" role="alert" class="py-10 text-center" data-testid="tools-load-error">
      <p class="text-sm text-red-600 dark:text-red-400 mb-3">{{ $t('connectionTools.loadFailed') }}</p>
      <UButton size="xs" color="gray" variant="soft" data-testid="tools-load-retry" @click="loadAllTools()">{{ $t('common.retry') }}</UButton>
    </div>

    <!-- Empty state -->
    <div v-else-if="connections.length === 0" class="py-16 px-4 text-center border border-dashed border-line-strong rounded-lg">
      <UIcon name="i-heroicons-server-stack" class="w-10 h-10 mx-auto text-ink-subtle mb-3" />
      <p class="text-sm text-ink-2 mb-1">{{ $t('toolsSelector.emptyTitle') }}</p>
      <p class="text-xs text-ink-muted mb-4">{{ $t('toolsSelector.emptyHint') }}</p>
      <div v-if="canAddMcp || canAddApi" class="flex flex-wrap items-center justify-center gap-2">
        <UButton v-if="canAddMcp" color="blue" variant="soft" size="xs" icon="i-heroicons-plus" data-testid="tools-add-mcp" @click="dialogs?.openAdd('mcp')">
          {{ $t('toolsSelector.addMcp') }}
        </UButton>
        <UButton v-if="canAddApi" color="blue" variant="soft" size="xs" icon="i-heroicons-plus" data-testid="tools-add-api" @click="dialogs?.openAdd('custom_api')">
          {{ $t('toolsSelector.addCustomApi') }}
        </UButton>
      </div>
    </div>

    <!-- Connections with tools -->
    <div v-else class="space-y-4">
      <p class="text-xs text-ink-muted" data-testid="tools-policy-help">{{ $t('toolsSelector.policyHelp') }}</p>
      <div v-for="conn in connections" :key="conn.id" class="border border-gray-200 dark:border-gray-700 rounded-lg overflow-hidden" :data-testid="`tools-card-${conn.id}`">
        <!-- Connection header -->
        <div class="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 px-4 py-2.5 bg-gray-50 dark:bg-gray-900 border-b border-gray-200 dark:border-gray-700">
          <div class="flex items-center gap-2 min-w-0">
            <span class="text-sm font-medium text-gray-900 dark:text-white truncate" :title="conn.name" dir="auto">{{ conn.name }}</span>
            <span class="shrink-0 text-2xs px-1.5 py-0.5 rounded-full bg-gray-200 dark:bg-gray-700 text-gray-600 dark:text-gray-400 uppercase font-medium tracking-wide">{{ isBuiltinActions(conn) ? $t('connectionTools.builtinBadge') : conn.type === 'remote_ssh' ? 'SSH' : conn.type === 'remote_smb' ? 'SMB' : conn.type === 'custom_api' ? 'API' : 'MCP' }}</span>
          </div>
          <div class="flex items-center gap-1.5 ms-auto">
            <span class="text-2xs text-ink-muted me-1 nums" data-testid="tools-enabled-count">
              {{ $t('toolsSelector.nEnabled', { enabled: getEnabledCount(conn.id), total: getToolCount(conn.id) }) }}
            </span>
            <!-- Connection-level actions need manage_connection on it, which
                 managing the agent does not imply. -->
            <template v-if="canManageConnection(conn)">
              <UTooltip v-if="!isBuiltinActions(conn)" :text="$t('toolsSelector.refreshTip')">
                <button
                  type="button"
                  :aria-label="$t('toolsSelector.refreshTip')"
                  :disabled="!!refreshing[conn.id]"
                  class="p-1 rounded hover:bg-gray-200 dark:hover:bg-gray-700 disabled:opacity-50"
                  data-testid="tools-refresh"
                  @click="refreshTools(conn)"
                >
                  <Spinner v-if="refreshing[conn.id]" class="w-3.5 h-3.5" />
                  <UIcon v-else name="heroicons-arrow-path" class="w-3.5 h-3.5 text-ink-muted" />
                </button>
              </UTooltip>
              <UTooltip :text="$t('data.editConnection')">
                <button
                  type="button"
                  :aria-label="$t('data.editConnection')"
                  class="p-1 rounded hover:bg-gray-200 dark:hover:bg-gray-700"
                  data-testid="tools-edit-connection"
                  @click="dialogs?.openEdit(conn)"
                >
                  <UIcon name="heroicons-pencil-square" class="w-3.5 h-3.5 text-ink-muted" />
                </button>
              </UTooltip>
              <UTooltip v-if="canUpdate && !isBuiltinActions(conn)" :text="$t('data.deleteConnection')">
                <button
                  type="button"
                  :aria-label="$t('data.deleteConnection')"
                  data-testid="tools-delete-connection"
                  class="p-1 rounded hover:bg-red-50 dark:hover:bg-red-950"
                  @click="dialogs?.openDelete(conn)"
                >
                  <UIcon name="heroicons-trash" class="w-3.5 h-3.5 text-ink-muted hover:text-red-500" />
                </button>
              </UTooltip>
            </template>
          </div>
        </div>

        <!-- Search (only if > 5 tools) -->
        <div v-if="getToolCount(conn.id) > 5" class="px-4 pt-2">
          <input
            v-model="searches[conn.id]"
            type="text"
            :placeholder="$t('toolsSelector.filter')"
            :aria-label="$t('toolsSelector.filter')"
            data-testid="tools-filter"
            class="border border-gray-200 dark:border-gray-700 rounded px-2 py-1 w-full max-w-xs h-7 text-xs bg-white dark:bg-gray-900 focus:outline-none focus:border-blue-400"
          />
        </div>

        <!-- Select-all + bulk actions. A connection can expose dozens of tools;
             setting each one individually is a click per tool per column. -->
        <div
          v-if="getFilteredTools(conn.id).length > 0"
          class="flex flex-wrap items-center gap-2 px-4 py-1.5 text-xs border-b border-gray-100 dark:border-gray-800"
          :class="selectedCount(conn.id) > 0 ? 'bg-blue-50/60 dark:bg-blue-950/30' : ''"
          data-testid="tools-bulk-bar"
        >
          <UCheckbox
            color="blue"
            :model-value="allSelected(conn.id)"
            :indeterminate="someSelected(conn.id)"
            :aria-label="$t('toolsSelector.selectAll')"
            data-testid="tools-select-all"
            @update:model-value="(val: boolean) => toggleSelectAll(conn.id, val)"
          />
          <span v-if="selectedCount(conn.id) === 0" class="text-2xs text-ink-muted">
            {{ $t('toolsSelector.selectAll') }}
          </span>
          <template v-else>
            <span class="text-2xs font-medium text-gray-600 dark:text-gray-300" data-testid="tools-selected-count">
              {{ $t('toolsSelector.nSelected', { count: selectedCount(conn.id) }) }}
            </span>
            <template v-if="canUpdate">
              <span class="h-3 w-px bg-gray-200 dark:bg-gray-700"></span>
              <button
                class="px-1.5 py-0.5 rounded text-gray-600 dark:text-gray-300 hover:bg-white dark:hover:bg-gray-800 disabled:opacity-50"
                :disabled="bulkBlocked(conn.id)"
                data-testid="tools-bulk-enable"
                @click="bulkSetEnabled(conn.id, true)"
              >{{ $t('toolsSelector.bulkEnable') }}</button>
              <button
                class="px-1.5 py-0.5 rounded text-gray-600 dark:text-gray-300 hover:bg-white dark:hover:bg-gray-800 disabled:opacity-50"
                :disabled="bulkBlocked(conn.id)"
                data-testid="tools-bulk-disable"
                @click="bulkSetEnabled(conn.id, false)"
              >{{ $t('toolsSelector.bulkDisable') }}</button>
              <span class="h-3 w-px bg-gray-200 dark:bg-gray-700"></span>
              <span class="text-2xs uppercase tracking-wide text-ink-muted">{{ $t('toolsSelector.adminPolicy') }}</span>
              <select
                :value="''"
                :disabled="bulkBlocked(conn.id)"
                :aria-label="$t('toolsSelector.adminPolicyTip')"
                class="text-2xs border border-gray-200 dark:border-gray-700 rounded px-1 py-0.5 bg-white dark:bg-gray-900 text-gray-600 dark:text-gray-400 focus:outline-none focus:border-blue-400 disabled:opacity-50"
                data-testid="tools-bulk-policy"
                @change="(e: Event) => bulkSetPolicy(conn.id, (e.target as HTMLSelectElement))"
              >
                <option value="">{{ $t('toolsSelector.bulkSetPolicy') }}</option>
                <option v-for="p in commonPolicies(selectedTools(conn.id), 'agent')" :key="p" :value="p">{{ policyLabel(p) }}</option>
              </select>
              <button
                class="px-1.5 py-0.5 rounded text-gray-500 dark:text-gray-400 hover:bg-white dark:hover:bg-gray-800 disabled:opacity-50"
                :disabled="bulkBlocked(conn.id)"
                :title="$t('toolsSelector.resetTip')"
                data-testid="tools-bulk-reset"
                @click="bulkReset(conn.id)"
              >{{ $t('toolsSelector.reset') }}</button>
            </template>
            <span class="h-3 w-px bg-gray-200 dark:bg-gray-700"></span>
            <span class="text-2xs uppercase tracking-wide text-ink-muted">{{ $t('toolsSelector.myPolicy') }}</span>
            <select
              :value="''"
              :disabled="bulkBlocked(conn.id)"
              :aria-label="$t('toolsSelector.myPolicyTip')"
              class="text-2xs border border-gray-200 dark:border-gray-700 rounded px-1 py-0.5 bg-white dark:bg-gray-900 text-gray-600 dark:text-gray-400 focus:outline-none focus:border-blue-400 disabled:opacity-50"
              data-testid="tools-bulk-my-policy"
              @change="(e: Event) => bulkSetMyPolicy(conn.id, (e.target as HTMLSelectElement))"
            >
              <option value="">{{ $t('toolsSelector.bulkSetPolicy') }}</option>
              <option value="__clear__">{{ $t('toolsSelector.bulkClearMyPolicy') }}</option>
              <option v-for="p in commonPolicies(selectedTools(conn.id), 'mine')" :key="p" :value="p">{{ policyLabel(p) }}</option>
            </select>
            <button
              class="ms-auto px-1.5 py-0.5 rounded text-ink-muted hover:text-gray-600 dark:hover:text-gray-400"
              data-testid="tools-bulk-clear"
              @click="clearSelection(conn.id)"
            >{{ $t('toolsSelector.clearSelection') }}</button>
            <Spinner v-if="bulkBusy" class="w-3 h-3" />
          </template>
        </div>

        <!-- Tool list -->
        <ul v-if="getFilteredTools(conn.id).length > 0" class="divide-y divide-gray-100 dark:divide-gray-800">
          <li
            v-for="tool in getFilteredTools(conn.id)"
            :key="tool.id"
            class="px-4 py-2 hover:bg-gray-50/50 dark:hover:bg-gray-800 transition-colors"
          >
            <div class="flex flex-wrap items-center gap-x-4 gap-y-1.5">
              <div class="flex items-start gap-3 min-w-0 flex-1 basis-72">
                <!-- Row selection (feeds the bulk bar above). The enabled state
                     is a toggle on the other side so the two aren't confused. -->
                <UCheckbox
                  color="blue"
                  class="shrink-0"
                  :model-value="!!selected[tool.id]"
                  :aria-label="$t('toolsSelector.selectTool', { name: tool.name })"
                  data-testid="tool-select"
                  @update:model-value="(val: boolean) => setSelected(tool.id, val)"
                />
                <button
                  type="button"
                  class="flex items-start gap-1.5 min-w-0 flex-1 text-start"
                  :aria-expanded="!!expandedTools[tool.id]"
                  data-testid="tool-expand"
                  @click="toggleExpand(tool.id)"
                >
                  <UIcon
                    :name="expandedTools[tool.id] ? 'heroicons-chevron-down' : 'heroicons-chevron-right'"
                    class="w-3 h-3 mt-1 text-ink-muted shrink-0 rtl-flip"
                  />
                  <span class="min-w-0 flex-1">
                    <span class="flex flex-wrap items-center gap-x-1.5 gap-y-0.5 min-w-0">
                      <code class="min-w-0 text-sm text-ink font-medium break-all" dir="ltr">{{ tool.name }}</code>
                      <!-- HTTP identity for custom_api tools: method chip + path -->
                      <span
                        v-if="tool.metadata?.method"
                        class="text-2xs px-1 py-0.5 rounded font-semibold tracking-wide shrink-0"
                        :class="methodChipClass(tool.metadata.method)"
                        data-testid="tool-http-method"
                      >{{ tool.metadata.method }}</span>
                      <code
                        v-if="tool.metadata?.path"
                        class="min-w-0 text-2xs text-ink-muted break-all"
                        dir="ltr"
                        data-testid="tool-http-path"
                      >{{ tool.metadata.path }}</code>
                      <UIcon v-if="tool.policy_locked" name="heroicons-lock-closed" class="w-3 h-3 text-amber-600 shrink-0" :title="$t('connectionTools.lockHint')" data-testid="tool-policy-locked" />
                      <span v-if="canUpdate && tool.has_overlay" class="text-2xs px-1 py-0.5 rounded bg-blue-50 dark:bg-blue-950 text-blue-600 dark:text-blue-300 shrink-0" :title="$t('toolsSelector.customizedTip')" data-testid="tool-customized">{{ $t('toolsSelector.customized') }}</span>
                    </span>
                    <span v-if="tool.description" class="block text-2xs text-ink-muted truncate rtl:text-right" dir="auto">{{ tool.description }}</span>
                  </span>
                </button>
              </div>

              <div class="flex flex-wrap items-center gap-x-3 gap-y-1.5 ms-auto">
                <!-- Off for every agent: said in words, with the way to change it. -->
                <span v-if="offOnConnection(tool)" class="text-2xs text-ink-muted" data-testid="tool-off-on-connection">
                  {{ $t('toolsSelector.offOnConnection') }}
                  <button v-if="canManageConnection(conn)" type="button" class="text-blue-600 dark:text-blue-400 hover:underline" @click="dialogs?.openEdit(conn, 'tools')">{{ $t('toolsSelector.changeOnConnection') }}</button>
                </span>
                <span v-else-if="!tool.is_enabled" class="text-2xs text-ink-muted">{{ $t('connectionTools.off') }}</span>
                <button
                  v-if="canUpdate && tool.has_overlay"
                  type="button"
                  :disabled="isBusy(tool)"
                  class="text-2xs text-ink-muted hover:text-ink-2 disabled:opacity-50"
                  :title="$t('toolsSelector.resetTip')"
                  data-testid="tool-reset"
                  @click="resetTool(tool)"
                >{{ $t('toolsSelector.reset') }}</button>
                <!-- Enabled: the admin on/off switch for this tool -->
                <UToggle
                  v-if="canUpdate"
                  color="blue"
                  size="2xs"
                  :model-value="tool.is_enabled"
                  :disabled="isBusy(tool) || offOnConnection(tool)"
                  :aria-label="$t('connectionTools.enabled', { name: tool.name })"
                  :title="offOnConnection(tool) ? $t('toolsSelector.offOnConnectionTip') : $t('toolsSelector.enabledTip')"
                  data-testid="tool-enabled-toggle"
                  @update:model-value="(val: boolean) => toggleTool(tool, val)"
                />
                <!-- Agent policy: editable for agent admins, read-only badge otherwise -->
                <label class="flex items-center gap-1" :title="$t('toolsSelector.adminPolicyTip')">
                  <span class="text-2xs text-ink-muted">{{ $t('toolsSelector.adminPolicy') }}</span>
                  <select
                    v-if="canUpdate"
                    :value="tool.policy"
                    :disabled="isBusy(tool)"
                    :aria-label="$t('connectionTools.policyFor', { name: tool.name })"
                    class="text-2xs border border-gray-200 dark:border-gray-700 rounded px-1 py-0.5 bg-white dark:bg-gray-900 text-gray-600 dark:text-gray-400 focus:outline-none focus:border-blue-400 disabled:opacity-50"
                    data-testid="agent-policy-select"
                    @change="(e: Event) => setToolPolicy(tool, e.target as HTMLSelectElement)"
                  >
                    <option v-for="p in policyOptions(tool, 'agent')" :key="p" :value="p">{{ policyLabel(p) }}</option>
                  </select>
                  <span
                    v-else
                    class="text-2xs px-1.5 py-0.5 rounded bg-gray-100 dark:bg-gray-800 text-ink-muted"
                    data-testid="admin-policy-readonly"
                  >{{ policyLabel(tool.policy) }}</span>
                </label>
                <span v-if="myPolicyOverridden(tool)" class="text-2xs text-amber-700 dark:text-amber-400" :title="$t('toolsSelector.myPolicyOverriddenTip')" data-testid="my-policy-overridden">
                  {{ $t('toolsSelector.myPolicyOverridden', { policy: policyLabel(tool.user_policy || '') }) }}
                  <button type="button" :disabled="isBusy(tool)" class="text-blue-600 dark:text-blue-400 hover:underline disabled:opacity-50" data-testid="my-policy-clear" @click="clearMyPolicy(tool)">{{ $t('toolsSelector.myPolicyClear') }}</button>
                </span>
                <!-- Per-user policy: every member controls their own -->
                <label v-if="tool.policy !== 'deny'" class="flex items-center gap-1" :title="$t('toolsSelector.myPolicyTip')">
                  <span class="text-2xs text-ink-muted">{{ $t('toolsSelector.myPolicy') }}</span>
                  <select
                    :value="myPolicyShown(tool)"
                    :disabled="isBusy(tool)"
                    :aria-label="$t('toolsSelector.myPolicyFor', { name: tool.name })"
                    class="text-2xs border border-gray-200 dark:border-gray-700 rounded px-1 py-0.5 bg-white dark:bg-gray-900 focus:outline-none focus:border-blue-400 disabled:opacity-50"
                    :class="myPolicyShown(tool) ? 'text-blue-600 dark:text-blue-400 border-blue-200 dark:border-blue-800' : 'text-gray-600 dark:text-gray-400'"
                    data-testid="my-policy-select"
                    @change="(e: Event) => setMyPolicy(tool, e.target as HTMLSelectElement)"
                  >
                    <option value="">{{ $t('toolsSelector.policyInherit', { policy: policyLabel(tool.policy) }) }}</option>
                    <option v-for="p in policyOptions(tool, 'mine')" :key="p" :value="p">{{ policyLabel(p) }}</option>
                  </select>
                </label>
              </div>
            </div>

            <UButton v-if="conn.type === 'remote_ssh' && tool.name === 'execute_shell'" size="xs" variant="ghost" @click="editShellRules(tool.id)">{{ t('tools.remoteShell.mine') }}</UButton>
            <!-- Expanded -->
            <div v-if="expandedTools[tool.id]" class="mt-2 ms-7 space-y-2">
              <div v-if="tool.metadata?.method" class="flex items-center gap-1.5 text-xs">
                <span
                  class="text-2xs px-1 py-0.5 rounded font-semibold tracking-wide"
                  :class="methodChipClass(tool.metadata.method)"
                >{{ tool.metadata.method }}</span>
                <code class="text-2xs text-ink-muted break-all" dir="ltr">{{ tool.metadata.path }}</code>
              </div>
              <p v-if="tool.description" class="text-xs text-gray-500 dark:text-gray-400">{{ tool.description }}</p>
              <div v-if="tool.input_schema?.properties" class="text-xs">
                <div class="text-2xs text-ink-muted uppercase font-medium mb-1">{{ $t('toolsSelector.parameters') }}</div>
                <div class="grid gap-1">
                  <div
                    v-for="(prop, pname) in tool.input_schema.properties"
                    :key="pname"
                    class="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 text-xs"
                  >
                    <code class="text-2xs text-blue-700 dark:text-blue-300 bg-blue-50 dark:bg-blue-950 px-1 py-0.5 rounded">{{ pname }}</code>
                    <span class="text-ink-muted">{{ prop.type || 'any' }}</span>
                    <span v-if="(tool.input_schema.required || []).includes(pname)" class="text-2xs text-red-600 dark:text-red-400">{{ $t('toolsSelector.required') }}</span>
                    <span v-if="prop.description" class="text-ink-muted"><bdi>{{ prop.description }}</bdi></span>
                  </div>
                </div>
              </div>
              <details v-if="tool.input_schema" class="text-2xs text-ink-muted">
                <summary class="cursor-pointer hover:text-gray-600 dark:hover:text-gray-400">{{ $t('toolsSelector.rawSchema') }}</summary>
                <pre dir="ltr" class="mt-1 bg-gray-50 dark:bg-gray-900 rounded p-2 text-2xs font-mono text-gray-500 dark:text-gray-400 overflow-x-auto max-h-32 overflow-y-auto">{{ JSON.stringify(tool.input_schema, null, 2) }}</pre>
              </details>
            </div>
          </li>
        </ul>

        <!-- Empty tools -->
        <div v-else class="px-4 py-6 text-xs text-ink-muted text-center">
          {{ searches[conn.id]?.trim() && getToolCount(conn.id) ? $t('toolsSelector.noMatch') : $t('toolsSelector.noneYet') }}
          <button v-if="!getToolCount(conn.id) && canManageConnection(conn) && !isBuiltinActions(conn)" type="button" :disabled="!!refreshing[conn.id]" class="text-blue-600 dark:text-blue-400 hover:underline ms-1 disabled:opacity-50" @click="refreshTools(conn)">{{ $t('toolsSelector.refresh') }}</button>
        </div>
      </div>
    </div>
    <UModal v-model="rulesOpen">
      <div class="p-5 space-y-3">
        <h3 class="text-sm font-semibold text-ink">{{ t('tools.remoteShell.mine') }}</h3>
        <p class="text-xs text-ink-muted">{{ t('tools.remoteShell.override') }}</p>
        <UTextarea dir="ltr" v-model="rulesText" :rows="12" :aria-label="t('tools.remoteShell.mine')" class="font-mono" />
        <p v-if="rulesError" class="text-xs text-red-600">{{ rulesError }}</p>
        <UButton :loading="rulesSaving" @click="saveShellRules">{{ t('tools.remoteShell.save') }}</UButton>
      </div>
    </UModal>

    <ToolConnectionDialogs ref="dialogs" :ds-id="dsId" :connections="connections" @connections-changed="onConnectionsChanged" @tools-changed="loadAllTools({ quiet: true })" />
  </div>
</template>

<script setup lang="ts">
import { useCan } from '~/composables/usePermissions'
import { commonPolicies, filterTools, groupByConnection, myPolicyOverridden, myPolicyShown, offOnConnection, policyOptions, saveExclusively, type AgentTool } from '~/utils/agentTools'
import Spinner from '~/components/Spinner.vue'
import ToolConnectionDialogs from '~/components/datasources/ToolConnectionDialogs.vue'

const props = withDefaults(defineProps<{
  dsId: string
  connections: any[]
  canUpdate: boolean
  // Hide the heading + Add buttons when embedded in compact
  // surfaces (e.g. the create_agent chat card).
  showHeader?: boolean
}>(), { showHeader: true })

const emit = defineEmits<{
  // A connection was added, edited or deleted: the owner of `connections` re-reads it.
  (e: 'connections-changed'): void
  // The rows now shown, whenever they change, for whoever keeps a copy.
  (e: 'tools-changed', tools: AgentTool[]): void
}>()

const canManageConnection = (conn: any) => useCan('manage_connection', { type: 'connection', id: String(conn?.id) })

const dialogs = ref<InstanceType<typeof ToolConnectionDialogs> | null>(null)
const canAddMcp = computed(() => props.canUpdate && !!dialogs.value?.canAdd('mcp'))
const canAddApi = computed(() => props.canUpdate && !!dialogs.value?.canAdd('custom_api'))

const toast = useToast()
const { t } = useI18n()
const { getErrorMessage } = useErrorMessage()

const rulesOpen = ref(false)
const rulesText = ref('[]')
const rulesToolId = ref('')
const rulesError = ref('')
const rulesSaving = ref(false)
async function editShellRules(toolId: string) {
  const response = await useMyFetch(`/data_sources/${props.dsId}/tools/${toolId}/my_shell_rules`)
  if (response.error.value) { toast.add({ title: t('tools.remoteShell.failed'), color: 'red' }); return }
  rulesToolId.value = toolId
  rulesText.value = JSON.stringify(response.data.value || [], null, 2)
  rulesError.value = ''
  rulesOpen.value = true
}
async function saveShellRules() {
  rulesSaving.value = true
  rulesError.value = ''
  try {
    const rules = JSON.parse(rulesText.value)
    if (!Array.isArray(rules)) throw new Error('array')
    const response = await useMyFetch(`/data_sources/${props.dsId}/tools/${rulesToolId.value}/my_shell_rules`, { method: 'PUT', body: rules })
    if (response.error.value) throw response.error.value
    rulesOpen.value = false
  } catch { rulesError.value = t('tools.remoteShell.failed') }
  finally { rulesSaving.value = false }
}

const loading = ref(true)
const loadFailed = ref(false)
// Keyed by connection id: one card's refresh or filter never touches another's.
const refreshing = ref<Record<string, boolean>>({})
const searches = ref<Record<string, string>>({})
const expandedTools = ref<Record<string, boolean>>({})
const toolsByConnection = ref<Record<string, AgentTool[]>>({})

// ── Loading ─────────────────────────────────────────────────────────
let loadSeq = 0
// Bumped by every save, so a list read before the save is not shown after it.
let savedRevision = 0
/** quiet: keep the rows on screen while re-reading them. */
async function loadAllTools(opts: { quiet?: boolean } = {}) {
  const seq = ++loadSeq
  const revision = savedRevision
  if (!props.connections.length) {
    toolsByConnection.value = {}
    loading.value = loadFailed.value = false
    return
  }
  if (!opts.quiet) loading.value = true
  // One round-trip for all linked connections: the agent's rule merged with
  // the connection's. useMyFetch resolves on HTTP errors, so read `error`.
  const response = await useMyFetch<AgentTool[]>(`/data_sources/${props.dsId}/tools`, { method: 'GET' })
  if (seq !== loadSeq) return
  if (!response.error.value && revision !== savedRevision) return loadAllTools(opts)
  loading.value = false
  if (response.error.value) {
    // Rows already on screen stay; only a first load has nothing to show.
    if (opts.quiet && Object.keys(toolsByConnection.value).length) {
      toast.add({ title: t('connectionTools.loadFailed'), description: getErrorMessage(response.error.value, ''), color: 'red' })
    } else loadFailed.value = true
    return
  }
  loadFailed.value = false
  toolsByConnection.value = groupByConnection(response.data.value || [])
  emitTools()
}
function emitTools() {
  emit('tools-changed', Object.values(toolsByConnection.value).flat())
}

onMounted(() => loadAllTools())
watch(() => props.dsId, () => { toolsByConnection.value = {}; loadAllTools() })
watch(() => props.connections, () => loadAllTools({ quiet: true }))

function onConnectionsChanged() {
  emit('connections-changed')
  // Not every host re-reads `connections`; the rows are refreshed either way.
  void loadAllTools({ quiet: true })
}

// Outlook / Teams / Exchange / Freshdesk actions are defined by BOW, not discovered from
// a server: nothing to refresh.
function isBuiltinActions(conn: any): boolean {
  return ['outlook_mail', 'teams_messages', 'exchange_onprem', 'freshdesk'].includes(conn?.type)
}

async function refreshTools(conn: any) {
  if (refreshing.value[conn.id]) return
  refreshing.value[conn.id] = true
  try {
    // Re-discover on the connection, then re-read this agent's view of it.
    const response = await useMyFetch(`/connections/${conn.id}/refresh-tools`, { method: 'POST' })
    if (response.error.value) {
      toast.add({ title: t('toolsSelector.refreshFailedFor', { name: conn.name }), description: getErrorMessage(response.error.value, ''), color: 'red' })
      return
    }
    await loadAllTools({ quiet: true })
    toast.add({ title: t('toolsSelector.refreshed'), color: 'green' })
  } finally {
    refreshing.value[conn.id] = false
  }
}

// ── Selection ───────────────────────────────────────────────────────
// Flat map keyed by tool id; each connection's bulk bar looks only at the
// tools currently visible in its own (search-filtered) list.
const selected = ref<Record<string, boolean>>({})
const bulkBusy = ref(false)

function setSelected(toolId: string, val: boolean) {
  if (val) selected.value[toolId] = true
  else delete selected.value[toolId]
}
const selectedTools = (connectionId: string) => getFilteredTools(connectionId).filter(tool => selected.value[tool.id])
const selectedCount = (connectionId: string) => selectedTools(connectionId).length
function allSelected(connectionId: string): boolean {
  const visible = getFilteredTools(connectionId)
  return visible.length > 0 && visible.every(tool => selected.value[tool.id])
}
function someSelected(connectionId: string): boolean {
  return selectedCount(connectionId) > 0 && !allSelected(connectionId)
}
function toggleSelectAll(connectionId: string, val: boolean) {
  for (const tool of getFilteredTools(connectionId)) setSelected(tool.id, val)
}
function clearSelection(connectionId: string) {
  for (const tool of selectedTools(connectionId)) delete selected.value[tool.id]
}

// ── Saving ──────────────────────────────────────────────────────────
// A tool being saved: its controls, and a bulk change that includes it, wait.
const busy = ref<Record<string, boolean>>({})
const isBusy = (tool: AgentTool) => !!busy.value[tool.id]
const bulkBlocked = (connectionId: string) => bulkBusy.value || selectedTools(connectionId).some(isBusy)

/** Put the rows the server returned in place of the ones shown. */
function applyRows(rows: AgentTool[]) {
  savedRevision++
  const byId = new Map(rows.map(row => [row.id, row]))
  for (const [id, tools] of Object.entries(toolsByConnection.value)) {
    toolsByConnection.value[id] = tools.map(tool => byId.get(tool.id) || tool)
  }
  emitTools()
}

/** One save. Returns the server's rows, or null after saying why it failed. */
function save(tools: AgentTool[], url: string, opts: Record<string, any>, failedTitle: string): Promise<AgentTool[] | null> {
  return saveExclusively(busy.value, tools, async () => {
    const response = await useMyFetch<any>(`/data_sources/${props.dsId}/tools/${url}`, opts)
    if (response.error.value || !response.data.value) {
      toast.add({ title: failedTitle, description: getErrorMessage(response.error.value, ''), color: 'red' })
      return null
    }
    const rows: AgentTool[] = Array.isArray(response.data.value) ? response.data.value : [response.data.value]
    applyRows(rows)
    return rows
  })
}

const saveFailed = () => t('connectionTools.saveFailed')

function toggleTool(tool: AgentTool, enabled: boolean) {
  return save([tool], tool.id, { method: 'PUT', body: { is_enabled: enabled } }, saveFailed())
}
/** Drop this agent's own rule: the tool follows the connection again. */
function resetTool(tool: AgentTool) {
  return save([tool], tool.id, { method: 'DELETE' }, saveFailed())
}
async function setToolPolicy(tool: AgentTool, el: HTMLSelectElement) {
  // A native select already shows the new choice: put the saved one back if it failed.
  if (!await save([tool], tool.id, { method: 'PUT', body: { policy: el.value } }, saveFailed())) el.value = tool.policy
}
const clearMyPolicy = (tool: AgentTool) => save([tool], `${tool.id}/my_policy`, { method: 'DELETE' }, t('toolsSelector.myPolicyFailed'))
async function setMyPolicy(tool: AgentTool, el: HTMLSelectElement) {
  // Empty value = no personal rule: follow the agent's.
  const opts = el.value ? { method: 'PUT', body: { policy: el.value } } : { method: 'DELETE' }
  if (!await save([tool], `${tool.id}/my_policy`, opts, t('toolsSelector.myPolicyFailed'))) el.value = myPolicyShown(tool)
}

/** A change to every selected tool. `done` words the result from the rows that came back. */
async function runBulk(connectionId: string, url: string, method: string, body: Record<string, any>, done: (rows: AgentTool[]) => string) {
  const tools = selectedTools(connectionId)
  if (!tools.length || bulkBlocked(connectionId)) return
  bulkBusy.value = true
  try {
    const rows = await save(tools, url, { method, body: { tool_ids: tools.map(tool => tool.id), ...body } }, t('toolsSelector.bulkFailed'))
    if (!rows) return
    clearSelection(connectionId)
    toast.add({ title: done(rows), color: 'green' })
  } finally {
    bulkBusy.value = false
  }
}
function bulkSetEnabled(connectionId: string, enabled: boolean) {
  return runBulk(connectionId, 'batch', 'PUT', { is_enabled: enabled }, (rows) => {
    const count = rows.filter(row => row.is_enabled === enabled).length
    if (!enabled) return t('toolsSelector.bulkDisabled', { count })
    const skipped = rows.length - count
    return skipped ? t('toolsSelector.bulkEnabledSome', { count, skipped }) : t('toolsSelector.bulkEnabled', { count })
  })
}
function bulkSetPolicy(connectionId: string, el: HTMLSelectElement) {
  const policy = el.value
  el.value = ''  // the select is an action menu, not a bound value
  if (!policy) return
  return runBulk(connectionId, 'batch', 'PUT', { policy }, rows => t('toolsSelector.bulkPolicySet', { count: rows.length, policy: policyLabel(policy) }))
}
function bulkReset(connectionId: string) {
  return runBulk(connectionId, 'batch/reset', 'POST', {}, rows => t('toolsSelector.bulkResetDone', { count: rows.length }))
}
function bulkSetMyPolicy(connectionId: string, el: HTMLSelectElement) {
  const choice = el.value
  el.value = ''
  if (!choice) return
  const policy = choice === '__clear__' ? '' : choice
  return runBulk(connectionId, 'batch/my_policy', 'PUT', { policy }, rows => policy
    ? t('toolsSelector.bulkMyPolicySet', { count: rows.length, policy: policyLabel(policy) })
    : t('toolsSelector.bulkMyPolicyCleared', { count: rows.length }))
}

function methodChipClass(method: string): string {
  const map: Record<string, string> = {
    GET: 'bg-emerald-50 dark:bg-emerald-950 text-emerald-600 dark:text-emerald-400',
    POST: 'bg-blue-50 dark:bg-blue-950 text-blue-600 dark:text-blue-400',
    PUT: 'bg-amber-50 dark:bg-amber-950 text-amber-600 dark:text-amber-400',
    PATCH: 'bg-amber-50 dark:bg-amber-950 text-amber-600 dark:text-amber-400',
    DELETE: 'bg-red-50 dark:bg-red-950 text-red-600 dark:text-red-400',
  }
  return map[(method || '').toUpperCase()] || 'bg-gray-100 dark:bg-gray-800 text-gray-500 dark:text-gray-400'
}

function policyLabel(policy: string): string {
  const map: Record<string, string> = {
    allow: t('toolsSelector.policyAllow'),
    ask: t('toolsSelector.policyAsk'),
    confirm: t('toolsSelector.policyAsk'),
    auto: t('toolsSelector.policyAuto'),
    deny: t('toolsSelector.policyDeny'),
  }
  return map[policy] || policy
}

function toggleExpand(toolId: string) {
  expandedTools.value[toolId] = !expandedTools.value[toolId]
}

const getToolCount = (connectionId: string) => (toolsByConnection.value[connectionId] || []).length
const getEnabledCount = (connectionId: string) => (toolsByConnection.value[connectionId] || []).filter(tool => tool.is_enabled).length
const getFilteredTools = (connectionId: string) => filterTools(toolsByConnection.value[connectionId] || [], searches.value[connectionId])
</script>
