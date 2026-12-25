<template>
  <div v-for="section in sections" :key="section.kind" class="ps-3.5">
    <!-- Same order as an agent's group row (TreeGroup): label, hover actions,
         then the count LAST, so counts line up down the tree whatever actions a
         row carries. With the count before the actions, a row without a "+"
         (Evals, or a folder the caller may only read) drew its count 16px off. -->
    <div class="group/fkt flex h-8 items-center gap-1.5 rounded-md px-1.5 text-sm text-ink-muted hover:bg-surface-muted">
      <button type="button" class="flex h-full shrink-0 items-center"
        :aria-label="$t('agentsPage.' + section.kind)" :aria-expanded="!collapsed.has(section.kind)" @click="toggle(section.kind)">
        <UIcon name="i-heroicons-chevron-right" class="size-3" :class="collapsed.has(section.kind) ? 'rtl:rotate-180' : 'rtl-own-transform rotate-90'" />
      </button>
      <button type="button" class="flex h-full min-w-0 grow items-center gap-1.5 text-start" @click="$emit('pick', section.kind)">
        <UIcon :name="section.icon" class="size-4" />
        <span class="grow">{{ $t('agentsPage.' + section.kind) }}</span>
      </button>
      <!-- An agent's Evals group carries "new suite" and "new test"; a folder's
           does the same when the folder grants manage_evals. -->
      <button v-if="section.kind === 'evals' && evalsTree && addable('evals')" type="button" data-testid="folder-tree-add-suite"
        :class="actionClass" :title="$t('agentsPage.tipNewFolder')" :aria-label="$t('agentsPage.tipNewFolder')" @click.stop="newSuite">
        <UIcon name="i-heroicons-folder-plus" class="size-3" />
      </button>
      <!-- Same "+" an agent's Instructions / Files / Evals groups carry: a new
           instruction scoped to this folder, an upload into it, or a new test. -->
      <button v-if="addable(section.kind)" type="button" :data-testid="'folder-tree-add-' + addTestId[section.kind]"
        :class="actionClass" :title="$t('agentsPage.tipAdd')" :aria-label="$t('agentsPage.tipAdd')" @click.stop="add(section.kind)">
        <UIcon name="i-heroicons-plus" class="size-3" />
      </button>
      <span v-if="count(section.kind) !== undefined" class="shrink-0 text-xs tabular-nums" :data-testid="'folder-tree-count-' + section.kind">{{ count(section.kind) }}</span>
    </div>
    <!-- The eval branch draws its own row padding (TreeGroup's 14px steps), so
         its container only steps in one level, as an agent's suites do. -->
    <div v-if="!collapsed.has(section.kind) && section.kind === 'evals' && evalsTree" class="ps-3.5">
      <component :is="evalsTree.Branch" :folder-id="folder.id" />
    </div>
    <div v-else-if="!collapsed.has(section.kind)" class="ps-6">
      <button v-if="errors.has(section.kind)" class="text-xs text-ink-muted" @click="load(section.kind)">{{ $t('changelog.retry') }}</button>
      <Spinner v-else-if="!items[section.kind]" class="size-3 text-ink-muted" />
      <p v-else-if="!items[section.kind]?.length" class="py-1 text-2xs text-ink-muted">{{ $t(section.empty) }}</p>
      <template v-else-if="section.kind === 'instructions' && instrLeaf">
        <component :is="instrLeaf" v-for="item in items.instructions" :key="item.id" :ins="item" :indent="-1"
          :on-open="() => $emit('pick', 'instructions', item)" />
      </template>
      <button v-for="item in items[section.kind]" v-else :key="item.id" type="button" :title="item.name"
        class="block h-7 w-full truncate rounded-md px-2 text-start text-xs hover:bg-surface-muted"
        @click="$emit('pick', section.kind, item)">{{ item.name }}</button>
    </div>
  </div>
</template>
<script setup lang="ts">
import type {Component} from 'vue'
type Kind = 'instructions' | 'files' | 'evals'
type Item = {id: string, name: string}
// The explorer's instruction row, when this tree sits inside it: the same row
// an agent's Instructions list draws. Elsewhere, fall back to plain titles.
const instrLeaf = inject<Component | null>('knowledgeInstrLeaf', null)
// The explorer's eval tree for a folder (suites as folders, tests inside, the
// same rows an agent's Evals group draws). Elsewhere, fall back to suite names.
type FolderEvalsTree = {
  Branch: Component
  load: (folderId: string, force?: boolean) => void
  count: (folderId: string) => number | undefined
  newSuite: (folderId: string) => void
  newCase: (folderId: string) => void
}
const evalsTree = inject<FolderEvalsTree | null>('knowledgeFolderEvals', null)
const props = defineProps<{folder: {id: string, capabilities: string[], can_query: boolean}, revision: number}>()
const emit = defineEmits<{pick: [kind: Kind, item?: Item], add: [kind: 'instructions' | 'files']}>()
const actionClass = 'flex size-4 shrink-0 items-center justify-center rounded text-ink-muted opacity-0 hover:bg-gray-200 group-hover/fkt:opacity-100 focus:opacity-100 dark:hover:bg-gray-700 [@media(hover:none)]:opacity-100'
const addTestId = {instructions: 'instruction', files: 'file', evals: 'test'} as const
// The side panel's own gate (FolderKnowledge.canEdit): the folder grants manage_<kind>.
// Evals need the explorer's tree to author into; without it there is no "+".
const addable = (kind: Kind) => (kind !== 'evals' || !!evalsTree) && props.folder.capabilities.includes('manage_' + kind)
// Authoring into the Evals group opens it, so the suite named on the way
// shows up in the tree under the row that was clicked.
function add(kind: Kind) {
  if (kind !== 'evals') { emit('add', kind); return }
  collapsed.delete('evals')
  evalsTree?.newCase(props.folder.id)
}
function newSuite() {
  collapsed.delete('evals')
  evalsTree?.newSuite(props.folder.id)
}
// Evals count tests, as an agent's Evals group does; the other rows count items.
const count = (kind: Kind) => kind === 'evals' && evalsTree ? evalsTree.count(props.folder.id) : items[kind]?.length
const groups = [
  {kind:'instructions', icon:'i-heroicons-document-text', empty:'agentsPage.noInstructions'},
  {kind:'files', icon:'i-heroicons-paper-clip', empty:'agentsPage.noFiles'},
  {kind:'evals', icon:'i-heroicons-beaker', empty:'agentsPage.noSuites'},
] as const
const sections = computed(() => groups.filter(({kind}) => props.folder.capabilities.includes('manage_' + kind) || (kind !== 'evals' && props.folder.can_query)))
const items = reactive<Partial<Record<Kind, Item[]>>>({})
const errors = reactive(new Set<Kind>())
const collapsed = reactive(new Set<Kind>(groups.map(({kind}) => kind)))
const requests = {instructions:0, files:0, evals:0}
function toggle(kind: Kind) {
  if (collapsed.has(kind)) collapsed.delete(kind)
  else collapsed.add(kind)
}
async function load(kind: Kind) {
  if (kind === 'evals' && evalsTree) { evalsTree.load(props.folder.id, true); return }
  const request = ++requests[kind]
  errors.delete(kind)
  const {data,error} = await useMyFetch<Item[]>(`/folders/${props.folder.id}/knowledge/${kind}`)
  if (request !== requests[kind]) return
  items[kind] = data.value || []
  if (error.value) errors.add(kind)
}
// Key on what is listed, not on the folder object: the tree replaces every
// folder object on each reload (a rename, share or move), and reloading three
// lists for every expanded folder each time queued the next request behind them.
// A change that moves knowledge between folders (deleting a folder and keeping
// its contents) must bump `revision` instead: KnowledgeExplorer does on delete.
const sectionKey = computed(() => props.folder.id + ':' + sections.value.map(({kind}) => kind).join(','))
watch([sectionKey, () => props.revision], () => Promise.all(sections.value.map(({kind}) => load(kind))), {immediate:true})
</script>
