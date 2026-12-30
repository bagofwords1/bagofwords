<template>
    <!-- Identity is resolved before mounting an app that owns conversations. -->
    <main v-if="accessError === 'login' || requiresAppSignIn" data-testid="app-sign-in-gate"
        class="min-h-dvh w-full bg-surface flex items-center justify-center px-6 py-12">
        <div class="w-full max-w-sm text-center">
            <div class="mx-auto mb-6 flex h-12 w-12 items-center justify-center rounded-xl bg-surface-subtle text-ink-muted">
                <Icon name="heroicons:lock-closed" class="h-5 w-5" aria-hidden="true" />
            </div>
            <h1 class="text-2xl font-semibold tracking-tight text-ink break-words">{{ signInAppTitle }}</h1>
            <p class="mt-3 text-sm text-ink-muted">{{ t('dashboardCollab.access.signInBody') }}</p>
            <UButton :to="signInUrl" :target="isFramed ? '_blank' : undefined" rel="noopener"
                color="black" size="lg" block class="mt-7" @click="signInOpened = true">
                {{ t('dashboardCollab.access.signIn') }}
            </UButton>
        </div>
    </main>
    <main v-else-if="companyTables" class="min-h-dvh bg-surface p-6 md:px-12">
        <section v-for="(table, tableIndex) in companyTables" :key="tableIndex" class="mb-6 overflow-x-auto">
            <table class="w-full border-collapse text-start text-sm">
                <thead><tr><th v-for="field in table.columns" :key="field" class="border-b p-2 text-start">{{ field }}</th></tr></thead>
                <tbody><tr v-for="(row, i) in table.rows" :key="i"><td v-for="field in table.columns" :key="field" class="border-b p-2">{{ row[field] }}</td></tr></tbody>
            </table>
            <p v-if="!table.rows.length" class="p-2 text-ink-muted">{{ t('queries.noRows') }}</p>
        </section>
    </main>
    <div v-else-if="accessError === 'denied'" class="min-h-dvh w-full flex items-center justify-center bg-surface">
        <div class="text-center max-w-sm mx-auto px-6" data-testid="dashboard-access-request">
            <Icon name="heroicons:shield-exclamation" class="w-8 h-8 mx-auto mb-4 text-ink-muted" />
            <h2 class="text-lg font-semibold text-ink mb-2">{{ t('dashboardCollab.accessRequest.noAccessTitle') }}</h2>
            <p class="text-sm text-ink-muted mb-6">
                {{ blockedState?.owner_name
                    ? t('dashboardCollab.accessRequest.ownerLine', { owner: blockedState.owner_name })
                    : t('dashboardCollab.accessRequest.ownerUnknown') }}
            </p>

            <!-- Already asked: pending. -->
            <div v-if="blockedState?.pending || accessRequestSent"
                class="rounded-lg bg-surface-subtle px-4 py-3 text-sm text-ink" data-testid="access-request-pending">
                <Icon name="heroicons:clock" class="w-4 h-4 inline-block me-1 -mt-0.5" />
                {{ accessRequestSent ? t('dashboardCollab.accessRequest.sent') : t('dashboardCollab.accessRequest.pending') }}
            </div>

            <!-- Requests turned off for the org: just name the owner to ask. -->
            <p v-else-if="blockedState && !blockedState.requests_enabled" class="text-sm text-ink-muted"
                data-testid="access-request-off">
                {{ blockedState.owner_name
                    ? t('dashboardCollab.accessRequest.askOwner', { owner: blockedState.owner_name })
                    : t('dashboardCollab.accessRequest.askOwnerGeneric') }}
            </p>

            <!-- No one left to approve. -->
            <p v-else-if="blockedState && !blockedState.has_approvers" class="text-sm text-ink-muted"
                data-testid="access-request-no-approvers">
                {{ t('dashboardCollab.accessRequest.noApprovers') }}
            </p>

            <!-- Previously declined, still within the cooldown. -->
            <p v-else-if="blockedState && blockedState.retry_at" class="text-sm text-ink-muted"
                data-testid="access-request-cooldown">
                {{ t('dashboardCollab.accessRequest.cooldown') }}
            </p>

            <!-- Can ask: the button, then an optional note. -->
            <div v-else-if="blockedState && blockedState.eligible">
                <div v-if="!accessRequestFormOpen">
                    <UButton color="black" block data-testid="access-request-open"
                        @click="accessRequestFormOpen = true">
                        {{ t('dashboardCollab.accessRequest.requestButton') }}
                    </UButton>
                </div>
                <div v-else class="text-start">
                    <UTextarea v-model="accessRequestNote" :rows="3"
                        :placeholder="t('dashboardCollab.accessRequest.notePlaceholder')"
                        :maxlength="1000" data-testid="access-request-note" class="mb-3" />
                    <div class="flex gap-2">
                        <UButton color="black" :loading="accessRequesting" data-testid="access-request-send"
                            @click="submitAccessRequest">
                            {{ t('dashboardCollab.accessRequest.send') }}
                        </UButton>
                        <UButton color="white" :disabled="accessRequesting"
                            @click="accessRequestFormOpen = false">
                            {{ t('dashboardCollab.accessRequest.cancel') }}
                        </UButton>
                    </div>
                </div>
            </div>

            <!-- Fallback (not eligible / state unknown). -->
            <UButton v-else :to="backPath" color="white" class="mt-2" data-testid="access-go-home">{{ backTo.origin === 'home' ? t('dashboardCollab.access.goHome') : backLabel }}</UButton>
        </div>
    </div>

    <div v-else-if="!identityResolved && !unavailable" class="min-h-dvh w-full bg-surface flex items-center justify-center"
        role="status" :aria-label="t('agentFlyout.loading')">
        <Icon name="heroicons:arrow-path" class="h-5 w-5 animate-spin text-ink-muted" />
    </div>

    <!-- Embedded in a conversation's Dashboard tab: the version it names is gone. -->
    <div v-else-if="unavailable" class="h-dvh w-screen flex items-center justify-center bg-gray-50 dark:bg-gray-900"
        data-testid="dashboard-embed-unavailable">
        <div class="text-center max-w-md mx-auto px-6">
            <Icon name="heroicons:eye-slash" class="w-10 h-10 mx-auto mb-3 text-ink-muted" />
            <p class="text-sm text-gray-500 dark:text-gray-400">{{ t('dashboardCollab.versions.viewingUnavailable') }}</p>
        </div>
    </div>

    <div v-else class="h-dvh w-screen relative bg-gray-50 dark:bg-gray-900 flex flex-col overflow-hidden">
        <!-- Back: a dedicated arrow at the opposite corner, so the most used
             navigation isn't buried in the ⋮. (Flips automatically in RTL.) -->
        <div v-if="showTopBar && reportLoaded" class="absolute top-3 start-3 z-dropdown">
            <!-- To the list the dashboard was opened from (utils/dashboardBack);
                 an app user's is the launcher: BOW's home is closed to them. -->
            <UTooltip :text="backLabel">
                <UButton :to="backPath" color="gray" variant="soft" icon="i-heroicons-arrow-left"
                    :ui="{ rounded: 'rounded-full' }"
                    :aria-label="backLabel" data-testid="app-back" />
            </UTooltip>
        </div>

        <!-- The action cluster: Export and Open-to-edit are surfaced as their
             own buttons instead of hiding in the ⋮; the rest stays in the
             overflow. Soft circular buttons so the cluster reads as controls and
             stays visible on light or colored dashboards (the old ghost ⋮ vanished). -->
        <div v-if="showTopBar && reportLoaded" class="absolute top-3 end-3 z-dropdown flex items-center gap-1.5">
            <!-- The published data's freshness and Refresh now, for whoever may
                 refresh it (refretry01). -->
            <PublishedRefreshStatus v-if="source === 'dashboard' && hasCap('publish') && dashboardMeta?.id"
                :dashboard-id="dashboardMeta.id" @refreshed="onPublishedRefreshed" />
            <UDropdown v-if="availableExports.length" :items="exportMenuItems" :popper="{ placement: 'bottom-end' }">
                <UTooltip :text="t('exports.label')">
                    <UButton color="gray" variant="soft" icon="i-heroicons-arrow-down-tray"
                        :ui="{ rounded: 'rounded-full' }"
                        :loading="isExporting" :aria-label="t('exports.label')" data-testid="app-export" />
                </UTooltip>
            </UDropdown>

            <UTooltip v-if="showEditButton" :text="t('dashboardCollab.page.editInMyConversation')">
                <UButton color="gray" variant="soft" icon="i-heroicons-arrow-top-right-on-square"
                    :ui="{ rounded: 'rounded-full' }"
                    :loading="isOpeningEditor" :disabled="isOpeningEditor"
                    :aria-label="t('dashboardCollab.page.editInMyConversation')" data-testid="app-edit"
                    @click="handleEdit" />
            </UTooltip>

            <UDropdown v-if="overflowMenuItems[0]?.length" :items="overflowMenuItems" :popper="{ placement: 'bottom-end' }">
                <UButton color="gray" variant="soft" icon="i-heroicons-ellipsis-vertical"
                    :ui="{ rounded: 'rounded-full' }"
                    :aria-label="t('artifactFrame.more')" data-testid="app-menu" />
            </UDropdown>
        </div>

        <div v-if="signInRequested" class="absolute bottom-4 inset-x-4 z-overlay rounded-lg border border-line bg-surface p-4 text-center">
            <a :href="signInUrl" target="_blank" rel="noopener" class="text-accent underline">{{ t('dashboardCollab.access.signIn') }}</a>
        </div>
        <!-- The draft page: which version is previewed, and what to do with it -->
        <DraftVersionBar
            v-if="source === 'draft' && showTopBar && showVersionDetails && reportLoaded && dashboardMeta"
            :meta="dashboardMeta"
            :capabilities="capabilities"
            :changes-open="changesOpen"
            :is-running="isRunning"
            :showing-author-data="showingAuthorData"
            :withheld-count="withheldCharts.length"
            :refresh-key="versionListKey"
            @toggle-changes="toggleChanges"
            @open-history="historyOpen = true"
            @run-as-me="handleRun"
            @published="emit('reload')"
            @review="openChanges"
        />

        <!-- "Made with BOW" badge. Not inside a host application: there it
             would float over the customer's own product and its controls. -->
        <a v-if="report.general?.bow_credit !== false && !(embedded && source === 'draft') && !inHostApplication"
           href="https://bow.ai"
           target="_blank"
           :style="{ bottom: `${20 + cornerLift}px` }"
           class="fixed z-[1000] end-5 block bg-black text-gray-200 font-light px-2 py-1 rounded-md text-xs hover:bg-gray-800 transition-colors">
            <!-- The product name stays in English in every locale; <bdi>
                 keeps it LTR inside the Hebrew/Arabic sentence. -->
            <i18n-t keypath="sharedReport.madeWith" tag="span">
                <template #brand><bdi class="font-bold text-white">BOW</bdi></template>
            </i18n-t>
        </a>

        <!-- Main Content Area -->
        <div class="flex-1 min-h-0 relative">
            <!-- The draft page showing "latest" while a newer version was saved
                 elsewhere (the agent, another tab): veiled, with a Refresh. -->
            <NewerVersionOverlay
                v-if="showNewerOverlay && newerVersion"
                :version="newerVersion.number"
                :current="dashboardMeta?.version_number"
                @refresh="emit('reload')"
                @dismiss="newerDismissed = newerVersion.id"
            />
            <!-- The reader's charts updating one by one: a line on the top edge while they run,
                 and the count, Stop and Run the rest below it -->
            <DashboardRunBar v-if="runJobs && activeTab === 'report' && !showViewerGate" :jobs="runJobs" />
            <div v-if="runJobs && activeTab === 'report' && !showViewerGate"
                 class="absolute top-2 inset-x-0 z-30 flex justify-center pointer-events-none">
                <div class="pointer-events-auto"><DashboardRunProgress :jobs="runJobs" :updated-at="viewerLastRunAt" /></div>
            </div>
            <!-- Report Tab: Artifact/Dashboard Content -->
            <template v-if="activeTab === 'report'">
                <!-- Snapshot withheld: this dashboard's data is per-user, so the
                     page auto-runs the queries for the viewer (gate shows
                     'loading'); the other gate states are the fallback when
                     auto-run can't succeed (anonymous, missing connection,
                     run failure). -->
                <div v-if="showViewerGate" class="absolute inset-0 z-20 flex items-center justify-center bg-white/85 dark:bg-gray-900/85">
                    <ViewerRunGate :state="gateState" :report-id="id" :return-path="api.pagePath"
                        :is-running="isRunning" :source-errors="dataSourceErrors"
                        :error-message="gateErrorMessage" :source-type="gateSourceType" @run="handleRun" />
                </div>
                <!-- Some charts withheld from this viewer: the rest render; say
                     which are missing and why. Same strings as the in-app
                     viewer (ArtifactFrame). -->
                <div v-else-if="partiallyWithheld"
                     class="absolute top-2 left-1/2 -translate-x-1/2 z-20 max-w-[90%] flex items-start gap-1.5 px-3 py-1.5 rounded-lg bg-amber-50 dark:bg-amber-900/40 border border-amber-200 dark:border-amber-700 text-amber-800 dark:text-amber-200 shadow text-2xs">
                    <Icon name="heroicons:lock-closed" class="w-3.5 h-3.5 shrink-0 mt-0.5" />
                    <div>
                        <div v-if="withheldCharts.some(c => c.noAccess)">
                            {{ $t('artifactFrame.partialNoAccess', { charts: withheldCharts.filter(c => c.noAccess).map(c => c.title).join(', ') }) }}
                        </div>
                        <div v-if="withheldCharts.some(c => !c.noAccess)">
                            {{ $t('artifactFrame.partialFailed', { charts: withheldCharts.filter(c => !c.noAccess).map(c => c.title).join(', ') }) }}
                        </div>
                    </div>
                </div>

                <!-- Slides with Preview Images - Use SlideViewer -->
                <SlideViewer
                    v-if="hasSlidesWithPreviews && artifact"
                    :artifact-id="artifact.id"
                    :previews-base="api.previewsBase || undefined"
                    class="absolute inset-0"
                />

                <!-- Slides without previews: python-pptx source is not
                     browser-renderable — show a fallback, never the iframe -->
                <div v-else-if="slidesPreviewsMissing && artifact" class="absolute inset-0 flex items-center justify-center text-ink-muted">
                    <div class="text-center">
                        <Icon name="heroicons:presentation-chart-bar" class="w-12 h-12 mx-auto mb-3 opacity-50" />
                        <p>Slide previews are not available for this presentation</p>
                    </div>
                </div>

                <!-- Shared Document - read-only DocViewer -->
                <DocViewer
                    v-else-if="isDocMode && artifact"
                    :markdown="artifact.content?.markdown || ''"
                    :visualizations="visualizationsData"
                    class="absolute inset-0"
                />

                <!-- Artifact Content - Full screen (modern reports with artifacts) -->
                <iframe
                    v-else-if="hasArtifacts && iframeSrcdoc && !hasSlidesWithPreviews && !isDocMode"
                    ref="artifactIframeRef"
                    :srcdoc="iframeSrcdoc"
                    @load="onArtifactIframeLoad"
                    :sandbox="sandboxAttr"
                    class="absolute inset-0 w-full h-full border-0 bg-surface"
                />

                <!-- Loading state -->
                <div v-else-if="!reportLoaded" class="absolute inset-0 flex items-center justify-center text-ink-muted">
                    <div class="text-center">
                        <Icon name="heroicons:document-chart-bar" class="w-12 h-12 mx-auto mb-3 opacity-50" />
                        <p>{{ t('agentFlyout.loading') }}</p>
                    </div>
                </div>

                <div v-else-if="artifactLoadFailed" role="alert" class="absolute inset-0 flex items-center justify-center text-ink-muted">
                    <p>{{ $t('reports.artifactLoadFailed') }}</p>
                </div>

                <!-- Empty state (no artifacts) -->
                <div v-else class="absolute inset-0 flex items-center justify-center text-ink-muted">
                    <div class="text-center">
                        <Icon name="heroicons:document-chart-bar" class="w-12 h-12 mx-auto mb-3 opacity-50" />
                        <p>{{ $t('sharedReport.noDashboard') }}</p>
                    </div>
                </div>
            </template>

            <!-- Data Tab: Visualizations List -->
            <div v-else-if="activeTab === 'data'" class="absolute inset-0 overflow-y-auto bg-gray-50 dark:bg-gray-900 p-4">
                <!-- Snapshot withheld: the data tables would be empty — show the
                     same viewer gate as the Report tab. -->
                <div v-if="showViewerGate" class="flex items-center justify-center h-full">
                    <ViewerRunGate :state="gateState" :report-id="id" :return-path="api.pagePath"
                        :is-running="isRunning" :source-errors="dataSourceErrors"
                        :error-message="gateErrorMessage" :source-type="gateSourceType" @run="handleRun" />
                </div>
                <div v-else-if="visualizationsData.length === 0" class="flex items-center justify-center h-full text-ink-muted">
                    <p>No visualizations available</p>
                </div>
                <div v-else class="max-w-4xl mx-auto space-y-2">
                    <ToolWidgetPreview
                        v-for="viz in toolExecutions"
                        :key="viz.id"
                        :tool-execution="viz"
                        :readonly="true"
                        :initial-collapsed="true"
                    />
                </div>
            </div>

            <!-- Charts still running with this editor's credentials (a joined
                 copy): they fill in as they land -->
            <div v-if="activeTab === 'report' && pendingQueries.length"
                 data-testid="chart-pending"
                 :title="pendingQueries.map(q => q.title).filter(Boolean).join(', ')"
                 class="absolute bottom-4 left-1/2 -translate-x-1/2 z-20 flex items-center gap-1.5 px-3 py-1.5 rounded-full bg-sky-50 dark:bg-sky-900/50 border border-sky-200 dark:border-sky-700 text-sky-800 dark:text-sky-200 shadow text-2xs whitespace-nowrap">
                <Icon name="heroicons:arrow-path" class="w-3.5 h-3.5 animate-spin shrink-0" />
                {{ $t('dashboardCollab.page.runningAsYou') }}
                <span class="tabular-nums text-sky-600 dark:text-sky-300">({{ pendingQueries.length }})</span>
            </div>

            <DashboardChangesPanel
                v-if="changesOpen"
                :changes="changes"
                :loading="changesLoading"
                :error="changesError"
                :located="locatedKeys"
                :active-key="activeChangeKey"
                @close="changesOpen = false"
                @highlight="activeChangeKey = $event"
            />
        </div>

        <!-- Floating chat (owner setting; the bubble itself resolves per-viewer
             availability — sign-in prompt for anonymous, member check inside) -->
        <ArtifactChatBubble
            v-if="reportLoaded && report?.artifact_chat_enabled && (api.chatBase || chatPreview) && !embedded && !ownConversations"
            :report-id="id"
            :base="api.chatBase ?? ''"
            :preview="chatPreview"
            :raised="report.general?.bow_credit !== false && !inHostApplication"
            :lift="cornerLift"
            :host-context="props.hostContext ?? null"
        />

        <ArtifactResourceExplorer
            v-if="analyticsOpen && dashboardMeta?.id"
            :artifact-id="dashboardMeta.id"
            view="analytics"
            @close="analyticsOpen = false"
        />
        <RunJobHistoryModal v-if="runJobs" v-model="runHistoryOpen" :base="`/d/${encodeURIComponent(id)}`" />
        <DashboardHistoryModal
            v-if="source === 'draft' && dashboardMeta?.id"
            v-model="historyOpen"
            :dashboard-id="dashboardMeta.id"
            :capabilities="capabilities"
            :mode="artifact?.mode"
            @rolled-back="emit('reload')"
            @transferred="emit('reload')"
        />
        <!-- This page has no layout: Publish and Edit report through toasts -->
        <UNotifications v-if="source !== 'report'" />
        <!-- A tool of the viewer's chat with this app asks before it runs: the
             decision is taken here, never inside the app's frame. -->
        <ArtifactApprovalPrompt :pending="runtimeBroker.approvals.value" :answer-approval="runtimeBroker.answerApproval" />
    </div>
