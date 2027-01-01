<template>
    <!-- Custom per-agent emoji override takes precedence over the type icon. -->
    <span
        v-if="parsedIcon.kind === 'emoji'"
        :class="[computedClass, 'inline-flex items-center justify-center leading-none select-none']"
        :style="emojiStyle"
        role="img"
        aria-hidden="true"
    >{{ parsedIcon.value }}</span>
    <img v-else-if="effectiveType === 'bow'" src="/assets/logo-128.png" :class="computedClass" class="w-auto object-contain" alt="" />
    <UIcon v-else-if="effectiveType === 'custom_api'" name="heroicons-cog-6-tooth" :class="[computedClass, 'text-gray-500 dark:text-gray-400']" />
    <UIcon v-else-if="effectiveType === 'remote_ssh'" name="heroicons-command-line" :class="[computedClass, 'text-ink-muted']" />
    <UIcon v-else-if="effectiveType === 'remote_smb'" name="heroicons-folder-open" :class="[computedClass, 'text-ink-muted']" />
    <img v-else :src="imgSrc" :class="computedClass" class="w-auto" alt="" @error="handleError" />
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue';

// Props to accept the type of data source and class
const props = defineProps<{
    // Connection-level inputs: use these to draw ONE CONNECTION (a catalog tile,
    // a connection row, a table's source) where there is no agent to resolve.
    type?: string | null;
    // Optional catalog key for a known connector (e.g. "notion", "monday"). When
    // set, the provider's brand icon is preferred over the generic type icon.
    connectorKey?: string | null;
    // Optional per-agent custom icon override token ("emoji:<grapheme>" |
    // "preset:<key>"). When it resolves to an emoji it wins over everything
    // else; otherwise the default type/connector logic below applies.
    icon?: string | null;
    // AGENT-LEVEL input, and the one to prefer wherever the payload carries it:
    // the backend's already-resolved `icon_token`. It supersedes
    // type/connectorKey/icon, so every surface showing a given agent shows the
    // same icon instead of each deriving one from a different pair of fields
    // (see backend/app/schemas/agent_icon.py).
    iconToken?: string | null;
    class?: string;
}>();

const FALLBACK_ICON = '/data_sources_icons/document.png'

// The resolved agent token when the call site has one, else the raw override.
// Both use the same vocabulary, so one parser covers them. Unrecognised/future
// tokens resolve to 'none' and fall through to the default type icon, so nothing
// ever renders broken.
const activeToken = computed(() => props.iconToken || props.icon)
const parsedIcon = computed(() => parseAgentIcon(activeToken.value))

// A "type:<key>" override pins one of the agent's connection type/connector
// icons. We feed the key into BOTH the connector-brand and the type-asset
// resolution below (the connector map wins if the key is a known brand, e.g.
// "notion"; otherwise it resolves as a plain type asset, e.g. "snowflake").
const typeToken = computed(() => (parsedIcon.value.kind === 'type' ? parsedIcon.value.value : null))
const effectiveType = computed(() => typeToken.value ?? props.type)
const effectiveConnectorKey = computed(() => typeToken.value ?? props.connectorKey)

const normalizeType = (raw: string) => {
    // normalize to icon-friendly token: lowercase, underscores, strip numeric suffixes
    let t = String(raw || '').toLowerCase().trim()
    t = t.replace(/\s+/g, '_').replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '')
    // common case: "postgresql-1" / "snowflake-2" etc
    t = t.replace(/_\d+$/g, '')

    // aliases
    if (t === 'sharepoint_onprem') t = 'sharepoint'
    if (t === 'sharepoint_onprem_lists') t = 'sharepoint_lists'
    if (t === 'exchange_onprem') t = 'outlook_mail'
    if (t === 'jira_dc') t = 'jira'
    if (t === 'postgres' || t === 'postgresql_multi') t = 'postgresql'
    if (t === 'sqlserver' || t === 'sql_server') t = 'mssql'
    if (t === 'awsathena') t = 'aws_athena'
    if (t === 'athena') t = 'aws_athena'
    if (t === 'redshift') t = 'aws_redshift'
    if (t === 'fabric' || t === 'microsoft_fabric') t = 'ms_fabric'
    if (t === 'qlik_sense' || t === 'qlik_sense_onprem') t = 'qlik'
    if (t === 'hana' || t === 'saphana') t = 'sap_hana'
    if (t === 'ibm_db2' || t === 'db2_luw' || t === 'db2_zos') t = 'db2'
    if (t === 'as400' || t === 'iseries' || t === 'db2_for_i' || t === 'ibm_i') t = 'ibmi'
    if (t === 'datasphere') t = 'sap_datasphere'
    if (t === 'sccm' || t === 'configmgr' || t === 'memcm') t = 'mecm'
    // SAP BusinessObjects and BW reuse the generic SAP logo (sap_datasphere.png).
    if (t === 'businessobjects' || t === 'business_objects' || t === 'bobj' || t === 'sap_bo') t = 'sap_datasphere'
    if (t === 'sap_bw' || t === 'bw' || t === 'sap_bw_xmla' || t === 'bw4hana') t = 'sap_datasphere'
    // SAP Business One has no mark of its own; it carries the SAP logo too.
    if (t === 'sap_business_one' || t === 'sap_b1' || t === 'sapb1' || t === 'business_one') t = 'sap_datasphere'

    return t
}

