<template>
  <!-- The attach picker's body: upload, your files, connected drives, project
       files, with one search across them. Rendered by FileUploadComponent in
       its desktop popover and in its phone bottom sheet; that component owns
       all state and passes it in as ctx. -->
  <div :class="sheet ? 'w-full text-base' : 'w-72 text-sm'" class="p-1.5" :data-sheet="sheet || undefined">
    <!-- Search over every section at once -->
    <div class="relative mb-1">
      <Icon name="heroicons-magnifying-glass" class="w-4 h-4 text-ink-muted absolute start-2.5 top-1/2 -translate-y-1/2" />
      <input
        v-model="ctx.searchQuery"
        type="text"
        :placeholder="$t('filePicker.searchPlaceholder')"
        class="w-full ps-8 pe-3 py-1.5 text-sm rounded-md border border-gray-200 dark:border-gray-700 bg-transparent focus:outline-none focus:border-blue-400" />
    </div>

    <!-- "Files" drill-in: the user's own uploads -->
    <div v-if="ctx.view === 'files'">
      <button @click="ctx.goRoot" class="row font-medium text-ink-muted">
        <Icon name="heroicons-chevron-left" class="w-4 h-4 rtl-flip flex-shrink-0" />
        <span class="truncate">{{ $t('filePicker.files') }}</span>
      </button>
      <div class="max-h-60 overflow-y-auto">
        <button v-for="f in ctx.recentUploads" :key="f.id" @click="ctx.pickExisting(f)" class="row">
          <Icon name="heroicons-document" class="row-ic" />
          <span class="truncate flex-1 text-start">{{ f.filename }}</span>
          <Spinner v-if="ctx.picking[f.id]" class="w-3 h-3 text-blue-500 flex-shrink-0" />
        </button>
        <div v-if="ctx.recentUploads.length === 0" class="px-2 py-3 text-xs text-ink-muted">
          {{ ctx.searchTerm ? $t('filePicker.noResults') : $t('filePicker.noFilesYet') }}
        </div>
      </div>
    </div>

    <!-- Drive drill-in: a per-user Google Drive / OneDrive / SharePoint -->
    <div v-else-if="ctx.view === 'drive' && ctx.activeDrive">
      <button @click="ctx.goRoot" class="row font-medium text-ink-muted">
        <Icon name="heroicons-chevron-left" class="w-4 h-4 rtl-flip flex-shrink-0" />
        <DataSourceIcon :type="ctx.activeDrive.type" class="row-ic" />
        <span class="truncate">{{ ctx.activeDrive.name }}</span>
      </button>
      <div v-if="!ctx.activeDrive.connected" class="px-2 py-3">
        <button @click="ctx.connectDrive(ctx.activeDrive)"
          class="text-xs px-2.5 py-1 rounded-md border border-blue-300 text-blue-600 dark:text-blue-400 hover:bg-blue-50 dark:hover:bg-blue-950">
          {{ $t('filePicker.connect') }}
        </button>
      </div>
      <div v-else>
        <div v-if="ctx.activeDrive.loading" class="px-2 py-3 flex items-center gap-1.5 text-xs text-ink-muted">
          <Spinner class="w-3 h-3 text-blue-500" /> {{ $t('filePicker.searching') }}
        </div>
        <div v-else class="max-h-60 overflow-y-auto">
          <button v-for="f in ctx.activeDrive.files" :key="f.id" @click="ctx.pickDrive(ctx.activeDrive, f)" class="row">
            <Icon name="heroicons-document" class="row-ic" />
            <span class="truncate flex-1 text-start">{{ f.name }}</span>
            <Spinner v-if="ctx.picking[ctx.activeDrive.connection_id + ':' + f.id]" class="w-3 h-3 text-blue-500 flex-shrink-0" />
          </button>
          <div v-if="ctx.activeDrive.files.length === 0" class="px-2 py-3 text-xs text-ink-muted">
            {{ $t('filePicker.noResults') }}
          </div>
        </div>
      </div>
    </div>

    <!-- Flat search results across every source -->
    <div v-else-if="ctx.searchTerm">
      <div v-if="ctx.flatResults.length === 0" class="px-2 py-3 text-xs text-ink-muted">{{ $t('filePicker.noResults') }}</div>
      <div class="max-h-72 overflow-y-auto">
        <button v-for="r in ctx.flatResults" :key="r.key" @click="ctx.pickResult(r)" class="row">
          <DataSourceIcon v-if="r.kind === 'drive'" :type="r.conn.type" class="row-ic" />
          <Icon v-else name="heroicons-document" class="row-ic" />
          <span class="truncate flex-1 text-start">{{ r.name }}</span>
          <Spinner v-if="r.loading" class="w-3 h-3 text-blue-500 flex-shrink-0" />
        </button>
      </div>
    </div>

    <!-- Root menu -->
    <div v-else>
      <button @click="ctx.triggerUpload" class="row">
        <Icon name="heroicons-arrow-up-tray" class="row-ic" />
        <span class="flex-1 text-start">{{ $t('filePicker.uploadFile') }}</span>
      </button>
      <button @click="ctx.openFiles" class="row">
        <Icon name="heroicons-document-duplicate" class="row-ic" />
        <span class="flex-1 text-start">{{ $t('filePicker.files') }}</span>
        <Icon name="heroicons-chevron-right" class="w-4 h-4 text-ink-muted rtl-flip flex-shrink-0" />
      </button>
      <button v-for="conn in ctx.fileConnections" :key="conn.connection_id" @click="ctx.openDrive(conn)" class="row">
        <DataSourceIcon :type="conn.type" class="row-ic" />
        <span class="flex-1 text-start truncate">{{ conn.name }}</span>
        <Icon name="heroicons-chevron-right" class="w-4 h-4 text-ink-muted rtl-flip flex-shrink-0" />
      </button>

      <div v-if="ctx.projectFiles.length > 0" class="mt-1 pt-1 border-t border-gray-100 dark:border-gray-800">
        <div class="px-2 py-1 text-2xs font-semibold text-ink-muted uppercase tracking-wider">
          {{ $t('projects.overview.fromProject', { name: ctx.projectName }) }}
        </div>
        <div v-for="f in ctx.projectFiles" :key="f.id" class="row opacity-70 cursor-default">
          <Icon name="heroicons-folder" class="row-ic" />
          <span class="truncate">{{ f.filename }}</span>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import Spinner from './Spinner.vue';
import DataSourceIcon from './DataSourceIcon.vue';

defineProps<{ ctx: any, sheet?: boolean }>();
</script>

<style scoped>
.row {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  width: 100%;
  padding: 0.4rem 0.5rem;
  border-radius: 0.375rem;
  cursor: pointer;
  text-align: start;
}
/* Touch targets in the phone sheet. */
[data-sheet] .row { padding: 0.7rem 0.75rem; }
.row:hover { background-color: rgba(0, 0, 0, 0.04); }
/* `.dark .row`, never `:global(.dark) .row`: Vue drops what follows :global()
   and the rule becomes a bare `.dark {…}` (tests/unit/darkSelectorsScoped.mjs). */
.dark .row:hover { background-color: rgba(255, 255, 255, 0.06); }
.row-ic {
  width: 1.05rem;
  height: 1.05rem;
  flex-shrink: 0;
}
</style>