</template>

<script setup lang="ts">
import { shallowRef, toRaw } from 'vue';
import type { ExportFormat } from '~/composables/useArtifactExports'
import { handleTableLayoutMessage, loadTableLayouts } from '~/utils/artifactTableLayout';
import ToolWidgetPreview from '~/components/tools/ToolWidgetPreview.vue';
import SlideViewer from '~/components/dashboard/SlideViewer.vue';
import ArtifactApprovalPrompt from '~/components/dashboard/ArtifactApprovalPrompt.vue';
import DocViewer from '~/components/dashboard/DocViewer.vue';
import ViewerRunGate from '~/components/dashboard/ViewerRunGate.vue';
import DashboardRunProgress from '~/components/dashboard/DashboardRunProgress.vue';
import DashboardRunBar from '~/components/dashboard/DashboardRunBar.vue';
import PublishedRefreshStatus from '~/components/dashboard/PublishedRefreshStatus.vue';
import RunJobHistoryModal from '~/components/dashboard/RunJobHistoryModal.vue';
import { vizRunStatuses } from '~/utils/vizRunStatus';
import type { RunJob, RunTrigger } from '~/composables/useDashboardRunJobs';
import ArtifactChatBubble from '~/components/report/ArtifactChatBubble.vue';
import { artifactRowCounts } from '~/utils/artifactRowCounts';
import { artifactFramePayload, postWithJsonFallback } from '~/utils/artifactFramePayload';
import { artifactSandbox } from '~/utils/artifactSandbox';
import { BACK_PARAM, backHref, backTarget, keepBack } from '~/utils/dashboardBack';
import { buildArtifactIframeHtml, isHtmlSlidesCode, inlineableArtifactLibs, artifactPageLibs } from '~/utils/artifactIframe';
import { artifactLibSources, ensureArtifactLibs, whenArtifactLibsSettled } from '~/utils/artifactLibs';
import { exportsHidden } from '~/utils/dashboardExportsHidden';
import { embedLoadFailure, embedSessionEnded, type EmbedLoadFailure } from '~/utils/embedSession';
import { sharedDashboardApi, type SharedDashboardSource } from '~/utils/sharedDashboardApi';
import { awaitsViewerInput, isOwnSuccess, seedParamValues } from '~/utils/viewerInput';
import ArtifactResourceExplorer from '~/components/ArtifactResourceExplorer.vue';
import DashboardHistoryModal from '~/components/dashboard/DashboardHistoryModal.vue';
import DraftVersionBar from '~/components/dashboard/collab/DraftVersionBar.vue';
import NewerVersionOverlay from '~/components/dashboard/NewerVersionOverlay.vue';
import { newerDraftVersion, type NewerOffer } from '~/utils/newerDashboardVersion';
import DashboardChangesPanel from '~/components/dashboard/collab/DashboardChangesPanel.vue';
import {
    chartOverlayScriptTag, vizIdsForKey, COLLAB_MARKS_MESSAGE, COLLAB_LOCATED_MESSAGE, type ChartMark,
} from '~/components/dashboard/collab/chartOverlay';

// The shared dashboard page: a conversation's /r/{id}, a published
// dashboard's /d/{id}, or its draft for its editors (/d/{id}/draft) -- the
// same page over each one's endpoints (utils/sharedDashboardApi).
// hostContext: set inside a host application (/d/{ref}?host=, EmbeddedArtifactGate).
const props = defineProps<{ source: SharedDashboardSource; id: string; hostContext?: Record<string, any> | null }>();
const embedCredential = useEmbedCredential();
// Inside a host application: the host's chrome surrounds the artifact, so no
// bars of our own; the signed-in user is the host's.
const inHostApplication = computed(() => !!embedCredential.value);
// The Authorization this page sends now: a refusal of an older one (a request
// sent before a renewal) does not end the current session.
const apiAuthorization = useApiAuthorization();

// `reload`: the page (keyed) mounts this view afresh -- after a publish, a
// roll back or a transfer changed what it shows or what the reader may do.
// `unavailable`: inside a host application the artifact could not be opened;
// the embed gate says why (it never navigates away from the host's frame).
// `opened`: inside a host application, it could (the gate tells the host).
const emit = defineEmits<{ (e: 'reload'): void; (e: 'unavailable', failure: EmbedLoadFailure): void; (e: 'opened'): void }>();
const api = sharedDashboardApi(props.source, props.id);
const route = useRoute();
const { data: currentUser } = useAuth();
const { t } = useI18n();
const toast = useToast();
const { getErrorMessage } = useErrorMessage();
const { relativeTime } = useRelativeTime();

// The draft page previews any version (?version=N) or named draft
// (?draft=slug, collab01). Every draft read takes the same two params, so
// they are threaded into each draft URL here, once (the page is keyed on its
// full path: another version is another mount).
const draftQuery = (() => {
    if (props.source !== 'draft') return '';
    const qs = new URLSearchParams();
    const version = route.query.version;
    if (typeof version === 'string' && /^\d{1,9}$/.test(version)) qs.set('version', version);
    const draft = route.query.draft;
    if (typeof draft === 'string' && draft) qs.set('draft', draft.slice(0, 120));
    return qs.toString();
})();
function withDraftQuery(url: string, query = draftQuery) {
    return query ? `${url}${url.includes('?') ? '&' : '?'}${query}` : url;
}
if (draftQuery) {
    const { queries, queriesWithSteps, step, embedToken, paramRun } = api;
    api.meta = withDraftQuery(api.meta);
    if (api.content) api.content = withDraftQuery(api.content);
    api.queries = (artifactId?: string) => withDraftQuery(queries(artifactId));
    api.queriesWithSteps = (artifactId?: string) => withDraftQuery(queriesWithSteps(artifactId));
    api.step = (queryId: string) => withDraftQuery(step(queryId));
    api.embedToken = (fileId: string) => withDraftQuery(embedToken(fileId));
    api.paramRun = (queryId: string) => withDraftQuery(paramRun(queryId));
}

// What the reader may do here (collab01): the page meta's capabilities, not
// ownership. A conversation's /r page has none of these buttons.
const capabilities = computed<string[]>(() =>
    (props.source === 'report' ? [] : (dashboardMeta.value?.capabilities || [])) as string[]);
function hasCap(cap: string) {
    return capabilities.value.includes(cap);
}
const analyticsOpen = ref(false);
const historyOpen = ref(false);

const report = ref<any>({
    title: '',
    id: '',
    user: { name: '' },
    general: {}
});

const artifact = ref<any>(null);
// Viewer identity for ARTIFACT_DATA.current_user. Stays null for anonymous
// viewers (401) or any fetch failure — the artifact renders anonymously.
const viewerContext = ref<any>(null);
async function fetchViewerContext() {
    if (embedCredential.value) {
        viewerContext.value = embedCredential.value.viewer;
        return;
    }
    try {
        const { data } = await useMyFetch('/api/users/me/viewer_context');
        viewerContext.value = data.value || null;
    } catch {
        viewerContext.value = null;
    }
}
// The dashboard's data: every chart with its rows. Shallow on purpose: Vue
// tracks the list, not the values inside it, so a large dashboard is not
// wrapped row by row. The rule that comes with it: the list is replaced, never
// edited in place (a chart or row changed inside it refreshes nothing on the
// page). Every write goes through replaceVisualizationsData.
const visualizationsData = shallowRef<any[]>([]);
function replaceVisualizationsData(next: any[]) {
    visualizationsData.value = next;
}
const filesData = ref<any[]>([]);
const hasArtifacts = ref(false);
const artifactLoadFailed = ref(false);
const reportLoaded = ref(false);
const dataReady = ref(false);

