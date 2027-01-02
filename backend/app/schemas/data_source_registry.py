from __future__ import annotations

import importlib.util
from typing import Dict, List, Optional, Type

from pydantic import BaseModel

from app.schemas.data_sources.remote_server import (
    RemoteSSHConfig, RemoteSMBConfig, SSHKeyCredentials, SSHPasswordCredentials,
    RemoteKerberosCredentials, SMBPasswordCredentials,
)

# Import provider Config/Credentials from the provider module
from app.schemas.data_sources.cloud_storage import (
    AzureBlobAccountKeyCredentials,
    AzureBlobConfig,
    AzureBlobConnectionStringCredentials,
    AzureBlobDefaultCredentials,
    AzureBlobSasCredentials,
    AzureBlobServicePrincipalCredentials,
    GCSConfig,
    GCSDefaultCredentials,
    GCSServiceAccountCredentials,
)
from app.schemas.data_sources.nosql import (
    CassandraConfig,
    CassandraCredentials,
    CosmosDBConfig,
    CosmosDBDefaultCredentials,
    CosmosDBKeyCredentials,
    CosmosDBServicePrincipalCredentials,
    CouchbaseConfig,
    CouchbaseCredentials,
    DynamoDBConfig,
)
from app.schemas.data_sources.lakehouse import (
    DremioConfig,
    DremioPasswordCredentials,
    DremioTokenCredentials,
    HiveConfig,
    HiveLdapCredentials,
    HiveNoAuthCredentials,
    IcebergAwsDefaultCredentials,
    IcebergAwsKeyCredentials,
    IcebergBearerCredentials,
    IcebergConfig,
    IcebergNoAuthCredentials,
    IcebergOAuthCredentials,
)
from app.schemas.data_sources.configs import (
    # Configs
    PostgreSQLConfig,
    PostgreSQLMultiConfig,
    BrocadeConfig,
    BrocadeCredentials,
    SharePointOnpremConfig,
    SharePointOnpremListsConfig,
    SharePointOnpremNtlmCredentials,
    DocumentumConfig,
    DocumentumUserPassCredentials,
    DocumentumOtdsClientCredentials,
    DocumentumImpersonationCredentials,
    OAuthDelegatedCredentials as _DocumentumOAuthCredentials,
    KmsLighthouseConfig,
    KmsLighthouseUserPassCredentials,
    KmsLighthouseSecretKeyCredentials,
    KmsLighthouseTokenCredentials,
    ConfluenceDcConfig,
    ConfluenceDcTokenCredentials,
    ConfluenceDcUserPassCredentials,
    FreshdeskConfig,
    FreshdeskCredentials,
    JiraDcConfig,
    JiraDcTokenCredentials,
    JiraDcUserPassCredentials,
    TeamcenterConfig,
    TeamcenterUserPassCredentials,
    TeamcenterKerberosCredentials,
    TeamcenterKerberosDelegatedCredentials,
    SolidworksPdmConfig,
    SolidworksPdmCredentials,
    SharePointOnpremKerberosCredentials,
    ExchangeOnpremConfig,
    ExchangeOnpremNtlmCredentials,
    ExchangeOnpremKerberosCredentials,
    SQLiteConfig,
    OracleConfig,
    SapHanaConfig,
    Db2Config,
    IbmiConfig,
    SapDatasphereConfig,
    BusinessObjectsConfig,
    CognosConfig,
    SapBwXmlaConfig,
    SnowflakeConfig,
    BigQueryConfig,
    NetSuiteConfig,
    SQLConfig,
    MssqlConfig,
    MssqlKerberosCredentials,
    MssqlKerberosDelegatedCredentials,
    TrinoConfig,
    StarburstConfig,
    AWSCostConfig,
    AWSAthenaConfig,
    # AWS CloudWatch
    AWSCloudWatchConfig,
    AWSCloudWatchKeyCredentials,
    AWSCloudWatchRoleCredentials,
    AWSCloudWatchDefaultCredentials,
    VerticaConfig,
    AwsRedshiftConfig,
    TableauConfig,
    SalesforceConfig,
    MondayConfig,
    NetAppOntapConfig,
    F5BigIpConfig, F5BigIpCredentials,
    CheckPointConfig, CheckPointUserPassCredentials, CheckPointApiKeyCredentials,
    DellOmeConfig, DellOmeCredentials,
    HpeOneViewConfig, HpeOneViewCredentials,
    CiscoApicConfig, CiscoApicCertificateCredentials, CiscoApicPasswordCredentials,
    NetAppOntapCredentials,
    ServiceNowConfig,
    ZabbixConfig,
    CrowdStrikeConfig,
    CrowdStrikeApiClientCredentials,
    KubernetesConfig,
    KubernetesAccessFileCredentials,
    ZabbixTokenCredentials,
    ZabbixUserPassCredentials,
    AppDynamicsConfig,
    AppDynamicsUserPassCredentials,
    SolarWindsConfig,
    SolarWindsUserPassCredentials,
    XplgConfig,
    XplgNoAuthCredentials,
    XplgUserPassCredentials,
    AriaOperationsConfig,
    AriaOperationsUserPassCredentials,
    VCenterConfig,
    VCenterUserPassCredentials,
    SpectrumConfig,
    SpectrumUserPassCredentials,
    SpectrumTokenCredentials,
    AppDynamicsApiClientCredentials,
    ElasticsearchConfig,
    ElasticsearchApiKeyCredentials,
    ElasticsearchCredentials,
    ElasticsearchNoAuthCredentials,
    SplunkConfig,
    SplunkTokenCredentials,
    SplunkUserPassCredentials,
    ClickhouseConfig,
    PinotConfig,
    DruidConfig,
    DruidTokenCredentials,
    DruidBasicTokenCredentials,
    MongoDBConfig,
    Neo4jConfig,
    OpenSearchConfig,
    OpenSearchCredentials,
    OpenSearchNoAuthCredentials,
    PostHogConfig,
    # Prometheus
    PrometheusConfig,
    PrometheusNoAuthCredentials,
    PrometheusBasicCredentials,
    PrometheusBearerCredentials,
    # Loki
    LokiConfig,
    LokiNoAuthCredentials,
    LokiBasicCredentials,
    LokiBearerCredentials,
    # Jaeger
    JaegerConfig,
    JaegerNoAuthCredentials,
    JaegerBasicCredentials,
    JaegerBearerCredentials,
    # Tempo
    TempoConfig,
    TempoNoAuthCredentials,
    TempoBasicCredentials,
    TempoBearerCredentials,
    # Microsoft Intune
    IntuneConfig,
    IntuneCredentials,
    # DuckDB
    DuckDBConfig,
    DuckDBNoAuthCredentials,
    DuckDBAwsCredentials,
    DuckDBGcpCredentials,
    DuckDBAzureCredentials,
    # Azure Data Explorer
    AzureDataExplorerConfig,
    AzureDataExplorerCredentials,
    # Azure Cost Management
    AzureCostConfig,
    AzureCostServicePrincipalCredentials,
    AzureCostDefaultCredentials,
    # Databricks SQL
    DatabricksSqlConfig,
    DatabricksSqlCredentials,
    # Spark Connect
    SparkConnectConfig,
    SparkConnectCredentials,
    SparkConnectNoAuthCredentials,
    # Power BI
    PowerBIConfig,
    PowerBICredentials,
    # Power BI Report Server (on-prem)
    PowerBIReportServerConfig,
    PowerBIReportServerCredentials,
    # Network Directory (local / mounted file share)
    NetworkDirConfig,
    NetworkDirCredentials,
    GitRepoConfig,
    GitTokenCredentials,
    BitbucketTokenCredentials,
    GitLabConfig,
    GitLabOAuthAppCredentials,
    GitLabTokenCredentials,
    GitPublicCredentials,
    # Amazon S3
    S3Config,
    S3KeyCredentials,
    S3RoleCredentials,
    S3DefaultCredentials,
    # QVD Files
    PBIXConfig,
    PBIXCredentials,
    QVDConfig,
    QVDCredentials,
    # CSV Files
    CSVConfig,
    CSVCredentials,
    # Qlik Sense (live connector)
    QlikSenseConfig,
    QlikSenseApiKeyCredentials,
    QlikSenseOAuthM2MCredentials,
    # Qlik Sense Enterprise on Windows (on-prem)
    QlikSenseOnPremConfig,
    QlikSenseOnPremCertCredentials,
    # Microsoft Fabric
    MSFabricConfig,
    MSFabricCredentials,
    # SharePoint / OneDrive / Google Drive (file connectors)
    SharePointConfig,
    SharePointCredentials,
    SharePointListsConfig,
    SharePointListsCredentials,
    OneDriveConfig,
    OneDriveCredentials,
    OneNoteConfig,
    OneNoteCredentials,
    OutlookMailConfig,
    TeamsMessagesConfig,
    GoogleDriveConfig,
    GoogleDriveCredentials,
    GoogleDriveServiceAccountCredentials,
    GmailConfig,
    GmailCredentials,
    # Slack
    SlackMessagesConfig,
    SlackCredentials,
    # Sybase SQL Anywhere
    SybaseConfig,
    # Teradata
    TeradataConfig,
    TeradataCredentials,
    # Timbr
    TimbrConfig,
    TimbrTokenCredentials,
    TimbrA2AConfig,
    TimbrA2ATokenCredentials,
    # Sisense
    SisenseConfig,
    SisenseCredentials,
    PriorityErpConfig,
    PriorityErpPatCredentials,
    PriorityErpBasicCredentials,
    SapBusinessOneConfig,
    SapBusinessOneUserPassCredentials,
    SapBusinessOneTechnicalUserCredentials,
    # Workday
    WorkdayConfig,
    WorkdayRefreshTokenCredentials,
    WorkdayJwtCredentials,
    WorkdayIsuBasicCredentials,
    # Sage Intacct
    SageIntacctConfig,
    SageIntacctOAuthCredentials,
    SageIntacctSenderCredentials,
    # Microsoft Configuration Manager (SCCM / MECM)
    MecmConfig,
    MecmNtlmCredentials,
    MecmKerberosCredentials,
    # Oracle BI (OBIEE / OAS / OAC)
    OracleBIConfig,
    OracleBICredentials,
    # Infor OLAP (Infor d/EPM OLAP — XMLA)
    InforOlapConfig,
    InforOlapCredentials,
    InforOlapIonCredentials,
    # Infor EPM (Application Engine REST API)
    InforEpmConfig,
    InforEpmIonCredentials,
    InforEpmServiceAccountCredentials,
    InforEpmTokenCredentials,
    # Microsoft Analysis Services (SSAS — XMLA)
    AnalysisServicesConfig,
    AnalysisServicesCredentials,
    # Credentials
    PostgreSQLCredentials,
    SQLiteCredentials,
    OracleCredentials,
    SapHanaCredentials,
    Db2Credentials,
    IbmiCredentials,
    SapDatasphereCredentials,
    BusinessObjectsCredentials,
    BusinessObjectsTrustedCredentials,
    CognosCredentials,
    CognosApiKeyCredentials,
    CognosWindowsCredentials,
    CognosKerberosCredentials,
    SapBwXmlaCredentials,
    SnowflakeCredentials,
    SnowflakeKeypairCredentials,
    BigQueryCredentials,
    BigQueryDefaultCredentials,
    NetSuiteCredentials,
    SQLCredentials,
    TrinoCredentials,
    TrinoTokenCredentials,
    TrinoKerberosPasswordCredentials,
    TrinoKerberosCredentials,
    TrinoKerberosDelegatedCredentials,
    AWSCostCredentials,
    AWSAthenaCredentials,
    AWSAthenaDefaultCredentials,
    VerticaCredentials,
    AwsRedshiftUserPassCredentials,
    AwsRedshiftIAMCredentials,
    AwsRedshiftAssumeRoleCredentials,
    TableauPATCredentials,
    TableauConnectedAppCredentials,
    SalesforceCredentials,
    SalesforceJWTCredentials,
    SalesforceClientCredentials,
    MondayApiTokenCredentials,
    ServiceNowCredentials,
    MongoDBCredentials,
    Neo4jCredentials,
    Neo4jBearerCredentials,
    Neo4jNoAuthCredentials,
    Neo4jImpersonationCredentials,
    Neo4jKerberosCredentials,
    Neo4jKerberosDelegatedCredentials,
    PostHogCredentials,
    # MCP
    MCPConfig,
    MCPNoAuthCredentials,
    MCPBearerCredentials,
    MCPBasicCredentials,
    MCPOAuthAppCredentials,
    # Custom API
    CustomAPIConfig,
    CustomAPINoAuthCredentials,
    CustomAPIBearerCredentials,
    CustomAPIBasicCredentials,
    CustomAPIKeyCredentials,
    CustomAPIOAuthAppCredentials,
    # Browser
    BrowserConfig,
    BrowserNoAuthCredentials,
    # OAuth Delegated
    OAuthDelegatedCredentials,
)

from app.settings.config import settings
from app.settings.environments import DEVELOPMENT_ENVIRONMENTS


class AuthVariant(BaseModel):
    title: str
    schema: Type[BaseModel]
    scopes: list[str] = ["system", "user"]  # which contexts this auth is allowed in
    # An overlay variant does not stand alone: at resolve time its (user)
    # credentials are merged OVER the connection's system credentials instead of
    # replacing them. This is how per-user auth works for sources whose shared
    # secret is heavy or admin-equivalent (a Qlik client certificate): the admin
    # keeps the secret on the connection, the user contributes only their
    # identity fields. Only meaningful on user-scoped variants.
    overlay: bool = False
    # Override the entry's `catalog_ownership` when a connection uses this
    # variant. Lets one connector offer both a per-user mode (each user signs
    # in) and a shared mode (one service identity, one admin-side catalog) —
    # e.g. Google Drive via user OAuth vs. a service account.
    catalog_ownership: Optional[str] = None
    # "email": the connection holds one secret that can act as any account,
    # and each member acts as the account with their own BOW login email. A
    # connection saved with this variant is per-user by construction (no
    # shared identity exists) and no member ever signs in or stores a
    # credential: see app/services/member_login_identity.py.
    member_identity: Optional[str] = None
    # One line of help shown under the auth selector when this variant is
    # picked — for variants whose setup happens outside the form. English
    # default; the frontend prefers the locale catalog key
    # `data.authDescriptions.<type>.<auth>` when it exists.
    description: Optional[str] = None
    # Name of a boolean on `bow_config.security` that must be true for this
    # variant to be offered or used. For variants that borrow the deployment's
    # own identity instead of a credential the admin supplies: only the
    # operator can opt in. None = always available.
    requires_security_flag: Optional[str] = None

    class Config:
        arbitrary_types_allowed = True


class AuthOptions(BaseModel):
    """Auth options per provider.

    - default: the default auth name for UX
    - by_auth: mapping of auth name -> Pydantic credentials schema class
    """

    default: str
    by_auth: Dict[str, AuthVariant]
    # When the admin switches auth method, drop the stored fields that belong
    # only to the method being left (see `credentials_after_auth_switch`).
    # Needed wherever two methods would contradict each other if both were
    # present in the saved credentials. Opt-in per connector.
    exclusive_methods: bool = False

    class Config:
        arbitrary_types_allowed = True


class SetupStep(BaseModel):
    """One step of a connector's setup guide, rendered by the connect form above
    the fields (numbered, with a copy button on `code`). For sources whose
    credentials must be *produced* on the remote system first (a Kubernetes
    service-account token, an API key minted in an admin UI) rather than
    typed from memory (host/port/user/password).

    `title`/`body` are English defaults; the frontend prefers the locale
    catalog key `data.setupGuides.<type>.<n>.{title,body}` when it exists.
    `code` is never localized.
    """

    title: str
    body: str = ""
    code: Optional[str] = None
    language: str = "bash"


SETUP_GUIDE_REDIRECT_URI = "{oauth_redirect_uri}"
SETUP_GUIDE_TEAMCENTER_SSO_CALLBACK = "{teamcenter_sso_callback}"


def resolve_setup_guide(steps: list[SetupStep] | None) -> list[dict] | None:
    if not steps:
        return None
    from app.core.base_url import connection_oauth_redirect_uri, teamcenter_sso_callback_uri
    redirect_uri = connection_oauth_redirect_uri()
    tcss_callback = teamcenter_sso_callback_uri()
    return [
        {**s.model_dump(), "code": s.code.replace(SETUP_GUIDE_REDIRECT_URI, redirect_uri)
         .replace(SETUP_GUIDE_TEAMCENTER_SSO_CALLBACK, tcss_callback) if s.code else s.code}
        for s in steps
    ]


class DataSourceRegistryEntry(BaseModel):
    type: str
    title: str
    description: str
    # Optional numbered setup guide shown above the connect form (see SetupStep).
    setup_guide: Optional[List[SetupStep]] = None
    status: str = "active"
    version: str = "1.0.0"
    # Deprecated entries stay resolvable (existing connections keep working) but
    # are hidden from the new-connection catalog. Used to steer new connections
    # to a replacement (e.g. native google_drive → the Google Drive MCP preset).
    deprecated: bool = False
    config_schema: Type[BaseModel]
    credentials_auth: AuthOptions
    # Optional explicit client path; if None, fallback to dynamic resolution
    client_path: Optional[str] = None
    dev_only: bool = False
    # Optional Python module the client needs but we don't ship (e.g. a driver
    # whose license forbids redistribution). When it isn't importable the entry
    # is hidden from the new-connection catalog; existing connections still
    # resolve and surface the client's own "install the driver" error.
    requires_module: Optional[str] = None
    # Legacy flag — derived from `data_shape != "tables"`. Kept for backwards
    # compatibility with callers reading `client.is_document_based`. New code
    # should branch on `data_shape` directly.
    is_document_based: bool = False
    # License tier required to use this data source (e.g., "enterprise")
    requires_license: Optional[str] = None
    # Whether this entry is a traditional data source connection (vs a tool provider like MCP/Custom API)
    is_connection: bool = True

    # ── Connection-shape axes ───────────────────────────────────────────────
    #
    # `data_shape` describes what the agent sees at runtime. Determines copy
    # ("Found N files" vs "Found N tables" vs "N tools available"), how the
    # planner refers to it, and how the agent prompt is templated.
    #
    # `catalog_ownership` describes where the catalog comes from. Critical
    # because per-user-owned catalogs (OneDrive, personal Drive) have NO
    # admin-side catalog — each user's catalog is fully independent, not a
    # filtered subset of an admin universe. The indexing pipeline and UX
    # branch on this.
    #
    #   shared    → admin connection has a single catalog of truth; user
    #               overlays are ACL-filtered subsets (Postgres, SharePoint
    #               site, Power BI with RLS).
    #   per_user  → each user's catalog is independent and primary; admin
    #               connection has no catalog (OneDrive, personal Drive,
    #               personal Notion).
    #   none      → no catalog at all; runtime tool calls only (MCP, REST).
    #
    # `ui_form` selects the admin-side create form on the frontend. Decoupled
    # from data_shape and catalog_ownership so e.g. OneDrive can be a
    # per-user files catalog AND use the lean Integration form.
    data_shape: str = "tables"          # tables | files | objects | tools
    catalog_ownership: str = "shared"   # shared | per_user | none
    ui_form: str = "data_source"        # data_source | integration | mcp | custom_api

    # A source whose content is each person's own when they sign in themselves
    # (a mailbox on a mail server), but which uses the regular connection form
    # rather than the sign-in integration form. With per-user authentication it
    # is a connector — offered in the prompt box, never picked by Auto, always
    # run as that person; with a shared account it is an agent like any curated
    # source. See app/services/data_source_kind.py.
    personal_connector: bool = False

    # With per-user authentication, the connection holds no shared account:
    # every member signs in with their own identity, so the connect form hides
    # the system credentials and Test connection checks only that the server
    # answers and asks for a sign-in. The server-side index (when the connector
    # has one) then has no identity to read with and stays empty.
    user_auth_without_system_credentials: bool = False

    # Optional (singular, plural) noun override for catalog items when the
    # data_shape default reads wrong — e.g. Power BI catalogs semantic-model
    # tables (not database tables) and mail connectors catalog messages (not
    # files). Falls back to the shape-level noun (see SHAPE_NOUNS).
    catalog_nouns: Optional[tuple] = None

    # ── UI grouping ─────────────────────────────────────────────────────────
    # `category` buckets the entry in the add-connection modal. Purely
    # presentational — it groups tiles by *what the source is* (a domain), not
    # by *how it connects* (transport). MCP-backed presets are spread across
    # these same domain buckets and flagged with an "MCP" badge instead of
    # living in a transport-named category. The generic escape hatches (raw
    # `mcp` and `custom_api`) use `custom`, which the frontend pins to a frozen
    # footer rather than rendering as a scrollable category.
    #
    #   databases → operational DBs + warehouses (Postgres, Snowflake, …)
    #   bi        → BI / semantic-layer / report tools (Tableau, Power BI, …)
    #   infra     → observability / monitoring / cost (Splunk, Prometheus, …)
    #   services  → SaaS apps (Salesforce, ServiceNow, NetSuite, …)
    #   files     → file & object stores (SharePoint, Drive, CSV, …)
    #   custom    → generic escape hatches (raw MCP, Custom API) → footer
    category: str = "databases"

    class Config:
        arbitrary_types_allowed = True


class McpAuthDefaults(BaseModel):
    """Provider OAuth constants for an `oauth_app` preset.

    authorize_url / token_url / scopes / audience are invariant per provider
    (a property of X, GitHub, Google — not of the deployment). Only the admin's
    client_id/client_secret vary per deployment. The catalog surfaces these so
    the connect form pre-fills them (still editable) instead of asking the admin
    to hand-type constants — matching how the native connectors (Google Drive)
    hardcode their endpoints.
    """
    authorize_url: Optional[str] = None
    token_url: Optional[str] = None
    scopes: Optional[str] = None
    audience: Optional[str] = None
    # How the token endpoint authenticates the client on code-exchange/refresh:
    #   client_secret_post  — client_id/client_secret in the form body (default,
    #                          Microsoft/Google)
    #   client_secret_basic — HTTP Basic auth header (X requires this for
    #                          confidential clients; the secret must NOT also be
    #                          in the body)
    #   none                — public client, no secret (DCR/PKCE-only)
    # None → treated as client_secret_post by the token exchange.
    token_endpoint_auth_method: Optional[str] = None


class McpPreset(BaseModel):
    """A named, ready-to-connect MCP server preset (e.g. Notion, Linear).

    All presets resolve to `type="mcp"` — they are named *instances* of the mcp
    type, not types of their own (the MCP runtime, DCR, and OAuth all gate on
    `connection.type == "mcp"`). They differ only by `server_url`, default
    `auth`, and `key`/`icon` (the provider brand). `auth="oauth"` means per-user
    OAuth via Dynamic Client Registration (no admin setup); `oauth_app` needs a
    registered client; `bearer` takes a per-user token/PAT.
    """
    key: str
    title: str
    server_url: str
    transport: str = "streamable_http"   # streamable_http | sse
    auth: str = "oauth"                   # oauth(DCR) | oauth_app | bearer | basic | none
    description: str = ""
    # UI grouping bucket — same vocabulary as DataSourceRegistryEntry.category.
    # Presets are branded MCP servers, so they slot into a domain category
    # (services, infra, files, …) and render with an "MCP" badge — not into a
    # transport-named "MCP" category.
    category: str = "services"
    # Which auth modes the connect form offers for this tile, in form-vocabulary
    # (none | bearer | api_key | basic | dcr | oauth_app). None → offer all (the generic
    # / arbitrary-URL case). E.g. X excludes `dcr` (its server has no DCR).
    allowed_auth: Optional[List[str]] = None
    # Provider OAuth constants to pre-fill when `oauth_app` is chosen. None for
    # DCR/bearer presets (DCR discovers endpoints; bearer needs none).
    oauth_defaults: Optional[McpAuthDefaults] = None
    # A few representative tool names for the connect form to preview before the
    # live catalog is discovered. Illustrative only — the real, callable tool set
    # (with schemas) is discovered per-connection via refresh_tools. None → the
    # form shows a "discovered after connecting" placeholder instead.
    sample_tools: Optional[List[str]] = None
    setup_guide: list[SetupStep] | None = None


def _is_dev_environment() -> bool:
    try:
        if getattr(settings, "TESTING", False):
            return True
        env = (settings.ENVIRONMENT or "").lower()
    except Exception:
        return False
    return env in DEVELOPMENT_ENVIRONMENTS


def _entry_visible(entry: DataSourceRegistryEntry) -> bool:
    if entry.requires_module and importlib.util.find_spec(entry.requires_module) is None:
        return False
    if not entry.dev_only:
        return True
    return _is_dev_environment()


# Step 2 of the Kubernetes setup guide. Identical to
# tools/kubernetes/print_access_file.sh — keep the two in sync (a unit test pins it).
# tools/kubernetes/rbac.yaml, verbatim — step 1 of the Kubernetes setup guide
# shows the admin the exact manifest they are about to apply (a cluster-wide
# read-only role deserves to be read before it is granted) instead of pointing
# at a remote file. Pinned to the file by a unit test.
KUBERNETES_RBAC_MANIFEST = r"""# BOW — Kubernetes connector access.
#
# Creates a service account with CLUSTER-WIDE READ-ONLY access (cluster-admin
# minus the write verbs) and a long-lived token Secret. One wildcard rule, so
# every built-in kind, every CRD group and every aggregated API
# (metrics-server) is covered without editing this file when the cluster
# gains an operator.
#
# NOTE: RBAC has no "everything except" syntax, so this role can read Secrets
# with kubectl. The connector itself never reads them (no secrets table, the
# escape hatch refuses secrets paths, configmap values are hidden), but treat
# the token like a database superuser password: it is encrypted at rest and
# rotated by deleting the Secret below.
#
#   kubectl apply -f rbac.yaml
#   bash print_access_file.sh > access.yaml   # paste into the connect form
apiVersion: v1
kind: Namespace
metadata:
  name: bagofwords
---
apiVersion: v1
kind: ServiceAccount
metadata:
  name: bagofwords-reader
  namespace: bagofwords
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRole
metadata:
  name: bagofwords-cluster-reader
rules:
  - apiGroups: ["*"]
    resources: ["*"]
    verbs: ["get", "list", "watch"]
  - nonResourceURLs: ["*"]
    verbs: ["get"]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata:
  name: bagofwords-cluster-reader
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: ClusterRole
  name: bagofwords-cluster-reader
subjects:
  - kind: ServiceAccount
    name: bagofwords-reader
    namespace: bagofwords
---
apiVersion: v1
kind: Secret
metadata:
  name: bagofwords-reader-token
  namespace: bagofwords
  annotations:
    kubernetes.io/service-account.name: bagofwords-reader
type: kubernetes.io/service-account-token
"""

