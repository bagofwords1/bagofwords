<template>
  <!-- MCP setup when the org has turned off personal API keys
       (allow_user_api_keys). Tokens cannot be generated and existing ones no
       longer work, but MCP clients that sign in through the browser (OAuth)
       still connect with just the server URL. -->
  <div class="space-y-5" data-testid="mcp-keys-disabled">
    <div class="flex items-start gap-2.5 rounded-lg border border-amber-200 dark:border-amber-900 bg-amber-50/70 dark:bg-amber-500/10 px-3 py-2.5">
      <UIcon name="i-heroicons-lock-closed" class="w-4 h-4 mt-0.5 shrink-0 text-amber-600 dark:text-amber-400" />
      <div class="text-xs text-gray-700 dark:text-gray-300 space-y-0.5">
        <div class="font-medium text-gray-900 dark:text-gray-100">{{ $t('mcpServerModal.keysDisabledTitle') }}</div>
        <p>{{ $t('mcpServerModal.keysDisabledBody') }}</p>
      </div>
    </div>

    <div>
      <div class="text-2xs uppercase tracking-wide text-gray-500 dark:text-gray-400 mb-2">{{ $t('mcpServerModal.serverUrl') }}</div>
      <div class="relative bg-gray-50 dark:bg-gray-900 rounded-lg border border-gray-200 dark:border-gray-700">
        <div class="px-3 py-2 pe-20 flex items-center gap-2 min-w-0">
          <div class="w-1.5 h-1.5 rounded-full bg-green-500 shrink-0"></div>
          <code class="font-mono text-xs text-gray-700 dark:text-gray-300 truncate text-left" dir="ltr">{{ serverUrl }}</code>
        </div>
        <div class="absolute top-1/2 -translate-y-1/2 end-2">
          <button
            class="flex items-center gap-1 px-2 py-1 rounded text-xs transition-colors text-ink-muted hover:text-ink-2 hover:bg-gray-200 dark:hover:bg-gray-600"
            @click="copy(serverUrl)"
          >
            <UIcon name="heroicons-clipboard-document" class="w-3.5 h-3.5" />
            {{ $t('mcpServerModal.copy') }}
          </button>
        </div>
      </div>
    </div>

    <div>
      <div class="text-2xs uppercase tracking-wide text-gray-500 dark:text-gray-400 mb-2">{{ $t('mcpServerModal.configuration') }}</div>
      <!-- pe-20 sits on the wrapper (page direction) so the copy button never
           covers the JSON; the JSON itself is always left-to-right. -->
      <div class="relative pe-20 bg-gray-50 dark:bg-gray-900 rounded-lg border border-gray-200 dark:border-gray-700">
        <pre class="px-3 py-2.5 font-mono text-xs text-gray-700 dark:text-gray-300 overflow-x-auto text-left" dir="ltr">{{ config }}</pre>
        <div class="absolute top-2 end-2">
          <button
            class="flex items-center gap-1 px-2 py-1 rounded text-xs transition-colors text-ink-muted hover:text-ink-2 hover:bg-gray-200 dark:hover:bg-gray-600"
            @click="copy(config)"
          >
            <UIcon name="heroicons-clipboard-document" class="w-3.5 h-3.5" />
            {{ $t('mcpServerModal.copy') }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { copyText } from '~/utils/clipboard'
const props = defineProps<{ serverUrl: string }>()

const toast = useToast()
const { t } = useI18n()

// URL-only: an OAuth-capable client discovers the sign-in flow from the
// server's 401 (WWW-Authenticate resource metadata), so no header is needed.
const config = computed(() => JSON.stringify({
  mcpServers: { bagofwords: { url: props.serverUrl } },
}, null, 2))

async function copy(text: string) {
  await copyText(text)
  toast.add({ title: t('mcpServerModal.toastCopied'), icon: 'i-heroicons-check-circle', color: 'green' })
}
</script>