// Check if current user is the report owner. A dashboard says so itself
// (its owner, while still in its organization); its draft says whether the
// reader edits it (the organization's admin only reads it).
const dashboardOwner = ref(false);
// Whose rows the page shows: the owner sees the shared ones; anyone else
// (an editor who is not the owner, the organization's admin) runs it for
// their own. On a dashboard the same as isOwner; on a draft its own flag.
const draftDataOwner = ref(false);
// A published dashboard's: whether its stored rows are the reader's own run
// (the server's data_is_mine -- the release's publisher or last refresher).
const publishedDataOwner = ref(false);
const isOwner = computed(() => {
    if (props.source === 'draft' || props.source === 'dashboard') return dashboardOwner.value;
    const userId = (currentUser.value as any)?.user?.id || (currentUser.value as any)?.id;
    return userId && report.value?.user?.id === userId;
});
// The conversation the Edit button opens: the report itself, or the draft's
// editing conversation. A published dashboard asks the server (handleEdit).
const draftReportId = ref<string | null>(null);
const editPath = computed(() => {
    if (props.source === 'report') return `/reports/${props.id}`;
    // The editor opens on this dashboard, not on the conversation's newest.
    if (props.source === 'draft' && draftReportId.value) {
        const dashboard = dashboardMeta.value?.id;
        return `/reports/${draftReportId.value}${dashboard ? `?dashboard=${encodeURIComponent(dashboard)}` : ''}`;
    }
    return null;
});
const isOpeningEditor = ref(false);
// "Edit in my conversation" (collab01): the reader's own conversation on this
// dashboard -- theirs if they have one, else a new copy of the draft (the
// named draft on screen, when one is). A copy of someone else's work re-runs
// with the reader's credentials; the conversation shows that itself.
async function handleEdit() {
    if (isOpeningEditor.value) return;
    isOpeningEditor.value = true;
    try {
        const dashboardId = dashboardMeta.value?.id || report.value.id;
        const named = props.source === 'draft' ? dashboardMeta.value?.draft : null;
        const { data, error } = await useMyFetch(`/api/artifacts/${encodeURIComponent(dashboardId)}/edit`, {
            method: 'POST',
            ...(named?.id && named?.slug ? { body: { draft: named.slug } } : {}),
        });
        if (error.value) {
            const message = getErrorMessage(error.value);
            runError.value = message;
            toast.add({ title: t('dashboardCollab.page.editFailed'), description: message, color: 'red' });
            return;
        }
        const reportId = (data.value as any)?.report_id;
        if (reportId) {
            navigateTo(`/reports/${reportId}?dashboard=${encodeURIComponent(dashboardId)}`);
        }
    } catch (e) {
        console.error('Failed to open the editor:', e);
    } finally {
        isOpeningEditor.value = false;
    }
}

// The badge and chat bubble share the bottom-end corner with Intercom's
// launcher when a client-side navigation carried it over from the app (e.g.
// the post-sign-in redirect). Stack them above it, not under it: the chat
// panel opens upward from the bubble, so a launcher on top would cover it.
const intercomClearance = useIntercomLauncherClearance();
const cornerLift = computed(() => (intercomClearance.value ? intercomClearance.value - 8 : 0));

