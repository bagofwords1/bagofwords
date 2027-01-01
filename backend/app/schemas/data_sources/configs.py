from __future__ import annotations

import re
from typing import Optional, List, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


# PostgreSQL
class PostgreSQLCredentials(BaseModel):
    user: str = Field(..., title="User", description="", json_schema_extra={"ui:type": "string"})
    # Password can be empty for some deployments; treat as optional/blank-allowed
    password: str = Field("", title="Password", description="", json_schema_extra={"ui:type": "password"})

#
# OracleDB
#
class OracleCredentials(BaseModel):
    user: str = Field(..., title="User", description="", json_schema_extra={"ui:type": "string"})
    password: str = Field(..., title="Password", description="", json_schema_extra={"ui:type": "password"})


class OracleConfig(BaseModel):
    host: str = Field(..., title="Host", description="", json_schema_extra={"ui:type": "string"})
    port: int = Field(1521, ge=1, le=65535, title="Port", description="", json_schema_extra={"ui:type": "number"})
    service_name: str = Field(..., title="Service Name", description="Oracle service name (not SID)", json_schema_extra={"ui:type": "string"})
    schema: Optional[str] = Field(
        None,
        title="Schema",
        description="Optional schema or comma-separated list of schemas",
        json_schema_extra={"ui:type": "string"}
    )
    use_tcps: bool = Field(
        False,
        title="Use TCPS (TLS)",
        description="Connect over TCPS (TLS-encrypted SQL*Net) instead of plain TCP. Enable when the listener port only accepts TLS connections.",
        json_schema_extra={"ui:type": "boolean"},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description="Verify the server TLS certificate when using TCPS. Disable for certificates signed by an internal CA the backend host does not trust.",
        json_schema_extra={"ui:type": "boolean"},
    )
    index_routines: bool = Field(
        False,
        title="Index stored procedures & functions",
        description="Also index procedures, functions and packages with their source. The agent reads their logic and may call functions inside queries; use a read-only database account.",
        json_schema_extra={"ui:type": "boolean"},
    )


class SapHanaCredentials(BaseModel):
    user: str = Field(
        ...,
        title="User",
        description="Database user. For SAP Datasphere, a space database user (e.g. MYSPACE#ANALYST).",
        json_schema_extra={"ui:type": "string"},
    )
    password: str = Field(..., title="Password", description="", json_schema_extra={"ui:type": "password"})


class Db2Credentials(BaseModel):
    user: str = Field(
        ...,
        title="User",
        description="Database user (on z/OS, the RACF user ID). Use an account with read-only access.",
        json_schema_extra={"ui:type": "string"},
    )
    password: str = Field(..., title="Password", description="", json_schema_extra={"ui:type": "password"})


class Db2Config(BaseModel):
    host: str = Field(..., title="Host", description="Db2 server hostname or IP address.", json_schema_extra={"ui:type": "string"})
    port: int = Field(
        50000,
        ge=1,
        le=65535,
        title="Port",
        description="50000 on LUW, 446 on z/OS.",
        json_schema_extra={"ui:type": "number"},
    )
    database: str = Field(
        ...,
        title="Database",
        description="Database name on Db2 LUW; the location name on Db2 for z/OS; the relational database (RDB) name on IBM i.",
        json_schema_extra={"ui:type": "string"},
    )
    schema: Optional[str] = Field(
        None,
        title="Schema",
        description="Optional schema or comma-separated list of schemas to index (on IBM i, libraries). Leave empty to index every non-system schema.",
        json_schema_extra={"ui:type": "string"},
    )
    platform: str = Field(
        "auto",
        title="Db2 product",
        description="auto detects the product on connect. Set luw (Linux/Unix/Windows, Db2 on Cloud), zos (mainframe) or ibmi (IBM i / AS/400) to force it.",
        json_schema_extra={"ui:type": "select", "ui:options": ["auto", "luw", "zos", "ibmi"]},
    )
    ssl: bool = Field(
        False,
        title="Use TLS",
        description="Connect over TLS (SECURITY=SSL). Point Port at the server's TLS port.",
        json_schema_extra={"ui:type": "boolean"},
    )
    ssl_ca: Optional[str] = Field(
        None,
        title="CA Certificate (PEM)",
        description="Certificate authority that signed the Db2 server certificate, pasted as PEM text. Needed when TLS is on and the certificate is signed by an internal CA.",
        json_schema_extra={"ui:type": "textarea"},
    )


class IbmiCredentials(BaseModel):
    user: str = Field(
        ...,
        title="User profile",
        description="IBM i user profile. Use a profile with read-only authority to the libraries you index.",
        json_schema_extra={"ui:type": "string"},
    )
    password: str = Field(..., title="Password", description="", json_schema_extra={"ui:type": "password"})


class IbmiConfig(BaseModel):
    host: str = Field(..., title="Host", description="IBM i hostname or IP address. The system needs IBM's Mapepire server (once: yum install mapepire-server, then sc start mapepire).", json_schema_extra={"ui:type": "string"})
    port: int = Field(
        8076,
        ge=1,
        le=65535,
        title="Mapepire port",
        description="Mapepire port, 8076 by default.",
        json_schema_extra={"ui:type": "number"},
    )
    schema: Optional[str] = Field(
        None,
        title="Libraries",
        description="Optional library (schema) or comma-separated list of libraries to index. Leave empty to index every non-system library.",
        json_schema_extra={"ui:type": "string"},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify TLS certificate",
        description="Check the Mapepire server certificate. Mapepire generates a self-signed certificate unless one is installed — paste it below, or turn this off for a trusted network.",
        json_schema_extra={"ui:type": "boolean"},
    )
    ssl_ca: Optional[str] = Field(
        None,
        title="Server Certificate (PEM)",
        description="Certificate (or CA) to trust for the Mapepire server, pasted as PEM text.",
        json_schema_extra={"ui:type": "textarea"},
    )


class SapHanaConfig(BaseModel):
    host: str = Field(
        ...,
        title="Host",
        description="SQL endpoint host. For SAP HANA Cloud / Datasphere, the instance hostname (…hanacloud.ondemand.com).",
        json_schema_extra={"ui:type": "string"},
    )
    port: int = Field(
        443,
        ge=1,
        le=65535,
        title="Port",
        description="SQL port — 443 for HANA Cloud / Datasphere, 3<instance>13 or 3<instance>41 for on-premise HANA.",
        json_schema_extra={"ui:type": "number"},
    )
    database: Optional[str] = Field(
        None,
        title="Tenant Database",
        description="Optional tenant database name when connecting through the system database of a multitenant HANA (leave empty for HANA Cloud / Datasphere).",
        json_schema_extra={"ui:type": "string"},
    )
    schema: Optional[str] = Field(
        None,
        title="Schema",
        description="Optional schema or comma-separated list of schemas (for Datasphere, the space schema).",
        json_schema_extra={"ui:type": "string"},
    )
    encrypt: bool = Field(
        True,
        title="Encrypt (TLS)",
        description="Connect over TLS. Required for HANA Cloud and SAP Datasphere; disable only for on-premise systems without TLS.",
        json_schema_extra={"ui:type": "boolean"},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description="Verify the server TLS certificate. Disable for certificates signed by an internal CA the backend host does not trust.",
        json_schema_extra={"ui:type": "boolean"},
    )


# SAP Datasphere (cloud semantic layer via the OData Consumption API)
class SapDatasphereConfig(BaseModel):
    host: str = Field(
        ...,
        title="Tenant Host",
        description="Datasphere consumption host, e.g. mytenant.us10.hcs.cloud.sap (no https:// or path).",
        json_schema_extra={"ui:type": "string"},
    )
    token_url: str = Field(
        ...,
        title="OAuth Token URL",
        description="Token endpoint from Administration → App Integration, e.g. https://<subdomain>.authentication.<region>.hana.ondemand.com/oauth/token",
        json_schema_extra={"ui:type": "string"},
    )
    authorization_url: Optional[str] = Field(
        None,
        title="OAuth Authorization URL",
        description="Authorize endpoint (needed only for per-user sign-in), e.g. https://<subdomain>.authentication.<region>.hana.ondemand.com/oauth/authorize",
        json_schema_extra={"ui:type": "string"},
    )
    scopes: Optional[str] = Field(
        None,
        title="OAuth Scopes",
        description="Optional space-separated OAuth scopes sent with the token request. Leave empty for a standard Datasphere OAuth client.",
        json_schema_extra={"ui:type": "string"},
    )
    space: Optional[str] = Field(
        None,
        title="Space",
        description="Optional Space ID(s), comma-separated, to scope discovery. If empty, all accessible spaces are discovered.",
        json_schema_extra={"ui:type": "string"},
    )
    catalog_path: str = Field(
        "/api/v1/dwc/catalog",
        title="Catalog API Path",
        description="Base path of the catalog API. Default suits current tenants; newer tenants may use /api/v1/datasphere/consumption/catalog.",
        json_schema_extra={"ui:type": "string"},
    )
    consumption_path: str = Field(
        "/api/v1/dwc/consumption",
        title="Consumption API Path",
        description="Base path of the consumption (data) API. Newer tenants may use /api/v1/datasphere/consumption.",
        json_schema_extra={"ui:type": "string"},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description="Verify the server TLS certificate. Disable only for test endpoints with self-signed certificates.",
        json_schema_extra={"ui:type": "boolean"},
    )

    @field_validator("authorization_url")
    @classmethod
    def _authorization_url_is_http(cls, v):
        return _require_http_url(v, "authorization_url")

    @field_validator("token_url")
    @classmethod
    def _token_url_is_http(cls, v):
        # The technical user's client secret is POSTed here; refuse anything
        # that is not an absolute http(s) URL.
        return _require_http_url(v, "token_url")


def _require_http_url(v, field: str):
    """Browser-navigation URLs (OAuth authorize endpoints) must be absolute
    http(s); a javascript: value would execute when the user clicks Sign in."""
    if v is None or (isinstance(v, str) and not v.strip()):
        return v
    from app.core.url_safety import is_safe_http_url
    if not is_safe_http_url(v.strip()):
        raise ValueError(f"{field} must be an absolute http(s) URL")
    return v


class SapDatasphereCredentials(BaseModel):
    """Technical User (client_credentials) for discovery/indexing and shared
    queries, plus an optional Interactive client for per-user sign-in."""
    client_id: str = Field(
        ...,
        title="Client ID",
        description="OAuth client ID of a Technical User (client credentials) created in Administration → App Integration.",
        json_schema_extra={"ui:type": "string"},
    )
    client_secret: str = Field(
        ...,
        title="Client Secret",
        description="Secret for the Technical User OAuth client.",
        json_schema_extra={"ui:type": "password"},
    )
    oauth_client_id: Optional[str] = Field(
        None,
        title="Interactive OAuth Client ID",
        description="Client ID of an Interactive Usage OAuth client for per-user sign-in (authorization code flow). Required only when users query as themselves.",
        json_schema_extra={"ui:type": "string"},
    )
    oauth_client_secret: Optional[str] = Field(
        None,
        title="Interactive OAuth Client Secret",
        description="Secret for the Interactive Usage OAuth client.",
        json_schema_extra={"ui:type": "password"},
    )


# SAP BusinessObjects (on-prem BI platform via the /biprws RESTful Web Service SDK)
class BusinessObjectsConfig(BaseModel):
    host: str = Field(
        ...,
        title="Host",
        description="BusinessObjects web tier base URL, e.g. https://boserver:6405 (the /biprws path is added automatically).",
        json_schema_extra={"ui:type": "string"},
    )
    base_path: str = Field(
        "/biprws",
        title="REST Base Path",
        description="Base path of the RESTful Web Service SDK. Default suits standard deployments.",
        json_schema_extra={"ui:type": "string"},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description="Verify the server TLS certificate. Disable only for internal CAs the backend host does not trust.",
        json_schema_extra={"ui:type": "boolean"},
    )


class BusinessObjectsCredentials(BaseModel):
    """Named-user logon to the CMS. `auth_type` selects the authentication
    plugin; the logon resolves to a named BI user whose universe/object security
    applies to every query."""
    username: str = Field(
        ...,
        title="User",
        description="BusinessObjects user name (resolved against the selected authentication type).",
        json_schema_extra={"ui:type": "string"},
    )
    password: str = Field(
        ...,
        title="Password",
        description="",
        json_schema_extra={"ui:type": "password"},
    )
    auth_type: Literal["secEnterprise", "secLDAP", "secWinAD", "secSAPR3"] = Field(
        "secEnterprise",
        title="Authentication Type",
        description="CMS authentication plugin: secEnterprise (native), secLDAP, secWinAD (Active Directory), or secSAPR3 (SAP).",
        json_schema_extra={"ui:type": "select", "ui:options": ["secEnterprise", "secLDAP", "secWinAD", "secSAPR3"]},
    )


class BusinessObjectsTrustedCredentials(BaseModel):
    """Trusted authentication: the platform asserts an already-authenticated
    named user WITHOUT their password, using a shared secret configured in
    CMC → Authentication → Enterprise → Trusted Authentication. This is the
    SSO-agnostic per-user path."""
    trusted_user: str = Field(
        ...,
        title="User to Impersonate",
        description="Named BusinessObjects user to log on as (no password needed under trusted authentication).",
        json_schema_extra={"ui:type": "string"},
    )
    shared_secret: str = Field(
        ...,
        title="Trusted Shared Secret",
        description="Shared secret from CMC → Authentication → Enterprise → Trusted Authentication (TrustedPrincipal.conf).",
        json_schema_extra={"ui:type": "password"},
    )


# IBM Cognos Analytics (REST service)
class CognosConfig(BaseModel):
    server_url: str = Field(
        ...,
        title="Server URL",
        description=(
            "Base URL of the Cognos Analytics server, e.g. https://cognos.example.com:9300 or "
            "https://cognos.example.com/ibmcognos. For single sign-on, use the gateway URL."
        ),
        json_schema_extra={"ui:type": "string", "ui:order": 1},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description=(
            "Verify the server TLS certificate. Disable only for internal CAs the backend host does not trust; "
            "with it off, the sign-in is sent to an unverified server, so adding the CA is preferred."
        ),
        json_schema_extra={"ui:type": "boolean", "ui:order": 2},
    )
    content_paths: Optional[str] = Field(
        None,
        title="Folders",
        description=(
            "Optional folders under Team content to index, one per line or comma-separated "
            "(e.g. Finance/Reporting). Leave empty to index everything the account can read."
        ),
        json_schema_extra={"ui:type": "textarea", "ui:order": 3},
    )
    include_my_content: bool = Field(
        False,
        title="Include My content",
        description="Also index the signed-in account's personal folder.",
        json_schema_extra={"ui:type": "boolean", "ui:order": 4},
    )
    index_reports: bool = Field(
        True,
        title="Index reports",
        description="Index saved reports and report views: their columns, prompts and source model. They can then be run with prompt values.",
        json_schema_extra={"ui:type": "boolean", "ui:order": 5},
    )
    index_dashboards: bool = Field(
        True,
        title="Index dashboards",
        description="Index dashboards, stories and explorations: which fields each visualisation shows and which model feeds it.",
        json_schema_extra={"ui:type": "boolean", "ui:order": 6},
    )
    adhoc_queries: bool = Field(
        True,
        title="Model queries",
        description=(
            "Let agents query data modules and packages directly (dimensions, measures, filters). Each query is "
            "saved as a temporary report in the signed-in account's My content, run, and deleted. Turn off to "
            "allow saved reports only."
        ),
        json_schema_extra={"ui:type": "boolean", "ui:order": 7},
    )
    api_path: str = Field(
        "/api/v1",
        title="REST path",
        description="Path of the REST service under the server URL. The default suits standard installations.",
        json_schema_extra={"ui:type": "string", "ui:advanced": True, "ui:order": 10},
    )
    mashup_path: str = Field(
        "/bi/v1/disp/rds",
        title="Mashup Service path",
        description=(
            "Path of the Mashup Service (report data service) under the server URL. Reports are run through it "
            "on servers whose REST service has no report execution, such as Cognos Analytics 11.x and 12.0.x."
        ),
        json_schema_extra={"ui:type": "string", "ui:advanced": True, "ui:order": 11},
    )
    report_spec_version: str = Field(
        "14.3",
        title="Report specification version",
        description=(
            "Schema version written into the temporary report of a model query. Servers accept their own "
            "version and older ones; raise it only if the server asks for a newer one."
        ),
        json_schema_extra={"ui:type": "string", "ui:advanced": True, "ui:order": 12},
    )


class CognosCredentials(BaseModel):
    """Named-user sign-in to an authentication namespace. Content permissions
    and data security of that user apply to everything indexed and queried."""
    namespace: str = Field(
        ...,
        min_length=1,
        title="Namespace",
        description="Authentication namespace ID, as shown on the Cognos sign-in page (e.g. LDAP or an Active Directory namespace).",
        json_schema_extra={"ui:type": "string"},
    )
    username: str = Field(..., min_length=1, title="Username", json_schema_extra={"ui:type": "string"})
    password: str = Field(..., min_length=1, title="Password", json_schema_extra={"ui:type": "password"})


class CognosApiKeyCredentials(BaseModel):
    """An API login key stands in for the user who created it. It is the way in
    when the namespace only signs users in through single sign-on (SAML,
    OpenID Connect) and on Cognos Analytics on Cloud."""
    api_key: str = Field(
        ...,
        min_length=1,
        title="API key",
        description="Created in Cognos under your profile > Profile and settings > My API keys. Shown once: copy it when it is generated.",
        json_schema_extra={"ui:type": "password"},
    )


class CognosWindowsCredentials(BaseModel):
    """Windows credentials for a gateway with integrated authentication (NTLM / Negotiate)."""
    windows_auth: bool = Field(True, json_schema_extra={"ui:hidden": True})
    username: str = Field(
        ...,
        min_length=1,
        title="Domain username",
        description="DOMAIN\\username or user@domain. The gateway signs this account in to Cognos.",
        json_schema_extra={"ui:type": "string"},
    )
    password: str = Field(..., min_length=1, title="Password", json_schema_extra={"ui:type": "password"})

    @model_validator(mode="after")
    def require_windows_auth(self):
        if not self.windows_auth:
            raise ValueError("Windows authentication must be enabled for this authentication variant.")
        return self


class CognosKerberosCredentials(BaseModel):
    """Kerberos service account from a keytab or ticket cache mounted on the server."""
    kerberos: bool = Field(True, json_schema_extra={"ui:hidden": True})
    principal: str | None = Field(
        None,
        title="Service principal",
        description=(
            "Optional service-account principal (svc_bow@EXAMPLE.COM). Administrators mount krb5.conf and the "
            "client keytab (KRB5_CLIENT_KTNAME) on the BOW server. Requests run as this account, not as the "
            "signed-in user."
        ),
        json_schema_extra={"ui:type": "string"},
    )

    @model_validator(mode="after")
    def require_kerberos(self):
        if not self.kerberos:
            raise ValueError("Kerberos must be enabled for this authentication variant.")
        return self


# SAP BW / BW4HANA (analytical access over the XMLA web service)
class SapBwXmlaConfig(BaseModel):
    host: str = Field(
        ...,
        title="Host",
        description="BW application server base URL, e.g. https://bw.example.com:44300 (the XMLA path is added automatically).",
        json_schema_extra={"ui:type": "string"},
    )
    xmla_path: str = Field(
        "/sap/bw/xml/soap/xmla",
        title="XMLA Service Path",
        description="ICF path of the BW XMLA web service. Default suits standard systems; activate it in transaction SICF.",
        json_schema_extra={"ui:type": "string"},
    )
    sap_client: Optional[str] = Field(
        None,
        title="SAP Client",
        description="Optional SAP client/mandant (e.g. 100).",
        json_schema_extra={"ui:type": "string"},
    )
    sap_language: Optional[str] = Field(
        None,
        title="Logon Language",
        description="Optional logon language (e.g. EN).",
        json_schema_extra={"ui:type": "string"},
    )
    catalog: Optional[str] = Field(
        None,
        title="Catalog",
        description="Optional single InfoProvider/catalog to scope discovery to. If empty, all visible catalogs are discovered.",
        json_schema_extra={"ui:type": "string"},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description="Verify the server TLS certificate. Disable only for internal CAs the backend host does not trust.",
        json_schema_extra={"ui:type": "boolean"},
    )


class SapBwXmlaCredentials(BaseModel):
    """Per-user SAP credentials (Basic auth). The query runs under this named
    SAP user, so BW analysis authorizations (RSECADMIN) are enforced."""
    username: str = Field(
        ...,
        title="SAP User",
        description="SAP user name. For per-user security each user provides their own SAP credentials.",
        json_schema_extra={"ui:type": "string"},
    )
    password: str = Field(..., title="Password", description="", json_schema_extra={"ui:type": "password"})


class PostgreSQLConfig(BaseModel):
    host: str = Field(..., title="Host", description="", json_schema_extra={"ui:type": "string"})
    port: int = Field(5432, ge=1, le=65535, title="Port", description="", json_schema_extra={"ui:type": "number"})
    database: str = Field(..., title="Database", description="", json_schema_extra={"ui:type": "string"})
    schema: Optional[str] = Field(
        None,
        title="Schema",
        description="Optional schema or comma-separated list of schemas",
        json_schema_extra={"ui:type": "string"}
    )
    sslmode: str = Field(
        "prefer",
        title="SSL Mode",
        description="libpq sslmode: disable, allow, prefer, require, verify-ca, verify-full. Use 'require' for IAM-authenticated connections (e.g. AWS RDS), which reject unencrypted logins.",
        json_schema_extra={"ui:type": "select", "ui:options": ["disable", "allow", "prefer", "require", "verify-ca", "verify-full"]}
    )
    index_routines: bool = Field(
        False,
        title="Index stored procedures & functions",
        description="Also index procedures and functions with their source. The agent reads their logic and may call functions inside queries; use a read-only database account.",
        json_schema_extra={"ui:type": "boolean"},
    )
    include_system_schemas: bool = Field(
        False,
        title="Index system catalog",
        description="Also index pg_catalog and information_schema (pg_stat_activity, pg_locks, ...) so the agent can answer questions about the database itself.",
        json_schema_extra={"ui:type": "boolean"},
    )


class PostgreSQLMultiConfig(BaseModel):
    host: str = Field(..., title="Host", description="", json_schema_extra={"ui:type": "string"})
    port: int = Field(5432, ge=1, le=65535, title="Port", description="", json_schema_extra={"ui:type": "number"})
    databases: str = Field(
        ...,
        title="Databases",
        description="Comma-separated database names, globs and !-exclusions, e.g. 'tenant_*, !tenant_test'. Matching is case-sensitive. Every matching database is unified into one set of tables with a tenant_db column.",
        json_schema_extra={"ui:type": "string", "ui:titleKey": "data.postgresqlMulti.databasesTitle",
                           "ui:descriptionKey": "data.postgresqlMulti.databasesDescription"},
    )
    schema: Optional[str] = Field(
        None,
        title="Schema",
        description="Optional schema or comma-separated list of schemas",
        json_schema_extra={"ui:type": "string"},
    )
    sslmode: str = Field(
        "prefer",
        title="SSL Mode",
        description="libpq sslmode: disable, allow, prefer, require, verify-ca, verify-full. Use 'require' for IAM-authenticated connections (e.g. AWS RDS), which reject unencrypted logins.",
        json_schema_extra={"ui:type": "select", "ui:options": ["disable", "allow", "prefer", "require", "verify-ca", "verify-full"]},
    )
    discovery_database: str = Field(
        "postgres",
        title="Discovery Database",
        description="Database used to list the server's databases. Default: postgres.",
        json_schema_extra={"ui:type": "string", "ui:titleKey": "data.postgresqlMulti.discoveryDatabaseTitle",
                           "ui:descriptionKey": "data.postgresqlMulti.discoveryDatabaseDescription"},
    )
    table_exclude_pattern: Optional[str] = Field(
        None,
        title="Table Exclude Pattern",
        description="Optional regular expression; tables whose name matches are not indexed, e.g. '^day_\\d{2}'. Changing it removes newly excluded tables and the agent's selection of them on the next index.",
        json_schema_extra={"ui:type": "string", "ui:titleKey": "data.postgresqlMulti.tableExcludeTitle",
                           "ui:descriptionKey": "data.postgresqlMulti.tableExcludeDescription"},
    )

    @field_validator("table_exclude_pattern")
    @classmethod
    def _check_table_exclude_pattern(cls, value):
        return validate_table_exclude_pattern(value)

    @model_validator(mode="after")
    def _check_databases_spec(self):
        entries = [e.strip() for e in self.databases.split(",")]
        if any(not e or e == "!" for e in entries):
            raise ValueError("databases must not contain empty entries")
        includes, _, _ = parse_athena_database_spec(self.databases)
        if not includes:
            raise ValueError("databases needs at least one database name or pattern, not only !-exclusions")
        return self


# SQLite (local file database)
class SQLiteCredentials(BaseModel):
    class Config:
        extra = "allow"


class SQLiteConfig(BaseModel):
    database: str = Field(
        ...,
        title="Database Path",
        description="Absolute path to SQLite .db/.sqlite file. Example: /data/mydb.sqlite",
        json_schema_extra={"ui:type": "string"}
    )


# MySQL/MariaDB/MSSQL - Combined since they share the same structure
class SQLCredentials(BaseModel):
    user: Optional[str] = Field(
        None,
        title="User",
        description="Leave blank to use anonymous database access.",
        json_schema_extra={"ui:type": "string"},
    )
    password: Optional[str] = Field(
        None,
        title="Password",
        description="Leave blank to use anonymous database access or empty password.",
        json_schema_extra={"ui:type": "password"},
    )

    @model_validator(mode="after")
    def validate_user_password(cls, model: "SQLCredentials") -> "SQLCredentials":
        if model.password not in (None, "") and model.user in (None, ""):
            raise ValueError("A user must be provided when supplying a password.")
        return model


class SQLConfig(BaseModel):
    host: str = Field(..., title="Host", description="", json_schema_extra={"ui:type": "string"})
    port: int = Field(..., ge=1, le=65535, title="Port", description="", json_schema_extra={"ui:type": "number"})
    database: str = Field(..., title="Database", description="", json_schema_extra={"ui:type": "string"})
    # MySQL, MariaDB and SQL Server (MssqlConfig) — the clients that index routines.
    index_routines: bool = Field(
        False,
        title="Index stored procedures & functions",
        description="Also index procedures and functions with their source. The agent reads their logic and may call scalar functions inside queries; use a read-only database account.",
        json_schema_extra={"ui:type": "boolean"},
    )


# Snowflake
class SnowflakeCredentials(BaseModel):
    user: str = Field(..., title="User", description="", json_schema_extra={"ui:type": "string"})
    password: str = Field(..., title="Password", description="", json_schema_extra={"ui:type": "password"})
    oauth_client_id: Optional[str] = Field(
        None,
        title="OAuth Client ID",
        description="Client ID of a Snowflake OAuth security integration (CREATE SECURITY INTEGRATION ... TYPE = OAUTH) for per-user sign-in",
        json_schema_extra={"ui:type": "string"},
    )
    oauth_client_secret: Optional[str] = Field(
        None,
        title="OAuth Client Secret",
        description="Client secret of the Snowflake OAuth security integration for per-user sign-in",
        json_schema_extra={"ui:type": "password"},
    )


class SnowflakeKeypairCredentials(BaseModel):
    user: str = Field(..., title="User", description="", json_schema_extra={"ui:type": "string"})
    private_key_pem: str = Field(
        ...,
        title="Private Key (PEM)",
        description="PEM-encoded RSA private key used for Snowflake key pair authentication",
        json_schema_extra={"ui:type": "textarea"},
    )
    private_key_passphrase: Optional[str] = Field(
        None,
        title="Private Key Passphrase",
        description="Passphrase for the encrypted private key, if applicable",
        json_schema_extra={"ui:type": "password"},
    )
    oauth_client_id: Optional[str] = Field(
        None,
        title="OAuth Client ID",
        description="Client ID of a Snowflake OAuth security integration (CREATE SECURITY INTEGRATION ... TYPE = OAUTH) for per-user sign-in",
        json_schema_extra={"ui:type": "string"},
    )
    oauth_client_secret: Optional[str] = Field(
        None,
        title="OAuth Client Secret",
        description="Client secret of the Snowflake OAuth security integration for per-user sign-in",
        json_schema_extra={"ui:type": "password"},
    )


class SnowflakeConfig(BaseModel):
    account: str = Field(..., title="Account", description="The unique account identifier. For example: ABCDEF-GHIJKL", json_schema_extra={"ui:type": "string"})
    warehouse: str = Field(..., title="Warehouse", description="", json_schema_extra={"ui:type": "string"})
    database: str = Field(
        ...,
        title="Database",
        description=(
            "Database, or a comma-separated list of databases on this account. The first is the "
            "default. With more than one, tables are named DATABASE.SCHEMA.TABLE and the agent can "
            "join across them in one query."
        ),
        json_schema_extra={"ui:type": "string"},
    )
    schema: Optional[str] = Field(
        None,
        title="Schema",
        description=(
            "Optional schema or comma-separated list of schemas (leave empty to index the whole database). "
            "With several databases, write DATABASE.SCHEMA; a plain SCHEMA belongs to the first database, "
            "and a database with no entry is indexed in full."
        ),
        json_schema_extra={"ui:type": "string"},
    )
    role: Optional[str] = Field(
        None,
        title="Role",
        description="Optional Snowflake role to use for this connection",
        json_schema_extra={"ui:type": "string"},
    )
    query_tag_enabled: bool = Field(
        True,
        title="Tag queries",
        description="Set a JSON QUERY_TAG on every query (report, conversation turn, run and user IDs) so admins can match QUERY_HISTORY rows to BOW sessions. Turn off if you already set your own QUERY_TAG.",
        json_schema_extra={"ui:type": "boolean"},
    )
    query_tag_label: Optional[str] = Field(
        None,
        max_length=100,
        # Same character set app/data_sources/query_tag.py lets into a tag.
        pattern=r"^[A-Za-z0-9 _.:/@-]*$",
        title="Query tag label",
        description="Optional label added to the query tag as \"label\", e.g. a team or cost center. Letters, digits, spaces and _ . : / @ - only (max 100).",
        json_schema_extra={"ui:type": "string"},
    )


# BigQuery - credentials_json already contains all auth info
class BigQueryCredentials(BaseModel):
    credentials_json: str = Field(..., title="Service Account JSON", description="", json_schema_extra={"ui:type": "textarea"})
    oauth_client_id: Optional[str] = Field(
        None,
        title="OAuth Client ID",
        description="Google OAuth 2.0 Client ID for user sign-in (from Google Cloud Console > Credentials > OAuth 2.0 Client IDs)",
        json_schema_extra={"ui:type": "string"}
    )
    oauth_client_secret: Optional[str] = Field(
        None,
        title="OAuth Client Secret",
        description="Google OAuth 2.0 Client Secret for user sign-in",
        json_schema_extra={"ui:type": "password"}
    )


class BigQueryDefaultCredentials(BaseModel):
    """Keyless auth: the connection runs as the deployment's own Google
    identity (Application Default Credentials) and stores no secret. What that
    identity is — an attached service account, GKE Workload Identity, or a
    Workload Identity Federation config named by GOOGLE_APPLICATION_CREDENTIALS
    — is set up by the operator on the server, never through this form.
    """
    # The marker the client switches on. It travels with the credentials so
    # every code path that builds a client sees it; the form never shows it.
    use_application_default_credentials: bool = Field(
        True,
        title="Use Application Default Credentials",
        description="Authenticate as the identity configured on the server instead of a service account key.",
        json_schema_extra={"ui:type": "boolean", "ui:hidden": True},
    )
    target_service_account: Optional[str] = Field(
        None,
        max_length=254,
        title="Service account to impersonate (optional)",
        description="Email of a service account to run queries as, e.g. reader@my-project.iam.gserviceaccount.com. The server's identity needs the Service Account Token Creator role on it. Leave blank to query as the server's identity itself.",
        json_schema_extra={"ui:type": "string"},
    )
    oauth_client_id: Optional[str] = Field(
        None,
        title="OAuth Client ID",
        description="Google OAuth 2.0 Client ID for user sign-in (from Google Cloud Console > Credentials > OAuth 2.0 Client IDs)",
        json_schema_extra={"ui:type": "string"}
    )
    oauth_client_secret: Optional[str] = Field(
        None,
        title="OAuth Client Secret",
        description="Google OAuth 2.0 Client Secret for user sign-in",
        json_schema_extra={"ui:type": "password"}
    )

    @model_validator(mode="after")
    def validate_default_credentials(cls, model: "BigQueryDefaultCredentials") -> "BigQueryDefaultCredentials":
        if not model.use_application_default_credentials:
            raise ValueError("Application Default Credentials must remain enabled for this authentication method.")
        from app.data_sources.google_default_credentials import normalize_target_service_account
        model.target_service_account = normalize_target_service_account(model.target_service_account)
        return model


class BigQueryConfig(BaseModel):
    project_id: str = Field(..., title="Project ID", description="", json_schema_extra={"ui:type": "string"})
    dataset: str = Field(..., title="Dataset", description="", json_schema_extra={"ui:type": "string"})
    maximum_bytes_billed: Optional[int] = Field(
        None,
        title="Max Bytes Billed",
        description="Limit the number of bytes billed for the query. Keep blank to disable",
        json_schema_extra={"ui:type": "number"}
    )
    use_query_cache: bool = Field(
        False,
        title="Use Query Cache",
        description="Allow returning cached results if available",
        json_schema_extra={"ui:type": "boolean"}
    )


# NetSuite - all auth related fields should be in credentials
class NetSuiteCredentials(BaseModel):
    account_id: str = Field(..., title="Account ID", description="", json_schema_extra={"ui:type": "string"})
    consumer_key: str = Field(..., title="Consumer Key", description="", json_schema_extra={"ui:type": "string"})
    consumer_secret: str = Field(..., title="Consumer Secret", description="", json_schema_extra={"ui:type": "password"})
    token_id: str = Field(..., title="Token ID", description="", json_schema_extra={"ui:type": "string"})
    token_secret: str = Field(..., title="Token Secret", description="", json_schema_extra={"ui:type": "password"})


class NetSuiteConfig(BaseModel):
    table_filter: Optional[str] = Field(
        None,
        title="Table Filter",
        description="Optional comma-separated list of table names to include in schema discovery. If empty, discovers all tables.",
        json_schema_extra={"ui:type": "textarea"}
    )


# Clickhouse
class ClickhouseCredentials(BaseModel):
    user: str = Field(..., title="User", description="", json_schema_extra={"ui:type": "string"})
    password: str = Field(..., title="Password", description="", json_schema_extra={"ui:type": "password"})


class ClickhouseConfig(BaseModel):
    host: str = Field(..., title="Host", description="", json_schema_extra={"ui:type": "string"})
    port: int = Field(8123, ge=1, le=65535, title="Port", description="", json_schema_extra={"ui:type": "number"})
    database: Optional[str] = Field(
        None,
        title="Database",
        description="Can be a comma-separated list of databases. If not provided, will use all databases.",
        json_schema_extra={"ui:type": "string"}
    )

    secure: bool = Field(True, title="Secure", description="", json_schema_extra={"ui:type": "boolean"})


# ADP - all fields are sensitive
class ADPCredentials(BaseModel):
    client_id: str = Field(..., title="Client ID", description="", json_schema_extra={"ui:type": "string"})
    client_secret: str = Field(..., title="Client Secret", description="", json_schema_extra={"ui:type": "password"})
    username: str = Field(..., title="Username", description="", json_schema_extra={"ui:type": "string"})
    password: str = Field(..., title="Password", description="", json_schema_extra={"ui:type": "password"})


class ADPConfig(BaseModel):
    pass


# Salesforce
class SalesforceJWTCredentials(BaseModel):
    """Connected App JWT Bearer flow (OAuth 2.0 server-to-server). The app's
    certificate signs a short-lived JWT that is exchanged for an access token —
    no stored password, no interactive login. The Connected App must be admin
    pre-authorized for the service-account user."""
    consumer_key: str = Field(..., title="Consumer Key", description="The Connected App's Consumer Key (OAuth client_id)", json_schema_extra={"ui:type": "string"})
    private_key: str = Field(..., title="Private Key (PEM)", description="RSA private key (PEM) matching the certificate uploaded to the Connected App", json_schema_extra={"ui:type": "textarea"})
    username: str = Field(..., title="Username", description="Salesforce username to authenticate as (the JWT subject)", json_schema_extra={"ui:type": "string"})