KUBERNETES_PRINT_ACCESS_FILE_SCRIPT = r"""#!/usr/bin/env bash
# Prints the BOW cluster access file for the bagofwords-reader service account.
set -euo pipefail
NS="${BOW_NAMESPACE:-bagofwords}"; SECRET="${BOW_SECRET:-bagofwords-reader-token}"
TOKEN=""
for _ in $(seq 1 30); do
  TOKEN="$(kubectl -n "$NS" get secret "$SECRET" -o jsonpath='{.data.token}' 2>/dev/null | base64 -d || true)"
  [ -n "$TOKEN" ] && break; sleep 1
done
[ -n "$TOKEN" ] || { echo "no token in secret $NS/$SECRET yet — apply rbac.yaml first" >&2; exit 1; }
CA="$(kubectl -n "$NS" get secret "$SECRET" -o jsonpath='{.data.ca\.crt}')"
SERVER="$(kubectl config view --minify --raw -o jsonpath='{.clusters[0].cluster.server}')"
cat <<EOF
apiVersion: v1
kind: Config
clusters:
- name: bagofwords
  cluster:
    server: ${SERVER}
    certificate-authority-data: ${CA}
users:
- name: bagofwords-reader
  user:
    token: ${TOKEN}
contexts:
- name: bagofwords
  context: {cluster: bagofwords, user: bagofwords-reader}
current-context: bagofwords
EOF
"""


# Central registry for data sources

def _trino_auth_options() -> AuthOptions:
    """Sign-in methods shared by the ``trino`` and ``starburst`` entries.

    The methods are exclusive: a login, a token and a Kerberos identity cannot
    all be meant at once, so switching method drops the fields of the one left
    behind (a saved password must not ride along with a Kerberos sign-in).
    """
    return AuthOptions(default="userpass", exclusive_methods=True, by_auth={
        "userpass": AuthVariant(title="Username / Password", schema=TrinoCredentials, scopes=["system", "user"]),
        "token": AuthVariant(title="Access token (JWT)", schema=TrinoTokenCredentials, scopes=["system", "user"]),
        # Kerberos with a typed principal and password: a shared account for
        # the connection, or each person's own login under "Require user
        # authentication". Needs only krb5.conf on the server.
        "kerberos_password": AuthVariant(
            title="Kerberos (principal and password)",
            schema=TrinoKerberosPasswordCredentials,
            scopes=["system", "user"],
            description="Signs in to the Kerberos realm with this principal and password and presents the ticket to the coordinator. The BOW server needs a krb5.conf for the realm.",
        ),
        # BOW's own Kerberos identity (keytab / default cache); system scope only.
        "kerberos": AuthVariant(
            title="Kerberos (service keytab)",
            schema=TrinoKerberosCredentials,
            scopes=["system"],
            description="Signs in as the BOW server's own Kerberos identity. The BOW server needs a krb5.conf and a mounted keytab (KRB5_CLIENT_KTNAME).",
        ),
        # Per-user Kerberos SSO via constrained delegation, as for SQL Server.
        "kerberos_delegated": AuthVariant(
            title="Kerberos SSO (per-user delegation)",
            schema=TrinoKerberosDelegatedCredentials,
            scopes=["user"],
        ),
    })