// Brand icons for known connector catalog keys. Explicit filename per key — the
// assets live under /data_sources_icons with mixed extensions, and the catalog
// key isn't always the filename (e.g. atlassian → jira).
const CONNECTOR_ICON_FILE: Record<string, string> = {
    netapp_ontap: 'netapp_ontap.png',
    monday: 'monday.svg',
    notion: 'notion.png',
    atlassian: 'jira.png',
    linear: 'linear.png',
    sentry: 'sentry.png',
    fathom: 'fathom.png',
    microsoft_learn: 'microsoft.svg',
    github: 'github.svg',
    gitlab: 'gitlab.svg',
    bitbucket: 'bitbucket.svg',
    gmail: 'gmail.png',
    google_drive: 'google_drive.png',
    x: 'x.svg',
    hubspot: 'hubspot.png',
    airtable: 'airtable.svg',
    clickup: 'clickup.svg',
    miro: 'miro.svg',
    attio: 'attio.svg',
    pylon: 'pylon.svg',
    granola: 'granola.svg',
    grafana: 'grafana.svg',
    supabase: 'supabase.svg',
    postman: 'postman.svg',
    parallel_search: 'parallel_search.svg',
    context7: 'context7.svg',
    deepwiki: 'deepwiki.svg',
    asana: 'asana.svg',
    box: 'box.svg',
    dropbox: 'dropbox.svg',
    zoom: 'zoom.svg',
    docusign: 'docusign.svg',
    google_calendar: 'google_calendar.svg',
    stripe: 'stripe.svg',
    datadog: 'datadog.png',
    cloudflare: 'cloudflare.svg',
    zapier: 'zapier.svg',
    tavily: 'tavily.png',
    exa: 'exa.png',
    aws_knowledge: 'aws_knowledge.svg',
    hugging_face: 'hugging_face.svg',
    google_sheets: 'google_sheets.svg',
    google_docs: 'google_docs.svg',
    google_slides: 'google_slides.svg',
    azure_devops: 'azure_devops.svg',
};

// Computed property to generate the icon path
const iconPath = computed(() => {
    // Prefer the provider brand icon for known catalog connectors (even though
    // the underlying connection type is just "mcp").
    const ck = effectiveConnectorKey.value ? normalizeType(effectiveConnectorKey.value) : '';
    if (ck && CONNECTOR_ICON_FILE[ck]) {
        return `/data_sources_icons/${CONNECTOR_ICON_FILE[ck]}`;
    }
    if (!effectiveType.value) {
        return FALLBACK_ICON;
    }
    const t = normalizeType(effectiveType.value);

    // Explicit brand icons for data-source types whose asset is an SVG (the
    // default resolver below only tries `<type>.png`).
    const TYPE_ICON_FILE: Record<string, string> = {
        brocade: 'brocade.png',
        csv: 'csv.png',
        gmail_mail: 'gmail.png',
        outlook_mail: 'outlook_mail.svg',
        confluence_dc: 'confluence_dc.svg',
        freshdesk: 'freshdesk.svg',
        intune: 'intune.png',
        elasticsearch: 'elasticsearch.svg',
        s3: 's3.svg',
        gcs: 'gcs.svg',
        azure_blob: 'azure_blob.svg',
        iceberg: 'iceberg.svg',
        dynamodb: 'dynamodb.svg',
        cosmosdb: 'cosmosdb.svg',
        couchbase: 'couchbase.svg',
        cassandra: 'cassandra.svg',
        dremio: 'dremio.svg',
        hive: 'hive.svg',
        azure_cost: 'azure_cost.svg',
        vcenter: 'vcenter.svg',
        solarwinds: 'solarwinds.svg',
        xplg: 'xplg.svg',
        // Code connections reuse the provider brand assets.
        github_repo: 'github.svg',
        gitlab_repo: 'gitlab.svg',
        // Native GitLab connector (instance-level tools).
        gitlab: 'gitlab.svg',
        bitbucket_repo: 'bitbucket.svg',
        // Same brand asset as the monday MCP preset (CONNECTOR_ICON_FILE above).
        monday: 'monday.svg',
    };
    if (TYPE_ICON_FILE[t]) {
        return `/data_sources_icons/${TYPE_ICON_FILE[t]}`;
    }

    // Prefer tool/resource icons when available (stored under /icons)
    const toolIconTypes = new Set(['dbt', 'lookml', 'markdown', 'resource', 'tableau', 'dataform', 'mcp', 'custom_api']);
    if (toolIconTypes.has(t)) {
        return `/icons/${t}.png`;
    }

    // Fallback to data source icons set
    return `/data_sources_icons/${t}.png`;
});

const imgSrc = ref(iconPath.value)
watch(iconPath, (next) => {
    imgSrc.value = next
})

const handleError = () => {
    // Avoid infinite loop if fallback is also missing
    if (imgSrc.value !== FALLBACK_ICON) {
        imgSrc.value = FALLBACK_ICON
    }
}

// Combine the passed class with any other classes you might want
const computedClass = computed(() => {
    return props.class ? props.class : '';
});

// Emoji is text, so the width/height utility classes (e.g. `h-4 w-4`) that size
// the <img> don't size the glyph. Derive a font-size from the class so the emoji
// visually fills the same box. We read the largest h-*/w-* utility present.
const emojiStyle = computed(() => {
    const cls = props.class || ''
    // Match h-4 / w-3.5 / h-[18px] etc.
    let px = 16 // default ~ h-4
    const bracket = cls.match(/[hw]-\[(\d+)px\]/)
    if (bracket) {
        px = parseInt(bracket[1], 10)
    } else {
        const rem = cls.match(/[hw]-(\d+(?:\.\d+)?)/)
        if (rem) {
            // Tailwind spacing scale: unit * 0.25rem = unit * 4px
            px = parseFloat(rem[1]) * 4
        }
    }
    // Slightly shrink so the glyph sits inside the box rather than overflowing.
    const size = Math.max(8, Math.round(px * 0.95))
    return { fontSize: `${size}px`, lineHeight: '1' }
})
</script>