class SalesforceClientCredentials(BaseModel):
    """Connected App Client Credentials flow (OAuth 2.0, Salesforce Winter '23+).
    The app authenticates with its key/secret alone — there is no username here
    because the identity comes from the **Run As** user configured on the app
    itself (Setup → Connected Apps → Manage → OAuth Policies → Client
    Credentials Flow). Salesforce issues this grant from the org's My Domain
    host, so set Domain to your My Domain (e.g. `rooms` for
    rooms.my.salesforce.com) rather than leaving it on `login`."""
    consumer_key: str = Field(..., title="Consumer Key", description="The Connected App's Consumer Key (OAuth client_id)", json_schema_extra={"ui:type": "string"})
    consumer_secret: str = Field(..., title="Consumer Secret", description="The Connected App's Consumer Secret (OAuth client_secret)", json_schema_extra={"ui:type": "password"})


class SalesforceCredentials(BaseModel):
    username: str = Field(..., title="Username", description="", json_schema_extra={"ui:type": "string"})
    password: str = Field(..., title="Password", description="", json_schema_extra={"ui:type": "password"})
    security_token: str = Field(..., title="Security Token", description="", json_schema_extra={"ui:type": "string"})


class SalesforceConfig(BaseModel):
    sandbox: bool = Field(False, title="Sandbox", description="Authenticate against test.salesforce.com", json_schema_extra={"ui:type": "boolean"})
    domain: str = Field("login", title="Domain", description="Login domain: 'login' (production), 'test' (sandbox), a My Domain subdomain (e.g. 'acme'), or a full host (e.g. 'acme--dev.sandbox.my.salesforce.com'). Client Credentials requires a My Domain, not 'login'.", json_schema_extra={"ui:type": "string"})
    objects: Optional[str] = Field(None, title="Objects", description="Optional comma-separated objects to index (e.g. Account,Contact,MyObj__c). Leave blank to auto-discover.", json_schema_extra={"ui:type": "string"})


# monday.com
class MondayApiTokenCredentials(BaseModel):
    """Service API token, plus an optional OAuth app for per-user sign-in
    (mirrors ServiceNowCredentials). The API token drives catalog indexing and
    system-scope queries; the `oauth_*` fields — from an app created in
    monday.com's Developer Center — enable the "Sign in with monday.com"
    per-user flow and are consumed only by the OAuth authorize/token endpoints
    (construct_client strips `oauth_`-prefixed keys before they reach the
    client)."""
    api_token: str = Field(
        ...,
        title="API Token",
        description="A monday.com API token (avatar → Developers → My access tokens). Use a dedicated service user's token so shared queries don't depend on one person's account.",
        json_schema_extra={"ui:type": "password"},
    )
    oauth_client_id: Optional[str] = Field(
        None,
        title="OAuth Client ID",
        description="Client ID of an app created in monday.com's Developer Center — enables per-user sign-in",
        json_schema_extra={"ui:type": "string"},
    )
    oauth_client_secret: Optional[str] = Field(
        None,
        title="OAuth Client Secret",
        description="Client Secret of the monday.com app",
        json_schema_extra={"ui:type": "password"},
    )


class MondayConfig(BaseModel):
    workspaces: Optional[str] = Field(
        None,
        title="Workspaces",
        description="Optional comma-separated workspace names or ids to index. Leave blank for all workspaces the token can see. Use \"Main workspace\" to select boards in monday's legacy Main workspace.",
        json_schema_extra={"ui:type": "string"},
    )
    boards: Optional[str] = Field(
        None,
        title="Boards",
        description="Optional comma-separated board names or ids to index. Leave blank to index every visible board.",
        json_schema_extra={"ui:type": "textarea"},
    )


# ServiceNow
class ServiceNowCredentials(BaseModel):
    """Service-account basic auth, plus an optional OAuth client for per-user
    sign-in (mirrors BigQueryCredentials). The username/password drive catalog
    indexing and system-scope queries; the `oauth_*` fields — registered in the
    instance under System OAuth → Application Registry — enable the "Sign in
    with ServiceNow" per-user flow and are consumed only by the OAuth
    authorize/token endpoints (construct_client strips `oauth_`-prefixed keys
    before they reach the client)."""
    username: str = Field(..., title="Username", description="", json_schema_extra={"ui:type": "string"})
    password: str = Field(..., title="Password", description="", json_schema_extra={"ui:type": "password"})
    oauth_client_id: Optional[str] = Field(
        None,
        title="OAuth Client ID",
        description="Client ID of an OAuth app registered in ServiceNow (System OAuth → Application Registry) — enables per-user sign-in",
        json_schema_extra={"ui:type": "string"}
    )
    oauth_client_secret: Optional[str] = Field(
        None,
        title="OAuth Client Secret",
        description="Client Secret of the ServiceNow OAuth app",
        json_schema_extra={"ui:type": "password"}
    )


class ServiceNowConfig(BaseModel):
    instance_url: str = Field(
        ...,
        title="Instance URL",
        description="Your ServiceNow instance URL, e.g. https://acme.service-now.com",
        json_schema_extra={"ui:type": "string"}
    )
    tables: Optional[str] = Field(
        None,
        title="Tables",
        description="Optional comma-separated list of tables to expose. If empty, uses a curated set of common ITSM tables.",
        json_schema_extra={"ui:type": "textarea"}
    )
    discover_all: bool = Field(
        False,
        title="Discover All Tables",
        description="Discover all business tables including custom (u_/x_) tables instead of the curated set.",
        json_schema_extra={"ui:type": "boolean"}
    )
    display_values: bool = Field(
        True,
        title="Display Values",
        description="Return human-readable display values for reference and choice fields.",
        json_schema_extra={"ui:type": "boolean"}
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description="Verify the server TLS certificate. Disable only for internal CAs the backend host does not trust.",
        json_schema_extra={"ui:type": "boolean"}
    )
    infer_schema_from_data: bool = Field(
        False,
        title="Infer Schema From Data",
        description=(
            "Derive table schemas by sampling rows instead of reading sys_dictionary "
            "and sys_db_object. Enable when the user has read access to the business "
            "tables but not to ServiceNow's metadata tables. Requires the Tables field "
            "to be set and is incompatible with Discover All Tables. Trade-off: column "
            "types are inferred from sampled values, and reference fields are exposed "
            "as plain sys_id strings with no foreign keys."
        ),
        json_schema_extra={"ui:type": "boolean"}
    )
    enable_attachments: bool = Field(
        True,
        title="Enable Attachments",
        description=(
            "Expose record attachments (e.g. Knowledge Base article files) through the "
            "file tools (list/read/search). Downloads go through the Attachment API "
            "(/api/now/attachment) and respect the instance's ACLs for the "
            "authenticated identity."
        ),
        json_schema_extra={"ui:type": "boolean"}
    )
    attachment_tables: Optional[str] = Field(
        "kb_knowledge",
        title="Attachment Tables",
        description=(
            "Comma-separated list of tables whose attachments are exposed. Defaults to "
            "kb_knowledge (Knowledge Base articles). Add e.g. incident,change_request "
            "to expose those records' attachments too."
        ),
        json_schema_extra={"ui:type": "string"}
    )


# Priority ERP (Priority Software) — OData v4 REST API, cloud and on-premise.
#
# Auth notes (verified against prioritysoftware.github.io/restapi/authenticate/):
#   - PAT: Authorization: Basic base64("<PAT>:PAT") — the token is the USERNAME
#     and the password is the literal string "PAT". Priority v19.1+.
#   - Basic: a dedicated API user set in the Personnel File's "API User Name"
#     field, separate from the user's normal login. Cannot be used while
#     External ID access is enabled.
#   - OAuth2: on-premise ONLY ("relevant only for on-prem (non-SaaS)
#     installations"), needs the paid External ID module, and is Authorization
#     Code + PKCE only with HTTP Basic client auth. Endpoints are derived
#     per-tenant from the service root — see connection_oauth_service.
#
# The PAT/Basic schemas also carry optional oauth_client_id/secret (the
# ServiceNow/BigQuery pattern): the service credential drives catalog indexing
# while the OAuth client powers per-user sign-in on the same connection.
class PriorityErpPatCredentials(BaseModel):
    """Personal Access Token (recommended). Works on-prem and in Priority Cloud."""
    pat: str = Field(
        ...,
        title="Personal Access Token",
        description=(
            "A token from System Management → System Maintenance → Users → "
            "REST Interface Access Tokens. Sent as the Basic-auth username with "
            "the literal password 'PAT'."
        ),
        json_schema_extra={"ui:type": "password"}
    )
    oauth_client_id: Optional[str] = Field(
        None,
        title="OAuth Application ID",
        description=(
            "On-premise only. 'Application ID' of an app registered under System "
            "Management → System Maintenance → Users → Manage IDs Externally → "
            "External Applications. Enables per-user 'Sign in with Priority'. "
            "Requires the External ID module."
        ),
        json_schema_extra={"ui:type": "string"}
    )
    oauth_client_secret: Optional[str] = Field(
        None,
        title="OAuth Secret ID",
        description="On-premise only. 'Secret ID' of the Priority External Application.",
        json_schema_extra={"ui:type": "password"}
    )


class PriorityErpBasicCredentials(BaseModel):
    """Basic auth with a dedicated API user (not the normal Priority login)."""
    username: str = Field(
        ...,
        title="API Username",
        description="The value of the 'API User Name' field in the user's Personnel File.",
        json_schema_extra={"ui:type": "string"}
    )
    password: str = Field(
        ...,
        title="Password",
        description="Password for the API user.",
        json_schema_extra={"ui:type": "password"}
    )
    oauth_client_id: Optional[str] = Field(
        None,
        title="OAuth Application ID",
        description="On-premise only. Enables per-user sign-in (External ID module).",
        json_schema_extra={"ui:type": "string"}
    )
    oauth_client_secret: Optional[str] = Field(
        None,
        title="OAuth Secret ID",
        description="On-premise only. Secret of the Priority External Application.",
        json_schema_extra={"ui:type": "password"}
    )


class PriorityErpConfig(BaseModel):
    service_root: str = Field(
        ...,
        title="OData Service Root",
        description=(
            "Full Priority OData URL, e.g. "
            "https://priority.example.com/odata/Priority/tabula.ini/mycompany — "
            "the host, tabula.ini file and company all vary per installation."
        ),
        json_schema_extra={"ui:type": "string"}
    )
    forms: Optional[str] = Field(
        None,
        title="Forms",
        description=(
            "Optional comma-separated list of Priority forms to expose (e.g. "
            "ORDERS, CUSTOMERS, PART). If empty, a curated set of common ERP "
            "forms is used."
        ),
        json_schema_extra={"ui:type": "textarea"}
    )
    discover_all: bool = Field(
        False,
        title="Discover All Forms",
        description=(
            "Index every form in $metadata, including customer-specific ones, "
            "instead of the curated set. Note: custom fields only appear once "
            "REST metadata has been rebuilt for that form inside Priority."
        ),
        json_schema_extra={"ui:type": "boolean"}
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description="Verify the server TLS certificate. Disable only for self-signed certs on internal hosts.",
        json_schema_extra={"ui:type": "boolean"}
    )
    max_calls_per_minute: int = Field(
        100,
        title="Max Calls Per Minute",
        description=(
            "Priority Cloud allows 100 API calls/minute per user and 15 concurrent "
            "requests. On-premise has no documented ceiling — raise this, or set 0 "
            "to disable throttling."
        ),
        json_schema_extra={"ui:type": "number"}
    )


# SAP Business One — Service Layer (OData). Three ways to sign in:
#   - user/password: a Business One user and POST /Login (every version).
#   - technical user: a daemon service registered in the Extension Single
#     Sign-On Manager, for landscapes with an identity provider (10.0 FP 2208+).
#   - per-user sign-in (OAuthDelegatedCredentials): each member signs in at the
#     Business One authentication server; its endpoints are found through the
#     System Landscape Directory.
# The user/password and technical-user schemas also carry an optional web-app
# client (oauth_client_id / oauth_client_secret): the saved identity indexes the
# catalog while the web-app client powers per-user sign-in on the same
# connection.
_SAP_B1_OAUTH_CLIENT_ID = Field(
    None,
    title="Sign-in Client ID",
    description=(
        "Optional. Client ID of a Web App registered in the SAP Business One Extension "
        "Single Sign-On Manager (it starts with b1-ext-). Lets each member sign in with "
        "their own SAP Business One account. Needs the SLD URL on the connection."
    ),
    json_schema_extra={"ui:type": "string"},
)
_SAP_B1_OAUTH_CLIENT_SECRET = Field(
    None,
    title="Sign-in Client Secret",
    description="Optional. Client secret of that Web App. It is shown once when the app is registered.",
    json_schema_extra={"ui:type": "password"},
)


class SapBusinessOneUserPassCredentials(BaseModel):
    """A SAP Business One user. Queries run with this user's authorizations."""
    username: str = Field(
        ...,
        title="User Name",
        description="A SAP Business One user code, e.g. manager. Each signed-in user needs a licence.",
        json_schema_extra={"ui:type": "string"},
    )
    password: str = Field(
        ...,
        title="Password",
        description="",
        json_schema_extra={"ui:type": "password"},
    )
    oauth_client_id: Optional[str] = _SAP_B1_OAUTH_CLIENT_ID
    oauth_client_secret: Optional[str] = _SAP_B1_OAUTH_CLIENT_SECRET


class SapBusinessOneTechnicalUserCredentials(BaseModel):
    """A technical user: a Daemon Service registered in the Extension Single
    Sign-On Manager and bound to the company. No password is stored."""
    client_id: str = Field(
        ...,
        title="Client ID",
        description=(
            "Client ID of a Daemon Service registered in the SAP Business One Extension "
            "Single Sign-On Manager, with Client Secret as its credential type."
        ),
        json_schema_extra={"ui:type": "string"},
    )
    client_secret: str = Field(
        ...,
        title="Client Secret",
        description="",
        json_schema_extra={"ui:type": "password"},
    )
    oauth_client_id: Optional[str] = _SAP_B1_OAUTH_CLIENT_ID
    oauth_client_secret: Optional[str] = _SAP_B1_OAUTH_CLIENT_SECRET


class SapBusinessOneConfig(BaseModel):
    server_url: str = Field(
        ...,
        title="Service Layer URL",
        description="Address of the SAP Business One Service Layer, e.g. https://b1server:50000.",
        json_schema_extra={"ui:type": "string"},
    )
    company_db: str = Field(
        ...,
        title="Company Database",
        description="The company database (schema) name, e.g. SBODEMOUS. It is the name shown when choosing a company at sign-in.",
        json_schema_extra={"ui:type": "string"},
    )
    sld_url: Optional[str] = Field(
        None,
        title="SLD URL",
        description=(
            "Address of the System Landscape Directory, e.g. https://b1server:40000. Needed only "
            "for a technical user or for members signing in with their own SAP Business One account."
        ),
        json_schema_extra={"ui:type": "string"},
    )
    entities: Optional[str] = Field(
        None,
        title="Business Objects",
        description=(
            "Optional comma-separated list of entity sets to expose, e.g. Orders, Invoices, "
            "BusinessPartners, Orders/DocumentLines. If empty, the common sales, purchasing, "
            "inventory and finance objects are used, plus the company's own tables."
        ),
        json_schema_extra={"ui:type": "textarea"},
    )
    discover_all: bool = Field(
        False,
        title="Discover All Objects",
        description="Index every entity set the Service Layer exposes, including setup tables, instead of the common set.",
        json_schema_extra={"ui:type": "boolean"},
    )
    api_version: str = Field(
        "v2",
        title="API Version",
        description="v2 (OData 4) suits SAP Business One 10. Choose v1 (OData 3) for a 9.x server.",
        json_schema_extra={"ui:type": "select", "ui:options": ["v2", "v1"], "ui:advanced": True, "ui:order": 20},
    )
    page_size: int = Field(
        500, ge=1, le=5000,
        title="Page Size",
        description="Rows asked for per request. The server's own default is 20.",
        json_schema_extra={"ui:type": "number", "ui:advanced": True, "ui:order": 21},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description=(
            "Verify the server TLS certificate. Turning this off sends the sign-in to an unverified "
            "server; prefer adding your certificate authority to the deployment's trust store. "
            "Disable only for internal CAs the backend host does not trust."
        ),
        json_schema_extra={"ui:type": "boolean"},
    )


# Microsoft Configuration Manager (SCCM / MECM) — AdminService REST API
class MecmNtlmCredentials(BaseModel):
    """Windows credentials, sent with NTLM / Negotiate."""
    username: str = Field(
        ...,
        min_length=1,
        title="Domain username",
        description=(
            "DOMAIN\\username or user@domain. The account must be a Configuration Manager "
            "administrative user — the Read-only Analyst role is enough. Its security scopes "
            "decide which devices and collections it can see."
        ),
        json_schema_extra={"ui:type": "string"},
    )
    password: str = Field(..., min_length=1, title="Password", json_schema_extra={"ui:type": "password"})


class MecmKerberosCredentials(BaseModel):
    """Kerberos service account from a keytab or ticket cache mounted on the server."""
    kerberos: bool = Field(True, json_schema_extra={"ui:hidden": True})
    principal: str | None = Field(
        None,
        title="Service principal",
        description=(
            "Optional service-account principal (svc_bow@CONTOSO.COM). Administrators mount "
            "krb5.conf and the client keytab (KRB5_CLIENT_KTNAME) on the BOW server. "
            "Requests run as this account, not as the signed-in user."
        ),
        json_schema_extra={"ui:type": "string"},
    )

    @model_validator(mode="after")
    def require_kerberos(self):
        if not self.kerberos:
            raise ValueError("Kerberos must be enabled for this authentication variant.")
        return self


class MecmConfig(BaseModel):
    server_url: str = Field(
        ...,
        title="SMS Provider",
        description=(
            "Host name of the server with the SMS Provider role (usually the site server), e.g. "
            "cm01.contoso.com — or the full https://cm01.contoso.com/AdminService URL."
        ),
        json_schema_extra={"ui:type": "string"},
    )
    classes: str | None = Field(
        None,
        title="Classes",
        description=(
            "Optional comma-separated list of classes to expose, e.g. SMS_R_System, SMS_Collection, "
            "SMS_G_System_INSTALLED_SOFTWARE, v1.0/Device. If empty, a curated set of device, "
            "collection, inventory, application, deployment and update classes is used."
        ),
        json_schema_extra={"ui:type": "textarea"},
    )
    discover_all: bool = Field(
        False,
        title="Discover all classes",
        description="Index every class the site exposes (700+, including custom hardware inventory classes) instead of the curated set.",
        json_schema_extra={"ui:type": "boolean"},
    )
    include_v1: bool = Field(
        False,
        title="Include v1.0 entities",
        description="Also index the versioned v1.0 route (Device and related entities). Needs Configuration Manager 1906 or later.",
        json_schema_extra={"ui:type": "boolean"},
    )
    ca_certificate: str | None = Field(
        None,
        title="SMS Provider certificate (PEM)",
        description=(
            "By default the site uses a self-signed certificate for the administration service. "
            "Paste it here (or the issuing CA's certificate) to trust exactly that certificate "
            "instead of turning verification off."
        ),
        json_schema_extra={"ui:type": "textarea"},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description="Verify the server certificate. Turn off only for an isolated test lab.",
        json_schema_extra={"ui:type": "boolean"},
    )


# AppDynamics (Cisco / Splunk AppDynamics)
# The Analytics (ADQL) key is a credential, not configuration: it is stored
# encrypted with the rest of the credentials and, on a per-user connection,
# each user brings their own. It is optional on every sign-in method and only
# shown while Analytics is enabled in the configuration.
def _appdynamics_analytics_key_field():
    return Field(
        None,
        title="Analytics API Key",
        description="Key from Analytics → Configuration → API Keys with query permission for the event types to read. Sent only to the Events Service URL.",
        json_schema_extra={
            "ui:type": "password",
            "ui:showWhen": {"analytics_enabled": True},
            "ui:titleKey": "data.appdynamics.analyticsApiKeyTitle",
        },
    )


class AppDynamicsUserPassCredentials(BaseModel):
    username: str = Field(
        ...,
        title="Username",
        description="The account name above is appended automatically unless the username already contains \"@\".",
        json_schema_extra={"ui:type": "string"},
    )
    password: str = Field(..., title="Password", description="", json_schema_extra={"ui:type": "password"})
    analytics_api_key: Optional[str] = _appdynamics_analytics_key_field()


class AppDynamicsApiClientCredentials(BaseModel):
    client_name: str = Field(
        ...,
        title="API Client Name",
        description="Name of an API Client created under Settings → Administration → API Clients.",
        json_schema_extra={"ui:type": "string"},
    )
    client_secret: str = Field(
        ...,
        title="Client Secret",
        description="The API Client's secret. Short-lived OAuth tokens are fetched and refreshed automatically.",
        json_schema_extra={"ui:type": "password"},
    )
    analytics_api_key: Optional[str] = _appdynamics_analytics_key_field()


class AppDynamicsConfig(BaseModel):
    controller_url: str = Field(
        ...,
        title="Controller URL",
        description="Your AppDynamics controller URL, e.g. https://appd.acme.com:8090 (on-prem) or https://acme.saas.appdynamics.com.",
        json_schema_extra={"ui:type": "string"},
    )
    account_name: str = Field(
        "customer1",
        title="Account Name",
        description="The controller account. On-premises single-tenant controllers use \"customer1\".",
        json_schema_extra={"ui:type": "string"},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description="Verify the controller's TLS certificate. Disable only for self-signed or private-CA certs on trusted networks (e.g. on-prem controllers).",
        json_schema_extra={"ui:type": "boolean"},
    )
    # Analytics is a separate service with its own address, account name and
    # key. Off by default: a connection saved before these fields existed
    # validates and behaves exactly as it did.
    analytics_enabled: bool = Field(
        False,
        title="Enable Analytics (ADQL)",
        description="Optional. Query recorded Browser and Mobile events with ADQL through the Analytics Events Service. Controller metrics work without it.",
        json_schema_extra={
            "ui:type": "boolean", "ui:order": 10,
            "ui:titleKey": "data.appdynamics.analyticsEnabledTitle",
            "ui:descriptionKey": "data.appdynamics.analyticsEnabledDescription",
        },
    )
    events_service_url: Optional[str] = Field(
        None,
        title="Events Service URL",
        description="e.g. https://analytics.api.appdynamics.com (SaaS) or https://events.acme.com:9080 (on-prem).",
        json_schema_extra={
            "ui:type": "string", "ui:order": 11, "ui:showWhen": {"analytics_enabled": True},
            "ui:titleKey": "data.appdynamics.eventsServiceUrlTitle",
            "ui:descriptionKey": "data.appdynamics.eventsServiceUrlDescription",
        },
    )
    analytics_account_name: Optional[str] = Field(
        None,
        title="Global Account Name",
        description="The Analytics account identifier (License → Account → Global Account Name). It usually differs from the Account Name above and can be the EUM account name.",
        json_schema_extra={
            "ui:type": "string", "ui:order": 12, "ui:showWhen": {"analytics_enabled": True},
            "ui:titleKey": "data.appdynamics.analyticsAccountNameTitle",
            "ui:descriptionKey": "data.appdynamics.analyticsAccountNameDescription",
        },
    )
    eum_discovery: bool = Field(
        True,
        title="Discover Browser and Mobile apps",
        description="List Browser (EUM) and Mobile apps automatically through the Controller's UI routes. Turn off if your Controller does not allow it; apps stay queryable by numeric ID.",
        json_schema_extra={
            "ui:type": "boolean", "ui:advanced": True, "ui:order": 20,
            "ui:titleKey": "data.appdynamics.eumDiscoveryTitle",
            "ui:descriptionKey": "data.appdynamics.eumDiscoveryDescription",
        },
    )

    @model_validator(mode="after")
    def _analytics_settings_complete(self):
        if not self.analytics_enabled:
            return self
        from app.data_sources.clients.appdynamics_events import normalize_events_url

        if not (self.events_service_url or "").strip():
            raise ValueError("Events Service URL is required when Analytics is enabled.")
        try:
            normalize_events_url(self.events_service_url)
        except ValueError as e:
            raise ValueError(str(e))
        if not (self.analytics_account_name or "").strip():
            raise ValueError("Global Account Name is required when Analytics is enabled.")
        return self


# CrowdStrike Falcon
class CrowdStrikeApiClientCredentials(BaseModel):
    client_id: str = Field(
        ...,
        title="Client ID",
        description="From Support and resources → API clients and keys in the Falcon console. Grant read-only scopes: Hosts, Host groups, Alerts, Incidents, Vulnerabilities, Prevention policies, IOC Management.",
        json_schema_extra={"ui:type": "string"},
    )
    client_secret: str = Field(
        ...,
        title="Client Secret",
        description="Shown once when the API client is created. Short-lived OAuth tokens are fetched and refreshed automatically.",
        json_schema_extra={"ui:type": "password"},
    )
    member_cid: Optional[str] = Field(
        None,
        title="Member CID (optional)",
        description="Flight Control (MSSP) only: the child tenant's CID to read from. Leave empty for a single tenant.",
        json_schema_extra={"ui:type": "string"},
    )


class CrowdStrikeConfig(BaseModel):
    region: Literal["auto", "us-1", "us-2", "eu-1", "us-gov-1", "us-gov-2"] = Field(
        "auto",
        title="Cloud Region",
        description="The Falcon cloud your tenant lives in (the console URL tells you: falcon.us-2.crowdstrike.com → us-2). \"auto\" detects it from the API client.",
        json_schema_extra={"ui:type": "select", "ui:options": ["auto", "us-1", "us-2", "eu-1", "us-gov-1", "us-gov-2"]},
    )
    base_url: Optional[str] = Field(
        None,
        title="API Base URL (optional)",
        description="Overrides the region, e.g. for an API gateway or proxy in front of the Falcon API. Leave empty to use the region.",
        json_schema_extra={"ui:type": "string"},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description="Verify the API's TLS certificate. Disable only behind a TLS-intercepting proxy on a trusted network.",
        json_schema_extra={"ui:type": "boolean"},
    )


# Zabbix
class ZabbixTokenCredentials(BaseModel):
    api_token: str = Field(
        ...,
        title="API Token",
        description="A Zabbix API token (Users → API tokens). Recommended for Zabbix 5.4+, and the way to connect in SSO environments.",
        json_schema_extra={"ui:type": "password"},
    )


class ZabbixUserPassCredentials(BaseModel):
    username: str = Field(
        ...,
        title="Username",
        description="A Zabbix user with read access to the monitored hosts. Used for older installs without API tokens.",
        json_schema_extra={"ui:type": "string"},
    )
    password: str = Field(..., title="Password", description="", json_schema_extra={"ui:type": "password"})


class KubernetesAccessFileCredentials(BaseModel):
    access_file: str = Field(
        ...,
        title="Cluster access file",
        description=(
            "Paste the output of print_access_file.sh (step 2 of the setup guide). It embeds the API "
            "server URL, the cluster CA and the read-only service-account token. Personal kubeconfigs "
            "(exec plugins, client certificates) are not accepted."
        ),
        json_schema_extra={"ui:type": "textarea"},
    )


class KubernetesConfig(BaseModel):
    namespaces: str = Field(
        "",
        title="Namespaces",
        description="Optional allowlist, comma-separated (e.g. payments, inventory). Leave empty to expose every namespace the token can see.",
        json_schema_extra={"ui:type": "string"},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify TLS",
        description="Always on in practice — the cluster CA from the access file is used. Disable only for a dev cluster whose CA is missing from the file.",
        json_schema_extra={"ui:type": "boolean", "ui:hidden": True},
    )
    discover_crds: bool = Field(
        True,
        title="Discover custom resources",
        description="Expose populated CustomResourceDefinitions as crd::<group>/<Kind> tables.",
        json_schema_extra={"ui:type": "boolean", "ui:hidden": True},
    )
    max_crd_tables: int = Field(
        40, ge=0, le=500,
        title="Max CRD tables",
        description="Cap on discovered custom-resource tables; the rest stay queryable by name.",
        json_schema_extra={"ui:type": "number", "ui:hidden": True},
    )
    log_tail_default: int = Field(
        500, ge=1, le=100000,
        title="Default log lines",
        description="tail_lines when a logs query omits it.",
        json_schema_extra={"ui:type": "number", "ui:hidden": True},
    )
    log_tail_max: int = Field(
        5000, ge=1, le=100000,
        title="Max log lines",
        description="Hard cap on log lines per pod per query.",
        json_schema_extra={"ui:type": "number", "ui:hidden": True},
    )
    max_log_pods: int = Field(
        10, ge=1, le=100,
        title="Max pods per logs query",
        description="Fan-out cap when logs are queried by label selector.",
        json_schema_extra={"ui:type": "number", "ui:hidden": True},
    )
    request_timeout: int = Field(
        60, ge=1, le=600,
        title="Request timeout (s)",
        description="Seconds per API call.",
        json_schema_extra={"ui:type": "number", "ui:hidden": True},
    )


class ZabbixConfig(BaseModel):
    url: str = Field(
        ...,
        title="Zabbix URL",
        description="Your Zabbix frontend URL, e.g. https://zabbix.acme.com (the /api_jsonrpc.php endpoint is appended automatically).",
        json_schema_extra={"ui:type": "string"},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description="Verify the server's TLS certificate. Disable only for self-signed certificates.",
        json_schema_extra={"ui:type": "boolean"},
    )
    history_window_days: int = Field(
        7,
        ge=1,
        le=365,
        title="History Window (days)",
        description="Default lookback window applied when querying metric history/trends without an explicit time range.",
        json_schema_extra={"ui:type": "number"},
    )


# SolarWinds Platform (Orion)
class SolarWindsUserPassCredentials(BaseModel):
    username: str = Field(
        ...,
        title="Username",
        description="A SolarWinds account. Read rights are enough, and the connection sees only what the account sees. Write a Windows account as DOMAIN\\user.",
        json_schema_extra={"ui:type": "string"},
    )
    password: str = Field(..., title="Password", description="", json_schema_extra={"ui:type": "password"})


class SolarWindsConfig(BaseModel):
    host: str = Field(
        ...,
        title="Server",
        description="The main SolarWinds Platform server, e.g. orion.acme.com.",
        json_schema_extra={"ui:type": "string"},
    )
    port: int = Field(
        17774,
        ge=1,
        le=65535,
        title="API Port",
        description="17778 on 2022.4 and earlier.",
        json_schema_extra={"ui:type": "number"},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description="Verify the server's TLS certificate. SolarWinds installs a self-signed one: add it to the trust store, or turn this off on a trusted network.",
        json_schema_extra={"ui:type": "boolean"},
    )
    max_entities: int = Field(
        500,
        ge=0,
        le=3000,
        title="Max Entities",
        description="How many entities to list as tables. Alerts, nodes, events and the other main ones are always listed, then those that hold data. The rest can still be queried by name.",
        json_schema_extra={"ui:type": "number"},
    )


# XPLG (XpoLog)
class XplgNoAuthCredentials(BaseModel):
    # An XPLG server with its security turned off (the default) has no login.
    class Config:
        extra = "allow"


class XplgUserPassCredentials(BaseModel):
    username: str = Field(
        ...,
        title="Username",
        description="An XPLG user who can view the folders to be queried.",
        json_schema_extra={"ui:type": "string"},
    )
    password: str = Field(..., title="Password", description="", json_schema_extra={"ui:type": "password"})


class XplgConfig(BaseModel):
    url: str = Field(
        ...,
        title="XPLG URL",
        description="The address of the XPLG web console, e.g. https://xplg.acme.com:30443.",
        json_schema_extra={"ui:type": "string"},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description="Verify the server's TLS certificate. Disable only for self-signed certificates.",
        json_schema_extra={"ui:type": "boolean"},
    )
    server_timezone: str = Field(
        "UTC",
        title="Server Time Zone",
        description="Time zone of the XPLG server, e.g. UTC or Europe/Berlin. Test Connection warns when it looks wrong.",
        json_schema_extra={"ui:type": "string"},
    )
    max_sampled_logs: int = Field(
        50,
        ge=0,
        le=1000,
        title="Max Sampled Logs",
        description="How many of the busiest logs to read a few events from, to find their fields and values. All logs are listed either way.",
        json_schema_extra={"ui:type": "number"},
    )


# VMware Aria Operations (vRealize Operations / VCF Operations)
class AriaOperationsUserPassCredentials(BaseModel):
    username: str = Field(
        ...,
        title="Username",
        description="A local or LDAP/AD user with at least the ReadOnly role. Basic auth is disabled on 8.18; a session token is acquired automatically.",
        json_schema_extra={"ui:type": "string"},
    )
    password: str = Field(..., title="Password", description="", json_schema_extra={"ui:type": "password"})


class AriaOperationsConfig(BaseModel):
    url: str = Field(
        ...,
        title="Aria Operations URL",
        description="The appliance URL, e.g. https://aria-ops.acme.local (the /suite-api/api path is appended automatically).",
        json_schema_extra={"ui:type": "string"},
    )
    auth_source: str = Field(
        "LOCAL",
        title="Auth Source",
        description="LOCAL for local users, or the name of the LDAP/AD/vIDM source as configured under Administration → Authentication Sources.",
        json_schema_extra={"ui:type": "string"},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description="Verify the appliance's TLS certificate. Disable only for self-signed certificates on trusted networks; prefer a CA bundle.",
        json_schema_extra={"ui:type": "boolean"},
    )
    ca_bundle: Optional[str] = Field(
        None,
        title="CA Bundle Path (optional)",
        description="Path on the server to a PEM bundle for a private CA, so TLS verification can stay on.",
        json_schema_extra={"ui:type": "string"},
    )
    history_window_days: int = Field(
        7,
        ge=1,
        le=180,
        title="History Window (days)",
        description="Default lookback window for alerts/symptoms when a query gives no explicit time range.",
        json_schema_extra={"ui:type": "number"},
    )
    max_metric_tables: int = Field(
        40,
        ge=0,
        le=500,
        title="Max Discovered Metric Tables",
        description="How many per-object-type wide metric tables (metrics::<Adapter>/<Kind>) to discover, largest kinds first. 0 disables discovery.",
        json_schema_extra={"ui:type": "number"},
    )



# VMware vCenter Server / ESXi — vSphere Web Services API (SOAP vim25) + Automation REST (tags)
class VCenterUserPassCredentials(BaseModel):
    username: str = Field(
        ...,
        title="Username",
        description="A vCenter SSO or Active Directory user, e.g. svc-bow@vsphere.local. Grant it the built-in Read-only role on the vCenter root with 'Propagate to children'.",
        json_schema_extra={"ui:type": "string"},
    )
    password: str = Field(..., title="Password", description="", json_schema_extra={"ui:type": "password"})


class VCenterConfig(BaseModel):
    host: str = Field(
        ...,
        title="vCenter Server",
        description="Host name or URL of the vCenter Server (or a standalone ESXi host), e.g. vcenter.acme.local. HTTPS only.",
        json_schema_extra={"ui:type": "string"},
    )
    port: int = Field(443, ge=1, le=65535, title="Port", description="HTTPS port (443 unless your vCenter uses another).",
                      json_schema_extra={"ui:type": "number"})
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description="Verify the vCenter certificate. vCenter usually presents a certificate from its own VMCA: paste the VMCA root below rather than turning this off.",
        json_schema_extra={"ui:type": "boolean"},
    )
    ca_certificate: Optional[str] = Field(
        None,
        title="CA certificate (optional)",
        description="PEM certificate of the CA that signed the vCenter certificate (the VMCA root, from https://<vcenter>/certs/download.zip).",
        json_schema_extra={"ui:type": "textarea"},
    )
    include_tags: bool = Field(
        True,
        title="Include vSphere tags",
        description="Read tags and categories through the vSphere Automation REST API (vCenter 7.0 U2 or later).",
        json_schema_extra={"ui:type": "boolean"},
    )
    default_lookback_hours: int = Field(
        24, ge=1, le=720, title="Default lookback (hours)",
        description="Window for events and tasks when a question gives no explicit time range.",
        json_schema_extra={"ui:type": "number"},
    )
    timeout: int = Field(60, ge=5, le=300, title="Request timeout (seconds)", json_schema_extra={"ui:type": "number"})