REGISTRY: Dict[str, DataSourceRegistryEntry] = {
    "postgresql": DataSourceRegistryEntry(
        type="postgresql",
        title="PostgreSQL",
        description="Open-source relational database known for reliability and feature robustness.",
        config_schema=PostgreSQLConfig,
        credentials_auth=AuthOptions(default="userpass", by_auth={
            "userpass": AuthVariant(title="Username / Password", schema=PostgreSQLCredentials, scopes=["system","user"])
        }),
        client_path=None
    ),
    "postgresql_multi": DataSourceRegistryEntry(
        type="postgresql_multi",
        title="PostgreSQL (multi-database)",
        description="Query many single-tenant databases on one PostgreSQL server as unified tables with a tenant_db column.",
        config_schema=PostgreSQLMultiConfig,
        credentials_auth=AuthOptions(default="userpass", by_auth={
            "userpass": AuthVariant(title="Username / Password", schema=PostgreSQLCredentials, scopes=["system"])
        }),
        client_path="app.data_sources.clients.postgresql_multi_client.PostgresqlMultiClient",
    ),
    "sqlite": DataSourceRegistryEntry(
        type="sqlite",
        title="SQLite",
        description="Query local SQLite database files. Supports absolute paths.",
        config_schema=SQLiteConfig,
        credentials_auth=AuthOptions(
            default="none",
            by_auth={
                "none": AuthVariant(
                    title="No Auth Required",
                    schema=SQLiteCredentials,
                    scopes=["system"],
                )
            },
        ),
        client_path="app.data_sources.clients.sqlite_client.SqliteClient",
    ),
    "oracledb": DataSourceRegistryEntry(
        type="oracledb",
        title="Oracle Database",
        description="Enterprise-grade relational database. Connect via service name; optional schema scoping.",
        config_schema=OracleConfig,
        credentials_auth=AuthOptions(default="userpass", by_auth={
            "userpass": AuthVariant(title="Username / Password", schema=OracleCredentials, scopes=["system","user"])
        }),
        client_path=None
    ),
    "db2": DataSourceRegistryEntry(
        type="db2",
        title="IBM Db2",
        description="IBM Db2 for Linux, Unix and Windows (incl. Db2 on Cloud and Db2 Warehouse) and Db2 for z/OS. Detects the product and reads its catalog automatically. z/OS needs Db2 Connect activated on the server.",
        config_schema=Db2Config,
        credentials_auth=AuthOptions(default="userpass", by_auth={
            "userpass": AuthVariant(title="Username / Password", schema=Db2Credentials, scopes=["system", "user"])
        }),
        client_path="app.data_sources.clients.db2_client.Db2Client",
        # IBM publishes no ibm_db build for Linux ARM64; hide the connector
        # where the driver is missing instead of failing at connect.
        requires_module="ibm_db",
        requires_license="enterprise",
    ),
    "ibmi": DataSourceRegistryEntry(
        type="ibmi",
        title="IBM i (Db2 for i)",
        description="Db2 for IBM i (AS/400, iSeries) through IBM's open-source Mapepire server — no Db2 Connect license or ODBC driver needed.",
        config_schema=IbmiConfig,
        credentials_auth=AuthOptions(default="userpass", by_auth={
            "userpass": AuthVariant(title="User profile / Password", schema=IbmiCredentials, scopes=["system", "user"])
        }),
        client_path="app.data_sources.clients.ibmi_client.IbmiClient",
        requires_license="enterprise",
    ),
    "sap_hana": DataSourceRegistryEntry(
        type="sap_hana",
        title="SAP HANA",
        description="SAP HANA, HANA Cloud, and SAP Datasphere (Open SQL schema / exposed views). Standard SQL over the HANA SQL port.",
        config_schema=SapHanaConfig,
        credentials_auth=AuthOptions(default="userpass", by_auth={
            "userpass": AuthVariant(title="Username / Password", schema=SapHanaCredentials, scopes=["system", "user"])
        }),
        client_path="app.data_sources.clients.sap_hana_client.SapHanaClient",
        # hdbcli is under the SAP Developer License (proprietary, not
        # redistributable), so it isn't bundled — self-hosters install it.
        requires_module="hdbcli",
    ),
    "sap_datasphere": DataSourceRegistryEntry(
        type="sap_datasphere",
        category="bi",
        title="SAP Datasphere",
        description="Query the SAP Datasphere semantic layer — analytic models with measures, dimensions, and server-side aggregation — via the OData Consumption API. Auto-discovers exposed spaces and models.",
        config_schema=SapDatasphereConfig,
        credentials_auth=AuthOptions(
            default="technical_user",
            by_auth={
                "technical_user": AuthVariant(
                    title="Technical User (OAuth client credentials)",
                    schema=SapDatasphereCredentials,
                    scopes=["system"],
                ),
                "oauth": AuthVariant(
                    title="Sign in with SAP (per-user)",
                    schema=OAuthDelegatedCredentials,
                    scopes=["user"],
                ),
            },
        ),
        client_path="app.data_sources.clients.sap_datasphere_client.SapDatasphereClient",
    ),
    "businessobjects": DataSourceRegistryEntry(
        type="businessobjects",
        category="bi",
        title="SAP BusinessObjects",
        description="Query SAP BusinessObjects universes (the on-prem semantic layer) via the /biprws RESTful Web Service SDK. Auto-discovers universes and their dimensions and measures; security applies per signed-in user.",
        config_schema=BusinessObjectsConfig,
        credentials_auth=AuthOptions(
            default="userpass",
            by_auth={
                "userpass": AuthVariant(
                    title="Username / Password (secEnterprise / LDAP / AD / SAP)",
                    schema=BusinessObjectsCredentials,
                    scopes=["system", "user"],
                ),
                "trusted": AuthVariant(
                    title="Trusted Authentication (per-user, no password)",
                    schema=BusinessObjectsTrustedCredentials,
                    scopes=["system", "user"],
                ),
            },
        ),
        client_path="app.data_sources.clients.businessobjects_client.BusinessObjectsClient",
    ),
    "cognos": DataSourceRegistryEntry(
        type="cognos",
        category="bi",
        title="IBM Cognos Analytics",
        description=(
            "Query IBM Cognos Analytics data modules and packages with dimensions, measures and filters, and "
            "run saved reports with prompt values. Indexes modules, packages, data sets, reports and dashboards "
            "with their fields, calculations, relationships and lineage; Cognos security applies per signed-in user."
        ),
        config_schema=CognosConfig,
        credentials_auth=AuthOptions(
            default="userpass",
            by_auth={
                "userpass": AuthVariant(
                    title="Username / Password",
                    schema=CognosCredentials,
                    scopes=["system", "user"],
                ),
                # The route for single sign-on namespaces (SAML, OpenID
                # Connect) and Cognos Analytics on Cloud, where no password
                # reaches the REST service. A key is its creator's identity.
                "api_key": AuthVariant(
                    title="API key (works with single sign-on)",
                    schema=CognosApiKeyCredentials,
                    scopes=["system", "user"],
                ),
                # Integrated Windows authentication is answered by the web
                # gateway in front of Cognos, not by Cognos itself.
                "windows": AuthVariant(
                    title="Windows credentials (gateway single sign-on, NTLM)",
                    schema=CognosWindowsCredentials,
                    scopes=["system", "user"],
                ),
                # A keytab-backed service account mounted on the server: one
                # identity for everyone, so system scope only.
                "kerberos": AuthVariant(
                    title="Kerberos service account (gateway single sign-on)",
                    schema=CognosKerberosCredentials,
                    scopes=["system"],
                ),
            },
        ),
        client_path="app.data_sources.clients.cognos_client.CognosClient",
        # Catalog items are query subjects of modules and packages, plus
        # reports and dashboards — not database tables.
        catalog_nouns=("model item", "model items"),
    ),
    "sap_bw": DataSourceRegistryEntry(
        type="sap_bw",
        category="bi",
        title="SAP BW (XMLA)",
        description="Query SAP BW / BW4HANA InfoProviders and BEx queries with MDX over the XMLA web service. Auto-discovers cubes with their characteristics and key figures; analysis authorizations apply per signed-in user.",
        config_schema=SapBwXmlaConfig,
        credentials_auth=AuthOptions(
            default="userpass",
            by_auth={
                "userpass": AuthVariant(
                    title="SAP User / Password (Basic)",
                    schema=SapBwXmlaCredentials,
                    scopes=["system", "user"],
                ),
            },
        ),
        client_path="app.data_sources.clients.sap_bw_xmla_client.SapBwXmlaClient",
    ),
    "snowflake": DataSourceRegistryEntry(
        type="snowflake",
        title="Snowflake",
        description="Cloud-based data warehousing platform that supports SQL queries.",
        config_schema=SnowflakeConfig,
        credentials_auth=AuthOptions(
            default="userpass",
            by_auth={
                "userpass": AuthVariant(
                    title="Username / Password",
                    schema=SnowflakeCredentials,
                    scopes=["system", "user"],
                ),
                "keypair": AuthVariant(
                    title="Key Pair (Private Key)",
                    schema=SnowflakeKeypairCredentials,
                    scopes=["system", "user"],
                ),
                "oauth": AuthVariant(
                    title="Sign in with Snowflake",
                    schema=OAuthDelegatedCredentials,
                    scopes=["user"],
                ),
            },
        ),
        client_path="app.data_sources.clients.snowflake_client.SnowflakeClient",
    ),
    "bigquery": DataSourceRegistryEntry(
        type="bigquery",
        title="Google BigQuery",
        description="Serverless, highly scalable, and cost-effective multi-cloud data warehouse.",
        config_schema=BigQueryConfig,
        # A pasted key and "use the server's identity" contradict each other,
        # so switching between them clears the other's fields.
        credentials_auth=AuthOptions(default="service_account", exclusive_methods=True, by_auth={
            "service_account": AuthVariant(title="Service Account JSON", schema=BigQueryCredentials, scopes=["system", "user"]),
            "oauth": AuthVariant(title="Sign in with Google", schema=OAuthDelegatedCredentials, scopes=["user"]),
            # Keyless: the deployment's own Google identity. System scope only —
            # it is the server's identity, never something a member supplies.
            "adc": AuthVariant(
                title="Application Default Credentials",
                schema=BigQueryDefaultCredentials,
                scopes=["system"],
                description=(
                    "No key is stored. Queries run as the Google identity configured on the server: "
                    "an attached service account or a Workload Identity Federation configuration."
                ),
                requires_security_flag="allow_google_default_credentials",
            ),
        }),
        client_path=None,
    ),
    "netsuite": DataSourceRegistryEntry(
        type="netsuite",
        category="services",
        title="NetSuite",
        description="Cloud-based enterprise resource planning (ERP) software suite.",
        config_schema=NetSuiteConfig,
        credentials_auth=AuthOptions(default="token", by_auth={
            "token": AuthVariant(title="Token-Based Auth", schema=NetSuiteCredentials, scopes=["system"])  # typically system
        }),
        client_path=None,
        status="active",
        version="1.0.0",
    ),
    "mysql": DataSourceRegistryEntry(
        type="mysql",
        title="MySQL",
        description="Popular open-source relational database management system.",
        config_schema=SQLConfig,
        credentials_auth=AuthOptions(default="userpass", by_auth={
            "userpass": AuthVariant(title="Username / Password", schema=SQLCredentials, scopes=["system","user"])
        }),
        client_path=None,
    ),
    "aws_athena": DataSourceRegistryEntry(
        type="aws_athena",
        title="AWS Athena",
        description="AWS Athena is a serverless query service that makes it easy to analyze data in Amazon S3 using standard SQL.",
        config_schema=AWSAthenaConfig,
        credentials_auth=AuthOptions(default="default", by_auth={
            "default": AuthVariant(title="AWS Default (IAM Role / Instance Profile)", schema=AWSAthenaDefaultCredentials, scopes=["system", "user"]),
            "key": AuthVariant(title="AWS Access Keys", schema=AWSAthenaCredentials, scopes=["system", "user"]),
        }),
        client_path="app.data_sources.clients.aws_athena_client.AwsAthenaClient",
        version="beta",
    ),
    "mariadb": DataSourceRegistryEntry(
        type="mariadb",
        title="Mariadb",
        description="MariaDB is a fast, open-source MySQL replacement.",
        config_schema=SQLConfig,
        credentials_auth=AuthOptions(default="userpass", by_auth={
            "userpass": AuthVariant(title="Username / Password", schema=SQLCredentials, scopes=["system","user"])
        }),
        client_path=None,
    ),
    "salesforce": DataSourceRegistryEntry(
        type="salesforce",
        category="services",
        title="Salesforce",
        description="Cloud-based CRM platform for sales, service, marketing, and more.",
        config_schema=SalesforceConfig,
        credentials_auth=AuthOptions(default="jwt", by_auth={
            "jwt": AuthVariant(title="Connected App (JWT Bearer)", schema=SalesforceJWTCredentials, scopes=["system"]),
            # Same Connected App, no certificate and no username: the org sets
            # a Run As user on the app, so the caller supplies key + secret
            # only. Requires the org's My Domain in the Domain config field.
            "client_credentials": AuthVariant(title="Connected App (Client Credentials)", schema=SalesforceClientCredentials, scopes=["system"]),
            "userpass": AuthVariant(title="Username / Password", schema=SalesforceCredentials, scopes=["system"]),
        }),
        client_path="app.data_sources.clients.salesforce_client.SalesforceClient",
    ),
    "servicenow": DataSourceRegistryEntry(
        type="servicenow",
        category="services",
        title="ServiceNow",
        description="Cloud platform for IT service management, operations, and workflows.",
        config_schema=ServiceNowConfig,
        credentials_auth=AuthOptions(default="userpass", by_auth={
            # The userpass schema also carries optional oauth_client_id/secret
            # (BigQuery pattern): the service account drives catalog indexing,
            # the OAuth app fields power the per-user "oauth" sign-in below.
            "userpass": AuthVariant(title="Username / Password", schema=ServiceNowCredentials, scopes=["system", "user"]),
            # Per-user delegated OAuth: authorization-code flow against the
            # instance's /oauth_auth.do + /oauth_token.do; queries run as the
            # signed-in user so Table API ACLs apply natively.
            "oauth": AuthVariant(title="Sign in with ServiceNow", schema=OAuthDelegatedCredentials, scopes=["user"]),
        }),
        # Explicit path: dynamic resolution would derive "ServicenowClient" (lowercase n).
        client_path="app.data_sources.clients.servicenow_client.ServiceNowClient",
        version="beta",
    ),
    "freshdesk": DataSourceRegistryEntry(
        type="freshdesk",
        category="services",
        title="Freshdesk",
        description=(
            "Analyze support tickets, response and resolution times, satisfaction and time spent as live tables, and "
            "let the agent read a ticket or the knowledge base. Optional tools add a note, update, create or reply "
            "to a ticket, each as the person asking, with their own API key."
        ),
        config_schema=FreshdeskConfig,
        credentials_auth=AuthOptions(
            default="api_key",
            by_auth={
                "api_key": AuthVariant(title="API key", schema=FreshdeskCredentials, scopes=["system", "user"]),
            },
        ),
        client_path="app.data_sources.clients.freshdesk_client.FreshdeskClient",
        version="beta",
    ),
    "jira_dc": DataSourceRegistryEntry(
        type="jira_dc",
        category="services",
        title="Jira Data Center (on-prem)",
        description=(
            "Query issues, change history, comments, worklogs, sprints and releases from a self-hosted Jira "
            "Data Center or Server as tables, and read one issue as a document (read-only, live). Jira "
            "permissions apply; per-user access with each person's own personal access token or login."
        ),
        config_schema=JiraDcConfig,
        credentials_auth=AuthOptions(
            default="token",
            by_auth={
                "token": AuthVariant(title="Personal access token (Bearer)", schema=JiraDcTokenCredentials,
                                     scopes=["system", "user"]),
                "userpass": AuthVariant(title="Username and password (Basic)", schema=JiraDcUserPassCredentials,
                                        scopes=["system", "user"]),
            },
        ),
        client_path="app.data_sources.clients.jira_dc_client.JiraDcClient",
        requires_license="enterprise",
        version="beta",
    ),
    "solidworks_pdm": DataSourceRegistryEntry(
        type="solidworks_pdm",
        category="services",
        title="SOLIDWORKS PDM",
        description=(
            "Search a SOLIDWORKS PDM Professional vault: files, data card variables, bills of materials, where-used, "
            "history and workflow states, and read the models, drawings and documents in it (read-only, live). "
            "PDM permissions apply; one shared vault user or each member's own."
        ),
        setup_guide=[
            SetupStep(
                title="Check that the PDM Web API Server is installed",
                body="It is part of SOLIDWORKS PDM Professional 2024 or later and runs on IIS, separately from Web2. Opening this address should show the server's version.",
                code="https://pdm.example.com/api/version/webapi",
                language="text",
            ),
            SetupStep(
                title="Create a vault user for Bag of Words",
                body="In the PDM Administration tool, add a user with read permission on the folders and workflow states the agent may see. Members can also sign in with their own vault user.",
            ),
        ],
        config_schema=SolidworksPdmConfig,
        credentials_auth=AuthOptions(
            default="userpass",
            by_auth={
                "userpass": AuthVariant(title="SOLIDWORKS PDM username and password", schema=SolidworksPdmCredentials,
                                        scopes=["system", "user"]),
            },
        ),
        client_path="app.data_sources.clients.solidworks_pdm_client.SolidworksPdmClient",
        requires_license="enterprise",
    ),
    "teamcenter": DataSourceRegistryEntry(
        type="teamcenter",
        category="services",
        title="Siemens Teamcenter",
        description=(
            "Query Teamcenter PLM as tables — parts and other business objects with your custom properties, BOMs "
            "under a revision rule, where-used and engineering-change links — and read the documents attached to "
            "items (read-only, live). Teamcenter access rules apply; per-user sign-in with Teamcenter SSO "
            "(Entra ID or Active Directory through Security Services), Kerberos or a Teamcenter login."
        ),
        setup_guide=[
            SetupStep(
                title="Find the Teamcenter web tier address",
                body="Use the address Teamcenter clients connect to, with its context path (usually /tc). This should answer with a Teamcenter error page, which confirms the JSON services are on.",
                code="https://plm.example.com/tc/JsonRestServices/",
                language="text",
            ),
            SetupStep(
                title="For SSO: register Bag of Words with Teamcenter Security Services",
                body="In the TcSS Identity Service configuration, add an application ID for Bag of Words with this application root URL, then enter the TcSS login URL (ending in /weblogin/login_redirect) and that application ID below. Users then sign in through your identity provider (Entra ID or Active Directory).",
                code="{teamcenter_sso_callback}",
                language="text",
            ),
            SetupStep(
                title="Choose the object types",
                body="List the business object types to offer as tables by internal name: your part and document revision types (for example A2_PartRevision) and the change types. Test connection reports which exist on the server.",
            ),
        ],
        config_schema=TeamcenterConfig,
        credentials_auth=AuthOptions(
            default="userpass",
            by_auth={
                "userpass": AuthVariant(title="Teamcenter user ID and password", schema=TeamcenterUserPassCredentials,
                                        scopes=["system", "user"]),
                # TcSS with Windows integrated sign-in: BOW's own keytab answers the login service.
                "kerberos": AuthVariant(title="Kerberos service account (TcSS Windows sign-in)",
                                        schema=TeamcenterKerberosCredentials, scopes=["system"]),
                # Each member's own AD identity through constrained delegation to the TcSS login service.
                "kerberos_delegated": AuthVariant(title="Kerberos SSO (per-user delegation)",
                                                  schema=TeamcenterKerberosDelegatedCredentials, scopes=["user"]),
                # Browser sign-in through Teamcenter Security Services (Entra ID / AD behind TcSS). Shares the
                # connection sign-in machinery under the "oauth" mode: the TcSS token is stored as the
                # member's access token and redeemed with Session/loginSSO.
                "oauth": AuthVariant(title="Sign in with Teamcenter SSO", schema=OAuthDelegatedCredentials,
                                     scopes=["user"]),
            },
        ),
        client_path="app.data_sources.clients.teamcenter_client.TeamcenterClient",
        requires_license="enterprise",
    ),
    "monday": DataSourceRegistryEntry(
        type="monday",
        category="services",
        title="Monday data",
        description="Query monday.com boards as data — items, statuses, dates, people and numbers become tables the agent can filter and aggregate.",
        config_schema=MondayConfig,
        credentials_auth=AuthOptions(default="api_token", by_auth={
            # The api_token schema also carries optional oauth_client_id/secret
            # (ServiceNow pattern): the service token drives catalog indexing,
            # the OAuth app fields power the per-user "oauth" sign-in below.
            # `user` scope on api_token = bring-your-own-token.
            "api_token": AuthVariant(title="API Token", schema=MondayApiTokenCredentials, scopes=["system", "user"]),
            # Per-user delegated OAuth: authorization-code flow against
            # auth.monday.com; queries run as the signed-in user so board
            # permissions apply natively. monday access tokens do not expire
            # and no refresh token is issued.
            "oauth": AuthVariant(title="Sign in with monday.com", schema=OAuthDelegatedCredentials, scopes=["user"]),
        }),
        client_path="app.data_sources.clients.monday_client.MondayClient",
        version="beta",
    ),
    "priority_erp": DataSourceRegistryEntry(
        type="priority_erp",
        category="services",
        title="Priority ERP",
        description="Priority Software ERP (cloud and on-premise). Query orders, customers, parts, invoices and custom forms via the OData REST API.",
        config_schema=PriorityErpConfig,
        credentials_auth=AuthOptions(default="pat", by_auth={
            # PAT is Priority's own recommendation for server-to-server clients
            # and is the only mode available in BOTH cloud and on-prem. The
            # `user` scope is bring-your-own-token: in Priority Cloud there is
            # no OAuth, so that is the only per-user path (the zabbix pattern).
            "pat": AuthVariant(title="Personal Access Token", schema=PriorityErpPatCredentials, scopes=["system", "user"]),
            # A dedicated API user from the Personnel File. Priority rejects
            # Basic auth entirely while External ID access is enabled.
            "basic": AuthVariant(title="API Username / Password", schema=PriorityErpBasicCredentials, scopes=["system", "user"]),
            # Per-user delegated OAuth — ON-PREMISE ONLY (Priority scopes its
            # OAuth2 guide to "on-prem (non-SaaS) installations") and requires
            # the paid External ID module plus an external IdP. Endpoints are
            # derived per-tenant from the service root, ServiceNow-style.
            "oauth": AuthVariant(title="Sign in with Priority (on-prem)", schema=OAuthDelegatedCredentials, scopes=["user"]),
        }),
        client_path="app.data_sources.clients.priority_erp_client.PriorityErpClient",
        # Priority catalogs *forms*, not database tables — say so in the copy.
        catalog_nouns=("form", "forms"),
        version="beta",
    ),
    "sap_business_one": DataSourceRegistryEntry(
        type="sap_business_one",
        category="services",
        title="SAP Business One",
        description="SAP Business One ERP. Query sales, purchasing, inventory and finance objects through the "
                    "Service Layer, with each user's own SAP Business One authorizations. Read-only.",
        config_schema=SapBusinessOneConfig,
        credentials_auth=AuthOptions(default="userpass", by_auth={
            # A Business One user and POST /Login: the one way that works on
            # every version. `user` scope lets each member enter their own
            # user, so queries run with that member's authorizations.
            "userpass": AuthVariant(
                title="User Name / Password", schema=SapBusinessOneUserPassCredentials,
                scopes=["system", "user"],
            ),
            # A daemon service from the Extension Single Sign-On Manager, for
            # landscapes with an identity provider. Shared identity only.
            "technical_user": AuthVariant(
                title="Technical User (identity provider)", schema=SapBusinessOneTechnicalUserCredentials,
                scopes=["system"],
                description="For landscapes with an identity provider activated (10.0 FP 2208 and later). "
                            "Register a Daemon Service in the Extension Single Sign-On Manager, bind its "
                            "technical user to the company, and enter the SLD URL above.",
            ),
            # Each member signs in at the Business One authentication server
            # (OpenID Connect). Endpoints come from the SLD at sign-in.
            "oauth": AuthVariant(
                title="Sign in with SAP Business One", schema=OAuthDelegatedCredentials, scopes=["user"],
            ),
        }, exclusive_methods=True),
        client_path="app.data_sources.clients.sap_business_one_client.SapBusinessOneClient",
        # Business One catalogs business objects, not database tables.
        catalog_nouns=("object", "objects"),
        version="beta",
    ),
    "workday": DataSourceRegistryEntry(
        type="workday",
        category="services",
        title="Workday",
        description="Workday HCM and Financials. Query workers, organizations, compensation, ledger and other "
                    "data sources with WQL, plus your RaaS custom reports. Read-only.",
        config_schema=WorkdayConfig,
        credentials_auth=AuthOptions(default="oauth_refresh", by_auth={
            # API Client for Integrations + non-expiring refresh token for an
            # Integration System User: the standard Workday integration setup,
            # and the only system mode that reaches WQL besides JWT.
            "oauth_refresh": AuthVariant(title="API Client (Refresh Token)", schema=WorkdayRefreshTokenCredentials, scopes=["system"]),
            # Same API client registered with an x509 certificate (JWT Bearer).
            "jwt": AuthVariant(title="API Client (JWT Bearer, x509)", schema=WorkdayJwtCredentials, scopes=["system"]),
            # Integration System User Basic auth: RaaS reports only.
            "isu_basic": AuthVariant(title="Integration System User (RaaS only)", schema=WorkdayIsuBasicCredentials, scopes=["system"]),
            # Per-user delegated OAuth (authorization code) against the
            # tenant's /authorize and /ccx/oauth2/<tenant>/token: queries run
            # under each member's own Workday security.
            "oauth": AuthVariant(title="Sign in with Workday", schema=OAuthDelegatedCredentials, scopes=["user"]),
        }),
        client_path="app.data_sources.clients.workday_client.WorkdayClient",
        catalog_nouns=("data source", "data sources"),
        version="beta",
    ),
    "sage_intacct": DataSourceRegistryEntry(
        type="sage_intacct",
        category="services",
        title="Sage Intacct",
        description="Sage Intacct cloud financials. Query the general ledger, payables, receivables, vendors, "
                    "customers and dimensions through the REST or XML Web Services API. Read-only.",
        config_schema=SageIntacctConfig,
        credentials_auth=AuthOptions(default="oauth_client", by_auth={
            # REST API client (developer console) + Web Services user, via the
            # client-credentials grant (username = user@company).
            "oauth_client": AuthVariant(title="REST API Client (OAuth)", schema=SageIntacctOAuthCredentials, scopes=["system"]),
            # XML gateway: Web Services sender ID (developer licence the
            # company authorises) + a Web Services user's credentials.
            "xml_sender": AuthVariant(title="Web Services Sender (XML API)", schema=SageIntacctSenderCredentials, scopes=["system"]),
            # Per-user sign-in with the same REST API client (authorization
            # code): queries run with each member's Intacct role.
            "oauth": AuthVariant(title="Sign in with Sage Intacct", schema=OAuthDelegatedCredentials, scopes=["user"]),
        }),
        client_path="app.data_sources.clients.sage_intacct_client.SageIntacctClient",
        catalog_nouns=("object", "objects"),
        version="beta",
    ),
    "mecm": DataSourceRegistryEntry(
        type="mecm",
        category="infra",
        title="Microsoft Configuration Manager (SCCM)",
        description="Microsoft Configuration Manager (SCCM / MECM / ConfigMgr). Query devices, collections, hardware and software inventory, applications, deployments and software update compliance via the AdminService REST API. Read-only.",
        config_schema=MecmConfig,
        credentials_auth=AuthOptions(default="ntlm", by_auth={
            # The SMS Provider only speaks Windows auth. NTLM also offers the
            # user scope: each person's own CM security scopes then filter what
            # they see (bring-your-own Windows credentials).
            "ntlm": AuthVariant(title="Windows credentials (NTLM)", schema=MecmNtlmCredentials, scopes=["system", "user"]),
            # Kerberos runs as a keytab-backed service account mounted on the
            # server — one identity for everyone, so system scope only.
            "kerberos": AuthVariant(title="Kerberos service account (mounted keytab / ticket cache)", schema=MecmKerberosCredentials, scopes=["system"]),
        }),
        setup_guide=[
            SetupStep(
                title="Give the account read access in Configuration Manager",
                body="In the console go to Administration > Security > Administrative Users, add the account (or its AD group) and assign the Read-only Analyst role. Its security scopes and collections decide what BOW can see.",
            ),
            SetupStep(
                title="Check the administration service answers",
                body="From a domain-joined machine, run this against your SMS Provider. It should list your site.",
                code="Invoke-RestMethod -UseDefaultCredentials -Uri 'https://cm01.contoso.com/AdminService/wmi/SMS_Site'",
                language="powershell",
            ),
            SetupStep(
                title="Export the SMS Provider certificate",
                body="The site binds a self-signed certificate by default. Run this in PowerShell on the SMS Provider and paste the output into SMS Provider certificate (PEM). Skip this if the certificate comes from a CA this server already trusts.",
                code=(
                    "$hash = ((netsh http show sslcert ipport=0.0.0.0:443) -match 'Certificate Hash' -split ':\\s*')[-1].Trim()\n"
                    "$c = Get-Item \"Cert:\\LocalMachine\\My\\$hash\"\n"
                    "'-----BEGIN CERTIFICATE-----'; [Convert]::ToBase64String($c.RawData, 'InsertLineBreaks'); '-----END CERTIFICATE-----'"
                ),
                language="powershell",
            ),
        ],
        client_path="app.data_sources.clients.mecm_client.MecmClient",
        # Configuration Manager catalogs WMI classes, not database tables.
        catalog_nouns=("class", "classes"),
        version="beta",
    ),
    "appdynamics": DataSourceRegistryEntry(
        type="appdynamics",
        category="infra",
        title="AppDynamics",
        description="APM platform (Cisco / Splunk AppDynamics). Query applications, tiers, the service map, business transactions, metrics, events and health-rule violations via the Controller REST API.",
        config_schema=AppDynamicsConfig,
        credentials_auth=AuthOptions(default="userpass", by_auth={
            # Basic auth with the account-qualified login (user@account) — the
            # default for locked-down on-prem controllers that cannot issue an
            # API client. Per-user scope = bring-your-own credentials.
            "userpass": AuthVariant(title="Username + Password", schema=AppDynamicsUserPassCredentials, scopes=["system", "user"]),
            # API Client OAuth client-credentials (short-lived tokens, cached
            # and refreshed automatically) — the auditable service identity.
            "api_client": AuthVariant(title="API Client (OAuth)", schema=AppDynamicsApiClientCredentials, scopes=["system", "user"]),
        }),
        # Explicit path: dynamic resolution would derive "AppdynamicsClient".
        client_path="app.data_sources.clients.appdynamics_client.AppDynamicsClient",
        version="beta",
    ),
    "crowdstrike": DataSourceRegistryEntry(
        type="crowdstrike",
        category="infra",
        title="CrowdStrike Falcon",
        description="Endpoint security platform. Query hosts, alerts, incidents, CrowdScore, Spotlight vulnerabilities, prevention policies and custom IOCs via the Falcon API (read-only).",
        config_schema=CrowdStrikeConfig,
        credentials_auth=AuthOptions(default="api_client", by_auth={
            # OAuth2 client credentials — the only auth the Falcon API accepts.
            # Per-user scope = each user brings an API client scoped to what
            # they may see.
            "api_client": AuthVariant(title="API Client (OAuth)", schema=CrowdStrikeApiClientCredentials, scopes=["system", "user"]),
        }),
        client_path="app.data_sources.clients.crowdstrike_client.CrowdStrikeClient",
        version="beta",
    ),
    "zabbix": DataSourceRegistryEntry(
        type="zabbix",
        category="infra",
        title="Zabbix",
        description="Open-source monitoring platform. Query hosts, metrics, triggers, active problems, events, and metric history via the JSON-RPC API.",
        config_schema=ZabbixConfig,
        credentials_auth=AuthOptions(default="token", by_auth={
            # API token (Bearer) — recommended, incl. SSO orgs (SSO users still
            # mint a personal token). Per-user scope = bring-your-own token.
            "token": AuthVariant(title="API Token", schema=ZabbixTokenCredentials, scopes=["system", "user"]),
            # user.login session token — older installs / LDAP-backed logins.
            "userpass": AuthVariant(title="Username / Password", schema=ZabbixUserPassCredentials, scopes=["system", "user"]),
        }),
        client_path="app.data_sources.clients.zabbix_client.ZabbixClient",
        requires_license="enterprise",
    ),
    "netapp_ontap": DataSourceRegistryEntry(
        type="netapp_ontap",
        category="infra",
        title="NetApp ONTAP",
        description="Investigate storage incidents with read-only inventory, topology, performance, events and diagnostic tables. ONTAP 9.14.1 contract; customer validation required.",
        config_schema=NetAppOntapConfig,
        credentials_auth=AuthOptions(default="userpass", by_auth={
            "userpass": AuthVariant(title="Username / Password", schema=NetAppOntapCredentials, scopes=["system"]),
        }),
        client_path="app.data_sources.clients.netapp_ontap_client.NetAppOntapClient",
        version="beta",
    ),
    "f5_bigip": DataSourceRegistryEntry(
        type="f5_bigip",
        category="infra",
        title="F5 BIG-IP",
        description="Investigate load-balancer incidents with read-only virtual servers, pools, pool members and their stats, nodes, iRules, certificates, device and failover state via iControl REST. Simulator-verified; customer validation required.",
        config_schema=F5BigIpConfig,
        credentials_auth=AuthOptions(default="userpass", by_auth={
            "userpass": AuthVariant(title="Username / Password", schema=F5BigIpCredentials, scopes=["system", "user"]),
        }),
        client_path="app.data_sources.clients.f5_bigip_client.F5BigIpClient",
        version="beta",
    ),
    "checkpoint": DataSourceRegistryEntry(
        type="checkpoint",
        category="infra",
        title="Check Point Management",
        description="Investigate firewall policy and gateway incidents with read-only hosts, networks, groups, services, access and NAT rulebases, gateways, sessions and logs via the Management API. Simulator-verified; customer validation required.",
        config_schema=CheckPointConfig,
        credentials_auth=AuthOptions(default="api_key", by_auth={
            "api_key": AuthVariant(title="API key", schema=CheckPointApiKeyCredentials, scopes=["system", "user"]),
            "userpass": AuthVariant(title="Username / Password", schema=CheckPointUserPassCredentials, scopes=["system", "user"]),
        }),
        client_path="app.data_sources.clients.checkpoint_client.CheckPointClient",
        version="beta",
    ),
    "dell_ome": DataSourceRegistryEntry(
        type="dell_ome",
        category="infra",
        title="Dell OpenManage Enterprise",
        description="Investigate server fleet incidents with read-only devices, inventory, alerts, warranty, firmware baselines and compliance, jobs, groups and audit logs via the OME REST API. Simulator-verified; customer validation required.",
        config_schema=DellOmeConfig,
        credentials_auth=AuthOptions(default="userpass", by_auth={
            "userpass": AuthVariant(title="Username / Password", schema=DellOmeCredentials, scopes=["system"]),
        }),
        client_path="app.data_sources.clients.dell_ome_client.DellOmeClient",
        version="beta",
    ),
    "hpe_oneview": DataSourceRegistryEntry(
        type="hpe_oneview",
        category="infra",
        title="HPE OneView",
        description="Investigate compute infrastructure incidents with read-only server hardware, enclosures, interconnects, server profiles, firmware, alerts, tasks and networks via the OneView REST API. Simulator-verified; customer validation required.",
        config_schema=HpeOneViewConfig,
        credentials_auth=AuthOptions(default="userpass", by_auth={
            "userpass": AuthVariant(title="Username / Password", schema=HpeOneViewCredentials, scopes=["system", "user"]),
        }),
        client_path="app.data_sources.clients.hpe_oneview_client.HpeOneViewClient",
        version="beta",
    ),
    "cisco_apic": DataSourceRegistryEntry(
        type="cisco_apic",
        category="infra",
        title="Cisco ACI (APIC)",
        description="Investigate data center fabric incidents with read-only fabric nodes, faults, events, audit log, interfaces, vPC, BGP/IS-IS/OSPF adjacencies, endpoints, tenants, EPGs, contracts, firmware and health via the APIC REST API. Simulator-verified; customer validation required.",
        config_schema=CiscoApicConfig,
        credentials_auth=AuthOptions(default="certificate", by_auth={
            # Signature auth is for local service users; one shared identity.
            "certificate": AuthVariant(title="Certificate (signed requests)", schema=CiscoApicCertificateCredentials, scopes=["system"]),
            "userpass": AuthVariant(title="Username / Password", schema=CiscoApicPasswordCredentials, scopes=["system", "user"]),
        }),
        client_path="app.data_sources.clients.cisco_apic_client.CiscoApicClient",
        version="beta",
    ),
    "kubernetes": DataSourceRegistryEntry(
        type="kubernetes",
        category="infra",
        title="Kubernetes",
        description="Investigate a Kubernetes cluster: workloads, nodes, events, networking, storage, custom resources, live usage and pod logs — read-only, through the API server.",
        config_schema=KubernetesConfig,
        credentials_auth=AuthOptions(default="access_file", by_auth={
            # ONE mechanism: the bearer token of a long-lived service-account
            # token Secret, delivered inside the access file that
            # tools/kubernetes/print_access_file.sh prints. No kubeconfig
            # parsing beyond that shape, no exec plugins, no per-user scope.
            "access_file": AuthVariant(title="Cluster access file", schema=KubernetesAccessFileCredentials, scopes=["system"]),
        }),
        setup_guide=[
            SetupStep(
                title="Grant read access on the cluster",
                body="Review the manifest, then run it with cluster-admin rights. It creates the bagofwords namespace, a service account, a cluster-wide read-only role, its binding and a long-lived token.",
                code="kubectl apply -f - <<'EOF'\n" + KUBERNETES_RBAC_MANIFEST + "EOF",
            ),
            SetupStep(
                title="Print the access file",
                body="Save this as print_access_file.sh and run it. It waits for the token, then prints one self-contained file (API server URL, cluster CA, token). Verify it with: kubectl --kubeconfig access.yaml get nodes. If the server URL is private to your network, edit it to the address this BOW instance can reach.",
                code=KUBERNETES_PRINT_ACCESS_FILE_SCRIPT,
            ),
            SetupStep(
                title="Paste it below and test the connection",
                body="Paste the whole output into the Cluster access file field, then click Test connection.",
            ),
        ],
        client_path="app.data_sources.clients.kubernetes_client.KubernetesClient",
        version="beta",
    ),
    "brocade": DataSourceRegistryEntry(
        type="brocade",
        category="infra",
        title="Brocade Fabric OS",
        description="Investigate Fibre Channel ports, optics, zoning, congestion and events with read-only diagnostics.",
        config_schema=BrocadeConfig,
        credentials_auth=AuthOptions(default="userpass", by_auth={
            "userpass": AuthVariant(title="Username + Password", schema=BrocadeCredentials, scopes=["system", "user"]),
        }),
        client_path="app.data_sources.clients.brocade_client.BrocadeClient",
        version="beta",
        requires_license="enterprise",
    ),
    "solarwinds": DataSourceRegistryEntry(
        type="solarwinds",
        category="infra",
        title="SolarWinds Platform (Orion)",
        description="Investigate incidents across everything SolarWinds monitors: nodes, interfaces, applications, alerts, events, topology, configuration changes and metric history, with read-only SWQL. Simulator-verified; customer validation required.",
        config_schema=SolarWindsConfig,
        credentials_auth=AuthOptions(default="userpass", by_auth={
            # SWIS takes HTTP Basic only. Per-user scope = each member's own
            # SolarWinds login, so its account limitations apply.
            "userpass": AuthVariant(title="Username / Password", schema=SolarWindsUserPassCredentials, scopes=["system", "user"]),
        }),
        # Dynamic resolution would derive "SolarwindsClient".
        client_path="app.data_sources.clients.solarwinds_client.SolarWindsClient",
        version="beta",
        requires_license="enterprise",
    ),
    "xplg": DataSourceRegistryEntry(
        type="xplg",
        category="infra",
        title="XPLG (XpoLog)",
        description="Log management and analytics. Search and aggregate logs, and reuse the monitors, saved searches and dashboards the team built on them.",
        config_schema=XplgConfig,
        credentials_auth=AuthOptions(default="userpass", by_auth={
            "userpass": AuthVariant(title="Username / Password", schema=XplgUserPassCredentials, scopes=["system", "user"]),
            "none": AuthVariant(title="No Auth (XPLG security off)", schema=XplgNoAuthCredentials, scopes=["system"]),
        }),
        client_path="app.data_sources.clients.xplg_client.XplgClient",
        version="beta",
        requires_license="enterprise",
    ),
    "aria_operations": DataSourceRegistryEntry(
        type="aria_operations",
        category="infra",
        title="VMware Aria Operations",
        description="VMware Aria Operations (vRealize Operations / VCF Operations). Query the vSphere estate and every installed management pack (storage arrays, NSX …): inventory, topology, metrics with history and dynamic thresholds, alerts and symptoms via the Suite API — for infrastructure RCA.",
        config_schema=AriaOperationsConfig,
        credentials_auth=AuthOptions(default="userpass", by_auth={
            # The Suite API has no API keys: a local or LDAP/AD user acquires a
            # 6-hour session token. Per-user scope = each analyst's own Aria
            # login, so Aria's own RBAC applies.
            "userpass": AuthVariant(title="Username + Password", schema=AriaOperationsUserPassCredentials, scopes=["system", "user"]),
        }),
        # Explicit path: dynamic resolution would derive "AriaOperationsClient"
        # correctly today, but the explicit path is the contract.
        client_path="app.data_sources.clients.aria_operations_client.AriaOperationsClient",
        version="beta",
        requires_license="enterprise",
    ),
    "vcenter": DataSourceRegistryEntry(
        type="vcenter",
        category="infra",
        title="VMware vCenter",
        description="VMware vCenter Server or ESXi (vSphere 7–9). Query VMs, disks, snapshots, hosts, clusters, datastores, networks, resource pools and tags, plus performance metrics, the event log, tasks and triggered alarms — for capacity questions and infrastructure RCA.",
        config_schema=VCenterConfig,
        credentials_auth=AuthOptions(default="userpass", by_auth={
            # vCenter has no API keys: an SSO / AD user logs in and gets a session
            # (one per query, logged out afterwards). Per-user scope = each
            # analyst's own vCenter login, so vCenter permissions apply.
            "userpass": AuthVariant(title="Username + Password", schema=VCenterUserPassCredentials, scopes=["system", "user"]),
        }),
        client_path="app.data_sources.clients.vcenter_client.VCenterClient",
        version="beta",
        requires_license="enterprise",
    ),
    "spectrum": DataSourceRegistryEntry(
        type="spectrum",
        category="infra",
        title="DX NetOps Spectrum",
        description="Broadcom DX NetOps Spectrum (CA Spectrum) network fault management: device and interface inventory, current alarms with root-cause/symptom links, event history and topology (connectivity, associations) via the OneClick Web Services API — for network RCA.",
        config_schema=SpectrumConfig,
        credentials_auth=AuthOptions(default="userpass", by_auth={
            # Basic auth with a LOCAL Spectrum user works on every supported
            # version (also with SAML/SSO on); bearer tokens are minted by an
            # admin in OneClick → Token Configuration from 24.3.10. Both are
            # static credentials — no token endpoint, nothing to refresh.
            # Per-user scope = each analyst's own Spectrum login, so Spectrum's
            # own landscape/role security applies.
            "userpass": AuthVariant(title="Username + Password", schema=SpectrumUserPassCredentials, scopes=["system", "user"]),
            "token": AuthVariant(title="Bearer Token", schema=SpectrumTokenCredentials, scopes=["system", "user"]),
        }),
        client_path="app.data_sources.clients.spectrum_client.SpectrumClient",
        version="beta",
        requires_license="enterprise",
    ),
    "elasticsearch": DataSourceRegistryEntry(
        type="elasticsearch",
        category="infra",
        title="Elasticsearch",
        description="Search & observability engine. Investigate logs and metrics across indices, patterns, and data streams with the query DSL, aggregations, SQL, or ES|QL — and, with a Kibana URL configured, replay the team's Kibana dashboards and saved searches for incident RCA.",
        config_schema=ElasticsearchConfig,
        credentials_auth=AuthOptions(
            default="apikey",
            by_auth={
                # API key (Bearer-style ApiKey header) — recommended for ES 8.x.
                "apikey": AuthVariant(title="API Key", schema=ElasticsearchApiKeyCredentials, scopes=["system", "user"]),
                # HTTP basic — elastic superuser / role user.
                "userpass": AuthVariant(title="Username / Password", schema=ElasticsearchCredentials, scopes=["system", "user"]),
                # Security disabled / network-gated dev clusters.
                "none": AuthVariant(title="No Authentication", schema=ElasticsearchNoAuthCredentials, scopes=["system"]),
            },
        ),
        client_path="app.data_sources.clients.elasticsearch_client.ElasticsearchClient",
        is_document_based=True,
        data_shape="objects",
        version="beta",
    ),
    "splunk": DataSourceRegistryEntry(
        type="splunk",
        category="infra",
        title="Splunk",
        description="Log & observability platform. Investigate events across indexes and sourcetypes with SPL — search, stats, and timechart over machine data.",
        config_schema=SplunkConfig,
        credentials_auth=AuthOptions(
            default="token",
            by_auth={
                # Splunk authentication token (Bearer) — recommended, incl. Splunk Cloud.
                "token": AuthVariant(title="Authentication Token", schema=SplunkTokenCredentials, scopes=["system", "user"]),
                # Username / password over the management port — older on-prem installs.
                "userpass": AuthVariant(title="Username / Password", schema=SplunkUserPassCredentials, scopes=["system", "user"]),
            },
        ),
        client_path="app.data_sources.clients.splunk_client.SplunkClient",
        version="beta",
    ),
    "MSSQL": DataSourceRegistryEntry(
        type="MSSQL",
        title="Microsoft SQL Server",
        description="MSSQL is Microsoft's relational database for managing and analyzing data.",
        config_schema=MssqlConfig,
        credentials_auth=AuthOptions(default="userpass", by_auth={
            "userpass": AuthVariant(title="Username / Password", schema=SQLCredentials, scopes=["system","user"]),
            # Windows Integrated auth: the app's own Kerberos identity (keytab /
            # default ccache). System-scope only — one service principal per connection.
            "kerberos": AuthVariant(title="Kerberos (Windows Integrated)", schema=MssqlKerberosCredentials, scopes=["system"]),
            # Per-user Kerberos SSO: the app impersonates the signed-in user via
            # constrained delegation (S4U2Self + S4U2Proxy). No secret is stored;
            # the user's UPN is derived from their login identity unless overridden.
            "kerberos_delegated": AuthVariant(title="Kerberos SSO (per-user delegation)", schema=MssqlKerberosDelegatedCredentials, scopes=["user"]),
        }),
        client_path="app.data_sources.clients.mssql_client.MSSQLClient",
    ),
    "clickhouse": DataSourceRegistryEntry(
        type="clickhouse",
        title="ClickHouse",
        description="ClickHouse is a fast, open-source columnar database for real-time analytics.",
        config_schema=ClickhouseConfig,
        credentials_auth=AuthOptions(default="userpass", by_auth={
            "userpass": AuthVariant(title="Username / Password", schema=SQLCredentials, scopes=["system","user"])
        }),
        client_path=None,
    ),
    "trino": DataSourceRegistryEntry(
        type="trino",
        title="Trino",
        description="Trino is a distributed SQL query engine for big data analytics. Federates many catalogs behind one SQL endpoint.",
        config_schema=TrinoConfig,
        credentials_auth=_trino_auth_options(),
        client_path="app.data_sources.clients.trino_client.TrinoClient",
    ),
    # Starburst Galaxy and Starburst Enterprise are Trino with a managed /
    # hardened deployment around it: same driver, same SQL, same client. The
    # separate entry exists for discoverability and for defaults that work on
    # the first try (TLS on 443, a role, the Galaxy setup guide).
    "starburst": DataSourceRegistryEntry(
        type="starburst",
        title="Starburst",
        description="Starburst Galaxy and Starburst Enterprise: the Trino-based query engine that federates lakehouse, warehouse and operational databases under one SQL endpoint.",
        config_schema=StarburstConfig,
        credentials_auth=_trino_auth_options(),
        setup_guide=[
            SetupStep(
                title="Starburst Galaxy: create a role for BOW",
                body="In Galaxy go to Access control > Roles and privileges and add a role (for example bagofwords). Under Add privileges grant it Use cluster on the cluster, and Select from table on every catalog or schema the agent should see.",
            ),
            SetupStep(
                title="Starburst Galaxy: create a service account",
                body="Go to Access control > Service accounts, create one with the new role as its default role, and generate a password. The username is the service account's full name (for example bagofwords@<account>.galaxy.starburst.io). Enter it below as User, with the generated password.",
            ),
            SetupStep(
                title="Starburst Galaxy: copy the connection details",
                body="Open the cluster's Connection info (Partner connect > Other clients). Host is <account>-<cluster>.trino.galaxy.starburst.io and the port is 443 over HTTPS. If the cluster restricts client IPs, allow this BOW instance's address.",
            ),
            SetupStep(
                title="Starburst Enterprise: use the TLS coordinator",
                body="Use the coordinator hostname with its TLS port (8443 by default, or 443 behind a load balancer) and keep Protocol on https. Log in with an LDAP or password-file user, or switch the authentication method to Access token for a JWT. If the certificate comes from an internal CA, paste the CA's PEM certificate into CA certificate.",
            ),
            SetupStep(
                title="Starburst Enterprise: Kerberos",
                body="If the coordinator authenticates with Kerberos, choose one of the Kerberos methods. Host must be the name the coordinator's principal (HTTP/<host>) is registered for; when you connect through an alias or a load balancer, enter that name under Kerberos hostname override. With a principal and password BOW signs in to the realm itself, for a shared account or for each person's own login. The BOW server needs a krb5.conf for the realm in every case.",
            ),
            SetupStep(
                title="Pick catalog, schema and role, then test",
                body="Catalog is where queries run by default; Schema narrows indexing to one or more schemas. Add other catalogs under Additional catalogs to let the agent join across them. If the login has several roles, set Role to the one that holds the grants, then click Test connection.",
            ),
        ],
        client_path="app.data_sources.clients.trino_client.TrinoClient",
    ),
    "azure_data_explorer": DataSourceRegistryEntry(
        type="azure_data_explorer",
        title="Azure Data Explorer",
        description="Azure Data Explorer (Kusto) is a fast and highly scalable data exploration service for log and telemetry data.",
        config_schema=AzureDataExplorerConfig,
        credentials_auth=AuthOptions(default="service_principal", by_auth={
            "service_principal": AuthVariant(title="Service Principal (AAD App)", schema=AzureDataExplorerCredentials, scopes=["system", "user"])
        }),
        client_path="app.data_sources.clients.azure_data_explorer_client.AzureDataExplorerClient",
    ),
    "pinot": DataSourceRegistryEntry(
        type="pinot",
        title="Apache Pinot",
        description="Real-time OLAP datastore queried via Broker SQL API.",
        config_schema=PinotConfig,
        credentials_auth=AuthOptions(default="userpass", by_auth={
            "userpass": AuthVariant(title="Username / Password", schema=SQLCredentials, scopes=["system","user"])
        }),
        client_path=None,
        version="beta",
    ),
    "druid": DataSourceRegistryEntry(
        type="druid",
        title="Apache Druid",
        description="Real-time analytics database queried via the Broker/Router SQL API.",
        config_schema=DruidConfig,
        credentials_auth=AuthOptions(default="userpass", by_auth={
            "userpass": AuthVariant(title="Username / Password", schema=SQLCredentials, scopes=["system","user"]),
            "token": AuthVariant(title="API Token (Bearer)", schema=DruidTokenCredentials, scopes=["system","user"]),
            "basic_token": AuthVariant(title="API Token (Basic)", schema=DruidBasicTokenCredentials, scopes=["system","user"]),
        }),
        client_path=None,
        version="beta",
    ),
    "aws_cost": DataSourceRegistryEntry(
        type="aws_cost",
        category="infra",
        title="AWS Cost Explorer",
        description="AWS Cost Explorer helps analyze and visualize your AWS spending and usage patterns over time.",
        config_schema=AWSCostConfig,
        credentials_auth=AuthOptions(default="key", by_auth={
            "key": AuthVariant(title="AWS Keys", schema=AWSCostCredentials, scopes=["system", "user"])  # system
        }),
        client_path=None,
        version="beta",
    ),
    "azure_cost": DataSourceRegistryEntry(
        type="azure_cost",
        category="infra",
        title="Azure Cost Management",
        description="Analyze Azure spend by service, resource group, resource, tag and time, and forecast where the month will land.",
        config_schema=AzureCostConfig,
        # Service principal is the common case. The default chain covers
        # deployments inside Azure (managed identity / workload identity),
        # where no secret should be stored at all.
        credentials_auth=AuthOptions(
            default="service_principal",
            by_auth={
                "service_principal": AuthVariant(
                    title="Service Principal (Entra ID App)",
                    schema=AzureCostServicePrincipalCredentials,
                    scopes=["system", "user"],
                ),
                "managed_identity": AuthVariant(
                    title="Managed Identity / Default Azure Credential",
                    schema=AzureCostDefaultCredentials,
                    scopes=["system"],
                ),
            },
        ),
        client_path="app.data_sources.clients.azure_cost_client.AzureCostClient",
        version="beta",
    ),
    "aws_cloudwatch": DataSourceRegistryEntry(
        type="aws_cloudwatch",
        category="infra",
        title="AWS CloudWatch",
        description="Logs and metrics from AWS. Investigate log groups with Logs Insights and chart CloudWatch metrics — both are discovered as tables on one connection.",
        config_schema=AWSCloudWatchConfig,
        # Same three AWS credential shapes as S3/Athena. `aws_default` is the one
        # that matters for in-AWS deployments (instance profile / EKS IRSA), where
        # no secret should be stored at all.
        credentials_auth=AuthOptions(
            default="aws_keys",
            by_auth={
                "aws_keys": AuthVariant(
                    title="AWS Access Key",
                    schema=AWSCloudWatchKeyCredentials,
                    scopes=["system"],
                ),
                "aws_role": AuthVariant(
                    title="AWS Assume Role (STS)",
                    schema=AWSCloudWatchRoleCredentials,
                    scopes=["system"],
                ),
                "aws_default": AuthVariant(
                    title="AWS Default Chain",
                    schema=AWSCloudWatchDefaultCredentials,
                    scopes=["system"],
                ),
            },
        ),
        client_path="app.data_sources.clients.aws_cloudwatch_client.AwsCloudWatchClient",
        version="beta",
    ),
    "vertica": DataSourceRegistryEntry(
        type="vertica",
        title="Vertica",
        description="High-performance columnar analytics database optimized for large-scale data warehousing and analytics workloads.",
        config_schema=VerticaConfig,
        credentials_auth=AuthOptions(default="userpass", by_auth={
            "userpass": AuthVariant(title="Username / Password", schema=VerticaCredentials, scopes=["system","user"])
        }),
        client_path=None,
    ),
    "teradata": DataSourceRegistryEntry(
        type="teradata",
        title="Teradata Vantage",
        description="Enterprise-scale analytics database and data warehouse (Teradata Vantage), commonly deployed on-premises.",
        config_schema=TeradataConfig,
        credentials_auth=AuthOptions(default="userpass", by_auth={
            "userpass": AuthVariant(title="Username / Password", schema=TeradataCredentials, scopes=["system","user"])
        }),
        client_path="app.data_sources.clients.teradata_client.TeradataClient",
    ),
    "aws_redshift": DataSourceRegistryEntry(
        type="aws_redshift",
        title="AWS Redshift",
        description="Fully managed, petabyte-scale data warehouse service in the cloud for analytics and business intelligence.",
        config_schema=AwsRedshiftConfig,
        credentials_auth=AuthOptions(default="userpass", by_auth={
            "userpass": AuthVariant(title="Username / Password", schema=AwsRedshiftUserPassCredentials, scopes=["system","user"]),
            "iam": AuthVariant(title="AWS Keys (IAM)", schema=AwsRedshiftIAMCredentials, scopes=["system", "user"]),
            "arn": AuthVariant(title="Assume Role (ARN)", schema=AwsRedshiftAssumeRoleCredentials, scopes=["system", "user"]),
        }),
        client_path=None,
    ),
    "tableau": DataSourceRegistryEntry(
        type="tableau",
        category="bi",
        title="Tableau",
        description="Discover schemas via Metadata API and query published data sources via VizQL Data Service.",
        config_schema=TableauConfig,
        # The two methods must not coexist in the saved credentials: the
        # client would have to guess which one signs in.
        credentials_auth=AuthOptions(default="pat", exclusive_methods=True, by_auth={
            "pat": AuthVariant(title="Personal Access Token", schema=TableauPATCredentials, scopes=["system", "user"]),
            # One secret that can sign in as any user of the site. Under
            # "Require user authentication" the run-as user is bound to a
            # member attribute (member_mapped), never typed by members.
            "connected_app": AuthVariant(
                title="Connected App (Direct Trust)",
                schema=TableauConnectedAppCredentials,
                scopes=["system"],
                description=(
                    "Create a connected app with Direct Trust on the Tableau site, generate a secret, "
                    "and enable the app. Queries run as the Tableau user you name."
                ),
            ),
        }),
        client_path="app.data_sources.clients.tableau_client.TableauClient",
        requires_license="enterprise",
    ),
    "duckdb": DataSourceRegistryEntry(
        type="duckdb",
        title="DuckDB",
        description="Query parquet/csv from S3/GCS/Azure/local via DuckDB views.",
        config_schema=DuckDBConfig,
        credentials_auth=AuthOptions(default="none", by_auth={
            "none": AuthVariant(title="No Auth (public/local)", schema=DuckDBNoAuthCredentials, scopes=["system"]),
            "aws": AuthVariant(title="AWS Keys", schema=DuckDBAwsCredentials, scopes=["system"]),
            "gcp": AuthVariant(title="GCP Service Account", schema=DuckDBGcpCredentials, scopes=["system","user"]),
            "azure": AuthVariant(title="Azure Connection String", schema=DuckDBAzureCredentials, scopes=["system"])  
        }),
        client_path="app.data_sources.clients.duckdb_client.DuckDBClient",
    ),
    "mongodb": DataSourceRegistryEntry(
        type="mongodb",
        title="MongoDB",
        description="Document-oriented NoSQL database for flexible, scalable applications.",
        config_schema=MongoDBConfig,
        credentials_auth=AuthOptions(
            default="userpass",
            by_auth={
                "userpass": AuthVariant(
                    title="Username / Password",
                    schema=MongoDBCredentials,
                    scopes=["system", "user"]
                )
            }
        ),
        client_path="app.data_sources.clients.mongodb_client.MongodbClient",
        is_document_based=True,
        data_shape="objects",
    ),
    "iceberg": DataSourceRegistryEntry(
        type="iceberg",
        title="Apache Iceberg",
        description=(
            "Iceberg lakehouse tables through their catalog — Iceberg REST (Polaris, Nessie, "
            "Gravitino, Lakekeeper, Unity …), AWS Glue or Amazon S3 Tables — queried read-only "
            "with SQL, with partition pruning and time travel."
        ),
        config_schema=IcebergConfig,
        credentials_auth=AuthOptions(
            default="oauth2",
            by_auth={
                "oauth2": AuthVariant(title="OAuth2 Client Credentials", schema=IcebergOAuthCredentials, scopes=["system"]),
                "bearer": AuthVariant(title="Bearer Token", schema=IcebergBearerCredentials, scopes=["system", "user"]),
                "none": AuthVariant(title="No Authentication", schema=IcebergNoAuthCredentials, scopes=["system"]),
                "aws_keys": AuthVariant(title="AWS Access Key (Glue / S3 Tables)", schema=IcebergAwsKeyCredentials, scopes=["system"]),
                "aws_default": AuthVariant(title="AWS Default Chain (Glue / S3 Tables)", schema=IcebergAwsDefaultCredentials, scopes=["system"]),
            },
        ),
        client_path="app.data_sources.clients.iceberg_client.IcebergClient",
        version="beta",
    ),
    "dremio": DataSourceRegistryEntry(
        type="dremio",
        title="Dremio",
        description="Lakehouse query engine and semantic layer (Dremio Software or Dremio Cloud), queried read-only with SQL.",
        config_schema=DremioConfig,
        credentials_auth=AuthOptions(
            default="token",
            by_auth={
                "token": AuthVariant(title="Personal Access Token", schema=DremioTokenCredentials, scopes=["system", "user"]),
                "userpass": AuthVariant(title="Username / Password", schema=DremioPasswordCredentials, scopes=["system", "user"]),
            },
        ),
        client_path="app.data_sources.clients.dremio_client.DremioClient",
        version="beta",
    ),
    "hive": DataSourceRegistryEntry(
        type="hive",
        title="Apache Hive / Impala",
        description="Hadoop SQL engines over HiveServer2 — Apache Hive, Apache Impala or Spark Thrift Server — queried read-only.",
        config_schema=HiveConfig,
        credentials_auth=AuthOptions(
            default="none",
            by_auth={
                "none": AuthVariant(title="No Authentication", schema=HiveNoAuthCredentials, scopes=["system"]),
                "ldap": AuthVariant(title="LDAP Username / Password", schema=HiveLdapCredentials, scopes=["system", "user"]),
            },
        ),
        client_path="app.data_sources.clients.hive_client.HiveClient",
        version="beta",
    ),
    "dynamodb": DataSourceRegistryEntry(
        type="dynamodb",
        title="Amazon DynamoDB",
        description="Key-value and document tables on AWS, queried read-only with PartiQL.",
        config_schema=DynamoDBConfig,
        credentials_auth=AuthOptions(
            default="aws_keys",
            by_auth={
                "aws_keys": AuthVariant(title="AWS Access Key", schema=S3KeyCredentials, scopes=["system"]),
                "aws_role": AuthVariant(title="AWS Assume Role (STS)", schema=S3RoleCredentials, scopes=["system"]),
                "aws_default": AuthVariant(title="AWS Default Chain", schema=S3DefaultCredentials, scopes=["system"]),
            },
        ),
        client_path="app.data_sources.clients.dynamodb_client.DynamodbClient",
        version="beta",
    ),
    "cosmosdb": DataSourceRegistryEntry(
        type="cosmosdb",
        title="Azure Cosmos DB",
        description="Globally distributed document database (NoSQL API), queried read-only with Cosmos SQL.",
        config_schema=CosmosDBConfig,
        credentials_auth=AuthOptions(
            default="account_key",
            by_auth={
                "account_key": AuthVariant(title="Account Key", schema=CosmosDBKeyCredentials, scopes=["system"]),
                "service_principal": AuthVariant(title="Service Principal", schema=CosmosDBServicePrincipalCredentials, scopes=["system"]),
                "managed_identity": AuthVariant(title="Managed Identity", schema=CosmosDBDefaultCredentials, scopes=["system"]),
            },
        ),
        client_path="app.data_sources.clients.cosmosdb_client.CosmosdbClient",
        version="beta",
    ),
    "couchbase": DataSourceRegistryEntry(
        type="couchbase",
        title="Couchbase",
        description="JSON document database (self-managed or Capella), queried read-only with SQL++.",
        config_schema=CouchbaseConfig,
        credentials_auth=AuthOptions(
            default="userpass",
            by_auth={
                "userpass": AuthVariant(title="Username / Password", schema=CouchbaseCredentials, scopes=["system", "user"]),
            },
        ),
        client_path="app.data_sources.clients.couchbase_client.CouchbaseClient",
        version="beta",
    ),
    "cassandra": DataSourceRegistryEntry(
        type="cassandra",
        title="Apache Cassandra",
        description="Wide-column database — Apache Cassandra, ScyllaDB or Amazon Keyspaces — queried read-only with CQL.",
        config_schema=CassandraConfig,
        credentials_auth=AuthOptions(
            default="userpass",
            by_auth={
                "userpass": AuthVariant(title="Username / Password", schema=CassandraCredentials, scopes=["system", "user"]),
            },
        ),
        client_path="app.data_sources.clients.cassandra_client.CassandraClient",
        version="beta",
    ),
    "neo4j": DataSourceRegistryEntry(
        type="neo4j",
        title="Neo4j",
        description="Graph database. Query nodes and relationships with read-only Cypher.",
        config_schema=Neo4jConfig,
        credentials_auth=AuthOptions(
            default="userpass",
            by_auth={
                # Native or LDAP users (LDAP is checked by the server).
                "userpass": AuthVariant(
                    title="Username / Password",
                    schema=Neo4jCredentials,
                    scopes=["system", "user"]
                ),
                # A token from the IdP Neo4j's OIDC SSO trusts.
                "bearer": AuthVariant(
                    title="SSO access token (OIDC)",
                    schema=Neo4jBearerCredentials,
                    scopes=["system", "user"],
                ),
                # A service user that runs queries as another Neo4j user. Under
                # "Require user authentication" the impersonated user is bound
                # to a member attribute (member_mapped), never typed by members.
                "impersonation": AuthVariant(
                    title="Impersonation",
                    schema=Neo4jImpersonationCredentials,
                    scopes=["system"],
                ),
                # BOW's own Kerberos identity; system scope only.
                "kerberos": AuthVariant(
                    title="Kerberos",
                    schema=Neo4jKerberosCredentials,
                    scopes=["system"],
                ),
                # Per-user Kerberos SSO via constrained delegation, as for SQL Server.
                "kerberos_delegated": AuthVariant(
                    title="Kerberos SSO (per-user delegation)",
                    schema=Neo4jKerberosDelegatedCredentials,
                    scopes=["user"],
                ),
                "none": AuthVariant(
                    title="No Authentication",
                    schema=Neo4jNoAuthCredentials,
                    scopes=["system"],
                ),
            }
        ),
        client_path="app.data_sources.clients.neo4j_client.Neo4jClient",
        is_document_based=True,
        data_shape="objects",
        catalog_nouns=("node or relationship type", "node and relationship types"),
    ),
    "opensearch": DataSourceRegistryEntry(
        type="opensearch",
        category="infra",
        title="OpenSearch",
        description="Search and analytics engine. Query indices with the native query DSL, aggregations, or SQL.",
        config_schema=OpenSearchConfig,
        credentials_auth=AuthOptions(
            default="userpass",
            by_auth={
                "userpass": AuthVariant(
                    title="Username / Password",
                    schema=OpenSearchCredentials,
                    scopes=["system", "user"],
                ),
                "none": AuthVariant(
                    title="No Authentication",
                    schema=OpenSearchNoAuthCredentials,
                    scopes=["system"],
                ),
            },
        ),
        client_path="app.data_sources.clients.opensearch_client.OpenSearchClient",
        is_document_based=True,
        data_shape="objects",
        version="beta",
    ),
    "posthog": DataSourceRegistryEntry(
        type="posthog",
        category="services",
        title="PostHog",
        description="Product analytics platform - query events, users, sessions, and more with HogQL.",
        config_schema=PostHogConfig,
        credentials_auth=AuthOptions(
            default="api_key",
            by_auth={
                "api_key": AuthVariant(
                    title="Personal API Key",
                    schema=PostHogCredentials,
                    scopes=["system", "user"]
                )
            }
        ),
        client_path="app.data_sources.clients.posthog_client.PostHogClient",
        version="beta",
    ),
    "prometheus": DataSourceRegistryEntry(
        type="prometheus",
        category="infra",
        title="Prometheus",
        description="Time-series metrics database. Query metrics and alerts with PromQL; each metric is discovered as a table.",
        config_schema=PrometheusConfig,
        credentials_auth=AuthOptions(
            default="none",
            by_auth={
                "none": AuthVariant(
                    title="No Auth (network-gated)",
                    schema=PrometheusNoAuthCredentials,
                    scopes=["system"],
                ),
                "basic": AuthVariant(
                    title="Username / Password (Basic)",
                    schema=PrometheusBasicCredentials,
                    scopes=["system", "user"],
                ),
                "bearer": AuthVariant(
                    title="Bearer Token",
                    schema=PrometheusBearerCredentials,
                    scopes=["system", "user"],
                ),
            },
        ),
        client_path="app.data_sources.clients.prometheus_client.PrometheusClient",
        version="beta",
    ),
    "loki": DataSourceRegistryEntry(
        type="loki",
        category="infra",
        title="Grafana Loki",
        description="Log aggregation system. Search logs and count events with LogQL; each service that logs is discovered as a table.",
        config_schema=LokiConfig,
        credentials_auth=AuthOptions(
            default="none",
            by_auth={
                "none": AuthVariant(
                    title="No Auth (network-gated)",
                    schema=LokiNoAuthCredentials,
                    scopes=["system"],
                ),
                "basic": AuthVariant(
                    title="Username / Password (Basic)",
                    schema=LokiBasicCredentials,
                    scopes=["system", "user"],
                ),
                "bearer": AuthVariant(
                    title="Bearer Token",
                    schema=LokiBearerCredentials,
                    scopes=["system", "user"],
                ),
            },
        ),
        client_path="app.data_sources.clients.loki_client.LokiClient",
        version="beta",
    ),
    "jaeger": DataSourceRegistryEntry(
        type="jaeger",
        category="infra",
        title="Jaeger",
        description="Distributed tracing backend. Investigate traces and spans across services with the Query API — search by service, operation, tags, latency, and errors.",
        config_schema=JaegerConfig,
        credentials_auth=AuthOptions(
            default="none",
            by_auth={
                "none": AuthVariant(
                    title="No Auth (network-gated)",
                    schema=JaegerNoAuthCredentials,
                    scopes=["system"],
                ),
                "basic": AuthVariant(
                    title="Username / Password (Basic)",
                    schema=JaegerBasicCredentials,
                    scopes=["system", "user"],
                ),
                "bearer": AuthVariant(
                    title="Bearer Token",
                    schema=JaegerBearerCredentials,
                    scopes=["system", "user"],
                ),
            },
        ),
        client_path="app.data_sources.clients.jaeger_client.JaegerClient",
        version="beta",
    ),
    "tempo": DataSourceRegistryEntry(
        type="tempo",
        category="infra",
        title="Grafana Tempo",
        description="Distributed tracing backend. Search traces and measure latency and errors with TraceQL; each service that sends traces is discovered as a table.",
        config_schema=TempoConfig,
        credentials_auth=AuthOptions(
            default="none",
            by_auth={
                "none": AuthVariant(
                    title="No Auth (network-gated)",
                    schema=TempoNoAuthCredentials,
                    scopes=["system"],
                ),
                "basic": AuthVariant(
                    title="Username / Password (Basic)",
                    schema=TempoBasicCredentials,
                    scopes=["system", "user"],
                ),
                "bearer": AuthVariant(
                    title="Bearer Token",
                    schema=TempoBearerCredentials,
                    scopes=["system", "user"],
                ),
            },
        ),
        client_path="app.data_sources.clients.tempo_client.TempoClient",
        version="beta",
    ),
    "databricks_sql": DataSourceRegistryEntry(
        type="databricks_sql",
        title="Databricks SQL",
        description="Databricks SQL Warehouse - serverless data warehouse with Unity Catalog. Powers Genie AI/BI.",
        config_schema=DatabricksSqlConfig,
        credentials_auth=AuthOptions(
            default="pat",
            by_auth={
                "pat": AuthVariant(
                    title="Personal Access Token",
                    schema=DatabricksSqlCredentials,
                    scopes=["system", "user"]
                )
            }
        ),
        client_path="app.data_sources.clients.databricks_sql_client.DatabricksSqlClient",
    ),
    "spark_connect": DataSourceRegistryEntry(
        type="spark_connect",
        title="Spark",
        description="Run Spark SQL against a remote Spark cluster via Spark Connect (sc://). Compute runs on the cluster; BOW only sends SQL and receives results — no in-process engine on the BOW server.",
        config_schema=SparkConnectConfig,
        credentials_auth=AuthOptions(
            default="none",
            by_auth={
                "none": AuthVariant(
                    title="No Auth (network-gated, e.g. Tailscale/VPN)",
                    schema=SparkConnectNoAuthCredentials,
                    scopes=["system"]
                ),
                "token": AuthVariant(
                    title="Bearer Token",
                    schema=SparkConnectCredentials,
                    scopes=["system", "user"]
                ),
            }
        ),
        client_path="app.data_sources.clients.spark_connect_client.SparkConnectClient",
    ),
    "powerbi": DataSourceRegistryEntry(
        type="powerbi",
        category="bi",
        title="Power BI",
        description="Query Power BI semantic models via DAX. Auto-discovers workspaces, datasets, and reports.",
        config_schema=PowerBIConfig,
        credentials_auth=AuthOptions(
            default="service_principal",
            by_auth={
                "service_principal": AuthVariant(
                    title="Service Principal (Azure AD)",
                    schema=PowerBICredentials,
                    scopes=["system"]
                ),
                "oauth": AuthVariant(
                    title="Sign in with Microsoft",
                    schema=OAuthDelegatedCredentials,
                    scopes=["user"]
                ),
            }
        ),
        client_path="app.data_sources.clients.powerbi_client.PowerBIClient",
        # Catalog items are internal tables of Power BI semantic models
        # ("{Dataset}/{Table}"), not database tables — say so in the copy.
        catalog_nouns=("model table", "model tables"),
        requires_license="enterprise",
    ),
    "powerbi_report_server": DataSourceRegistryEntry(
        type="powerbi_report_server",
        category="bi",
        title="Power BI Report Server",
        description="On-prem Power BI Report Server. Discovers reports, paginated reports, shared datasets, KPIs, and upstream data-source lineage via NTLM-authenticated REST. PBIX semantic models are queryable via DuckDB over a cached Parquet snapshot (data reflects the last PBIX refresh, not live upstream — connect the upstream source directly for live data).",
        config_schema=PowerBIReportServerConfig,
        credentials_auth=AuthOptions(
            default="userpass",
            by_auth={
                "userpass": AuthVariant(
                    title="Username / Password (NTLM)",
                    schema=PowerBIReportServerCredentials,
                    scopes=["system", "user"]
                )
            }
        ),
        client_path="app.data_sources.clients.powerbi_report_server_client.PowerBIReportServerClient",
        requires_license="enterprise",
    ),
    "network_dir": DataSourceRegistryEntry(
        type="network_dir",
        category="files",
        title="Files and Directories",
        description=(
            "Browse, search and read files from a directory — a local folder or "
            "a mounted network share (SMB/NFS). Searches inside PDF, Word, "
            "PowerPoint, Excel, CSV and email files (.eml/.msg, including their "
            "attachments), and can attach files to a report."
        ),
        config_schema=NetworkDirConfig,
        credentials_auth=AuthOptions(
            default="none",
            by_auth={
                "none": AuthVariant(
                    title="No Authentication",
                    schema=NetworkDirCredentials,
                    scopes=["system"],
                )
            },
        ),
        client_path="app.data_sources.clients.network_dir_client.NetworkDirClient",
        # An admin points the connection at one directory whose catalog is the
        # single source of truth for everyone (like a SharePoint library), so
        # the catalog is shared rather than per-user. Community tier (no license
        # gate) — a plain directory connector is core functionality.
        is_document_based=True,
        data_shape="files",
        catalog_ownership="shared",
    ),
    # Code connections: one repository, read-only, served from a cached local
    # clone (app.services.repo_cache) through the same file tools as a network
    # share. Nothing in the repo is executed. Issues/PRs/pipelines are the
    # separate GitHub / GitLab / Bitbucket MCP presets.
    "github_repo": DataSourceRegistryEntry(
        type="github_repo",
        category="files",
        title="GitHub (code)",
        description=(
            "Read, search and grep the code of one GitHub repository. The repo is "
            "cloned read-only into a local cache and refreshed when stale; nothing "
            "in it is ever executed."
        ),
        setup_guide=[
            SetupStep(
                title="Create a read-only token",
                body="In GitHub go to Settings > Developer settings > Fine-grained tokens, choose the repository, and grant Contents: Read-only (Metadata: Read-only is added automatically). Public repositories need no token.",
            ),
        ],
        config_schema=GitRepoConfig,
        credentials_auth=AuthOptions(
            default="token",
            by_auth={
                "token": AuthVariant(title="Access token", schema=GitTokenCredentials, scopes=["system"]),
                "none": AuthVariant(title="Public repository", schema=GitPublicCredentials, scopes=["system"]),
            },
        ),
        client_path="app.data_sources.clients.git_repo_client.GitHubRepoClient",
        version="beta",
        is_document_based=True,
        data_shape="files",
        catalog_ownership="shared",
    ),
    "gitlab_repo": DataSourceRegistryEntry(
        type="gitlab_repo",
        category="files",
        title="GitLab (code)",
        description=(
            "Read, search and grep the code of one GitLab project (gitlab.com or "
            "self-managed). Cloned read-only into a local cache; nothing in it is "
            "ever executed."
        ),
        setup_guide=[
            SetupStep(
                title="Create a read-only token",
                body="Create a project access token (Project > Settings > Access tokens) or a personal access token with the read_repository scope. Public projects need no token. For self-managed GitLab, also fill in Server.",
            ),
        ],
        config_schema=GitRepoConfig,
        credentials_auth=AuthOptions(
            default="token",
            by_auth={
                "token": AuthVariant(title="Access token", schema=GitTokenCredentials, scopes=["system"]),
                "none": AuthVariant(title="Public project", schema=GitPublicCredentials, scopes=["system"]),
            },
        ),
        client_path="app.data_sources.clients.git_repo_client.GitLabRepoClient",
        version="beta",
        is_document_based=True,
        data_shape="files",
        catalog_ownership="shared",
    ),
    "bitbucket_repo": DataSourceRegistryEntry(
        type="bitbucket_repo",
        category="files",
        title="Bitbucket (code)",
        description=(
            "Read, search and grep the code of one Bitbucket Cloud repository. "
            "Cloned read-only into a local cache; nothing in it is ever executed."
        ),
        setup_guide=[
            SetupStep(
                title="Create an API token",
                body="In your Atlassian account go to Security > API tokens > Create API token with scopes, pick Bitbucket and grant read:repository:bitbucket. Leave Username empty. For a repository access token, set Username to x-token-auth.",
            ),
        ],
        config_schema=GitRepoConfig,
        credentials_auth=AuthOptions(
            default="token",
            by_auth={
                "token": AuthVariant(title="API token", schema=BitbucketTokenCredentials, scopes=["system"]),
                "none": AuthVariant(title="Public repository", schema=GitPublicCredentials, scopes=["system"]),
            },
        ),
        client_path="app.data_sources.clients.git_repo_client.BitbucketRepoClient",
        version="beta",
        is_document_based=True,
        data_shape="files",
        catalog_ownership="shared",
    ),
    "s3": DataSourceRegistryEntry(
        type="s3",
        category="files",
        title="Amazon S3",
        description=(
            "Browse and read files from an Amazon S3 bucket. Reads inside PDF, "
            "Word, PowerPoint, Excel, CSV and email files (.eml/.msg with their "
            "attachments), and can attach objects to a report. "
            "Large objects can be read in byte-range windows."
        ),
        config_schema=S3Config,
        # The auth-variant dropdown doubles as the credential picker: static
        # keys, keys + STS assume-role, or boto3's default chain. GCS / Azure
        # providers would slot in here as additional variants later.
        credentials_auth=AuthOptions(
            default="aws_keys",
            by_auth={
                "aws_keys": AuthVariant(
                    title="AWS Access Key",
                    schema=S3KeyCredentials,
                    scopes=["system"],
                ),
                "aws_role": AuthVariant(
                    title="AWS Assume Role (STS)",
                    schema=S3RoleCredentials,
                    scopes=["system"],
                ),
                "aws_default": AuthVariant(
                    title="AWS Default Chain",
                    schema=S3DefaultCredentials,
                    scopes=["system"],
                ),
            },
        ),
        client_path="app.data_sources.clients.s3_client.S3Client",
        # An admin points the connection at one bucket/prefix whose catalog is
        # the single source of truth for everyone (like a SharePoint library),
        # so the catalog is shared. Community tier (no license gate) — a bucket
        # is treated like a plain directory, same as network_dir.
        is_document_based=True,
        data_shape="files",
        catalog_ownership="shared",
        version="beta",
    ),
    "gcs": DataSourceRegistryEntry(
        type="gcs",
        category="files",
        title="Google Cloud Storage",
        description=(
            "Browse and read files from a Google Cloud Storage bucket. Reads inside "
            "PDF, Word, PowerPoint, Excel, CSV and email files, and can attach "
            "objects to a report. Large objects can be read in byte-range windows."
        ),
        config_schema=GCSConfig,
        credentials_auth=AuthOptions(
            default="service_account",
            by_auth={
                "service_account": AuthVariant(
                    title="Service Account Key",
                    schema=GCSServiceAccountCredentials,
                    scopes=["system"],
                ),
                "adc": AuthVariant(
                    title="Application Default Credentials",
                    schema=GCSDefaultCredentials,
                    scopes=["system"],
                ),
            },
        ),
        client_path="app.data_sources.clients.gcs_client.GCSClient",
        # Same shape as s3: one admin-scoped bucket/prefix is the catalog of
        # truth for everyone; community tier like network_dir.
        is_document_based=True,
        data_shape="files",
        catalog_ownership="shared",
        version="beta",
    ),
    "azure_blob": DataSourceRegistryEntry(
        type="azure_blob",
        category="files",
        title="Azure Blob Storage",
        description=(
            "Browse and read files from an Azure Blob Storage container (Data Lake "
            "Storage Gen2 included). Reads inside PDF, Word, PowerPoint, Excel, CSV "
            "and email files, and can attach objects to a report. Large objects can "
            "be read in byte-range windows."
        ),
        config_schema=AzureBlobConfig,
        credentials_auth=AuthOptions(
            default="connection_string",
            by_auth={
                "connection_string": AuthVariant(
                    title="Connection String",
                    schema=AzureBlobConnectionStringCredentials,
                    scopes=["system"],
                ),
                "account_key": AuthVariant(
                    title="Account Key",
                    schema=AzureBlobAccountKeyCredentials,
                    scopes=["system"],
                ),
                "sas": AuthVariant(
                    title="SAS Token",
                    schema=AzureBlobSasCredentials,
                    scopes=["system"],
                ),
                "service_principal": AuthVariant(
                    title="Service Principal",
                    schema=AzureBlobServicePrincipalCredentials,
                    scopes=["system"],
                ),
                "managed_identity": AuthVariant(
                    title="Managed Identity",
                    schema=AzureBlobDefaultCredentials,
                    scopes=["system"],
                ),
            },
        ),
        client_path="app.data_sources.clients.azure_blob_client.AzureBlobClient",
        is_document_based=True,
        data_shape="files",
        catalog_ownership="shared",
        version="beta",
    ),
    "qvd": DataSourceRegistryEntry(
        type="qvd",
        category="files",
        title="Qlik (QVD / QVF)",
        description=(
            "Query Qlik data (.qvd) files with SQL, and read Qlik Sense app (.qvf) files — "
            "load script, data model, master measures and dimensions, sheets — as app definitions."
        ),
        config_schema=QVDConfig,
        credentials_auth=AuthOptions(
            default="none",
            by_auth={
                "none": AuthVariant(
                    title="No Authentication",
                    schema=QVDCredentials,
                    scopes=["system"]
                )
            }
        ),
        client_path="app.data_sources.clients.qvd_client.QVDClient",
        requires_license="enterprise",
    ),
    "pbix": DataSourceRegistryEntry(
        type="pbix",
        category="files",
        title="Power BI (.pbix)",
        description=(
            "Query Power BI (.pbix) files with SQL. Point at file paths or glob patterns; "
            "each file's embedded semantic model becomes queryable tables (data reflects "
            "the last refresh saved into the file)."
        ),
        config_schema=PBIXConfig,
        credentials_auth=AuthOptions(
            default="none",
            by_auth={
                "none": AuthVariant(
                    title="No Authentication",
                    schema=PBIXCredentials,
                    scopes=["system"]
                )
            }
        ),
        client_path="app.data_sources.clients.pbix_client.PBIXClient",
        catalog_nouns=("model table", "model tables"),
    ),
    "csv": DataSourceRegistryEntry(
        type="csv",
        category="files",
        title="CSV",
        description="Query CSV (.csv) files with SQL. Point at file paths or glob patterns; each file becomes a table.",
        config_schema=CSVConfig,
        credentials_auth=AuthOptions(
            default="none",
            by_auth={
                "none": AuthVariant(
                    title="No Authentication",
                    schema=CSVCredentials,
                    scopes=["system"]
                )
            }
        ),
        client_path="app.data_sources.clients.csv_client.CSVClient",
    ),
    "qlik_sense": DataSourceRegistryEntry(
        type="qlik_sense",
        category="bi",
        title="Qlik Sense",
        description=(
            "Live Qlik Sense Cloud connector: discover apps (models) via REST and "
            "run hypercube queries against them via the Qlik Engine API (QIX) over WebSocket."
        ),
        config_schema=QlikSenseConfig,
        credentials_auth=AuthOptions(
            default="api_key",
            by_auth={
                "api_key": AuthVariant(
                    title="API Key",
                    schema=QlikSenseApiKeyCredentials,
                    scopes=["system", "user"],
                ),
                "oauth_m2m": AuthVariant(
                    title="OAuth 2.0 (Client Credentials)",
                    schema=QlikSenseOAuthM2MCredentials,
                    scopes=["system", "user"],
                ),
            },
        ),
        client_path="app.data_sources.clients.qlik_sense_client.QlikSenseClient",
        requires_license="enterprise",
    ),
    "qlik_sense_onprem": DataSourceRegistryEntry(
        type="qlik_sense_onprem",
        category="bi",
        title="Qlik Sense (on-prem)",
        description=(
            "Live Qlik Sense Enterprise on Windows connector: discover streams and apps via the "
            "Qlik Repository Service, extract the data model, master measures and lineage, and "
            "run hypercube queries via the Qlik Engine API (QIX) over WebSocket."
        ),
        config_schema=QlikSenseOnPremConfig,
        credentials_auth=AuthOptions(
            default="certificate",
            by_auth={
                # The certificate is admin-equivalent on the Qlik site, so it is
                # system-scope only — per-user auth must never mean handing the
                # site certificate to every user.
                "certificate": AuthVariant(
                    title="Client Certificate (mutual TLS)",
                    schema=QlikSenseOnPremCertCredentials,
                    scopes=["system"],
                ),
            },
        ),
        # Per-user auth is "member_mapped": the admin binds User Directory /
        # User ID to member attributes on this form, and each member acts as
        # their own Qlik account with the connection's certificate. Members
        # never name the account themselves (services/member_identity.py).
        client_path="app.data_sources.clients.qlik_sense_onprem_client.QlikSenseOnPremClient",
        requires_license="enterprise",
    ),
    "documentum": DataSourceRegistryEntry(
        type="documentum",
        category="files",
        title="OpenText Documentum",
        description=(
            "Read and search documents in an OpenText Documentum repository through Documentum REST "
            "Services. Documentum ACLs apply to every read; per-user access via OTDS impersonation or sign-in."
        ),
        config_schema=DocumentumConfig,
        credentials_auth=AuthOptions(
            default="userpass",
            by_auth={
                # Repository user/password (HTTP Basic). Per user, this is the
                # bring-your-own-password path; it does not work for Entra-only
                # OTDS users, who have no password OTDS can validate.
                "userpass": AuthVariant(title="Username / Password", schema=DocumentumUserPassCredentials, scopes=["system", "user"]),
                # A confidential OTDS OAuth client acting as its service user.
                # System scope only — the client secret is admin-equivalent.
                "otds_client": AuthVariant(title="OTDS OAuth client (service identity)", schema=DocumentumOtdsClientCredentials, scopes=["system"]),
                # Per-user overlay: the user contributes only their login; the
                # connection's OTDS client mints a token FOR them (token
                # exchange), so Documentum runs the session as that user.
                "otds_impersonation": AuthVariant(title="OTDS impersonation (uses the connection's OAuth client)", schema=DocumentumImpersonationCredentials, scopes=["user"], overlay=True),
                # Per-user OTDS sign-in (authorization code); needs the OTDS
                # client on the connection's system credentials.
                "oauth": AuthVariant(title="Sign in with OTDS", schema=_DocumentumOAuthCredentials, scopes=["user"]),
            },
        ),
        client_path="app.data_sources.clients.documentum_client.DocumentumClient",
        is_document_based=True,
        data_shape="files",
        catalog_ownership="shared",
        requires_license="enterprise",
        version="beta",
    ),
    "kms_lighthouse": DataSourceRegistryEntry(
        type="kms_lighthouse",
        category="files",
        title="KMS Lighthouse",
        description=(
            "Search and read KMS Lighthouse knowledge articles and decision-tree scenarios (read-only, live). "
            "KMS permissions apply to every call; per-user access with each person's own KMS login or token."
        ),
        config_schema=KmsLighthouseConfig,
        credentials_auth=AuthOptions(
            default="token",
            by_auth={
                "token": AuthVariant(title="API token (Bearer)", schema=KmsLighthouseTokenCredentials, scopes=["system", "user"]),
                "userpass": AuthVariant(
                    title="Password in URL (undocumented)",
                    schema=KmsLighthouseUserPassCredentials, scopes=["system", "user"],
                ),
                # The documented hash login: one "API users" secret key for the
                # organization, each member signed in by their BOW login email.
                # Admin-only to configure; members bring nothing. Each member's
                # file list is their own (when the connection indexes one).
                "secret_key": AuthVariant(
                    title="Secret key (sign-in by email)",
                    schema=KmsLighthouseSecretKeyCredentials, scopes=["system"],
                    member_identity="email", catalog_ownership="per_user",
                    description=(
                        "One secret key for the whole organization. Each member is signed in to KMS "
                        "with their own BOW login email; nobody enters a KMS password."
                    ),
                ),
            },
        ),
        client_path="app.data_sources.clients.kms_lighthouse_client.KmsLighthouseClient",
        is_document_based=True,
        data_shape="files",
        # No catalog (ADR-1): search and browse are live, per identity.
        catalog_ownership="none",
        catalog_nouns=("document", "documents"),
        requires_license="enterprise",
        version="beta",
    ),
    "confluence_dc": DataSourceRegistryEntry(
        type="confluence_dc",
        category="files",
        title="Confluence Data Center (on-prem)",
        description=(
            "Search and read pages and blog posts from a self-hosted Confluence Data Center or Server "
            "(read-only, live). Confluence permissions apply to every call; per-user access with each "
            "person's own personal access token or login."
        ),
        config_schema=ConfluenceDcConfig,
        credentials_auth=AuthOptions(
            default="token",
            by_auth={
                "token": AuthVariant(title="Personal access token (Bearer)", schema=ConfluenceDcTokenCredentials,
                                     scopes=["system", "user"]),
                "userpass": AuthVariant(title="Username and password (Basic)", schema=ConfluenceDcUserPassCredentials,
                                        scopes=["system", "user"]),
            },
        ),
        client_path="app.data_sources.clients.confluence_dc_client.ConfluenceDcClient",
        is_document_based=True,
        data_shape="files",
        # No catalog: search (CQL) and browse are live, per identity, like KMS Lighthouse.
        catalog_ownership="none",
        catalog_nouns=("page", "pages"),
        requires_license="enterprise",
        version="beta",
    ),
    "sharepoint_onprem": DataSourceRegistryEntry(
        type="sharepoint_onprem",
        category="files",
        title="SharePoint Server (on-prem)",
        description="Read and search SharePoint Server document libraries using NTLM or Kerberos. No Microsoft Graph or Entra app required.",
        config_schema=SharePointOnpremConfig,
        credentials_auth=AuthOptions(default="ntlm", by_auth={
            "ntlm": AuthVariant(title="Windows credentials (NTLM)", schema=SharePointOnpremNtlmCredentials, scopes=["system", "user"]),
            "kerberos": AuthVariant(title="Kerberos service account (mounted keytab / ticket cache)", schema=SharePointOnpremKerberosCredentials, scopes=["system"]),
        }),
        client_path="app.data_sources.clients.sharepoint_onprem_client.SharepointOnpremClient",
        is_document_based=True,
        data_shape="files",
        catalog_ownership="shared",
        requires_license="enterprise",
    ),
    "sharepoint_onprem_lists": DataSourceRegistryEntry(
        type="sharepoint_onprem_lists",
        category="files",
        title="SharePoint Server Lists (on-prem)",
        description="Query SharePoint Server lists as tables using NTLM or Kerberos — every list on a site becomes a table with typed columns. No Microsoft Graph or Entra app required.",
        config_schema=SharePointOnpremListsConfig,
        # Same Windows sign-in as the on-prem files connector: a service
        # account for the whole organization, or each user's own domain login
        # so SharePoint's list permissions apply per person.
        credentials_auth=AuthOptions(default="ntlm", by_auth={
            "ntlm": AuthVariant(title="Windows credentials (NTLM)", schema=SharePointOnpremNtlmCredentials, scopes=["system", "user"]),
            "kerberos": AuthVariant(title="Kerberos service account (mounted keytab / ticket cache)", schema=SharePointOnpremKerberosCredentials, scopes=["system"]),
        }),
        client_path="app.data_sources.clients.sharepoint_onprem_lists_client.SharepointOnpremListsClient",
        # Tables shape, like `sharepoint_lists`: lists carry typed columns and
        # are queried with execute_query specs. The site's lists are one
        # universe; per-user overlays are permission-filtered subsets.
        data_shape="tables",
        catalog_ownership="shared",
        catalog_nouns=("list", "lists"),
        requires_license="enterprise",
    ),
    "sharepoint": DataSourceRegistryEntry(
        type="sharepoint",
        category="files",
        title="SharePoint",
        description="Read and analyze files from SharePoint document libraries — Excel, CSV, and documents become available to the agent.",
        config_schema=SharePointConfig,
        # Default captures the admin's Entra app credentials (tenant, client_id,
        # client_secret) — these are required by the OAuth flow even when each
        # user signs in individually. The "oauth" variant is the per-user flow
        # that consumes the admin app credentials at runtime.
        credentials_auth=AuthOptions(
            default="service_principal",
            by_auth={
                "service_principal": AuthVariant(
                    title="Entra ID App (Service Principal)",
                    schema=SharePointCredentials,
                    scopes=["system", "user"],
                ),
                "oauth": AuthVariant(
                    title="Sign in with Microsoft",
                    schema=OAuthDelegatedCredentials,
                    scopes=["user"],
                ),
            },
        ),
        client_path="app.data_sources.clients.graph_drive_client.SharepointClient",
        # SharePoint catalog is shared (admin curates a site/library); each
        # user's overlay is an ACL-filtered subset of that catalog.
        is_document_based=True,
        data_shape="files",
        catalog_ownership="shared",
        requires_license="enterprise",
    ),
    "intune": DataSourceRegistryEntry(
        type="intune",
        category="infra",
        title="Microsoft Intune",
        description="Query Intune device management — managed devices, compliance status per policy, configuration profiles, apps, discovered software and Autopilot — read-only through Microsoft Graph.",
        config_schema=IntuneConfig,
        credentials_auth=AuthOptions(default="service_principal", by_auth={
            # App-only (client credentials) with read-only Graph application
            # permissions. Intune data is tenant-wide inventory, so there is no
            # per-user variant: a delegated token would need the user to hold
            # an Intune RBAC role, which is an admin-only shape anyway.
            "service_principal": AuthVariant(
                title="Entra ID App (Service Principal)",
                schema=IntuneCredentials,
                scopes=["system"],
            ),
        }),
        client_path="app.data_sources.clients.intune_client.IntuneClient",
        data_shape="tables",
        catalog_ownership="shared",
        version="beta",
    ),
    "sharepoint_lists": DataSourceRegistryEntry(
        type="sharepoint_lists",
        category="files",
        title="SharePoint Lists",
        description="Query SharePoint lists as tables — every list on a site becomes a queryable table with typed columns and OData filters.",
        config_schema=SharePointListsConfig,
        # Same auth shape as the SharePoint files connector: the admin's Entra
        # app credentials power both the (optional) app-only catalog crawl and
        # the per-user "Sign in with Microsoft" flow. Unlike drives, Graph list
        # reads DO work app-only when the app holds Sites.Read.All application
        # permission — delegated sign-in is the default, not a requirement.
        credentials_auth=AuthOptions(
            default="service_principal",
            by_auth={
                "service_principal": AuthVariant(
                    title="Entra ID App (Service Principal)",
                    schema=SharePointListsCredentials,
                    scopes=["system", "user"],
                ),
                "oauth": AuthVariant(
                    title="Sign in with Microsoft",
                    schema=OAuthDelegatedCredentials,
                    scopes=["user"],
                ),
            },
        ),
        client_path="app.data_sources.clients.graph_list_client.SharepointListsClient",
        # Tables shape — lists carry typed columns and are queried via
        # execute_query specs, so the standard tables agent path (schema
        # context + create_data) applies. Catalog is shared: the site's lists
        # are one universe; per-user overlays are ACL-filtered subsets.
        data_shape="tables",
        catalog_ownership="shared",
        catalog_nouns=("list", "lists"),
        requires_license="enterprise",
    ),
    "onedrive": DataSourceRegistryEntry(
        type="onedrive",
        category="files",
        title="OneDrive",
        description="Read and analyze files from your OneDrive — Excel, CSV, and documents become available to the agent.",
        config_schema=OneDriveConfig,
        credentials_auth=AuthOptions(
            default="service_principal",
            by_auth={
                "service_principal": AuthVariant(
                    title="Entra ID App (Service Principal)",
                    schema=OneDriveCredentials,
                    scopes=["system", "user"],
                ),
                "oauth": AuthVariant(
                    title="Sign in with Microsoft",
                    schema=OAuthDelegatedCredentials,
                    scopes=["user"],
                ),
            },
        ),
        client_path="app.data_sources.clients.graph_drive_client.OnedriveClient",
        # Agent-attachable data source whose catalog is per-user-owned: each
        # user's OneDrive is fully independent (not a subset of an admin
        # universe). Admin save just registers the OAuth app; per-user
        # catalog is fetched after each user signs in.
        is_document_based=True,
        data_shape="files",
        catalog_ownership="per_user",
        ui_form="integration",
    ),
    "onenote": DataSourceRegistryEntry(
        type="onenote",
        category="services",
        title="OneNote",
        description="Read and search Microsoft OneNote notebooks — pages become available to the agent to search, grep and read, including their embedded images.",
        config_schema=OneNoteConfig,
        # OAUTH ONLY — and deliberately so. Microsoft retired app-only tokens
        # for the OneNote Graph APIs on 2025-03-31 with no replacement planned,
        # so unlike SharePoint there is no service-principal variant that could
        # ever work. The admin still supplies the Entra app (tenant/client/
        # secret) via the OAuth credentials; each user then signs in.
        credentials_auth=AuthOptions(
            default="oauth",
            by_auth={
                "oauth": AuthVariant(
                    title="Sign in with Microsoft",
                    # NOT the empty OAuthDelegatedCredentials the other Microsoft
                    # connectors use for this variant: they collect the Entra app
                    # under a `service_principal` variant that OneNote cannot
                    # offer, so the app registration is captured here or the
                    # authorize route has no client_id to run with.
                    schema=OneNoteCredentials,
                    scopes=["system", "user"],
                ),
            },
        ),
        client_path="app.data_sources.clients.graph_onenote_client.OnenoteClient",
        # SHARED, not per_user — the opposite of OneDrive. A OneNote deployment
        # is typically a team knowledge base that many users can see, so a
        # per-user catalog would index the same notebook once per user and
        # store N copies of identical page text. Shared + the union rule (a
        # per-user crawl may only ADD rows, never prune) means the first
        # crawler populates the catalog and everyone else's crawl is skipped by
        # the incremental `prior_catalog` check. It also keeps the connection
        # eligible for scheduled reindex, which per-user catalogs skip.
        is_document_based=True,
        data_shape="files",
        catalog_ownership="shared",
        ui_form="integration",
        catalog_nouns=("page", "pages"),
        requires_license="enterprise",
    ),
    "outlook_mail": DataSourceRegistryEntry(
        type="outlook_mail",
        category="services",
        title="Outlook Mail",
        description="Read and search your Outlook / Microsoft 365 email — messages become available to the agent to search and read. A shared mailbox can be indexed (emails, or emails and attachments) so questions are answered from its whole history. Calendar tools (list events, find meeting times, create and answer invitations) can be turned on per connection.",
        setup_guide=[
            SetupStep(
                title="Register an app in Microsoft Entra",
                body="In the Microsoft Entra admin center go to App registrations > New registration. Choose \"Accounts in this organizational directory only\". From the app's Overview, copy the Directory (tenant) ID and the Application (client) ID into the fields below.",
            ),
            SetupStep(
                title="Add the redirect URI",
                body="In the app go to Authentication > Add a platform > Web and paste this redirect URI.",
                code=SETUP_GUIDE_REDIRECT_URI,
                language="text",
            ),
            SetupStep(
                title="Grant Microsoft Graph permissions",
                body="In API permissions > Add a permission > Microsoft Graph > Delegated permissions, add Mail.Read, User.Read, offline_access, openid and profile. To let agents move, draft or send email, also add Mail.ReadWrite and Mail.Send. To let agents read the calendar and find meeting times, add Calendars.Read; to let them create, change, answer or cancel events, add Calendars.ReadWrite. Then click \"Grant admin consent\" so users are not asked to approve the app. With Delegated permissions only, the connector reads only the signed-in user's mailbox.",
            ),
            SetupStep(
                title="Optional: a shared mailbox and its search index",
                body="To read one shared or team mailbox for everyone, enter its address under Shared mailbox and add the Delegated permission Mail.Read.Shared (and Mail.ReadWrite.Shared / Mail.Send.Shared for the write actions); Microsoft 365 still only lets people in who have access to that mailbox. A search index can then be turned on for it, for emails only or for emails and the text of their attachments. With Delegated permissions the index is refreshed with the sign-in of the admin who last pressed Reindex. To refresh it on a schedule without anyone's sign-in, also add the Application permission Mail.Read and limit it to that mailbox with an application access policy in Exchange Online.",
            ),
            SetupStep(
                title="Create a client secret",
                body="In Certificates & secrets > New client secret, create a secret and copy its Value (not the Secret ID) into Client Secret below. You can't view the value again later.",
            ),
        ],
        config_schema=OutlookMailConfig,
        credentials_auth=AuthOptions(
            default="service_principal",
            by_auth={
                "service_principal": AuthVariant(
                    title="Entra ID App (Service Principal)",
                    schema=OneDriveCredentials,
                    scopes=["system", "user"],
                ),
                "oauth": AuthVariant(
                    title="Sign in with Microsoft",
                    schema=OAuthDelegatedCredentials,
                    scopes=["user"],
                ),
            },
        ),
        # Messages reuse the existing file-payload transport internally, while
        # capability gating exposes the mail-named agent tools.
        client_path="app.data_sources.clients.graph_mail_client.GraphMailClient",
        is_document_based=True,
        data_shape="files",
        catalog_ownership="per_user",
        ui_form="integration",
        catalog_nouns=("message", "messages"),
    ),
    "exchange_onprem": DataSourceRegistryEntry(
        type="exchange_onprem",
        category="services",
        title="Exchange Server (on-prem)",
        description="Read and search mail on your own Exchange server, including shared team mailboxes, using NTLM or Kerberos. Calendar reads (events, free/busy) can be turned on per connection. No cloud tenant or app registration required.",
        config_schema=ExchangeOnpremConfig,
        credentials_auth=AuthOptions(default="ntlm", by_auth={
            "ntlm": AuthVariant(title="Windows credentials (NTLM)", schema=ExchangeOnpremNtlmCredentials, scopes=["system", "user"]),
            "kerberos": AuthVariant(title="Kerberos service account (mounted keytab / ticket cache)", schema=ExchangeOnpremKerberosCredentials, scopes=["system"]),
        }),
        # Mail vocabulary: the client declares the mail capabilities, so the
        # agent gets list_emails / search_email / read_email. Messages reuse
        # the file-payload transport internally, like the other mail sources.
        client_path="app.data_sources.clients.exchange_onprem_client.ExchangeOnpremClient",
        is_document_based=True,
        data_shape="files",
        # No catalog of tables. Lists and reads are live, with the connection's
        # Windows identity; the optional search index (`mail_index`) is built
        # by the same refresh that would index a catalog.
        catalog_ownership="none",
        catalog_nouns=("message", "messages"),
        # Each user signing in reads their own mailbox: a connector. A service
        # account reading a team inbox is the org's curated source: an agent.
        personal_connector=True,
        # Per-user: each member reads with their own Windows account, so no
        # shared account is asked for.
        user_auth_without_system_credentials=True,
        requires_license="enterprise",
        version="beta",
    ),
    "teams_messages": DataSourceRegistryEntry(
        type="teams_messages",
        category="services",
        title="Microsoft Teams",
        description="Search and read Microsoft Teams channel conversations and chats, live, with each user's own access — nothing is copied or indexed.",
        config_schema=TeamsMessagesConfig,
        credentials_auth=AuthOptions(
            default="service_principal",
            by_auth={
                "service_principal": AuthVariant(
                    title="Entra ID App (Service Principal)",
                    schema=OneDriveCredentials,
                    scopes=["system", "user"],
                ),
                "oauth": AuthVariant(
                    title="Sign in with Microsoft",
                    schema=OAuthDelegatedCredentials,
                    scopes=["user"],
                ),
            },
        ),
        # Messages reuse the file-payload transport internally (like Outlook);
        # capability gating exposes the chat-named agent tools instead.
        client_path="app.data_sources.clients.graph_teams_client.GraphTeamsClient",
        is_document_based=True,
        data_shape="files",
        catalog_ownership="per_user",
        ui_form="integration",
        catalog_nouns=("message", "messages"),
    ),
    "slack_messages": DataSourceRegistryEntry(
        type="slack_messages",
        category="services",
        title="Slack",
        description="Search and read Slack channels and DMs, live, with each user's own access — nothing is copied or indexed.",
        config_schema=SlackMessagesConfig,
        credentials_auth=AuthOptions(
            default="oauth_app",
            by_auth={
                "oauth_app": AuthVariant(
                    title="Slack App (OAuth)",
                    schema=SlackCredentials,
                    scopes=["system", "user"],
                ),
                "oauth": AuthVariant(
                    title="Sign in with Slack",
                    schema=OAuthDelegatedCredentials,
                    scopes=["user"],
                ),
            },
        ),
        # Messages reuse the file-payload transport internally (like Teams);
        # capability gating exposes the chat-named agent tools instead.
        client_path="app.data_sources.clients.slack_messages_client.SlackMessagesClient",
        is_document_based=True,
        data_shape="files",
        catalog_ownership="per_user",
        ui_form="integration",
        catalog_nouns=("message", "messages"),
    ),
    "gmail_mail": DataSourceRegistryEntry(
        type="gmail_mail",
        category="services",
        title="Gmail",
        description="Read and search your Gmail inbox securely using your own Google account.",
        config_schema=GmailConfig,
        credentials_auth=AuthOptions(
            default="oauth_app",
            by_auth={
                "oauth_app": AuthVariant(
                    title="Google OAuth Client",
                    schema=GmailCredentials,
                    scopes=["system", "user"],
                ),
                "oauth": AuthVariant(
                    title="Sign in with Google",
                    schema=OAuthDelegatedCredentials,
                    scopes=["user"],
                ),
            },
        ),
        client_path="app.data_sources.clients.gmail_mail_client.GmailMailClient",
        is_document_based=True,
        data_shape="files",
        catalog_ownership="per_user",
        ui_form="integration",
        catalog_nouns=("message", "messages"),
    ),
    "google_drive": DataSourceRegistryEntry(
        type="google_drive",
        category="files",
        title="Google Drive",
        description="Read and analyze files from your Google Drive — Sheets, Excel, CSV, and documents become available to the agent.",
        config_schema=GoogleDriveConfig,
        credentials_auth=AuthOptions(
            default="oauth_app",
            by_auth={
                "oauth_app": AuthVariant(
                    title="Google OAuth Client",
                    schema=GoogleDriveCredentials,
                    scopes=["system", "user"],
                ),
                "oauth": AuthVariant(
                    title="Sign in with Google",
                    schema=OAuthDelegatedCredentials,
                    scopes=["user"],
                ),
                # Purely shared: one Google identity for everyone. Users see
                # whatever was shared with the service account's email; no
                # per-user sign-in and no per-user Drive permissions.
                "service_account": AuthVariant(
                    title="Service Account (shared)",
                    schema=GoogleDriveServiceAccountCredentials,
                    scopes=["system"],
                    catalog_ownership="shared",
                ),
            },
        ),
        client_path="app.data_sources.clients.google_drive_client.GoogleDriveClient",
        is_document_based=True,
        data_shape="files",
        catalog_ownership="per_user",
        ui_form="integration",
    ),
    "ms_fabric": DataSourceRegistryEntry(
        type="ms_fabric",
        category="bi",
        title="Microsoft Fabric",
        description="Microsoft Fabric Warehouse and Lakehouse SQL endpoints with Azure AD authentication.",
        config_schema=MSFabricConfig,
        credentials_auth=AuthOptions(
            default="service_principal",
            by_auth={
                "service_principal": AuthVariant(
                    title="Service Principal (Azure AD)",
                    schema=MSFabricCredentials,
                    scopes=["system"]
                ),
                "oauth": AuthVariant(
                    title="Sign in with Microsoft",
                    schema=OAuthDelegatedCredentials,
                    scopes=["user"]
                ),
            }
        ),
        client_path="app.data_sources.clients.ms_fabric_client.MsFabricClient",
    ),
    "sybase": DataSourceRegistryEntry(
        type="sybase",
        title="Sybase SQL Anywhere",
        description="SAP/Sybase SQL Anywhere relational database, connected via FreeTDS over TDS protocol.",
        config_schema=SybaseConfig,
        credentials_auth=AuthOptions(default="userpass", by_auth={
            "userpass": AuthVariant(title="Username / Password", schema=SQLCredentials, scopes=["system", "user"])
        }),
        client_path=None,
        requires_license="enterprise",
    ),
    "timbr": DataSourceRegistryEntry(
        type="timbr",
        category="bi",
        title="Timbr AI",
        description="Ontology-based semantic layer. Query concepts, properties, relationships, and measures via SQL.",
        config_schema=TimbrConfig,
        credentials_auth=AuthOptions(
            default="api_key",
            by_auth={
                "api_key": AuthVariant(
                    title="API Key",
                    schema=TimbrTokenCredentials,
                    scopes=["system", "user"],
                )
            }
        ),
        client_path="app.data_sources.clients.timbr_client.TimbrClient",
        requires_license="enterprise",
    ),
    "timbr_a2a": DataSourceRegistryEntry(
        type="timbr_a2a",
        category="bi",
        title="Timbr A2A",
        description="Agent-to-Agent semantic layer. Send natural-language prompts and get structured results.",
        config_schema=TimbrA2AConfig,
        credentials_auth=AuthOptions(
            default="api_key",
            by_auth={
                "api_key": AuthVariant(
                    title="API Key",
                    schema=TimbrA2ATokenCredentials,
                    scopes=["system", "user"],
                )
            }
        ),
        client_path="app.data_sources.clients.timbr_a2a_client.TimbrA2aClient",
        requires_license="enterprise",
        dev_only=True,
    ),
    "sisense": DataSourceRegistryEntry(
        type="sisense",
        category="bi",
        title="Sisense",
        description="Query Sisense ElastiCubes and live models via SQL. Auto-discovers data models, tables, and dashboards.",
        config_schema=SisenseConfig,
        credentials_auth=AuthOptions(
            default="userpass",
            by_auth={
                "userpass": AuthVariant(
                    title="Username / Password",
                    schema=SisenseCredentials,
                    scopes=["system", "user"]
                )
            }
        ),
        client_path="app.data_sources.clients.sisense_client.SisenseClient",
        requires_license="enterprise",
    ),
    "oracle_bi": DataSourceRegistryEntry(
        type="oracle_bi",
        category="bi",
        title="Oracle BI",
        description="Query Oracle BI subject areas via Logical SQL. Works with OBIEE 11g/12c, Oracle Analytics Server, and Oracle Analytics Cloud.",
        config_schema=OracleBIConfig,
        credentials_auth=AuthOptions(
            default="userpass",
            by_auth={
                "userpass": AuthVariant(
                    title="Username / Password",
                    schema=OracleBICredentials,
                    scopes=["system", "user"],
                )
            },
        ),
        client_path="app.data_sources.clients.oracle_bi_client.OracleBIClient",
        requires_license="enterprise",
    ),
    "infor_olap": DataSourceRegistryEntry(
        type="infor_olap",
        category="bi",
        title="Infor OLAP",
        description="Query Infor d/EPM OLAP cubes via MDX over the XMLA Provider. Works with on-premise Infor OLAP / Infor BI (25.x).",
        config_schema=InforOlapConfig,
        credentials_auth=AuthOptions(
            default="userpass",
            by_auth={
                "userpass": AuthVariant(
                    title="Username / Password",
                    schema=InforOlapCredentials,
                    scopes=["system", "user"],
                ),
                "ion_oauth": AuthVariant(
                    title="ION API Gateway",
                    schema=InforOlapIonCredentials,
                    scopes=["system"],
                ),
            },
        ),
        client_path="app.data_sources.clients.infor_olap_client.InforOlapClient",
        requires_license="enterprise",
    ),
    "infor_epm": DataSourceRegistryEntry(
        type="infor_epm",
        category="bi",
        title="Infor EPM (Application Engine)",
        description=(
            "Query Infor d/EPM OLAP cubes via MDX through Application Engine processes published on the "
            "ION API Gateway. Uses IFS/OAuth2 authentication — no OLAP Basic credentials required."
        ),
        config_schema=InforEpmConfig,
        credentials_auth=AuthOptions(
            default="ion_oauth",
            by_auth={
                "ion_oauth": AuthVariant(
                    title="ION API Gateway",
                    schema=InforEpmIonCredentials,
                    scopes=["system"],
                ),
                "ion_service_account": AuthVariant(
                    title="ION Service Account",
                    schema=InforEpmServiceAccountCredentials,
                    scopes=["system"],
                ),
                "bearer_token": AuthVariant(
                    title="Bearer Token (testing)",
                    schema=InforEpmTokenCredentials,
                    scopes=["system"],
                ),
            },
        ),
        client_path="app.data_sources.clients.infor_epm_client.InforEpmClient",
        requires_license="enterprise",
    ),
    "analysis_services": DataSourceRegistryEntry(
        type="analysis_services",
        category="bi",
        title="Microsoft Analysis Services",
        description="Query SSAS cubes and models via MDX or DAX over XMLA. Supports both Multidimensional (MDX) and Tabular (DAX/MDX) models.",
        config_schema=AnalysisServicesConfig,
        credentials_auth=AuthOptions(
            default="userpass",
            by_auth={
                "userpass": AuthVariant(
                    title="Username / Password",
                    schema=AnalysisServicesCredentials,
                    scopes=["system", "user"],
                )
            },
        ),
        client_path="app.data_sources.clients.analysis_services_client.AnalysisServicesClient",
        requires_license="enterprise",
    ),
    "mcp": DataSourceRegistryEntry(
        type="mcp",
        category="custom",
        title="MCP Server",
        description="Connect to a Model Context Protocol server to access external tools for discovery, knowledge, and data ingestion.",
        config_schema=MCPConfig,
        credentials_auth=AuthOptions(
            default="none",
            by_auth={
                "none": AuthVariant(
                    title="No Auth",
                    schema=MCPNoAuthCredentials,
                    scopes=["system"],
                ),
                "bearer": AuthVariant(
                    title="Bearer Token",
                    schema=MCPBearerCredentials,
                    scopes=["system", "user"],
                ),
                "api_key": AuthVariant(
                    title="API Key",
                    schema=CustomAPIKeyCredentials,
                    scopes=["system", "user"],
                ),
                "basic": AuthVariant(
                    title="Email + API token (Basic)",
                    schema=MCPBasicCredentials,
                    scopes=["system", "user"],
                ),
                "oauth_app": AuthVariant(
                    title="OAuth Client (admin-configured)",
                    schema=MCPOAuthAppCredentials,
                    scopes=["system", "user"],
                ),
                "oauth": AuthVariant(
                    title="Sign in (per-user OAuth)",
                    schema=OAuthDelegatedCredentials,
                    scopes=["user"],
                ),
            },
        ),
        client_path="app.data_sources.clients.mcp_client.McpClient",
        version="beta",
        is_connection=False,
        data_shape="tools",
        catalog_ownership="none",
        ui_form="mcp",
    ),
    "browser": DataSourceRegistryEntry(
        type="browser",
        category="services",
        title="Browser",
        description=(
            "Let agents browse a specific set of web pages — read content, follow "
            "links, and download files. Scoped to the URLs you list; no login."
        ),
        config_schema=BrowserConfig,
        credentials_auth=AuthOptions(
            default="none",
            by_auth={
                "none": AuthVariant(
                    title="No Auth",
                    schema=BrowserNoAuthCredentials,
                    scopes=["system"],
                ),
            },
        ),
        client_path="app.data_sources.clients.browser_client.BrowserClient",
        version="beta",
        is_connection=False,
        data_shape="tools",
        catalog_ownership="none",
        ui_form="browser",
    ),
    "remote_ssh": DataSourceRegistryEntry(
        type="remote_ssh", title="Remote Server (SSH)", category="infra",
        description="Inspect Linux or Windows logs over SSH without installing an agent. Maintenance follows connection policies and saved per-user permissions.",
        setup_guide=[
            SetupStep(title="Prepare the remote account", body="Use an SSH account with access to the intended logs. Agentless inspection uses existing Python 3 on Linux or PowerShell on Windows. No agent installation is needed. Configure allowed paths under Advanced settings; * allows all account-readable paths. The installed restricted reader is optional."),
            SetupStep(title="Verify the server identity", body="Obtain the SSH host public key through a trusted administrator. BOW pins this key and refuses changed or unknown keys."),
            SetupStep(title="Separate maintenance access", body="Choose shell approval or automatic execution policies. Use a separate account/connection when the inspection account is restricted to the reader. Remote privilege limits are configured on the server."),
        ],
        config_schema=RemoteSSHConfig,
        credentials_auth=AuthOptions(default="key", by_auth={
            "key": AuthVariant(title="SSH key / certificate", schema=SSHKeyCredentials, scopes=["system", "user"]),
            "password": AuthVariant(title="Password", schema=SSHPasswordCredentials, scopes=["system", "user"]),
            "keyboard_interactive": AuthVariant(title="Keyboard-interactive (single password; no interactive MFA)", schema=SSHPasswordCredentials, scopes=["system", "user"]),
            "kerberos": AuthVariant(title="Kerberos keytab", schema=RemoteKerberosCredentials, scopes=["system", "user"]),
        }),
        client_path="app.data_sources.clients.remote_server_client.RemoteServerClient",
        version="beta", is_connection=False, data_shape="tools", catalog_ownership="none",
    ),
    "remote_smb": DataSourceRegistryEntry(
        type="remote_smb", title="Windows Logs (SMB)", category="infra",
        description="Read and search IIS and application logs from dedicated Windows shares. Uses the account's share and NTFS permissions; no remote shell.",
        setup_guide=[
            SetupStep(title="Create a read-only log share", body="Share only the application and IIS log directories. Grant the account read/list access in both share and NTFS permissions, inherited by rotated logs. Avoid administrative drive shares such as d$."),
            SetupStep(title="Allow network access", body="Allow TCP 445 from the BOW backend. No privileged container or host mount is required. SMB encryption is enabled by default; Kerberos additionally requires DNS, clock synchronization and KDC access."),
        ],
        config_schema=RemoteSMBConfig,
        credentials_auth=AuthOptions(default="ntlm", by_auth={
            "ntlm": AuthVariant(title="Domain / local account (NTLMv2)", schema=SMBPasswordCredentials, scopes=["system", "user"]),
            "kerberos": AuthVariant(title="Kerberos keytab", schema=RemoteKerberosCredentials, scopes=["system", "user"]),
        }),
        client_path="app.data_sources.clients.remote_server_client.RemoteSMBClient",
        version="beta", is_connection=False, data_shape="tools", catalog_ownership="none",
    ),
    # One GitLab instance (gitlab.com or self-managed, air-gapped included) as a
    # set of built-in tools across many projects: code, merge requests and
    # review, issues, pipelines. Native actions (gitlab_client.GITLAB_ACTIONS):
    # reads start on, writes start off and ask. Per-user sign-in uses an OAuth
    # application on the customer's own instance (no DCR: GitLab gives
    # dynamically registered clients the `mcp` scope only).
    "gitlab": DataSourceRegistryEntry(
        type="gitlab",
        category="dev",
        title="GitLab",
        description=(
            "Work across your GitLab projects: read code, review merge requests, comment, approve, track issues "
            "and pipelines. GitLab.com or self-managed, including air-gapped. Each user signs in with GitLab, or "
            "use an access token."
        ),
        setup_guide=[
            SetupStep(
                title="Create an OAuth application in GitLab",
                body=(
                    "As a GitLab administrator open Admin area > Applications > Add new application (or, without "
                    "admin rights, a group's Settings > Applications). Name it Bag of Words, paste this redirect "
                    "URI, tick Trusted (users skip the consent screen) and Confidential, and select the scopes "
                    "api, read_api and read_user. Users sign in with read_api until a write tool is turned on."
                ),
                code=SETUP_GUIDE_REDIRECT_URI,
                language="text",
            ),
            SetupStep(
                title="Copy the application ID and secret",
                body=(
                    "Save the application, then copy its Application ID and Secret into the fields below. "
                    "Enter your GitLab address as the GitLab URL. Self-managed GitLab with a certificate from an "
                    "internal authority: add that authority to the Bag of Words server's trust store."
                ),
            ),
            SetupStep(
                title="Or use an access token",
                body=(
                    "Choose Access token to connect with a service-account, group, project or personal access token "
                    "instead (scope read_api for read-only, api to also comment and approve). The connection then "
                    "acts as that account for everyone."
                ),
            ),
        ],
        config_schema=GitLabConfig,
        credentials_auth=AuthOptions(
            default="oauth_app",
            by_auth={
                "oauth_app": AuthVariant(
                    title="Sign in with GitLab (OAuth application)",
                    schema=GitLabOAuthAppCredentials,
                    scopes=["system"],
                    description="Each user signs in with GitLab and works with their own GitLab permissions.",
                ),
                "token": AuthVariant(
                    title="Access token",
                    schema=GitLabTokenCredentials,
                    scopes=["system", "user"],
                    description="One service-account, group, project or personal access token.",
                ),
                "oauth": AuthVariant(
                    title="Sign in with GitLab",
                    schema=OAuthDelegatedCredentials,
                    scopes=["user"],
                ),
            },
        ),
        client_path="app.data_sources.clients.gitlab_client.GitLabClient",
        version="beta",
        is_connection=False,
        data_shape="tools",
        catalog_ownership="none",
        # Signed in per user it is each person's own GitLab (a connector);
        # with a shared token it is the org's curated source (an agent).
        personal_connector=True,
    ),
    "custom_api": DataSourceRegistryEntry(
        type="custom_api",
        category="custom",
        title="Custom API",
        description="Connect to any REST API by defining endpoint schemas. Endpoints are exposed as callable tools.",
        config_schema=CustomAPIConfig,
        credentials_auth=AuthOptions(
            default="none",
            by_auth={
                "none": AuthVariant(
                    title="No Auth",
                    schema=CustomAPINoAuthCredentials,
                    scopes=["system"],
                ),
                "bearer": AuthVariant(
                    title="Bearer Token",
                    schema=CustomAPIBearerCredentials,
                    scopes=["system", "user"],
                ),
                "basic": AuthVariant(
                    title="Basic Auth (username/password)",
                    schema=CustomAPIBasicCredentials,
                    scopes=["system", "user"],
                ),
                "api_key": AuthVariant(
                    title="API Key",
                    schema=CustomAPIKeyCredentials,
                    scopes=["system", "user"],
                ),
                # Per-user OAuth (e.g. X write access): admin registers the
                # OAuth client; each user signs in and their access_token is
                # sent as Bearer on every endpoint call.
                "oauth_app": AuthVariant(
                    title="OAuth Client (admin-configured)",
                    schema=CustomAPIOAuthAppCredentials,
                    scopes=["system", "user"],
                ),
            },
        ),
        client_path="app.data_sources.clients.custom_api_client.CustomApiClient",
        version="beta",
        is_connection=False,
        data_shape="tools",
        catalog_ownership="none",
        ui_form="custom_api",
    ),
}