// ?embed=1: a version shown read-only inside a conversation's Dashboard tab
// (ArtifactFrame "viewing"), with no bars or chat of its own -- the live one
// on the published page, any other on the draft (utils/dashboardViewing). It
// never moves elsewhere: the tab's bar names the version it shows, so a
// version that is gone says so in place (`unavailable`). The published page
// keeps its badge, as its readers see it.
// An app that holds its own conversations (bow.conversations, or the
// useConversation building block) is the chat: the bubble would be a second one.
const ownConversations = computed(() => /\bbow\.conversations\b|\buseConversation\s*\(/.test(artifact.value?.content?.code || ''));
// On the draft the chat has no backend (no release to chat about): the bubble
// renders in a preview-only state so an editor can see how "Allow chat" will
// look before publishing. The live bubble is the published /d and shared /r.
const chatPreview = computed(() => props.source === 'draft');
const embedded = (props.source === 'draft' || props.source === 'dashboard') && route.query.embed === '1';
const unavailable = ref(false);
// Top bar state
// Where "back" leads: the list the dashboard was opened from (`?back=`,
// utils/dashboardBack), else home -- and always the app launcher for an app
// user (a member without access_workspace, whom every workspace page turns away).
const workspaceAccess = useWorkspaceAccess();
const isAppUser = computed(() => workspaceAccess.value === false);
const backTo = computed(() => backTarget(route.query[BACK_PARAM], isAppUser.value));
// The page the router came from (history.state.back), read once in the
// browser: when it is that list, back restores its filters and search.
const previousPath = ref<string | null>(null);
onMounted(() => { previousPath.value = (window.history.state as any)?.back ?? null; });
const backPath = computed(() => backHref(backTo.value, previousPath.value));
const backLabel = computed(() => ({
    apps: t('apps.backToLauncher'),
    dashboards: t('dashboardCollab.access.backToDashboards'),
    home: t('dashboardCollab.access.backToHome'),
})[backTo.value.origin]);
const showTopBar = ref(!embedded && !inHostApplication.value && (typeof window === 'undefined' || window.self === window.top));
const showVersionDetails = ref(false);
const identityResolved = ref(false);
const requiresAppSignIn = computed(() => identityResolved.value && ownConversations.value && !viewerContext.value && !inHostApplication.value);
const signInAppTitle = computed(() => artifact.value?.title && artifact.value.title !== 'Untitled Artifact'
    ? artifact.value.title : report.value?.title || t('dashboardCollab.access.signInTitle'));
const isFramed = typeof window !== 'undefined' && window.self !== window.top;
const signInOpened = ref(false);
// A sign-in opened from an ERP runs in a separate tab. Reload once on
// return so the auth provider reads the new cookie (its token ref is stale).
// Cancelled sign-in simply returns to this gate; there is no redirect loop.
function resumeAfterSignIn() {
    if (!signInOpened.value || !isFramed) return;
    signInOpened.value = false;
    window.location.reload();
}
onMounted(() => window.addEventListener('focus', resumeAfterSignIn));
onUnmounted(() => window.removeEventListener('focus', resumeAfterSignIn));
const signInRequested = ref(false);
const signInUrl = computed(() => '/users/sign-in?app_sso=1&redirect=' + encodeURIComponent(api.pagePath));
const requestSignIn = () => { signInRequested.value = true; };
onMounted(() => window.addEventListener('bow-sign-in-required', requestSignIn));
onUnmounted(() => window.removeEventListener('bow-sign-in-required', requestSignIn));
// Export is surfaced as its own top-bar button; it opens the available formats.
const isExporting = computed(() => isExportingPdf.value || isExportingHtml.value || isExportingPptx.value);
const exportMenuItems = computed(() => [
    availableExports.value.map(option => ({
        label: option.label,
        disabled: isExporting.value,
        click: () => handleExport(option.format),
    })),
]);
// The in-conversation Edit is surfaced too, for viewers who can edit a non-report.
const showEditButton = computed(() => props.source !== 'report' && hasCap('edit'));

// The ⋮ overflow holds everything that is NOT surfaced as its own button: the
// Data/Report toggle, Run, Fork, Analytics, the report-owner edit link and
// History. (Back to app, Exports and the in-conversation Edit are now buttons.)
const overflowMenuItems = computed(() => {
    const items: any[] = [];
    if (showDataTab.value && visualizationsData.value.length) items.push({
        label: activeTab.value === 'data' ? t('sharedReport.tabReport') : t('sharedReport.tabData', { count: visualizationsData.value.length }),
        click: () => { activeTab.value = activeTab.value === 'data' ? 'report' : 'data'; },
    });
    if (canRun.value && props.source !== 'draft') items.push({
        label: t('queries.run'), disabled: isRunning.value || runJobsActive.value, click: () => handleRun('refresh'),
    });
    if (runJobs && currentUser.value) items.push({
        label: t('chartRuns.history.open'), click: () => { runHistoryOpen.value = true; },
    });
    if (forkEligibility.value?.can_fork) items.push({
        label: t('sharedReport.fork'), disabled: isForking.value, click: handleFork,
    });
    if (hasCap('analytics')) items.push({
        label: t('artifactResources.analytics'), click: () => { analyticsOpen.value = true; },
    });
    if (props.source === 'report' && isOwner.value && editPath.value) items.push({
        label: t('common.edit'), to: editPath.value,
    });
    if (props.source === 'draft') items.push({
        label: t('dashboardCollab.page.history'), click: () => { showVersionDetails.value = !showVersionDetails.value; },
    });
    return [items];
});
// The host page moved to another record: the artifact gets the new context.
watch(() => props.hostContext, () => { if (artifactIframeLoaded.value) pushArtifactData(); }, { deep: true });
// A silent renewal for the same viewer keeps this view (the gate remounts it
// only for someone else), but may bring another role or other groups: the
// artifact gets the new current_user, its data untouched. Display only; the
// server enforces access.
watch(() => JSON.stringify(embedCredential.value?.viewer ?? null), () => {
    if (!embedCredential.value) return;
    viewerContext.value = embedCredential.value.viewer;
    deliverArtifactData();
});
const activeTab = ref<'report' | 'data'>('report');
// The owner's "Include Data Tab" share setting. The report loads after mount,
// so this is true until proven otherwise — anything but an explicit false
// keeps today's behavior (tab shown), including on older reports.
const showDataTab = computed(() => report.value?.include_data_tab !== false);
// The report arrives asynchronously: if the viewer already opened the Data tab
// before it resolved, fall back to the report view rather than leaving them on
// a panel whose tab just disappeared.
watch(showDataTab, (visible) => {
    if (!visible && activeTab.value === 'data') activeTab.value = 'report';
});
const lastRefreshedAt = ref<Date | null>(null);
const isRefreshingOnView = ref(false);

// Viewer run state ("Run" button — signed-in non-owner viewers only)
const isRunning = ref(false);
// A published dashboard runs each chart as its own job (useDashboardRunJobs):
// charts appear as they finish, the rest show that they are updating, and a
// closed tab, a dropped connection or a restarted server loses nothing. The
// old /r share link and the draft keep the one-request run.
const runJobs = props.source === 'dashboard'
    ? useDashboardRunJobs(() => `/d/${encodeURIComponent(props.id)}`, { onChartsEnded })
    : null;
const runJobsActive = computed(() => !!runJobs?.running.value);
const runHistoryOpen = ref(false);
async function onChartsEnded(ended: RunJob[]) {
    const requested = new Set(runJobs?.batch.value);
    const fingerprints = Object.fromEntries(ended.filter(job => requested.has(job.id) && job.query_id
        && job.result_status === 'success' && job.params_fingerprint)
        .map(job => [String(job.query_id), job.params_fingerprint!]));
    await loadVisualizationData(artifact.value?.id, fingerprints);
    deliverArtifactData();
    if (!runJobs?.running.value) lastRefreshedAt.value = viewerLastRunAt.value || new Date();
}
// Queries whose rows on screen are the reader's older result, kept after a
// refresh until their own run ends (viewer_result.stale).
const staleQueryIds = ref<Set<string>>(new Set());
const filterUpdatingQueryIds = ref<Set<string>>(new Set());
const filterFailedQueryIds = ref<Set<string>>(new Set());
// What each chart is doing, sent into the frame (ARTIFACT_VIZ_STATUS): the
// cards draw a spinner, an error or "earlier data" over themselves.
const vizStatuses = computed(() => runJobs ? vizRunStatuses({
    visualizations: visualizationsData.value,
    jobForQuery: runJobs.jobForQuery,
    staleQueryIds: staleQueryIds.value,
    updatingQueryIds: filterUpdatingQueryIds.value,
    failedQueryIds: filterFailedQueryIds.value,
    currentJobIds: new Set(runJobs.batch.value),
    t,
}) : {});
function pushVizStatuses() {
    if (!runJobs || !artifactIframeLoaded.value) return;
    postToArtifactIframe({ type: 'ARTIFACT_VIZ_STATUS', payload: { statuses: vizStatuses.value } });
}
watch(vizStatuses, pushVizStatuses);
const showingAuthorData = ref(false);
const runError = ref<string | null>(null);
watch(runError, error => { if (error) toast.add({ title: error, color: 'red' }); });
// Newest per-viewer result timestamp seen while loading step data
const viewerLastRunAt = ref<Date | null>(null);
// True when the backend hid the owner's snapshot from this viewer
// (viewer-identity sharing on user-scoped data sources, or RLS)
const snapshotWithheld = ref(false);
// Per-chart view of the same policy (mirrors ArtifactFrame): a viewer refused
// ONE dataset keeps every chart they can read; only these are called out.
const withheldCharts = ref<Array<{ title: string; noAccess: boolean }>>([]);
const allWithheld = ref(false);
// Some own run was refused by the provider (server-classified 'no_access').
const viewerRunNoAccess = ref(false);
// Some own run stopped because the viewer must sign in to a connection
// first (server-classified 'credentials_required') -- they HAVE access.
const viewerRunNeedsConnect = ref(false);
// Some chart holds a successful run of the viewer's own.
const viewerHasOwnSuccess = ref(false);
// True when any step already carries a per-viewer result row for this user —
// auto-run only fires for a first-time viewer (no row at all); a failed
// earlier run becomes an explicit fallback state instead of a retry loop.
const hasOwnResult = ref(false);
// status_reason of the viewer's failed result row, if their last run errored
const viewerRunFailedReason = ref<string | null>(null);
// Data sources whose viewer client couldn't be built on the last run
// (e.g. a user_required source the viewer hasn't connected yet)
const dataSourceErrors = ref<Array<{ data_source: string; data_source_id?: string; code?: string; error: string }>>([]);
// What the gate's error state shows: the data source that could not be
// built names the cause; else the viewer's failed run reason.
const gateErrorMessage = computed(() =>
    dataSourceErrors.value[0]?.error || viewerRunFailedReason.value || null);

// Brand icon type for the gate's sign-in state: the report's identity-scoped
// connection (user_required) if any, else its first connection.
const gateSourceType = computed<string | null>(() => {
    const sources = (report.value?.data_sources || []) as any[];
    const conns = sources.flatMap((ds) => ds.connections || []);
    const userScoped = conns.find((c) => c.auth_policy && c.auth_policy !== 'system_only');
    return (userScoped || conns[0])?.type || null;
});
// Auto-run fires at most once per page load
const autoRunTried = ref(false);

const canRun = computed(() => {
    const userId = (currentUser.value as any)?.user?.id || (currentUser.value as any)?.id;
    // Whose rows are on screen, not who owns the dashboard: another editor
    // may have published over a personal connection, and the owner then
    // runs it for themselves like any reader. Ownership stays for managing.
    const dataOwner = props.source === 'draft' ? draftDataOwner.value
        : props.source === 'dashboard' ? publishedDataOwner.value : isOwner.value;
    return !!api.run && !!userId && !dataOwner && hasArtifacts.value && reportLoaded.value;
});

// Which gate the withheld overlay shows. Auto-run makes 'loading' the state a
// signed-in viewer normally sees; the rest are fallbacks for when a run can't
// succeed on its own. Data-source errors carry a machine-readable code so the
// gate offers the right action: connect their credential ('connect'), ask an
// admin ('no_access'), or retry ('error').
// The gate covers the dashboard only when there is nothing of it to show:
// no run of the viewer's own yet (auto-run shows "loading"), a run in
// flight, or EVERY query withheld. Otherwise the charts the viewer can read
// render and a banner names the rest — the same rule as ArtifactFrame and
// as forking (keep what ran).
const showViewerGate = computed(() =>
    snapshotWithheld.value && !runJobsActive.value
    && (allWithheld.value || isRunning.value || !hasOwnResult.value));
const partiallyWithheld = computed(() =>
    !showViewerGate.value && withheldCharts.value.length > 0);

const gateState = computed<'loading' | 'signin' | 'connect' | 'no_access' | 'error' | 'ready'>(() => {
    if (isRunning.value) return 'loading';
    if (!canRun.value) {
        // Signed in but not a re-runner (e.g. the data's owner whose rows
        // failed to load): an error, never "Sign in".
        const userId = (currentUser.value as any)?.user?.id || (currentUser.value as any)?.id;
        return userId ? 'error' : 'signin';
    }
    const errs = dataSourceErrors.value;
    if (errs.some((e) => e.code === 'credentials_required') || viewerRunNeedsConnect.value) return 'connect';
    // Refused for the whole source (no client) or for one dataset at query
    // time — both are "no access", never the provider's HTTP status.
    if (errs.some((e) => e.code === 'no_access') || viewerRunNoAccess.value) return 'no_access';
    if (errs.length > 0 || viewerRunFailedReason.value) return 'error';
    return 'ready';
});

async function handleRun(trigger: RunTrigger | Event = 'refresh') {
    if (runJobs) {
        // Queued at once; the charts update one by one (no page-wide gate).
        if (isRunning.value) return;
        isRunning.value = true;
        runError.value = null;
        try {
            // The server captures the inputs saved for each query. The shared
            // controls may seed their values from a different query.
            const out = await runJobs.start(typeof trigger === 'string' ? trigger : 'refresh');
            if ((out as any)?.error && !runJobs.retryAfter.value) {
                runError.value = runJobs.lastError.value;
                if (!viewerRunFailedReason.value) viewerRunFailedReason.value = runError.value;
            }
        } finally {
            isRunning.value = false;
        }
        return;
    }
    if (isRunning.value) return;
    isRunning.value = true;
    runError.value = null;
    try {
        if (!api.run) return;
        const sent = apiAuthorization.value;
        const { data, error: fetchError } = await useMyFetch(api.run(artifact.value?.id), { method: 'POST' });
        if (fetchError.value && embedSessionEndedOn(fetchError.value, sent)) return;
        if (fetchError.value) throw fetchError.value;
        const run = (data.value || {}) as any;
        dataSourceErrors.value = run.data_source_errors || [];
        await loadVisualizationData(artifact.value?.id);
        deliverArtifactData();
        lastRefreshedAt.value = new Date();
        if ((run.steps_failed ?? 0) > 0 || (run.data_source_errors || []).length > 0) {
            const dsError = (run.data_source_errors || [])[0]?.error;
            runError.value = dsError || `${run.steps_failed} of ${run.steps_total} queries failed`;
        }
    } catch (e: any) {
        runError.value = e?.data?.detail || e?.message || 'Run failed';
        // Surface the failure in the gate too (the run never produced results).
        if (!viewerRunFailedReason.value) viewerRunFailedReason.value = runError.value;
    } finally {
        isRunning.value = false;
    }
}

// Export PDF state. Docs have no server-side renderer (the backend refuses
// them) and a withheld snapshot means there is no shared data to render, so
// the button only shows for page/slides artifacts with a visible snapshot.
const isExportingPdf = ref(false);
const exportPdfError = ref<string | null>(null);
// The export button shows whenever the server would hand this reader a file
// (utils/dashboardExportsHidden.ts): on /d that file holds what they see.
const exportsWithheld = computed(() => exportsHidden({
    source: props.source,
    mode: artifact.value?.mode || 'page',
    snapshotWithheld: snapshotWithheld.value,
    exportsOwnRows: !!dashboardMeta.value?.exports_own_rows,
    hasOwnSuccess: viewerHasOwnSuccess.value,
}));
const { availableExports } = useArtifactExports(artifact, {
    snapshotWithheld: exportsWithheld,
    enabled: computed(() => !!api.exportUrl && reportLoaded.value && hasArtifacts.value),
});

function handleExport(format: ExportFormat) {
    if (format === 'pdf') return handleExportPdf();
    if (format === 'pptx') return handleExportPptx();
    return handleExportHtml();
}

const isExportingPptx = ref(false);

// The in-app PPTX export lives on the artifact router, which requires a
// signed-in user, so a share-link viewer goes through the report-scoped twin.
async function handleExportPptx() {
    if (isExportingPptx.value) return;
    isExportingPptx.value = true;
    try {
        // Pin the export to the artifact actually on screen rather than
        // letting the server pick "latest" — they can differ.
        const { data, error: fetchError } = await useMyFetch(
            api.exportUrl!('pptx', artifact.value?.id),
            {
                responseType: 'blob' as any,
                // Same reasoning as the other two: a silent ofetch retry on
                // 409/504 would repeat server-side work and double the spin.
                retry: 0,
                timeout: 360_000,
            } as any,
        );
        if (fetchError.value || !data.value) throw fetchError.value || new Error('PowerPoint export failed');

        const url = URL.createObjectURL(data.value as Blob);
        const a = document.createElement('a');
        a.href = url;
        // Strip filesystem-reserved characters only, so non-Latin titles
        // (e.g. Hebrew) survive as the download name.
        const base = String(pageTitle.value || 'presentation').replace(/[\\/:*?"<>|]+/g, ' ').trim();
        a.download = `${base || 'presentation'}.pptx`;
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
        URL.revokeObjectURL(url);
    } catch (e: any) {
        console.error('PowerPoint export failed:', e);
        // With responseType 'blob' the error body arrives as a Blob, so the
        // server's JSON {detail} has to be read out of it.
        let detail = e?.data?.detail;
        if (!detail && e?.data instanceof Blob) {
            try { detail = JSON.parse(await e.data.text())?.detail; } catch { /* not JSON */ }
        }
        runError.value = detail || e?.message || 'PowerPoint export failed';
    } finally {
        isExportingPptx.value = false;
    }
}

async function handleExportPdf() {
    if (isExportingPdf.value) return;
    isExportingPdf.value = true;
    exportPdfError.value = null;
    try {
        const { data, error: fetchError } = await useMyFetch(api.exportUrl!('pdf', artifact.value?.id), {
            responseType: 'blob' as any,
            // ofetch's default retry list includes 409/504 — exactly what a
            // failed/timed-out export returns — and a silent retry re-runs a
            // multi-minute server-side render, doubling how long the button
            // spins before the user sees the error. Fail once, fail visibly.
            retry: 0,
            // The server bounds an export at ~5.5 min (render cap + lock wait);
            // this backstop keeps the button from spinning forever if the
            // request itself goes into a black hole (dropped connection, proxy
            // buffering with no response). Without it the finally below never
            // runs and the UI is stuck at "Exporting...".
            timeout: 360_000,
        } as any);
        if (fetchError.value || !data.value) throw fetchError.value || new Error('PDF export failed');
        const blob = data.value as Blob;
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        // Strip filesystem-reserved characters only, so non-Latin titles
        // (e.g. Hebrew) survive as the download name.
        const base = String(pageTitle.value || 'report').replace(/[\\/:*?"<>|]+/g, ' ').trim();
        a.download = `${base || 'report'}.pdf`;
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
        URL.revokeObjectURL(url);
    } catch (e: any) {
        console.error('PDF export failed:', e);
        // With responseType 'blob' the error body arrives as a Blob, so the
        // server's JSON {detail} has to be read out of it — otherwise the user
        // sees the raw ofetch message instead of e.g. "PDF export timed out".
        let detail = e?.data?.detail;
        if (!detail && e?.data instanceof Blob) {
            try { detail = JSON.parse(await e.data.text())?.detail; } catch { /* not JSON */ }
        }
        exportPdfError.value = detail || e?.message || 'PDF export failed';
        // Surface it in the top bar's existing error slot.
        runError.value = exportPdfError.value;
    } finally {
        isExportingPdf.value = false;
    }
}

const isExportingHtml = ref(false);
async function handleExportHtml() {
    if (isExportingHtml.value) return;
    isExportingHtml.value = true;
    try {
        // Pin the export to the artifact actually on screen rather than
        // letting the server pick "latest" — they can differ.
        const { data, error: fetchError } = await useMyFetch(
            api.exportUrl!('html', artifact.value?.id),
            {
                responseType: 'blob' as any,
                // Same reasoning as the PDF export: a silent ofetch retry on
                // 409/504 would repeat server-side work and double the spin.
                retry: 0,
                timeout: 360_000,
            } as any,
        );
        if (fetchError.value || !data.value) throw fetchError.value || new Error('HTML export failed');

        const url = URL.createObjectURL(data.value as Blob);
        const a = document.createElement('a');
        a.href = url;
        // Strip filesystem-reserved characters only, so non-Latin titles
        // (e.g. Hebrew) survive as the download name.
        const base = String(pageTitle.value || 'dashboard').replace(/[\\/:*?"<>|]+/g, ' ').trim();
        a.download = `${base || 'dashboard'}.html`;
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
        URL.revokeObjectURL(url);
    } catch (e: any) {
        console.error('HTML export failed:', e);
        // With responseType 'blob' the error body arrives as a Blob, so the
        // server's JSON {detail} has to be read out of it.
        let detail = e?.data?.detail;
        if (!detail && e?.data instanceof Blob) {
            try { detail = JSON.parse(await e.data.text())?.detail; } catch { /* not JSON */ }
        }
        runError.value = detail || e?.message || 'HTML export failed';
    } finally {
        isExportingHtml.value = false;
    }
}

// Fork state
const forkEligibility = ref<any>(null);
const isForking = ref(false);

async function handleFork() {
    if (isForking.value) return;
    isForking.value = true;
    try {
        if (!api.fork) return;
        const { data, error: fetchError } = await useMyFetch(api.fork, {
            method: 'POST',
            body: {},
        });
        if (data.value && !fetchError.value) {
            // A conversation's Fork answers with the new conversation; a
            // dashboard's with the conversation of the new dashboard.
            const forked = data.value as any;
            navigateTo(`/reports/${forked.report_id || forked.id}`);
        }
    } catch (e) {
        console.error('Failed to fork report:', e);
    } finally {
        isForking.value = false;
    }
}

// This page skips the default layout, so the org locale and timezone are not
// loaded here: relative times follow the viewer's own locale (bow.locale, else
// English) and the viewer's timezone.
useRelativeTime()

// Transform visualizationsData to toolExecution format for ToolWidgetPreview
const toolExecutions = computed(() => {
    return visualizationsData.value.map(viz => ({
        id: viz.id,
        tool_name: 'query',
        status: 'success',
        created_step: {
            id: viz.id,
            title: viz.title,
            data: { rows: viz.rows, columns: viz.columns },
            data_model: viz.dataModel || { type: 'table' },
            code: viz.code || ''
        },
        created_visualizations: [{
            id: viz.id,
            title: viz.title,
            view: viz.view,
            status: 'success'
        }]
    }));
});

// Check if we have slides mode with preview images (use SlideViewer instead of iframe)
const hasSlidesWithPreviews = computed(() => {
    if (!artifact.value) return false;
    if (artifact.value.mode !== 'slides') return false;
    const previewImages = artifact.value.content?.preview_images;
    return Array.isArray(previewImages) && previewImages.length > 0;
});

// Slides artifact with no previews and python-pptx code — nothing the browser
// can render, so the page shows a fallback instead of injecting the source
// into the iframe (where it would appear as raw text).
const slidesPreviewsMissing = computed(() => {
    if (artifact.value?.mode !== 'slides') return false;
    if (hasSlidesWithPreviews.value) return false;
    return !isHtmlSlidesCode(artifact.value?.content?.code || '');
});

// Shared document (mode='doc') — rendered read-only in DocViewer, never an iframe
const isDocMode = computed(() => artifact.value?.mode === 'doc');

// Browser tab / "Add to Home screen" shortcut name. Without this, the browser
// falls back to the URL's last path segment (the report UUID). Prefer the
// artifact's own title, then the report title, then a sensible default — and
// treat the "Untitled Artifact" placeholder as no title.
const pageTitle = computed(() => {
    const artTitle = artifact.value?.title;
    if (artTitle && artTitle !== 'Untitled Artifact') return artTitle;
    return report.value?.title || 'Report';
});
useHead(() => ({ title: pageTitle.value }));

// Access error state
const companyTables = ref<Array<{ columns: string[], rows: Record<string, unknown>[] }> | null>(null);
function reloadCompanyView() {
    if (companyTables.value !== null) {
        companyTables.value = null;
        emit('reload');
    }
}
watch(apiAuthorization, reloadCompanyView, { flush: 'sync' });
function onCompanyPageShow(event: PageTransitionEvent) {
    if (event.persisted) reloadCompanyView();
}
onMounted(() => window.addEventListener('pageshow', onCompanyPageShow));
onUnmounted(() => window.removeEventListener('pageshow', onCompanyPageShow));
const accessError = ref<'login' | 'denied' | null>(null);

// ── Request-to-view (access requests) ────────────────────────────────────
// The blocked page's thin state: the owner's name, whether requests are
// allowed, whether one is already pending, and whether anyone can approve --
// never the dashboard's title (the backend withholds it).
type BlockedState = {
    owner_name: string | null;
    requests_enabled: boolean;
    eligible: boolean;
    has_approvers: boolean;
    pending: boolean;
    retry_at: string | null;
};
const blockedState = ref<BlockedState | null>(null);
const accessRequestNote = ref('');
const accessRequestFormOpen = ref(false);
const accessRequesting = ref(false);
const accessRequestSent = ref(false);

async function loadBlockedState(): Promise<boolean> {
    // Only for a signed-in member; anonymous callers get the sign-in page.
    try {
        const { data, error } = await useMyFetch(`/artifacts/${props.id}/access_request`);
        if (error.value || !data.value) return false;
        blockedState.value = data.value as BlockedState;
        return true;
    } catch {
        return false;
    }
}

async function submitAccessRequest() {
    if (accessRequesting.value) return;
    accessRequesting.value = true;
    try {
        const { data, error } = await useMyFetch(`/artifacts/${props.id}/access_requests`, {
            method: 'POST',
            body: { note: accessRequestNote.value || null },
        });
        if (error.value) {
            toast.add({ description: getErrorMessage(error.value), color: 'red' });
            // Refresh the state (pending / cooldown may now apply).
            blockedState.value = ((error.value as any)?.data && typeof (error.value as any).data === 'object'
                && 'owner_name' in (error.value as any).data) ? (error.value as any).data : blockedState.value;
            await loadBlockedState();
            return;
        }
        if (data.value) blockedState.value = data.value as BlockedState;
        accessRequestSent.value = true;
        accessRequestFormOpen.value = false;
    } finally {
        accessRequesting.value = false;
    }
}

// Fetch report info
async function loadReport() {
    try {
        const sent = apiAuthorization.value;
        const { data, error: fetchError } = await useMyFetch(api.meta);
        if (fetchError.value || !data.value) {
            if (embedded) {
                unavailable.value = true;
                return;
            }
        }
        if (fetchError.value) {
            const status = (fetchError.value as any)?.statusCode || (fetchError.value as any)?.status;
            // Inside a host application: no draft, no sign-in page, no
            // /not_found -- each would leave the host's frame. The gate says why.
            if (inHostApplication.value && props.source === 'dashboard') {
                const failure = embedLoadFailure(status, (fetchError.value as any)?.data?.error_code);
                // A refusal of a token renewed since says nothing about the current one.
                if (failure !== 'session_invalid' || sent === apiAuthorization.value) emit('unavailable', failure);
                return;
            }
            // Not published yet: its editors see the draft instead -- unless
            // the draft just sent us here (it would bounce back and forth).
            const fromDraft = route.query.from === 'draft';
            if (props.source === 'dashboard' && !fromDraft
                && (fetchError.value as any)?.data?.error_code === 'dashboard.not_published') {
                navigateTo(keepBack(`/d/${props.id}/draft`, route.query[BACK_PARAM]), { replace: true });
                return;
            }
            // The draft is its editors' only (or its conversation is gone):
            // anyone else gets the published page, which applies its own check.
            if (props.source === 'draft' && status === 404) {
                // A version or draft that is gone: the plain draft first.
                if (draftQuery) {
                    navigateTo(keepBack(`/d/${props.id}/draft`, route.query[BACK_PARAM]), { replace: true });
                    return;
                }
                navigateTo(keepBack(`/d/${props.id}?from=draft`, route.query[BACK_PARAM]), { replace: true });
                return;
            }
            if (status === 401) {
                accessError.value = 'login';
                return;
            }
            if (status === 403) {
                // An editor may be refused the published version alone
                // (someone else's run of an agent's history): their draft
                // opens. Asked first, so anyone else stays on this page.
                if (props.source === 'dashboard' && !fromDraft && !embedded && currentUser.value) {
                    const { data: draft } = await useMyFetch(`/api/d/${encodeURIComponent(props.id)}/draft`);
                    if (draft.value) {
                        navigateTo(keepBack(`/d/${props.id}/draft`, route.query[BACK_PARAM]), { replace: true });
                        return;
                    }
                }
                accessError.value = 'denied';
                await loadBlockedState();
                return;
            }
            // A private dashboard the member may not see returns 404 (hidden by
            // design). It may still be requestable: the access-request endpoint
            // reveals only the owner (never the title) and only for a published
            // dashboard, so a signed-in member sees the request page instead of
            // a bare "not found".
            if (status === 404 && (props.source === 'dashboard' || props.source === 'report')
                && currentUser.value && !inHostApplication.value) {
                if (await loadBlockedState()) {
                    accessError.value = 'denied';
                    return;
                }
            }
            navigateTo('/not_found');
            return;
        }
        if (!data.value) {
            if (inHostApplication.value && props.source === 'dashboard') {
                emit('unavailable', embedLoadFailure(undefined, null));
                return;
            }
            navigateTo('/not_found');
            return;
        }
        if (props.source === 'dashboard' && (data.value as any).company_filtered === true) {
            if (sent !== apiAuthorization.value) { emit('reload'); return; }
            companyTables.value = (data.value as any).tables;
            if (inHostApplication.value) emit('opened');
            return;
        }
        report.value = asReport(data.value);
        forkEligibility.value = (data.value as any)?.fork_eligibility || null;
        if (inHostApplication.value && props.source === 'dashboard') emit('opened');
    } catch (e) {
        console.error('Failed to load report:', e);
        if (embedded) {
            unavailable.value = true;
            return;
        }
        if (inHostApplication.value && props.source === 'dashboard') {
            emit('unavailable', embedLoadFailure(undefined, null));
            return;
        }
        navigateTo('/not_found');
    }
}

// The page reads the conversation's /r answer; a dashboard's (and its
// draft's) carries the same things under its own names.
function asReport(meta: any) {
    if (props.source === 'report') return meta;
    if (props.source === 'dashboard') dashboardOwner.value = !!meta.is_owner;
    if (props.source === 'dashboard') {
        publishedDataOwner.value = typeof meta.data_is_mine === 'boolean' ? meta.data_is_mine : !!meta.is_owner;
    }
    if (props.source === 'draft') dashboardOwner.value = !!meta.can_edit;
    if (props.source === 'draft') {
        draftReportId.value = meta.report_id || null;
        // Whose rows the version shows (collab01): the reader's own version
        // holds theirs; anyone else's they run for themselves ("Run as me"),
        // kept as theirs alone. The run is pinned to the version on screen.
        draftDataOwner.value = typeof meta.version_is_mine === 'boolean' ? meta.version_is_mine : !!meta.is_owner;
        if (meta.report_id && !draftDataOwner.value) {
            const qs = new URLSearchParams();
            if (meta.version_number) qs.set('version', String(meta.version_number));
            if (meta.draft?.id && meta.draft?.slug) qs.set('draft', meta.draft.slug);
            const runUrl = withDraftQuery(`/api/d/${encodeURIComponent(props.id)}/draft/run`, qs.toString());
            api.run = () => runUrl;
        }
    }
    dashboardMeta.value = meta;
    return {
        id: meta.id,
        title: meta.title,
        general: meta.general || {},
        include_data_tab: meta.include_data_tab,
        show_widget_info: !!meta.show_widget_info,
        artifact_chat_enabled: !!meta.chat_enabled,
        refresh_on_view: !!meta.refresh_on_view,
        data_sources: meta.data_sources || [],
        last_run_at: meta.last_run_at,
        theme_name: meta.theme_name,
    };
}
const dashboardMeta = ref<any>(null);

// The draft page hears no stream, so a version saved after it opened (the
// agent editing in the conversation, another tab, a teammate) left it showing
// the old one, and its version list never grew: reopening the link was the
// only way to see it. While on screen it asks for the latest every few
// seconds; a newer one reloads the version list and, when this page shows
// "latest" (no ?version), veils the stale dashboard with a Refresh. A chosen
// version is the reader's pick and is never veiled.
const newerVersion = ref<NewerOffer | null>(null);
const newerDismissed = ref<string | null>(null);
const versionListKey = ref(0);
const showingLatest = typeof route.query.version !== 'string';
async function checkForNewerVersion() {
    const shown = dashboardMeta.value;
    if (!shown?.version_id) return;
    // The same draft read as the page's own, minus ?version: what "latest" is now.
    const qs = new URLSearchParams();
    const draft = route.query.draft;
    if (typeof draft === 'string' && draft) qs.set('draft', draft.slice(0, 120));
    const query = qs.toString();
    const { data, error } = await useMyFetch(`/api/d/${encodeURIComponent(props.id)}/draft${query ? `?${query}` : ''}`);
    if (error.value) return;
    const offer = newerDraftVersion(shown, data.value as any);
    if (!offer || offer.id === newerVersion.value?.id) return;
    newerVersion.value = offer;
    versionListKey.value += 1;
}
useVisiblePoll(checkForNewerVersion, 10000,
    () => props.source === 'draft' && !embedded && !inHostApplication.value && reportLoaded.value);
const showNewerOverlay = computed(() => showingLatest && !!newerVersion.value
    && newerDismissed.value !== newerVersion.value.id && activeTab.value === 'report');
// The reader's iframe sandbox, relaxed to allow popups/new-tab links + modals
// only when this dashboard opted in (Embed tab). allow_popups rides on the
// published/draft dashboard schema.
const sandboxAttr = computed(() => artifactSandbox(dashboardMeta.value?.allow_popups));

// Inside a host application, a later request of the view (content, queries)
// refused for a dead embed session: the session ended, not the load -- the
// gate ends it as an expired one (the host is asked to sign the user in).
function embedSessionEndedOn(error: any, sent: string): boolean {
    if (!inHostApplication.value || props.source !== 'dashboard' || !error) return false;
    if (!embedSessionEnded(error?.statusCode || error?.status, error?.data?.error_code)) return false;
    if (sent === apiAuthorization.value) emit('unavailable', 'session_invalid');
    return true;
}

// The app's own calls (bow.*, through the runtime broker) refused for a dead
// session: the same end, for the authorization they sent.
function embedSessionEndedFor(sent: string) {
    if (!inHostApplication.value || props.source !== 'dashboard') return;
    if (sent === apiAuthorization.value) emit('unavailable', 'session_invalid');
}

// A dashboard's published version (or its draft): one artifact, whose
// content the page renders as it renders a conversation's newest.
async function loadDashboardContent() {
    try {
        const sent = apiAuthorization.value;
        const { data, error } = await useMyFetch(api.content!);
        if (embedSessionEndedOn(error.value, sent)) return;
        if (error.value || !data.value) throw error.value || new Error('Missing dashboard content');
        const body = data.value as any;
        const meta = dashboardMeta.value || {};
        artifact.value = {
            // The version on screen: the release, or the draft's version.
            id: meta.release_id || body.version_id || meta.version_id,
            artifact_id: meta.id || props.id,
            mode: body.mode,
            title: meta.title,
            content: body.content || {},
            compiled_js: body.compiled_js,
            compiled_js_key: body.compiled_js_key,
        };
        hasArtifacts.value = true;
        await loadArtifactFiles();
    } catch (e) {
        hasArtifacts.value = false;
        artifactLoadFailed.value = true;
        console.error('[PublicArtifact] Failed to load dashboard content');
    }
}

// Fetch the latest artifact for this report (using public endpoints)
async function loadArtifact() {
    artifactLoadFailed.value = false;
    if (api.content) return loadDashboardContent();
    try {
        // Use public endpoint - no auth required
        const { data, error } = await useMyFetch(api.artifacts!);
        if (error.value) throw error.value;
        if (data.value && Array.isArray(data.value) && data.value.length > 0) {
            hasArtifacts.value = true;
            // Prefer the newest dashboard/deck (the list is created_at desc):
            // a doc saved after the dashboard must not take over the shared
            // page — same rule as the backend's get_latest_by_report.
            const rows = data.value as any[];
            const latestArtifactId = (rows.find(a => a.mode !== 'doc') || rows[0]).id;
            // The dashboard's queries + steps only need the artifact id — fetch
            // them alongside the artifact detail instead of after it.
            initialQueries = { artifactId: latestArtifactId, promise: fetchQueriesWithSteps(latestArtifactId) };
            // Use public artifact endpoint
            const { data: fullArtifact, error: detailError } = await useMyFetch(api.artifact!(latestArtifactId));
            if (detailError.value || !fullArtifact.value) throw detailError.value || new Error("Missing artifact response");
            if (fullArtifact.value) {
                artifact.value = fullArtifact.value;
                await loadArtifactFiles();
            }
        } else {
            hasArtifacts.value = false;
        }
    } catch (e) {
        hasArtifacts.value = false;
        artifactLoadFailed.value = true;
        console.error('[PublicArtifact] Failed to load artifact');
    }
}

// The artifact's queries, each with the default step this viewer may see, in
// ONE request (api.queriesWithSteps). Null on failure — callers then fall
// back to the list + per-query step endpoints.
// The answer is used as it came (noClone, toRaw): no copy of the rows, and
// nothing on this page writes into it.
async function fetchQueriesWithSteps(artifactId?: string, fingerprints?: Record<string, string>): Promise<any[] | null> {
    try {
        const sent = apiAuthorization.value;
        const exact = fingerprints && Object.keys(fingerprints).length > 0;
        const { data, error } = await useMyFetch(api.queriesWithSteps(artifactId), {
            noClone: true,
            ...(exact ? { method: 'POST', body: { fingerprints } } : {}),
        } as any);
        if (embedSessionEndedOn(error.value, sent)) return [];
        if (error.value || !Array.isArray(data.value)) return null;
        return toRaw(data.value) as any[];
    } catch {
        return null;
    }
}
// Started in parallel with the artifact read (loadArtifact / onMounted).
let initialQueries: { artifactId: string | undefined; promise: Promise<any[] | null> } | null = null;
let visualizationLoadSequence = 0;

// Fetch visualization data for the artifact (using public endpoints)
async function loadVisualizationData(artifactId?: string, fingerprints?: Record<string, string>) {
    const loadSequence = ++visualizationLoadSequence;
    try {
        // Use public endpoint - no auth required
        // If artifactId provided, filter to only queries used by that artifact
        let bundled: any[] | null = null;
        // A dashboard's (or draft's) queries ignore the artifact id.
        if (initialQueries && (props.source !== 'report' || initialQueries.artifactId === artifactId)) {
            bundled = await initialQueries.promise;
            initialQueries = null; // first load only — later loads must refetch
        } else {
            bundled = await fetchQueriesWithSteps(artifactId, { ...fingerprints, ...selectedFilterFingerprints });
        }

        let queries: any[];
        let stepResults: Array<{ data: { value: any } }>;
        if (bundled) {
            queries = bundled;
            stepResults = bundled.map((q) => ({ data: { value: q.default_step ?? null } }));
        } else {
            const sent = apiAuthorization.value;
            const { data: queriesRes, error: queriesError } = await useMyFetch(api.queries(artifactId));
            if (embedSessionEndedOn(queriesError.value, sent)) return;
            queries = Array.isArray(queriesRes.value) ? queriesRes.value : [];

            // Fetch all steps in parallel — awaiting each one serially made the
            // page's time-to-render scale linearly with the number of queries.
            stepResults = await Promise.all(
                queries.map((query) => useMyFetch(api.step((query as any).id)))
            ) as any;
            if ((stepResults as any[]).some((r: any) => embedSessionEndedOn(r?.error?.value, sent))) return;
        }
        if (loadSequence !== visualizationLoadSequence) return;

        const vizData = [];
        const previousCharts = new Map(visualizationsData.value.map(viz => [String(viz.id), viz]));
        const retain = new Set<string>();
        const rowsByQuery = new Map<string, any[]>();
        const appliedByQuery = new Map<string, any>();
        const nextServedApplied: Record<string, Record<string, any>> = {};
        const titleToId = new Map<string, string>();
        let newestViewerRun: Date | null = null;
        let anyWithheld = false;
        let anyOwnResult = false;
        let failedReason: string | null = null;
        const nextWithheldCharts: Array<{ title: string; noAccess: boolean }> = [];
        let visibleQueries = 0;
        let anyNoAccess = false;
        let anyNeedsConnect = false;
        let anyOwnSuccess = false;
        // A chart drawn from the version author's snapshot, not the reader's
        // own run (collab01): the version bar says whose results these are.
        let anyAuthorSnapshot = false;
        const nextPending: Array<{ id: string; title: string; vizIds: string[] }> = [];
        const nextStale = new Set<string>();
        for (let qi = 0; qi < queries.length; qi++) {
            const query = queries[qi];
            // Public step endpoint - returns PublicStepSchema directly
            const { data: step } = stepResults[qi];
            // Still running with this editor's credentials (a joined copy,
            // collab01): the chart says so and the page asks again.
            if ((step.value as any)?.pending) {
                nextPending.push({
                    id: String((query as any).id),
                    title: (query as any).title || '',
                    vizIds: ((query as any).visualizations || []).map((v: any) => String(v.id)),
                });
            }

            // Steps the viewer re-ran carry their per-user result row — its
            // presence gates auto-run (first-time viewers only), and a failed
            // row's reason feeds the gate's error state.
            const vr = (step.value as any)?.viewer_result;
            const qid = String(query.id);
            const pendingFilter = filterUpdatingQueryIds.value.has(qid);
            const expected = selectedFilterFingerprints[qid];
            const preserve = runJobs && dataReady.value && (pendingFilter
                || (expected && vr?.params_fingerprint !== expected && !(step.value as any)?.snapshot_withheld));
            if (preserve) {
                retain.add(qid);
                if (!pendingFilter) nextStale.add(qid);
            } else if (runJobs && !dataReady.value && vr?.selected && vr.params_fingerprint) {
                selectedFilterFingerprints[qid] = vr.params_fingerprint;
            }
            if (vr?.stale) nextStale.add(String((query as any).id));
            if ((step.value as any)?.no_access) {
                // Not theirs to see, and no run fills it: named in the banner,
                // never a reason for the gate or an automatic run.
                nextWithheldCharts.push({ title: (query as any).title || 'Untitled', noAccess: true });
            } else if ((step.value as any)?.snapshot_withheld) {
                anyWithheld = true;
                if (awaitsViewerInput(vr)) {
                    // Nothing ran: the app gives the value (setParams). Its rows and code stay withheld.
                    visibleQueries += 1;
                } else {
                    nextWithheldCharts.push({
                        title: (query as any).title || 'Untitled',
                        noAccess: vr?.error_code === 'no_access',
                    });
                }
            } else if (step.value) {
                if (!(step.value as any).pending && vr?.status !== 'success') anyAuthorSnapshot = true;
                // Only a step that actually loaded counts as viewable — see
                // the matching guard in ArtifactFrame. A null step (failed
                // fetch, or no default step) has an undefined
                // `snapshot_withheld`, which used to read as "visible" and
                // lift the gate onto uniformly empty rows.
                visibleQueries += 1;
            }
            if (vr) {
                anyOwnResult = true;
                if (vr.status === 'error' && !failedReason) failedReason = vr.status_reason || null;
                if (vr.status === 'error' && vr.error_code === 'no_access') anyNoAccess = true;
                if (vr.status === 'error' && vr.error_code === 'credentials_required') anyNeedsConnect = true;
                if (isOwnSuccess(vr)) anyOwnSuccess = true;  // a wait for input is not a run of theirs (exports)
            }
            const viewerRun = vr?.last_run_at;
            if (viewerRun) {
                const ts = new Date(viewerRun.endsWith('Z') ? viewerRun : viewerRun + 'Z');
                if (!newestViewerRun || ts > newestViewerRun) newestViewerRun = ts;
            }

            // Declared query parameters drive artifact controls (useParams()).
            if (Array.isArray((query as any).parameters) && (query as any).parameters.length) {
                queryParamSpecs.value[(query as any).id] = (query as any).parameters;
            }
            rowsByQuery.set(qid, (step.value as any)?.data?.rows || []);
            nextServedApplied[qid] = preserve
                ? servedAppliedParams[qid] || {} : (step.value as any)?.applied_params || {};
            appliedByQuery.set(qid, nextServedApplied[qid]);
            if ((query as any).title) titleToId.set(String((query as any).title).toLowerCase(), String((query as any).id));

            // Process each visualization in the query (matches ArtifactFrame.vue structure)
            const visualizations = (query as any).visualizations || [];
            for (const viz of visualizations) {
                vizData.push({
                    id: viz.id,  // Use visualization ID, not query ID
                    title: viz.title || query.title || 'Untitled',
                    view: viz.view || {},  // Use visualization's view config
                    rows: (step.value as any)?.data?.rows || [],
                    ...artifactRowCounts((step.value as any)?.data),
                    columns: (step.value as any)?.data?.columns || [],
                    dataModel: (step.value as any)?.data_model || {},
                    code: (step.value as any)?.code || '',
                    queryId: (query as any).id,
                });
            }

            // Fallback: if no visualizations, create entry from query (legacy support)
            if (visualizations.length === 0 && step.value) {
                vizData.push({
                    id: query.id,
                    title: query.title || 'Untitled',
                    view: (step.value as any).view || {},
                    rows: (step.value as any).data?.rows || [],
                    ...artifactRowCounts((step.value as any).data),
                    columns: (step.value as any).data?.columns || [],
                    dataModel: (step.value as any).data_model || {},
                    code: (step.value as any).code || '',
                    queryId: query.id,
                });
            }
        }
        // What this load was served; replaced on every load, never merged.
        servedAppliedParams = nextServedApplied;
        const visibleViz = vizData.map(viz => retain.has(String(viz.queryId))
            ? previousCharts.get(String(viz.id)) || viz : viz);
        // Reorder vizData to match artifact's visualization_ids order
        const vizIds = artifact.value?.content?.visualization_ids;
        if (vizIds && vizIds.length > 0) {
            const vizMap = new Map(visibleViz.map(v => [v.id, v]));
            const ordered = vizIds.map((id: string) => vizMap.get(id)).filter(Boolean);
            const orderedIds = new Set(vizIds);
            for (const v of visibleViz) {
                if (!orderedIds.has(v.id)) ordered.push(v);
            }
            replaceVisualizationsData(ordered);
        } else {
            replaceVisualizationsData(visibleViz);
        }
        await resolveParamOptions(rowsByQuery, titleToId, appliedByQuery);
        viewerLastRunAt.value = newestViewerRun;
        snapshotWithheld.value = anyWithheld;
        withheldCharts.value = nextWithheldCharts;
        allWithheld.value = queries.length > 0 && visibleQueries === 0;
        viewerRunNoAccess.value = anyNoAccess;
        viewerRunNeedsConnect.value = anyNeedsConnect;
        viewerHasOwnSuccess.value = anyOwnSuccess;
        showingAuthorData.value = anyAuthorSnapshot;
        hasOwnResult.value = anyOwnResult;
        viewerRunFailedReason.value = failedReason;
        pendingQueries.value = nextPending;
        staleQueryIds.value = nextStale;
    } catch (e) {
        console.error('Failed to load visualization data:', e);
    } finally {
        schedulePendingPoll();
    }
}

// ── Charts still running as this editor (collab01) ──────────────────────────
// Ask for those steps every few seconds; once one has landed, reload the data
// and push it into the page. Stops when none is pending, or on unmount.
const PENDING_POLL_MS = 4000;
const pendingQueries = ref<Array<{ id: string; title: string; vizIds: string[] }>>([]);
let pendingTimer: ReturnType<typeof setTimeout> | null = null;
let unmounted = false;
function schedulePendingPoll() {
    if (pendingTimer) clearTimeout(pendingTimer);
    pendingTimer = null;
    if (unmounted || !pendingQueries.value.length) return;
    pendingTimer = setTimeout(pollPending, PENDING_POLL_MS);
}
async function pollPending() {
    pendingTimer = null;
    if (unmounted) return;
    const sent = apiAuthorization.value;
    const results = await Promise.all(pendingQueries.value.map((q) =>
        useMyFetch(api.step(q.id)).catch(() => null)));
    if (unmounted) return;
    if (results.some((r: any) => embedSessionEndedOn(r?.error?.value, sent))) return;
    const landed = results.some((r: any) => !r || r.error?.value || !(r.data?.value as any)?.pending);
    if (!landed) { schedulePendingPoll(); return; }
    await loadVisualizationData(artifact.value?.id);
    if (unmounted) return;
    if (dataReady.value) deliverArtifactData();
}


// ── Query parameters (authenticated viewers) ────────────────────────────────
// Same contract as ArtifactFrame: the iframe posts ARTIFACT_SET_PARAMS /
// ARTIFACT_REFRESH_PARAMS; this host runs the consuming queries in viewer
// mode and pushes fresh rows back with a new ARTIFACT_DATA message.
// Anonymous viewers can't run (auth required) — their controls no-op.
const artifactIframeRef = ref<HTMLIFrameElement | null>(null);
// The draft page counts no view (collab01): editors at work are not readers.
// The draft page is an editor at work: what happens in the app is logged for
// their agent (never on published pages or inside host applications).
const runtimeBroker = useArtifactRuntime(() => ({frames: [artifactIframeRef.value], artifactId: artifact.value?.artifact_id,
    recordViews: props.source !== 'draft', onSessionEnded: embedSessionEndedFor,
    activity: props.source === 'draft' && !props.hostContext ? { version: artifact.value?.version ?? null } : null}));
// The artifact iframe is built ONCE from a frozen seed (srcdocSeed) and every
// later data change has to be posted into it. A message posted before the
// iframe finishes loading is simply lost, so deliveries wait for `load`.
const artifactIframeLoaded = ref(false);
let artifactPushPending = false;

// App color mode, forwarded into the artifact iframe. Non-reactive snapshot so
// a toggle updates the live iframe via postMessage instead of reloading srcdoc.
const colorMode = useColorMode();
let artifactColorMode: 'light' | 'dark' = colorMode.value === 'dark' ? 'dark' : 'light';
watch(() => colorMode.value, (v) => {
    artifactColorMode = v === 'dark' ? 'dark' : 'light';
    artifactIframeRef.value?.contentWindow?.postMessage(
        { type: 'ARTIFACT_SET_COLOR_MODE', mode: artifactColorMode },
        '*'
    );
});

const queryParamSpecs = ref<Record<string, any[]>>({});
const paramValues = ref<Record<string, any>>({});
// The applied_params each query's served step ran with, from the latest load
// (loadVisualizationData). initParamValues seeds the inputs from them.
let servedAppliedParams: Record<string, Record<string, any>> = {};
const selectedFilterFingerprints: Record<string, string> = {};
const requestedFilterInputs: Record<string, Record<string, any>> = {};
// Host-resolved stable choices per param (static options + options-source
// query rows) — mirrors ArtifactFrame; useParamOptions() reads these.
const paramOptions = ref<Record<string, Array<{ value: any; label: string }>>>({});
// Highest ARTIFACT_SET_PARAMS seq seen; echoed as paramsPayload().ack so the
// runtime store knows which in-flight commits a data push reflects.
let paramAckSeq = 0;
// Latest run id per query — a slower, superseded run must not overwrite rows
// a newer run already delivered.
let paramRunCounter = 0;
const latestParamRunForQid: Record<string, number> = {};
// Frozen at dataReady so live updates never recompute srcdoc (iframe reload).
// Shallow: plain data (artifactDataPayload), set once, never edited.
const srcdocSeed = shallowRef<any>(null);

function artifactRuntime() {
    const v = Number(artifact.value?.content?.runtime_version || 0);
    const ui = (artifact.value as any)?.content?.ui_version;
    return { version: Number.isFinite(v) ? v : 0, ...(ui != null ? { ui_version: ui } : {}) };
}

function paramsPayload() {
    const byName: Record<string, any> = {};
    for (const [qid, specs] of Object.entries(queryParamSpecs.value)) {
        for (const spec of (specs as any[]) || []) {
            if (!byName[spec.name]) byName[spec.name] = { ...spec, query_ids: [] };
            byName[spec.name].query_ids.push(qid);
        }
    }
    return {
        declarations: Object.values(byName),
        values: { ...paramValues.value },
        options: { ...paramOptions.value },
        ack: paramAckSeq,
    };
}

// Resolve stable control choices. `rowsByQueryId` carries the step rows this
// load already fetched; `titleToId` maps query titles (lowercased) to ids so
// loose agent-persisted refs still resolve; a source query outside the
// artifact is fetched from the report-level public list (plus its step) once.
async function resolveParamOptions(
    rowsByQueryId: Map<string, any[]>,
    titleToId: Map<string, string>,
    appliedByQueryId: Map<string, any> = new Map(),
) {
    const out: Record<string, Array<{ value: any; label: string }>> = {};
    let fetchedAll = false;
    for (const specs of Object.values(queryParamSpecs.value)) {
        for (const spec of (specs as any[]) || []) {
            if (!spec?.name) continue;
            if (!out[spec.name] && Array.isArray(spec.options) && spec.options.length) {
                out[spec.name] = spec.options.map((v: any) =>
                    (v && typeof v === 'object' && 'value' in v) ? v : { value: v, label: String(v) });
            }
            const src = spec.options_source;
            if (!src?.query_id) continue;
            const lookup = () => {
                const ref = String(src.query_id);
                return rowsByQueryId.get(ref)
                    ?? rowsByQueryId.get(titleToId.get(ref.toLowerCase()) || '');
            };
            let rows = lookup();
            if (!rows && !fetchedAll) {
                fetchedAll = true;
                try {
                    const sent = apiAuthorization.value;
                    const { data, error: allError } = await useMyFetch(api.queries());
                    if (embedSessionEndedOn(allError.value, sent)) return out;
                    const all = Array.isArray(data.value) ? (data.value as any[]) : [];
                    const missing = all.filter(q => !rowsByQueryId.has(String(q.id)));
                    const steps = await Promise.all(
                        missing.map(q => useMyFetch(api.step(q.id))));
                    if (steps.some((r: any) => embedSessionEndedOn(r?.error?.value, sent))) return out;
                    missing.forEach((q, i) => {
                        rowsByQueryId.set(String(q.id), (steps[i].data.value as any)?.data?.rows || []);
                        if (q.title) titleToId.set(String(q.title).toLowerCase(), String(q.id));
                    });
                } catch { /* options degrade to static/none */ }
                rows = lookup();
            }
            const seen = new Set<string>();
            const opts: Array<{ value: any; label: string }> = [];
            for (const r of rows || []) {
                const value = r?.[src.value_column];
                if (value === undefined || value === null) continue;
                const key = String(value);
                if (seen.has(key)) continue;
                seen.add(key);
                const label = src.label_column ? (r?.[src.label_column] ?? value) : value;
                opts.push({ value, label: String(label) });
            }
            if (opts.length) out[spec.name] = opts;
        }
    }
    // Last-resort tier (mirrors ArtifactFrame): derive stable choices once
    // per load from the declaring query's initially loaded rows, matching a
    // column by (singularized) param name. Never recomputed on param-driven
    // pushes, so the list cannot narrow itself to the current selection.
    const norm = (s: any) => String(s || '').toLowerCase().replace(/[^a-z0-9]/g, '');
    for (const [qid, specs] of Object.entries(queryParamSpecs.value)) {
        const rows = rowsByQueryId.get(String(qid)) || [];
        const applied = appliedByQueryId.get(String(qid)) || {};
        const cols = rows.length ? Object.keys(rows[0] || {}) : [];
        if (!rows.length || !cols.length) continue;
        for (const spec of (specs as any[]) || []) {
            if (!spec?.name || out[spec.name] || spec.source === 'identity') continue;
            // Skip data the param already filtered — a degenerate one-value list.
            if (applied[spec.name] !== null && applied[spec.name] !== undefined) continue;
            let n = norm(spec.name);
            if (n.endsWith('s')) n = n.slice(0, -1);
            const valueCol = cols.find(c => norm(c) === norm(spec.name))
                || cols.find(c => norm(c) === n)
                || cols.find(c => norm(c).startsWith(n))
                || cols.find(c => norm(c).includes(n));
            if (!valueCol) continue;
            const stem = norm(valueCol).replace(/id$/, '');
            const labelCol = stem
                ? cols.find(c => [stem + 'name', stem + 'title', stem].includes(norm(c)) && c !== valueCol)
                : null;
            const seen = new Set<string>();
            const opts: Array<{ value: any; label: string }> = [];
            for (const r of rows) {
                const value = r?.[valueCol];
                if (value === undefined || value === null) continue;
                const key = String(value);
                if (seen.has(key)) continue;
                seen.add(key);
                opts.push({ value, label: String(labelCol ? (r?.[labelCol] ?? value) : value) });
                if (opts.length >= 200) break;
            }
            if (opts.length) out[spec.name] = opts;
        }
    }
    paramOptions.value = out;
}

// Once, at mount: an input the viewer has not set starts from the value its
// query was served with, else its default, so a filter run sends it too.
function initParamValues() {
    paramValues.value = seedParamValues(queryParamSpecs.value, servedAppliedParams);
}

function queriesWithIdentityParams(): string[] {
    return Object.entries(queryParamSpecs.value)
        .filter(([, specs]) => ((specs as any[]) || []).some((s: any) =>
            s.source === 'identity' || s.source === 'input_identity_default'))
        .map(([qid]) => qid);
}

// jsonFallback (the data push): a message the browser refuses to copy is sent
// as a JSON copy instead (utils/artifactFramePayload). When even that copy
// fails, the failure is logged and shown on the dashboard's status line.
function postToArtifactIframe(msg: any, jsonFallback = false) {
    const target = artifactIframeRef.value?.contentWindow;
    if (target && jsonFallback) {
        try {
            postWithJsonFallback(target, msg);
        } catch (err: any) {
            console.error('[PublicArtifact] Failed to send data to the dashboard:', err);
            postToArtifactIframe({ type: 'ARTIFACT_PARAMS_STATUS', payload: {
                loading: false, error: err?.message || 'Failed to send data to the dashboard' } });
        }
        return;
    }
    try {
        target?.postMessage(msg, '*');
    } catch { /* iframe not ready */ }
}

// What the frame receives: ARTIFACT_DATA and the srcdoc seed, without a copy
// of the rows (utils/artifactFramePayload).
function artifactDataPayload(extra: Record<string, any> = {}, separateRows = false) {
    return artifactFramePayload({
        report: {
            id: report.value.id,
            title: report.value.title,
            theme: report.value.theme_name || report.value.report_theme_name
        },
        visualizations: visualizationsData.value,
        files: filesData.value,
        current_user: viewerContext.value,
        host_context: props.hostContext ?? null,
        params: paramsPayload(),
        runtime: artifactRuntime(),
        ...extra,
    }, { separateRows });
}

// Get the rows just loaded into the artifact that is already on screen.
//
// Without this a viewer's run never reached the dashboard: the page loads the
// fresh rows (loadVisualizationData) but the iframe keeps rendering its frozen
// seed — for a first-time viewer, the withheld EMPTY rows. The gate lifted to
// reveal "no data", a second Run changed nothing, and only a full reload
// (which re-seeds the iframe) showed the data. Refresh-on-view had the same
// gap: its fresher rows never left the page.
function deliverArtifactData() {
    if (artifactIframeLoaded.value) {
        pushArtifactData();
    } else {
        // Still loading its first render (the auto-run case) — send on load.
        artifactPushPending = true;
    }
}

function onArtifactIframeLoad() {
    artifactIframeLoaded.value = true;
    nextTick(pushVizStatuses);
    if (artifactPushPending) {
        artifactPushPending = false;
        pushArtifactData();
    }
}

function pushArtifactData() {
    postToArtifactIframe({
        type: 'ARTIFACT_DATA',
        payload: artifactDataPayload({
            // This viewer's DataTable layouts — hand-set widths, column order (utils/artifactTableLayout).
            table_layouts: loadTableLayouts(artifact.value?.artifact_id)
        }, true)
    }, true);
}

async function runParamQueries(
    changes: Record<string, any> | null,
    targets: string[] | null = null,
    opts: { force?: boolean; identityOnly?: boolean } = {},
) {
    if (!viewerContext.value) {
        // Anonymous: no authenticated identity to run under.
        postToArtifactIframe({ type: 'ARTIFACT_PARAMS_STATUS', payload: { loading: false, error: 'Sign in to change filters' } });
        return;
    }
    const changedNames = Object.keys(changes || {});
    // Names no query declares would silently no-op — surface them instead
    // (mirrors ArtifactFrame).
    const declaredNames = new Set(
        Object.values(queryParamSpecs.value).flatMap((specs: any) =>
            (specs || []).map((s: any) => s.name)));
    const unknown = changedNames.filter(n => !declaredNames.has(n));
    if (unknown.length) {
        postToArtifactIframe({ type: 'ARTIFACT_PARAMS_STATUS', payload: {
            loading: false,
            error: `Unknown parameter(s): ${unknown.join(', ')} — declared: ${[...declaredNames].join(', ') || 'none'}. ` +
                'Controls must call setParam with a declared param name.',
        }});
        return;
    }
    for (const name of changedNames) paramValues.value[name] = (changes as any)[name];

    let affected = Object.entries(queryParamSpecs.value)
        .filter(([qid, specs]) => {
            if (targets && !targets.includes(qid)) return false;
            const list = (specs as any[]) || [];
            if (opts.identityOnly) {
                return list.some((s: any) => s.source === 'identity' || s.source === 'input_identity_default');
            }
            if (!changedNames.length) return list.length > 0;
            return list.some((s: any) => changedNames.includes(s.name));
        })
        .map(([qid]) => qid);
    affected = [...new Set(affected)];
    if (!affected.length) return;

    const myRun = ++paramRunCounter;
    for (const qid of affected) latestParamRunForQid[qid] = myRun;
    if (runJobs) {
        filterUpdatingQueryIds.value = new Set([...filterUpdatingQueryIds.value, ...affected]);
        filterFailedQueryIds.value = new Set([...filterFailedQueryIds.value].filter(qid => !affected.includes(qid)));
    }

    postToArtifactIframe({ type: 'ARTIFACT_PARAMS_STATUS', payload: { loading: true } });
    let firstError: string | null = null;
    await Promise.all(affected.map(async (qid) => {
        let failed = false;
        try {
            const body: Record<string, any> = { mode: 'viewer', params: {}, force_refresh: !!opts.force };
            const inputs = runJobs ? { ...servedAppliedParams[qid], ...requestedFilterInputs[qid], ...changes }
                : paramValues.value;
            for (const spec of (queryParamSpecs.value[qid] as any[]) || []) {
                if (spec.source === 'identity') continue;
                if (Object.prototype.hasOwnProperty.call(inputs, spec.name)) {
                    body.params[spec.name] = inputs[spec.name];
                }
            }
            if (runJobs) requestedFilterInputs[qid] = body.params;
            const sent = apiAuthorization.value;
            const { data: runRes, error } = await useMyFetch(api.paramRun(qid), { method: 'POST', body });
            if (embedSessionEndedOn(error.value, sent)) return;
            const res: any = toRaw(runRes.value);
            if (error.value || !res || res.status !== 'success') {
                failed = true;
                const msg = (error.value as any)?.data?.detail || res?.error || 'Query run failed';
                if (!firstError) firstError = String(msg);
                return;
            }
            if (latestParamRunForQid[qid] !== myRun) return; // superseded mid-flight
            if (runJobs) {
                if (res.params_fingerprint) selectedFilterFingerprints[qid] = res.params_fingerprint;
                servedAppliedParams[qid] = res.applied_params || {};
                delete requestedFilterInputs[qid];
                const stale = new Set(staleQueryIds.value);
                stale.delete(qid);
                staleQueryIds.value = stale;
            }
            // A new chart object for each chart of this query, in a new list:
            // the data is replaced, never edited in place.
            replaceVisualizationsData(visualizationsData.value.map((current: any) => {
                if (current.queryId !== qid) return current;
                const viz = { ...current };
                viz.rows = res.data?.rows || [];
                Object.assign(viz, artifactRowCounts(res.data));
                viz.columns = res.data?.columns || [];
                return viz;
            }));
        } catch (e: any) {
            failed = true;
            if (!firstError) firstError = e?.message || 'Query run failed';
        } finally {
            if (runJobs && latestParamRunForQid[qid] === myRun) {
                if (failed) filterFailedQueryIds.value = new Set([...filterFailedQueryIds.value, qid]);
                const updating = new Set(filterUpdatingQueryIds.value);
                updating.delete(qid);
                filterUpdatingQueryIds.value = updating;
            }
        }
    }));
    // A fully superseded run stays quiet: the newer run owns the status line
    // and pushes its own (fresher) data.
    if (myRun === paramRunCounter) {
        postToArtifactIframe({ type: 'ARTIFACT_PARAMS_STATUS', payload: { loading: false, error: firstError } });
        pushArtifactData();
    }
}

function handleArtifactParamsMessage(event: MessageEvent) {
    if (event.source !== artifactIframeRef.value?.contentWindow || !event.data) return;
    if (handleTableLayoutMessage(event.data, artifact.value?.artifact_id)) return;
    if (event.data.type === 'ARTIFACT_SET_PARAMS') {
        paramAckSeq = Math.max(paramAckSeq, Number(event.data.seq) || 0);
        runParamQueries(event.data.changes || {}, event.data.targets || null, {});
    } else if (event.data.type === 'ARTIFACT_REFRESH_PARAMS') {
        runParamQueries(null, event.data.targets || null, { force: true });
    } else if (event.data.type === COLLAB_LOCATED_MESSAGE && Array.isArray(event.data.keys)) {
        locatedKeys.value = new Set(event.data.keys.filter((k: unknown) => typeof k === 'string').slice(0, 500));
    }
}

// Build the iframe srcdoc - only compute once all data is ready
const iframeSrcdoc = computed(() => {
    if (!dataReady.value) return null;

    const artifactCode = artifact.value?.content?.code;
    if (!artifactCode) return null;

    // python-pptx slides source must never be injected into the iframe
    if (slidesPreviewsMissing.value) return null;

    const seed = srcdocSeed.value || artifactDataPayload();
    // Editors' pages carry the chart-marks listener (collab01).
    const opts = iframeOptions(artifact.value, seed);
    // Wait for the host-fetched libraries (failed ones fall back to <script src>).
    const inlineLibs = artifactLibSources(inlineableArtifactLibs(opts));
    if (inlineLibs === null) return null;
    return buildArtifactIframeHtml({ ...opts, inlineLibs });
});

function iframeOptions(art: any, seed: any) {
    const code = art?.content?.code || '';
    // Editors' pages carry the chart-marks listener (collab01).
    const pageMode = (art?.mode || 'page') === 'page';
    return {
        data: seed,
        code: overlaysEnabled.value && pageMode ? code + chartOverlayScriptTag() : code,
        mode: art?.mode || 'page',
        resourceApp: art?.content?.sdk_version === 1,
        colorMode: artifactColorMode,
        // The per-widget ⓘ provenance popover, off by default (per dashboard).
        showWidgetInfo: !!report.value?.show_widget_info,
        // Used only when its key matches the code above (else in-iframe Babel).
        precompiled: { js: art?.compiled_js, key: art?.compiled_js_key },
    };
}

// A new srcdoc is a new document — deliveries wait for its load again.
watch(() => iframeSrcdoc.value, () => { artifactIframeLoaded.value = false; });

// ── Presence, attribution, review changes (collab01) ────────────────────────
// Editors only: viewers and anonymous readers get none of it.
const overlaysEnabled = computed(() => props.source !== 'report' && hasCap('edit'));
const presenceEnabled = computed(() => overlaysEnabled.value && reportLoaded.value);
const presence = useDashboardPresence(
    computed(() => (props.source !== 'report' ? dashboardMeta.value?.id || null : null)),
    ref(null),
    presenceEnabled,
);

const changesOpen = ref(false);
const changes = ref<any>(null);
const changesLoading = ref(false);
const changesError = ref<string | null>(null);
const activeChangeKey = ref<string | null>(null);
const locatedKeys = ref<Set<string>>(new Set());

async function loadChanges() {
    if (props.source !== 'draft' || !hasCap('edit') || changesLoading.value) return;
    changesLoading.value = true;
    changesError.value = null;
    try {
        const { data, error } = await useMyFetch(withDraftQuery(`/api/d/${encodeURIComponent(props.id)}/draft/changes`));
        if (unmounted) return;
        if (error.value) { changesError.value = getErrorMessage(error.value, t('dashboardCollab.page.changesFailed')); return; }
        changes.value = data.value || null;
    } finally {
        changesLoading.value = false;
    }
}
function openChanges() {
    changesOpen.value = true;
    loadChanges();
}
function toggleChanges() {
    if (changesOpen.value) changesOpen.value = false;
    else openChanges();
}
// "Review changes" (someone published since) lands here with ?changes=1:
// open the panel once the page knows the reader may edit.
watch(dashboardMeta, (meta) => {
    if (meta && route.query.changes === '1' && !changesOpen.value && hasCap('edit')) openChanges();
}, { immediate: true });

function firstName(name: string | null | undefined) {
    return (name || '').split(/[\s@]/)[0] || name || '';
}

// The marks drawn over the charts in the page (chartOverlay.ts): charts
// still running as you, charts another editor's agent is changing now, and
// "Changed by" on hover (or while the panel points at one).
const chartMarks = computed<ChartMark[]>(() => {
    if (!overlaysEnabled.value) return [];
    const vizList = visualizationsData.value as Array<{ id: string; title?: string }>;
    const titles = new Map<string, string>();
    for (const el of (changes.value?.elements || [])) titles.set(String(el.key), el.title || '');
    const marks: ChartMark[] = [];
    for (const q of pendingQueries.value) {
        marks.push({ key: `pending:${q.id}`, ids: q.vizIds, tone: 'pending', label: t('dashboardCollab.page.runningAsYou') });
    }
    const agentCharts = new Set<string>();
    for (const entry of presence.agentEditors.value) {
        for (const key of entry.element_keys || []) {
            agentCharts.add(String(key));
            marks.push({
                key: `agent:${entry.user.id}:${key}`,
                ids: vizIdsForKey(String(key), titles.get(String(key)), vizList),
                tone: 'agent',
                label: t('dashboardCollab.page.agentEditingChart', { name: firstName(entry.user.name) }),
            });
        }
    }
    for (const el of (changes.value?.elements || [])) {
        if (!el.changed_by || agentCharts.has(String(el.key))) continue;
        marks.push({
            key: String(el.key),
            ids: vizIdsForKey(String(el.key), el.title, vizList),
            tone: 'changed',
            label: t('dashboardCollab.page.changedByShort', {
                name: el.changed_by.name || t('dashboardCollab.page.someone'),
                when: el.changed_at ? relativeTime(el.changed_at) : '',
            }),
            active: activeChangeKey.value === String(el.key),
        });
    }
    return marks.filter((m) => m.ids.length);
});
function postChartMarks() {
    if (!overlaysEnabled.value || !artifactIframeLoaded.value) return;
    const rtl = typeof document !== 'undefined' && document.documentElement.getAttribute('dir') === 'rtl';
    postToArtifactIframe({ type: COLLAB_MARKS_MESSAGE, marks: JSON.parse(JSON.stringify(chartMarks.value)), rtl });
}
watch([chartMarks, artifactIframeLoaded], postChartMarks);

onBeforeUnmount(() => {
    unmounted = true;
    if (pendingTimer) clearTimeout(pendingTimer);
    pendingTimer = null;
    window.removeEventListener('message', handleArtifactParamsMessage);
});

// Resolve embedded files to PUBLIC, report-scoped token URLs so a non-auth
// viewer can render generated images / PDFs in the artifact. The token is
// authorized by (report is public) + (file is embedded in this report's artifact).
async function loadArtifactFiles() {
    const files = (artifact.value as any)?.content?.files;
    if (!Array.isArray(files) || files.length === 0) { filesData.value = []; return; }
    filesData.value = await Promise.all(files.map(async (f: any) => {
        try {
            const sent = apiAuthorization.value;
            const { data, error } = await useMyFetch(api.embedToken(f.id));
            embedSessionEndedOn(error.value, sent);
            return { id: f.id, content_type: f.content_type, filename: f.filename, url: (data.value as any)?.url || '' };
        } catch (e) {
            return { id: f.id, content_type: f.content_type, filename: f.filename, url: '' };
        }
    }));
}

// Mirror the report's last_run_at into the "Refreshed ..." label. Backend
// stores UTC without timezone info, so append 'Z' when it's missing. A viewer
// who ran the dashboard under their own identity has a newer per-user run
// (viewerLastRunAt) — prefer it over the shared snapshot's timestamp.
function syncLastRefreshed() {
    if (viewerLastRunAt.value) {
        lastRefreshedAt.value = viewerLastRunAt.value;
        return;
    }
    const ts = report.value?.last_run_at;
    lastRefreshedAt.value = ts ? new Date(ts.endsWith('Z') ? ts : ts + 'Z') : null;
}

// Rerun this report's queries because a viewer opened the page, then swap the
// fresh data in underneath the already-painted dashboard.
//
// The server is the authority on whether this actually runs: it enforces the
// opt-in flag, view permission, a 5-minute floor between runs, and a
// single-flight claim, answering 200 with skipped=true when it declines. So the
// page can simply ask on every open — the local flag check below only avoids a
// pointless round trip for the reports that never opted in.
// Withheld dashboard, signed-in viewer, and either no result of their own or a
// last run that stopped on a missing sign-in (only a run names the connection
// to connect, and they may have connected since): run for them, once per page
// load -- a viewer whose run failed otherwise gets the explicit fallback state
// instead of a retry loop.
async function autoRunForViewer() {
    if (runJobs) {
        // The server runs only the charts without a fresh result of the
        // reader's (stale ones included): ask once per page load. A chart
        // showing the reader's own rows from before a refresh is not
        // "withheld" (it has rows), but it is out of date: ask for it too.
        const outOfDate = snapshotWithheld.value || staleQueryIds.value.size > 0;
        if (!outOfDate || !canRun.value || autoRunTried.value) return;
        autoRunTried.value = true;
        await handleRun('open');
        return;
    }
    if (!snapshotWithheld.value || !canRun.value || isRunning.value || autoRunTried.value) return;
    // An editor previewing someone else's version (collab01) runs it as
    // themselves once whenever a chart is withheld -- its newer charts have
    // no result of theirs yet, though older ones may.
    const needsRun = !hasOwnResult.value || (viewerRunNeedsConnect.value && dataSourceErrors.value.length === 0)
        || (props.source === 'draft' && withheldCharts.value.length > 0);
    if (!needsRun) return;
    autoRunTried.value = true;
    await handleRun();
}

// The owner refreshed the published rows (PublishedRefreshStatus): they
// changed together, so the page loads them anew -- and, as after a refresh
// on open, a reader whose own results it dropped runs again.
async function onPublishedRefreshed(at: string | null) {
    try {
        await loadVisualizationData(artifact.value?.id);
        deliverArtifactData();
        if (at) report.value.last_run_at = at;
        syncLastRefreshed();
        autoRunTried.value = false;
        await autoRunForViewer();
    } catch (e) {
        console.error('Reload after refresh failed:', e);
    }
}

async function refreshOnView() {
    if (!report.value?.refresh_on_view || !api.refreshOnView) return;

    isRefreshingOnView.value = true;
    try {
        const { data, error: rerunError } = await useMyFetch(api.refreshOnView, { method: 'POST' });
        const run = data.value as any;
        // Declined, failed, or nothing actually reran — leave the rendered data
        // alone. Reloading it would cost a round trip to redraw the same rows.
        // (A dashboard's refresh is all-or-nothing: it says "success".)
        const reran = props.source === 'dashboard' ? run?.status === 'success' : !!run?.steps_succeeded;
        if (rerunError.value || !run || run.skipped || !reran) return;

        await loadVisualizationData(artifact.value?.id);
        deliverArtifactData();
        report.value.last_run_at = run.last_run_at;
        syncLastRefreshed();
        // A refresh drops every reader's own results. A reader looking at a
        // withheld dashboard would be left with nothing of theirs: run again
        // for them, as on a first open (one more run, whatever ran before).
        autoRunTried.value = false;
        await autoRunForViewer();
    } catch (e) {
        // A failed refresh must never take down a dashboard that already
        // rendered — the viewer keeps the data the page loaded with.
        console.error('Refresh on view failed:', e);
    } finally {
        isRefreshingOnView.value = false;
    }
}

// An old /r/{conversation} link: since the data migration (phase 9) the
// dashboard it showed is a dashboard of its own; go there, keeping the link
// working (emails, bookmarks, pages that embed it). A conversation without
// one is served here as before.
async function forwardToDashboard(): Promise<boolean> {
    if (props.source !== 'report') return false;
    const { data, error } = await useMyFetch(`/r/${encodeURIComponent(props.id)}/dashboard`);
    const target = (data.value as any)?.dashboard_id;
    if (error.value || !target) return false;
    await navigateTo(`/d/${encodeURIComponent(target)}`, { replace: true });
    return true;
}

onMounted(async () => {
    if (await forwardToDashboard()) return;
    // Load report and artifact in parallel first (viewer identity alongside —
    // chat apps use it to gate rendering; public dashboards remain anonymous)
    // A dashboard's content is read after its answer (which names the
    // version on screen, or sends an unpublished one to its draft).
    if (props.source === 'report') {
        await Promise.all([
            loadReport(),
            loadArtifact(),
            fetchViewerContext()
        ]);
    } else {
        await Promise.all([loadReport(), fetchViewerContext()]);
        if (accessError.value || !dashboardMeta.value) return;
        await loadArtifact();
    }

    identityResolved.value = true;
    // Public reading is still allowed; BOW conversations always require identity.
    // Do not mount app code or fetch its query data behind the sign-in gate.
    if (requiresAppSignIn.value || accessError.value) return;
    // Download core libraries in parallel with data, only after the gate opens.
    ensureArtifactLibs(artifactPageLibs({ reactBuild: 'production', babel: false, pdf: false }).filter(u => !u.includes('echarts-')));
    if (props.source !== 'report') {
        initialQueries = { artifactId: undefined, promise: fetchQueriesWithSteps() };
    }

    // Load visualization data with artifact filter (if artifact exists)
    // This ensures we only fetch queries used by the artifact
    const artifactId = artifact.value?.id;
    await loadVisualizationData(artifactId);

    // Params: defaults from declarations; identity-scoped queries run as the
    // signed-in viewer BEFORE first paint so the dashboard opens on their
    // slice (per-viewer cached — revisits are cache hits). Anonymous viewers
    // render the shared/withheld state unchanged.
    initParamValues();
    if (viewerContext.value && queriesWithIdentityParams().length) {
        try { await runParamQueries(null, null, { identityOnly: true }); } catch { /* non-fatal */ }
    }
    window.addEventListener('message', handleArtifactParamsMessage);

    // Freeze the srcdoc seed so later param runs update via postMessage
    // without reloading the iframe.
    srcdocSeed.value = artifactDataPayload();

    // The iframe libraries were requested after identity, in parallel with the data
    // above; usually they are already here. Waiting before flipping the flags
    // keeps the Loading state up instead of an empty frame.
    if (artifact.value) {
        await whenArtifactLibsSettled(inlineableArtifactLibs(iframeOptions(artifact.value, srcdocSeed.value)));
    }

    // Mark data as ready - this triggers iframeSrcdoc to compute once with all data
    dataReady.value = true;
    reportLoaded.value = true;
    // Use the report's last_run_at timestamp (when data was actually refreshed)
    // syncLastRefreshed prefers the viewer's own per-user run timestamp when set.
    syncLastRefreshed();

    // Withheld dashboard, signed-in viewer, no result of their own yet: run
    // the queries for them instead of making them find a Run button — the
    // gate shows "Loading your data" while it's in flight. Fires once per
    // page load and only for first-time viewers; a viewer whose earlier run
    // failed gets the explicit fallback state instead of a retry loop.
    // Results are cached per viewer (step_user_results), so later opens
    // render immediately without re-running.
    if (runJobs && currentUser.value) await runJobs.attach();
    await autoRunForViewer();

    // "Changed by" on hover needs the changes; the panel reuses them.
    loadChanges();

    // Paint first, refresh second: the viewer sees the dashboard immediately and
    // fresh numbers replace the cached ones when the rerun lands, rather than
    // staring at a spinner for however long the queries take.
    await refreshOnView();
});
</script>