# DX NetOps Spectrum (Broadcom / CA Spectrum) — OneClick Web Services API
class SpectrumUserPassCredentials(BaseModel):
    username: str = Field(
        ...,
        title="Username",
        description="A user from Spectrum's LOCAL user database (SSO-only accounts cannot call the REST API). Read access (GET + POST searches) is enough.",
        json_schema_extra={"ui:type": "string"},
    )
    password: str = Field(..., title="Password", description="", json_schema_extra={"ui:type": "password"})


class SpectrumTokenCredentials(BaseModel):
    token: str = Field(
        ...,
        title="Bearer Token",
        description="A token generated by an administrator in OneClick → Administration → Token Configuration (Spectrum 24.3.10 or later). Sent as Authorization: Bearer.",
        json_schema_extra={"ui:type": "password"},
    )


class SpectrumConfig(BaseModel):
    url: str = Field(
        ...,
        title="OneClick URL",
        description="The OneClick web server, e.g. https://oneclick.acme.local:8443 (the /spectrum/restful path is appended automatically).",
        json_schema_extra={"ui:type": "string"},
    )
    landscapes: str = Field(
        "",
        title="Landscapes (optional)",
        description="Comma-separated landscape handles or names to restrict queries to, e.g. 0x100000, ss-dc2. Empty = every landscape this OneClick serves.",
        json_schema_extra={"ui:type": "string"},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description="Verify the OneClick TLS certificate. Disable only for self-signed certificates on trusted networks; prefer a CA bundle.",
        json_schema_extra={"ui:type": "boolean"},
    )
    ca_bundle: Optional[str] = Field(
        None,
        title="CA Bundle Path (optional)",
        description="Path on the server to a PEM bundle for a private CA, so TLS verification can stay on.",
        json_schema_extra={"ui:type": "string"},
    )
    request_timeout_s: int = Field(
        600,
        title="Request Timeout (seconds)",
        description="Broadcom recommends at least 600 seconds: OneClick can take minutes to build large inventory responses.",
        json_schema_extra={"ui:type": "number"},
    )
    throttlesize: int = Field(
        500,
        title="Page Size (throttlesize)",
        description="Models/alarms/events fetched per page. Broadcom suggests 250–500 so each batch completes within the timeout.",
        json_schema_extra={"ui:type": "number"},
    )


# Service Demo
class ServiceDemoCredentials(BaseModel):
    access_key: str = Field(..., title="Access Key", description="", json_schema_extra={"ui:type": "string"})
    secret_key: str = Field(..., title="Secret Key", description="", json_schema_extra={"ui:type": "password"})


class ServiceDemoConfig(BaseModel):
    region: str = Field(..., title="Region", description="", json_schema_extra={"ui:type": "string"})


# Update the specific config classes to use the new base
class MySQLConfig(SQLConfig):
    port: int = Field(3306, ge=1, le=65535, title="Port", description="", json_schema_extra={"ui:type": "number"})


class MariadbConfig(SQLConfig):
    port: int = Field(3306, ge=1, le=65535, title="Port", description="", json_schema_extra={"ui:type": "number"})


class MssqlKerberosCredentials(BaseModel):
    """Windows Integrated authentication via Kerberos (service keytab).

    The app authenticates with its own Kerberos identity: either the process
    default credential cache (populated by kinit / KRB5_CLIENT_KTNAME) or a
    dedicated principal resolved from the client keytab.
    """
    use_kerberos: bool = Field(
        True,
        title="Use Kerberos (Windows Integrated)",
        description="Authenticate with the app's Kerberos identity instead of a SQL login. Requires krb5 to be configured on the server (keytab + krb5.conf).",
        json_schema_extra={"ui:type": "boolean"},
    )
    kerberos_principal: Optional[str] = Field(
        None,
        title="Service Principal (optional)",
        description="Client principal to authenticate as, e.g. svc-bow@CORP.EXAMPLE.COM. Requires a matching keytab entry. Leave blank to use the default credential cache.",
        json_schema_extra={"ui:type": "string"},
    )

    @model_validator(mode="after")
    def validate_kerberos_enabled(cls, model: "MssqlKerberosCredentials") -> "MssqlKerberosCredentials":
        if not model.use_kerberos:
            raise ValueError("Kerberos must remain enabled for this authentication method.")
        return model


class MssqlKerberosDelegatedCredentials(BaseModel):
    """Per-user Kerberos SSO via constrained delegation (S4U2Self + S4U2Proxy).

    The app's service account obtains a delegated ticket for the end user's AD
    principal and queries SQL Server as that user. Requires the service account
    to be trusted for constrained delegation with protocol transition in AD.
    """
    use_kerberos: bool = Field(
        True,
        title="Use Kerberos SSO",
        description="Queries run under your own Active Directory identity via Kerberos Constrained Delegation.",
        json_schema_extra={"ui:type": "boolean"},
    )

    @model_validator(mode="after")
    def validate_kerberos_enabled(cls, model: "MssqlKerberosDelegatedCredentials") -> "MssqlKerberosDelegatedCredentials":
        if not model.use_kerberos:
            raise ValueError("Kerberos must remain enabled for this authentication method.")
        return model


class MssqlConfig(SQLConfig):
    port: int = Field(1433, ge=1, le=65535, title="Port", description="", json_schema_extra={"ui:type": "number"})
    schema: Optional[str] = Field(
        None,
        title="Schema",
        description="Optional schema or comma-separated list of schemas",
        json_schema_extra={"ui:type": "string", "ui:order": 1}
    )
    odbc_driver: int = Field(
        18,
        title="ODBC Driver Version",
        description="ODBC driver version (17 or 18). Use 17 for SQL Server 2008 compatibility",
        json_schema_extra={"ui:type": "select", "ui:options": [17, 18], "ui:order": 1}
    )
    encrypt: bool = Field(
        True,
        title="Encrypt Connection",
        description="Encrypt the connection. Disable for SQL Server 2008 without TLS support",
        json_schema_extra={"ui:type": "boolean", "ui:order": 1}
    )
    trust_server_certificate: bool = Field(
        False,
        title="Trust Server Certificate",
        description="Accept the server's certificate without checking it, for a self-signed one. The connection is still encrypted, but someone on the network could pose as the server. Safer: add your certificate authority to the trust store of the machine BOW runs on, and leave this off.",
        json_schema_extra={"ui:type": "boolean", "ui:order": 1, "ui:showWhen": {"encrypt": True}}
    )
    additional_params: Optional[dict] = Field(
        default_factory=dict,
        title="Additional Connection Parameters",
        description="Extra ODBC keywords sent as-is, e.g. ApplicationIntent=ReadOnly. Security keys (Encrypt, credentials, driver) cannot be overridden.",
        json_schema_extra={"ui:type": "keyvalue", "ui:order": 1}
    )
    # Reader-safety settings, applied to every session BOW opens (see
    # MSSQLClient.session_setup_sql). They make BOW give way to the
    # database's own writers instead of deadlocking with or blocking them.
    deadlock_priority_low: bool = Field(
        True,
        title="Yield in Deadlocks",
        description="Run BOW queries with DEADLOCK_PRIORITY LOW, so in a deadlock SQL Server stops the BOW query instead of your application's transaction.",
        json_schema_extra={"ui:type": "boolean", "ui:order": 1}
    )
    lock_timeout_seconds: int = Field(
        15,
        ge=0,
        le=3600,
        title="Lock Timeout (seconds)",
        description="How long a BOW query waits for a lock held by another session before it fails. Keep it shorter than the query timeout. 0 means wait with no limit.",
        json_schema_extra={"ui:type": "number", "ui:order": 1}
    )
    isolation_level: Literal["default", "snapshot", "read_uncommitted"] = Field(
        "default",
        title="Isolation Level",
        description="default: READ COMMITTED, the server default (lock-free if the database has READ_COMMITTED_SNAPSHOT on). snapshot: reads take no locks; the database needs ALLOW_SNAPSHOT_ISOLATION ON, and long reads (such as large extractions) grow the tempdb version store while they run. read_uncommitted: reads take no locks but can return uncommitted (dirty) data.",
        json_schema_extra={"ui:type": "select", "ui:options": ["default", "snapshot", "read_uncommitted"], "ui:order": 1}
    )
    # Opt-in on top of routine indexing (app.ai.code_execution.procedure_calls).
    run_procedures: bool = Field(
        False,
        title="Allow the agent to run indexed procedures",
        description="The agent may EXEC the indexed stored procedures that an agent has enabled, and gets every result set back. A procedure runs with its owner's rights and BOW cannot see what it does; each call runs in a transaction that is always rolled back, which does not undo effects outside the database. Use a login with EXECUTE on the reviewed procedures only.",
        json_schema_extra={"ui:type": "boolean", "ui:showWhen": {"index_routines": True}},
    )


class SybaseConfig(SQLConfig):
    port: int = Field(2638, ge=1, le=65535, title="Port", description="", json_schema_extra={"ui:type": "number"})


# Presto
class PrestoCredentials(BaseModel):
    user: str = Field(..., title="User", description="", json_schema_extra={"ui:type": "string"})
    password: str = Field(..., title="Password", description="", json_schema_extra={"ui:type": "password"})


class PrestoConfig(BaseModel):
    host: str = Field(..., title="Host", description="", json_schema_extra={"ui:type": "string"})
    port: int = Field(8080, ge=1, le=65535, title="Port", description="", json_schema_extra={"ui:type": "number"})
    catalog: str = Field(..., title="Catalog", description="", json_schema_extra={"ui:type": "string"})
    schema: str = Field(..., title="Schema", description="", json_schema_extra={"ui:type": "string"})
    protocol: str = Field("http", title="Protocol", description="", json_schema_extra={"ui:type": "string"})


# Trino / Starburst (Galaxy and Enterprise)
class TrinoCredentials(BaseModel):
    user: str = Field(..., title="User", description="Starburst Galaxy: the service account's name (user@account.galaxy.starburst.io) or a user's email; Enterprise: the LDAP / password-file user", json_schema_extra={"ui:type": "string"})
    password: str = Field("", title="Password", description="Required over HTTPS; leave blank only for an unauthenticated coordinator over HTTP", json_schema_extra={"ui:type": "password"})


class TrinoTokenCredentials(BaseModel):
    access_token: str = Field(..., title="Access token", description="A JWT or personal access token issued by the cluster (Starburst Galaxy: a user or service-account token; Enterprise: a JWT the coordinator's OAuth2 / JWT authenticator accepts)", json_schema_extra={"ui:type": "password"})
    user: str = Field("", title="User", description="Optional session user the token acts as; leave blank to use the token's identity", json_schema_extra={"ui:type": "string"})


class TrinoKerberosPasswordCredentials(BaseModel):
    """Kerberos sign-in with a typed principal and password.

    The ticket is acquired from the password on the BOW server and presented
    to the coordinator over SPNEGO. Works for a shared service account and for
    each person's own login; needs only a krb5.conf on the BOW server.
    """
    kerberos_principal: str = Field(
        ...,
        title="Kerberos principal",
        description="The account to sign in as, with its realm, for example alice@CORP.EXAMPLE.COM",
        json_schema_extra={"ui:type": "string"},
    )
    kerberos_password: str = Field(
        ...,
        title="Password",
        description="The account's domain password. If it is changed or expires, enter the new one here",
        json_schema_extra={"ui:type": "password"},
    )

    @field_validator("kerberos_principal")
    @classmethod
    def _full_principal(cls, value: str) -> str:
        value = (value or "").strip()
        name, _, realm = value.rpartition("@")
        if not name or not realm or any(c.isspace() for c in value):
            raise ValueError("Enter the full principal with its realm, for example alice@CORP.EXAMPLE.COM")
        return value

    @field_validator("kerberos_password")
    @classmethod
    def _password_present(cls, value: str) -> str:
        if not value:
            raise ValueError("A password is required")
        return value


class TrinoKerberosCredentials(BaseModel):
    """BOW's own Kerberos identity (keytab or default credential cache), as
    for SQL Server. Needs krb5.conf and a keytab on the BOW server."""
    use_kerberos: bool = Field(
        True,
        title="Use Kerberos",
        description="Sign in with the BOW server's Kerberos identity. Needs krb5 on the BOW server (keytab + krb5.conf).",
        json_schema_extra={"ui:type": "boolean"},
    )
    kerberos_principal: Optional[str] = Field(
        None,
        title="Service principal (optional)",
        description="Client principal to sign in as, e.g. svc-bow@CORP.EXAMPLE.COM. Needs a matching keytab entry. Leave blank for the default credential cache.",
        json_schema_extra={"ui:type": "string"},
    )

    @model_validator(mode="after")
    def _kerberos_stays_on(self) -> "TrinoKerberosCredentials":
        if not self.use_kerberos:
            raise ValueError("Kerberos must remain enabled for this authentication method.")
        return self


class TrinoKerberosDelegatedCredentials(BaseModel):
    """Per-user Kerberos SSO via constrained delegation (S4U2Self + S4U2Proxy),
    the same flow as SQL Server's. No secret is stored for the user."""
    use_kerberos: bool = Field(
        True,
        title="Use Kerberos SSO",
        description="Queries run under your own Active Directory identity via Kerberos Constrained Delegation.",
        json_schema_extra={"ui:type": "boolean"},
    )

    @model_validator(mode="after")
    def _kerberos_stays_on(self) -> "TrinoKerberosDelegatedCredentials":
        if not self.use_kerberos:
            raise ValueError("Kerberos must remain enabled for this authentication method.")
        return self


class TrinoConfig(BaseModel):
    host: str = Field(..., title="Host", description="Coordinator hostname, without http:// (Starburst Galaxy: <account>-<cluster>.trino.galaxy.starburst.io)", json_schema_extra={"ui:type": "string"})
    port: int = Field(8080, ge=1, le=65535, title="Port", description="8080 for plain HTTP, 8443 for a TLS-enabled Starburst Enterprise coordinator, 443 for Starburst Galaxy", json_schema_extra={"ui:type": "number"})
    protocol: str = Field("http", title="Protocol", description="https for any authenticated or TLS-enabled coordinator (required for Starburst)", json_schema_extra={"ui:type": "select", "ui:options": ["http", "https"]})
    catalog: str = Field(..., title="Catalog", description="The catalog queries run in by default; its tables are listed as schema.table", json_schema_extra={"ui:type": "string"})
    schema: Optional[str] = Field(
        None,
        title="Schema",
        description="Optional schema or comma-separated list of schemas to index; blank indexes every schema in the catalog",
        json_schema_extra={"ui:type": "string"},
    )
    additional_catalogs: Optional[str] = Field(
        None,
        title="Additional catalogs",
        description="Optional comma-separated list of other catalogs to index; their tables are listed as catalog.schema.table and can be joined with the primary catalog",
        json_schema_extra={"ui:type": "string"},
    )
    role: Optional[str] = Field(
        None,
        title="Role",
        description="Optional Starburst role to assume for the session (built-in access control); blank uses the login's default role",
        json_schema_extra={"ui:type": "string"},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description="Verify the coordinator's TLS certificate. Disable only for a self-signed certificate in a lab; for an internal CA paste its certificate below instead",
        json_schema_extra={"ui:type": "boolean"},
    )
    ca_certificate: Optional[str] = Field(
        None,
        title="CA certificate (PEM)",
        description="Optional PEM certificate chain of the internal CA that signed the coordinator's certificate (Starburst Enterprise on-prem)",
        json_schema_extra={"ui:type": "textarea"},
    )
    timezone: Optional[str] = Field(
        None,
        title="Timezone",
        description="Optional IANA timezone for the session (for example Europe/Berlin); relative dates such as current_date are computed in it. Blank uses the cluster default",
        json_schema_extra={"ui:type": "string"},
    )
    kerberos_service_name: Optional[str] = Field(
        None,
        title="Kerberos service name",
        description="Only for Kerberos authentication: the service part of the coordinator's principal. Blank uses HTTP (the coordinator's http-server.authentication.krb5.service-name)",
        json_schema_extra={"ui:type": "string"},
    )
    kerberos_hostname_override: Optional[str] = Field(
        None,
        title="Kerberos hostname override",
        description="Only for Kerberos authentication: the host name in the coordinator's principal, when Host is an alias or a load balancer and the principal is registered for another name. Blank uses Host",
        json_schema_extra={"ui:type": "string"},
    )

    @field_validator("kerberos_service_name", "kerberos_hostname_override")
    @classmethod
    def _principal_part(cls, value: Optional[str]) -> Optional[str]:
        value = (value or "").strip()
        if not value:
            return None
        if any(c.isspace() or c in "@/" for c in value):
            raise ValueError("Enter a single name, without spaces, @ or /")
        return value


class StarburstConfig(TrinoConfig):
    port: int = Field(443, ge=1, le=65535, title="Port", description="443 for Starburst Galaxy, 8443 for a TLS-enabled Starburst Enterprise coordinator", json_schema_extra={"ui:type": "number"})
    protocol: str = Field("https", title="Protocol", description="Starburst requires TLS for every authentication method; keep https", json_schema_extra={"ui:type": "select", "ui:options": ["https", "http"]})


# Google Analytics
class GoogleAnalyticsCredentials(BaseModel):
    service_account_file: str = Field(..., title="Service Account JSON", description="", json_schema_extra={"ui:type": "textarea"})
    property_id: str = Field(..., title="Property ID", description="", json_schema_extra={"ui:type": "string"})


class GoogleAnalyticsConfig(BaseModel):
    pass


# GCP
class GCPCredentials(BaseModel):
    credentials_json: str = Field(..., title="Credentials JSON", description="", json_schema_extra={"ui:type": "textarea"})
    project_id: str = Field(..., title="Project ID", description="", json_schema_extra={"ui:type": "string"})


class GCPConfig(BaseModel):
    pass


# AWS Cost
class AWSCredentials(BaseModel):
    access_key: str = Field(..., title="Access Key", description="", json_schema_extra={"ui:type": "string"})
    secret_key: str = Field(..., title="Secret Key", description="", json_schema_extra={"ui:type": "password"})


class AWSCostCredentials(AWSCredentials):
    pass


class AWSCostConfig(BaseModel):
    region_name: str = Field(..., title="Region", description="", json_schema_extra={"ui:type": "string"})


# AWS Athena
class AWSAthenaCredentials(BaseModel):
    access_key: str = Field(..., title="Access Key", description="", json_schema_extra={"ui:type": "string"})
    secret_key: str = Field(..., title="Secret Key", description="", json_schema_extra={"ui:type": "password"})
    role_arn: str = Field(..., title="Role ARN", description="", json_schema_extra={"ui:type": "string"})


class AWSAthenaDefaultCredentials(BaseModel):
    """No credentials required — boto3 resolves via its default chain (env vars, instance profile, IRSA, etc.)."""
    class Config:
        extra = 'allow'


ATHENA_DATABASE_NAME_MARKERS = "*?[!"


def parse_athena_database_spec(spec) -> tuple[list[str], list[str], bool]:
    """Split an Athena `database` value into (includes, !-excludes, multi).

    Multi-database mode is decided by the syntax (a list, a glob or a `!`),
    never by how many databases match, so table names do not flip when a glob
    happens to match one database.
    """
    text = str(spec or "")
    entries = [e for e in (e.strip() for e in text.split(",")) if e]
    includes = [e for e in entries if not e.startswith("!")]
    excludes = [e[1:].strip() for e in entries if e.startswith("!") and e[1:].strip()]
    multi = len(entries) > 1 or any(c in text for c in ATHENA_DATABASE_NAME_MARKERS)
    return includes, excludes, multi


def athena_unify_tables_enabled(value) -> bool:
    """Read `unify_tables` (or another boolean setting) the way `AWSAthenaConfig` validates it.

    The stored config is the raw request body, so this must accept exactly the
    spellings pydantic's `bool` accepts (1, "yes", "on", ...), or a connection
    validated as unified would run per-database. Anything pydantic rejects
    (None, "maybe") is off.
    """
    from pydantic import TypeAdapter, ValidationError
    if value is None:
        return False
    try:
        return TypeAdapter(bool).validate_python(value)
    except ValidationError:
        return False


def validate_table_exclude_pattern(value):
    from app.utils.safe_regex import compile_bounded, pattern_cost_problem
    if value is not None and value.strip():
        problem = pattern_cost_problem(value.strip())
        if problem:
            raise ValueError(f"table_exclude_pattern is too costly: {problem}")
        if compile_bounded(value.strip()) is None:
            raise ValueError("table_exclude_pattern is not a valid regular expression")
    return value


class AWSAthenaConfig(BaseModel):
    region: str = Field(..., title="Region", description="", json_schema_extra={"ui:type": "string"})
    database: str = Field(
        ...,
        title="Database",
        description="One Glue database name, or a comma-separated list of names, globs and !-exclusions to index several, e.g. '*_db, !billing_db, analytics_history'. With several, tables are named database.table.",
        json_schema_extra={"ui:type": "string", "ui:descriptionKey": "data.athena.databaseDescription"},
    )
    workgroup: str = Field("primary", title="Workgroup", description="", json_schema_extra={"ui:type": "string"})
    s3_output_location: Optional[str] = Field(None, title="S3 Output Location", description="Leave blank if your workgroup has a default output location", json_schema_extra={"ui:type": "string"})
    data_source: str = Field("AwsDataCatalog", title="Data Source", description="", json_schema_extra={"ui:type": "string"})
    table_exclude_pattern: Optional[str] = Field(
        None,
        title="Table Exclude Pattern",
        description="Optional regular expression; tables whose name matches are not indexed, e.g. '^day_\\d{2}'. Changing it removes newly excluded tables and the agent's selection of them on the next index.",
        json_schema_extra={"ui:type": "string", "ui:titleKey": "data.athena.tableExcludeTitle",
                           "ui:descriptionKey": "data.athena.tableExcludeDescription"},
    )
    unify_tables: bool = Field(
        False,
        title="Unify tables across databases",
        description="Join same-named tables across the matching databases into one table with a tenant_db column. Can't be changed after the connection is created.",
        json_schema_extra={"ui:type": "boolean", "ui:titleKey": "data.athena.unifyTablesTitle",
                           "ui:descriptionKey": "data.athena.unifyTablesDescription"},
    )
    include_information_schema: bool = Field(
        False,
        title="Index information schema",
        description="Also index information_schema (schemata, tables, columns) so the agent can answer questions about the catalog itself. It lists every database the AWS role can see, not only the ones above. Not available with unified tables.",
        json_schema_extra={"ui:type": "boolean", "ui:titleKey": "data.athena.includeInformationSchemaTitle",
                           "ui:descriptionKey": "data.athena.includeInformationSchemaDescription"},
    )

    @field_validator("table_exclude_pattern")
    @classmethod
    def _check_table_exclude_pattern(cls, value):
        return validate_table_exclude_pattern(value)

    @model_validator(mode="after")
    def _check_database_spec(self):
        entries = [e.strip() for e in self.database.split(",")]
        if any(not e or e == "!" for e in entries):
            raise ValueError("database must not contain empty entries")
        includes, _, multi = parse_athena_database_spec(self.database)
        if not includes:
            raise ValueError("database needs at least one database name or pattern, not only !-exclusions")
        if multi and self.data_source != "AwsDataCatalog":
            raise ValueError("data_source must be AwsDataCatalog when database lists several databases or patterns")
        if self.include_information_schema and self.unify_tables:
            # information_schema names every tenant database; a unified
            # connection only ever shows tenants through tenant_db.
            raise ValueError("include_information_schema is not available when unify_tables is on")
        return self


# AWS CloudWatch — log groups (Logs Insights) + metrics.
# Credentials mirror the S3/Athena idiom so boto3 session construction is shared:
# static keys, keys + STS assume-role, or the default credential chain.
class AWSCloudWatchKeyCredentials(BaseModel):
    access_key: str = Field(..., title="Access Key", description="AWS access key id.", json_schema_extra={"ui:type": "string"})
    secret_key: str = Field(..., title="Secret Key", description="AWS secret access key.", json_schema_extra={"ui:type": "password"})
    session_token: Optional[str] = Field(None, title="Session Token", description="Optional session token for temporary credentials.", json_schema_extra={"ui:type": "password"})


class AWSCloudWatchRoleCredentials(BaseModel):
    role_arn: str = Field(..., title="Role ARN", description="ARN of the IAM role to assume (STS) for CloudWatch access.", json_schema_extra={"ui:type": "string"})
    access_key: Optional[str] = Field(None, title="Access Key", description="Optional — access key id used to assume the role. Leave blank to use the instance profile / IRSA.", json_schema_extra={"ui:type": "string"})
    secret_key: Optional[str] = Field(None, title="Secret Key", description="Optional — secret access key used to assume the role. Leave blank to use the instance profile / IRSA.", json_schema_extra={"ui:type": "password"})


class AWSCloudWatchDefaultCredentials(BaseModel):
    """No credentials required — boto3 resolves via its default chain (env vars,
    shared config, instance profile, EKS IRSA)."""
    class Config:
        extra = "allow"


class AWSCloudWatchConfig(BaseModel):
    region: str = Field(
        ...,
        title="Region",
        description="AWS region to read CloudWatch from (e.g. 'eu-west-1'). Log groups and metrics are per-region.",
        json_schema_extra={"ui:type": "string"},
    )
    log_group_prefix: Optional[str] = Field(
        None,
        title="Log Group Prefix",
        description="Only discover log groups whose name starts with this (e.g. '/aws/lambda/'). Strongly recommended — accounts routinely have thousands. Leave blank to index every log group in the region.",
        json_schema_extra={"ui:type": "string"},
    )
    metric_namespaces: Optional[str] = Field(
        None,
        title="Metric Namespaces",
        description="Comma-separated CloudWatch namespaces to index as tables (e.g. 'AWS/EC2,AWS/RDS'). Leave blank to skip metrics and index log groups only.",
        json_schema_extra={"ui:type": "string"},
    )
    discovery_window_hours: int = Field(
        24,
        ge=1,
        le=720,
        title="Discovery Window (hours)",
        description="How far back to sample log events when inferring a log group's columns. Larger windows find more fields but cost more to scan.",
        json_schema_extra={"ui:type": "number"},
    )
    max_sampled_log_groups: int = Field(
        25,
        ge=0,
        le=500,
        title="Max Sampled Log Groups",
        description="Cap on how many log groups (ranked by stored bytes) get their fields sampled during indexing. The rest are still listed, with the built-in @-fields only. Keeps reindexing cheap — Logs Insights bills on bytes scanned.",
        json_schema_extra={"ui:type": "number"},
    )


# Vertica
class VerticaCredentials(BaseModel):
    user: str = Field(..., title="User", description="", json_schema_extra={"ui:type": "string"})
    password: str = Field(..., title="Password", description="", json_schema_extra={"ui:type": "password"})


class VerticaConfig(BaseModel):
    host: str = Field(..., title="Host", description="", json_schema_extra={"ui:type": "string"})
    port: int = Field(5433, ge=1, le=65535, title="Port", description="", json_schema_extra={"ui:type": "number"})
    database: str = Field(..., title="Database", description="", json_schema_extra={"ui:type": "string"})
    schema: str = Field("public", title="Schema", description="", json_schema_extra={"ui:type": "string"})


# Teradata
class TeradataCredentials(BaseModel):
    user: str = Field(..., title="User", description="", json_schema_extra={"ui:type": "string"})
    password: str = Field(..., title="Password", description="", json_schema_extra={"ui:type": "password"})


class TeradataConfig(BaseModel):
    host: str = Field(..., title="Host", description="Teradata system hostname or IP (e.g. the TPA/COP name)", json_schema_extra={"ui:type": "string"})
    port: int = Field(1025, ge=1, le=65535, title="Port", description="Teradata listener port (default 1025). TLS connections use port 443 unless https_port is set under additional parameters.", json_schema_extra={"ui:type": "number"})
    database: str = Field(
        ...,
        title="Database",
        description="Database to query. In Teradata a database is the namespace (≈ schema). Can be a comma-separated list.",
        json_schema_extra={"ui:type": "string"},
    )
    logmech: str = Field(
        "TD2",
        title="Logon Mechanism",
        description="TD2 (default) for database users; LDAP for directory users.",
        json_schema_extra={"ui:type": "select", "ui:options": ["TD2", "LDAP"]},
    )
    sslmode: str = Field(
        "PREFER",
        title="SSL Mode",
        description="PREFER uses TLS when the server offers it, without checking the certificate. REQUIRE always uses TLS. VERIFY-CA also checks the certificate is trusted; VERIFY-FULL also checks it matches the host name.",
        json_schema_extra={"ui:type": "select", "ui:options": ["DISABLE", "ALLOW", "PREFER", "REQUIRE", "VERIFY-CA", "VERIFY-FULL"]},
    )
    ssl_ca: Optional[str] = Field(
        None,
        title="CA Certificate (PEM)",
        description="Certificate authority to trust for VERIFY-CA / VERIFY-FULL, pasted as PEM text. Leave empty to use the system trust store.",
        json_schema_extra={"ui:type": "textarea"},
    )
    encryptdata: bool = Field(
        True,
        title="Encrypt data",
        description="Encrypt data on non-TLS connections. TLS connections are always encrypted.",
        json_schema_extra={"ui:type": "boolean"},
    )
    additional_params: Optional[dict] = Field(
        default_factory=dict,
        title="Additional Connection Parameters",
        description="Extra teradatasql driver parameters, e.g. cop=false or coplast=true when DNS is slow, account, charset, tmode. Credentials, TLS and encryption settings cannot be set here.",
        json_schema_extra={"ui:type": "keyvalue"},
    )


# AWS Redshift
class AwsRedshiftUserPassCredentials(BaseModel):
    user: str = Field(..., title="User", description="", json_schema_extra={"ui:type": "string"})
    password: str = Field(..., title="Password", description="", json_schema_extra={"ui:type": "password"})


class AwsRedshiftIAMCredentials(BaseModel):
    user: str = Field(..., title="User", description="", json_schema_extra={"ui:type": "string"})
    access_key: str = Field(..., title="Access Key", description="", json_schema_extra={"ui:type": "string"})
    secret_key: str = Field(..., title="Secret Key", description="", json_schema_extra={"ui:type": "password"})

class AwsRedshiftAssumeRoleCredentials(BaseModel):
    user: str = Field(..., title="User", description="", json_schema_extra={"ui:type": "string"})
    role_arn: str = Field(..., title="Role ARN", description="", json_schema_extra={"ui:type": "string"})



class AwsRedshiftConfig(BaseModel):
    host: str = Field(..., title="Host", description="", json_schema_extra={"ui:type": "string"})
    port: int = Field(5439, ge=1, le=65535, title="Port", description="", json_schema_extra={"ui:type": "number"})
    database: str = Field(..., title="Database", description="", json_schema_extra={"ui:type": "string"})
    schema: str = Field("public", title="Schema", description="", json_schema_extra={"ui:type": "string"})
    region: Optional[str] = Field(None, title="Region", description="", json_schema_extra={"ui:type": "string"})
    cluster_identifier: Optional[str] = Field(None, title="Cluster Identifier", description="", json_schema_extra={"ui:type": "string"})
    ssl_mode: str = Field("require", title="SSL Mode", description="", json_schema_extra={"ui:type": "string"})
    timeout: int = Field(30, ge=1, le=300, title="Timeout", description="", json_schema_extra={"ui:type": "number"})


# Tableau
class TableauPATCredentials(BaseModel):
    pat_name: str | None = Field(None, title="PAT Name", description="", json_schema_extra={"ui:type": "string"})
    pat_token: str | None = Field(None, title="PAT Token", description="", json_schema_extra={"ui:type": "password"})


class TableauConnectedAppCredentials(BaseModel):
    """A Tableau connected app with Direct Trust.

    BOW signs a short-lived token with the app's secret and Tableau opens the
    session as the named user, applying that user's own permissions and
    row-level security. The secret can sign in as any user of the site, so it
    is the admin's to set, never a member's.
    """
    client_id: str = Field(
        ...,
        title="Client ID",
        description="The connected app's client ID (Tableau: Settings > Connected Apps).",
        json_schema_extra={"ui:type": "string"},
    )
    secret_id: str = Field(
        ...,
        title="Secret ID",
        description="The ID of a secret generated for the connected app.",
        json_schema_extra={"ui:type": "string"},
    )
    secret_value: str = Field(
        ...,
        title="Secret value",
        description="The value of that secret. Tableau shows it once, when the secret is generated.",
        json_schema_extra={"ui:type": "password"},
    )
    run_as_user: str | None = Field(
        None,
        title="Run queries as",
        description=(
            "The Tableau user name queries run as (case-sensitive; the email address on Tableau Cloud). "
            "Use a service account for a shared connection. Under \"Require user authentication\", map it "
            "to a member attribute so each member runs as their own Tableau user."
        ),
        json_schema_extra={"ui:type": "string", "ui:memberBindable": True},
    )
    scopes: str | None = Field(
        None,
        title="Scopes",
        description=(
            "Leave blank for read-only access to content and VizQL Data Service "
            "(tableau:content:read tableau:viz_data_service:read). Space-separated."
        ),
        json_schema_extra={"ui:type": "string"},
    )



class TableauConfig(BaseModel):
    server_url: str = Field(..., title="Server URL", description="", json_schema_extra={"ui:type": "string"})
    site_name: Optional[str] = Field(None, title="Site Name", description="", json_schema_extra={"ui:type": "string"})
    verify_ssl: bool = Field(True, title="Verify SSL", description="", json_schema_extra={"ui:type": "boolean"})
    timeout_sec: int = Field(30, ge=1, le=300, title="Timeout (sec)", description="", json_schema_extra={"ui:type": "number"})
    projects: Optional[str] = Field(
        None,
        title="Projects",
        description="Optional project name(s), path(s) such as Finance/Sales, or ID(s), comma-separated. If empty, every published data source the signed-in user can see is discovered.",
        json_schema_extra={"ui:type": "string"},
    )
    include_sub_projects: bool = Field(
        True,
        title="Include sub-projects",
        description="Also include the projects nested under each listed project.",
        json_schema_extra={"ui:type": "boolean"},
    )
    default_project_id: Optional[str] = Field(None, title="Default Project ID", description="Older single-project limit, by project ID. Use Projects instead.", json_schema_extra={"ui:type": "string"})
    api_version: str = Field("3.21", title="API Version", description="Tableau REST API version. Change only for older on-prem Tableau Server.", json_schema_extra={"ui:type": "string"})
    ca_certificate: Optional[str] = Field(
        None,
        title="Trusted CA certificate",
        description="Optional PEM certificate of the internal CA that signed the Tableau server's certificate. Used instead of turning off Verify SSL.",
        json_schema_extra={"ui:type": "textarea"},
    )
    #include_datasource_ids: Optional[List[str]] = None


# DuckDB (files via object stores or local)
class DuckDBNoAuthCredentials(BaseModel):
    # Allow extra so creds provided without auth_type (e.g., aws keys) are preserved during validation
    class Config:
        extra = 'allow'


class DuckDBAwsCredentials(BaseModel):
    access_key: str = Field(..., title="AWS Access Key", description="", json_schema_extra={"ui:type": "string"})
    secret_key: str = Field(..., title="AWS Secret Key", description="", json_schema_extra={"ui:type": "password"})
    region: Optional[str] = Field(None, title="Region", description="", json_schema_extra={"ui:type": "string"})
    session_token: Optional[str] = Field(None, title="Session Token (optional)", description="For temporary credentials", json_schema_extra={"ui:type": "password"})


class DuckDBGcpCredentials(BaseModel):
    service_account_json: str = Field(..., title="GCP Service Account JSON", description="", json_schema_extra={"ui:type": "textarea"})


class DuckDBAzureCredentials(BaseModel):
    connection_string: str = Field(..., title="Azure Connection String", description="SAS or account key connection string", json_schema_extra={"ui:type": "string"})


class DuckDBConfig(BaseModel):
    uris: str = Field(
        ...,
        title="URI/Path",
        description="Path to local .duckdb file, or URI pattern per line for parquet/csv files. Supports wildcards. Examples: /data/my.duckdb, s3://, az://",
        json_schema_extra={"ui:type": "textarea"}
    )