# Named, ready-to-connect MCP servers surfaced as one-click catalog tiles. These
# are instances of the "mcp" type above (connection.type stays "mcp") — only the
# server_url / default auth / brand differ. The DCR set (auth="oauth") needs zero
# admin setup — verified DCR-capable by live probe (2026-06). github/gmail need
# an OAuth app; x an app-only bearer token.
# Google OAuth 2.0 endpoints — shared by the Google first-party MCP servers.
_GOOGLE_AUTHORIZE = "https://accounts.google.com/o/oauth2/v2/auth"
_GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"

_TOOLS_MONDAY = [
    "get_board_items_by_name", "get_board_schema", "create_item", "create_update",
    "change_item_column_values", "move_item_to_group", "create_board", "create_column",
    "delete_column", "delete_item", "get_users_by_name", "all_monday_api",
    "get_graphql_schema", "get_type_details", "create_custom_activity",
    "create_timeline_item", "fetch_custom_activity", "create_workflow_instructions",
    "read_docs", "workspace_info",
]
_TOOLS_NOTION = [
    "search", "fetch", "create-pages", "update-page", "move-pages", "duplicate-page",
    "create-database", "update-database", "create-comment", "get-comments", "get-users",
    "get-self", "get-user",
]
ATLASSIAN_MCP_URL = "https://mcp.atlassian.com/v1/mcp/authv2"  # OAuth 2.1 + DCR
ATLASSIAN_MCP_TOKEN_URL = "https://mcp.atlassian.com/v2/mcp"   # API tokens
# Retired 2026-06-30; kept so old connections can be recognised and migrated.
ATLASSIAN_LEGACY_SSE_URL = "https://mcp.atlassian.com/v1/sse"