# Apache Pinot
class PinotConfig(BaseModel):
    host: str = Field(..., title="Host", description="", json_schema_extra={"ui:type": "string"})
    port: int = Field(8099, ge=1, le=65535, title="Port", description="", json_schema_extra={"ui:type": "number"})
    secure: bool = Field(True, title="Secure", description="Use HTTPS when true", json_schema_extra={"ui:type": "boolean"})
    path: str = Field("/query/sql", title="Path", description="Broker SQL endpoint path", json_schema_extra={"ui:type": "string"})
    controller: Optional[str] = Field(
        None,
        title="Controller URL",
        description="Optional controller base URL, e.g. http://controller-host:9000",
        json_schema_extra={"ui:type": "string"}
    )
    query_options: Optional[str] = Field(
        None,
        title="Query Options",
        description="Optional queryOptions string, e.g. useMultistageEngine=true",
        json_schema_extra={"ui:type": "string"}
    )


# Apache Druid
class DruidConfig(BaseModel):
    host: str = Field(..., title="Host", description="Broker or Router host", json_schema_extra={"ui:type": "string"})
    port: int = Field(8082, ge=1, le=65535, title="Port", description="Broker SQL port (8082) or Router port (8888)", json_schema_extra={"ui:type": "number"})
    secure: bool = Field(False, title="Secure", description="Use HTTPS when true", json_schema_extra={"ui:type": "boolean"})
    path: str = Field("/druid/v2/sql/", title="Path", description="Druid SQL endpoint path", json_schema_extra={"ui:type": "string"})
    schema: Optional[str] = Field(
        None,
        title="Schema",
        description="Optional schema or comma-separated list of schemas (default: druid). System schemas are always excluded.",
        json_schema_extra={"ui:type": "string"}
    )


class DruidTokenCredentials(BaseModel):
    token: str = Field(
        ...,
        title="API Token",
        description="Bearer token sent as 'Authorization: Bearer <token>'.",
        json_schema_extra={"ui:type": "password"},
    )


class DruidBasicTokenCredentials(BaseModel):
    basic_token: str = Field(
        ...,
        title="API Token",
        description="Token sent verbatim as 'Authorization: Basic <token>' — not "
        "base64-encoded. Use this for Imply Polaris 'pok_…' API keys.",
        json_schema_extra={"ui:type": "password"},
    )


# MongoDB
class MongoDBCredentials(BaseModel):
    user: Optional[str] = Field(
        None,
        title="User",
        description="Username for authentication. Leave blank for unauthenticated connections.",
        json_schema_extra={"ui:type": "string"}
    )
    password: Optional[str] = Field(
        None,
        title="Password",
        description="Password for authentication.",
        json_schema_extra={"ui:type": "password"}
    )


class MongoDBConfig(BaseModel):
    host: str = Field(
        ...,
        title="Host",
        description="MongoDB host (e.g., localhost) or Atlas cluster (e.g., cls.abc.mongodb.net)",
        json_schema_extra={"ui:type": "string"}
    )
    port: int = Field(
        27017,
        ge=1,
        le=65535,
        title="Port",
        description="MongoDB port (default: 27017). Ignored for Atlas/SRV connections.",
        json_schema_extra={"ui:type": "number"}
    )
    database: str = Field(
        ...,
        title="Database",
        description="Database name to connect to",
        json_schema_extra={"ui:type": "string"}
    )
    auth_source: Optional[str] = Field(
        "admin",
        title="Auth Database",
        description="Database to authenticate against (default: admin). Ignored for Atlas.",
        json_schema_extra={"ui:type": "string"}
    )
    tls: bool = Field(
        False,
        title="Enable TLS/SSL",
        json_schema_extra={"ui:type": "boolean"}
    )
    use_srv: bool = Field(
        False,
        title="Use Atlas/SRV",
        json_schema_extra={"ui:type": "boolean"}
    )



# Neo4j
class Neo4jConfig(BaseModel):
    uri: str = Field(
        ...,
        title="URI",
        description=(
            "neo4j+s://xxxx.databases.neo4j.io for Aura, or bolt://host:7687. BOW connects directly to "
            "this host (a neo4j:// URI is read as bolt://). No username or password here."
        ),
        json_schema_extra={"ui:type": "string"},
    )
    database: str = Field(
        "neo4j",
        title="Database",
        description="Database name (default: neo4j)",
        json_schema_extra={"ui:type": "string"},
    )
    max_rows: int = Field(
        10_000,
        ge=1,
        le=100_000,
        title="Row limit",
        description="Most rows one query returns. Larger results are cut off and the agent is told to aggregate.",
        json_schema_extra={"ui:type": "number"},
    )
    schema_sample_size: int = Field(
        100,
        ge=1,
        le=10_000,
        title="Schema sample size",
        description=(
            "Nodes or relationships sampled per label to find properties, used only when the "
            "database's schema procedures are restricted for this user."
        ),
        json_schema_extra={"ui:type": "number"},
    )
    allow_gds: bool = Field(
        False,
        title="Allow graph algorithms (GDS)",
        description=(
            "Let the agent run Graph Data Science algorithms in stream / stats mode (PageRank, "
            "community detection, similarity, paths). Needs the GDS plugin. Write and mutate modes stay blocked."
        ),
        json_schema_extra={"ui:type": "boolean"},
    )
    kerberos_service: str = Field(
        "neo4j",
        title="Kerberos service name",
        description=(
            "Only for Kerberos: the service part of Neo4j's Kerberos principal "
            "(neo4j for neo4j/host@REALM)."
        ),
        json_schema_extra={"ui:type": "string"},
    )

    @field_validator("uri")
    @classmethod
    def _uri_is_a_neo4j_uri(cls, v: str) -> str:
        from app.data_sources.clients.neo4j_client import validate_uri

        return validate_uri(v)

    @field_validator("kerberos_service")
    @classmethod
    def _service_is_one_name(cls, v: str) -> str:
        v = (v or "neo4j").strip()
        if not v or any(c in v for c in "/@ "):
            raise ValueError("Enter only the service name, e.g. neo4j (no host or realm).")
        return v


class Neo4jCredentials(BaseModel):
    username: str = Field(
        ...,
        title="Username",
        description="A Neo4j user. A user with a reader role is enough. LDAP users sign in here too.",
        json_schema_extra={"ui:type": "string"},
    )
    password: str = Field(
        ...,
        title="Password",
        json_schema_extra={"ui:type": "password"},
    )


class Neo4jBearerCredentials(BaseModel):
    """A token from the identity provider Neo4j's SSO (OIDC) is set up with."""
    token: str = Field(
        ...,
        min_length=1,
        title="Access token",
        description=(
            "An OIDC access or ID token that Neo4j's SSO accepts (the JWT itself, without "
            "\"Bearer\"). Tokens expire: replace it when the connection test fails."
        ),
        json_schema_extra={"ui:type": "password"},
    )

    @field_validator("token")
    @classmethod
    def _strip_bearer(cls, v: str) -> str:
        v = (v or "").strip()
        if v.lower() == "bearer" or v.lower().startswith(("bearer ", "bearer\t")):
            v = v[6:].strip()
        if not v:
            raise ValueError("The token is empty.")
        return v


class Neo4jNoAuthCredentials(BaseModel):
    """A server with authentication disabled (dbms.security.auth_enabled=false)."""
    pass


class Neo4jImpersonationCredentials(BaseModel):
    """A service user that runs each query as another Neo4j user.

    Neo4j checks the impersonated user's own roles on every query. The service
    user needs the IMPERSONATE privilege (Neo4j Enterprise or Aura Enterprise).
    """
    username: str = Field(
        ...,
        title="Service username",
        description="A Neo4j user granted IMPERSONATE on the users BOW should act as.",
        json_schema_extra={"ui:type": "string"},
    )
    password: str = Field(
        ...,
        title="Service password",
        json_schema_extra={"ui:type": "password"},
    )
    impersonated_user: str | None = Field(
        None,
        title="Run queries as",
        description=(
            "The Neo4j user queries run as. Under \"Require user authentication\", map it to a "
            "member attribute so each member runs as their own Neo4j user."
        ),
        json_schema_extra={"ui:type": "string", "ui:memberBindable": True},
    )


class Neo4jKerberosCredentials(BaseModel):
    """BOW's own Kerberos identity (keytab or default credential cache).

    Needs Neo4j Enterprise with the Kerberos add-on, and krb5 configured on
    the BOW server.
    """
    use_kerberos: bool = Field(
        True,
        title="Use Kerberos",
        description="Sign in with the BOW server's Kerberos identity. Needs krb5 on the BOW server (keytab + krb5.conf).",
        json_schema_extra={"ui:type": "boolean"},
    )
    kerberos_principal: str | None = Field(
        None,
        title="Service principal (optional)",
        description="Client principal to sign in as, e.g. svc-bow@CORP.EXAMPLE.COM. Needs a matching keytab entry. Leave blank for the default credential cache.",
        json_schema_extra={"ui:type": "string"},
    )

    @model_validator(mode="after")
    def _kerberos_stays_on(self) -> Neo4jKerberosCredentials:
        if not self.use_kerberos:
            raise ValueError("Kerberos must remain enabled for this authentication method.")
        return self


class Neo4jKerberosDelegatedCredentials(BaseModel):
    """Per-user Kerberos SSO via constrained delegation (S4U2Self + S4U2Proxy),
    the same flow as SQL Server's."""
    use_kerberos: bool = Field(
        True,
        title="Use Kerberos SSO",
        description="Queries run under your own Active Directory identity via Kerberos Constrained Delegation.",
        json_schema_extra={"ui:type": "boolean"},
    )

    @model_validator(mode="after")
    def _kerberos_stays_on(self) -> Neo4jKerberosDelegatedCredentials:
        if not self.use_kerberos:
            raise ValueError("Kerberos must remain enabled for this authentication method.")
        return self

# OpenSearch
class OpenSearchCredentials(BaseModel):
    user: str = Field(
        ...,
        title="User",
        description="Username for HTTP basic authentication (OpenSearch security plugin).",
        json_schema_extra={"ui:type": "string"}
    )
    password: str = Field(
        ...,
        title="Password",
        description="Password for HTTP basic authentication.",
        json_schema_extra={"ui:type": "password"}
    )


class OpenSearchNoAuthCredentials(BaseModel):
    """Clusters with the security plugin disabled or network-gated access."""
    pass


class OpenSearchConfig(BaseModel):
    host: str = Field(
        ...,
        title="Host",
        description="OpenSearch host (e.g. localhost) or full URL (e.g. https://search.example.com:9200)",
        json_schema_extra={"ui:type": "string"}
    )
    port: int = Field(
        9200,
        ge=1,
        le=65535,
        title="Port",
        description="OpenSearch REST port (default: 9200). Ignored when Host is a full URL.",
        json_schema_extra={"ui:type": "number"}
    )
    secure: bool = Field(
        False,
        title="Use HTTPS",
        description="Connect over HTTPS. Ignored when Host is a full URL.",
        json_schema_extra={"ui:type": "boolean"}
    )
    verify_certs: bool = Field(
        True,
        title="Verify TLS Certificates",
        description="Disable only for clusters using self-signed demo certificates.",
        json_schema_extra={"ui:type": "boolean"}
    )
    index_pattern: Optional[str] = Field(
        None,
        title="Index Pattern",
        description="Optional comma-separated index names or globs to expose (e.g. logs-*,orders). Default: all non-system indices.",
        json_schema_extra={"ui:type": "string"}
    )


# Splunk
class SplunkTokenCredentials(BaseModel):
    api_token: str = Field(
        ...,
        title="Authentication Token",
        description="A Splunk authentication token (Settings → Tokens). Recommended, and the way to connect to Splunk Cloud.",
        json_schema_extra={"ui:type": "password"},
    )


class SplunkUserPassCredentials(BaseModel):
    username: str = Field(
        ...,
        title="Username",
        description="A Splunk user with search access to the target indexes.",
        json_schema_extra={"ui:type": "string"},
    )
    password: str = Field(..., title="Password", description="", json_schema_extra={"ui:type": "password"})


class SplunkConfig(BaseModel):
    host: str = Field(
        ...,
        title="Host",
        description="Splunk host (e.g. splunk.acme.com) or full management URL (e.g. https://splunk.acme.com:8089).",
        json_schema_extra={"ui:type": "string"},
    )
    port: int = Field(
        8089,
        ge=1,
        le=65535,
        title="Management Port",
        description="Splunk REST/management port (default: 8089). Ignored when Host is a full URL.",
        json_schema_extra={"ui:type": "number"},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description="Verify the server's TLS certificate. Disable only for self-signed certificates.",
        json_schema_extra={"ui:type": "boolean"},
    )
    discovery_window_days: int = Field(
        7,
        ge=1,
        le=365,
        title="Discovery Window (days)",
        description="Default lookback window applied to schema discovery and to searches that omit an explicit time range.",
        json_schema_extra={"ui:type": "number"},
    )
    max_sampled_sourcetypes: int = Field(
        50,
        ge=0,
        le=1000,
        title="Max Sampled Sourcetypes",
        description="Cap on how many sourcetypes (ranked by event volume) get their fields sampled during indexing. The rest stay thin and are discovered on demand. Keeps reindexing cheap.",
        json_schema_extra={"ui:type": "number"},
    )
    indexes: Optional[str] = Field(
        None,
        title="Indexes",
        description="Optional comma-separated list of indexes to discover and query (e.g. 'web,app,security'). Leave empty to auto-discover. Set this when the deployment restricts index enumeration or you want to scope the connection to specific indexes.",
        json_schema_extra={"ui:type": "string"},
    )


# Elasticsearch
class ElasticsearchApiKeyCredentials(BaseModel):
    api_key: str = Field(
        ...,
        title="API Key",
        description="An Elasticsearch API key. Paste either the encoded key, or the raw 'id:api_key' pair (Stack Management → API keys). Recommended for Elasticsearch 8.x.",
        json_schema_extra={"ui:type": "password"},
    )


class ElasticsearchCredentials(BaseModel):
    user: str = Field(
        ...,
        title="User",
        description="Username for HTTP basic authentication (e.g. 'elastic' or a role user with read access).",
        json_schema_extra={"ui:type": "string"},
    )
    password: str = Field(
        ...,
        title="Password",
        description="Password for HTTP basic authentication.",
        json_schema_extra={"ui:type": "password"},
    )


class ElasticsearchNoAuthCredentials(BaseModel):
    """Clusters with security disabled or network-gated access."""
    pass


class ElasticsearchConfig(BaseModel):
    host: str = Field(
        ...,
        title="Host",
        description="Elasticsearch host (e.g. localhost) or full URL (e.g. https://es.example.com:9200)",
        json_schema_extra={"ui:type": "string"},
    )
    port: int = Field(
        9200,
        ge=1,
        le=65535,
        title="Port",
        description="Elasticsearch REST port (default: 9200). Ignored when Host is a full URL.",
        json_schema_extra={"ui:type": "number"},
    )
    secure: bool = Field(
        True,
        title="Use HTTPS",
        description="Connect over HTTPS. Elasticsearch 8.x uses TLS by default. Ignored when Host is a full URL.",
        json_schema_extra={"ui:type": "boolean"},
    )
    verify_certs: bool = Field(
        True,
        title="Verify TLS Certificates",
        description="Disable only for clusters using self-signed demo certificates.",
        json_schema_extra={"ui:type": "boolean"},
    )
    index_pattern: Optional[str] = Field(
        None,
        title="Index Pattern",
        description="Optional comma-separated index names or globs to expose (e.g. logs-*,metrics-*). Default: all non-system indices.",
        json_schema_extra={"ui:type": "string"},
    )
    kibana_url: Optional[str] = Field(
        None,
        title="Kibana URL",
        description=(
            "Optional Kibana base URL (e.g. https://kibana.example.com:5601). "
            "When set, the connection also catalogs Kibana dashboards and saved "
            "searches so the agent can reuse the team's curated investigation "
            "queries. Authenticates with this connection's Elasticsearch "
            "credentials (API key or username/password)."
        ),
        json_schema_extra={"ui:type": "string"},
    )

    # ---- Query guardrails (admin-set; enforced on every agent query) ---- #
    block_all_indices_search: bool = Field(
        True,
        title="Block All-Index Searches",
        description=(
            "Reject queries that target every index at once (`_all`, `*`, or a "
            "target made only of wildcards) — the equivalent of GET /_search. "
            "Applies to DSL, SQL and ES|QL queries."
        ),
        json_schema_extra={"ui:type": "boolean"},
    )
    allowed_index_patterns: Optional[str] = Field(
        None,
        title="Allowed Query Targets",
        description=(
            "Optional comma-separated index names or globs queries may target "
            "(e.g. logs-*,metrics-*). Every index a query names must fall under "
            "one of them. Empty: any index the credentials can read."
        ),
        json_schema_extra={"ui:type": "string"},
    )
    max_result_size: Optional[int] = Field(
        None,
        ge=1,
        le=10_000,
        title="Max Documents per Query",
        description=(
            "Upper bound on documents one query may return (size + from for DSL; "
            "row cap for SQL and ES|QL). Empty: 10,000 (the engine's limit)."
        ),
        json_schema_extra={"ui:type": "number"},
    )
    max_aggregations: Optional[int] = Field(
        None,
        ge=1,
        title="Max Aggregations per Query",
        description="Upper bound on the number of aggregations in one DSL query (all nesting levels). Empty: no limit.",
        json_schema_extra={"ui:type": "number"},
    )
    max_aggregation_depth: Optional[int] = Field(
        None,
        ge=1,
        title="Max Aggregation Nesting Depth",
        description="Upper bound on how deeply aggregations may nest in one DSL query. Empty: no limit.",
        json_schema_extra={"ui:type": "number"},
    )
    max_aggregation_buckets: Optional[int] = Field(
        None,
        ge=1,
        title="Max Aggregation Buckets",
        description=(
            "Upper bound on the buckets one DSL query may request: a single "
            "terms/composite size, and the sizes multiplied down nested levels. "
            "Empty: no limit (the cluster's search.max_buckets still applies)."
        ),
        json_schema_extra={"ui:type": "number"},
    )
    aggregation_limits_observe_only: bool = Field(
        False,
        title="Aggregation Limits: Log Only",
        description=(
            "Log queries that exceed the aggregation limits instead of rejecting "
            "them — use to measure real queries before enforcing."
        ),
        json_schema_extra={"ui:type": "boolean"},
    )


# Azure Data Explorer (Kusto)
class AzureDataExplorerCredentials(BaseModel):
    client_id: str = Field(..., title="Client ID", description="Azure AD Application (Client) ID", json_schema_extra={"ui:type": "string"})
    client_secret: str = Field(..., title="Client Secret", description="Azure AD Application Secret", json_schema_extra={"ui:type": "password"})
    tenant_id: str = Field(..., title="Tenant ID", description="Azure AD Tenant ID", json_schema_extra={"ui:type": "string"})


class AzureDataExplorerConfig(BaseModel):
    cluster_url: str = Field(
        ...,
        title="Cluster URL",
        description="Azure Data Explorer cluster URL (e.g., https://mycluster.region.kusto.windows.net)",
        json_schema_extra={"ui:type": "string"}
    )
    database: str = Field(..., title="Database", description="Database name", json_schema_extra={"ui:type": "string"})


# Azure Cost Management — the Azure counterpart of AWS Cost Explorer.
class AzureCostServicePrincipalCredentials(BaseModel):
    tenant_id: str = Field(..., title="Tenant ID", description="Microsoft Entra ID (Azure AD) tenant ID.", json_schema_extra={"ui:type": "string"})
    client_id: str = Field(..., title="Client ID", description="Application (client) ID of the app registration.", json_schema_extra={"ui:type": "string"})
    client_secret: str = Field(..., title="Client Secret", description="Client secret of the app registration. Grant the app the Cost Management Reader role on the scope.", json_schema_extra={"ui:type": "password"})


class AzureCostDefaultCredentials(BaseModel):
    """No stored secret — azure-identity's DefaultAzureCredential resolves a
    managed identity, workload identity, or AZURE_* environment variables."""
    class Config:
        extra = 'allow'


class AzureCostConfig(BaseModel):
    scope: str = Field(
        ...,
        title="Scope",
        description=(
            "What to report on. A subscription ID, or a scope path such as "
            "/subscriptions/<id>, /subscriptions/<id>/resourceGroups/<name>, "
            "/providers/Microsoft.Management/managementGroups/<id>, or a billing scope "
            "like /providers/Microsoft.Billing/billingAccounts/<id>."
        ),
        json_schema_extra={"ui:type": "string"},
    )
    cost_type: Literal["ActualCost", "AmortizedCost"] = Field(
        "ActualCost",
        title="Default cost view",
        description="Actual cost matches your invoice. Amortized cost spreads reservation and savings plan purchases across their term.",
    )


# PostHog
class PostHogCredentials(BaseModel):
    api_key: str = Field(
        ...,
        title="Personal API Key",
        description="PostHog Personal API Key with query:read and project:read scopes",
        json_schema_extra={"ui:type": "password"}
    )


class PostHogConfig(BaseModel):
    host: str = Field(
        "https://us.posthog.com",
        title="Host",
        description="PostHog instance URL (us.posthog.com, eu.posthog.com, or self-hosted)",
        json_schema_extra={"ui:type": "string"}
    )
    project_id: str = Field(
        ...,
        title="Project ID",
        description="PostHog Project ID (found in project settings)",
        json_schema_extra={"ui:type": "string"}
    )


# Prometheus (time-series metrics via the HTTP API + PromQL)
class PrometheusNoAuthCredentials(BaseModel):
    # Network-gated Prometheus (VPN / internal :9090) needs no secret.
    class Config:
        extra = "allow"


class PrometheusBasicCredentials(BaseModel):
    username: str = Field(
        ...,
        title="Username",
        description="Username for HTTP Basic auth (typically a reverse proxy in front of Prometheus).",
        json_schema_extra={"ui:type": "string"},
    )
    password: str = Field(
        ...,
        title="Password",
        description="Password for HTTP Basic auth.",
        json_schema_extra={"ui:type": "password"},
    )


class PrometheusBearerCredentials(BaseModel):
    token: str = Field(
        ...,
        title="Bearer Token",
        description="Sent as 'Authorization: Bearer <token>'. Used by most hosted/managed Prometheus offerings.",
        json_schema_extra={"ui:type": "password"},
    )


class PrometheusConfig(BaseModel):
    base_url: str = Field(
        ...,
        title="Base URL",
        description="Prometheus server URL, including scheme and port. Example: http://prometheus:9090",
        json_schema_extra={"ui:type": "string"},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description="Verify the server TLS certificate. Disable only for self-signed certs on internal hosts.",
        json_schema_extra={"ui:type": "boolean"},
    )
    org_id: Optional[str] = Field(
        None,
        title="Tenant / Org ID",
        description="Optional 'X-Scope-OrgID' header for multi-tenant back-ends (Thanos, Cortex, Grafana Mimir).",
        json_schema_extra={"ui:type": "string"},
    )
    metric_prefix: Optional[str] = Field(
        None,
        title="Metric Name Filter",
        description="Optional prefix to bound metric discovery on large instances (e.g. 'node_' or 'http_'). Leave blank to index all metrics.",
        json_schema_extra={"ui:type": "string"},
    )
    discovery_lookback_hours: Optional[float] = Field(
        None,
        title="Discovery Lookback (hours)",
        description="How far back schema discovery looks for a metric's labels. Defaults to 1 hour, which keeps indexing cheap on high-churn instances. Raise it only if a metric is scraped less often than that and its labels are being missed.",
        json_schema_extra={"ui:type": "number"},
    )
    timeout: Optional[int] = Field(
        None,
        title="Request Timeout (seconds)",
        description="Per-request timeout for the Prometheus HTTP API. Defaults to 30. Raise it for a slow or heavily loaded instance.",
        json_schema_extra={"ui:type": "number"},
    )


# Grafana Loki (logs via the HTTP API + LogQL)
class LokiNoAuthCredentials(BaseModel):
    # Network-gated Loki (in-cluster gateway / VPN) needs no secret.
    class Config:
        extra = "allow"


class LokiBasicCredentials(BaseModel):
    username: str = Field(
        ...,
        title="Username",
        description="Username for HTTP Basic auth. For Grafana Cloud, the numeric Loki user ID.",
        json_schema_extra={"ui:type": "string"},
    )
    password: str = Field(
        ...,
        title="Password",
        description="Password for HTTP Basic auth. For Grafana Cloud, an access policy token with the logs:read scope.",
        json_schema_extra={"ui:type": "password"},
    )


class LokiBearerCredentials(BaseModel):
    token: str = Field(
        ...,
        title="Bearer Token",
        description="Sent as 'Authorization: Bearer <token>'. Used when Loki sits behind an auth proxy or gateway.",
        json_schema_extra={"ui:type": "password"},
    )


class LokiConfig(BaseModel):
    base_url: str = Field(
        ...,
        title="Base URL",
        description="Loki URL, including scheme and port, without /loki/api. Example: http://loki-gateway:80",
        json_schema_extra={"ui:type": "string"},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description="Verify the server TLS certificate. Disable only for self-signed certs on internal hosts.",
        json_schema_extra={"ui:type": "boolean"},
    )
    org_id: Optional[str] = Field(
        None,
        title="Tenant / Org ID",
        description="Sent as the 'X-Scope-OrgID' header. Needed when Loki runs with multi-tenancy (auth_enabled: true).",
        json_schema_extra={"ui:type": "string"},
    )
    stream_label: Optional[str] = Field(
        None,
        title="Stream Label",
        description="The label whose values become tables, such as app or namespace. Leave blank to use service_name, or the closest label Loki has.",
        json_schema_extra={"ui:type": "string"},
    )
    discovery_lookback_hours: Optional[float] = Field(
        None,
        title="Discovery Lookback (hours)",
        description="How far back to look for log sources and their labels. Defaults to 24. Raise it if a source that logs rarely is missing.",
        json_schema_extra={"ui:type": "number"},
    )
    timeout: Optional[int] = Field(
        None,
        title="Request Timeout (seconds)",
        description="Per-request timeout for the Loki HTTP API. Defaults to 60.",
        json_schema_extra={"ui:type": "number"},
    )


# Jaeger (distributed tracing via the Query JSON HTTP API)
class JaegerNoAuthCredentials(BaseModel):
    # Network-gated Jaeger (internal :16686 / behind a VPN) needs no secret.
    class Config:
        extra = "allow"


class JaegerBasicCredentials(BaseModel):
    username: str = Field(
        ...,
        title="Username",
        description="Username for HTTP Basic auth (typically a reverse proxy in front of Jaeger Query).",
        json_schema_extra={"ui:type": "string"},
    )
    password: str = Field(
        ...,
        title="Password",
        description="Password for HTTP Basic auth.",
        json_schema_extra={"ui:type": "password"},
    )


class JaegerBearerCredentials(BaseModel):
    token: str = Field(
        ...,
        title="Bearer Token",
        description="Sent as 'Authorization: Bearer <token>'. Used when Jaeger Query sits behind an auth proxy or gateway.",
        json_schema_extra={"ui:type": "password"},
    )


class JaegerConfig(BaseModel):
    base_url: str = Field(
        ...,
        title="Base URL",
        description="Jaeger Query URL, including scheme and port. Example: http://jaeger:16686",
        json_schema_extra={"ui:type": "string"},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description="Verify the server TLS certificate. Disable only for self-signed certs on internal hosts.",
        json_schema_extra={"ui:type": "boolean"},
    )
    default_lookback: str = Field(
        "1h",
        title="Default Lookback",
        description="Default search window when a query omits one (e.g. '1h', '6h', '2d').",
        json_schema_extra={"ui:type": "string"},
    )
    default_limit: int = Field(
        20,
        title="Default Trace Limit",
        description="Default maximum number of traces returned by a span search.",
        json_schema_extra={"ui:type": "number"},
    )


# Grafana Tempo (traces via the HTTP API + TraceQL)
class TempoNoAuthCredentials(BaseModel):
    # Network-gated Tempo (in-cluster gateway / VPN) needs no secret.
    class Config:
        extra = "allow"


class TempoBasicCredentials(BaseModel):
    username: str = Field(
        ...,
        title="Username",
        description="Username for HTTP Basic auth. For Grafana Cloud, the numeric Tempo user ID.",
        json_schema_extra={"ui:type": "string"},
    )
    password: str = Field(
        ...,
        title="Password",
        description="Password for HTTP Basic auth. For Grafana Cloud, an access policy token with the traces:read scope.",
        json_schema_extra={"ui:type": "password"},
    )


class TempoBearerCredentials(BaseModel):
    token: str = Field(
        ...,
        title="Bearer Token",
        description="Sent as 'Authorization: Bearer <token>'. Used when Tempo sits behind an auth proxy or gateway.",
        json_schema_extra={"ui:type": "password"},
    )


class TempoConfig(BaseModel):
    base_url: str = Field(
        ...,
        title="Base URL",
        description="Tempo URL, including scheme and port, without /api. Example: http://tempo-query-frontend:3200",
        json_schema_extra={"ui:type": "string"},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description="Verify the server TLS certificate. Disable only for self-signed certs on internal hosts.",
        json_schema_extra={"ui:type": "boolean"},
    )
    org_id: Optional[str] = Field(
        None,
        title="Tenant / Org ID",
        description="Sent as the 'X-Scope-OrgID' header. Needed when Tempo runs with multi-tenancy (multitenancy_enabled: true).",
        json_schema_extra={"ui:type": "string"},
    )
    discovery_lookback_hours: Optional[float] = Field(
        None,
        title="Discovery Lookback (hours)",
        description="How far back to look for services. Defaults to 24. Raise it if a service that is rarely used is missing.",
        json_schema_extra={"ui:type": "number"},
    )
    timeout: Optional[int] = Field(
        None,
        title="Request Timeout (seconds)",
        description="Per-request timeout for the Tempo HTTP API. Defaults to 60.",
        json_schema_extra={"ui:type": "number"},
    )


# Databricks SQL
class DatabricksSqlCredentials(BaseModel):
    access_token: str = Field(
        ...,
        title="Personal Access Token",
        description="Databricks personal access token for authentication",
        json_schema_extra={"ui:type": "password"}
    )


class DatabricksSqlConfig(BaseModel):
    server_hostname: str = Field(
        ...,
        title="Server Hostname",
        description="Databricks workspace hostname (e.g., abc123.cloud.databricks.com)",
        json_schema_extra={"ui:type": "string"}
    )
    http_path: str = Field(
        ...,
        title="HTTP Path",
        description="SQL warehouse HTTP path (e.g., /sql/1.0/warehouses/abc123)",
        json_schema_extra={"ui:type": "string"}
    )
    catalog: str = Field(
        ...,
        title="Catalog",
        description="Unity Catalog name to use",
        json_schema_extra={"ui:type": "string"}
    )
    schema: Optional[str] = Field(
        None,
        title="Schema",
        description="Optional schema or comma-separated list of schemas. If empty, all schemas in the catalog will be discovered.",
        json_schema_extra={"ui:type": "string"}
    )


# Spark Connect
class SparkConnectNoAuthCredentials(BaseModel):
    """No auth — open/dev Spark Connect clusters that don't require a token."""
    # Allow extra so creds provided without auth_type are preserved during validation
    class Config:
        extra = 'allow'


class SparkConnectCredentials(BaseModel):
    token: str = Field(
        ...,
        title="Bearer Token",
        description="Bearer token for the Spark Connect server (sent over the sc:// connection).",
        json_schema_extra={"ui:type": "password"}
    )


class SparkConnectConfig(BaseModel):
    host: str = Field(
        ...,
        title="Host",
        description="Spark Connect server host (e.g., my-spark-host or localhost).",
        json_schema_extra={"ui:type": "string"}
    )
    port: int = Field(
        15002,
        ge=1,
        le=65535,
        title="Port",
        description="Spark Connect server port (default 15002).",
        json_schema_extra={"ui:type": "number"}
    )
    use_ssl: bool = Field(
        False,
        title="Use SSL",
        description="Connect to the Spark Connect server over TLS (sc://...;use_ssl=true).",
        json_schema_extra={"ui:type": "boolean"}
    )
    catalog: Optional[str] = Field(
        None,
        title="Catalog",
        description="Optional catalog to scope schema discovery to. If empty, the session default catalog is used.",
        json_schema_extra={"ui:type": "string"}
    )
    database: Optional[str] = Field(
        None,
        title="Database / Schema",
        description="Optional database (schema) or comma-separated list. If empty, all databases are discovered.",
        json_schema_extra={"ui:type": "string"}
    )
    require_partition_filter: bool = Field(
        False,
        title="Require Partition Filter",
        description="Reject queries that scan a partitioned table without filtering on a partition column (checked via EXPLAIN before the query runs).",
        json_schema_extra={"ui:type": "boolean"}
    )


# OAuth Delegated Credentials (empty — user provides nothing, OAuth flow populates tokens)
# Workday
class _WorkdaySignInApp(BaseModel):
    """Optional API client for per-user sign-in ("Sign in with Workday").
    Consumed only by the OAuth authorize/token endpoints — construct_client
    strips `oauth_`-prefixed keys before they reach the client."""
    oauth_client_id: Optional[str] = Field(
        None,
        title="Sign-in API Client ID",
        description="Optional. Client ID of a Workday API client registered with the Authorization Code grant "
                    "and this server's redirect URL (Register API Client) — enables per-user sign-in, so each "
                    "member queries under their own Workday security.",
        json_schema_extra={"ui:type": "string"},
    )
    oauth_client_secret: Optional[str] = Field(
        None,
        title="Sign-in API Client Secret",
        description="Secret of the sign-in API client.",
        json_schema_extra={"ui:type": "password"},
    )


class WorkdayRefreshTokenCredentials(_WorkdaySignInApp):
    """API Client for Integrations + a refresh token generated for an
    Integration System User (Manage Refresh Tokens for Integrations)."""
    client_id: str = Field(..., title="Client ID",
                           description="Client ID of the API Client for Integrations (View API Clients).",
                           json_schema_extra={"ui:type": "string"})
    client_secret: str = Field(..., title="Client Secret", description="The API client's secret.",
                               json_schema_extra={"ui:type": "password"})
    refresh_token: str = Field(
        ..., title="Refresh Token",
        description="Refresh token generated for the Integration System User. Register the API client with "
                    "Non-Expiring Refresh Tokens, and include the System functional area so WQL is available.",
        json_schema_extra={"ui:type": "password"})


class WorkdayJwtCredentials(_WorkdaySignInApp):
    """API client with an x509 certificate (JWT Bearer grant) acting as an ISU."""
    client_id: str = Field(..., title="Client ID", description="Client ID of the API client.",
                           json_schema_extra={"ui:type": "string"})
    isu_username: str = Field(..., title="Integration System User",
                              description="User name of the Integration System User the token acts as.",
                              json_schema_extra={"ui:type": "string"})
    private_key: str = Field(..., title="Private Key (PEM)",
                             description="RSA private key matching the x509 certificate registered on the API client.",
                             json_schema_extra={"ui:type": "textarea"})


class WorkdayIsuBasicCredentials(_WorkdaySignInApp):
    """Integration System User with Basic auth — RaaS reports only."""
    username: str = Field(..., title="Integration System User",
                          description="User name of the Integration System User. Basic auth reaches RaaS reports "
                                      "only; WQL needs an OAuth API client.",
                          json_schema_extra={"ui:type": "string"})
    password: str = Field(..., title="Password", description="",
                          json_schema_extra={"ui:type": "password"})


class WorkdayConfig(BaseModel):
    host: str = Field(
        ..., title="Host",
        description="Workday API host, e.g. wd2-impl-services1.workday.com — or paste the REST API endpoint "
                    "from View API Clients (https://<host>/ccx/api/v1/<tenant>) and the tenant is read from it.",
        json_schema_extra={"ui:type": "string"})
    tenant: Optional[str] = Field(
        None, title="Tenant",
        description="Tenant name as it appears in Workday URLs (e.g. acme_impl1). Optional when the host is a "
                    "full endpoint URL.",
        json_schema_extra={"ui:type": "string"})
    raas_reports: Optional[str] = Field(
        None, title="RaaS Reports",
        description="Optional. One custom report per line: the report's web service URL "
                    "(.../ccx/service/customreport2/<tenant>/<owner>/<Report_Name>) or <owner>/<Report_Name>. "
                    "Query parameters other than format become default prompts. Each report becomes a table.",
        json_schema_extra={"ui:type": "textarea"})
    data_sources: Optional[str] = Field(
        None, title="WQL Data Sources",
        description="Optional comma-separated WQL data source aliases to index (e.g. allWorkers, "
                    "allSupervisoryOrganizations). Empty indexes a curated HCM/Financials set.",
        json_schema_extra={"ui:type": "textarea"})
    discover_all: bool = Field(
        False, title="Discover All Data Sources",
        description="Index every WQL data source the integration user can see instead of the curated set. "
                    "Large tenants expose hundreds.",
        json_schema_extra={"ui:type": "boolean"})
    oauth_authorize_url: Optional[str] = Field(
        None, title="Authorization Endpoint (per-user sign-in)",
        description="Optional. The Authorization Endpoint shown for the sign-in API client in View API Clients "
                    "(https://<ui-host>/<tenant>/authorize). Defaults to <host>/<tenant>/authorize.",
        json_schema_extra={"ui:type": "string"})
    verify_ssl: bool = Field(
        True, title="Verify SSL",
        description="Verify the server TLS certificate. Disable only for internal CAs the backend host does not trust.",
        json_schema_extra={"ui:type": "boolean"})


# Sage Intacct
class SageIntacctOAuthCredentials(BaseModel):
    """REST API client (Sage developer console) using the client-credentials
    grant as a Web Services user."""
    client_id: str = Field(..., title="Client ID",
                           description="Client ID of the REST API application from the Sage Intacct developer console.",
                           json_schema_extra={"ui:type": "string"})
    client_secret: str = Field(..., title="Client Secret", description="",
                               json_schema_extra={"ui:type": "password"})
    user_id: str = Field(
        ..., title="Web Services User ID",
        description="A Web Services user in the company (Company > Admin > Web Services users). Queries run "
                    "with this user's role permissions.",
        json_schema_extra={"ui:type": "string"})


class SageIntacctSenderCredentials(BaseModel):
    """XML Web Services: sender credentials (developer licence) plus a Web
    Services user's company credentials."""
    sender_id: str = Field(
        ..., title="Web Services Sender ID",
        description="Sender ID from the Web Services developer licence. The company must authorise it "
                    "(Company > Setup > Company > Security > Web Services authorizations).",
        json_schema_extra={"ui:type": "string"})
    sender_password: str = Field(..., title="Sender Password", description="",
                                 json_schema_extra={"ui:type": "password"})
    user_id: str = Field(..., title="Web Services User ID",
                         description="A Web Services-only user in the company.",
                         json_schema_extra={"ui:type": "string"})
    user_password: str = Field(..., title="User Password", description="",
                               json_schema_extra={"ui:type": "password"})


class SageIntacctConfig(BaseModel):
    company_id: str = Field(..., title="Company ID",
                            description="The Sage Intacct company ID you sign in with.",
                            json_schema_extra={"ui:type": "string"})
    entity_id: Optional[str] = Field(
        None, title="Entity ID",
        description="Optional. In a multi-entity company, read one entity (e.g. US). Empty reads at the top level.",
        json_schema_extra={"ui:type": "string"})
    objects: Optional[str] = Field(
        None, title="Objects",
        description="Optional comma-separated objects to index (REST: accounts-payable/bill; XML: APBILL). "
                    "Empty indexes the core ledger, payables, receivables and dimension objects.",
        json_schema_extra={"ui:type": "textarea"})
    discover_all: bool = Field(
        False, title="Discover All Objects",
        description="Index every object the user can read, including custom objects. Companies expose hundreds.",
        json_schema_extra={"ui:type": "boolean"})
    max_concurrent: int = Field(
        4, ge=1, le=20, title="Max Concurrent Requests",
        description="Requests sent to the company at once. Keep it below your performance tier's concurrency "
                    "limit; Sage Intacct throttles beyond it.",
        json_schema_extra={"ui:type": "number"})
    api_url: str = Field(
        "https://api.intacct.com/ia/api/v1", title="REST API URL",
        description="Advanced. The REST API base URL.",
        json_schema_extra={"ui:type": "string"})
    xml_gateway_url: str = Field(
        "https://api.intacct.com/ia/xml/xmlgw.phtml", title="XML Gateway URL",
        description="Advanced. The XML Web Services gateway URL.",
        json_schema_extra={"ui:type": "string"})


class OAuthDelegatedCredentials(BaseModel):
    """No user input needed. The OAuth authorization code flow populates tokens automatically."""
    pass


# Power BI
class PowerBICredentials(BaseModel):
    tenant_id: str = Field(
        ...,
        title="Tenant ID",
        description="Azure AD Tenant ID (Directory ID)",
        json_schema_extra={"ui:type": "string"}
    )
    client_id: str = Field(
        ...,
        title="Client ID",
        description="Azure AD App Registration Client ID",
        json_schema_extra={"ui:type": "string"}
    )
    client_secret: str = Field(
        ...,
        title="Client Secret",
        description="Azure AD App Registration Secret",
        json_schema_extra={"ui:type": "password"}
    )
    oauth_client_id: Optional[str] = Field(
        None,
        title="OAuth Client ID",
        description="App Registration Client ID for user sign-in (authorization code flow). If blank, falls back to Client ID above.",
        json_schema_extra={"ui:type": "string"}
    )
    oauth_client_secret: Optional[str] = Field(
        None,
        title="OAuth Client Secret",
        description="App Registration Secret for user sign-in. If blank, falls back to Client Secret above.",
        json_schema_extra={"ui:type": "password"}
    )


class PowerBIConfig(BaseModel):
    """Auto-discovers workspaces and datasets the service principal has access to."""
    workspaces: Optional[str] = Field(
        None,
        title="Workspaces",
        description="Optional workspace name(s) or ID(s), comma-separated. If empty, all accessible workspaces will be discovered.",
        json_schema_extra={"ui:type": "string"}
    )


# Power BI Report Server (on-prem)
class PowerBIReportServerCredentials(BaseModel):
    username: str = Field(
        ...,
        title="Username",
        description="Windows username. May include domain prefix (e.g. DOMAIN\\user) or be a local machine user.",
        json_schema_extra={"ui:type": "string"}
    )
    password: str = Field(
        ...,
        title="Password",
        description="Windows password",
        json_schema_extra={"ui:type": "password"}
    )
    domain: Optional[str] = Field(
        None,
        title="Domain",
        description="Optional Windows domain (workgroup or AD). If omitted and username doesn't contain a domain, NTLM uses the local machine.",
        json_schema_extra={"ui:type": "string"}
    )


class PowerBIReportServerConfig(BaseModel):
    server_url: str = Field(
        ...,
        title="Server URL",
        description="Base URL of the Power BI Report Server, e.g. http://pbi.example.com or http://pbi.example.com/Reports",
        json_schema_extra={"ui:type": "string"}
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description="Verify TLS certificate (disable only for self-signed test servers).",
        json_schema_extra={"ui:type": "boolean"}
    )
    ca_bundle_path: Optional[str] = Field(
        None,
        title="CA Bundle Path",
        description="Optional path to a custom CA bundle for internal certificates.",
        json_schema_extra={"ui:type": "string"}
    )


# Microsoft Fabric
class MSFabricCredentials(BaseModel):
    tenant_id: str = Field(
        ...,
        title="Tenant ID",
        description="Azure AD Tenant ID (Directory ID)",
        json_schema_extra={"ui:type": "string"}
    )
    client_id: str = Field(
        ...,
        title="Client ID",
        description="Azure AD App Registration Client ID",
        json_schema_extra={"ui:type": "string"}
    )
    client_secret: str = Field(
        ...,
        title="Client Secret",
        description="Azure AD App Registration Secret",
        json_schema_extra={"ui:type": "password"}
    )
    oauth_client_id: Optional[str] = Field(
        None,
        title="OAuth Client ID",
        description="App Registration Client ID for user sign-in (authorization code flow). If blank, falls back to Client ID above.",
        json_schema_extra={"ui:type": "string"}
    )
    oauth_client_secret: Optional[str] = Field(
        None,
        title="OAuth Client Secret",
        description="App Registration Secret for user sign-in. If blank, falls back to Client Secret above.",
        json_schema_extra={"ui:type": "password"}
    )


class MSFabricConfig(BaseModel):
    server_hostname: str = Field(
        ...,
        title="Server Hostname",
        description="Fabric SQL endpoint (e.g., abc123.datawarehouse.fabric.microsoft.com)",
        json_schema_extra={"ui:type": "string"}
    )
    database: str = Field(
        ...,
        title="Database",
        description="Warehouse or Lakehouse name",
        json_schema_extra={"ui:type": "string"}
    )
    schema: Optional[str] = Field(
        None,
        title="Schema",
        description="Optional schema or comma-separated list of schemas. If empty, all schemas will be discovered.",
        json_schema_extra={"ui:type": "string"}
    )


# SharePoint (Microsoft Graph)
class SharePointCredentials(BaseModel):
    tenant_id: str = Field(
        ...,
        title="Tenant ID",
        description="Azure AD Tenant ID (Directory ID)",
        json_schema_extra={"ui:type": "string"}
    )
    client_id: str = Field(
        ...,
        title="Client ID",
        description="Azure AD App Registration Client ID (used for OAuth authorization code flow with users)",
        json_schema_extra={"ui:type": "string"}
    )
    client_secret: str = Field(
        ...,
        title="Client Secret",
        description="Azure AD App Registration Secret",
        json_schema_extra={"ui:type": "password"}
    )
    oauth_client_id: Optional[str] = Field(
        None,
        title="OAuth Client ID (override)",
        description="Optional separate App Registration Client ID for user sign-in. Falls back to Client ID above.",
        json_schema_extra={"ui:type": "string"}
    )
    oauth_client_secret: Optional[str] = Field(
        None,
        title="OAuth Client Secret (override)",
        description="Optional separate App Registration Secret for user sign-in. Falls back to Client Secret above.",
        json_schema_extra={"ui:type": "password"}
    )


class SharePointConfig(BaseModel):
    site_url: str = Field(
        ...,
        title="Site URL",
        description="Full SharePoint site URL, e.g. https://contoso.sharepoint.com/sites/Finance",
        json_schema_extra={"ui:type": "string"}
    )
    drive_name: Optional[str] = Field(
        "*",
        title="Document Library",
        description=(
            "Document library (drive) to index. Use '*' for ALL libraries on the "
            "site — listed paths are then prefixed with the library name "
            "(e.g. 'Policies/2026/handbook.pdf'). Name a single library to "
            "restrict the connection to it, or leave blank for the site's "
            "default Documents library only."
        ),
        json_schema_extra={"ui:type": "string"}
    )
    folder_path: Optional[str] = Field(
        None,
        title="Folder Path",
        description=(
            "Optional folder path within the library to scope the connection "
            "(e.g. 'Reports/2025'). The efficient server-side base; leave blank "
            "for the root. With '*' it is applied inside each library, and "
            "libraries that do not contain it are skipped."
        ),
        json_schema_extra={"ui:type": "string"}
    )
    include_globs: Optional[str] = Field(
        None,
        title="Include Patterns (globs)",
        description=(
            "Glob patterns relative to the folder above — the connection's scope. "
            "When set, ONLY matching files are visible AND readable; access to "
            "anything else is denied. Filter by subfolder AND type here: "
            "'Reports/**/*.xlsx' (Excel under Reports), '**/*.pdf' (all PDFs), "
            "'2025/**' (everything under 2025). Comma-separated; '**' crosses "
            "subfolders, '*' is one segment. Leave blank to allow the whole folder."
        ),
        json_schema_extra={"ui:type": "string"}
    )
    allowed_extensions: Optional[str] = Field(
        None,
        title="Allowed Extensions (legacy)",
        description="Deprecated — use Include Patterns with '**/*.ext'. Kept for back-compatibility.",
        json_schema_extra={"ui:type": "string", "ui:hidden": True}
    )
    recursive: bool = Field(
        False,
        title="Include Subfolders",
        description="Recursively enumerate subfolders. Leave off for flatter, faster catalogs.",
        json_schema_extra={"ui:type": "boolean"}
    )
    index_mode: str = Field(
        "metadata",
        title="Indexing",
        description=(
            "How much to cache from the library. 'none' → nothing cached; the "
            "agent lists and reads live every time (best for very large or "
            "volatile libraries). 'metadata' → cache the file list on a "
            "schedule. Reads are always live regardless."
        ),
        json_schema_extra={
            "ui:type": "select",
            "enum": ["none", "metadata"],
            "ui:enumLabels": {
                "none": "None (live only)",
                "metadata": "File list",
            },
        },
    )
    max_catalog_objects: int = Field(
        5000,
        title="Max Files",
        description=(
            "Safety cap on how many files are enumerated into the catalog. A "
            "library with more than this is truncated — scope it with the folder "
            "path or include patterns instead of raising this."
        ),
        json_schema_extra={"ui:type": "number"},
    )
    walk_concurrency: int = Field(
        4,
        ge=1,
        le=16,
        title="Parallel Graph Requests",
        description=(
            "Folders listed in parallel while browsing sub-folders. Microsoft "
            "throttles per app registration, so lower this (1-2) if the tenant "
            "reports HTTP 429 / 'rate limit' errors; raise it only for small, "
            "fast libraries. Full-library indexing uses Graph's delta feed and "
            "is not affected."
        ),
        json_schema_extra={"ui:type": "number"},
    )


# SharePoint Server uses Windows auth with modern REST or legacy SOAP APIs.
class SharePointOnpremConfig(SharePointConfig):
    drive_name: Optional[str] = Field(
        "*", title="Document Library",
        description="Document library name, or * for all visible libraries. Blank selects the default library in Modern REST mode only.",
        json_schema_extra={"ui:type": "string", "ui:descriptionKey": "data.sharepointApi.libraryDescription"},
    )
    # Graph-only tuning is inherited for stored-config compatibility, but unused.
    walk_concurrency: int = Field(4, ge=1, le=16, json_schema_extra={"ui:hidden": True})
    api_mode: Literal["modern", "2010"] = Field(
        "modern", title="SharePoint API",
        description="SharePoint 2010 uses legacy services; live search matches filenames only. Enter a library name or *; do not leave the library blank.",
        json_schema_extra={"ui:type": "select", "ui:order": -1, "ui:titleKey": "data.sharepointApi.title",
                           "ui:descriptionKey": "data.sharepointApi.description",
                           "ui:enumLabels": {"modern": "Modern REST", "2010": "SharePoint 2010"},
                           "ui:enumLabelKeys": {"modern": "data.sharepointApi.modern", "2010": "data.sharepointApi.legacy"}},
    )

    @model_validator(mode="after")
    def legacy_library_required(self):
        if self.drive_name is not None:
            self.drive_name = self.drive_name.strip()
        if self.api_mode == "2010" and not (self.drive_name or "").strip():
            raise ValueError("SharePoint 2010 requires a document library name or * for all libraries.")
        return self

    site_url: str = Field(..., title="Site URL", description="SharePoint Server site URL, including /sites/name. Not the Central Administration URL.", json_schema_extra={"ui:type": "string"})
    allow_http: bool = Field(False, title="Allow HTTP (test labs only)", description="Allow unencrypted HTTP for an isolated lab. Use HTTPS with a trusted certificate for customer deployments.", json_schema_extra={"ui:type": "boolean"})
    verify_ssl: bool = Field(True, title="Verify SSL",
        description=("Verify the server TLS certificate. Disable only for internal CAs the backend host does not trust; "
                     "prefer adding the CA to the deployment trust store, since with this off the Windows sign-in "
                     "goes to a server whose identity is not checked."),
        json_schema_extra={"ui:type": "boolean"})
    max_file_size_mb: int = Field(50, ge=1, le=250, title="Max file size (MB)", description="Reject oversized downloads before parsing; files are never silently truncated.", json_schema_extra={"ui:type": "number"})
    max_catalog_objects: int = Field(5000, ge=1, le=50000, title="Max Files", json_schema_extra={"ui:type": "number"})
    index_mode: str = Field(
        "metadata",
        title="Indexing",
        description=(
            "How much to cache from the library. 'none' → nothing cached; the "
            "agent lists and reads live every time. 'metadata' → cache the file "
            "list on a schedule. 'content' → also extract keywords from "
            "PDF/Word/PowerPoint/Excel/CSV/text/email (.eml/.msg) files so "
            "search_files can find files by topic without crawling the "
            "library; unchanged files are "
            "not downloaded again on later runs. The keyword catalog is only "
            "used for service-account (system) connections; per-user "
            "connections always search live. Reads are always live regardless."
        ),
        json_schema_extra={
            "ui:type": "select",
            "enum": ["none", "metadata", "content"],
            "ui:enumLabels": {
                "none": "None (live only)",
                "metadata": "File list",
                "content": "Contents (searchable)",
            },
        },
    )


class SharePointOnpremNtlmCredentials(BaseModel):
    username: str = Field(..., min_length=1, title="Domain username", description="DOMAIN\\username or user@domain. Use a read-only account scoped to the intended libraries.", json_schema_extra={"ui:type": "string"})
    password: str = Field(..., min_length=1, title="Password", json_schema_extra={"ui:type": "password"})


class SharePointOnpremKerberosCredentials(BaseModel):
    kerberos: bool = Field(True, json_schema_extra={"ui:hidden": True})
    principal: Optional[str] = Field(None, title="Service principal", description="Optional service-account UPN. Administrators must mount krb5.conf and the client keytab (KRB5_CLIENT_KTNAME), or provide a ticket cache. This authenticates as the service account, not as the signed-in BOW user.", json_schema_extra={"ui:type": "string"})

    @model_validator(mode="after")
    def require_kerberos(self):
        if not self.kerberos:
            raise ValueError("Kerberos must be enabled for this authentication variant.")
        return self


# SharePoint Server lists — read-only tables over the on-premises REST API.
class SharePointOnpremListsConfig(BaseModel):
    site_url: str = Field(
        ..., title="Site URL",
        description="SharePoint Server site URL, including /sites/name (e.g. https://sharepoint.example.com/sites/finance). Not the Central Administration URL.",
        json_schema_extra={"ui:type": "string"},
    )
    lists: Optional[str] = Field(
        "*", title="Lists",
        description=(
            "Lists to expose as tables: '*' (default) for every list on the site, or a "
            "comma-separated set of list names (e.g. 'Expenses, Vendors'). Document "
            "libraries are never included — use SharePoint Server (on-prem) for those."
        ),
        json_schema_extra={"ui:type": "string"},
    )
    include_hidden: bool = Field(
        False, title="Include Hidden Lists",
        description="Also expose lists SharePoint marks as hidden (site plumbing). Usually off.",
        json_schema_extra={"ui:type": "boolean"},
    )
    max_items: int = Field(
        20000, ge=1, le=100000, title="Max items per query",
        description=(
            "How many list items one query may read. SharePoint Server cannot filter "
            "unindexed columns on lists over 5,000 items, so filters run after reading; "
            "on a larger list, a filtered query covers this many items and says so."
        ),
        json_schema_extra={"ui:type": "number"},
    )
    allow_http: bool = Field(
        False, title="Allow HTTP (test labs only)",
        description="Allow unencrypted HTTP for an isolated lab. Use HTTPS with a trusted certificate for customer deployments.",
        json_schema_extra={"ui:type": "boolean"},
    )
    verify_ssl: bool = Field(True, title="Verify SSL",
        description=("Verify the server TLS certificate. Disable only for internal CAs the backend host does not trust; "
                     "prefer adding the CA to the deployment trust store, since with this off the Windows sign-in "
                     "goes to a server whose identity is not checked."),
        json_schema_extra={"ui:type": "boolean"})

    @field_validator("site_url")
    @classmethod
    def _site_url(cls, value: str) -> str:
        value = (value or "").strip().rstrip("/")
        if not value.lower().startswith(("https://", "http://")):
            raise ValueError("Site URL must start with https://")
        return value


# Exchange Server (on-premises) mail — read-only, over Exchange Web Services.
# Search index of a mailbox (Outlook Mail, Exchange Server). Off by default:
# mail is then listed, searched and read live.
def _mail_index_field(scope: str, description_key: str):
    return Field(
        "none",
        title="Search index",
        description=(
            f"What BOW keeps a searchable copy of, for {scope}. "
            "'None' searches the mail server live every time. "
            "'Emails' indexes every message's subject, sender, recipients and text. "
            "'Emails and attachments' also indexes the text inside attached files "
            "(PDF, Word, Excel, PowerPoint, text), so a question can be answered from a file "
            "someone sent. The index is shared by everyone who uses this connection."
        ),
        json_schema_extra={
            "ui:type": "select",
            "ui:integration": True,
            "enum": ["none", "emails", "attachments"],
            "ui:enumLabels": {
                "none": "None (live only)",
                "emails": "Emails",
                "attachments": "Emails and attachments",
            },
            "ui:titleKey": "data.mailIndex.indexTitle",
            "ui:descriptionKey": description_key,
            "ui:enumLabelKeys": {
                "none": "data.mailIndex.none",
                "emails": "data.mailIndex.emails",
                "attachments": "data.mailIndex.attachments",
            },
        },
    )


def _mail_lookback_field():
    return Field(
        365, ge=1, le=3650,
        title="Index mail from the last (days)",
        description="How far back the search index goes. Older mail stays reachable through live search.",
        json_schema_extra={
            "ui:type": "number", "ui:integration": True,
            "ui:titleKey": "data.mailIndex.lookbackTitle",
            "ui:descriptionKey": "data.mailIndex.lookbackDescription",
        },
    )


def _mail_folders_field():
    return Field(
        None,
        title="Folders to index",
        description=(
            "Optional. Folder paths to index, separated by commas, e.g. Inbox, Inbox/Orders. "
            "Subfolders are included. Leave empty for the whole mailbox. Deleted Items, Junk, "
            "Drafts and Outbox are never indexed."
        ),
        json_schema_extra={
            "ui:type": "string", "ui:integration": True,
            "ui:titleKey": "data.mailIndex.foldersTitle",
            "ui:descriptionKey": "data.mailIndex.foldersDescription",
        },
    )


def _check_mail_index(value):
    from app.data_sources.clients.mail_index import MAIL_INDEX_MODES
    mode = str(value or "none").strip().lower()
    if mode not in MAIL_INDEX_MODES:
        raise ValueError("Search index must be one of: none, emails, attachments.")
    return mode


class ExchangeOnpremConfig(BaseModel):
    ews_url: str = Field(
        ...,
        title="Exchange server URL",
        description=(
            "Address of your Exchange server, e.g. https://mail.example.com. "
            "The Exchange Web Services path (/EWS/Exchange.asmx) is added when you leave it out."
        ),
        json_schema_extra={"ui:type": "string", "ui:titleKey": "data.exchangeOnprem.urlTitle",
                           "ui:descriptionKey": "data.exchangeOnprem.urlDescription"},
    )
    shared_mailboxes: Optional[str] = Field(
        None,
        title="Shared mailboxes",
        description=(
            "Optional. Addresses of shared or team mailboxes to include, separated by commas, "
            "e.g. support@example.com, sales@example.com. Exchange decides who may open each one: "
            "people only see the mailboxes their account already has access to."
        ),
        json_schema_extra={"ui:type": "string", "ui:titleKey": "data.exchangeOnprem.sharedTitle",
                           "ui:descriptionKey": "data.exchangeOnprem.sharedDescription"},
    )
    include_own_mailbox: bool = Field(
        True,
        title="Include the account's own mailbox",
        description=(
            "Turn off when signing in with a service account whose own mailbox is not relevant. "
            "The first shared mailbox then becomes the default."
        ),
        json_schema_extra={"ui:type": "boolean", "ui:titleKey": "data.exchangeOnprem.ownTitle",
                           "ui:descriptionKey": "data.exchangeOnprem.ownDescription"},
    )
    mail_index: str = _mail_index_field(
        "the shared mailboxes listed above (and the account's own mailbox when the "
        "connection signs in with one service account)",
        "data.mailIndex.indexDescriptionExchange",
    )
    index_lookback_days: int = _mail_lookback_field()
    index_folders: Optional[str] = _mail_folders_field()
    allow_http: bool = Field(False, title="Allow HTTP (test labs only)", description="Allow unencrypted HTTP for an isolated lab. Use HTTPS with a trusted certificate for customer deployments.", json_schema_extra={"ui:type": "boolean"})
    verify_ssl: bool = Field(True, title="Verify SSL",
        description=("Verify the server TLS certificate. Disable only for internal CAs the backend host does not trust; "
                     "prefer adding the CA to the deployment trust store, since with this off the Windows sign-in "
                     "goes to a server whose identity is not checked."),
        json_schema_extra={"ui:type": "boolean"})

    _mail_index_value = field_validator("mail_index", mode="before")(lambda cls, v: _check_mail_index(v))

    @model_validator(mode="after")
    def check_mailboxes(self):
        from app.data_sources.clients.exchange_onprem_client import normalize_ews_url, parse_shared_mailboxes
        normalize_ews_url(self.ews_url, self.allow_http)
        if not parse_shared_mailboxes(self.shared_mailboxes) and not self.include_own_mailbox:
            raise ValueError("List at least one shared mailbox, or include the account's own mailbox.")
        return self


class ExchangeOnpremNtlmCredentials(BaseModel):
    username: str = Field(..., min_length=1, title="Domain username", description="DOMAIN\\username or user@domain. Mail is read with this account's own permissions.", json_schema_extra={"ui:type": "string"})
    password: str = Field(..., min_length=1, title="Password", json_schema_extra={"ui:type": "password"})


class ExchangeOnpremKerberosCredentials(BaseModel):
    kerberos: bool = Field(True, json_schema_extra={"ui:hidden": True})
    principal: Optional[str] = Field(None, title="Service principal", description="Optional service-account UPN. Administrators must mount krb5.conf and the client keytab (KRB5_CLIENT_KTNAME), or provide a ticket cache. This authenticates as the service account, not as the signed-in BOW user.", json_schema_extra={"ui:type": "string"})

    @model_validator(mode="after")
    def require_kerberos(self):
        if not self.kerberos:
            raise ValueError("Kerberos must be enabled for this authentication variant.")
        return self


# OpenText Documentum (Documentum REST Services, read-only file connector).
class DocumentumConfig(BaseModel):
    rest_url: str = Field(
        ...,
        title="REST Services URL",
        description="Documentum REST Services base URL, e.g. https://dctm.example.com/dctm-rest (also accepts a D2 REST root).",
        json_schema_extra={"ui:type": "string"},
    )
    repository: str = Field(
        ...,
        title="Repository",
        description="Repository (docbase) name, e.g. corp_docs. One connection reads one repository.",
        json_schema_extra={"ui:type": "string"},
    )
    root_path: str = Field(
        "/",
        title="Root Folder",
        description=(
            "Cabinet or folder path that bounds this connection, e.g. /Finance/Reports. "
            "Everything outside it is invisible and unreadable. Use '/' for every cabinet the identity can see."
        ),
        json_schema_extra={"ui:type": "string"},
    )
    include_globs: Optional[str] = Field(
        None,
        title="Include Patterns (globs)",
        description=(
            "Glob patterns relative to the root folder — the connection's scope. When set, ONLY matching "
            "documents are visible AND readable. '2026/**/*.pdf' (PDFs under 2026), '**/*.xlsx' (all Excel "
            "files). Comma-separated; '**' crosses subfolders, '*' is one segment. Leave blank to allow the whole root."
        ),
        json_schema_extra={"ui:type": "string"},
    )
    object_types: Optional[str] = Field(
        None,
        title="Object Types",
        description=(
            "Comma-separated Documentum document types to expose (e.g. 'bow_invoice, dm_document'). "
            "Leave blank (or include dm_document) for every document type."
        ),
        json_schema_extra={"ui:type": "string"},
    )
    recursive: bool = Field(
        True,
        title="Include Subfolders",
        description="Recursively enumerate subfolders when listing and indexing.",
        json_schema_extra={"ui:type": "boolean"},
    )
    index_mode: str = Field(
        "metadata",
        title="Indexing",
        description=(
            "How much to cache from the repository. 'none' → nothing cached; the agent lists and reads "
            "live every time. 'metadata' → cache the document list on a schedule. Reads are always live."
        ),
        json_schema_extra={
            "ui:type": "select",
            "enum": ["none", "metadata"],
            "ui:enumLabels": {"none": "None (live only)", "metadata": "Document list"},
        },
    )
    max_catalog_objects: int = Field(5000, ge=1, le=50000, title="Max Documents",
        description="Safety cap on how many documents are enumerated into the catalog. Narrow the root folder or include patterns instead of raising this.",
        json_schema_extra={"ui:type": "number"})
    max_file_size_mb: int = Field(50, ge=1, le=250, title="Max file size (MB)",
        description="Reject oversized downloads before parsing; files are never silently truncated.",
        json_schema_extra={"ui:type": "number"})
    allow_http: bool = Field(False, title="Allow HTTP (test labs only)",
        description="Allow unencrypted HTTP for an isolated lab. Use HTTPS with a trusted certificate for customer deployments.",
        json_schema_extra={"ui:type": "boolean"})


class DocumentumUserPassCredentials(BaseModel):
    """Repository (or OTDS-synchronized) username and password — HTTP Basic."""
    username: str = Field(..., min_length=1, title="Username",
        description="Documentum login name (user_login_name). For OTDS-backed repositories this is usually the UPN or userid@partition.",
        json_schema_extra={"ui:type": "string"})
    password: str = Field(..., min_length=1, title="Password", json_schema_extra={"ui:type": "password"})


class DocumentumOtdsClientCredentials(BaseModel):
    """A confidential OTDS OAuth client. Alone it acts as the client's service
    user (client-credentials grant); combined with the per-user impersonation
    overlay it mints tokens for each BOW user (RFC 8693 token exchange)."""
    otds_url: str = Field(..., title="OTDS URL",
        description="OpenText Directory Services base URL, e.g. https://otds.example.com (the /otdsws suffix is optional).",
        json_schema_extra={"ui:type": "string"})
    client_id: str = Field(..., min_length=1, title="OAuth client ID",
        description="Confidential OTDS OAuth client. Enable 'Allow impersonation' on it (and on the repository resource) for per-user access.",
        json_schema_extra={"ui:type": "string"})
    client_secret: str = Field(..., min_length=1, title="OAuth client secret", json_schema_extra={"ui:type": "password"})
    partition: Optional[str] = Field(None, title="OTDS partition",
        description="Partition the users live in (appended as userid@partition when a login has no '@'). Leave blank if logins already carry it.",
        json_schema_extra={"ui:type": "string"})


class DocumentumImpersonationCredentials(BaseModel):
    """Per-user identity for OTDS impersonation (overlay over the connection's
    OTDS client). Holds NO secret: the admin's OAuth client stays on the
    connection and Documentum evaluates every call with this user's ACLs."""
    documentum_login: str = Field(..., min_length=1, title="Documentum login",
        description="Your Documentum user (user_login_name), e.g. jane.doe@corp.example.com or jdoe@Corp. Usually your work email or UPN.",
        json_schema_extra={"ui:type": "string"})


class GatewayHeadersConfig(BaseModel):
    """Mixin for a connector that can sit behind an API gateway.

    The values are secrets kept in the config: stored encrypted, returned by
    the API as names only, opened by the client. ``app/data_sources/gateway_headers.py``
    has the rules and the steps to wire a connector.
    """
    gateway_headers: dict = Field(
        default={},
        title="Gateway headers",
        description=(
            "Headers an API gateway in front of the server requires on every request, "
            "such as an API key. Values are stored encrypted and never shown again."
        ),
        json_schema_extra={
            "ui:type": "secret_keyvalue", "ui:advanced": True, "ui:order": 90,
            "ui:titleKey": "data.gatewayHeaders.title", "ui:descriptionKey": "data.gatewayHeaders.description",
        },
    )


# KMS Lighthouse (knowledge articles and decision-tree scenarios, read-only file connector).
class KmsLighthouseConfig(GatewayHeadersConfig):
    base_url: str = Field(
        ...,
        title="KMS Lighthouse URL",
        description="Tenant base URL, e.g. https://example.lighthouse-cloud.com (the API prefix may be included).",
        json_schema_extra={"ui:type": "string"},
    )
    api_prefix: str = Field(
        "/kms/lh/api",
        title="API path prefix",
        description="Path of the KMS public API under the base URL. Change it only if your tenant serves the API elsewhere.",
        json_schema_extra={"ui:type": "string"},
    )
    layout_id: Optional[int] = Field(
        None, ge=1, title="Layout ID",
        description="Optional KMS layout that search is limited to. Leave blank to search every layout the identity can see.",
        json_schema_extra={"ui:type": "number"},
    )
    root_folder_id: Optional[int] = Field(
        None, ge=0, title="Root folder ID",
        description=(
            "Optional KMS folder that browsing starts from. It limits browsing only: search and reads "
            "cover everything the identity can see in KMS."
        ),
        json_schema_extra={"ui:type": "number"},
    )
    include_offline: bool = Field(
        False, title="Include offline content",
        description="Also show articles and scenarios that are not Online (drafts, offline). Off by default.",
        json_schema_extra={"ui:type": "boolean"},
    )
    max_results: int = Field(
        200, ge=1, le=1000, title="Max results",
        description="Upper bound on articles and scenarios returned by one search or listing.",
        json_schema_extra={"ui:type": "number"},
    )
    allow_http: bool = Field(False, title="Allow HTTP (test labs only)",
        description="Allow unencrypted HTTP for an isolated lab. Use HTTPS with a trusted certificate for customer deployments.",
        json_schema_extra={"ui:type": "boolean"})
    # --- Secret key sign-in only (``auth_type == "secret_key"``) ---
    token_placement: str = Field(
        "header", title="Send token as",
        description=(
            "Where the token KMS issues goes on later calls. Change it only if Test connection says KMS "
            "accepted the login but refused its session."
        ),
        json_schema_extra={
            "ui:type": "select", "enum": ["header", "url"],
            "ui:enumLabels": {"header": "Authorization header (Bearer)", "url": "URL parameter (token)"},
            "ui:showWhen": {"auth_type": "secret_key"},
        },
    )
    token_ttl_hours: int = Field(
        24, ge=1, le=720, title="Token lifetime (hours)",
        description=(
            "How long a person's KMS token is reused before BOW logs in again for them. "
            "If KMS refuses a token sooner, BOW logs in again once."
        ),
        json_schema_extra={"ui:type": "number", "ui:showWhen": {"auth_type": "secret_key"}},
    )
    # "none" keeps the connection live only (ADR-1). "metadata" caches, for each
    # person, the titles and folders they can see; only the secret key sign-in
    # offers it, and the client treats it as "none" for any other sign-in.
    index_mode: str = Field(
        "none", title="Indexing",
        description=(
            "How much of each person's KMS to cache. 'File list' caches the titles and folders that person "
            "can see; search and reads stay live."
        ),
        json_schema_extra={
            "ui:type": "select", "enum": ["none", "metadata"],
            "ui:enumLabels": {"none": "None (live only)", "metadata": "File list"},
            "ui:showWhen": {"auth_type": "secret_key"},
        },
    )
    catalog_build: str = Field(
        "first_use", title="Build each person's file list",
        description=(
            "'On first use' builds it when a person first uses the connection. 'In advance, every night' "
            "also logs in to KMS as each member in turn, with no one present."
        ),
        json_schema_extra={
            "ui:type": "select", "enum": ["first_use", "nightly"],
            "ui:enumLabels": {"first_use": "On first use", "nightly": "In advance, every night"},
            "ui:showWhen": {"auth_type": "secret_key"},
        },
    )
    max_catalog_objects: int = Field(
        5000, ge=1, le=100000, title="Max files per person",
        description="Upper bound on the articles and scenarios cached for one person. Larger trees are cut there.",
        json_schema_extra={"ui:type": "number", "ui:advanced": True, "ui:showWhen": {"auth_type": "secret_key"}},
    )

    @field_validator("index_mode")
    @classmethod
    def _known_index_mode(cls, value):
        if value not in ("none", "metadata"):
            raise ValueError("KMS Lighthouse connections index nothing (live only) or the file list.")
        return value

    @field_validator("token_placement")
    @classmethod
    def _known_token_placement(cls, value):
        if value not in ("header", "url"):
            raise ValueError("Send the token as the Authorization header or as a URL parameter.")
        return value

    @field_validator("catalog_build")
    @classmethod
    def _known_catalog_build(cls, value):
        if value not in ("first_use", "nightly"):
            raise ValueError("Build each person's file list on first use or every night.")
        return value