# Names from GitLab's MCP server tool reference (2026-12).
_TOOLS_GITLAB = [
    "search", "semantic_search", "list_merge_requests", "get_merge_request",
    "save_merge_request", "save_merge_request_review", "accept_merge_request",
    "save_note", "list_work_items", "save_work_item", "get_repository_file",
    "list_pipelines", "get_pipeline", "save_pipeline",
]
# Tool names from Atlassian's Bitbucket announcement (2026-04).
_TOOLS_BITBUCKET = [
    "bitbucketWorkspace", "bitbucketRepository", "bitbucketPullRequest",
    "bitbucketBranch", "bitbucketCommit", "bitbucketPipeline", "bitbucketDeployment",
]

_TOOLS_ATLASSIAN = [
    "atlassianUserInfo", "getAccessibleAtlassianResources", "getConfluenceSpaces",
    "getConfluencePage", "getPagesInConfluenceSpace", "getConfluencePageAncestors",
    "getConfluencePageFooterComments", "getConfluencePageInlineComments",
    "getConfluencePageDescendants", "createConfluencePage", "updateConfluencePage",
    "createConfluenceFooterComment", "createConfluenceInlineComment",
    "searchConfluenceUsingCql", "getJiraIssue", "editJiraIssue", "createJiraIssue",
    "getTransitionsForJiraIssue", "transitionJiraIssue", "lookupJiraAccountId",
    "searchJiraIssuesUsingJql", "addCommentToJiraIssue", "getJiraIssueRemoteIssueLinks",
    "getVisibleJiraProjects", "getJiraProjectIssueTypesMetadataZapier",
    "getCompassComponents", "getCompassComponent", "getCompassCustomFieldDefinitions",
    "createCompassCustomFieldDefinition", "createCompassComponent",
    "createCompassComponentRelationship",
]
_TOOLS_LINEAR = [
    "list_comments", "create_comment", "list_cycles", "get_document", "list_documents",
    "get_issue", "list_issues", "create_issue", "update_issue", "list_issue_statuses",
    "get_issue_status", "list_my_issues", "list_issue_labels", "list_projects",
    "get_project", "create_project", "update_project", "list_teams", "get_team",
    "list_users", "get_user", "search_documentation",
]
_TOOLS_SENTRY = [
    "whoami", "find_organizations", "find_teams", "find_projects", "find_issues",
    "find_releases", "find_tags", "get_issue_details", "get_event_attachment",
    "update_issue", "find_errors", "find_transactions", "create_team", "create_project",
    "update_project", "create_dsn", "find_dsns", "analyze_issue_with_seer", "search_docs",
    "get_doc",
]
_TOOLS_FATHOM = [
    "get_identity", "list_teams", "list_meetings", "get_meeting_summary",
    "get_meeting_transcript", "find_person", "find_relevant_meetings",
    "get_relevant_meetings_result", "scan_meeting_summaries", "search_meetings",
    "get_recording_by_call_id", "get_recording_by_url",
]
_TOOLS_MICROSOFT_LEARN = [
    "microsoft_docs_search", "microsoft_code_sample_search", "microsoft_docs_fetch",
]
_TOOLS_GOOGLE_DRIVE = [
    "search_files", "list_recent_files", "read_file_content", "download_file_content",
    "get_file_metadata", "get_file_permissions", "create_file",
]

_TOOLS_HUBSPOT = [
    # Discovered live from HubSpot's MCP server (tools/list, 2026-09) — not a
    # guess. `query_crm_data` is the notable one: HubSpot CRM over SQL.
    "query_crm_data", "search_crm_objects", "get_crm_objects", "search_properties",
    "get_properties", "discover_hubspot_schema", "search_owners", "get_user_details",
    "get_organization_details", "manage_segment", "search_conversations",
    "get_conversation_channel_metadata", "read_campaign_data",
    "manage_campaign_objects", "get_campaign_attribution_reports",
    "manage_marketing_email", "get_marketing_email_analytics", "manage_landing_page",
    "get_content_analytics_report", "get_aeo_metrics", "manage_aeo_prompts",
    "manage_aeo_recommendations", "manage_onboarding", "tool_guidance",
    "submit_feedback",
]

def _oauth_app_guide(register: SetupStep, redirect: str, credentials: str,
                     *extra: SetupStep) -> List[SetupStep]:
    """Setup guide for an MCP server that needs an admin-registered OAuth app."""
    return [
        register,
        SetupStep(title="Add the redirect URL", body=redirect,
                  code=SETUP_GUIDE_REDIRECT_URI, language="text"),
        *extra,
        SetupStep(title="Copy the client ID and secret", body=credentials),
    ]