class KmsLighthouseUserPassCredentials(BaseModel):
    """A KMS Lighthouse login (username and password)."""
    # A validation error must not echo the rejected input (it may be the password).
    model_config = ConfigDict(hide_input_in_errors=True)

    username: str = Field(..., min_length=1, title="Username",
        description="KMS Lighthouse login name.", json_schema_extra={"ui:type": "string"})
    password: str = Field(..., min_length=1, title="Password",
        description=("This login relies on an undocumented KMS call that sends the password in the URL, where "
                     "KMS, a firewall or a proxy can log it. Use an API token when you can."),
        json_schema_extra={"ui:type": "password"})

    @field_validator("username", "password")
    @classmethod
    def _not_blank(cls, value):
        if not value.strip():
            raise ValueError("Enter a value, not only spaces.")
        return value

    @field_validator("username")
    @classmethod
    def _trim_username(cls, value):
        # A copied login name may carry stray spaces; the password is kept exactly as typed.
        return value.strip()


# Visible ASCII only: a token goes into an HTTP header as-is. Use fullmatch
# (\Z, not $: `$` also matches before a trailing newline).
KMS_TOKEN_RE = re.compile(r"\A[\x21-\x7e]+\Z")
KMS_TOKEN_FORMAT_MESSAGE = (
    "The KMS API token can contain only plain letters, digits and punctuation, with no spaces. "
    "Copy it again from KMS Lighthouse and paste it as plain text."
)


class KmsLighthouseSecretKeyCredentials(BaseModel):
    """The tenant's "API users" secret key: BOW signs each member in with it,
    by the member's own BOW login email (the hash login). One key for the whole
    organization; no member ever types a credential."""
    # A validation error must not echo the rejected key.
    model_config = ConfigDict(hide_input_in_errors=True)

    secret_key: str = Field(..., min_length=1, title="Secret key",
        description="From the KMS \"API users\" area. One key for the whole organization.",
        json_schema_extra={"ui:type": "password"})

    @field_validator("secret_key")
    @classmethod
    def _not_blank(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("Enter the KMS secret key.")
        return value


class KmsLighthouseTokenCredentials(BaseModel):
    """A pasted KMS Lighthouse API token, sent as a Bearer token."""
    # A validation error must not echo the rejected token.
    model_config = ConfigDict(hide_input_in_errors=True)

    api_token: str = Field(..., min_length=1, title="API token",
        description="KMS Lighthouse access token for this identity.", json_schema_extra={"ui:type": "password"})

    @field_validator("api_token")
    @classmethod
    def _plain_token(cls, value):
        value = value.strip()
        if not KMS_TOKEN_RE.fullmatch(value):
            raise ValueError(KMS_TOKEN_FORMAT_MESSAGE)
        return value


# Confluence Data Center / Server (on-prem wiki, read-only live file connector).
class ConfluenceDcConfig(BaseModel):
    base_url: str = Field(
        ...,
        title="Confluence URL",
        description=(
            "Your Confluence Data Center or Server address, including the context path if it has one, "
            "e.g. https://confluence.example.com or https://intranet.example.com/confluence."
        ),
        json_schema_extra={"ui:type": "string"},
    )
    spaces: Optional[str] = Field(
        None,
        title="Spaces",
        description=(
            "Optional comma-separated space keys to limit this connection to, e.g. ENG, HR. Search, browsing "
            "and reads never leave these spaces. Leave blank for every space the identity can see."
        ),
        json_schema_extra={"ui:type": "string"},
    )
    include_blogposts: bool = Field(
        True, title="Include blog posts",
        description="Also search and list blog posts, not only pages.",
        json_schema_extra={"ui:type": "boolean"},
    )
    max_results: int = Field(
        200, ge=1, le=1000, title="Max results",
        description="Upper bound on pages returned by one search or listing.",
        json_schema_extra={"ui:type": "number"},
    )
    allow_http: bool = Field(False, title="Allow HTTP (test labs only)",
        description="Allow unencrypted HTTP for an isolated lab. Use HTTPS with a trusted certificate for real deployments.",
        json_schema_extra={"ui:type": "boolean"})
    verify_ssl: bool = Field(True, title="Verify SSL",
        description="Verify the server TLS certificate. Disable only for internal CAs the backend host does not trust.",
        json_schema_extra={"ui:type": "boolean"})
    # No catalog (live only): keeps the index_mode consumers reporting "Live".
    index_mode: str = Field("none", title="Indexing", json_schema_extra={"ui:hidden": True})

    @field_validator("spaces")
    @classmethod
    def _space_keys(cls, value):
        if value is None or not str(value).strip():
            return None
        keys = [k for k in re.split(r"[,\s]+", str(value)) if k]
        if not all(re.fullmatch(r"~?[A-Za-z0-9_.@-]{1,255}", k) for k in keys):
            raise ValueError("Use space keys separated by commas, e.g. ENG, HR (the key from the space's URL).")
        return ", ".join(keys)

    @field_validator("index_mode")
    @classmethod
    def _live_only(cls, value):
        if value != "none":
            raise ValueError("Confluence connections are live only (no indexing).")
        return value


# Visible ASCII only: a token goes into an HTTP header as-is.
CONFLUENCE_TOKEN_RE = re.compile(r"\A[\x21-\x7e]+\Z")
CONFLUENCE_TOKEN_FORMAT_MESSAGE = (
    "The Confluence personal access token can contain only plain letters, digits and punctuation, with no "
    "spaces. Copy it again from Confluence (Profile > Personal Access Tokens) and paste it as plain text."
)


class ConfluenceDcTokenCredentials(BaseModel):
    """A Confluence Data Center personal access token (7.9+), sent as a Bearer token."""
    # A validation error must not echo the rejected token.
    model_config = ConfigDict(hide_input_in_errors=True)

    personal_access_token: str = Field(..., min_length=1, title="Personal access token",
        description="Create one in Confluence under Profile > Personal Access Tokens. It reads as that user.",
        json_schema_extra={"ui:type": "password"})

    @field_validator("personal_access_token")
    @classmethod
    def _plain_token(cls, value):
        value = value.strip()
        if not CONFLUENCE_TOKEN_RE.fullmatch(value):
            raise ValueError(CONFLUENCE_TOKEN_FORMAT_MESSAGE)
        return value


class ConfluenceDcUserPassCredentials(BaseModel):
    """A Confluence username and password, sent as HTTP Basic."""
    # A validation error must not echo the rejected input (it may be the password).
    model_config = ConfigDict(hide_input_in_errors=True)

    username: str = Field(..., min_length=1, title="Username",
        description="Confluence username.", json_schema_extra={"ui:type": "string"})
    password: str = Field(..., min_length=1, title="Password",
        description=("Confluence password. Sites that sign in through SSO usually refuse passwords on the API: "
                     "use a personal access token there."),
        json_schema_extra={"ui:type": "password"})

    @field_validator("username", "password")
    @classmethod
    def _not_blank(cls, value):
        if not value.strip():
            raise ValueError("Enter a value, not only spaces.")
        return value

    @field_validator("username")
    @classmethod
    def _trim_username(cls, value):
        return value.strip()


# Freshdesk (cloud help desk: tables, plus tools that read and act on one ticket).
FRESHDESK_TABLES = (
    "tickets", "conversations", "contacts", "companies", "agents", "groups", "products", "time_entries",
    "satisfaction_ratings", "survey_answers", "ticket_fields",
)


def freshdesk_subdomain(value) -> str:
    """``acme`` from what was typed: ``acme``, ``acme.freshdesk.com`` or any address of that account."""
    text = str(value or "").strip().lower()
    host = re.sub(r"^https?://", "", text).split("/", 1)[0]
    name = host.removesuffix(".freshdesk.com")
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", name):
        raise ValueError("Enter the Freshdesk subdomain: acme for acme.freshdesk.com. "
                         "A custom support address does not work with the Freshdesk API.")
    return name


class FreshdeskConfig(BaseModel):
    subdomain: str = Field(
        ...,
        title="Subdomain",
        description=("The first part of your Freshdesk address: acme for acme.freshdesk.com. Use this address even if "
                     "your help desk also has a custom one."),
        json_schema_extra={"ui:type": "string"},
    )
    tables: Optional[str] = Field(
        None,
        title="Tables",
        description=("Optional comma-separated subset of tables to expose. Leave blank for all: "
                     + ", ".join(FRESHDESK_TABLES) + "."),
        json_schema_extra={"ui:type": "string"},
    )
    max_rows: int = Field(
        5000, ge=1, le=30000, title="Max rows",
        description="Upper bound on rows one query returns. A result cut off here says so.",
        json_schema_extra={"ui:type": "number"},
    )

    @field_validator("subdomain")
    @classmethod
    def _subdomain(cls, value):
        return freshdesk_subdomain(value)

    @field_validator("tables")
    @classmethod
    def _tables(cls, value):
        names = [t.strip().lower() for t in re.split(r"[,\s]+", value or "") if t.strip()]
        unknown = [t for t in names if t not in FRESHDESK_TABLES]
        if unknown:
            raise ValueError(f"Unknown Freshdesk table(s): {', '.join(unknown)}.")
        return ", ".join(names) or None


class FreshdeskCredentials(BaseModel):
    """An agent's Freshdesk API key: it reads and acts as that agent."""
    model_config = ConfigDict(hide_input_in_errors=True)

    api_key: str = Field(..., min_length=1, title="API key",
        description="In Freshdesk: your profile picture > Profile settings > View API key. It reads and acts as you.",
        json_schema_extra={"ui:type": "password"})

    @field_validator("api_key")
    @classmethod
    def _plain_key(cls, value):
        value = value.strip()
        if not re.fullmatch(r"[!-9;-~]{8,200}", value):
            raise ValueError("Enter the API key exactly as Freshdesk shows it.")
        return value


# Jira Data Center / Server (on-prem issue tracker: tables + issues as documents, read-only, live).
JIRA_DC_TABLES = (
    "issues", "issue_changelog", "issue_comments", "worklogs", "issue_links", "attachments",
    "projects", "versions", "components", "boards", "sprints",
    "statuses", "priorities", "resolutions", "issue_types", "fields",
)


class JiraDcConfig(BaseModel):
    base_url: str = Field(
        ...,
        title="Jira URL",
        description=(
            "Your Jira Data Center or Server address, including the context path if it has one, "
            "e.g. https://jira.example.com or https://intranet.example.com/jira."
        ),
        json_schema_extra={"ui:type": "string"},
    )
    projects: Optional[str] = Field(
        None,
        title="Projects",
        description=(
            "Optional comma-separated project keys to limit this connection to, e.g. OPS, HR. Every query, "
            "search and read stays inside these projects. Leave blank for every project the identity can see."
        ),
        json_schema_extra={"ui:type": "string"},
    )
    tables: Optional[str] = Field(
        None,
        title="Tables",
        description=(
            "Optional comma-separated subset of tables to expose. Leave blank for all: "
            + ", ".join(JIRA_DC_TABLES) + "."
        ),
        json_schema_extra={"ui:type": "string"},
    )
    max_rows: int = Field(
        2000, ge=1, le=10000, title="Max rows",
        description="Upper bound on rows one query returns. Filter with JQL (a project and a date range) to stay under it.",
        json_schema_extra={"ui:type": "number"},
    )
    include_issue_documents: bool = Field(
        True, title="Read issues as documents",
        description="Let the agent search issues and read one issue (description, comments, links) as a document.",
        json_schema_extra={"ui:type": "boolean"},
    )
    allow_http: bool = Field(False, title="Allow HTTP (test labs only)",
        description="Allow unencrypted HTTP for an isolated lab. Use HTTPS with a trusted certificate for real deployments.",
        json_schema_extra={"ui:type": "boolean"})
    verify_ssl: bool = Field(True, title="Verify SSL",
        description="Verify the server TLS certificate. Disable only for internal CAs the backend host does not trust.",
        json_schema_extra={"ui:type": "boolean"})

    @field_validator("projects")
    @classmethod
    def _project_keys(cls, value):
        if value is None or not str(value).strip():
            return None
        keys = [k for k in re.split(r"[,\s]+", str(value)) if k]
        if not all(re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,254}", k) for k in keys):
            raise ValueError("Use project keys separated by commas, e.g. OPS, HR (the key in an issue key like OPS-123).")
        return ", ".join(k.upper() for k in keys)

    @field_validator("tables")
    @classmethod
    def _table_names(cls, value):
        if value is None or not str(value).strip():
            return None
        names = [t.strip().lower() for t in re.split(r"[,\s]+", str(value)) if t.strip()]
        unknown = [t for t in names if t not in JIRA_DC_TABLES]
        if unknown:
            raise ValueError("Unknown table(s): " + ", ".join(unknown) + ". Choose from: " + ", ".join(JIRA_DC_TABLES) + ".")
        return ", ".join(names)


JIRA_TOKEN_FORMAT_MESSAGE = (
    "The Jira personal access token can contain only plain letters, digits and punctuation, with no spaces. "
    "Copy it again from Jira (Profile > Personal Access Tokens) and paste it as plain text."
)


class JiraDcTokenCredentials(BaseModel):
    """A Jira Data Center personal access token (8.14+), sent as a Bearer token."""
    model_config = ConfigDict(hide_input_in_errors=True)

    personal_access_token: str = Field(..., min_length=1, title="Personal access token",
        description="Create one in Jira under Profile > Personal Access Tokens. It reads as that user.",
        json_schema_extra={"ui:type": "password"})

    @field_validator("personal_access_token")
    @classmethod
    def _plain_token(cls, value):
        value = value.strip()
        if not CONFLUENCE_TOKEN_RE.fullmatch(value):
            raise ValueError(JIRA_TOKEN_FORMAT_MESSAGE)
        return value


class JiraDcUserPassCredentials(BaseModel):
    """A Jira username and password, sent as HTTP Basic."""
    model_config = ConfigDict(hide_input_in_errors=True)

    username: str = Field(..., min_length=1, title="Username",
        description="Jira username.", json_schema_extra={"ui:type": "string"})
    password: str = Field(..., min_length=1, title="Password",
        description=("Jira password. Sites that sign in through SSO usually refuse passwords on the API: "
                     "use a personal access token there."),
        json_schema_extra={"ui:type": "password"})

    @field_validator("username", "password")
    @classmethod
    def _not_blank(cls, value):
        if not value.strip():
            raise ValueError("Enter a value, not only spaces.")
        return value

    @field_validator("username")
    @classmethod
    def _trim_username(cls, value):
        return value.strip()


# Siemens Teamcenter (PLM: business objects, BOM, where-used and change links as tables;
# attached documents as files; read-only, live, as the signed-in Teamcenter identity).
TEAMCENTER_SSO_CALLBACK_PATH = "/api/connections/teamcenter/sso/callback"


def _teamcenter_names(value, what):
    if value is None or not str(value).strip():
        return None
    names = [" ".join(n.split()) for n in str(value).split(",") if n.strip()]
    for n in names:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_ \-.]{0,127}", n):
            raise ValueError(f"Use {what} separated by commas, e.g. ItemRevision, ChangeNoticeRevision.")
    return ", ".join(dict.fromkeys(names))


class TeamcenterConfig(BaseModel):
    base_url: str = Field(
        ...,
        title="Teamcenter URL",
        description=(
            "The address of the Teamcenter web tier (or Active Workspace gateway) that clients use, including its "
            "context path, e.g. https://plm.example.com/tc."
        ),
        json_schema_extra={"ui:type": "string", "ui:order": 1},
    )
    object_types: Optional[str] = Field(
        "ItemRevision, ChangeRequestRevision, ChangeNoticeRevision, ProblemReportRevision",
        title="Object types",
        description=(
            "Comma-separated Teamcenter business object types to offer as tables, by internal name: your part and "
            "document revision types (e.g. A2_PartRevision) and the change types. Each becomes one table with its "
            "properties, including your site's custom ones."
        ),
        json_schema_extra={"ui:type": "string", "ui:order": 2},
    )
    revision_rule: str = Field(
        "Latest Working", title="Revision rule",
        description="The revision rule that configures BOMs unless a query names another, e.g. Latest Released.",
        json_schema_extra={"ui:type": "string", "ui:order": 3},
    )
    include_documents: bool = Field(
        True, title="Read attached documents",
        description="Let the agent search and read the documents attached to items (PDF, Office, text). CAD files are never read.",
        json_schema_extra={"ui:type": "boolean", "ui:order": 4},
    )
    sso_login_url: Optional[str] = Field(
        None, title="SSO login URL",
        description=(
            "For Teamcenter SSO (Entra ID or Active Directory through Teamcenter Security Services): the TcSS login "
            "service URL, ending in /weblogin/login_redirect, e.g. https://plm.example.com/tcssol/weblogin/login_redirect."
        ),
        json_schema_extra={"ui:type": "string", "ui:order": 5},
    )
    sso_app_id: Optional[str] = Field(
        None, title="SSO application ID",
        description=(
            "The application ID registered for Bag of Words in the TcSS Identity Service. Register it with the "
            "application root URL <your Bag of Words address>" + TEAMCENTER_SSO_CALLBACK_PATH + "."
        ),
        json_schema_extra={"ui:type": "string", "ui:order": 6},
    )
    saved_queries: Optional[str] = Field(
        "Item Revision..., General...", title="Saved queries",
        description="Saved queries used to find objects, tried in order; the first with a Type entry is used.",
        json_schema_extra={"ui:type": "string", "ui:advanced": True, "ui:order": 10},
    )
    dataset_query: Optional[str] = Field(
        "Dataset...", title="Document saved query",
        description="The saved query used to search documents by name.",
        json_schema_extra={"ui:type": "string", "ui:advanced": True, "ui:order": 11},
    )
    extra_properties: Optional[str] = Field(
        None, title="Extra properties",
        description="Comma-separated properties to add as columns beyond the standard and custom ones, e.g. fnd0InProcess.",
        json_schema_extra={"ui:type": "string", "ui:advanced": True, "ui:order": 12},
    )
    file_extensions: Optional[str] = Field(
        "pdf, docx, doc, xlsx, xls, pptx, ppt, txt, csv, rtf, md, html, xml, json", title="Document file types",
        description="File extensions the agent may read from attached documents.",
        json_schema_extra={"ui:type": "string", "ui:advanced": True, "ui:order": 13},
    )
    file_server_url: Optional[str] = Field(
        None, title="File server URL",
        description="The Teamcenter file server (FMS) address documents download from. Default: /fms on the Teamcenter host.",
        json_schema_extra={"ui:type": "string", "ui:advanced": True, "ui:order": 14},
    )
    tc_group: Optional[str] = Field(None, title="Group", description="Optional Teamcenter group to sign in with.",
        json_schema_extra={"ui:type": "string", "ui:advanced": True, "ui:order": 15})
    tc_role: Optional[str] = Field(None, title="Role", description="Optional Teamcenter role to sign in with.",
        json_schema_extra={"ui:type": "string", "ui:advanced": True, "ui:order": 16})
    max_rows: int = Field(
        2000, ge=1, le=10000, title="Max rows",
        description="Upper bound on rows one query returns.",
        json_schema_extra={"ui:type": "number", "ui:advanced": True, "ui:order": 17},
    )
    max_bom_depth: int = Field(
        10, ge=1, le=50, title="Max BOM depth", description="Deepest BOM level a query may expand.",
        json_schema_extra={"ui:type": "number", "ui:advanced": True, "ui:order": 18},
    )
    max_file_size_mb: int = Field(
        50, ge=1, le=250, title="Max document size (MB)", description="Largest document the agent may read.",
        json_schema_extra={"ui:type": "number", "ui:advanced": True, "ui:order": 19},
    )
    sso_app_id_param: Optional[str] = Field(
        None, title="SSO application ID parameter",
        description="The login URL parameter that carries the application ID. Default: appID.",
        json_schema_extra={"ui:type": "string", "ui:advanced": True, "ui:order": 20},
    )
    sso_token_param: Optional[str] = Field(
        None, title="SSO token parameter",
        description="The parameter TcSS returns the token in. Default: the first parameter whose name contains \"token\".",
        json_schema_extra={"ui:type": "string", "ui:advanced": True, "ui:order": 21},
    )
    sso_user_param: Optional[str] = Field(
        None, title="SSO user parameter",
        description="The parameter TcSS returns the Teamcenter user ID in. Default: the first whose name contains \"user\".",
        json_schema_extra={"ui:type": "string", "ui:advanced": True, "ui:order": 22},
    )
    allow_http: bool = Field(False, title="Allow HTTP (test labs only)",
        description="Allow unencrypted HTTP for an isolated lab. Use HTTPS with a trusted certificate for real deployments.",
        json_schema_extra={"ui:type": "boolean", "ui:advanced": True, "ui:order": 23})

    @field_validator("base_url")
    @classmethod
    def _url(cls, value):
        value = str(value or "").strip()
        if not re.match(r"^https?://[^\s/?#]+(/[^\s?#]*)?$", value):
            raise ValueError("Enter the Teamcenter web tier address, e.g. https://plm.example.com/tc.")
        return value.rstrip("/")

    @field_validator("sso_login_url", "file_server_url")
    @classmethod
    def _optional_url(cls, value):
        if value is None or not str(value).strip():
            return None
        value = str(value).strip()
        if not re.match(r"^https?://[^\s/?#]+(/[^\s#]*)?$", value):
            raise ValueError("Enter an HTTP(S) address.")
        return value

    @field_validator("object_types")
    @classmethod
    def _types(cls, value):
        return _teamcenter_names(value, "type names")

    @field_validator("saved_queries")
    @classmethod
    def _queries(cls, value):
        if value is None or not str(value).strip():
            return None
        return ", ".join(dict.fromkeys(" ".join(q.split()) for q in str(value).split(",") if q.strip()))

    @field_validator("extra_properties")
    @classmethod
    def _props(cls, value):
        if value is None or not str(value).strip():
            return None
        names = [n.strip() for n in str(value).split(",") if n.strip()]
        if not all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", n) for n in names):
            raise ValueError("Use property names separated by commas, e.g. a2_material, fnd0InProcess.")
        return ", ".join(dict.fromkeys(names))

    @field_validator("sso_app_id", "sso_app_id_param", "sso_token_param", "sso_user_param", "tc_group", "tc_role")
    @classmethod
    def _plain(cls, value):
        if value is None or not str(value).strip():
            return None
        value = str(value).strip()
        if not re.fullmatch(r"[A-Za-z0-9_.\- ]{1,128}", value):
            raise ValueError("Use letters, digits, spaces, '.', '-' or '_'.")
        return value

    @model_validator(mode="after")
    def _sso_pair(self):
        if bool(self.sso_login_url) != bool(self.sso_app_id):
            raise ValueError("Teamcenter SSO needs both the SSO login URL and the SSO application ID.")
        return self


class TeamcenterUserPassCredentials(BaseModel):
    """A Teamcenter user ID and password (Session login)."""
    model_config = ConfigDict(hide_input_in_errors=True)

    username: str = Field(..., min_length=1, title="User ID", description="Teamcenter user ID.",
        json_schema_extra={"ui:type": "string"})
    password: str = Field(..., min_length=1, title="Password",
        description="Teamcenter password. Sites that sign in only through Security Services refuse passwords: use SSO or Kerberos there.",
        json_schema_extra={"ui:type": "password"})

    @field_validator("username", "password")
    @classmethod
    def _not_blank(cls, value):
        if not value.strip():
            raise ValueError("Enter a value, not only spaces.")
        return value

    @field_validator("username")
    @classmethod
    def _trim(cls, value):
        return value.strip()


class TeamcenterKerberosCredentials(BaseModel):
    """BOW's own Kerberos identity, answering the TcSS login service's Windows integrated sign-in."""
    kerberos: bool = Field(True, json_schema_extra={"ui:hidden": True})
    principal: str | None = Field(
        None, title="Service principal",
        description=(
            "Optional service-account principal (svc_bow@CONTOSO.COM). Administrators mount krb5.conf and the client "
            "keytab (KRB5_CLIENT_KTNAME) on the BOW server. Needs the SSO login URL and application ID, and Windows "
            "integrated sign-in on the TcSS login service."
        ),
        json_schema_extra={"ui:type": "string"},
    )


class TeamcenterKerberosDelegatedCredentials(BaseModel):
    """Per-user Kerberos SSO via constrained delegation (S4U2Self + S4U2Proxy) to the TcSS login service."""
    use_kerberos: bool = Field(
        True, title="Use Kerberos SSO",
        description="Teamcenter is read under your own Active Directory identity via Kerberos Constrained Delegation.",
        json_schema_extra={"ui:type": "boolean"},
    )

    @model_validator(mode="after")
    def _kerberos_stays_on(self):
        if not self.use_kerberos:
            raise ValueError("Kerberos must remain enabled for this authentication method.")
        return self


class SolidworksPdmConfig(BaseModel):
    base_url: str = Field(
        ...,
        title="PDM Web API URL",
        description=(
            "The address of the SOLIDWORKS PDM Web API Server (PDM Professional 2024 or later), with its port or site "
            "path if it has one, e.g. https://pdm.example.com."
        ),
        json_schema_extra={"ui:type": "string", "ui:order": 1},
    )
    vault: str = Field(
        ..., min_length=1, max_length=128, title="Vault name",
        description="The file vault's name, exactly as it appears in SOLIDWORKS PDM.",
        json_schema_extra={"ui:type": "string", "ui:order": 2},
    )
    include_documents: bool = Field(
        True, title="Read files",
        description="Let the agent search and read the files in the vault: models, drawings, PDF, Office and text files.",
        json_schema_extra={"ui:type": "boolean", "ui:order": 3},
    )
    verify_ssl: bool = Field(
        True, title="Verify SSL",
        description=(
            "Verify the server TLS certificate. Disable only for internal CAs the backend host does not trust: "
            "the sign-in is then sent to a server that is not verified."
        ),
        json_schema_extra={"ui:type": "boolean", "ui:order": 4},
    )
    max_file_size_mb: int = Field(
        100, ge=1, le=500, title="Max file size (MB)",
        description="Files larger than this are not read.",
        json_schema_extra={"ui:type": "number", "ui:advanced": True, "ui:order": 10},
    )
    max_rows: int = Field(
        20000, ge=1, le=100000, title="Max rows per query",
        description="Upper bound on the rows one query returns. The agent is told when more matched.",
        json_schema_extra={"ui:type": "number", "ui:advanced": True, "ui:order": 11},
    )
    allow_http: bool = Field(
        False, title="Allow HTTP (test labs only)",
        description="Allow unencrypted HTTP for an isolated lab. Use HTTPS with a trusted certificate for real deployments.",
        json_schema_extra={"ui:type": "boolean", "ui:advanced": True, "ui:order": 12},
    )

    @field_validator("vault")
    @classmethod
    def _vault_name(cls, value):
        value = value.strip()
        if not value or value in (".", "..") or re.search(r"[/\\?#\x00-\x1f]", value):
            raise ValueError("Enter the vault name exactly as it appears in SOLIDWORKS PDM.")
        return value


class SolidworksPdmCredentials(BaseModel):
    """A SOLIDWORKS PDM vault user (the Web API's only sign-in)."""
    model_config = ConfigDict(hide_input_in_errors=True)

    username: str = Field(..., min_length=1, title="Username",
        description="SOLIDWORKS PDM username. PDM's folder and state permissions for this user apply.",
        json_schema_extra={"ui:type": "string"})
    password: str = Field(..., min_length=1, title="Password", description="SOLIDWORKS PDM password.",
        json_schema_extra={"ui:type": "password"})

    @field_validator("username", "password")
    @classmethod
    def _not_blank(cls, value):
        if not value.strip():
            raise ValueError("Enter a value, not only spaces.")
        return value

    @field_validator("username")
    @classmethod
    def _trim(cls, value):
        return value.strip()


# SharePoint Lists (Microsoft Graph — same auth as SharePoint, but surfaces
# the site's LISTS as queryable tables instead of its libraries as files).
# Microsoft Intune (Microsoft Graph, app-only). Tenant-wide device inventory is
# read with *application* permissions, so only the app registration is needed.
class IntuneCredentials(BaseModel):
    tenant_id: str = Field(
        ...,
        title="Tenant ID",
        description="Microsoft Entra tenant ID (Directory ID) that holds your Intune subscription.",
        json_schema_extra={"ui:type": "string"}
    )
    client_id: str = Field(
        ...,
        title="Client ID",
        description=(
            "Application (client) ID of an Entra app registration granted, with admin consent, "
            "the read-only Microsoft Graph application permissions "
            "DeviceManagementManagedDevices.Read.All, DeviceManagementConfiguration.Read.All, "
            "DeviceManagementApps.Read.All and DeviceManagementServiceConfig.Read.All. "
            "Tables whose permission is missing are simply left out."
        ),
        json_schema_extra={"ui:type": "string"}
    )
    client_secret: str = Field(
        ...,
        title="Client Secret",
        description="A client secret of that app registration.",
        json_schema_extra={"ui:type": "password"}
    )


class IntuneConfig(BaseModel):
    max_rows: int = Field(
        50000,
        ge=1,
        le=50000,
        title="Max Rows Per Query",
        description="Safety cap on how many records a single query may page through.",
        json_schema_extra={"ui:type": "number"},
    )


class SharePointListsCredentials(SharePointCredentials):
    """SharePoint Lists uses the same Microsoft Graph auth as SharePoint."""
    pass


class SharePointListsConfig(BaseModel):
    site_url: str = Field(
        ...,
        title="Site URL",
        description="Full SharePoint site URL, e.g. https://contoso.sharepoint.com/sites/Finance",
        json_schema_extra={"ui:type": "string"}
    )
    lists: Optional[str] = Field(
        "*",
        title="Lists",
        description=(
            "Lists to expose as tables. Use '*' (default) for ALL lists on the "
            "site, or a comma-separated set of list names to restrict the "
            "connection (e.g. 'Expenses 2025, Vendors'). Document libraries are "
            "never included — use the SharePoint (files) connector for those."
        ),
        json_schema_extra={"ui:type": "string"}
    )
    include_hidden: bool = Field(
        False,
        title="Include Hidden Lists",
        description="Also expose lists SharePoint marks as hidden (site plumbing). Usually off.",
        json_schema_extra={"ui:type": "boolean"}
    )
    max_items: int = Field(
        20000,
        title="Max Rows Per Query",
        description="Safety cap on how many list items a single query may fetch.",
        json_schema_extra={"ui:type": "number"},
    )


# OneDrive (Microsoft Graph — same auth as SharePoint, but exposed as an
# MCP-style tool-provider connection rather than a data source. No folder
# scope — each user accesses their entire OneDrive via per-user OAuth.)
class OneDriveCredentials(SharePointCredentials):
    """OneDrive uses the same Microsoft Graph auth as SharePoint."""
    pass


class OneDriveConfig(BaseModel):
    """OneDrive needs no admin-side *scope* configuration — each user's OAuth
    token determines what files are visible. The two knobs here bound what a
    per-user sync costs: a personal OneDrive is walked in full (recursive by
    default), so an unbounded catalog is a real risk on drives with tens of
    thousands of files."""

    index_mode: str = Field(
        "metadata",
        title="Indexing",
        description=(
            "How much of each user's OneDrive to cache after they sign in. "
            "'none' → nothing cached; files are listed and read live per "
            "request (fastest sign-in). 'metadata' → cache the file list so the "
            "agent can see the catalog without a live listing."
        ),
        json_schema_extra={
            "ui:type": "select",
            "enum": ["none", "metadata"],
            "ui:enumLabels": {
                "none": "None (live only)",
                "metadata": "File list",
            },
        },
    )
    max_catalog_objects: int = Field(
        5000,
        title="Max Files Per User",
        description=(
            "Safety cap on how many files are enumerated into one user's "
            "catalog. Drives with more than this are truncated."
        ),
        json_schema_extra={"ui:type": "number"},
    )
    walk_concurrency: int = Field(
        4,
        ge=1,
        le=16,
        title="Parallel Graph Requests",
        description=(
            "Folders listed in parallel while browsing sub-folders. Microsoft "
            "throttles per app registration, so lower this (1-2) if the tenant "
            "reports HTTP 429 / 'rate limit' errors; raise it only for small, "
            "fast libraries. Full-library indexing uses Graph's delta feed and "
            "is not affected."
        ),
        json_schema_extra={"ui:type": "number"},
    )


class OneNoteCredentials(BaseModel):
    """Entra app used for per-user sign-in.

    OneNote is delegated-only — Microsoft retired app-only access to it — so
    these credentials never read anyone's notebooks by themselves. They are the
    app registration the authorization-code flow runs against; each user's own
    token is what actually reads their pages. (SharePoint/OneDrive capture the
    same fields under their `service_principal` variant, which OneNote cannot
    offer, so they are collected here instead.)
    """

    tenant_id: str = Field(
        ...,
        title="Tenant ID",
        description="Microsoft Entra Directory (tenant) ID",
        json_schema_extra={"ui:type": "string"},
    )
    client_id: str = Field(
        ...,
        title="Client ID",
        description="Entra app registration Client ID used for user sign-in",
        json_schema_extra={"ui:type": "string"},
    )
    client_secret: str = Field(
        ...,
        title="Client Secret",
        description=(
            "Entra app registration client secret. Requires the delegated "
            "permissions Notes.Read, Notes.Read.All and offline_access, and a "
            "redirect URI of <your BOW url>/api/connections/oauth/callback."
        ),
        json_schema_extra={"ui:type": "password"},
    )


class OneNoteConfig(BaseModel):
    """OneNote scope + cost controls.

    Unlike OneDrive, the default index tier here is `content`: a page is a few
    KB of HTML and accounts hold hundreds (not tens of thousands), so caching
    page text is affordable — and it is the only thing that makes a page
    findable by a word in its BODY, since Graph's page-level search does not
    reach work/school notebooks.
    """

    notebook_source: str = Field(
        "me",
        title="Notebooks To Read",
        description=(
            "Whose notebooks this connection reads. 'me' → each signed-in "
            "user's own notebooks (requires a Microsoft 365 licence — personal "
            "notebooks live in OneDrive). 'site' → a SharePoint site's "
            "notebooks (set Site URL). 'group' → a Microsoft 365 group's "
            "notebook (set Group ID). Site and group notebooks are the usual "
            "home of a shared team knowledge base and need no personal OneDrive."
        ),
        json_schema_extra={
            "ui:type": "select",
            "enum": ["me", "site", "group"],
            "ui:enumLabels": {
                "me": "Each user's own notebooks",
                "site": "SharePoint site notebooks",
                "group": "Microsoft 365 group notebook",
            },
        },
    )
    site_url: Optional[str] = Field(
        None,
        title="Site URL",
        description=(
            "SharePoint site holding the notebooks, e.g. "
            "https://contoso.sharepoint.com/sites/Engineering. Required when "
            "'Notebooks To Read' is 'site'."
        ),
        json_schema_extra={"ui:type": "string"},
    )
    group_id: Optional[str] = Field(
        None,
        title="Group ID",
        description=(
            "Microsoft 365 group id whose notebook to read. Required when "
            "'Notebooks To Read' is 'group'."
        ),
        json_schema_extra={"ui:type": "string"},
    )
    include_globs: Optional[str] = Field(
        None,
        title="Notebook / Section Scope",
        description=(
            "Optional comma- or newline-separated glob patterns bounding which "
            "pages are indexed, matched against 'Notebook/Section/Page' paths — "
            "e.g. 'Team Notebook/**' or '**/Troubleshooting*/**'. Leave blank "
            "for every notebook the signed-in user can see. Scoping to the "
            "shared notebooks a team actually uses keeps personal notebooks out "
            "of the org catalog and bounds indexing cost."
        ),
        json_schema_extra={"ui:type": "string"},
    )
    index_mode: str = Field(
        "content",
        title="Indexing",
        description=(
            "How much of each notebook to cache. 'content' → cache page text so "
            "pages can be found by words in their body (recommended). "
            "'metadata' → cache titles/paths only. 'none' → cache nothing; "
            "pages are listed and read live."
        ),
        json_schema_extra={
            "ui:type": "select",
            "enum": ["content", "metadata", "none"],
            "ui:enumLabels": {
                "content": "Page text (recommended)",
                "metadata": "Titles only",
                "none": "None (live only)",
            },
        },
    )
    max_catalog_objects: int = Field(
        5000,
        title="Max Pages Per User",
        description=(
            "Safety cap on how many pages are enumerated into one catalog. "
            "Truncation keeps the most recently modified pages."
        ),
        json_schema_extra={"ui:type": "number"},
    )