def _google_workspace_mcp(key: str, title: str, service: str, product_api: str,
                          scopes: List[str], sample_tools: List[str],
                          description: str) -> McpPreset:
    """A Google Workspace MCP server. Same shape as google_drive below: per-user
    OAuth through the admin's Google OAuth client, read-only scopes, and the
    token audience-bound to the MCP server. An admin who wants the write tools
    can widen the scopes under Advanced."""
    url = f"https://{service}.googleapis.com/mcp/v1"
    return McpPreset(
        key=key, title=title, server_url=url,
        auth="oauth_app", allowed_auth=["oauth_app"],
        oauth_defaults=McpAuthDefaults(
            authorize_url=_GOOGLE_AUTHORIZE, token_url=_GOOGLE_TOKEN,
            scopes=", ".join(["openid", "email",
                              *(f"https://www.googleapis.com/auth/{x}" for x in scopes)]),
            audience=url,
        ),
        sample_tools=sample_tools,
        setup_guide=_oauth_app_guide(
            SetupStep(
                title="Create a Google OAuth client",
                body=("In the Google Cloud console go to Google Auth Platform > Clients > Create Client and "
                      "choose Web application. Select \"Use this client for an AI-powered agent\", or "
                      "requests fail with an invalid token error."),
            ),
            "Under Authorized redirect URIs, click Add URI and paste this URL.",
            "Copy the client ID and client secret into the fields below.",
            SetupStep(
                title="Enable the APIs",
                body="In the same Google Cloud project, enable both of these services.",
                code=f"{service}.googleapis.com\n{product_api}.googleapis.com",
                language="text",
            ),
        ),
        description=description,
    )


MCP_PRESETS: List[McpPreset] = [
    McpPreset(key="monday", title="Monday", server_url="https://mcp.monday.com/mcp",
              allowed_auth=["dcr"], sample_tools=_TOOLS_MONDAY,
              description="Boards, items and updates from monday.com."),
    McpPreset(key="notion", title="Notion", server_url="https://mcp.notion.com/mcp",
              allowed_auth=["dcr"], sample_tools=_TOOLS_NOTION,
              description="Pages, databases and search across your Notion workspace."),
    # Atlassian retired the /v1/sse endpoint after 2026-06-30 (OAuth still
    # succeeds but the MCP handshake 404s). /v1/mcp/authv2 is the Streamable
    # HTTP endpoint Atlassian recommends for custom clients; same authorization
    # server and DCR registration endpoint (verified by live discovery 2026-10).
    # Existing connections are moved over by migration atlv201.
    McpPreset(key="atlassian", title="Jira / Atlassian", server_url=ATLASSIAN_MCP_URL,
              allowed_auth=["dcr"], sample_tools=_TOOLS_ATLASSIAN,
              description="Jira issues and Confluence pages."),
    # Bitbucket Cloud is served by the same Atlassian Rovo MCP server, but its
    # tools accept API-token auth only (no OAuth yet — Atlassian, 2026-04), and
    # an org admin must enable API-token auth in Admin Hub → Rovo → MCP server.
    # API tokens use their own endpoint (/v2/mcp — Atlassian's API-token doc;
    # /v1/mcp/authv2 is the OAuth one). A personal token goes in as HTTP Basic
    # (email:api_token); a service-account API key as Bearer.
    McpPreset(key="bitbucket", title="Bitbucket", server_url=ATLASSIAN_MCP_TOKEN_URL,
              auth="basic", allowed_auth=["basic", "bearer"], category="dev",
              sample_tools=_TOOLS_BITBUCKET,
              description=(
                  "Bitbucket Cloud repos, pull requests and pipelines via Atlassian's MCP server "
                  "(needs an Atlassian API token; an org admin must enable API-token auth)."
              )),
    # GitLab's official MCP server (GA in GitLab 19.5; all tiers). OAuth 2.1 +
    # DCR with the single `mcp` scope, which discovery reads from the 401
    # challenge (verified live 2026-10). A group owner (gitlab.com) or instance
    # admin (self-managed) must allow MCP access first, or the server answers
    # 404 after sign-in. Self-managed: https://<host>/api/v4/mcp (18.6+).
    McpPreset(key="gitlab", title="GitLab MCP server", server_url="https://gitlab.com/api/v4/mcp",
              allowed_auth=["dcr", "bearer"], category="dev", sample_tools=_TOOLS_GITLAB,
              description=(
                  "Issues, merge requests, pipelines and repository files from GitLab "
                  "(a group owner must allow MCP access)."
              )),
    McpPreset(key="linear", title="Linear", server_url="https://mcp.linear.app/mcp",
              allowed_auth=["dcr", "bearer"], sample_tools=_TOOLS_LINEAR,
              description="Issues, projects and cycles from Linear."),
    McpPreset(key="sentry", title="Sentry", server_url="https://mcp.sentry.dev/mcp",
              allowed_auth=["dcr"], sample_tools=_TOOLS_SENTRY, category="infra",
              description="Errors, issues and releases from Sentry."),
    McpPreset(key="fathom", title="Fathom", server_url="https://api.fathom.ai/mcp",
              allowed_auth=["dcr"], sample_tools=_TOOLS_FATHOM,
              description="Meetings, summaries and transcripts from Fathom."),
    McpPreset(key="microsoft_learn", title="Microsoft Learn",
              server_url="https://learn.microsoft.com/api/mcp",
              auth="none", allowed_auth=["none"], sample_tools=_TOOLS_MICROSOFT_LEARN,
              description="Search and read official Microsoft and Azure documentation and code samples."),
    McpPreset(key="github", title="GitHub", server_url="https://api.githubcopilot.com/mcp/",
              auth="oauth_app", allowed_auth=["oauth_app", "bearer"],
              oauth_defaults=McpAuthDefaults(
                  authorize_url="https://github.com/login/oauth/authorize",
                  token_url="https://github.com/login/oauth/access_token",
                  scopes="read:user, repo, read:org",
              ),
              category="dev",
              setup_guide=_oauth_app_guide(
                  SetupStep(
                      title="Create a GitHub OAuth app",
                      body="In GitHub go to your organization's (or your own) Settings > Developer settings > OAuth Apps and create a new OAuth app. Enter a name and your Bag of Words address as the homepage URL. To use a personal access token instead, choose Bearer token under Authentication and skip these steps; everyone then shares that token's access.",
                  ),
                  "Paste this URL into Authorization callback URL and register the app.",
                  "On the app's page, copy the Client ID, generate a client secret, and enter both below. If your organization restricts OAuth apps, an owner must also approve this one.",
              ),
              description="Repos, issues and PRs (needs a GitHub OAuth app or a personal access token)."),
    # HubSpot's hosted CRM MCP server. No DCR — its AS metadata advertises no
    # registration_endpoint (live probe 2026-09) — so the admin registers a
    # HubSpot app, like github above. server_url is the bare ORIGIN: HubSpot
    # serves MCP at the root and /mcp is a 404; since the connect form matches a
    # preset by exact server_url, adding a path also breaks preset recognition in
    # edit mode. Endpoints are the MCP-specific pair HubSpot advertises, not the
    # classic app.hubspot.com/api.hubapi.com ones; it takes client_secret_post
    # (our default → left unset) and PKCE S256. scopes_supported is empty: an MCP
    # connector has no admin-set scopes; HubSpot derives them from its tools and
    # the signing-in user's permissions. The `scope` parameter is not what grants
    # access — a live sign-in (2026-09) returned a fixed 37-scope bundle,
    # unrelated to the 4 scopes requested here. The value below is kept only as
    # documentation of what the connector reads; it neither widens nor narrows
    # what HubSpot actually grants. No audience:
    # HubSpot doesn't advertise RFC 8707, so we must not send `resource` on the
    # token request. See docs/feedback-loops/hubspot-mcp-preset.md.
    McpPreset(key="hubspot", title="HubSpot", server_url="https://mcp.hubspot.com",
              auth="oauth_app", allowed_auth=["oauth_app"], category="services",
              oauth_defaults=McpAuthDefaults(
                  authorize_url="https://mcp.hubspot.com/oauth/authorize/user",
                  token_url="https://mcp.hubspot.com/oauth/v3/token",
                  scopes=("oauth, crm.objects.contacts.read, "
                          "crm.objects.companies.read, crm.objects.deals.read"),
              ),
              sample_tools=_TOOLS_HUBSPOT,
              setup_guide=[
                  SetupStep(
                      title="Create an MCP connector in HubSpot",
                      body="In your HubSpot account go to Development > MCP Connectors and click Create MCP connector. Give it a name.",
                  ),
                  SetupStep(
                      title="Add the redirect URL",
                      body="Paste this URL into the connector's Redirect URL field, then click Create.",
                      code=SETUP_GUIDE_REDIRECT_URI,
                      language="text",
                  ),
                  SetupStep(
                      title="Copy the client ID and secret",
                      body="On the connector's details page, copy the Client ID and Client secret into the fields below.",
                  ),
                  SetupStep(
                      title="Each user signs in",
                      body="You don't set scopes on the connector. Each user picks their HubSpot account and grants access when they sign in. The agent sees only what that user can see in HubSpot.",
                  ),
              ],
              description="CRM records, SQL queries, and marketing data from HubSpot (needs a HubSpot app)."),
    # Google first-party remote MCP servers (per-user OAuth via a Google OAuth
    # client; no DCR — the authorize flow audience-binds the token to the MCP
    # resource via RFC 8707). Files come back as blobs → materialized for analysis.
    McpPreset(key="google_drive", title="Google Drive (MCP Preview)", server_url="https://drivemcp.googleapis.com/mcp/v1",
              auth="oauth_app", allowed_auth=["oauth_app"], sample_tools=_TOOLS_GOOGLE_DRIVE, category="files",
              oauth_defaults=McpAuthDefaults(
                  authorize_url=_GOOGLE_AUTHORIZE, token_url=_GOOGLE_TOKEN,
                  scopes="openid, email, https://www.googleapis.com/auth/drive.readonly",
                  audience="https://drivemcp.googleapis.com/mcp/v1",
              ),
              description="Google's preview MCP tools for Drive (needs a Google OAuth client)."),
    # Gmail is served by the native `gmail_mail` connector (per-user OAuth,
    # gmail.readonly) — the old "Gmail (MCP Preview)" preset was removed once the
    # native connector shipped. Existing MCP-based Gmail connections keep working;
    # they're just no longer offered in the catalog.
    # X's MCP server takes an app-only bearer token from the X Developer Portal
    # (no DCR — verified by live probe 2026-07). App-only auth is read-only:
    # public posts/users/search/trends work; bookmarks and "me" tools 403. It can
    # also be connected via per-user OAuth (oauth_app) — endpoints pre-filled below.
    McpPreset(key="x", title="X", server_url="https://api.x.com/mcp",
              auth="bearer", allowed_auth=["bearer", "oauth_app"],
              oauth_defaults=McpAuthDefaults(
                  authorize_url="https://x.com/i/oauth2/authorize",
                  token_url="https://api.x.com/2/oauth2/token",
                  # X spells the refresh-token scope `offline.access` (dot), NOT
                  # the `offline_access` (underscore) used by Microsoft/Google.
                  # Sending the underscore form makes X drop the refresh token.
                  scopes="tweet.read, tweet.write, users.read, offline.access",
                  # X is a confidential client: it requires HTTP Basic auth on
                  # the token request and rejects client_secret in the body with
                  # 401 unauthorized_client ("Missing valid authorization header").
                  token_endpoint_auth_method="client_secret_basic",
              ),
              sample_tools=["get_users_by_username", "get_users_timeline", "search_posts", "get_trends"],
              description="Posts, users, search and trends from X (needs an X API bearer token)."),
    # ── Per-user sign-in via DCR, no admin setup ────────────────────────────
    # Each server advertises a registration_endpoint (live discovery 2026-12).
    # No sample_tools: these servers don't list tools without a sign-in.
    McpPreset(key="stripe", title="Stripe", server_url="https://mcp.stripe.com",
              allowed_auth=["dcr"],
              description="Payments, customers, invoices and subscriptions from Stripe."),
    McpPreset(key="airtable", title="Airtable", server_url="https://mcp.airtable.com/mcp",
              allowed_auth=["dcr"],
              description="Bases, tables and records from Airtable."),
    McpPreset(key="clickup", title="ClickUp", server_url="https://mcp.clickup.com/mcp",
              allowed_auth=["dcr"],
              description="Tasks and docs from ClickUp."),
    McpPreset(key="miro", title="Miro", server_url="https://mcp.miro.com/",
              allowed_auth=["dcr"],
              description="Boards and their content from Miro."),
    McpPreset(key="attio", title="Attio", server_url="https://mcp.attio.com/mcp",
              allowed_auth=["dcr"],
              description="CRM records, lists, notes and tasks from Attio."),
    McpPreset(key="pylon", title="Pylon", server_url="https://mcp.usepylon.com/",
              allowed_auth=["dcr"],
              description="Support issues, accounts and contacts from Pylon."),
    McpPreset(key="granola", title="Granola", server_url="https://mcp.granola.ai/mcp",
              allowed_auth=["dcr"],
              description="Meeting notes and transcripts from Granola."),
    McpPreset(key="zapier", title="Zapier", server_url="https://mcp.zapier.com/api/v1/connect",
              allowed_auth=["dcr"],
              description="Actions across the apps connected to your Zapier account."),
    McpPreset(key="tavily", title="Tavily", server_url="https://mcp.tavily.com/mcp",
              allowed_auth=["dcr"],
              description="Web search and page extraction from Tavily (needs a Tavily account)."),
    # US1 endpoint. Other Datadog sites have their own host, e.g. EU1 is
    # https://mcp.datadoghq.eu/v1/mcp — editable under Advanced.
    McpPreset(key="datadog", title="Datadog", server_url="https://mcp.datadoghq.com/v1/mcp",
              allowed_auth=["dcr"], category="infra",
              description="Logs, metrics, traces and monitors from Datadog (US1; for another site, change the server URL under Advanced)."),
    McpPreset(key="grafana", title="Grafana Cloud", server_url="https://mcp.grafana.com/mcp",
              allowed_auth=["dcr"], category="infra",
              description="Dashboards, metrics and logs from Grafana Cloud."),
    McpPreset(key="cloudflare", title="Cloudflare", server_url="https://bindings.mcp.cloudflare.com/mcp",
              allowed_auth=["dcr"], category="infra",
              description="Workers, KV, R2 and D1 from your Cloudflare account."),
    McpPreset(key="supabase", title="Supabase", server_url="https://mcp.supabase.com/mcp",
              allowed_auth=["dcr"], category="dev",
              description="Projects, databases and storage from Supabase."),
    McpPreset(key="postman", title="Postman", server_url="https://mcp.postman.com/mcp",
              allowed_auth=["dcr"], category="dev",
              description="Collections, workspaces and APIs from Postman."),
    # ── Public servers, no sign-in ──────────────────────────────────────────
    # Tool names below come from each server's live tools/list (2026-12).
    McpPreset(key="exa", title="Exa", server_url="https://mcp.exa.ai/mcp",
              auth="none", allowed_auth=["none"],
              sample_tools=["web_search_exa", "web_fetch_exa"],
              description="Web search and page content from Exa."),
    McpPreset(key="parallel_search", title="Parallel Search", server_url="https://search.parallel.ai/mcp",
              auth="none", allowed_auth=["none"],
              sample_tools=["web_search", "web_fetch"],
              description="Web search and page content from Parallel."),
    McpPreset(key="context7", title="Context7", server_url="https://mcp.context7.com/mcp",
              auth="none", allowed_auth=["none"],
              sample_tools=["resolve-library-id", "query-docs"], category="dev",
              description="Up-to-date documentation and examples for code libraries."),
    McpPreset(key="deepwiki", title="DeepWiki", server_url="https://mcp.deepwiki.com/mcp",
              auth="none", allowed_auth=["none"],
              sample_tools=["ask_wiki_question", "read_wiki_contents", "read_wiki_structure"], category="dev",
              description="Generated documentation for public GitHub repositories."),
    McpPreset(key="aws_knowledge", title="AWS Knowledge", server_url="https://knowledge-mcp.global.api.aws",
              auth="none", allowed_auth=["none"],
              sample_tools=["aws___search_documentation", "aws___read_documentation", "aws___list_regions", "aws___get_regional_availability"], category="dev",
              description="Search AWS documentation and check regional availability."),
    McpPreset(key="hugging_face", title="Hugging Face", server_url="https://huggingface.co/mcp",
              auth="none", allowed_auth=["none"],
              sample_tools=["hf_whoami", "hub_repo_details", "hf_fs"], category="dev",
              description="Public models and datasets on the Hugging Face Hub."),
    # ── Admin registers an OAuth app ────────────────────────────────────────
    # Endpoints are the ones each server's metadata advertises (2026-12). No
    # vendor below documents an RFC 8707 `resource` as required, so audience is
    # left unset outside Google.
    _google_workspace_mcp(
        "google_calendar", "Google Calendar", "calendarmcp", "calendar-json",
        ["calendar.calendarlist.readonly", "calendar.events.readonly", "calendar.events.freebusy"],
        ["list_events", "get_event", "list_calendars", "suggest_time", "search_events"],
        "Events and calendars from Google Calendar (needs a Google OAuth client)."),
    _google_workspace_mcp(
        "google_sheets", "Google Sheets", "sheetsmcp", "sheets",
        ["spreadsheets.readonly", "drive.readonly"], ["get_values", "get_spreadsheet"],
        "Spreadsheet values from Google Sheets (needs a Google OAuth client)."),
    _google_workspace_mcp(
        "google_docs", "Google Docs", "docsmcp", "docs",
        ["documents.readonly", "drive.readonly"], ["read_doc"],
        "Documents from Google Docs (needs a Google OAuth client)."),
    _google_workspace_mcp(
        "google_slides", "Google Slides", "slidesmcp", "slides",
        ["presentations.readonly", "drive.readonly"],
        ["read_presentation", "read_slide_page", "read_slide_page_thumbnail"],
        "Presentations from Google Slides (needs a Google OAuth client)."),
    # Asana rejects a `scope` parameter for MCP apps ("Invalid scope(s)
    # requested"), so scopes must stay empty.
    McpPreset(key="asana", title="Asana", server_url="https://mcp.asana.com/v2/mcp",
              auth="oauth_app", allowed_auth=["oauth_app"],
              oauth_defaults=McpAuthDefaults(
                  authorize_url="https://app.asana.com/-/oauth_authorize",
                  token_url="https://app.asana.com/-/oauth_token",
              ),
              setup_guide=_oauth_app_guide(
                  SetupStep(
                      title="Create an MCP app in Asana",
                      body="Open app.asana.com/0/my-apps, click Create new app and choose MCP app. Under Manage distribution, pick the workspaces that may use it.",
                  ),
                  "On the app's OAuth tab, paste this URL into Redirect URL.",
                  "Copy the app's client ID and client secret into the fields below. Leave the scopes empty: Asana rejects them for MCP apps.",
              ),
              description="Tasks and projects from Asana (needs an Asana app)."),
    # Scopes are picked on the Box side, on the integration credentials.
    McpPreset(key="box", title="Box", server_url="https://mcp.box.com",
              auth="oauth_app", allowed_auth=["oauth_app"], category="files",
              oauth_defaults=McpAuthDefaults(
                  authorize_url="https://account.box.com/api/oauth2/authorize",
                  token_url="https://api.box.com/oauth2/token",
              ),
              sample_tools=["who_am_i", "search_files_keyword", "get_file_content", "get_file_details", "list_folder_content_by_folder_id"],
              setup_guide=_oauth_app_guide(
                  SetupStep(
                      title="Enable the Box MCP server",
                      body="In the Box Admin Console go to Integrations, search for Box MCP server and click Configure. Under Additional Configuration, click Add Integration Credentials, enter a name and save.",
                  ),
                  "Open the new credentials, paste this URL as the Redirect URI and select the access scopes.",
                  "Copy the Client ID and Client Secret from the same entry into the fields below.",
              ),
              description="Files and folders from Box (needs a Box admin to enable the MCP server)."),
    # Dropbox advertises a registration_endpoint but only serves it to a
    # trusted set of clients, so BOW needs its own Dropbox app — not `dcr`.
    McpPreset(key="dropbox", title="Dropbox", server_url="https://mcp.dropbox.com/mcp",
              auth="oauth_app", allowed_auth=["oauth_app"], category="files",
              oauth_defaults=McpAuthDefaults(
                  authorize_url="https://www.dropbox.com/oauth2/authorize",
                  token_url="https://api.dropboxapi.com/oauth2/token",
                  scopes="account_info.read, files.metadata.read, files.content.read, sharing.read, file_requests.read",
              ),
              sample_tools=["ListFolder", "GetFileMetadata", "GetFileContent", "Search"],
              setup_guide=_oauth_app_guide(
                  SetupStep(
                      title="Create a Dropbox app",
                      body="Open dropbox.com/developers/apps and click Create app. Choose Scoped access and Full Dropbox, and give it a name.",
                  ),
                  "On the app's Settings tab, add this URL to the OAuth 2 redirect URIs.",
                  "On the Settings tab, copy the App key (client ID) and App secret (client secret) into the fields below.",
                  SetupStep(
                      title="Allow the read permissions",
                      body="On the Permissions tab, select these scopes and submit.",
                      code="account_info.read\nfiles.metadata.read\nfiles.content.read\nsharing.read\nfile_requests.read",
                      language="text",
                  ),
              ),
              description="Files and folders from Dropbox (needs a Dropbox app)."),
    # Scopes come from the Zoom app itself; its token endpoint takes HTTP Basic only.
    McpPreset(key="zoom", title="Zoom", server_url="https://mcp.zoom.us/mcp/zoom/streamable",
              auth="oauth_app", allowed_auth=["oauth_app"],
              oauth_defaults=McpAuthDefaults(
                  authorize_url="https://zoom.us/oauth/authorize",
                  token_url="https://zoom.us/oauth/token",
                  token_endpoint_auth_method="client_secret_basic",
              ),
              setup_guide=_oauth_app_guide(
                  SetupStep(
                      title="Create a Zoom app",
                      body="In the Zoom App Marketplace go to Develop > Build app, select General app and click Create.",
                  ),
                  "Under Basic Information > OAuth Information, paste this URL into OAuth redirect URL.",
                  "Under Basic Information > App Credentials, copy the client ID and client secret into the fields below.",
                  SetupStep(
                      title="Add scopes",
                      body="Under Scopes > Add scopes, select what the agent may read, for example these.",
                      code="agentic_search:read:search\nmeeting:read:search\nmeeting:read:assets\ncloud_recording:read:list_user_recordings\ncloud_recording:read:content",
                      language="text",
                  ),
              ),
              description="Meetings, recordings and notes from Zoom (needs a Zoom app)."),
    # Production endpoints. Docusign must approve the integration key before a
    # production account can use it.
    McpPreset(key="docusign", title="Docusign", server_url="https://mcp.docusign.com/mcp",
              auth="oauth_app", allowed_auth=["oauth_app"],
              oauth_defaults=McpAuthDefaults(
                  authorize_url="https://account.docusign.com/oauth/auth",
                  token_url="https://account.docusign.com/oauth/token",
                  scopes="signature, adm_store_unified_repo_read",
                  token_endpoint_auth_method="client_secret_basic",
              ),
              sample_tools=["getEnvelopes", "getEnvelope", "getAccount", "getUserInfo"],
              setup_guide=_oauth_app_guide(
                  SetupStep(
                      title="Create an integration key",
                      body="Create an integration key in Docusign and submit it to Docusign for approval: production accounts reject keys that are not approved for MCP. An admin must also enable MCP for the account.",
                  ),
                  "Add this URL to the integration key's redirect URIs.",
                  "Copy the integration key (client ID) and its secret into the fields below.",
              ),
              description="Envelopes and agreements from Docusign (needs an integration key approved by Docusign)."),
    # Entra derives the resource from the scope, so no audience here.
    McpPreset(key="azure_devops", title="Azure DevOps", server_url="https://mcp.dev.azure.com/",
              auth="oauth_app", allowed_auth=["oauth_app"], category="dev",
              oauth_defaults=McpAuthDefaults(
                  authorize_url="https://login.microsoftonline.com/organizations/oauth2/v2.0/authorize",
                  token_url="https://login.microsoftonline.com/organizations/oauth2/v2.0/token",
                  scopes="https://mcp.dev.azure.com/.default, offline_access",
              ),
              sample_tools=["core_list_orgs", "core_list_projects", "repo_repository", "repo_pull_request", "wit_work_item", "search_workitem", "wiki", "pipelines_build"],
              setup_guide=_oauth_app_guide(
                  SetupStep(
                      title="Register an app in Microsoft Entra",
                      body="In the Microsoft Entra admin center go to App registrations and create a registration. For a single-tenant app, replace \"organizations\" with your tenant ID in both OAuth URLs under Advanced.",
                  ),
                  "Under Authentication, add a Web redirect URI and paste this URL.",
                  "Copy the Application (client) ID, then create a client secret under Certificates & secrets and copy its value.",
                  SetupStep(
                      title="Grant Azure DevOps MCP permissions",
                      body="Under API permissions > Add a permission > APIs my organization uses, search for Azure DevOps MCP. Select the delegated permissions the agent needs (for example repos.read and wit.read) and grant admin consent.",
                  ),
              ),
              description="Work items, repositories and pipelines from Azure DevOps (needs a Microsoft Entra app)."),
]


def get_entry(ds_type: str) -> DataSourceRegistryEntry:
    entry = REGISTRY.get(ds_type)
    if not entry:
        raise ValueError(f"Unknown data source type: {ds_type}")
    if entry.dev_only and not _is_dev_environment():
        raise ValueError(f"Unknown data source type: {ds_type}")
    return entry


def catalog_ownership_for(ds_type: str, config=None) -> str:
    """The catalog ownership of a connection of `ds_type` with `config`.

    Honors a per-auth-variant override (AuthVariant.catalog_ownership), so a
    Google Drive connection on a service account is "shared" while one on
    user OAuth stays "per_user". Unknown types read as "shared".
    """
    entry = REGISTRY.get(ds_type)
    if not entry:
        return "shared"
    if isinstance(config, str):
        try:
            import json as _json
            config = _json.loads(config)
        except ValueError:
            config = None
    auth_type = (config or {}).get("auth_type") if isinstance(config, dict) else None
    variant = (entry.credentials_auth.by_auth or {}).get(auth_type or entry.credentials_auth.default)
    if variant and variant.catalog_ownership:
        return variant.catalog_ownership
    return entry.catalog_ownership


MAIL_INDEX_TYPES = frozenset({"outlook_mail", "exchange_onprem"})


def has_shared_mail_index_for(ds_type: str, config=None) -> bool:
    """True when a mail connection keeps a search index.

    The index is shared by everyone on the connection whatever the type's
    catalog ownership says: it only ever holds mail that every user of the
    connection reads the same way (a named shared mailbox). Outlook needs
    that mailbox named; without one the setting has no effect.
    """
    if ds_type not in MAIL_INDEX_TYPES:
        return False
    if isinstance(config, str):
        try:
            import json as _json
            config = _json.loads(config)
        except ValueError:
            config = None
    if not isinstance(config, dict):
        return False
    from app.data_sources.clients.mail_index import MAIL_INDEX_NONE, mail_index_mode
    if mail_index_mode(config) == MAIL_INDEX_NONE:
        return False
    if ds_type == "outlook_mail":
        return bool(str(config.get("mailbox") or "").strip())
    return True


def has_shared_mail_index(connection) -> bool:
    """`has_shared_mail_index_for` for a Connection row."""
    return has_shared_mail_index_for(getattr(connection, "type", None), getattr(connection, "config", None))


def connection_catalog_ownership(connection) -> str:
    """`catalog_ownership_for` for a Connection row."""
    return catalog_ownership_for(getattr(connection, "type", None), getattr(connection, "config", None))


def is_overlay_auth(ds_type: str, auth_mode: str) -> bool:
    """True when this auth variant's credentials extend the connection's system
    credentials rather than replace them (see AuthVariant.overlay)."""
    entry = REGISTRY.get(ds_type)
    if not entry or not auth_mode:
        return False
    variant = (entry.credentials_auth.by_auth or {}).get(auth_mode)
    return bool(variant and variant.overlay)


def overlay_system_credentials(connection, user_creds: dict, auth_mode: str) -> dict:
    """Resolve an overlay variant: the user's credentials merged over the
    connection's system credentials.

    Empty user values are dropped before the merge so a blank optional field
    cannot clobber a value the system credential provides. Non-overlay modes
    pass through unchanged, so every resolver can call this unconditionally.
    """
    user_creds = user_creds or {}
    if not is_overlay_auth(getattr(connection, "type", None), auth_mode):
        return user_creds
    try:
        base = connection.decrypt_credentials() or {}
    except Exception:
        base = {}
    layered = {k: v for k, v in user_creds.items() if v is not None and v != ""}
    return {**base, **layered}


def sample_tools_for(entry: "DataSourceRegistryEntry") -> Optional[List[str]]:
    """Tool names a connector is known to offer before anyone connects.

    Only what the code itself defines: the built-in actions of a connector
    (Outlook, Teams, …) and the fixed inspection operations of a remote
    server. Tools that live on someone else's server (an MCP server, a custom
    API) are unknown until the connection exists, so those return None; named
    MCP presets carry their own hand-written `sample_tools`.
    """
    names: List[str] = []
    try:
        from app.data_sources.clients.connector_actions import actions_for_type
        names = [a.name for a in actions_for_type(entry.type)]
    except Exception:
        # A client whose optional driver is missing must not hide the catalog.
        names = []
    if not names:
        field = getattr(entry.config_schema, "model_fields", {}).get("allowed_operations")
        default = getattr(field, "default", None)
        if isinstance(default, (list, tuple)):
            names = [str(v) for v in default]
    return names or None


def list_available_data_sources(include_tool_providers: bool = True) -> list[dict]:
    """List entries the frontend can offer in the add-connection grid.

    `is_connection` discriminates data-source-shaped entries (Postgres,
    Snowflake, SharePoint) from tool-provider integrations (OneDrive,
    Google Drive, MCP, Custom API). Frontends can group / route accordingly.
    """
    return [
        {
            "type": e.type,
            "title": e.title,
            "description": e.description,
            "config": e.config_schema.__name__,
            "status": e.status,
            "version": e.version,
            "requires_license": e.requires_license,
            "is_connection": e.is_connection,
            "data_shape": e.data_shape,
            "catalog_nouns": list(e.catalog_nouns) if e.catalog_nouns else None,
            "catalog_ownership": e.catalog_ownership,
            # Sign-in methods that change it (a service account makes a
            # per-user catalog shared), and the method a bare config means.
            "catalog_ownership_by_auth": {
                name: variant.catalog_ownership
                for name, variant in (e.credentials_auth.by_auth or {}).items()
                if variant.catalog_ownership
            },
            "default_auth": e.credentials_auth.default,
            "ui_form": e.ui_form,
            "personal_connector": e.personal_connector,
            "category": e.category,
            "setup_guide": resolve_setup_guide(e.setup_guide),
            "sample_tools": sample_tools_for(e),
        }
        for e in REGISTRY.values()
        if (
            e.status == "active"
            and not e.deprecated
            and _entry_visible(e)
            and (e.is_connection or include_tool_providers)
        )
    ]


def mcp_presets() -> list[dict]:
    """The named MCP catalog presets (Notion, Linear…) as plain dicts. Powers
    `GET /connectors/catalog` and the connector tiles."""
    return [{**p.model_dump(), "setup_guide": resolve_setup_guide(p.setup_guide)} for p in MCP_PRESETS]


def mcp_preset(key: str) -> Optional[McpPreset]:
    return next((p for p in MCP_PRESETS if p.key == key), None)


# ---------------------------------------------------------------------------
# Custom API presets — ready-to-connect REST endpoints exposed as tools.
# These resolve to `type="custom_api"` (like MCP presets resolve to "mcp"):
# a preset only pre-fills base_url / endpoints / OAuth defaults; the admin
# supplies the OAuth client id/secret and each user signs in themselves.
# ---------------------------------------------------------------------------

class CustomApiPreset(BaseModel):
    """A named, ready-to-connect Custom API preset (e.g. "X Write")."""
    key: str
    title: str
    description: str = ""
    category: str = "services"
    base_url: str
    # Auth mode the connect form defaults to (none | bearer | api_key |
    # oauth_app). "oauth_app" → per-user OAuth (X write access).
    auth: str = "oauth_app"
    headers: dict = {}
    # Endpoint definitions in the same shape CustomAPIConfig.endpoints uses:
    # {name, description, method, path, parameters:[{name,in,type,required,description}], confirm}
    endpoints: List[dict] = []
    # Provider OAuth constants to pre-fill when `oauth_app` is chosen.
    oauth_defaults: Optional[McpAuthDefaults] = None


# X requires tweet.write for posting and offline.access (dot) for a refresh
# token; it's a confidential client, so token exchange uses Basic auth. The
# hosted X MCP server does NOT expose a "create post" tool (read/search only),
# so posting is done via this Custom API preset calling POST /2/tweets directly
# with the user's OAuth token. Write endpoints carry confirm:true → policy
# "ask" at discovery so a post/delete requires confirmation.
_X_WRITE_PRESET = CustomApiPreset(
    key="x_write",
    title="X (Write)",
    description="Post and delete on X with your own account (POST /2/tweets). "
                "Complements the read-only hosted X MCP connector.",
    base_url="https://api.x.com",
    auth="oauth_app",
    endpoints=[
        {
            "name": "create_post",
            "description": "Publish a post (tweet) to X on the signed-in user's behalf.",
            "method": "POST",
            "path": "/2/tweets",
            "confirm": True,
            "parameters": [
                {"name": "text", "in": "body", "type": "string", "required": True,
                 "description": "The text of the post (max 280 characters)."},
            ],
        },
        {
            "name": "delete_post",
            "description": "Delete one of the signed-in user's posts by id.",
            "method": "DELETE",
            "path": "/2/tweets/{id}",
            "confirm": True,
            "parameters": [
                {"name": "id", "in": "path", "type": "string", "required": True,
                 "description": "The id of the post to delete."},
            ],
        },
    ],
    oauth_defaults=McpAuthDefaults(
        authorize_url="https://x.com/i/oauth2/authorize",
        token_url="https://api.x.com/2/oauth2/token",
        scopes="tweet.read, tweet.write, users.read, offline.access",
        token_endpoint_auth_method="client_secret_basic",
    ),
)

CUSTOM_API_PRESETS: List[CustomApiPreset] = [_X_WRITE_PRESET]


def custom_api_presets() -> list[dict]:
    """Named Custom API presets (X Write…) as plain dicts. Powers the connector
    tiles alongside `mcp_presets()`."""
    return [p.model_dump() for p in CUSTOM_API_PRESETS]


def custom_api_preset(key: str) -> Optional[CustomApiPreset]:
    return next((p for p in CUSTOM_API_PRESETS if p.key == key), None)


def config_schema_for(ds_type: str) -> Type[BaseModel]:
    return get_entry(ds_type).config_schema


def requires_no_credentials(ds_type: str) -> bool:
    """True for sources whose catalog is indexed from `config` alone, with no
    credentials involved — i.e. the default auth variant is "none" (SQLite,
    DuckDB, QVD). These are credential-less but still indexable: the DB path /
    file location lives in `config`, so schema discovery needs no creds even
    under a `user_required` auth policy. Unknown types default to False (treat
    as credentialed)."""
    try:
        return get_entry(ds_type).credentials_auth.default == "none"
    except ValueError:
        return False


def user_auth_without_system_credentials(ds_type: str) -> bool:
    """True when a per-user connection of this type has no shared account (see
    the registry field). Unknown types default to False."""
    try:
        return bool(get_entry(ds_type).user_auth_without_system_credentials)
    except ValueError:
        return False


def supports_user_auth(ds_type: str) -> bool:
    """True when at least one auth variant is allowed in the `user` scope —
    i.e. the connector can run under a `user_required` policy where each
    member signs in with their own credentials. Single-mechanism, system-only
    connectors (Kubernetes: one service-account token) return False, and the
    connect form hides the "Require user authentication" toggle for them.
    Unknown types default to True (never hide a control by accident)."""
    try:
        variants = get_entry(ds_type).credentials_auth.by_auth or {}
    except ValueError:
        return True
    if any("user" in (v.scopes or []) for v in variants.values()):
        return True
    # Admin-mapped identity: per-user auth binds credential fields to member
    # attributes instead of asking members for credentials.
    return bool(member_bindable_fields(ds_type))


def member_identity_auth(ds_type: str) -> dict[str, str]:
    """Auth variants of ``ds_type`` that sign each member in by their own BOW
    identity: variant name -> what identifies the member ("email")."""
    entry = REGISTRY.get(ds_type)
    if entry is None:
        return {}
    return {
        name: variant.member_identity
        for name, variant in entry.credentials_auth.by_auth.items()
        if variant.member_identity
    }


def member_identity_for(ds_type: str, config) -> Optional[str]:
    """What identifies a member on a connection of ``ds_type`` with ``config``
    ("email"), or None when its auth variant does not sign members in itself."""
    variants = member_identity_auth(ds_type)
    if not variants:
        return None
    if isinstance(config, str):
        try:
            import json as _json
            config = _json.loads(config)
        except ValueError:
            config = None
    auth_type = (config or {}).get("auth_type") if isinstance(config, dict) else None
    return variants.get(auth_type or REGISTRY[ds_type].credentials_auth.default)


def member_bindable_fields(ds_type: str, auth_type: Optional[str] = None) -> list[str]:
    """Credential fields an admin may bind to a member attribute under
    "Require user authentication" (``ui:memberBindable`` in the schema of
    ``auth_type``, default variant when None). [] for most types."""
    try:
        entry = get_entry(ds_type)
    except ValueError:
        return []
    variant = entry.credentials_auth.by_auth.get(auth_type or entry.credentials_auth.default)
    if variant is None:
        return []
    return [
        name
        for name, field in variant.schema.model_fields.items()
        if isinstance(field.json_schema_extra, dict)
        and field.json_schema_extra.get("ui:memberBindable") is True
    ]


def default_credentials_schema_for(ds_type: str) -> Type[BaseModel]:
    entry = get_entry(ds_type)
    default = entry.credentials_auth.default
    variant = entry.credentials_auth.by_auth.get(default)
    if not variant:
        raise ValueError("No default credentials schema defined")
    return variant.schema


def credentials_schema_for(ds_type: str, auth_type: Optional[str]) -> Type[BaseModel]:
    entry = get_entry(ds_type)
    selected = auth_type or entry.credentials_auth.default
    variant = entry.credentials_auth.by_auth.get(selected)
    if not variant:
        raise ValueError("Unsupported authentication method for this data source")
    return variant.schema


def auth_variant_enabled(variant: Optional[AuthVariant]) -> bool:
    """False when the variant depends on a deployment opt-in that is off."""
    flag = getattr(variant, "requires_security_flag", None)
    if not flag:
        return True
    try:
        return bool(getattr(settings.bow_config.security, flag, False))
    except Exception:
        return False


def disabled_auth_variant(ds_type: Optional[str], auth_type: Optional[str]) -> Optional[AuthVariant]:
    """The variant `auth_type` names when the deployment has not enabled it,
    else None (enabled, unknown type, or no auth_type given)."""
    if not ds_type or not auth_type:
        return None
    try:
        variant = get_entry(ds_type).credentials_auth.by_auth.get(auth_type)
    except ValueError:
        return None
    if variant is None or auth_variant_enabled(variant):
        return None
    return variant


def credentials_for_auth_method(
    ds_type: Optional[str],
    auth_type: Optional[str],
    credentials: Optional[dict],
) -> dict:
    """System credentials with the fields of *other* auth methods removed.

    Credential edits are merged over the saved blob so one secret can be
    rotated without resending the rest. When the method itself changes, that
    merge leaves the old method's fields behind — a pasted key next to a
    "use the server's identity" marker, or the reverse — and the client would
    have to guess which one is meant. The connection's `auth_type` is the
    answer, so keep only what that method (or no method in particular) owns.

    Conservative on purpose: nothing is removed unless the connector opted in
    (`AuthOptions.exclusive_methods`) and the selected method is a known
    system-scope variant that declares its fields (a schema accepting extras
    keeps everything). Only fields declared by another system-scope variant
    are dropped; `oauth_*` sign-in overrides are shared and always kept.
    """
    creds = dict(credentials or {})
    if not ds_type:
        return creds
    try:
        options = get_entry(ds_type).credentials_auth
    except ValueError:
        return creds
    if not options.exclusive_methods:
        return creds
    selected = options.by_auth.get(auth_type or options.default)
    if selected is None or "system" not in (selected.scopes or []):
        return creds
    if (getattr(selected.schema, "model_config", None) or {}).get("extra") == "allow":
        return creds
    own = set(selected.schema.model_fields)
    foreign: set[str] = set()
    for name, variant in options.by_auth.items():
        if variant is selected or "system" not in (variant.scopes or []):
            continue
        foreign |= set(variant.schema.model_fields) - own
    return {k: v for k, v in creds.items() if k not in foreign or k.startswith("oauth_")}


def tool_provider_types() -> set[str]:
    """Connection types that act as tool providers (is_connection=False).

    Used by the agent runtime to find connections whose tools can be called
    from the agent, by the indexing service to skip schema indexing, and by
    the create/update flows to skip data-source-flavoured validation.
    """
    return {t for t, e in REGISTRY.items() if not e.is_connection}


# Human-readable noun per data_shape. Single source of truth for catalog-item
# copy ("Found N files", "Discovered N tables") — use `catalog_nouns_for` so
# per-entry overrides (Power BI model tables, mail messages) are honored.
SHAPE_NOUNS: Dict[str, tuple] = {
    "tables": ("table", "tables"),
    "files": ("file", "files"),
    "objects": ("collection", "collections"),
    "tools": ("tool", "tools"),
}


def data_shape_for(ds_type: str) -> str:
    """Data shape for a type; 'tables' for unknown types (SQL-style default)."""
    entry = REGISTRY.get(ds_type)
    return entry.data_shape if entry is not None else "tables"


def catalog_nouns_override(ds_type: str) -> Optional[list]:
    """The entry's own (singular, plural) catalog noun when it sets one, for
    the UI; None leaves the UI on its data_shape noun."""
    entry = REGISTRY.get(ds_type)
    return list(entry.catalog_nouns) if entry is not None and entry.catalog_nouns else None


def catalog_nouns_for(ds_type: str) -> tuple:
    """(singular, plural) noun for a type's catalog items.

    Prefers the entry's `catalog_nouns` override, then its data_shape noun,
    then the SQL-style default.
    """
    entry = REGISTRY.get(ds_type)
    if entry is None:
        return SHAPE_NOUNS["tables"]
    if entry.catalog_nouns:
        return tuple(entry.catalog_nouns)
    return SHAPE_NOUNS.get(entry.data_shape, ("item", "items"))


def resolve_client_class(ds_type: str):
    """Resolve client class via configured path; fallback to dynamic naming."""
    from importlib import import_module
    import logging

    logger = logging.getLogger(__name__)

    entry = get_entry(ds_type)
    if entry.client_path:
        try:
            module_path, _, class_name = entry.client_path.rpartition(".")
            module = import_module(module_path)
            return getattr(module, class_name)
        except Exception as exc:
            # The explicit client_path is the contract; falling back to the
            # naming-convention path silently has caused real bugs (a broken
            # import in graph_drive_client showed up as "No module named
            # onedrive_client"). Surface the actual failure rather than
            # swallowing it.
            logger.exception(
                "resolve_client_class: configured client_path %r failed to import "
                "for type=%r; falling back to dynamic resolution. Real error: %s",
                entry.client_path, ds_type, exc,
            )

    # Fallback to dynamic resolution used previously
    module_name = f"app.data_sources.clients.{ds_type.lower()}_client"
    title = "".join(word[:1].upper() + word[1:] for word in ds_type.split("_"))
    class_name = f"{title}Client"
    module = import_module(module_name)
    return getattr(module, class_name)