class OutlookMailConfig(BaseModel):
    """Outlook Mail. With nothing set, each user's sign-in decides which
    mailbox is read (their own) and mail is always searched live. Naming a
    shared mailbox makes the connection read that one mailbox for everyone,
    and only then can a search index be kept: an index is shared by everyone
    on the connection, so a person's own mailbox is never indexed. Kept
    separate from `OneDriveConfig` so the drive-catalog knobs don't show up on
    the mail form."""
    mailbox: Optional[str] = Field(
        None,
        title="Shared mailbox",
        description=(
            "Optional. Address of a shared or team mailbox, e.g. support@example.com. "
            "Everyone who uses this connection then reads this mailbox instead of their own; "
            "Microsoft 365 still decides who may open it. Leave empty for each person's own mailbox."
        ),
        json_schema_extra={
            "ui:type": "string", "ui:integration": True,
            "ui:titleKey": "data.outlookMail.mailboxTitle",
            "ui:descriptionKey": "data.outlookMail.mailboxDescription",
        },
    )
    mail_index: str = _mail_index_field(
        "the shared mailbox above (a person's own mailbox is never indexed)",
        "data.mailIndex.indexDescriptionOutlook",
    )
    index_lookback_days: int = _mail_lookback_field()
    index_folders: Optional[str] = _mail_folders_field()

    _mail_index_value = field_validator("mail_index", mode="before")(lambda cls, v: _check_mail_index(v))

    @field_validator("mailbox", mode="before")
    @classmethod
    def _mailbox_address(cls, value):
        if value is None or not str(value).strip():
            return None
        from app.data_sources.clients.graph_mail_client import normalize_mailbox
        address = normalize_mailbox(value)
        if not address:
            raise ValueError("Shared mailbox must be one email address, e.g. support@example.com.")
        return address

    @model_validator(mode="after")
    def _index_needs_mailbox(self):
        if self.mail_index != "none" and not self.mailbox:
            raise ValueError(
                "A search index needs a shared mailbox: name one above, or set the search index to None. "
                "A person's own mailbox is never indexed."
            )
        return self


class TeamsMessagesConfig(BaseModel):
    """Microsoft Teams needs no admin-side scope: each user's Microsoft sign-in
    decides which channels and chats are visible, and messages are always
    searched live (nothing is copied into BOW).

    ``allowed_post_channels`` only matters once a connection admin turns on
    the post_message action: posts may then go only to these channels."""
    allowed_post_channels: Optional[str] = Field(
        None,
        title="Channels agents may post to",
        description=("Comma- or newline-separated channel names (e.g. 'SOC › Alerts' or 'Alerts') or "
                     "channel ids. Empty: any channel the signed-in user can post in."),
        json_schema_extra={"ui:type": "textarea"},
    )


# Slack
class SlackCredentials(BaseModel):
    """The organization's own internal Slack app. Each user then signs in with
    Slack and BOW reads with that user's token, so they see only their own
    channels and DMs."""
    oauth_client_id: str = Field(
        ...,
        title="Slack App Client ID",
        description="From your Slack app's Basic Information page (api.slack.com/apps).",
        json_schema_extra={"ui:type": "string"},
    )
    oauth_client_secret: str = Field(
        ...,
        title="Slack App Client Secret",
        description="From your Slack app's Basic Information page.",
        json_schema_extra={"ui:type": "password"},
    )


class SlackMessagesConfig(BaseModel):
    """Slack needs no admin-side configuration: each user's own sign-in decides
    which channels and DMs are visible, and messages are always read live.
    Which channels an AGENT reads is set per agent (the agent's Slack
    "Channels" picker, stored in data_source_connection_settings)."""
    pass


# Google Drive
class GoogleDriveCredentials(BaseModel):
    oauth_client_id: str = Field(
        ...,
        title="OAuth Client ID",
        description="Google Cloud OAuth 2.0 Client ID (Web application type)",
        json_schema_extra={"ui:type": "string"}
    )
    oauth_client_secret: str = Field(
        ...,
        title="OAuth Client Secret",
        description="Google Cloud OAuth 2.0 Client Secret",
        json_schema_extra={"ui:type": "password"}
    )
    workspace_domain: Optional[str] = Field(
        None,
        title="Workspace Domain",
        description="Optional Google Workspace domain to restrict sign-in to (e.g. 'company.com'). Sets the `hd` hint on the authorize URL.",
        json_schema_extra={"ui:type": "string"}
    )


class GoogleDriveServiceAccountCredentials(BaseModel):
    """Shared access through one Google service account. Everyone on the
    connection sees the files shared with the service account's email."""
    service_account_json: str = Field(
        ...,
        title="Service Account JSON",
        description="The service account's JSON key. Share Drive folders (or add it to a Shared Drive) using its client_email.",
        json_schema_extra={"ui:type": "textarea"}
    )


class GoogleDriveConfig(BaseModel):
    """Google Drive needs no admin-side configuration — each user's OAuth
    token determines what files are visible."""
    pass


# Gmail uses the same Google Cloud OAuth application fields as Drive, but keeps
# a provider-specific schema name so the generated connection form and registry
# contract remain explicit.
class GmailCredentials(GoogleDriveCredentials):
    pass


class GmailConfig(BaseModel):
    """Gmail needs no admin-side configuration — each user's OAuth token
    determines which mailbox is visible."""
    pass


# Network Directory (local / mounted file share — SMB/NFS/local path)
class NetworkDirCredentials(BaseModel):
    """A network directory is accessed via the filesystem (a local path or an
    already-mounted SMB/NFS share), so the app itself needs no credentials —
    mount-level auth is handled by the OS. `extra = 'allow'` keeps the schema
    forgiving if a deployment later stashes mount hints here."""
    class Config:
        extra = "allow"


class NetworkDirConfig(BaseModel):
    root_path: str = Field(
        ...,
        title="Directory Path",
        description=(
            "Absolute path to the directory to expose (a local folder or an "
            "already-mounted network share, e.g. '/mnt/contracts'). All reads, "
            "searches and writes are confined to this directory."
        ),
        json_schema_extra={"ui:type": "string"}
    )
    allowed_extensions: Optional[str] = Field(
        None,
        title="Allowed Extensions (legacy)",
        description="Deprecated — use Include Patterns with '**/*.ext'. Kept for back-compatibility.",
        json_schema_extra={"ui:type": "string", "ui:hidden": True}
    )
    include_globs: Optional[str] = Field(
        None,
        title="Include Patterns (globs)",
        description=(
            "Glob patterns relative to the path — the connection's scope. When "
            "set, ONLY matching files are visible AND readable; access to "
            "anything else is denied. Filter by folder AND type here: "
            "'reports/**/*.csv' (CSVs under reports), '**/*.pdf' (all PDFs), "
            "'files/**' (everything under files/). Comma-separated; '**' crosses "
            "subfolders, '*' is one segment. Leave blank to allow the whole path."
        ),
        json_schema_extra={"ui:type": "string"}
    )
    recursive: bool = Field(
        True,
        title="Include Subfolders",
        description="Recursively enumerate subfolders when listing / searching.",
        json_schema_extra={"ui:type": "boolean"}
    )
    writable: bool = Field(
        False,
        title="Allow Writes",
        description=(
            "Permit the agent to create / overwrite files in this directory "
            "(the write_file tool). Leave off for a read-only connection."
        ),
        json_schema_extra={"ui:type": "boolean"}
    )
    max_file_mb: int = Field(
        100,
        title="Max File Size (MB)",
        description="Skip files larger than this when reading. Guards against loading huge files into memory.",
        json_schema_extra={"ui:type": "number"}
    )
    index_mode: str = Field(
        "fulltext",
        title="Indexing",
        description=(
            "Live mode reads files on demand. File list stores names, sizes, and dates. "
            "Keywords and Full text also store decoded PCAP, CAD, QVD and Windows event log (EVTX) data for SQL queries. "
            "Full text indexes document contents for search. Refresh processes changed files."
        ),
        json_schema_extra={
            "ui:descriptionKey": "data.networkDirIndexDescription",
            "ui:type": "select",
            "enum": ["none", "metadata", "content", "fulltext"],
            "ui:enumLabels": {
                "none": "Live (nothing stored)",
                "metadata": "File list",
                "content": "Keywords",
                "fulltext": "Full text (recommended)",
            },
        },
    )
    index_content: bool = Field(
        True,
        title="Index File Contents (legacy)",
        description="Deprecated — use Indexing above. Kept for back-compatibility.",
        json_schema_extra={"ui:type": "boolean", "ui:hidden": True}
    )
    max_catalog_objects: int = Field(
        10000,
        title="Max Files",
        description=(
            "Safety cap on how many files are ever enumerated (indexed or listed "
            "live). A directory with more than this is truncated to protect memory "
            "and the catalog — narrow the include-patterns to scope large trees."
        ),
        json_schema_extra={"ui:type": "number"},
    )


# Amazon S3 — a cloud object store exposed as a file catalog.
# Credentials mirror the Athena idiom so boto3 session construction is shared:
# static keys, keys + STS assume-role, or the default credential chain.
class S3KeyCredentials(BaseModel):
    access_key: str = Field(..., title="Access Key", description="AWS access key id.", json_schema_extra={"ui:type": "string"})
    secret_key: str = Field(..., title="Secret Key", description="AWS secret access key.", json_schema_extra={"ui:type": "password"})
    session_token: Optional[str] = Field(None, title="Session Token", description="Optional session token for temporary credentials.", json_schema_extra={"ui:type": "password"})


class S3RoleCredentials(BaseModel):
    role_arn: str = Field(..., title="Role ARN", description="ARN of the IAM role to assume (STS) for bucket access.", json_schema_extra={"ui:type": "string"})
    # Static keys are optional: leave blank to assume the role using the
    # deployment's ambient credentials (EC2 instance profile / EKS IRSA / env),
    # mirroring the Athena connector.
    access_key: Optional[str] = Field(None, title="Access Key", description="Optional — access key id used to assume the role. Leave blank to use the instance profile / IRSA.", json_schema_extra={"ui:type": "string"})
    secret_key: Optional[str] = Field(None, title="Secret Key", description="Optional — secret access key used to assume the role. Leave blank to use the instance profile / IRSA.", json_schema_extra={"ui:type": "password"})


class S3DefaultCredentials(BaseModel):
    """No credentials required — boto3 resolves via its default chain (env vars,
    shared config, instance profile, IRSA). Mirrors AWSAthenaDefaultCredentials."""
    class Config:
        extra = "allow"


class S3Config(BaseModel):
    bucket: str = Field(
        ...,
        title="Bucket",
        description="S3 bucket name (e.g. 'my-company-reports').",
        json_schema_extra={"ui:type": "string"},
    )
    prefix: Optional[str] = Field(
        None,
        title="Prefix",
        description=(
            "Key prefix to scope the connection (e.g. 'reports/2025/'). All "
            "listing and reads are confined to this prefix. Leave blank for the "
            "whole bucket."
        ),
        json_schema_extra={"ui:type": "string"},
    )
    region: Optional[str] = Field(
        None,
        title="Region",
        description="AWS region of the bucket (e.g. 'us-west-2'). Recommended — avoids a redirect on the first call.",
        json_schema_extra={"ui:type": "string"},
    )
    endpoint_url: Optional[str] = Field(
        None,
        title="Endpoint URL",
        description="Custom S3 endpoint for S3-compatible stores (MinIO / Cloudflare R2 / Wasabi). Leave blank for AWS.",
        json_schema_extra={"ui:type": "string"},
    )
    allowed_extensions: Optional[str] = Field(
        None,
        title="Allowed Extensions (legacy)",
        description="Deprecated — use Include Patterns with '**/*.ext'. Kept for back-compatibility.",
        json_schema_extra={"ui:type": "string", "ui:hidden": True},
    )
    include_globs: Optional[str] = Field(
        None,
        title="Include Patterns (globs)",
        description=(
            "Glob patterns relative to the prefix — the connection's scope. When "
            "set, ONLY matching objects are visible AND readable; access to "
            "anything else in the prefix is denied. Filter by folder AND type "
            "here: 'docs/**/*.pdf', '**/*.csv', 'reports/**'. Comma-separated; "
            "'**' crosses sub-prefixes, '*' is one segment. Blank = whole prefix. "
            "(The Prefix above is the efficient server-side base; globs refine "
            "within it.)"
        ),
        json_schema_extra={"ui:type": "string"},
    )
    recursive: bool = Field(
        True,
        title="Include Sub-prefixes",
        description="Recursively enumerate keys under the prefix when listing / indexing.",
        json_schema_extra={"ui:type": "boolean"},
    )
    max_file_mb: int = Field(
        100,
        title="Max File Size (MB)",
        description="Reject whole-object (structured) reads above this size. Windowed byte-range reads are exempt.",
        json_schema_extra={"ui:type": "number"},
    )
    index_mode: str = Field(
        "fulltext",
        title="Indexing",
        description=(
            "How much to store about the objects — and so how well the agent "
            "can search them. Live: nothing stored; list and read go to the "
            "bucket every time. Object list: keys, sizes and dates. Keywords: "
            "also up to 50 keywords per object, from the start of its text. "
            "Full text: also a search index of every word in every object, "
            "so the agent finds exact words, IDs and phrases anywhere, with "
            "the page or sheet. The index holds the words, not the objects, "
            "and is removed with the connection. Only changed objects are "
            "downloaded again."
        ),
        json_schema_extra={
            "ui:type": "select",
            "enum": ["none", "metadata", "content", "fulltext"],
            "ui:enumLabels": {
                "none": "Live (nothing stored)",
                "metadata": "Object list",
                "content": "Keywords",
                "fulltext": "Full text (recommended)",
            },
        },
    )
    index_content: bool = Field(
        True,
        title="Index File Contents (legacy)",
        description="Deprecated — use Indexing above. Kept for back-compatibility.",
        json_schema_extra={"ui:type": "boolean", "ui:hidden": True},
    )
    max_catalog_objects: int = Field(
        5000,
        title="Max Catalog Objects",
        description="Cap on objects indexed into the catalog, so a huge bucket doesn't produce an unbounded catalog.",
        json_schema_extra={"ui:type": "number"},
    )


# QVD Files (QlikView Data)
class QVDCredentials(BaseModel):
    """No credentials needed - file system access only."""
    class Config:
        extra = "allow"


class QVDConfig(BaseModel):
    file_paths: str = Field(
        ...,
        title="File Paths",
        description=(
            "QVD and QVF file paths or glob patterns (one per line), e.g. /data/qlik/*.qvd and "
            "/data/qlik/apps/*.qvf. QVD files become SQL tables; Qlik Sense app (.qvf) files are "
            "read as app definitions (load script, measures, dimensions, sheets)."
        ),
        json_schema_extra={"ui:type": "textarea"}
    )
    max_rows: Optional[int] = Field(
        None,
        ge=1,
        title="Max Rows per File",
        description=(
            "Optional. Load only the first N rows of each QVD file larger than this, for files "
            "too big to convert whole. Smaller files load in full. The agent is told which tables "
            "are samples. Leave blank to load every row."
        ),
        # `minimum` again at the top level: Optional[int] puts the `ge=1` one
        # inside `anyOf`, where the connection form does not look for it.
        json_schema_extra={"ui:type": "number", "minimum": 1},
    )


# Power BI (.pbix) Files
class PBIXCredentials(BaseModel):
    """No credentials needed - file system access only."""
    class Config:
        extra = "allow"


class PBIXConfig(BaseModel):
    file_paths: str = Field(
        ...,
        title="File Paths",
        description="Power BI (.pbix) file paths or glob patterns (one per line). e.g., /data/*.pbix",
        json_schema_extra={"ui:type": "textarea"}
    )


# CSV Files (comma/delimiter-separated values)
class CSVCredentials(BaseModel):
    """No credentials needed - file system access only."""
    class Config:
        extra = "allow"


class CSVConfig(BaseModel):
    file_paths: str = Field(
        ...,
        title="File Paths",
        description="CSV file paths or glob patterns (one per line). e.g., /data/*.csv",
        json_schema_extra={"ui:type": "textarea"}
    )
    delimiter: str = Field(
        "",
        title="Delimiter",
        description="Column delimiter. Leave blank to auto-detect. e.g., ',' ';' '|' or '\\t' for tab.",
        json_schema_extra={"ui:type": "string"}
    )
    has_header: bool = Field(
        True,
        title="Has Header Row",
        description="Whether the first row contains column names.",
        json_schema_extra={"ui:type": "boolean"}
    )
    encoding: str = Field(
        "utf-8",
        title="Encoding",
        description="File encoding. e.g., utf-8, latin-1.",
        json_schema_extra={"ui:type": "string"}
    )


# Qlik Sense (live connector — Qlik Cloud)
class QlikSenseApiKeyCredentials(BaseModel):
    api_key: str = Field(
        ...,
        title="API Key",
        description="Qlik Cloud API key (bearer token). Generate at 'Settings > API keys' on the tenant.",
        json_schema_extra={"ui:type": "password"},
    )


class QlikSenseOAuthM2MCredentials(BaseModel):
    """OAuth 2.0 Client Credentials (machine-to-machine) for Qlik Cloud.

    Register an OAuth client in the tenant ('Management Console > Integrations >
    OAuth') with grant type 'client_credentials' and copy the client id/secret
    here. Short-lived access tokens are fetched and refreshed automatically.
    """
    client_id: str = Field(
        ...,
        title="OAuth Client ID",
        description="OAuth client ID from the Qlik Cloud Management Console.",
        json_schema_extra={"ui:type": "string"},
    )
    client_secret: str = Field(
        ...,
        title="OAuth Client Secret",
        description="OAuth client secret that pairs with the client ID.",
        json_schema_extra={"ui:type": "password"},
    )
    scope: Optional[str] = Field(
        "user_default",
        title="Scope",
        description="OAuth scope requested at token exchange. Default 'user_default' covers standard Qlik Cloud APIs.",
        json_schema_extra={"ui:type": "string"},
    )


class QlikSenseConfig(BaseModel):
    base_url: str = Field(
        ...,
        title="Base URL",
        description=(
            "Qlik Cloud tenant base URL. "
            "Example: https://tenant.us.qlikcloud.com. "
            "For Qlik Sense Enterprise on Windows, use the 'Qlik Sense (on-prem)' connector instead."
        ),
        json_schema_extra={"ui:type": "string"},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description="Verify TLS certificate when calling Qlik REST and WebSocket endpoints.",
        json_schema_extra={"ui:type": "boolean"},
    )
    space_filter: Optional[str] = Field(
        None,
        title="Space Filter",
        description="Optional comma-separated list of space IDs or names. If empty, all visible spaces are crawled.",
        json_schema_extra={"ui:type": "string"},
    )

    app_filter: Optional[str] = Field(
        None,
        title="App Filter",
        description="Optional comma-separated app names or IDs within the selected spaces. Use IDs for names containing commas.",
        json_schema_extra={"ui:type": "string", "ui:titleKey": "data.qlikOnPrem.appFilterTitle",
                           "ui:descriptionKey": "data.qlikCloud.appFilterDescription"},
    )
    max_concurrency: int = Field(
        4, ge=1, le=4,
        title="Concurrent Apps",
        description="Maximum apps opened at once during indexing (1–4). Choose 1 for large apps.",
        json_schema_extra={"ui:type": "select", "ui:options": [1, 2, 3, 4],
                           "ui:titleKey": "data.qlikOnPrem.concurrencyTitle",
                           "ui:descriptionKey": "data.qlikOnPrem.concurrencyDescription"},
    )


# Qlik Sense Enterprise on Windows (on-prem)
class QlikSenseOnPremCertCredentials(BaseModel):
    """Client-certificate (mutual TLS) auth for QRS and the Engine API.

    Export the certificate from the QMC: Certificates > enter the machine name
    running BOW > format "Platform independent PEM-format" > Export.
    The bundle contains client.pem, client_key.pem and root.pem.

    A Qlik client certificate is admin-equivalent — it can act as any user on
    the site — so treat it like an admin password and re-export if it leaks.

    The PEM fields are textareas, not password inputs, on purpose: a PEM file is
    multi-line and OpenSSL needs its line structure, while a single-line
    password input strips newlines on paste and silently corrupts the material.
    Same trade BigQuery makes for its service-account JSON.
    """

    client_cert: str = Field(
        ...,
        title="Client Certificate (client.pem)",
        description="Paste the full contents of client.pem, including the BEGIN/END CERTIFICATE lines.",
        json_schema_extra={"ui:type": "textarea"},
    )
    client_key: str = Field(
        ...,
        title="Client Key (client_key.pem)",
        description="Paste the full contents of client_key.pem, including the BEGIN/END PRIVATE KEY lines.",
        json_schema_extra={"ui:type": "textarea"},
    )
    client_key_password: Optional[str] = Field(
        None,
        title="Client Key Password",
        description="Only if the exported key is password-protected. Leave empty otherwise.",
        json_schema_extra={"ui:type": "password"},
    )
    root_ca: Optional[str] = Field(
        None,
        title="Root CA Certificate (root.pem)",
        description=(
            "Paste the full contents of root.pem. Qlik signs its service certificates with its "
            "own root, so this is what makes 'Verify SSL' work on a default install. Ignored "
            "when 'Verify SSL' is off."
        ),
        json_schema_extra={"ui:type": "textarea"},
    )
    user_directory: Optional[str] = Field(
        None,
        title="User Directory",
        description=(
            "Directory of the account Qlik should act as, e.g. an AD domain name. "
            "Defaults to INTERNAL."
        ),
        # Under "Require user authentication" the admin can bind this to a
        # member attribute instead (services/member_identity.py).
        json_schema_extra={"ui:type": "string", "ui:memberBindable": True},
    )
    user_id: Optional[str] = Field(
        None,
        title="User ID",
        description=(
            "Account Qlik should act as. Leave empty to use the sa_repository service account, "
            "which sees the whole site. Set it to a real user to have Qlik apply that user's "
            "app permissions and Section Access rules."
        ),
        json_schema_extra={"ui:type": "string", "ui:memberBindable": True},
    )


class QlikSenseOnPremConfig(BaseModel):
    """Connection form for QSEoW — deliberately small, like the Power BI and
    BigQuery forms. Crawl-behavior knobs (impersonate_app_owner,
    include_master_items, include_lineage, include_sheet_objects, max_apps,
    timeout_sec) stay client constructor defaults rather than form fields:
    they tune discovery internals, not connection identity."""

    server_url: str = Field(
        ...,
        title="Server URL",
        description=(
            "Qlik Sense central node hostname, e.g. https://qlik.corp.example.com — the name "
            "the certificate was exported for. Any port here is ignored."
        ),
        json_schema_extra={"ui:type": "string"},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description=(
            "Verify the server's TLS certificate. A default install uses self-signed service "
            "certificates, so this needs root.pem pasted in the credentials section. When off, "
            "the certificate is not checked, even if root.pem is pasted."
        ),
        json_schema_extra={"ui:type": "boolean"},
    )
    stream_filter: Optional[str] = Field(
        None,
        title="Stream Filter",
        description="Optional comma-separated stream names or IDs. Empty crawls all visible streams.",
        json_schema_extra={"ui:type": "string"},
    )
    app_filter: Optional[str] = Field(
        None,
        title="App Filter",
        description="Optional comma-separated app names or IDs, within the selected streams. Empty includes all matching apps. Use IDs for names containing commas.",
        json_schema_extra={"ui:type": "string", "ui:titleKey": "data.qlikOnPrem.appFilterTitle",
                           "ui:descriptionKey": "data.qlikOnPrem.appFilterDescription"},
    )
    max_concurrency: int = Field(
        4, ge=1, le=4,
        title="Concurrent Apps",
        description="Maximum apps opened at once during indexing (1–4). Choose 1 for large apps or limited memory. Apps load on demand; preload tasks are not required.",
        json_schema_extra={"ui:type": "select", "ui:options": [1, 2, 3, 4], "ui:titleKey": "data.qlikOnPrem.concurrencyTitle",
                           "ui:descriptionKey": "data.qlikOnPrem.concurrencyDescription"},
    )
    published_only: bool = Field(
        True,
        title="Published Apps Only",
        description="Skip apps still in a user's personal work area.",
        json_schema_extra={"ui:type": "boolean"},
    )
    qrs_port: int = Field(
        4242,
        title="QRS Port",
        description="Qlik Repository Service port. 4242 unless changed at install time.",
        json_schema_extra={"ui:type": "number"},
    )
    engine_port: int = Field(
        4747,
        title="Engine Port",
        description="Qlik Engine Service port. 4747 unless changed at install time.",
        json_schema_extra={"ui:type": "number"},
    )


# Timbr Semantic Layer
class TimbrTokenCredentials(BaseModel):
    api_key: str = Field(
        ...,
        title="API Key",
        description="Timbr API key for authentication",
        json_schema_extra={"ui:type": "password"},
    )


class TimbrConfig(BaseModel):
    host: str = Field(
        ...,
        title="Host",
        description="Timbr server URL (e.g., https://mytimbr.example.com)",
        json_schema_extra={"ui:type": "string"},
    )
    ontology: str = Field(
        ...,
        title="Ontology",
        description="Name of the Timbr knowledge graph / ontology to connect to",
        json_schema_extra={"ui:type": "string"},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description="Verify SSL certificate when connecting",
        json_schema_extra={"ui:type": "boolean"},
    )


# Timbr A2A (Agent-to-Agent)
class TimbrA2ATokenCredentials(BaseModel):
    api_key: str = Field(
        ...,
        title="API Key",
        description="Timbr API key for authentication",
        json_schema_extra={"ui:type": "password"},
    )


class TimbrA2AConfig(BaseModel):
    host: str = Field(
        ...,
        title="Host",
        description="Timbr server URL (e.g., https://mytimbr.example.com)",
        json_schema_extra={"ui:type": "string"},
    )
    ontology: str = Field(
        ...,
        title="Ontology",
        description="Name of the Timbr knowledge graph / ontology to connect to",
        json_schema_extra={"ui:type": "string"},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description="Verify SSL certificate when connecting",
        json_schema_extra={"ui:type": "boolean"},
    )
    results_limit: int = Field(
        500,
        title="Results Limit",
        description="Maximum number of rows returned per query",
        json_schema_extra={"ui:type": "number"},
    )
    graph_depth: int = Field(
        1,
        title="Graph Depth",
        description="Depth of ontology graph traversal",
        json_schema_extra={"ui:type": "number"},
    )
    retries: int = Field(
        3,
        title="Retries",
        description="Number of retries on query failure",
        json_schema_extra={"ui:type": "number"},
    )


# Oracle BI (OBIEE / Oracle Analytics Server / Oracle Analytics Cloud)
class OracleBICredentials(BaseModel):
    username: str = Field(
        ...,
        title="Username",
        description="Oracle BI / OAC username (email for OAC, domain user for OBIEE/OAS).",
        json_schema_extra={"ui:type": "string"},
    )
    password: str = Field(
        ...,
        title="Password",
        description="Password for the Oracle BI / OAC user.",
        json_schema_extra={"ui:type": "password"},
    )


class OracleBIConfig(BaseModel):
    host: str = Field(
        ...,
        title="Host URL",
        description="Base URL of the Oracle BI instance (e.g., https://analytics.example.com or the OAC instance URL).",
        json_schema_extra={"ui:type": "string"},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description="Verify TLS certificate when calling the SOAP endpoint.",
        json_schema_extra={"ui:type": "boolean"},
    )
    timeout_sec: int = Field(
        60,
        ge=1,
        le=600,
        title="Timeout (sec)",
        description="HTTP timeout for SOAP calls.",
        json_schema_extra={"ui:type": "number"},
    )
    subject_areas: Optional[str] = Field(
        None,
        title="Subject Areas",
        description=(
            "Optional comma-separated subject area names to index. Leave empty for every subject area "
            "the account can see. Narrows the catalog only: it is not an access control."
        ),
        json_schema_extra={"ui:type": "string"},
    )
    api_version: Optional[str] = Field(
        None,
        title="Web Services Version",
        description=(
            "Version of the BI Web Services WSDL to speak (default v12). Set it when the instance does not "
            "serve v12: see which versions answer at /analytics-ws/saw.dll/wsdl/<version> (older OBIEE "
            "releases document v6 and v7)."
        ),
        pattern=r"^[vV]\d{1,2}$",
        json_schema_extra={"ui:type": "string"},
    )


# Infor OLAP (Infor d/EPM OLAP / Infor BI — XMLA Provider)
class InforOlapCredentials(BaseModel):
    username: str = Field(
        ...,
        title="Username",
        description="Infor OLAP user sent in the XMLA worker PropertyList; direct connections also use HTTP Basic.",
        json_schema_extra={"ui:type": "string"},
    )
    password: str = Field(
        ...,
        title="Password",
        description="Infor OLAP password sent in the XMLA worker PropertyList; direct connections also use HTTP Basic.",
        json_schema_extra={"ui:type": "password"},
    )


class InforOlapIonCredentials(InforOlapCredentials):
    gateway_token_url: str = Field(
        ...,
        title="ION Token URL",
        description="OAuth token URL formed from the pu and ot values in the .ionapi credentials file.",
        json_schema_extra={"ui:type": "string"},
    )
    gateway_client_id: str = Field(
        ...,
        title="ION Client ID",
        description="Client ID (ci) from the backend-service .ionapi credentials file.",
        json_schema_extra={"ui:type": "string"},
    )
    gateway_client_secret: str = Field(
        ...,
        title="ION Client Secret",
        description="Client secret (cs) from the backend-service .ionapi credentials file.",
        json_schema_extra={"ui:type": "password"},
    )
    gateway_scope: str = Field(
        "",
        title="ION OAuth Scope",
        description="Optional space-separated OAuth scopes assigned to the authorized application.",
        json_schema_extra={"ui:type": "string"},
    )


class InforOlapConfig(BaseModel):
    host: str = Field(
        ...,
        title="XMLA Endpoint URL",
        description=(
            "URL of a Database Worker XMLA endpoint, or — with manager "
            "auto-discovery enabled — the OLAP Service Manager endpoint "
            "(http(s)://<server>:<manager_port>/BI/APP/SOAP/OLAPDB)."
        ),
        json_schema_extra={"ui:type": "string"},
    )
    catalog: str = Field(
        "",
        title="Catalog",
        description="Optional OLAP catalog/database to scope discovery to. Leave blank to list all accessible catalogs.",
        json_schema_extra={"ui:type": "string"},
    )
    manager_discovery: bool = Field(
        False,
        title="Manager auto-discovery",
        description=(
            "Treat the URL as the OLAP Service Manager endpoint and resolve the "
            "database's worker URL via DISCOVER_DATASOURCES (Infor's documented "
            "connection flow). Leave off when the URL already points at a worker."
        ),
        json_schema_extra={"ui:type": "boolean"},
    )
    rewrite_worker_host: bool = Field(
        True,
        title="Use configured host for discovered URLs",
        description=(
            "Replace the hostname in discovered worker URLs with the host from "
            "the endpoint URL. Farms usually advertise internal hostnames that "
            "do not resolve from outside; disable only when workers run on "
            "different machines and their hostnames are resolvable."
        ),
        json_schema_extra={"ui:type": "boolean"},
    )
    worker_url_base: str = Field(
        "",
        title="Gateway Worker URL Base",
        description=(
            "Optional external base URL used to map worker paths returned by manager discovery through "
            "ION API Gateway or a reverse proxy. Specify the API-suite route before /BI/APP/SOAP/OLAPDB."
        ),
        json_schema_extra={"ui:type": "string"},
    )
    tenant: str = Field(
        "single",
        title="Tenant",
        description="XMLA Tenant property sent during manager discovery and all worker requests.",
        json_schema_extra={"ui:type": "string"},
    )
    secured: bool = Field(
        False,
        title="Secured OLAP Datasource",
        description=(
            "Match the Secured value advertised by DISCOVER_DATASOURCES. This describes the Infor "
            "datasource itself, even when an HTTPS gateway fronts an HTTP OLAP farm."
        ),
        json_schema_extra={"ui:type": "boolean"},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description="Verify TLS certificate when calling the XMLA endpoint.",
        json_schema_extra={"ui:type": "boolean"},
    )
    timeout_sec: int = Field(
        60,
        ge=1,
        le=600,
        title="Timeout (sec)",
        description="HTTP timeout for XMLA calls.",
        json_schema_extra={"ui:type": "number"},
    )


# Infor EPM — Application Engine REST API (IFS / OAuth2 via ION API Gateway)
class InforEpmIonCredentials(BaseModel):
    gateway_token_url: str = Field(
        ...,
        title="ION Token URL",
        description="OAuth token URL formed from the pu and ot values in the .ionapi credentials file.",
        json_schema_extra={"ui:type": "string"},
    )
    gateway_client_id: str = Field(
        ...,
        title="ION Client ID",
        description="Client ID (ci) from the backend-service .ionapi credentials file.",
        json_schema_extra={"ui:type": "string"},
    )
    gateway_client_secret: str = Field(
        ...,
        title="ION Client Secret",
        description="Client secret (cs) from the backend-service .ionapi credentials file.",
        json_schema_extra={"ui:type": "password"},
    )
    gateway_scope: str = Field(
        "",
        title="ION OAuth Scope",
        description="Optional space-separated OAuth scopes assigned to the authorized application.",
        json_schema_extra={"ui:type": "string"},
    )


class InforEpmServiceAccountCredentials(InforEpmIonCredentials):
    gateway_service_account_key: str = Field(
        ...,
        min_length=1,
        title="Service Account Key",
        description="Service account access key for ION password-grant authentication.",
        json_schema_extra={"ui:type": "password"},
    )
    gateway_service_account_secret: str = Field(
        ...,
        min_length=1,
        title="Service Account Secret",
        description="Service account secret for ION password-grant authentication.",
        json_schema_extra={"ui:type": "password"},
    )


class InforEpmTokenCredentials(BaseModel):
    bearer_token: str = Field(
        ...,
        title="Bearer Token",
        description=(
            "A pre-issued gateway access token (e.g. copied from the ION API Swagger page). "
            "Tokens expire — use this for testing only; production connections should use ION API Gateway credentials."
        ),
        json_schema_extra={"ui:type": "password"},
    )


class InforEpmConfig(BaseModel):
    api_url: str = Field(
        ...,
        title="Application Engine API URL",
        description=(
            "Base URL of the Application Engine REST service as shown in the ION API Swagger — "
            "everything before the process name (e.g. https://<gateway>/<tenant>/.../api/rest/<Service>/v1). "
            "Processes are called as <URL>/<ProcessName>[/async] and results fetched from <URL>/getasyncresult."
        ),
        json_schema_extra={"ui:type": "string"},
    )
    olap_database: str = Field(
        ...,
        title="OLAP Database",
        description="Name of the OLAP data connection / database, passed to every BOW process as OLAPName.",
        json_schema_extra={"ui:type": "string"},
    )
    max_rows: int = Field(
        5000,
        ge=1,
        le=1000000,
        title="Max rows per query",
        description="Cell cap passed to BOW_ExecuteMdx as rowLimit; results beyond it are truncated.",
        json_schema_extra={"ui:type": "number"},
    )
    timeout_sec: int = Field(
        120,
        ge=1,
        le=1800,
        title="Query timeout (sec)",
        description="Maximum time to wait for a process call (including async polling).",
        json_schema_extra={"ui:type": "number"},
    )
    async_mode: bool = Field(
        True,
        title="Asynchronous execution",
        description="Call processes via /async and poll getasyncresult (recommended). Disable to call processes synchronously.",
        json_schema_extra={"ui:type": "boolean"},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description="Verify the gateway's TLS certificate.",
        json_schema_extra={"ui:type": "boolean"},
    )
    cube_list_process: str = Field(
        "BOW_GetCubeList",
        title="Cube list process",
        description="Application Engine process returning the cube names (one per line).",
        json_schema_extra={"ui:type": "string"},
    )
    cube_schema_process: str = Field(
        "BOW_GetCubeSchema",
        title="Cube schema process",
        description="Application Engine process returning a cube's <BOWSchema> XML (dimensions, hierarchies, element samples).",
        json_schema_extra={"ui:type": "string"},
    )
    mdx_process: str = Field(
        "BOW_ExecuteMdx",
        title="MDX process",
        description="Application Engine process executing an MDX statement and returning one cell per line.",
        json_schema_extra={"ui:type": "string"},
    )
    measure_dimension_pattern: str = Field(
        "measure",
        title="Measure dimension pattern",
        description=(
            "Dimensions whose name contains this text (case-insensitive) are treated as the cube's measures "
            "dimension when the OLAP model does not flag one (ODBO type 2). Their elements become measure columns."
        ),
        json_schema_extra={"ui:type": "string"},
    )
    poll_interval_sec: int = Field(
        1,
        ge=1,
        le=30,
        title="Poll interval (sec)",
        description="Delay between getasyncresult polls in asynchronous mode.",
        json_schema_extra={"ui:type": "number"},
    )


# Microsoft Analysis Services (SSAS — Multidimensional & Tabular, via XMLA)
class AnalysisServicesCredentials(BaseModel):
    username: str = Field(
        ...,
        title="Username",
        description="SSAS user for the XMLA endpoint (Basic auth).",
        json_schema_extra={"ui:type": "string"},
    )
    password: str = Field(
        ...,
        title="Password",
        description="Password for the SSAS user.",
        json_schema_extra={"ui:type": "password"},
    )


class AnalysisServicesConfig(BaseModel):
    host: str = Field(
        ...,
        title="XMLA Endpoint URL",
        description=(
            "Full URL of the SSAS XMLA endpoint, typically the IIS msmdpump "
            "pump (e.g., https://server/olap/msmdpump.dll)."
        ),
        json_schema_extra={"ui:type": "string"},
    )
    catalog: str = Field(
        "",
        title="Catalog",
        description="Optional database/catalog to scope discovery to. Leave blank to list all accessible catalogs.",
        json_schema_extra={"ui:type": "string"},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description="Verify TLS certificate when calling the XMLA endpoint.",
        json_schema_extra={"ui:type": "boolean"},
    )
    timeout_sec: int = Field(
        60,
        ge=1,
        le=600,
        title="Timeout (sec)",
        description="HTTP timeout for XMLA calls.",
        json_schema_extra={"ui:type": "number"},
    )


# Sisense
class SisenseCredentials(BaseModel):
    username: str = Field(
        "",
        title="Username",
        description="Sisense username (email). Leave blank if using API token.",
        json_schema_extra={"ui:type": "string"}
    )
    password: str = Field(
        "",
        title="Password",
        description="Sisense password. Leave blank if using API token.",
        json_schema_extra={"ui:type": "password"}
    )
    api_token: str = Field(
        "",
        title="API Token",
        description="Pre-existing Sisense API bearer token. If provided, username/password are ignored.",
        json_schema_extra={"ui:type": "password"}
    )

    @model_validator(mode="after")
    def validate_auth(cls, model: "SisenseCredentials") -> "SisenseCredentials":
        has_userpass = model.username and model.password
        has_token = bool(model.api_token)
        if not has_userpass and not has_token:
            raise ValueError("Either username/password or api_token must be provided.")
        return model


class SisenseConfig(BaseModel):
    host: str = Field(
        ...,
        title="Host",
        description="Sisense server URL (e.g., https://sisense.company.com)",
        json_schema_extra={"ui:type": "string"}
    )


# MCP Server
class MCPConfig(BaseModel):
    server_url: str = Field(
        ...,
        title="Server URL",
        description="URL of the MCP server (e.g., http://localhost:3000/mcp)",
        json_schema_extra={"ui:type": "string"}
    )
    transport: str = Field(
        "sse",
        title="Transport",
        description="MCP transport protocol",
        json_schema_extra={"ui:type": "select", "options": ["sse", "streamable_http"]}
    )
    headers: dict = Field(
        default={},
        title="Static Headers",
        description="Headers sent on every request to the MCP server (fixed key/values).",
        json_schema_extra={"ui:type": "keyvalue"}
    )
    header_injection: list = Field(
        default=[],
        title="Header Forwarding",
        description=(
            "Forward the signed-in user's identity as HTTP headers. Each rule is "
            "{header, source} where source is a whitelisted expression "
            "(user.email|name|id, membership.role, membership.attr:<key>, static:<text>)."
        ),
        json_schema_extra={"ui:type": "json"}
    )
    metadata_injection: dict = Field(
        default={},
        title="Metadata Forwarding",
        description=(
            "Inject the user's identity into a metadata object on every tool call. "
            "Shape: {argument_key='custom_metadata', fields:[{name, source, mode, on_missing}]}. "
            "mode 'locked' hides the field from the model and always overrides; "
            "'ai' surfaces it as a default the model may set. Optional "
            "dynamic_params_enabled + dynamic_params {key: default}: allow-list of "
            "per-question values the caller sends as prompt.metadata; a listed key "
            "takes the sent value, else its default (null = omit); unlisted keys are "
            "dropped; a field of the same name wins."
        ),
        json_schema_extra={"ui:type": "json"}
    )
    verify_ssl: bool = Field(
        default=True,
        title="Verify SSL",
        description=(
            "Verify the server TLS certificate. Disable only for a self-hosted MCP server whose "
            "certificate comes from an internal CA the backend host does not trust; with it off, "
            "credentials and tokens go to a server whose identity is not checked. Also applies to "
            "the connection's OAuth endpoints."
        ),
        json_schema_extra={"ui:type": "boolean"}
    )


class BrowserConfig(BaseModel):
    """Config for a `browser` connection: the set of URLs its tools may visit.

    `url_patterns` is the allowlist. Every request the browser makes — top-level
    navigation, subresources, XHR, redirects — is confined to these patterns by
    the tool layer. There is no unscoped browsing: a pattern must be listed for
    the agent to reach it.
    """
    url_patterns: List[str] = Field(
        default_factory=list,
        title="Allowed URLs",
        description=(
            "Glob patterns the agent may visit, one per line, e.g. "
            "https://portal.vendor.com/** — anything not matched is refused. "
            "The host must name a host (a hostname, wildcarded subdomains like "
            "https://*.vendor.com/** are fine, or a single literal IP); "
            "network-spanning host wildcards like http://10.*.*.*/** are rejected."
        ),
        json_schema_extra={"ui:type": "stringlist"},
    )
    allow_downloads: bool = Field(
        default=True,
        title="Allow downloads",
        description="Whether the agent may download files from these pages into the report's file store.",
    )
    # --- Browser identity -------------------------------------------------
    # Who the browser says it is when it visits this connection's sites. It is
    # an admin's decision about a target, fixed for the life of a browser
    # session, and never something the model supplies per call.
    user_agent: str = Field(
        default="",
        title="User agent",
        max_length=512,
        description=(
            "User-Agent header the browser sends to these sites. Leave empty for "
            "the browser's own default. Use an identifiable value (for example "
            "Mozilla/5.0 (compatible; AcmeAnalyticsBot/1.0)) when a site's "
            "administrator needs to recognise or allowlist the agent."
        ),
        json_schema_extra={"ui:type": "string", "ui:advanced": True, "ui:order": 10},
    )
    locale: str = Field(
        default="",
        title="Locale",
        max_length=35,
        description="Browser language, e.g. en-US or de-DE. Sets Accept-Language and number/date formatting. Leave empty for the default.",
        json_schema_extra={"ui:type": "string", "ui:advanced": True, "ui:order": 11},
    )
    timezone_id: str = Field(
        default="",
        title="Time zone",
        max_length=64,
        description="IANA time zone the pages see, e.g. Europe/Berlin. Leave empty to use the server's time zone.",
        json_schema_extra={"ui:type": "string", "ui:advanced": True, "ui:order": 12},
    )
    viewport_width: Optional[int] = Field(
        default=None, ge=320, le=1920,
        title="Viewport width",
        description="Browser window width in pixels (320-1920). Leave empty for 1280.",
        json_schema_extra={"ui:type": "number", "ui:advanced": True, "ui:order": 13},
    )
    viewport_height: Optional[int] = Field(
        default=None, ge=320, le=1920,
        title="Viewport height",
        description="Browser window height in pixels (320-1920). Leave empty for 900.",
        json_schema_extra={"ui:type": "number", "ui:advanced": True, "ui:order": 14},
    )
    stealth: bool = Field(
        default=False,
        title="Stealth mode",
        description=(
            "Make the browser look like a regular desktop Chrome instead of an "
            "automated headless one, for sites that refuse automated browsers. "
            "Enable it only where the site's terms allow automated access. It "
            "does not solve captchas or bypass logins."
        ),
        json_schema_extra={"ui:type": "boolean", "ui:advanced": True, "ui:order": 15},
    )

    @field_validator("user_agent", "locale", "timezone_id", mode="before")
    @classmethod
    def _blank_identity_string(cls, v):
        return "" if v is None else (v.strip() if isinstance(v, str) else v)

    @field_validator("viewport_width", "viewport_height", mode="before")
    @classmethod
    def _blank_viewport(cls, v):
        # A cleared number input arrives as "".
        return None if isinstance(v, str) and not v.strip() else v

    @field_validator("user_agent")
    @classmethod
    def _user_agent_is_one_header_value(cls, v: str) -> str:
        # It is sent verbatim as an HTTP header: printable ASCII only, so it
        # can neither break the header line nor smuggle a second one.
        if v and not re.fullmatch(r"[\x20-\x7e]+", v):
            raise ValueError("User agent may only contain printable ASCII characters on one line")
        return v

    @field_validator("locale")
    @classmethod
    def _locale_is_a_language_tag(cls, v: str) -> str:
        if v and not re.fullmatch(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*", v):
            raise ValueError("Locale must be a language tag such as en-US or de-DE")
        return v

    @field_validator("timezone_id")
    @classmethod
    def _timezone_exists(cls, v: str) -> str:
        if v:
            from zoneinfo import ZoneInfo
            try:
                ZoneInfo(v)
            except Exception:
                raise ValueError("Time zone must be an IANA name such as Europe/Berlin") from None
        return v

    @model_validator(mode="after")
    def _viewport_is_a_pair(self):
        if (self.viewport_width is None) != (self.viewport_height is None):
            raise ValueError("Set both viewport width and height, or leave both empty")
        return self


class BrowserNoAuthCredentials(BaseModel):
    class Config:
        extra = "allow"


class MCPNoAuthCredentials(BaseModel):
    class Config:
        extra = "allow"


class MCPBearerCredentials(BaseModel):
    token: str = Field(
        ...,
        title="Bearer Token",
        description="Bearer token for authenticating with the MCP server",
        json_schema_extra={"ui:type": "password"}
    )


class MCPBasicCredentials(BaseModel):
    """HTTP Basic credentials, e.g. an Atlassian account email + API token."""
    username: str = Field(
        ...,
        title="Email / username",
        description="Account email or username (sent as the Basic auth user)",
        json_schema_extra={"ui:type": "string"},
    )
    password: str = Field(
        ...,
        title="API token",
        description="API token or password (sent as the Basic auth password)",
        json_schema_extra={"ui:type": "password"},
    )


class MCPOAuthAppCredentials(BaseModel):
    """Pre-configured OAuth client for an MCP server.

    The admin registers an OAuth client at the identity provider that fronts
    the MCP server (or at the MCP server itself if it's also the authorization
    server). Each user then completes the authorization-code + PKCE dance and
    their per-user access_token is sent to the MCP server on every tool call.
    """
    authorize_url: str = Field(
        ...,
        title="Authorize URL",
        description="OAuth authorization endpoint (e.g. https://idp.example.com/oauth/authorize)",
        json_schema_extra={"ui:type": "string"}
    )

    @field_validator("authorize_url")
    @classmethod
    def _authorize_url_is_http(cls, v):
        return _require_http_url(v, "authorize_url")
    token_url: str = Field(
        ...,
        title="Token URL",
        description="OAuth token endpoint (e.g. https://idp.example.com/oauth/token)",
        json_schema_extra={"ui:type": "string"}
    )
    client_id: str = Field(
        ...,
        title="Client ID",
        description="OAuth client ID registered at the identity provider",
        json_schema_extra={"ui:type": "string"}
    )
    client_secret: str = Field(
        ...,
        title="Client Secret",
        description="OAuth client secret",
        json_schema_extra={"ui:type": "password"}
    )
    scopes: Optional[str] = Field(
        None,
        title="Scopes",
        description="Space-separated OAuth scopes (e.g. 'openid profile offline_access read:files')",
        json_schema_extra={"ui:type": "string"}
    )
    audience: Optional[str] = Field(
        None,
        title="Resource (Audience)",
        description="Optional RFC 8707 resource indicator — usually the MCP server's URL — to audience-bind the issued token.",
        json_schema_extra={"ui:type": "string"}
    )
    token_endpoint_auth_method: Optional[str] = Field(
        None,
        title="Token Endpoint Auth Method",
        description=(
            "How the client authenticates to the token endpoint: "
            "'client_secret_post' (secret in body, default), "
            "'client_secret_basic' (HTTP Basic auth — required by X), or "
            "'none' (public client)."
        ),
        json_schema_extra={"ui:type": "select", "options": ["client_secret_post", "client_secret_basic", "none"]}
    )


# Custom API
class CustomAPIConfig(BaseModel):
    base_url: str = Field(
        ...,
        title="Base URL",
        description="Base URL for the API (e.g., https://api.example.com/v1)",
        json_schema_extra={"ui:type": "string"}
    )
    headers: dict = Field(
        default={},
        title="Custom Headers",
        description="Additional headers to send with every request (e.g., ontology, results-limit)",
        json_schema_extra={"ui:type": "keyvalue"}
    )
    header_injection: list = Field(
        default=[],
        title="User Headers",
        description=(
            "Send the signed-in user's identity as HTTP headers on every tool call. "
            "Each rule is {header, source} where source is a whitelisted expression "
            "(user.email|name|id, membership.role, membership.attr:<key>, static:<text>). "
            "A user header always wins over a static header or an endpoint header "
            "parameter of the same name."
        ),
        json_schema_extra={"ui:type": "json"}
    )
    endpoints: list = Field(
        default=[],
        title="Endpoints",
        description="List of API endpoint definitions",
        json_schema_extra={"ui:type": "json"}
    )
    csrf_token_flow: bool = Field(
        default=False,
        title="Enable CSRF Token Flow",
        description=(
            "Before each write request (POST/PUT/PATCH/DELETE), fetch an "
            "X-CSRF-Token via a GET with 'X-CSRF-Token: Fetch' and send it, "
            "with the session cookies, on the write. Required by SAP Gateway "
            "and other session-bound APIs."
        ),
        json_schema_extra={"ui:type": "boolean"}
    )
    csrf_fetch_path: Optional[str] = Field(
        default=None,
        title="CSRF Fetch Path",
        description=(
            "Path the CSRF token is fetched from (defaults to '/'). SAP "
            "systems often use the service's $metadata path."
        ),
        json_schema_extra={"ui:type": "string"}
    )
    verify_ssl: bool = Field(
        default=True,
        title="Verify SSL",
        description=(
            "Verify the server TLS certificate. Disable only for a self-hosted API whose "
            "certificate comes from an internal CA the backend host does not trust; with it off, "
            "credentials and tokens go to a server whose identity is not checked. Also applies to "
            "the connection's OAuth endpoints."
        ),
        json_schema_extra={"ui:type": "boolean"}
    )


class CustomAPINoAuthCredentials(BaseModel):
    class Config:
        extra = "allow"


class CustomAPIBearerCredentials(BaseModel):
    token: str = Field(
        ...,
        title="Bearer Token",
        description="Bearer token for API authentication",
        json_schema_extra={"ui:type": "password"}
    )


class CustomAPIBasicCredentials(BaseModel):
    username: str = Field(
        ...,
        title="Username",
        description="Username for HTTP Basic authentication",
        json_schema_extra={"ui:type": "string"}
    )
    password: str = Field(
        ...,
        title="Password",
        description="Password for HTTP Basic authentication",
        json_schema_extra={"ui:type": "password"}
    )


class CustomAPIKeyCredentials(BaseModel):
    api_key: str = Field(
        ...,
        title="API Key",
        description="API key for authentication",
        json_schema_extra={"ui:type": "password"}
    )
    api_key_header: str = Field(
        "X-API-Key",
        title="API Key Header",
        description="Header name for the API key",
        json_schema_extra={"ui:type": "string"}
    )


class CustomAPIOAuthAppCredentials(MCPOAuthAppCredentials):
    """Pre-configured OAuth client for a Custom API (per-user OAuth).

    Same shape as the MCP OAuth-app credentials — the admin registers an OAuth
    client at the provider (e.g. X), each user signs in, and their per-user
    access_token is sent as ``Authorization: Bearer`` on every endpoint call.
    Used by the "X Write" preset (POST /2/tweets with the user's X token).
    """
    pass


class NetAppOntapCredentials(BaseModel):
    username: str = Field(..., title="Username", description="ONTAP account with HTTP application access and read-only diagnostic permissions.")
    password: str = Field(..., title="Password", json_schema_extra={"ui:type": "password"})


class NetAppOntapConfig(BaseModel):
    url: str = Field(..., title="Cluster management URL", description="Reachable ONTAP management origin, for example https://cluster.example:443. Targets ONTAP 9.14.1.")
    ca_certificate: Optional[str] = Field(None, title="Trusted CA certificate", description="Optional PEM CA certificate for the cluster. Certificate verification is always enabled.", json_schema_extra={"ui:type": "textarea"})
    timeout: int = Field(30, ge=1, le=120, title="Request timeout (seconds)")
    max_rows: int = Field(10000, ge=1, le=100000, title="Maximum complete result rows", description="Queries exceeding this ceiling fail explicitly; they never return silently truncated evidence.")
    allow_http: bool = Field(False, title="Allow HTTP for a simulator", description="Only enable for an isolated simulated API. Real clusters should use HTTPS.")


class BrocadeCredentials(BaseModel):
    username: str = Field(..., title="Username", description="A switch account with read access to the required fabrics.", json_schema_extra={"ui:type": "string"})
    password: str = Field(..., title="Password", json_schema_extra={"ui:type": "password"})


class BrocadeConfig(BaseModel):
    url: str = Field(..., title="Switch URL", description="HTTPS management address of the Brocade switch.", json_schema_extra={"ui:type": "string"})
    vf_ids: str = Field("", title="Fabric IDs", description="Optional comma-separated fabric IDs to restrict queries. Each logical-switch query must specify a fabric ID.", json_schema_extra={"ui:type": "string"})
    include_advanced: bool = Field(False, title="Include advanced diagnostic tables", description="The default catalog contains 12 primary investigation tables.")
    allow_http: bool = Field(False, title="Allow HTTP for a local simulator", description="Only loopback addresses are accepted over HTTP.")
    login_scheme: Literal["Basic", "Custom_Basic"] = Field("Custom_Basic", title="Login scheme", description="Use Custom_Basic or Basic, as supported by your switch.")


class F5BigIpCredentials(BaseModel):
    username: str = Field(..., title="Username", description="BIG-IP account with a read-only role (Guest or Auditor). Remote-auth (LDAP/RADIUS/TACACS) users are supported through token login.")
    password: str = Field(..., title="Password", json_schema_extra={"ui:type": "password"})


class F5BigIpConfig(BaseModel):
    url: str = Field(..., title="Management URL", description="BIG-IP management origin, for example https://bigip.example:443. Uses iControl REST under /mgmt.")
    login_provider: str = Field("tmos", title="Login provider", description="iControl REST loginProviderName used for token login. Keep tmos unless your remote-auth provider differs.")
    ca_certificate: Optional[str] = Field(None, title="Trusted CA certificate", description="Optional PEM CA certificate for the appliance. Certificate verification is always enabled.", json_schema_extra={"ui:type": "textarea"})
    timeout: int = Field(30, ge=1, le=120, title="Request timeout (seconds)")
    max_rows: int = Field(10000, ge=1, le=100000, title="Maximum complete result rows", description="Queries exceeding this ceiling fail explicitly; they never return silently truncated evidence.")
    allow_http: bool = Field(False, title="Allow HTTP for a simulator", description="Only enable for an isolated simulated API. Real appliances should use HTTPS.")


class CheckPointUserPassCredentials(BaseModel):
    username: str = Field(..., title="Username", description="Management administrator with a Read Only permission profile. Sessions are opened read-only and never publish.")
    password: str = Field(..., title="Password", json_schema_extra={"ui:type": "password"})


class CheckPointApiKeyCredentials(BaseModel):
    api_key: str = Field(..., title="API key", description="API key of a read-only administrator (required for Smart-1 Cloud).", json_schema_extra={"ui:type": "password"})


class CheckPointConfig(BaseModel):
    url: str = Field(..., title="Management URL", description="Security Management Server origin (https://mgmt.example:443, optionally ending in /web_api) or the Smart-1 Cloud Web-API URL (https://<tenant>.maas.checkpoint.com/<context>/web_api).")
    domain: Optional[str] = Field(None, title="Domain", description="Multi-Domain Server domain name to log in to. Leave empty for a single-domain Security Management Server.")
    api_version: Optional[str] = Field(None, title="API version", description="Optional Management API version to pin, for example 1.9.1. Empty uses the server default.")
    ca_certificate: Optional[str] = Field(None, title="Trusted CA certificate", description="Optional PEM CA certificate for the management server. Certificate verification is always enabled.", json_schema_extra={"ui:type": "textarea"})
    timeout: int = Field(30, ge=1, le=120, title="Request timeout (seconds)")
    max_rows: int = Field(10000, ge=1, le=100000, title="Maximum complete result rows", description="Queries exceeding this ceiling fail explicitly; they never return silently truncated evidence.")
    allow_http: bool = Field(False, title="Allow HTTP for a simulator", description="Only enable for an isolated simulated API. Real servers should use HTTPS.")


class DellOmeCredentials(BaseModel):
    username: str = Field(..., title="Username", description="OpenManage Enterprise account with the Viewer role.")
    password: str = Field(..., title="Password", json_schema_extra={"ui:type": "password"})


class DellOmeConfig(BaseModel):
    url: str = Field(..., title="Appliance URL", description="OpenManage Enterprise (or OME-Modular) origin, for example https://ome.example:443.")
    ca_certificate: Optional[str] = Field(None, title="Trusted CA certificate", description="Optional PEM CA certificate for the appliance. Certificate verification is always enabled.", json_schema_extra={"ui:type": "textarea"})
    timeout: int = Field(30, ge=1, le=120, title="Request timeout (seconds)")
    max_rows: int = Field(10000, ge=1, le=100000, title="Maximum complete result rows", description="Queries exceeding this ceiling fail explicitly; they never return silently truncated evidence.")
    allow_http: bool = Field(False, title="Allow HTTP for a simulator", description="Only enable for an isolated simulated API. Real appliances should use HTTPS.")


class HpeOneViewCredentials(BaseModel):
    username: str = Field(..., title="Username", description="OneView account with the Read only role.")
    password: str = Field(..., title="Password", json_schema_extra={"ui:type": "password"})


class HpeOneViewConfig(BaseModel):
    url: str = Field(..., title="Appliance URL", description="OneView or Synergy Composer origin, for example https://oneview.example:443.")
    auth_login_domain: str = Field("local", title="Authentication directory", description="authLoginDomain sent at login: local for appliance accounts, or the configured directory name.")
    api_version: Optional[int] = Field(None, title="X-API-Version", description="Optional API version to pin. Empty negotiates the appliance's current version from GET /rest/version (clamped to the connector's supported range 1200–7200).")
    ca_certificate: Optional[str] = Field(None, title="Trusted CA certificate", description="Optional PEM CA certificate for the appliance. Certificate verification is always enabled.", json_schema_extra={"ui:type": "textarea"})
    timeout: int = Field(30, ge=1, le=120, title="Request timeout (seconds)")
    max_rows: int = Field(10000, ge=1, le=100000, title="Maximum complete result rows", description="Queries exceeding this ceiling fail explicitly; they never return silently truncated evidence.")
    allow_http: bool = Field(False, title="Allow HTTP for a simulator", description="Only enable for an isolated simulated API. Real appliances should use HTTPS.")


class CiscoApicCertificateCredentials(BaseModel):
    username: str = Field(..., title="Username", description="Local APIC user with the read-all role (add admin read access to see faults, events, audit log and statistics). Certificate authentication opens no session and writes no login records.")
    certificate_name: str = Field(..., title="Certificate name", description="Name of the X.509 certificate attached to that user on the APIC (Admin > AAA > Users > user > User Certificates).")
    private_key: str = Field(..., title="Private key (PEM)", description="Unencrypted RSA private key (2048 bits or more) matching the attached certificate. Every request is signed with it; it never leaves the server.", json_schema_extra={"ui:type": "textarea"})


class CiscoApicPasswordCredentials(BaseModel):
    username: str = Field(..., title="Username", description="APIC user with the read-all role (add admin read access to see faults, events, audit log and statistics). For a remote (LDAP, RADIUS, TACACS+) user, set the login domain on the connection.")
    password: str = Field(..., title="Password", json_schema_extra={"ui:type": "password"})


class CiscoApicConfig(BaseModel):
    url: str = Field(..., title="APIC URL", description="Origin of one APIC controller, for example https://apic1.example.com.")
    fallback_urls: Optional[str] = Field(None, title="Other APIC controllers", description="Optional comma-separated origins of the other controllers in the cluster, tried in order when the first one is unreachable.")
    login_domain: Optional[str] = Field(None, title="Login domain", description="AAA login domain for remote users with password authentication (sent as apic:<domain>\\<user>). Leave empty for local users.")
    ca_certificate: Optional[str] = Field(None, title="Trusted CA certificate", description="Optional PEM CA certificate for the APIC. Certificate verification is always enabled.", json_schema_extra={"ui:type": "textarea"})
    timeout: int = Field(30, ge=1, le=120, title="Request timeout (seconds)")
    max_rows: int = Field(10000, ge=1, le=100000, title="Maximum complete result rows", description="Queries exceeding this ceiling fail explicitly; they never return silently truncated evidence.")
    allow_http: bool = Field(False, title="Allow HTTP for a simulator", description="Only enable for an isolated simulated API. Real controllers should use HTTPS.")


class GitRepoConfig(BaseModel):
    """One repository, read-only: the agent lists, searches and reads its files.

    Shared by the GitHub / GitLab / Bitbucket code connections. The repo is
    cloned lazily into a local cache and refreshed when stale; nothing in it
    is ever executed (see app.services.repo_cache).
    """
    repo: str = Field(
        ...,
        title="Repository",
        description="owner/name (GitHub), group/project (GitLab) or workspace/repo (Bitbucket). A full https URL also works.",
        json_schema_extra={"ui:type": "string"},
    )
    branch: Optional[str] = Field(
        None,
        title="Branch",
        description="Branch to read. Leave empty for the repository's default branch.",
        json_schema_extra={"ui:type": "string"},
    )
    host: Optional[str] = Field(
        None,
        title="Server (self-hosted)",
        description="Only for GitHub Enterprise Server or self-managed GitLab, e.g. git.company.com. Leave empty for the cloud service.",
        json_schema_extra={"ui:type": "string"},
    )
    include_globs: Optional[str] = Field(
        None,
        title="Limit to paths",
        description="Optional comma-separated globs (e.g. src/**, docs/**/*.md). Empty = whole repository.",
        json_schema_extra={"ui:type": "string"},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description=(
            "Verify the server's TLS certificate. Disable only for a self-hosted server whose "
            "certificate comes from an internal CA the backend host does not trust; with it off, "
            "the access token goes to a server whose identity is not checked."
        ),
        json_schema_extra={"ui:type": "boolean"},
    )
    allow_secret_files: bool = Field(
        False,
        title="Allow secret-looking files",
        description="Off by default: files like .env, *.pem, *.key and id_rsa are hidden from the agent.",
        json_schema_extra={"ui:type": "boolean"},
    )
    max_file_mb: int = Field(
        5,
        title="Max File Size (MB)",
        description="Skip files larger than this when reading or searching.",
        json_schema_extra={"ui:type": "number"},
    )
    index_mode: str = Field(
        "metadata",
        title="Indexing",
        description="'metadata' caches the file list for fast search; 'none' always lists live.",
        json_schema_extra={"ui:type": "string", "ui:hidden": True},
    )


class GitTokenCredentials(BaseModel):
    token: str = Field(
        ...,
        title="Access token",
        description="A token with read access to the repository's contents.",
        json_schema_extra={"ui:type": "password"},
    )


class BitbucketTokenCredentials(BaseModel):
    username: Optional[str] = Field(
        None,
        title="Username",
        description="Leave empty for an Atlassian API token (x-bitbucket-api-token-auth); use 'x-token-auth' for a repository access token.",
        json_schema_extra={"ui:type": "string"},
    )
    token: str = Field(
        ...,
        title="API token",
        description="Atlassian API token with the read:repository:bitbucket scope, or a repository access token.",
        json_schema_extra={"ui:type": "password"},
    )


class GitPublicCredentials(BaseModel):
    """Public repository: no credentials."""
    class Config:
        extra = "allow"


class GitLabConfig(BaseModel):
    """One GitLab instance and, optionally, the groups and projects agents may use.

    The connector calls only this instance's REST API (v4), so it works on an
    air-gapped self-managed GitLab as on gitlab.com.
    """
    instance_url: str = Field(
        "https://gitlab.com",
        title="GitLab URL",
        description=(
            "Address of your GitLab, e.g. https://gitlab.example.com (include the path if GitLab runs under one, "
            "such as https://example.com/gitlab). Leave https://gitlab.com for GitLab.com."
        ),
        json_schema_extra={"ui:type": "string"},
    )
    groups: Optional[str] = Field(
        None,
        title="Groups",
        description=(
            "Optional comma-separated group paths (e.g. analytics, platform/data). Their projects and subgroups "
            "are in scope. Leave Groups and Projects empty to allow every project the signed-in identity can access."
        ),
        json_schema_extra={"ui:type": "string"},
    )
    projects: Optional[str] = Field(
        None,
        title="Projects",
        description="Optional comma-separated project paths (e.g. analytics/dbt/warehouse-models), in addition to Groups.",
        json_schema_extra={"ui:type": "string"},
    )
    verify_ssl: bool = Field(
        True,
        title="Verify SSL",
        description=(
            "Verify GitLab's TLS certificate. For a certificate from an internal certificate authority, add that "
            "authority to the Bag of Words server's trust store instead of turning this off; with it off, tokens "
            "go to a server whose identity is not checked."
        ),
        json_schema_extra={"ui:type": "boolean", "ui:advanced": True},
    )
    include_archived: bool = Field(
        False,
        title="Include archived projects",
        description="List archived projects too.",
        json_schema_extra={"ui:type": "boolean", "ui:advanced": True},
    )

    @field_validator("instance_url")
    @classmethod
    def _instance_url(cls, v):
        from app.data_sources.clients.gitlab_client import normalize_instance_url
        return normalize_instance_url(v)


class GitLabOAuthAppCredentials(BaseModel):
    """An OAuth application registered on the GitLab instance: each user signs in
    with GitLab and the agent acts with that user's own permissions."""
    client_id: str = Field(
        ...,
        title="Application ID",
        description="The Application ID GitLab shows for the OAuth application.",
        json_schema_extra={"ui:type": "string"},
    )
    client_secret: str = Field(
        ...,
        title="Secret",
        description="The application's secret. GitLab shows it once, when the application is created.",
        json_schema_extra={"ui:type": "password"},
    )


class GitLabTokenCredentials(BaseModel):
    """A GitLab access token: personal, project, group or service account."""
    token: str = Field(
        ...,
        title="Access token",
        description=(
            "A personal, group, project or service-account access token. Scope read_api for read-only tools; "
            "api to also comment, approve and open merge requests and issues."
        ),
        json_schema_extra={"ui:type": "password"},
    )


__all__ = [
    "GitLabConfig",
    "GitLabOAuthAppCredentials",
    "GitLabTokenCredentials",
    "GitRepoConfig",
    "GitTokenCredentials",
    "BitbucketTokenCredentials",
    "GitPublicCredentials",
    "SpectrumConfig",
    "SpectrumUserPassCredentials",
    "SpectrumTokenCredentials",
    "BrocadeConfig",
    "BrocadeCredentials",
    "NetAppOntapConfig",
    "NetAppOntapCredentials",
    # Configs
    "PostgreSQLConfig",
    "SQLiteConfig",
    "OracleConfig",
    "SnowflakeConfig",
    "BigQueryConfig",
    "NetSuiteConfig",
    "SQLConfig",
    "PrestoConfig",
    "TrinoConfig",
    "GoogleAnalyticsConfig",
    "GCPConfig",
    "AWSCostConfig",
    "AWSAthenaConfig",
    "VerticaConfig",
    "AwsRedshiftConfig",
    "TableauConfig",
    "DuckDBConfig",
    "PinotConfig",
    "MongoDBConfig",
    "PostHogConfig",
    "CSVConfig",
    "CSVCredentials",
    "DuckDBNoAuthCredentials",
    "DuckDBAwsCredentials",
    "DuckDBGcpCredentials",
    "DuckDBAzureCredentials",
    # Credentials
    "PostgreSQLCredentials",
    "SQLiteCredentials",
    "OracleCredentials",
    "SnowflakeCredentials",
    "SnowflakeKeypairCredentials",
    "BigQueryCredentials",
    "NetSuiteCredentials",
    "SQLCredentials",
    "PrestoCredentials",
    "TrinoCredentials",
    "TrinoTokenCredentials",
    "TrinoKerberosPasswordCredentials",
    "TrinoKerberosCredentials",
    "TrinoKerberosDelegatedCredentials",
    "GoogleAnalyticsCredentials",
    "GCPCredentials",
    "AWSCostCredentials",
    "AWSAthenaCredentials",
    "AWSAthenaDefaultCredentials",
    "BigQueryDefaultCredentials",
    "VerticaCredentials",
    "AwsRedshiftCredentials",
    "TableauPATCredentials",
    "TableauConnectedAppCredentials",
    "DuckDBNoAuthCredentials",
    "DuckDBAwsCredentials",
    "DuckDBGcpCredentials",
    "DuckDBAzureCredentials",
    "AzureDataExplorerCredentials",
    "AzureDataExplorerConfig",
    "MongoDBCredentials",
    "PostHogCredentials",
    # Databricks SQL
    "DatabricksSqlCredentials",
    "DatabricksSqlConfig",
    # Spark Connect
    "SparkConnectNoAuthCredentials",
    "SparkConnectCredentials",
    "SparkConnectConfig",
    # Power BI
    "PowerBICredentials",
    "PowerBIConfig",
    # QVD Files
    "QVDCredentials",
    "QVDConfig",
    # Qlik Sense (live connector)
    "QlikSenseApiKeyCredentials",
    "QlikSenseOAuthM2MCredentials",
    "QlikSenseConfig",
    # Microsoft Fabric
    "MSFabricCredentials",
    "MSFabricConfig",
    # SharePoint / OneDrive / Google Drive (file connectors)
    "SharePointCredentials",
    "SharePointConfig",
    "SharePointOnpremConfig",
    "SharePointOnpremNtlmCredentials",
    "SharePointOnpremKerberosCredentials",
    "OneDriveCredentials",
    "OneDriveConfig",
    "GoogleDriveCredentials",
    "GoogleDriveConfig",
    # Sybase SQL Anywhere
    "SybaseConfig",
    # Teradata
    "TeradataCredentials",
    "TeradataConfig",
    # Timbr
    "TimbrTokenCredentials",
    "TimbrConfig",
    # Sisense
    "SisenseCredentials",
    "SisenseConfig",
    # Priority ERP
    "PriorityErpPatCredentials",
    "PriorityErpBasicCredentials",
    "PriorityErpConfig",
    "SapBusinessOneUserPassCredentials",
    "SapBusinessOneTechnicalUserCredentials",
    "SapBusinessOneConfig",
    # Microsoft Configuration Manager
    "MecmNtlmCredentials",
    "MecmKerberosCredentials",
    "MecmConfig",
    # MCP
    "MCPConfig",
    "MCPNoAuthCredentials",
    "MCPBearerCredentials",
    "MCPBasicCredentials",
    "MCPOAuthAppCredentials",
    # Custom API
    "CustomAPIConfig",
    "CustomAPINoAuthCredentials",
    "CustomAPIBearerCredentials",
    "CustomAPIBasicCredentials",
    "CustomAPIKeyCredentials",
    "CustomAPIOAuthAppCredentials",
    # Cisco APIC
    "CiscoApicConfig",
    "CiscoApicCertificateCredentials",
    "CiscoApicPasswordCredentials",
    # Browser
    "BrowserConfig",
    "BrowserNoAuthCredentials",
]
