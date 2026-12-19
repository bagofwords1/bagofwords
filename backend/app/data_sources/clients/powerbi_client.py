from app.data_sources.clients.progress import discovery_progress, discovery_items, discovery_phase, discovery_summary, IndexingCancelled
from app.data_sources.clients.base import DataSourceClient
from app.ai.code_execution.sql_guard import ReadOnlyViolation
from app.ai.prompt_formatters import Table, TableColumn, ForeignKey, ServiceFormatter
from typing import List, Dict, Optional, Tuple
import requests
from app.core.egress import pinned_request, pinned_session
import pandas as pd
import contextlib
import random
import re
import threading
import time
from urllib.parse import unquote


# Internal Vertipaq columns leaked by COLUMNSTATISTICS(): every table carries a
# hidden 'RowNumber-<GUID>' column that can never be referenced in DAX. If it
# reaches the indexed schema, the LLM sees it as a real column and generates
# queries the engine rejects ("cannot be found or may not be used in this
# expression").
_INTERNAL_COLUMN_RE = re.compile(
    r"^RowNumber-[0-9A-F]{8}(-[0-9A-F]{4}){3}-[0-9A-F]{12}$", re.IGNORECASE
)


def _is_internal_column(column_name: str) -> bool:
    return bool(_INTERNAL_COLUMN_RE.match((column_name or "").strip()))


_GUID_RE = re.compile(r"[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}", re.ASCII)


def _is_guid(value) -> bool:
    return isinstance(value, str) and _GUID_RE.fullmatch(value) is not None


def _clean_table_display_name(table_name: str) -> str:
    """
    Clean up Power BI table names for display.

    SharePoint-connected tables have ugly URL-based names like:
    'https://tenant-my sharepoint com/personal/user/Documents/file xlsx'

    This extracts a cleaner display name (e.g., 'file' or 'Documents_file').
    """
    if not table_name:
        return table_name

    # Detect SharePoint/OneDrive URL patterns (dots already replaced with spaces by Power BI)
    if "sharepoint" in table_name.lower() or table_name.startswith("http"):
        # Try to extract the last meaningful segment from the path
        # Replace spaces back to dots for URL parsing, then decode
        normalized = table_name.replace(" ", ".")

        # Remove protocol and domain
        path = re.sub(r'^https?://[^/]+/', '', normalized)

        # Split by / and get meaningful segments
        segments = [s for s in path.split('/') if s and s.lower() not in ('personal', 'documents', 'sites')]

        if segments:
            # Get the last segment (usually the file name)
            last = segments[-1]
            # Remove file extension if present
            last = re.sub(r'\.(xlsx|xls|csv|txt)$', '', last, flags=re.IGNORECASE)
            # Clean up any remaining encoded chars
            last = unquote(last)
            # Replace dots/underscores with spaces, then clean up
            last = re.sub(r'[._]+', ' ', last).strip()

            if last:
                return last

    return table_name


class QueryDeadlineReached(Exception):
    """An executeQueries request was not sent: the delegated token would
    expire first. Says nothing about the user's access to the model."""


class PowerBIClient(DataSourceClient):
    """
    Power BI client for discovering semantic models and executing DAX queries.

    Auto-discovers all workspaces, datasets (semantic models), and reports
    that the service principal has access to.
    """

    BASE_URL = "https://api.powerbi.com/v1.0/myorg"
    AUTH_URL = "https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token"
    SCOPE = "https://analysis.windows.net/powerbi/api/.default"

    # executeQueries has no cancel: a stopped chart stops waiting and discards
    # the rows, but the query runs to its end on the capacity (measured: a
    # 50 s DAX query stopped at 11 s still ran 50 s). Recorded as the
    # cancellation outcome (app/data_sources/query_cancellation.py).
    source_cancel_unsupported = "Power BI runs the query to the end (executeQueries has no cancel)"

    # Connection-test probe budget: enough to walk past a run of models the
    # caller cannot query (Viewer-only workspaces, live-connection or usage
    # metrics models answer 404) without hammering large tenants. Each probe
    # is one cheap DAX call, and the walk stops at the first success.
    MAX_PROBE_WORKSPACES = 10
    MAX_PROBE_DATASETS = 20

    # Custom tables materialize through a native source rather than SQLAlchemy:
    # there is no cursor and no planner here, only bounded executeQueries
    # responses. See fast/powerbi_source.py for what the endpoint actually does.
    @staticmethod
    def EXTRACTION_SOURCE(client):
        from app.data_sources.fast.powerbi_source import PowerBISource

        return PowerBISource(client)

    @staticmethod
    def render_window(query, column, kind, window):
        """A custom table's refresh window, written into its DAX."""
        from app.data_sources.fast.powerbi_source import window_dax

        return window_dax(query, column, kind, window)

    def __init__(
        self,
        tenant_id: str = None,
        client_id: str = None,
        client_secret: str = None,
        access_token: str = None,
        workspaces: str = None,
    ):
        self.tenant_id = tenant_id
        self.client_id = client_id
        self.client_secret = client_secret
        # Optional comma-separated workspace names or IDs limiting discovery
        # (mirrors the schema filter on the Fabric connector).
        self.workspaces = workspaces
        self._workspace_filter = {
            w.strip().lower() for w in (workspaces or "").split(",") if w.strip()
        }

        self._access_token: Optional[str] = access_token
        self._http: Optional[requests.Session] = None
        # A delegated (per-user OBO) identity was handed a token at construction;
        # the service principal is built from client_id/secret and mints its own.
        # Only a delegated identity has user-cached permissions worth flushing.
        self._delegated: bool = access_token is not None
        # RefreshUserPermissions is account-wide and idempotent — fire it at most
        # once per client instance (guarded here, invoked from get_schemas).
        self._perms_refreshed: bool = False
        # Whether this deployment's executeQueries endpoint accepts DAX INFO
        # functions (used to read model relationships without admin scope).
        # None = untried; False = the endpoint rejected them, so stop paying a
        # request per dataset to rediscover that. Support is deployment-
        # dependent, so this is measured once per client rather than assumed.
        self._info_functions_supported: Optional[bool] = None

        # Persisted schema metadata injected via attach_table_metadata():
        # schema table name ("Dataset/Table") -> the table's `powerbi` metadata
        # dict ({datasetId, workspaceId, ...}). Lets execute_query resolve the
        # dataset GUID as a dict lookup instead of re-crawling the tenant.
        self._table_metadata_map: Dict[str, Dict] = {}
        self._table_metadata_attached: bool = False
        # The semantic model a custom table's DAX runs against, when the admin
        # pinned one ({datasetId, workspaceId, datasetName}). None means the
        # extraction source resolves it from the tables the DAX references.
        self.extraction_target: Optional[Dict] = None
        self._blocked_tables_by_dataset: dict[str, dict[str, str]] = {}
        # Live-discovery cache: get_schemas() is a full tenant crawl (workspaces,
        # datasets, admin scan, COLUMNSTATISTICS) — run it at most once per
        # client instance.
        self._schemas_cache: Optional[List[Table]] = None
        # Per-run diagnostics: datasets that were listed but produced no schema
        # (no Build permission, RLS, DirectLake, ...). Populated by get_schemas()
        # and surfaced via index_stats() so the indexing job can report which
        # semantic models were found-but-unreadable instead of dropping them
        # silently. Each entry: {datasetId, datasetName, workspaceId,
        # workspaceName, reason}.
        self.discovery_diagnostics: List[Dict] = []
        # Names of the semantic models behind those diagnostics, reported via
        # unindexed_table_prefixes() so a refresh skips them without pruning
        # tables an earlier run indexed for them.
        self._unread_models: set = set()
        # Known models whose access this run did not settle (probe cap, or
        # Power BI throttled/failed the probe): kept as they were, see
        # unprobed_dataset_ids().
        self._unprobed_dataset_ids: set = set()
        # While set, every executeQueries attempt `_request` sends (retries
        # included) first takes a rate token from `bucket` (if any) and is
        # refused past `deadline` (see `_query_gate`).
        self._query_gate: Optional[Dict] = None
        # Models an executeQueries request failed for this run in a way that
        # says nothing about access (throttled or 5xx after retries, network
        # error, token expired or about to): see `_note_inconclusive`.
        self._inconclusive_reads: set = set()
        # Workspaces this identity has no role in, but whose datasets it can
        # still query item-level. Populated lazily on a 401/403 from the
        # workspace-scoped endpoint; makes the tenant-level URL sticky so the
        # fallback is paid once per workspace, not once per query.
        self._tenant_scoped_workspaces: set = set()

    def attach_table_metadata(self, tables: List[Dict]) -> None:
        """Inject persisted table metadata (from the indexed schema catalog).

        `tables` is a list of {"name": <schema table name>, "metadata_json": {...}}
        entries. Only entries carrying `powerbi.datasetId` are kept. Called by
        DataSourceService.construct_clients so query-time table_name resolution
        needs zero API calls.
        """
        mapping: Dict[str, Dict] = {}
        for t in tables or []:
            try:
                name = (t.get("name") or "").strip()
                meta = t.get("metadata_json") or {}
                pbi = meta.get("powerbi") if isinstance(meta, dict) else None
                if name and isinstance(pbi, dict) and pbi.get("datasetId"):
                    mapping[name] = pbi
            except Exception:
                continue
        self._table_metadata_map = mapping
        # Once the platform has handed us its activated-table map, that map
        # is the whole set of query targets: a name outside it is a table the
        # agent manager did not activate, and a live tenant crawl must not
        # quietly resolve it anyway.
        self._table_metadata_attached = True

    def attach_blocked_table_metadata(self, tables: list[dict]) -> None:
        """Inject the catalog's NOT-activated tables (same shape as
        `attach_table_metadata`). Activation is per `Dataset/Table`, but a DAX
        query addresses a whole dataset — so a query targeting an activated
        table could still read a sibling table the agent manager left out.
        With this map `execute_query` refuses a DAX body that references such a
        table. Called by DataSourceService.construct_clients."""
        blocked: dict[str, dict[str, str]] = {}
        for t in tables or []:
            try:
                name = (t.get("name") or "").strip()
                meta = t.get("metadata_json") or {}
                pbi = meta.get("powerbi") if isinstance(meta, dict) else None
                if not (name and isinstance(pbi, dict) and pbi.get("datasetId")):
                    continue
                table_name = str(pbi.get("tableName") or name.split("/", 1)[-1]).strip()
                if table_name:
                    blocked.setdefault(str(pbi["datasetId"]), {})[table_name] = name
            except Exception:
                continue
        self._blocked_tables_by_dataset = blocked

    def _activated_tables_in_dataset(self, dataset_id: str) -> list[str]:
        out = []
        for name, meta in (self._table_metadata_map or {}).items():
            if str(meta.get("datasetId") or "") == str(dataset_id):
                out.append(name)
        return sorted(out)

    # DAX lexer for the activation guard. One token per match; group names
    # say what it was. Order matters: comments and strings first so their
    # contents never surface as identifiers.
    _DAX_TOKEN_RE = re.compile(
        r"(?P<block_comment>/\*.*?\*/)"
        r"|(?P<line_comment>(?://|--)[^\n]*)"
        r"|(?P<string>\"(?:[^\"]|\"\")*\")"
        r"|(?P<quoted>'(?:[^']|'')*')"
        r"|(?P<bracket>\[[^\]]*\])"
        r"|(?P<word>[A-Za-z_][A-Za-z0-9_]*)"
        r"|(?P<other>\S)",
        re.DOTALL,
    )

    @classmethod
    def _dax_table_references(cls, dax: str) -> set[str]:
        """Lower-cased table names a DAX text references.

        A table is referenced either as a quoted identifier ('Sales Orders')
        or as a bare word that is not a function call — in DAX a bare word
        followed by `(` is always a function, and every other bare word in
        expression position (`EVALUATE T`, `T[col]`, `FUNC(T, ...)`,
        `T ORDER BY ...`, `START AT`, a DEFINE block) names a table or a
        variable. Comments, string literals and bracketed column / measure
        names are lexed away, so nothing inside them counts. Variables that
        happen to share a blocked table's name are reported as references
        (conservative)."""
        refs: set[str] = set()
        tokens = [
            (m.lastgroup, m.group())
            for m in cls._DAX_TOKEN_RE.finditer(dax or "")
            if m.lastgroup not in ("block_comment", "line_comment", "string")
        ]
        for i, (kind, text) in enumerate(tokens):
            if kind == "quoted":
                refs.add(text[1:-1].replace("''", "'").strip().lower())
            elif kind == "word":
                nxt = tokens[i + 1][1] if i + 1 < len(tokens) else ""
                if nxt != "(":
                    refs.add(text.lower())
        return refs

    def _assert_dax_tables_activated(self, dax: str, dataset_id: str | None) -> None:
        """Refuse a DAX body that references a table of `dataset_id` the agent
        manager did not activate. Table references are found by lexing the
        DAX (see `_dax_table_references`), so every clause — EVALUATE, ORDER
        BY, START AT, DEFINE/VAR/MEASURE — and every expression position is
        covered, while comments and string literals are ignored."""
        if not dataset_id or not dax:
            return
        blocked = (getattr(self, "_blocked_tables_by_dataset", None) or {}).get(str(dataset_id))
        if not blocked:
            return
        activated = {
            str(meta.get("tableName") or name.split("/", 1)[-1]).strip().lower()
            for name, meta in (self._table_metadata_map or {}).items()
            if str(meta.get("datasetId") or "") == str(dataset_id)
        }
        refs = self._dax_table_references(dax)
        hits = sorted({
            schema_name
            for table_name, schema_name in blocked.items()
            # same internal name activated via another row → not blocked
            if table_name.lower() not in activated and table_name.lower() in refs
        })
        if hits:
            allowed = self._activated_tables_in_dataset(dataset_id)
            raise ValueError(
                f"DAX references table(s) not activated for this agent: {', '.join(hits)}. "
                "Only activated tables may be queried. Activated tables in this semantic model: "
                f"{', '.join(allowed) if allowed else '(none)'}. Rewrite the query using only those."
            )

    def _resolve_ids_from_metadata(self, table_name: str) -> Optional[Dict]:
        """Resolve a table reference to its `powerbi` metadata using the
        attached map. Matches the exact schema name first, then falls back to
        case-insensitive and tableName/datasetName/datasetId matches."""
        if not table_name or not self._table_metadata_map:
            return None
        pbi = self._table_metadata_map.get(table_name)
        if pbi:
            return pbi
        lowered = table_name.strip().lower()
        matches = [meta for name, meta in self._table_metadata_map.items()
                   if name.strip().lower() == lowered]
        if not matches:
            matches = [meta for meta in self._table_metadata_map.values() if lowered and lowered in (
                str(meta.get("tableName") or "").strip().lower(),
                str(meta.get("datasetName") or "").strip().lower(),
                str(meta.get("datasetId") or "").strip().lower(),
            )]
        if len({(m.get("workspaceId"), m.get("datasetId")) for m in matches}) > 1:
            raise ValueError(f"Ambiguous Power BI reference '{table_name}'; use the exact schema table name.")
        return matches[0] if matches else None

    def connect(self):
        """
        Authenticate with Azure AD and obtain an access token for Power BI API.
        Reuses cached token if already authenticated.
        """
        if self._http and self._access_token:
            return

        # If a delegated access_token was provided, just set up the session
        if self._access_token:
            self._http = pinned_session()
            return

        auth_url = self.AUTH_URL.format(tenant_id=self.tenant_id)
        payload = {
            "grant_type": "client_credentials",
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "scope": self.SCOPE,
        }

        resp = pinned_request("POST", auth_url, data=payload, timeout=30)
        if resp.status_code >= 300:
            raise RuntimeError(f"Failed to authenticate with Azure AD: HTTP {resp.status_code} {resp.text}")

        data = resp.json()
        token = data.get("access_token")
        if not token:
            raise RuntimeError("Authentication did not return access token")

        self._access_token = token
        self._http = pinned_session()

    def refresh_user_permissions(self) -> bool:
        """Force Power BI to re-evaluate THIS user's cached permissions.

        Power BI serves workspace/dataset permissions from a replicated cache,
        so a grant or revocation made in the portal lags by an unbounded window
        — the Get Groups reference warns "user permissions for workspaces take
        time to get updated and may not be immediately available". During that
        window a just-revoked user still reads rows they should not, and a
        just-granted user sees nothing. This is Microsoft's documented flush.

        Fired once per client, only for a delegated (per-user) identity: a
        service principal has no user permission cache, and the effect is
        account-wide so repeating it is waste. Best-effort — a failure here must
        never break discovery, so the caller proceeds regardless. Note the flush
        is asynchronous on Microsoft's side; it reliably freshens the user's
        NEXT queries (the security-critical path) and usually the crawl that
        follows it in this same request.

        SINGLE ATTEMPT on purpose: this endpoint is aggressively rate-limited
        (429 with a ~30s Retry-After). Letting the shared `_request` backoff loop
        retry would block the overlay sync — and thus interactive sign-in /
        reload — for up to a minute on a call we do not even need to succeed. A
        429 here just means the cache was flushed recently, which is fine; move
        on immediately.
        """
        if not self._delegated or self._perms_refreshed:
            return False
        self._perms_refreshed = True
        try:
            self.connect()
            resp = self._request(
                "POST", f"{self.BASE_URL}/RefreshUserPermissions",
                timeout=30, max_attempts=1,
            )
            return resp.status_code < 300
        except IndexingCancelled:
            raise
        except Exception:
            return False

    def test_connection(self) -> Dict:
        """
        Validate credentials and API access.

        The DAX probe classifies failures by which layer answered, not by
        message text: a 401/403 is a real permission problem, while ANY
        response from the Analysis Services engine (including "model has no
        tables") proves auth, routing, and query access all work. Probes
        several datasets so one empty/system model can't fail the test.
        """
        # Phase 1: Authenticate
        try:
            self.connect()
        except Exception as e:
            return {
                "success": False,
                "message": f"Authentication failed: {e}",
            }

        # Phase 2: List workspaces (applies the configured workspace filter).
        # Without a filter, only the first page is fetched to stay fast.
        try:
            workspaces = self.list_workspaces(first_page_only=not self._workspace_filter)
        except Exception as e:
            return {
                "success": False,
                "message": f"Failed to list workspaces: {e}",
            }

        if not workspaces:
            # No workspace ROLE anywhere is normal for an end user under RLS —
            # they are kept out of workspaces on purpose. Before failing them,
            # check the known catalog for a model they can query item-level.
            ok, detail = self._probe_known_catalog()
            if ok:
                return {
                    "success": True,
                    "message": (
                        "Connected to Power BI. You have no workspace role, but query access "
                        f"was verified on {detail}."
                    ),
                    "workspaces": 0,
                }
            if self._workspace_filter:
                return {
                    "success": False,
                    "message": (
                        f"Connected, but none of the configured workspaces ({self.workspaces}) were found. "
                        "Check the names/IDs and ensure the service principal is a Member/Contributor of those workspaces."
                    ),
                    "connectivity": True,
                }
            return {
                "success": False,
                "message": (
                    "Connected, but no workspace or semantic model was reachable with this identity. "
                    "For a service principal, ensure it is a Member/Contributor of at least one workspace. "
                    "For a personal sign-in, ask an admin for Build permission on the semantic models you need."
                ),
                "connectivity": True,
            }

        # Phase 3: Probe datasets across workspaces until one query reaches the engine
        probed = 0
        datasets_seen = 0
        engine_details: List[str] = []   # engine answered, model unqueryable (empty, RLS, ...)
        skipped: List[str] = []          # 404 on executeQueries: no Build, or not a queryable model
        permission_error: Optional[str] = None
        # True when `permission_error` carries a cause Power BI named itself.
        # The generic advice below is written for an unknown refusal, and on a
        # model we KNOW is RLS-protected its first suggestion — make the
        # identity a workspace Member — silently disables RLS (see
        # docs/feedback-loops/powerbi-obo-rls.md). A named cause is reported
        # as the fact it is, with nothing appended.
        permission_error_named = False
        last_error: Optional[str] = None

        for ws in workspaces[: self.MAX_PROBE_WORKSPACES]:
            if probed >= self.MAX_PROBE_DATASETS:
                break
            ws_id = ws.get("id")
            ws_name = ws.get("name") or ws_id
            try:
                ds_list = self.list_datasets(ws_id)
            except Exception as e:
                last_error = f"Failed to list datasets in workspace '{ws_name}': {e}"
                continue
            datasets_seen += len(ds_list)

            for ds in ds_list:
                if probed >= self.MAX_PROBE_DATASETS:
                    break
                probed += 1
                ds_name = ds.get("name") or ds.get("id")
                outcome, detail = self._probe_dataset_query(ws_id, ds.get("id"))

                if outcome == "ok":
                    return {
                        "success": True,
                        "message": (
                            f"Connected to Power BI. Verified query access on dataset "
                            f"'{ds_name}' in workspace '{ws_name}'."
                        ),
                        "workspaces": len(workspaces),
                        "datasets": datasets_seen,
                    }
                if outcome == "engine":
                    # The semantic engine answered — credentials and query
                    # access are proven; only this particular model is
                    # unqueryable (empty, OLS-hidden tables, RLS, ...).
                    engine_details.append(f"'{ds_name}' ({ws_name}): {detail}")
                elif outcome == "forbidden":
                    # A cause Power BI named outranks a later bare 401: probing
                    # one more workspace must not overwrite the one refusal we
                    # can actually explain.
                    if not permission_error_named:
                        permission_error = f"dataset '{ds_name}' in workspace '{ws_name}': {detail}"
                        permission_error_named = detail in self._NAMED_DENIALS.values()
                elif outcome == "error":
                    last_error = f"dataset '{ds_name}' in workspace '{ws_name}': {detail}"
                elif outcome == "skip":
                    # 404 from executeQueries on a dataset the listing just
                    # returned. Power BI hides a model behind 404 (not 403)
                    # when a personal sign-in has no Build permission on it,
                    # and answers 404 for models that endpoint cannot serve
                    # (live connections, usage metrics, push datasets). Keep
                    # the name: if nothing else is queryable it is the only
                    # clue the user gets.
                    skipped.append(f"'{ds_name}' ({ws_name})")

        if engine_details:
            # Query access verified — every probed model just had nothing to query.
            return {
                "success": True,
                "message": (
                    f"Connected to Power BI ({len(workspaces)} workspace(s), {datasets_seen} dataset(s)). "
                    f"Query access verified, but the {len(engine_details)} probed model(s) were empty or "
                    f"not queryable: {'; '.join(engine_details[:3])}"
                ),
                "workspaces": len(workspaces),
                "datasets": datasets_seen,
            }

        if permission_error:
            # The probed workspaces were all forbidden — but the identity may
            # still hold Build on a model elsewhere in the known catalog. That
            # is the whole point of a delegated connection, so check before
            # reporting a permission failure.
            ok, detail = self._probe_known_catalog()
            if ok:
                return {
                    "success": True,
                    "message": f"Connected to Power BI. Verified query access on {detail}.",
                }
            if permission_error_named:
                return {
                    "success": False,
                    "message": f"Connected, but {permission_error}.",
                    "connectivity": True,
                }
            return {
                "success": False,
                "message": (
                    f"Connected but not authorized to query {permission_error}. "
                    "Ensure the service principal is a Member or Contributor of the workspace "
                    "(Viewer is not enough), and that 'Allow service principals to use Power BI APIs' "
                    "is enabled in the tenant settings. If this is a personal sign-in, you need "
                    "Build permission on the semantic model (and, on an RLS model, membership of an RLS role)."
                ),
                "connectivity": True,
            }

        if datasets_seen == 0:
            return {
                "success": False,
                "message": (
                    f"Connected to {len(workspaces)} workspace(s) but found no datasets. "
                    "Ensure the service principal is a Member/Contributor of workspaces that contain semantic models."
                ),
                "connectivity": True,
            }

        if last_error:
            return {
                "success": False,
                "message": f"Connected but could not verify query access: {last_error}",
                "connectivity": True,
            }

        # Every probed model answered 404. The identity can SEE workspaces
        # (a Viewer role is enough for that) but cannot query anything it
        # walked past. That says nothing about the models this connection is
        # actually indexed on — a user holding Build on those alone is the
        # normal delegated shape — so check the catalog before failing, the
        # same way the no-workspace and forbidden branches do.
        ok, detail = self._probe_known_catalog()
        if ok:
            return {
                "success": True,
                "message": f"Connected to Power BI. Verified query access on {detail}.",
                "workspaces": len(workspaces),
                "datasets": datasets_seen,
            }
        shown = "; ".join(skipped[:5])
        more = f" and {len(skipped) - 5} more" if len(skipped) > 5 else ""
        return {
            "success": False,
            "message": (
                f"Connected to {len(workspaces)} workspace(s), but none of the {len(skipped)} probed "
                f"semantic model(s) could be queried with this identity (Power BI answered 404 for "
                f"{shown}{more}). For a personal sign-in this usually means no Build permission: ask "
                "an admin for Build on the semantic models this connection uses, or a Member/Contributor "
                "role on their workspace (Viewer is not enough). Live-connection, usage-metrics and "
                "push datasets cannot be queried through the REST API at all."
            ),
            "connectivity": True,
        }

    def _probe_known_catalog(self, limit: int = 10) -> Tuple[bool, str]:
        """Is ANY model in the indexed catalog queryable by this identity?

        The workspace crawl only sees workspaces the caller holds a role in, so
        it cannot speak for an identity whose access is item-level — the normal
        shape under RLS. The stored catalog (attached via attach_table_metadata)
        supplies the dataset IDs to try; a single success proves query access.
        Returns (ok, human-readable detail).
        """
        seen: Dict[str, str] = {}
        for meta in (self._table_metadata_map or {}).values():
            ds_id = meta.get("datasetId")
            if ds_id and ds_id not in seen:
                seen[ds_id] = meta.get("datasetName") or ds_id
            if len(seen) >= limit:
                break
        for ds_id, ds_name in seen.items():
            queryable, _cause = self._can_query_dataset(ds_id)
            if queryable:
                return True, f"semantic model '{ds_name}'"
        return False, ""

    def _probe_dataset_query(self, workspace_id: str, dataset_id: str) -> Tuple[str, str]:
        """
        Run a minimal DAX query against one dataset and classify the outcome
        by which layer answered:

          - "ok":        query succeeded
          - "engine":    the AS engine answered with a model-level error
                         (empty model, OLS/RLS, invalid state) — query access
                         itself is proven
          - "forbidden": 401/403 — a real permission problem
          - "skip":      404 — stale/deleted dataset, try another
          - "error":     anything else (5xx, network, ...)
        """
        try:
            url = f"{self.BASE_URL}/groups/{workspace_id}/datasets/{dataset_id}/executeQueries"
            body = {
                "queries": [{"query": "EVALUATE ROW(\"test\", 1)"}],
                "serializerSettings": {"includeNulls": True},
            }
            resp = self._request("POST", url, json_body=body, timeout=30)

            if resp.status_code < 300:
                return "ok", ""
            if resp.status_code in (401, 403):
                return "forbidden", (
                    self._named_denial(resp)
                    or self._extract_pbi_error(resp)
                    or f"HTTP {resp.status_code}"
                )
            if resp.status_code == 404:
                return "skip", "HTTP 404"

            detail = self._extract_pbi_error(resp)
            if detail:
                # A structured pbi.error means the request authenticated and
                # reached the semantic engine; the model itself is the problem.
                return "engine", detail
            return "error", f"HTTP {resp.status_code} {resp.text[:300]}"
        except Exception as e:
            return "error", str(e)

    @staticmethod
    def _extract_pbi_error(resp) -> str:
        """Pull the human-readable detail out of a Power BI error response."""
        try:
            err = (resp.json() or {}).get("error", {})
            pbi_err = err.get("pbi.error", {})
            for d in pbi_err.get("details", []):
                val = (d.get("detail") or {}).get("value", "")
                if val:
                    return val
            return err.get("message") or ""
        except Exception:
            return ""

    # Refusals Power BI names itself, and what to tell the user about each.
    # Only codes the tenant actually returns belong here — the point of this
    # map is that every sentence in it is something Power BI stated, not
    # something we inferred from a status line. Measured live against a real
    # tenant, see docs/feedback-loops/powerbi-obo-rls.md.
    _NAMED_DENIALS = {
        "RLSNotAuthorizedForModel": (
            "blocked by row-level security (RLS) — this identity is not a member "
            "of any row-level-security role on this model"
        ),
    }

    @classmethod
    def _named_denial(cls, resp) -> str:
        """The refusal Power BI NAMED, or "" when it named none.

        A denial under row-level security answers 401 carrying only
        ``{"error": {"code": "RLSNotAuthorizedForModel"}}`` — no message, no
        details — so every reader of ``message`` alone reported a bare
        "HTTP 401" and sent the user to ask for Build permission they already
        hold. The code is the one place the real cause is stated.

        Deliberately returns "" for a bare 401: a service principal is refused
        on an RLS model with no code at all (same doc), so naming RLS there
        would be a guess dressed up as a diagnosis. Callers keep their existing
        wording when this is empty.
        """
        try:
            err = (resp.json() or {}).get("error", {})
            code = err.get("code") or (err.get("pbi.error") or {}).get("code") or ""
        except Exception:
            return ""
        return cls._NAMED_DENIALS.get(code, "")

    def list_workspaces(self, first_page_only: bool = False) -> List[Dict]:
        """
        List workspaces (groups) the service principal has access to,
        restricted to the configured `workspaces` filter when one is set
        (matches on workspace name or ID, case-insensitive).
        """
        discovery_phase('listing_workspaces')
        self.connect()
        url = f"{self.BASE_URL}/groups"

        results: List[Dict] = []
        while url:
            resp = self._request("GET", url, timeout=30)
            if resp.status_code >= 300:
                raise RuntimeError(f"Failed to list workspaces: HTTP {resp.status_code} {resp.text}")

            payload = resp.json() or {}
            items = payload.get("value") or []
            for ws in items:
                if not self._workspace_allowed(ws):
                    continue
                results.append({
                    "id": ws.get("id"),
                    "name": ws.get("name"),
                    "type": ws.get("type"),
                    "isOnDedicatedCapacity": ws.get("isOnDedicatedCapacity"),
                })
            # With a filter, stop early once every configured workspace is found
            if self._workspace_filter and len(results) >= len(self._workspace_filter):
                break
            if first_page_only:
                break
            url = payload.get("@odata.nextLink")

        return results

    def _workspace_allowed(self, ws: Dict) -> bool:
        """Check a workspace against the configured filter (name or ID)."""
        if not self._workspace_filter:
            return True
        ws_id = (ws.get("id") or "").strip().lower()
        ws_name = (ws.get("name") or "").strip().lower()
        return ws_id in self._workspace_filter or ws_name in self._workspace_filter

    def list_datasets(self, workspace_id: str) -> List[Dict]:
        """
        List all datasets (semantic models) in a workspace.
        """
        self.connect()
        url = f"{self.BASE_URL}/groups/{workspace_id}/datasets"

        results: List[Dict] = []
        while url:
            resp = self._request("GET", url, timeout=30)
            if resp.status_code >= 300:
                raise RuntimeError(f"Failed to list datasets: HTTP {resp.status_code} {resp.text}")

            payload = resp.json() or {}
            items = payload.get("value") or []
            for ds in items:
                results.append({
                    "id": ds.get("id"),
                    "name": ds.get("name"),
                    "configuredBy": ds.get("configuredBy"),
                    "isRefreshable": ds.get("isRefreshable"),
                    "isOnPremGatewayRequired": ds.get("isOnPremGatewayRequired"),
                    "webUrl": ds.get("webUrl"),
                    # Row-level security markers. These come free with the
                    # listing we already make — no admin scope, no extra call —
                    # and they are the ONLY reliable signal that results may be
                    # row-filtered. RLS filtering itself is undetectable: a
                    # filtered query returns HTTP 200 with fewer rows, which is
                    # indistinguishable from a genuinely small result.
                    "isEffectiveIdentityRequired": ds.get("isEffectiveIdentityRequired"),
                    "isEffectiveIdentityRolesRequired": ds.get("isEffectiveIdentityRolesRequired"),
                })
            url = payload.get("@odata.nextLink")

        return results

    def list_reports(self, workspace_id: str) -> List[Dict]:
        """
        List all reports in a workspace.
        """
        self.connect()
        url = f"{self.BASE_URL}/groups/{workspace_id}/reports"

        results: List[Dict] = []
        while url:
            resp = self._request("GET", url, timeout=30)
            if resp.status_code >= 300:
                raise RuntimeError(f"Failed to list reports: HTTP {resp.status_code} {resp.text}")

            payload = resp.json() or {}
            items = payload.get("value") or []
            for rpt in items:
                results.append({
                    "id": rpt.get("id"),
                    "name": rpt.get("name"),
                    "datasetId": rpt.get("datasetId"),
                    "webUrl": rpt.get("webUrl"),
                    "reportType": rpt.get("reportType"),
                })
            url = payload.get("@odata.nextLink")

        return results

    def get_dataset_tables(self, workspace_id: str, dataset_id: str) -> tuple:
        """
        Get tables and columns for a single dataset.
        Uses COLUMNSTATISTICS (no relationships) with REST API fallback.
        For bulk discovery with relationships, use _batch_admin_scan() instead.

        Returns:
            tuple: (tables_list, relationships_list)
        """
        tables, rels, _ = self.get_dataset_tables_with_reason(workspace_id, dataset_id)
        return tables, rels

    def get_dataset_tables_with_reason(self, workspace_id: str, dataset_id: str) -> tuple:
        """
        Like get_dataset_tables, but also returns a human-readable reason when
        no tables could be introspected. Lets discovery record *why* a semantic
        model produced no schema (no Build permission, RLS, DirectLake, ...)
        instead of dropping it silently.

        Returns:
            tuple: (tables_list, relationships_list, reason_or_None)
                   reason is None on success, else a short diagnostic string.
        """
        self.connect()
        headers = self._build_headers()

        # Primary: one request for columns + types + measures + relationships.
        tables, rels, meta_reason = self._get_model_metadata_via_dax(workspace_id, dataset_id)
        if tables:
            self._add_relationship_key_columns(tables, rels)
            return tables, rels, None

        # Fallback for endpoints that reject DAX INFO functions: COLUMNSTATISTICS
        # gives column names only (no types, no measures), so relationships need
        # their own request here.
        tables, _, stats_reason = self._get_tables_via_column_stats_with_reason(
            workspace_id, dataset_id
        )
        if tables:
            rels = self._get_relationships_via_dax(workspace_id, dataset_id)
            self._add_relationship_key_columns(tables, rels)
            return tables, rels, None

        # Fallback: REST API /tables (only works for Push datasets)
        url = f"{self.BASE_URL}/groups/{workspace_id}/datasets/{dataset_id}/tables"
        resp = self._http.get(url, headers=headers, timeout=30)
        if resp.status_code < 300:
            rest_tables = (resp.json() or {}).get("value") or []
            if rest_tables and any(t.get("columns") for t in rest_tables):
                rels = self._get_relationships_via_dax(workspace_id, dataset_id)
                self._add_relationship_key_columns(rest_tables, rels)
                return rest_tables, rels, None

        # Nothing worked. Prefer the COLUMNSTATISTICS reason (most informative),
        # then the metadata-query reason; fall back to describing the REST attempt.
        reason = stats_reason or meta_reason or (
            f"table introspection returned no columns (REST /tables HTTP {resp.status_code})"
        )
        return [], [], reason

    def _get_tables_via_column_stats(self, workspace_id: str, dataset_id: str) -> tuple:
        """Back-compat wrapper: (tables, relationships) without the reason."""
        tables, rels, _ = self._get_tables_via_column_stats_with_reason(
            workspace_id, dataset_id
        )
        return tables, rels

    def _get_tables_via_column_stats_with_reason(self, workspace_id: str, dataset_id: str) -> tuple:
        """
        Get table/column metadata using DAX COLUMNSTATISTICS() function.
        Works for most imported and DirectQuery datasets.

        Returns:
            tuple: (tables_list, relationships_list, reason_or_None) - relationships
                   always empty for this method; reason is None on success, else a
                   short diagnostic (the Power BI error, or "empty result").
        """
        import logging

        try:
            # COLUMNSTATISTICS() returns: Table Name, Column Name, Min, Max, Cardinality, Max Length
            stats_dax = "EVALUATE COLUMNSTATISTICS()"
            stats_df = self._execute_dax_internal(workspace_id, dataset_id, stats_dax)
            if stats_df.empty:
                return [], [], "COLUMNSTATISTICS returned no rows"

            # Build tables structure from column stats
            tables_dict: Dict[str, Dict] = {}

            for _, row in stats_df.iterrows():
                table_name = str(row.get("Table Name", ""))
                col_name = str(row.get("Column Name", ""))

                if not table_name or not col_name:
                    continue

                # Skip internal/system tables
                if self._is_system_table(table_name):
                    continue

                # Skip internal engine columns (RowNumber-<GUID>): not
                # queryable in DAX, must not reach the indexed schema.
                if _is_internal_column(col_name):
                    continue

                if table_name not in tables_dict:
                    tables_dict[table_name] = {"name": table_name, "columns": [], "measures": []}

                tables_dict[table_name]["columns"].append({
                    "name": col_name,
                    "dataType": "unknown",  # COLUMNSTATISTICS doesn't return data type
                })

            # No relationships available via COLUMNSTATISTICS
            if not tables_dict:
                return [], [], "COLUMNSTATISTICS returned only system tables"
            return list(tables_dict.values()), [], None

        except Exception as e:
            logging.warning(f"COLUMNSTATISTICS failed for dataset {dataset_id}: {e}")
            return [], [], f"COLUMNSTATISTICS failed: {self._short_error(e)}"

    @staticmethod
    def _short_error(e: Exception) -> str:
        """Condense a raised error into a short, log-safe reason.

        Power BI distinguishes the failure modes by error code, and the
        distinction is actionable — "join an RLS role" and "get Build
        permission" are different requests to a different person. Collapsing
        them into one message sent every denied user down the wrong path.
        """
        msg = str(e)
        if "RLSNotAuthorizedForModel" in msg:
            return PowerBIClient._NAMED_DENIALS["RLSNotAuthorizedForModel"]
        if "PowerBIEntityNotFound" in msg:
            return "no access to this semantic model (not shared with this identity)"
        if "HTTP 401" in msg or "HTTP 403" in msg:
            return "not authorized to query (Build permission required, or RLS with no effective identity)"
        return msg[:200]

    # Relationships, expressed as a DAX projection over the model's own
    # metadata. SELECTCOLUMNS keeps the payload to the six fields we map,
    # instead of the ~15 INFO.VIEW.RELATIONSHIPS returns.
    _RELATIONSHIPS_DAX = """EVALUATE
SELECTCOLUMNS(
    INFO.VIEW.RELATIONSHIPS(),
    "FromTable", [FromTable],
    "FromColumn", [FromColumn],
    "ToTable", [ToTable],
    "ToColumn", [ToColumn],
    "IsActive", [IsActive],
    "CrossFilteringBehavior", [CrossFilteringBehavior]
)"""

    # The whole model's metadata in ONE request: columns (with real data types,
    # hidden flags and data categories), measures, and relationships, UNIONed
    # into a single projection. executeQueries accepts only one query per call,
    # so the alternative is three round-trips per dataset — and discovery is
    # rate-limited (~120 requests/min/user, shared with the user's real
    # queries), which on a tenant with thousands of semantic models is the
    # difference between minutes and hours. Same call budget as the
    # COLUMNSTATISTICS-only discovery it replaces.
    _MODEL_METADATA_DAX = """EVALUATE
UNION(
    SELECTCOLUMNS(INFO.VIEW.COLUMNS(),
        "Kind", "C", "Tbl", [Table], "Name", [Name],
        "Info1", [DataType], "Info2", [DataCategory], "Flag", [IsHidden]),
    SELECTCOLUMNS(INFO.VIEW.MEASURES(),
        "Kind", "M", "Tbl", [Table], "Name", [Name],
        "Info1", [DataType], "Info2", "", "Flag", [IsHidden]),
    SELECTCOLUMNS(INFO.VIEW.RELATIONSHIPS(),
        "Kind", "R", "Tbl", [FromTable], "Name", [FromColumn],
        "Info1", [ToTable], "Info2", [ToColumn], "Flag", [IsActive])
)"""

    @staticmethod
    def _truthy(value) -> bool:
        """executeQueries serializes booleans inconsistently across models."""
        if isinstance(value, str):
            return value.strip().lower() not in ("", "false", "0", "no")
        return bool(value)

    def _get_model_metadata_via_dax(self, workspace_id: str, dataset_id: str) -> tuple:
        """Read columns + data types + measures + relationships in one request.

        This is the primary discovery path. It supersedes COLUMNSTATISTICS,
        which returns neither data types (every column indexed as "unknown"),
        nor measures (a semantic model's actual business logic), nor
        relationships — leaving the agent to write DAX against an untyped,
        join-less, measure-less schema.

        Verified against a live tenant: on an RLS-protected model this is
        refused with exactly the same 401 as COLUMNSTATISTICS, so replacing the
        older probe does not risk indexing a model the identity cannot query.

        Returns:
            tuple: (tables_list, relationships_list, reason_or_None)
        """
        import logging

        if self._info_functions_supported is False:
            return [], [], "DAX INFO functions unsupported on this endpoint"

        try:
            df = self._execute_dax_internal(workspace_id, dataset_id, self._MODEL_METADATA_DAX)
        except Exception as e:
            msg = str(e)
            per_dataset = any(code in msg for code in ("HTTP 401", "HTTP 403", "HTTP 404"))
            if not per_dataset:
                self._info_functions_supported = False
                logging.info(
                    "PowerBI: executeQueries rejected DAX INFO functions (%s) — "
                    "falling back to COLUMNSTATISTICS (no types, measures or relationships)",
                    self._short_error(e),
                )
            return [], [], f"model metadata query failed: {self._short_error(e)}"

        self._info_functions_supported = True
        if df.empty:
            return [], [], "model metadata query returned no rows"

        tables_dict: Dict[str, Dict] = {}
        relationships: List[Dict] = []

        def _table(name: str) -> Optional[Dict]:
            if not name or self._is_system_table(name):
                return None
            if name not in tables_dict:
                tables_dict[name] = {"name": name, "columns": [], "measures": []}
            return tables_dict[name]

        for _, row in df.iterrows():
            kind = str(row.get("Kind") or "")
            tbl_name = str(row.get("Tbl") or "")
            name = str(row.get("Name") or "")
            info1 = row.get("Info1")
            info2 = row.get("Info2")
            flag = row.get("Flag")

            if kind == "C":
                tbl = _table(tbl_name)
                if tbl is None or not name:
                    continue
                # RowNumber-<GUID> internal columns: identified by the model's
                # own DataCategory here rather than by matching the name, with
                # the name check kept as a backstop for models that don't set it.
                if str(info2 or "") == "RowNumber" or _is_internal_column(name):
                    continue
                tbl["columns"].append({
                    "name": name,
                    "dataType": str(info1) if info1 else "unknown",
                    "isHidden": self._truthy(flag),
                })
            elif kind == "M":
                tbl = _table(tbl_name)
                if tbl is None or not name:
                    continue
                # INFO.VIEW.MEASURES does not expose [Expression] — measured, not
                # assumed. That is survivable: DAX invokes a measure by NAME, so
                # the agent can use it without seeing its definition. Expressions
                # remain available only through the admin scan.
                tbl["measures"].append({
                    "name": name,
                    "expression": "",
                    "dataType": str(info1) if info1 else "unknown",
                    "isHidden": self._truthy(flag),
                })
            elif kind == "R":
                to_table = str(info1 or "")
                to_column = str(info2 or "")
                if not (tbl_name and name and to_table and to_column):
                    continue
                # The table list above drops auto-generated date tables via
                # `_table()`; without the same test here an edge survives to a
                # table that was never emitted, and the agent is handed
                # `references {dataset}/LocalDateTable_<guid>(Date)` for
                # something it can neither see nor query in DAX.
                if self._is_system_table(tbl_name) or self._is_system_table(to_table):
                    continue
                # Inactive relationships are ignored by the engine unless a query
                # opts in with USERELATIONSHIP; presenting them as joinable would
                # invite silently wrong results.
                if not self._truthy(flag):
                    continue
                relationships.append({
                    "fromTable": tbl_name,
                    "fromColumn": name,
                    "toTable": to_table,
                    "toColumn": to_column,
                    "crossFilteringBehavior": None,
                })

        if not tables_dict:
            return [], [], "model metadata query returned only system tables"
        return list(tables_dict.values()), relationships, None

    @staticmethod
    def _is_system_table(name: str) -> bool:
        """True for the tables Power BI generates rather than the author.

        The engine creates a hidden `LocalDateTable_<guid>` per date column (and
        `DateTableTemplate_<guid>` behind the auto date/time feature). They are
        excluded from the indexed catalog because they are not tables an author
        modelled or an agent can usefully query.

        Shared rather than inlined because the rule has to hold in two places at
        once: the table list AND every relationship list. Filtering only the
        former is what let edges reference tables that were never emitted.
        """
        return bool(name) and (
            name.startswith("DateTableTemplate") or name.startswith("LocalDateTable")
        )

    def _get_relationships_via_dax(self, workspace_id: str, dataset_id: str) -> List[Dict]:
        """Read a model's relationships with the querying identity's own token.

        The Admin Scanner API is the only other source we have for them, and it
        needs tenant-admin scope — which a delegated (OBO) identity never holds
        and a service principal only holds when two Fabric admin-portal settings
        are enabled. Without this, every non-admin deployment indexes semantic
        models with ZERO relationships, the agent sees empty `fks`, and it tells
        users the tables cannot be joined (they can — the engine applies the
        relationships at query time regardless of what we discovered).

        `INFO.VIEW.RELATIONSHIPS()` is documented as unsupported on the JSON
        `executeQueries` endpoint, so this is best-effort: the first rejection
        flips `_info_functions_supported` and every later dataset in the crawl
        skips the call. That caps the cost of an unsupported deployment at ONE
        wasted request per client, while a deployment that does accept it gets
        relationships for free on the non-admin path.

        Returns the same relationship shape as `_parse_admin_scan_tables`;
        empty on any failure (never raises — discovery must not die over this).
        """
        import logging

        if self._info_functions_supported is False:
            return []

        try:
            df = self._execute_dax_internal(workspace_id, dataset_id, self._RELATIONSHIPS_DAX)
        except IndexingCancelled:
            raise
        except Exception as e:
            msg = str(e)
            # 401/403/404 are about THIS dataset (no Build permission, RLS,
            # deleted model) — other datasets may still answer, so don't let one
            # of them disable the whole feature. Anything else (typically a 400
            # "function not supported") is a property of the endpoint itself.
            per_dataset = any(code in msg for code in ("HTTP 401", "HTTP 403", "HTTP 404"))
            if not per_dataset:
                self._info_functions_supported = False
                logging.info(
                    "PowerBI: executeQueries rejected DAX INFO functions (%s) — "
                    "relationship discovery unavailable on this endpoint; models "
                    "will index without relationships unless the admin scan covers them",
                    self._short_error(e),
                )
            return []

        self._info_functions_supported = True
        if df.empty:
            return []

        relationships: List[Dict] = []
        for _, row in df.iterrows():
            from_table = str(row.get("FromTable") or "")
            from_column = str(row.get("FromColumn") or "")
            to_table = str(row.get("ToTable") or "")
            to_column = str(row.get("ToColumn") or "")
            if not (from_table and from_column and to_table and to_column):
                continue
            # Same reason as the model-metadata path: an edge to a generated
            # date table names something the catalog never emits.
            if self._is_system_table(from_table) or self._is_system_table(to_table):
                continue
            # Inactive relationships are NOT applied by the engine unless a query
            # opts in via USERELATIONSHIP. Presenting them like active ones would
            # invite silently wrong joins, so they are dropped.
            is_active = row.get("IsActive")
            if isinstance(is_active, str):
                is_active = is_active.strip().lower() not in ("false", "0", "no")
            if is_active is not None and not is_active:
                continue
            relationships.append({
                "fromTable": from_table,
                "fromColumn": from_column,
                "toTable": to_table,
                "toColumn": to_column,
                "crossFilteringBehavior": row.get("CrossFilteringBehavior"),
            })
        return relationships

    @staticmethod
    def _add_relationship_key_columns(tables: List[Dict], relationships: List[Dict]) -> None:
        """Ensure every column a relationship joins on exists in the table's
        column list, adding it when it doesn't. Mutates `tables` in place.

        Join keys are routinely marked hidden in a semantic model — hiding the
        surrogate key is the standard convention once a relationship handles the
        join — and hidden is a report-authoring flag, not a permission: the
        column is fully queryable in DAX. But the admin scan drops hidden
        columns, so exactly the columns needed to join arrive missing, and the
        agent reports that the fact table has no field identifying the entity.

        A foreign key pointing at a column absent from the schema is worse than
        useless, so re-add it wherever a relationship proves it exists.
        """
        if not relationships:
            return
        by_name = {t.get("name"): t for t in tables if t.get("name")}
        for rel in relationships:
            for tbl_name, col_name in (
                (rel.get("fromTable"), rel.get("fromColumn")),
                (rel.get("toTable"), rel.get("toColumn")),
            ):
                tbl = by_name.get(tbl_name)
                if not tbl or not col_name:
                    continue
                cols = tbl.setdefault("columns", [])
                if any((c.get("name") or "") == col_name for c in cols):
                    continue
                cols.append({
                    "name": col_name,
                    "dataType": "unknown",
                    "isHidden": True,
                    "isRelationshipKey": True,
                })

    def _get_tables_via_admin_scan(self, workspace_id: str, dataset_id: str) -> tuple:
        """
        Get table/column metadata using the Admin Scanner API.
        Requires the service principal to have admin permissions.

        Returns:
            tuple: (tables_list, relationships_list)
        """
        import time
        import logging

        try:
            headers = self._build_headers()

            # Step 1: Initiate workspace scan with datasetSchema=true
            scan_url = f"{self.BASE_URL}/admin/workspaces/getInfo?datasetSchema=true"
            body = {"workspaces": [workspace_id]}

            resp = self._http.post(scan_url, json=body, headers=headers, timeout=30)
            if resp.status_code >= 300:
                logging.warning(f"Admin scan initiation failed: HTTP {resp.status_code} {resp.text}")
                return [], []

            scan_data = resp.json() or {}
            scan_id = scan_data.get("id")
            if not scan_id:
                logging.warning("Admin scan did not return scan ID")
                return [], []

            # Step 2: Poll for scan completion (max 30 seconds)
            status_url = f"{self.BASE_URL}/admin/workspaces/scanStatus/{scan_id}"
            for _ in range(15):
                time.sleep(2)
                status_resp = self._http.get(status_url, headers=headers, timeout=30)
                if status_resp.status_code >= 300:
                    continue
                status_data = status_resp.json() or {}
                if status_data.get("status") == "Succeeded":
                    break
            else:
                logging.warning(f"Admin scan timed out for workspace {workspace_id}")
                return [], []

            # Step 3: Get scan results
            result_url = f"{self.BASE_URL}/admin/workspaces/scanResult/{scan_id}"
            result_resp = self._http.get(result_url, headers=headers, timeout=60)
            if result_resp.status_code >= 300:
                logging.warning(f"Failed to get scan results: HTTP {result_resp.status_code}")
                return [], []

            result_data = result_resp.json() or {}
            workspaces = result_data.get("workspaces") or []

            # Find the dataset in the scan results
            for ws in workspaces:
                for ds in ws.get("datasets") or []:
                    if ds.get("id") == dataset_id:
                        return self._parse_admin_scan_tables(ds)

            return [], []

        except Exception as e:
            logging.warning(f"Failed to get tables via admin scan for dataset {dataset_id}: {e}")
            return [], []

    def _parse_admin_scan_tables(self, dataset: Dict) -> tuple:
        """Parse tables/columns/measures/relationships from Admin Scanner API response.

        Returns:
            tuple: (tables_list, relationships_list)
        """
        tables_dict: Dict[str, Dict] = {}

        for tbl in dataset.get("tables") or []:
            tbl_name = tbl.get("name") or ""
            if not tbl_name or tbl.get("isHidden"):
                continue

            if tbl_name not in tables_dict:
                tables_dict[tbl_name] = {"name": tbl_name, "columns": [], "measures": []}

            # Add columns. Hidden columns are KEPT (flagged, not dropped): in a
            # semantic model `isHidden` means "don't offer this to report
            # authors", not "inaccessible" — it is fully queryable in DAX, and
            # hiding surrogate/foreign keys once a relationship covers the join
            # is the standard convention. Dropping them removed precisely the
            # columns needed to join, leaving the agent to conclude the fact
            # table had no key to the dimension.
            for col in tbl.get("columns") or []:
                col_name = col.get("name") or ""
                if col_name and not _is_internal_column(col_name):
                    tables_dict[tbl_name]["columns"].append({
                        "name": col_name,
                        "dataType": col.get("dataType") or "unknown",
                        "isHidden": bool(col.get("isHidden")),
                    })

            # Add measures
            for measure in tbl.get("measures") or []:
                measure_name = measure.get("name") or ""
                if measure_name and not measure.get("isHidden"):
                    tables_dict[tbl_name]["measures"].append({
                        "name": measure_name,
                        "expression": measure.get("expression") or "",
                    })

        # Extract relationships
        relationships = []
        for rel in dataset.get("relationships") or []:
            from_table = rel.get("fromTable") or ""
            from_column = rel.get("fromColumn") or ""
            to_table = rel.get("toTable") or ""
            to_column = rel.get("toColumn") or ""
            if self._is_system_table(from_table) or self._is_system_table(to_table):
                continue
            if from_table and from_column and to_table and to_column:
                relationships.append({
                    "fromTable": from_table,
                    "fromColumn": from_column,
                    "toTable": to_table,
                    "toColumn": to_column,
                    "crossFilteringBehavior": rel.get("crossFilteringBehavior"),
                })

        return list(tables_dict.values()), relationships

    def _batch_admin_scan(self, workspace_ids: List[str]) -> Dict[str, Dict]:
        """
        Batch admin scan: up to 100 workspaces per request.
        Returns dict keyed by dataset_id -> (tables, relationships) from _parse_admin_scan_tables.
        """
        discovery_phase('admin_scan')
        import time
        import logging

        self.connect()
        headers = self._build_headers()
        # ds_id -> (tables, relationships)
        results: Dict[str, tuple] = {}

        # Batch in chunks of 100 (API limit)
        for i in range(0, len(workspace_ids), 100):
            batch = workspace_ids[i:i + 100]

            try:
                scan_url = f"{self.BASE_URL}/admin/workspaces/getInfo?datasetSchema=true"
                resp = self._http.post(scan_url, json={"workspaces": batch}, headers=headers, timeout=30)
                if resp.status_code >= 300:
                    logging.debug(f"Batch admin scan failed: HTTP {resp.status_code}")
                    continue

                scan_id = (resp.json() or {}).get("id")
                if not scan_id:
                    continue

                # Poll for completion (max 60s for batch)
                status_url = f"{self.BASE_URL}/admin/workspaces/scanStatus/{scan_id}"
                succeeded = False
                for _ in range(30):
                    time.sleep(2)
                    status_resp = self._http.get(status_url, headers=headers, timeout=30)
                    if status_resp.status_code < 300:
                        if (status_resp.json() or {}).get("status") == "Succeeded":
                            succeeded = True
                            break
                if not succeeded:
                    continue

                # Fetch results
                result_url = f"{self.BASE_URL}/admin/workspaces/scanResult/{scan_id}"
                result_resp = self._http.get(result_url, headers=headers, timeout=60)
                if result_resp.status_code >= 300:
                    continue

                for ws in (result_resp.json() or {}).get("workspaces") or []:
                    for ds in ws.get("datasets") or []:
                        ds_id = ds.get("id")
                        if ds_id:
                            results[ds_id] = self._parse_admin_scan_tables(ds)

            except IndexingCancelled:
                raise
            except Exception as e:
                logging.debug(f"Batch admin scan error: {e}")
                continue

        return results

    @discovery_progress
    def get_schemas(
        self,
        force_refresh: bool = False,
        prior_tables: Optional[Dict[str, Dict]] = None,
        progress_callback=None,
        unit_sink=None,
    ) -> List[Table]:
        """
        Build Table objects representing all internal tables across all datasets.
        Each internal Power BI table becomes one BOW Table named "{Dataset}/{Table}".

        The result is cached on the instance: this is a full tenant crawl
        (workspaces, datasets, admin scan, COLUMNSTATISTICS fallbacks), far too
        expensive to repeat per query. Pass force_refresh=True to re-discover.

        `prior_tables` enables INCREMENTAL discovery: a mapping of previously
        indexed schema tables ({schema_table_name: {"columns": [...], "pks":
        [...], "fks": [...], "metadata_json": {...}}}). Datasets already present
        in it (matched by powerbi.datasetId, with non-empty columns) are rebuilt
        from the stored definition instead of being introspected — dataset
        listing is identity-scoped and takes seconds, while per-dataset
        COLUMNSTATISTICS is executeQueries-rate-limited (~120/user/min, i.e.
        minutes-scale on large tenants). Only NEW datasets pay the introspection
        cost; datasets that vanished from the listing are dropped as usual.
        force_refresh=True re-introspects known models as well; prior_tables
        still supplies candidates for item-shared models absent from listings.

        `unit_sink` (a tracked indexing run): each semantic model's
        introspection result is a unit. A model an earlier attempt of this
        crawl already introspected is taken from the sink instead of being
        introspected again (the rate-limited, slow part); every model read is
        staged as soon as it is read, so an interrupted crawl keeps it.

        Strategy:
        1. Fetch datasets and reports for all workspaces in parallel
        2. Try batch admin scan (up to 100 workspaces per call) — gets tables + relationships
        3. For datasets not covered by admin scan, fall back to parallel COLUMNSTATISTICS
        """
        from concurrent.futures import ThreadPoolExecutor, as_completed
        import logging

        if self._schemas_cache is not None and not force_refresh:
            return self._schemas_cache

        # A delegated crawl only happens on OBO sign-in and manual reload — the
        # two moments a user's access may just have changed. Flush Power BI's
        # permission cache first so this crawl (and the queries that follow) see
        # the current grants, not a stale snapshot. No-op for the service
        # principal and fires at most once per client. The query path never
        # reaches here (it resolves dataset IDs from attached metadata), so this
        # never adds a RefreshUserPermissions call to a hot query.
        self.refresh_user_permissions()

        # Fresh crawl → reset per-run diagnostics.
        self.discovery_diagnostics = []
        self._unread_models = set()
        self._unprobed_dataset_ids = set()
        self._inconclusive_reads = set()

        # datasetId -> [(schema_table_name, prior_entry), ...] for reuse.
        # Entries without columns are ignored so a previously-unreadable
        # dataset still gets a real introspection attempt.
        prior_by_dataset: Dict[str, List[Tuple[str, Dict]]] = {}
        for prior_name, entry in (prior_tables or {}).items():
            try:
                meta = (entry.get("metadata_json") or {}).get("powerbi") or {}
                ds_id = meta.get("datasetId")
                if ds_id and (entry.get("columns") or []):
                    prior_by_dataset.setdefault(str(ds_id), []).append((prior_name, entry))
            except IndexingCancelled:
                raise
            except Exception:
                continue

        workspaces = self.list_workspaces()
        tables: List[Table] = []

        # Phase 1: Fetch datasets and reports for all workspaces in parallel
        ws_datasets: Dict[str, List[Dict]] = {}  # ws_id -> datasets
        ws_reports: Dict[str, List[Dict]] = {}    # ws_id -> reports

        with ThreadPoolExecutor(max_workers=10) as pool:
            try:
                ds_futures = {pool.submit(self.list_datasets, ws["id"]): ws for ws in workspaces}
                rpt_futures = {pool.submit(self.list_reports, ws["id"]): ws for ws in workspaces}

                for fut in discovery_items(as_completed(ds_futures), 'workspace_models', label=lambda fut: ds_futures[fut].get('name'), total=len(ds_futures)):
                    ws = ds_futures[fut]
                    try:
                        ws_datasets[ws["id"]] = fut.result()
                    except IndexingCancelled:
                        raise
                    except Exception as discovery_error:
                        self.mark_discovery_incomplete("powerbi catalog", discovery_error)
                        ws_datasets[ws["id"]] = []

                for fut in discovery_items(as_completed(rpt_futures), 'workspace_reports', label=lambda fut: rpt_futures[fut].get('name'), total=len(rpt_futures)):
                    ws = rpt_futures[fut]
                    try:
                        ws_reports[ws["id"]] = fut.result()
                    except IndexingCancelled:
                        raise
                    except Exception:
                        ws_reports[ws["id"]] = []
            except IndexingCancelled:
                for pending in ds_futures:
                    pending.cancel()
                for pending in rpt_futures:
                    pending.cancel()
                raise

        # Collect all (workspace, dataset) pairs. Every semantic model the
        # identity can list is discovered — including Fabric default semantic
        # models and Microsoft's built-in usage-metrics models. We do NOT hide
        # any of them: hiding is a product decision, and in tenants where the
        # usage-metrics models are the only ones currently visible, dropping
        # them would make the catalog look emptier, not cleaner.
        all_ds_tasks: List[Tuple[Dict, Dict, str]] = []
        for ws in workspaces:
            ws_id = ws.get("id")
            for ds in ws_datasets.get(ws_id, []):
                all_ds_tasks.append((ws, ds, ws_id))

        # Item-shared models the workspace crawl cannot reach. `GET /groups`
        # returns only workspaces the identity holds a ROLE in, and
        # `GET /myorg/datasets` is My-workspace-only — so a model granted to
        # this user via item-level sharing (the standard RLS setup, where end
        # users are kept out of the workspace so RLS actually applies) appears
        # in NEITHER listing, and the user's catalog silently loses it.
        #
        # There is no delegated "list models shared with me" API, so the known
        # catalog is the candidate list: probe each prior dataset the listing
        # missed and keep the ones this identity can actually query.
        #
        # A tracked background run of a user's own catalog probes every one of
        # them, paced under the rate limit; anything else (a request someone
        # waits on, the org's own identity) keeps the fast, capped probe here.
        #
        # The paced probe runs AFTER the listed models are read (Phases 2-3,
        # just before Phase 4), so the listed models are read exactly as
        # before, with a token as fresh as before. On an explicit refresh the
        # models it reaches are then read live too, while the token lasts;
        # one not read in time, or whose read fails, keeps its catalog
        # definition (`paced_reached`) instead of being dropped. A token whose
        # expiry cannot be read, or that is already inside the safety margin
        # when the run starts, gets no long probe: it probes here, early,
        # exactly as before, while the token is still valid. A deferred probe
        # that the token's deadline overtakes sends nothing past it (those
        # models are kept as unprobed, never revoked).
        paced_probe = (
            unit_sink is not None and self._delegated
            and self._probe_deadline() is not None
            and self._probe_wallclock() < self._probe_deadline()
        )
        paced_reached: set = set()
        reached_read_live = 0
        # A background run's whole executeQueries budget, for every
        # background run of a user's own catalog, whatever the token has
        # left: the probe (early or paced), the listed models' reads and the
        # reached models' reads all wait for it, so the run as a whole stays
        # under the per-user limit however large the catalog. Nobody waits on
        # a background run; a refresh someone does wait on, and the org's own
        # identity, have no bucket and keep today's speed.
        run_bucket = (
            self._new_query_bucket()
            if unit_sink is not None and self._delegated else None
        )
        if not paced_probe:
            # Capped, as before (paced only in a background run); and no
            # probe goes out once the token itself is about to expire
            # (EXPIRY_SKEW_S), where it would be refused like a model the
            # user does not hold.
            with self._query_gate_for(self._expiry_deadline(), bucket=run_bucket):
                all_ds_tasks.extend(self._probe_unlisted_prior_datasets(prior_by_dataset, all_ds_tasks))

        # Routine discovery reuses known models. Explicit refresh still uses
        # prior metadata to locate models, but reads their columns live.
        known_dataset_ids = set() if force_refresh else set(prior_by_dataset)
        introspect_tasks = [
            t for t in all_ds_tasks if str(t[1].get("id")) not in known_dataset_ids
        ]

        # Durable progress: models an interrupted attempt already introspected.
        ds_table_results: Dict[str, tuple] = {}  # "ws_id:ds_id" -> (tables, relationships)
        staged_without_rels: List[Tuple[str, str, str]] = []
        if unit_sink is not None:
            remaining = []
            for ws, ds, ws_id in introspect_tasks:
                staged = unit_sink.staged(f"model:{ds.get('id')}")
                if staged and staged.get("tables"):
                    ds_table_results[f"{ws_id}:{ds.get('id')}"] = (
                        staged["tables"], staged.get("relationships") or [],
                    )
                    if not staged.get("relationships"):
                        staged_without_rels.append((ws_id, ds.get("id"), f"{ws_id}:{ds.get('id')}"))
                else:
                    remaining.append((ws, ds, ws_id))
            introspect_tasks = remaining

        def _stage_model(ds_id, tbls, rels) -> None:
            if unit_sink is not None and tbls:
                unit_sink.put(f"model:{ds_id}", {"tables": tbls, "relationships": rels or []})
        if prior_by_dataset:
            logging.info(
                "PowerBI incremental discovery: %d dataset(s) reused from prior catalog, "
                "%d introspected live",
                len(all_ds_tasks) - len(introspect_tasks), len(introspect_tasks),
            )

        # Listed models are read live with the token as it is: no read goes
        # out once it is about to expire, and in a background run every read
        # is paced by the run's budget (see `run_bucket`). A read the gate
        # refuses fails without saying anything about access, and a known
        # model keeps its last indexed definition below.
        with self._query_gate_for(self._expiry_deadline(), bucket=run_bucket):
            # Phase 2: Try batch admin scan (tables + relationships in bulk), only
            # for workspaces that still have datasets needing introspection.
            ws_ids = sorted({ws_id for _, _, ws_id in introspect_tasks})
            admin_scan_results: Dict[str, tuple] = {}  # ds_id -> (tables, relationships)
            try:
                if ws_ids:
                    admin_scan_results = self._batch_admin_scan(ws_ids)
            except IndexingCancelled:
                raise
            except Exception as e:
                logging.debug(f"Batch admin scan unavailable, falling back to COLUMNSTATISTICS: {e}")

            # Phase 3: For datasets the admin scan did not cover WITH TABLES, use
            # parallel COLUMNSTATISTICS. A dataset can appear in the admin-scan
            # results with an EMPTY table list (model not refreshed since enhanced
            # metadata scanning was enabled, all-hidden tables, some DirectLake
            # models). Treating "present in scan" as final would shadow the DAX
            # fallback that often *can* read it — so fall through on an empty scan
            # result, not just a missing one.
            ds_reasons: Dict[str, str] = {}          # "ws_id:ds_id" -> why no tables
            fallback_tasks = []

            # Datasets the scan described but gave no relationships for. The scan is
            # all-or-nothing per tenant setting, so this is common; ask the model
            # directly rather than indexing a join-less schema.
            rel_only_tasks: List[Tuple[str, str, str]] = list(staged_without_rels)  # (ws_id, ds_id, key)

            for ws, ds, ws_id in discovery_items(introspect_tasks, 'model_metadata', label=lambda task: task[1].get('name')):
                ds_id = ds.get("id")
                key = f"{ws_id}:{ds_id}"
                scan_tables, scan_rels = admin_scan_results.get(ds_id, ([], []))
                if scan_tables:
                    ds_table_results[key] = (scan_tables, scan_rels)
                    _stage_model(ds_id, scan_tables, scan_rels)
                    if not scan_rels:
                        rel_only_tasks.append((ws_id, ds_id, key))
                else:
                    fallback_tasks.append((ws, ds, ws_id, key))

            if fallback_tasks:
                with ThreadPoolExecutor(max_workers=10) as pool:
                    try:
                        tbl_futures = {}
                        for ws, ds, ws_id, key in fallback_tasks:
                            ds_id = ds.get("id")
                            tbl_futures[pool.submit(self.get_dataset_tables_with_reason, ws_id, ds_id)] = key

                        for fut in discovery_items(as_completed(tbl_futures), 'model_introspection', label=lambda fut: tbl_futures[fut], total=len(tbl_futures)):
                            key = tbl_futures[fut]
                            try:
                                tbls, rels, reason = fut.result()
                                ds_table_results[key] = (tbls, rels)
                                _stage_model(key.split(":", 1)[1], tbls, rels)
                                if not tbls and reason:
                                    ds_reasons[key] = reason
                            except IndexingCancelled:
                                raise
                            except Exception as e:
                                ds_table_results[key] = ([], [])
                                ds_reasons[key] = f"introspection error: {self._short_error(e)}"
                    except IndexingCancelled:
                        for pending in tbl_futures:
                            pending.cancel()
                        raise

            if rel_only_tasks:
                # Serial, and stops early: the FIRST dataset settles whether this
                # endpoint accepts INFO functions at all, and if it doesn't there is
                # nothing to gain from asking the rest (see
                # `_get_relationships_via_dax`). Costs one request per dataset when
                # supported, one request total when not.
                for ws_id, ds_id, key in discovery_items(rel_only_tasks, 'relationships', label=lambda task: task[1]):
                    if self._info_functions_supported is False:
                        break
                    rels = self._get_relationships_via_dax(ws_id, ds_id)
                    if rels:
                        tbls, _ = ds_table_results[key]
                        self._add_relationship_key_columns(tbls, rels)
                        ds_table_results[key] = (tbls, rels)

        if paced_probe:
            # One rate limit and one deadline for every executeQueries the
            # probe and the live reads send, retries included.
            with self._query_gate_for(self._probe_deadline(), bucket=run_bucket):
                reached = self._probe_unlisted_prior_datasets(prior_by_dataset, all_ds_tasks, paced=True)
                paced_reached = {str(ds.get("id")) for _, ds, _ in reached}
                all_ds_tasks.extend(reached)
                if force_refresh and reached:
                    reached_read_live = len(reached)
                    for key, (tbls, rels) in self._read_reached_models(reached, unit_sink, _stage_model).items():
                        ds_table_results[key] = (tbls, rels)
                        paced_reached.discard(key.split(":", 1)[1])

        # Phase 4: Assemble Table objects (CPU-only, no I/O)
        for ws, ds, ws_id in discovery_items(all_ds_tasks, 'assembling_models', label=lambda task: task[1].get('name')):
            ws_name = ws.get("name") or ws_id
            ds_id = ds.get("id")
            ds_name = ds.get("name") or ds_id
            key = f"{ws_id}:{ds_id}"

            # Build reports map for this workspace
            reports_by_dataset: Dict[str, List[Dict]] = {}
            for rpt in ws_reports.get(ws_id, []):
                rpt_ds_id = rpt.get("datasetId")
                if rpt_ds_id:
                    if rpt_ds_id not in reports_by_dataset:
                        reports_by_dataset[rpt_ds_id] = []
                    reports_by_dataset[rpt_ds_id].append({
                        "id": rpt.get("id"),
                        "name": rpt.get("name"),
                        "webUrl": rpt.get("webUrl"),
                    })

            # Incremental reuse: this dataset was not introspected — rebuild its
            # tables from the prior catalog, refreshed with the listing's
            # current dataset/workspace names and reports.
            # A model the paced probe reached is always rebuilt from the
            # catalog (its access was just checked; see the probe above).
            prior_entries = (
                prior_by_dataset.get(str(ds_id))
                if not force_refresh or str(ds_id) in paced_reached else None
            )
            if prior_entries is not None:
                tables.extend(self._tables_from_prior(
                    prior_entries, ds, ws_id, ws_name,
                    reports_by_dataset.get(ds_id, []),
                ))
                continue

            ds_tables, ds_relationships = ds_table_results.get(key, ([], []))

            # Found-but-unreadable: the dataset was listed but no introspection
            # path produced tables. Record it as a diagnostic (surfaced on the
            # indexing job) instead of silently dropping the semantic model.
            # We deliberately do NOT emit a phantom table — a column-less table
            # is not queryable and would just move the failure downstream.
            if (not ds_tables and prior_by_dataset.get(str(ds_id))
                    and str(ds_id) in self._inconclusive_reads):
                # Listed, or confirmed by the probe, moments ago, and its live
                # read failed in a way that says nothing about access
                # (throttled, a 5xx, the network, the token running out). Keep
                # its last indexed definition and report the failed read; do
                # not drop it (a model left out of a personal catalog is
                # revoked). A read Power BI refused with a valid token is
                # still skipped below, as before.
                self._keep_prior_on_failed_read(
                    ds_id, ds_name, ws_id, ws_name,
                    ds_reasons.get(key, "no tables discovered"),
                    prior_by_dataset[str(ds_id)],
                )
                tables.extend(self._tables_from_prior(
                    prior_by_dataset[str(ds_id)], ds, ws_id, ws_name,
                    reports_by_dataset.get(ds_id, []),
                ))
                continue
            if not ds_tables:
                self._skip_model(
                    ds_id, ds_name, ws_id, ws_name,
                    ds_reasons.get(key, "no tables discovered"),
                    prior_by_dataset.get(str(ds_id)),
                )
                continue

            # Create one BOW Table per internal Power BI table
            for tbl in ds_tables:
                tbl_name = tbl.get("name") or ""
                if not tbl_name:
                    continue

                # Clean up display name for SharePoint URL tables
                tbl_display_name = _clean_table_display_name(tbl_name)

                # 2-level naming: Dataset/Table (like Snowflake's schema.table)
                full_name = f"{ds_name}/{tbl_display_name}"

                # Columns for this table only
                columns: List[TableColumn] = []
                for col in tbl.get("columns") or []:
                    col_name = col.get("name") or ""
                    col_type = col.get("dataType") or "unknown"
                    if col_name:
                        col_meta = {"role": "column"}
                        # Queryable, but not meant for display — let the agent
                        # join on it without offering it as a report field.
                        if col.get("isHidden"):
                            col_meta["hidden"] = True
                        if col.get("isRelationshipKey"):
                            col_meta["relationship_key"] = True
                        columns.append(TableColumn(
                            name=col_name,
                            dtype=col_type,
                            description=None,
                            metadata=col_meta,
                        ))

                # Measures for this table. A measure is the model's own business
                # logic — the agent should invoke it by name rather than
                # re-deriving it from raw columns, which will not reproduce the
                # measure's filter context.
                for measure in tbl.get("measures") or []:
                    measure_name = measure.get("name") or ""
                    expression = measure.get("expression") or ""
                    if measure_name:
                        meas_meta = {"role": "measure", "expression": expression}
                        if measure.get("dataType"):
                            meas_meta["returns"] = measure["dataType"]
                        if measure.get("isHidden"):
                            meas_meta["hidden"] = True
                        columns.append(TableColumn(
                            name=measure_name,
                            dtype="measure",
                            description=expression[:200] if expression else None,
                            metadata=meas_meta,
                        ))

                # Build FKs for relationships FROM this table
                fks: List[ForeignKey] = []
                for rel in ds_relationships:
                    if rel.get("fromTable") == tbl_name:
                        to_table = rel.get("toTable") or ""
                        to_table_display = _clean_table_display_name(to_table)
                        fks.append(ForeignKey(
                            column=TableColumn(
                                name=rel.get("fromColumn") or "",
                                dtype="unknown",
                            ),
                            references_name=f"{ds_name}/{to_table_display}",
                            references_column=TableColumn(
                                name=rel.get("toColumn") or "",
                                dtype="unknown",
                            ),
                        ))

                # Metadata for query execution (workspace at connection level)
                metadata_json = {
                    "powerbi": {
                        "datasetId": ds_id,
                        "workspaceId": ws_id,
                        "workspaceName": ws_name,
                        "datasetName": ds_name,
                        "tableName": tbl_name,
                        "configuredBy": ds.get("configuredBy"),
                        "webUrl": ds.get("webUrl"),
                        "reports": reports_by_dataset.get(ds_id, []),
                    }
                }
                if ds.get("isEffectiveIdentityRequired"):
                    metadata_json["powerbi"]["rowLevelSecurity"] = True

                tables.append(Table(
                    name=full_name,
                    description=None,
                    columns=columns,
                    pks=[],
                    fks=fks if fks else [],
                    is_active=True,
                    metadata_json=metadata_json,
                ))

        # A user's crawl may see namesakes the service principal cannot see.
        # Disambiguate before any name-keyed normalization can discard a model.
        from collections import Counter

        from app.utils.powerbi_catalog import powerbi_identity, qualified_powerbi_name
        counts = Counter(t.name for t in tables)
        renames = {}
        for table in tables:
            identity = powerbi_identity(table.metadata_json)
            old_name = table.name
            if counts[old_name] > 1:
                table.name = qualified_powerbi_name(old_name, table.metadata_json)
            renames[(identity[:2], old_name)] = table.name
        for table in tables:
            identity = powerbi_identity(table.metadata_json)
            for fk in table.fks or []:
                fk.references_name = renames.get((identity[:2], fk.references_name), fk.references_name)

        # Relationship coverage is the difference between "the agent can join
        # these models" and "the agent tells users they can't", and it is
        # invisible in the table count — so state it explicitly.
        total_fks = sum(len(t.fks or []) for t in tables)
        if not total_fks and tables:
            logging.warning(
                "PowerBI discovery: %d table(s) indexed with NO relationships "
                "(admin scan covered %d dataset(s), INFO functions supported: %s). "
                "The agent will not know these tables can be joined.",
                len(tables), len(admin_scan_results), self._info_functions_supported,
            )
        else:
            logging.info(
                "PowerBI discovery: %d table(s), %d relationship(s)", len(tables), total_fks
            )

        inspected = len(introspect_tasks) + reached_read_live
        discovery_summary('reused_models', len(all_ds_tasks) - inspected)
        discovery_summary('inspected_models', inspected)
        discovery_summary('unreadable_models', len(self.discovery_diagnostics))
        self._schemas_cache = tables
        return tables

    # Probing unlisted datasets (see `_probe_unlisted_prior_datasets`).
    # executeQueries allows 120 requests per minute per user, "regardless of
    # the dataset" (Microsoft's Execute Queries docs), and the user's own chat
    # queries and our COLUMNSTATISTICS reads draw on the same budget.
    #
    # Where someone waits on the result (a Reload, a chat, a credential save)
    # at most MAX_UNLISTED_PROBES are sent, as fast as before. In a tracked
    # background run of a user's own catalog every dataset is probed: the
    # first PROBE_BURST at once, then PROBE_RATE_PER_S, i.e. at most ~100 in
    # any minute, leaving room for the user's queries.
    #
    # A dataset whose access a run did not settle (past the cap, or Power BI
    # throttled the probe) is neither added nor dropped: it is reported as
    # unprobed and keeps what the catalog already recorded for it.
    MAX_UNLISTED_PROBES = 60
    PROBE_BURST = 40
    PROBE_RATE_PER_S = 1.0
    PROBE_WORKERS = 10
    # A delegated token is fixed for the client's life and is refreshed only
    # when under 5 minutes are left before a run starts. Paced probing stops
    # this long before it expires: a probe sent with an expired token is
    # refused like a model the user does not hold, and would revoke it.
    PROBE_TOKEN_MARGIN_S = 300
    # Seams for tests: the pacing waits on these, never on the wall clock.
    _probe_clock = staticmethod(time.monotonic)
    _probe_sleep = staticmethod(time.sleep)
    _probe_wallclock = staticmethod(time.time)
    # Picks which MAX_UNLISTED_PROBES a capped probe checks (rotates per run).
    _probe_rng = random.Random()
    # A capped probe stops this long before the token's own expiry (clock
    # skew plus one request's flight time).
    EXPIRY_SKEW_S = 30

    def _token_expires_at(self) -> Optional[float]:
        """The access token's `exp` (epoch seconds), read from its JWT payload
        without verifying it (only used to stop early), or None."""
        import base64
        import json as _json

        try:
            payload = str(self._access_token or "").split(".")[1]
            payload += "=" * (-len(payload) % 4)
            exp = float(_json.loads(base64.urlsafe_b64decode(payload)).get("exp"))
            # Seconds since the epoch (RFC 7519). Anything else (e.g. ms) is
            # not trusted: no deadline means no long probe.
            return exp if 1e9 < exp < 1e11 else None
        except Exception:
            return None

    def _probe_deadline(self) -> Optional[float]:
        """When paced probing and live reads must stop (token expiry minus
        PROBE_TOKEN_MARGIN_S), or None when the expiry is unknown."""
        expires_at = self._token_expires_at()
        return expires_at - self.PROBE_TOKEN_MARGIN_S if expires_at is not None else None

    def _expiry_deadline(self) -> Optional[float]:
        """When a delegated token is about to expire (EXPIRY_SKEW_S before
        `exp`), or None for the org's own identity or an unreadable expiry."""
        expires_at = self._token_expires_at() if self._delegated else None
        return expires_at - self.EXPIRY_SKEW_S if expires_at is not None else None

    def _token_expired(self) -> bool:
        deadline = self._expiry_deadline()
        return deadline is not None and self._probe_wallclock() >= deadline

    def _new_query_bucket(self) -> Dict:
        """The executeQueries budget of one discovery run (token bucket)."""
        return {"tokens": float(self.PROBE_BURST), "at": self._probe_clock(),
                "lock": threading.Lock()}

    @contextlib.contextmanager
    def _query_gate_for(self, deadline: Optional[float], *, bucket: Optional[Dict] = None):
        """Gate every executeQueries attempt `_request` makes inside the block:
        refused once `deadline` passes, and drawn from `bucket` (shared by all
        threads, and by every phase of the run given the same bucket).
        Enforced per HTTP attempt, so retries of a throttled request count
        and are cut off like first attempts."""
        gate = {"deadline": deadline, "bucket": bucket}
        previous, self._query_gate = self._query_gate, gate
        try:
            yield gate
        finally:
            self._query_gate = previous

    def _pass_query_gate(self, url: str) -> None:
        """Called by `_request` before each attempt. Raises
        `QueryDeadlineReached` once the gate's deadline has passed."""
        gate = self._query_gate
        if gate is None or not url.endswith("/executeQueries"):
            return
        if gate["deadline"] is not None and self._probe_wallclock() >= gate["deadline"]:
            raise QueryDeadlineReached("access token expires before this request could be sent")
        bucket = gate["bucket"]
        if bucket is not None:
            with bucket["lock"]:
                self._take_probe_token(bucket, deadline=gate["deadline"])
            if gate["deadline"] is not None and self._probe_wallclock() >= gate["deadline"]:
                raise QueryDeadlineReached("access token expires before this request could be sent")

    def _mark_unprobed(self, ds_id, prior_entries) -> None:
        self._unprobed_dataset_ids.add(str(ds_id))
        # Also an unread part, so the shared catalog keeps its tables too.
        for prior_name, entry in prior_entries or []:
            name = ((entry.get("metadata_json") or {}).get("powerbi") or {}).get("datasetName")
            self._unread_models.add(str(name or prior_name.split("/", 1)[0]))

    def unprobed_dataset_ids(self) -> List[str]:
        """Known semantic models whose access the last crawl did not settle
        for this identity. Not "no access": a per-user catalog keeps what it
        already recorded for them instead of revoking it."""
        return sorted(self._unprobed_dataset_ids)

    def _refill(self, bucket: Dict) -> None:
        now = self._probe_clock()
        bucket["tokens"] = min(
            float(self.PROBE_BURST),
            bucket["tokens"] + (now - bucket["at"]) * self.PROBE_RATE_PER_S,
        )
        bucket["at"] = now

    def _take_probe_token(self, bucket: Dict, cost: float = 1.0,
                          deadline: Optional[float] = None) -> None:
        """Wait until `cost` more executeQueries may go (token bucket).
        Callers sharing a bucket across threads hold its lock.

        Raises `QueryDeadlineReached` instead of waiting when the turn would
        come only at or past `deadline`: no wait outlasts the token."""
        from app.data_sources.clients.progress import discovery_heartbeat

        while True:
            self._refill(bucket)
            if bucket["tokens"] >= cost:
                bucket["tokens"] -= cost
                return
            wait_s = (cost - bucket["tokens"]) / self.PROBE_RATE_PER_S
            if deadline is not None and self._probe_wallclock() + wait_s >= deadline:
                raise QueryDeadlineReached("access token expires before this request's turn")
            self._probe_sleep(min(1.0, wait_s))
            # Bounded wait: lets a stop request through and tells the run's
            # idle watchdog this is pacing, not a hang.
            discovery_heartbeat()

    def _read_reached_models(self, reached, unit_sink, stage_model) -> Dict[str, tuple]:
        """Read live the models a paced probe reached, as an explicit refresh
        reads every model, while the token lasts (PROBE_TOKEN_MARGIN_S).

        Runs inside the probe's query gate: every executeQueries a read sends
        (retries included) is paced by the same bucket and refused past the
        deadline, so probing and reading together stay under the user's
        budget. A read is only started (never queued) while time is left.

        Returns {"ws_id:ds_id": (tables, relationships)} for the models read
        with tables. A model left out (no time left, a failed or empty read)
        keeps its catalog definition: its access was just confirmed, so a
        read that failed (throttled, token expiring) is no reason to drop it.
        """
        import logging
        from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
        from app.data_sources.clients.progress import discovery_heartbeat

        deadline = self._probe_deadline()
        results: Dict[str, tuple] = {}
        todo = []
        for _ws, ds, ws_id in reached:
            key = f"{ws_id}:{ds.get('id')}"
            staged = unit_sink.staged(f"model:{ds.get('id')}") if unit_sink is not None else None
            if staged and staged.get("tables"):
                results[key] = (staged["tables"], staged.get("relationships") or [])
            else:
                todo.append((ws_id, ds.get("id"), key))

        futures: Dict = {}
        pending: set = set()

        def _collect(fut) -> None:
            ds_id, key = futures[fut]
            try:
                tbls, rels, _reason = fut.result()
            except IndexingCancelled:
                raise
            except Exception as read_error:
                logging.warning("PowerBI discovery: live read of reached model %s failed (%s); "
                                "its catalog definition is kept", ds_id, read_error)
                return
            if tbls:
                results[key] = (tbls, rels)
                stage_model(ds_id, tbls, rels)

        def _drain(until: int) -> None:
            nonlocal pending
            while len(pending) > until:
                finished, pending = wait(pending, timeout=2, return_when=FIRST_COMPLETED)
                for fut in finished:
                    _collect(fut)
                discovery_heartbeat()

        skipped = 0
        with ThreadPoolExecutor(max_workers=self.PROBE_WORKERS) as pool:
            try:
                for n, (ws_id, ds_id, key) in enumerate(discovery_items(
                        todo, "model_introspection", label=lambda item: item[2], total=len(todo))):
                    # Start a read only into a free worker, and only while the
                    # token still has time left (its requests are paced and
                    # cut off at the deadline by the query gate).
                    _drain(self.PROBE_WORKERS - 1)
                    if deadline is not None and self._probe_wallclock() >= deadline:
                        skipped = len(todo) - n
                        break
                    fut = pool.submit(self.get_dataset_tables_with_reason, ws_id, ds_id)
                    futures[fut] = (ds_id, key)
                    pending.add(fut)
                _drain(0)
            except IndexingCancelled:
                for fut in pending:
                    fut.cancel()
                raise
        if skipped:
            logging.warning(
                "PowerBI discovery: the access token expires soon; %d reached model(s) keep "
                "their catalog definition until the next refresh", skipped,
            )
        return results

    def _probe_unlisted_prior_datasets(
        self,
        prior_by_dataset: Dict[str, List[Tuple[str, Dict]]],
        listed_tasks: List[Tuple[Dict, Dict, str]],
        paced: bool = False,
    ) -> List[Tuple[Dict, Dict, str]]:
        """Probe known datasets the workspace listing didn't return.

        Returns synthetic (workspace, dataset, workspace_id) tuples for the ones
        this identity can query, shaped exactly like listed tasks so Phase 4
        rebuilds them from the prior catalog like any other known dataset.
        `paced`: probe all of them under the rate limit instead of the first
        MAX_UNLISTED_PROBES (see above).
        """
        import logging
        from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
        from app.data_sources.clients.progress import discovery_heartbeat

        if not prior_by_dataset:
            return []

        def _meta(ds_id) -> Dict:
            return (prior_by_dataset[ds_id][0][1].get("metadata_json") or {}).get("powerbi") or {}

        def _in_scope(meta: Dict) -> bool:
            return not self._workspace_filter or (
                str(meta.get("workspaceId") or "").lower() in self._workspace_filter
                or str(meta.get("workspaceName") or "").lower() in self._workspace_filter
            )

        listed_ids = {str(ds.get("id")) for _, ds, _ in listed_tasks}
        # Outside the connection's workspace filter: never this connection's,
        # so dropped without a request (as before) and never spending a probe.
        unlisted = [
            d for d in prior_by_dataset
            if str(d) not in listed_ids and _in_scope(_meta(d))
        ]
        if not unlisted:
            return []

        token_deadline = None
        if paced:
            token_deadline = self._probe_deadline()
            if token_deadline is None:
                # Cannot tell how long the token lasts: no long probe.
                paced = False
        if not paced and len(unlisted) > self.MAX_UNLISTED_PROBES:
            # A capped probe checks a different random window each run, so a
            # model past the cap is not kept unchecked forever: over repeated
            # refreshes every known model gets probed (and revoked if lost).
            unlisted = list(unlisted)
            self._probe_rng.shuffle(unlisted)
        probed = unlisted if paced else unlisted[: self.MAX_UNLISTED_PROBES]
        if len(unlisted) > len(probed):
            for ds_id in unlisted[len(probed):]:
                self._mark_unprobed(ds_id, prior_by_dataset[ds_id])
            logging.warning(
                "PowerBI discovery: %d unlisted dataset(s) known to the catalog, probing "
                "only the first %d (executeQueries rate limit); the other %d keep "
                "their existing entries in this identity's catalog.",
                len(unlisted), len(probed), len(unlisted) - len(probed),
            )
        elif paced and len(probed) > self.PROBE_BURST:
            logging.info(
                "PowerBI discovery: probing %d unlisted dataset(s), paced at %.0f/s "
                "after the first %d (executeQueries rate limit)",
                len(probed), self.PROBE_RATE_PER_S, self.PROBE_BURST,
            )

        def _probe(ds_id: str):
            state, cause = self._probe_access(ds_id)
            return ds_id, _meta(ds_id), state, cause

        out: List[Tuple[Dict, Dict, str]] = []

        def _collect(fut) -> None:
            try:
                ds_id, meta, state, cause = fut.result()
            except IndexingCancelled:
                raise
            except requests.RequestException as transport_error:
                # The network failed this probe (timeout, reset): it said
                # nothing about access, like a throttled one.
                ds_id = futures_ds[fut]
                logging.warning("PowerBI discovery: probe of dataset %s failed: %s", ds_id, transport_error)
                self._mark_unprobed(ds_id, prior_by_dataset.get(ds_id))
                return
            except Exception as discovery_error:
                self.mark_discovery_incomplete("powerbi catalog", discovery_error)
                return
            if state == "unknown":
                # Throttled or failed after retries: access not settled.
                self._mark_unprobed(ds_id, prior_by_dataset.get(ds_id))
                return
            if state != "ok":
                # Report only a refusal Power BI named. The model is in
                # this identity's catalog, so a named cause is a fix the
                # user can act on; an unnamed one would be us guessing
                # at scale, once per model they simply do not hold.
                if cause:
                    self._skip_model(
                        ds_id, meta.get("datasetName") or ds_id,
                        meta.get("workspaceId"),
                        meta.get("workspaceName") or meta.get("workspaceId"),
                        cause, prior_by_dataset.get(ds_id),
                    )
                return
            ws_id = meta.get("workspaceId")
            out.append((
                {"id": ws_id, "name": meta.get("workspaceName") or ws_id},
                {"id": ds_id, "name": meta.get("datasetName") or ds_id,
                 "configuredBy": meta.get("configuredBy"), "webUrl": meta.get("webUrl")},
                ws_id,
            ))

        pending: set = set()
        futures_ds: Dict = {}

        def _drain(until: int) -> None:
            # Collect finished probes until at most `until` are in flight.
            # Each wait is bounded by a probe's own request timeout.
            nonlocal pending
            while len(pending) > until:
                finished, pending = wait(pending, timeout=2, return_when=FIRST_COMPLETED)
                for fut in finished:
                    _collect(fut)
                discovery_heartbeat()

        with ThreadPoolExecutor(max_workers=self.PROBE_WORKERS) as pool:
            try:
                for n, ds_id in enumerate(discovery_items(
                        probed, "checking_shared_models", total=len(probed))):
                    # Submit only into a free worker, so a probe goes out when
                    # it is paced to, never later in a pile-up behind slow ones.
                    _drain(self.PROBE_WORKERS - 1)
                    if paced:
                        # Pacing and the per-request deadline live in the
                        # query gate (`_request`); a probe it refuses comes
                        # back "unknown" and is kept. This only stops the
                        # loop once the deadline has passed.
                        if self._probe_wallclock() >= token_deadline:
                            rest = probed[n:]
                            for left in rest:
                                self._mark_unprobed(left, prior_by_dataset[left])
                            logging.warning(
                                "PowerBI discovery: the access token expires soon; %d "
                                "unlisted dataset(s) left unprobed keep their existing "
                                "entries until the next run.", len(rest),
                            )
                            break
                    fut = pool.submit(_probe, ds_id)
                    futures_ds[fut] = ds_id
                    pending.add(fut)
                _drain(0)
            except IndexingCancelled:
                for fut in pending:
                    fut.cancel()
                raise
        if out:
            logging.info(
                "PowerBI discovery: %d/%d unlisted dataset(s) reachable item-level for this identity",
                len(out), len(probed),
            )
        return out

    def _can_query_dataset(self, dataset_id: str) -> Tuple[bool, str]:
        """Can this identity execute DAX against the dataset right now?

        Deliberately tenant-level: the workspace-scoped endpoint needs a
        workspace role, which is exactly what these datasets lack. 200 means
        yes; 401 (no permission / RLS with no role) and 404 (invisible to this
        identity) both mean no.

        Returns ``(queryable, named_cause)``. The cause is non-empty only when
        Power BI named it (see ``_named_denial``) — every other refusal stays
        the silent no it has always been, because a model the identity simply
        does not hold is the normal shape of item-level access, not an
        incident worth reporting.
        """
        try:
            state, cause = self._probe_access(dataset_id)
            if state == "unknown":
                self.mark_discovery_incomplete("item-shared model probe failed")
            return state == "ok", cause
        except IndexingCancelled:
            raise
        except Exception as discovery_error:
            self.mark_discovery_incomplete("powerbi catalog", discovery_error)
            return False, ""

    def _probe_access(self, dataset_id: str) -> Tuple[str, str]:
        """One tenant-level probe: ``("ok", "")``, ``("denied", named_cause)``
        or ``("unknown", "")`` when Power BI throttled (429) or failed (5xx)
        it after `_request`'s retries, or the token ran out (the query gate
        refused to send it, or it came back refused after the token expired):
        none of those says anything about access."""
        try:
            resp = self._request(
            "POST", f"{self.BASE_URL}/datasets/{dataset_id}/executeQueries",
                json_body={"queries": [{"query": 'EVALUATE ROW("t",1)'}],
                           "serializerSettings": {"includeNulls": True}},
                timeout=30,
            )
        except QueryDeadlineReached:
            return "unknown", ""
        if resp.status_code < 300:
            return "ok", ""
        if resp.status_code == 429 or resp.status_code >= 500:
            return "unknown", ""
        if resp.status_code in (401, 403) and self._token_expired():
            return "unknown", ""
        return "denied", self._named_denial(resp)

    def _tables_from_prior(
        self,
        prior_entries: List[Tuple[str, Dict]],
        ds: Dict,
        ws_id: str,
        ws_name: str,
        reports: List[Dict],
    ) -> List[Table]:
        """Rebuild a known dataset's Table objects from stored definitions
        (incremental discovery). Columns/pks/fks come from the prior catalog;
        dataset/workspace names, webUrl, and reports are refreshed from the
        live listing so renames propagate without introspection."""
        ds_id = ds.get("id")
        ds_name = ds.get("name") or ds_id
        out: List[Table] = []
        reference_names = {}
        for name, entry in prior_entries:
            pbi = ((entry.get("metadata_json") or {}).get("powerbi")) or {}
            internal_name = pbi.get("tableName") or name.split("/", 1)[-1]
            reference_names[name] = f"{ds_name}/{_clean_table_display_name(internal_name)}"
        for prior_name, entry in prior_entries:
            prior_pbi = ((entry.get("metadata_json") or {}).get("powerbi")) or {}
            tbl_name = prior_pbi.get("tableName") or prior_name.split("/", 1)[-1]
            full_name = f"{ds_name}/{_clean_table_display_name(tbl_name)}"

            def _cols(items):
                """Rebuild columns from the persisted definition.

                `description` and `metadata` are carried through, not just
                name/dtype. The metadata is what marks a column as a measure
                (with its return type) or as a hidden join key, and the schema
                renderer reads exactly those keys — so reducing a column to
                {name, dtype} here silently downgrades every model on an
                incremental reload: measures reach the agent as untyped columns
                it can no longer tell to invoke by name, and hidden keys look
                like ordinary report fields. `normalize_indexed_columns` stores
                both for precisely this reason; dropping them on the way back
                out undoes that.
                """
                cols = []
                for c in items or []:
                    is_dict = isinstance(c, dict)
                    name = c.get("name") if is_dict else getattr(c, "name", None)
                    if not name:
                        continue
                    dtype = c.get("dtype") if is_dict else getattr(c, "dtype", None)
                    description = (c.get("description") if is_dict
                                   else getattr(c, "description", None))
                    meta = c.get("metadata") if is_dict else getattr(c, "metadata", None)
                    # Only a real dict: on a SQLAlchemy ORM instance `.metadata`
                    # is the declarative MetaData registry, which would fail
                    # TableColumn validation and abort the whole rebuild.
                    if not isinstance(meta, dict) or not meta:
                        meta = None
                    cols.append(TableColumn(
                        name=name,
                        dtype=dtype or "unknown",
                        description=description or None,
                        metadata=meta,
                    ))
                return cols

            fks: List[ForeignKey] = []
            for fk in entry.get("fks") or []:
                try:
                    rebuilt = fk.model_copy(deep=True) if isinstance(fk, ForeignKey) else ForeignKey(**fk)
                    rebuilt.references_name = reference_names.get(rebuilt.references_name, rebuilt.references_name)
                    fks.append(rebuilt)
                except IndexingCancelled:
                    raise
                except Exception:
                    continue

            out.append(Table(
                name=full_name,
                description=None,
                columns=_cols(entry.get("columns")),
                pks=_cols(entry.get("pks")),
                fks=fks,
                is_active=True,
                metadata_json={
                    "powerbi": {
                        "datasetId": ds_id,
                        "workspaceId": ws_id,
                        "workspaceName": ws_name,
                        "datasetName": ds_name,
                        "tableName": tbl_name,
                        "configuredBy": ds.get("configuredBy"),
                        "webUrl": ds.get("webUrl"),
                        "reports": reports,
                    }
                },
            ))
        return out

    def _keep_prior_on_failed_read(self, ds_id, ds_name, ws_id, ws_name, reason,
                                   prior_entries) -> None:
        """A known model this run could reach but not read live: reported in
        the run's diagnostics, while its last indexed definition is kept (in
        the personal catalog by publishing it; in the shared catalog, also
        under a name it was indexed under before a rename, as an unread part)."""
        import logging

        self._unread_models.add(str(ds_name))
        for _, entry in prior_entries or []:
            prior_name = ((entry.get("metadata_json") or {}).get("powerbi") or {}).get("datasetName")
            if prior_name:
                self._unread_models.add(str(prior_name))

        self.discovery_diagnostics.append({
            "datasetId": ds_id,
            "datasetName": ds_name,
            "workspaceId": ws_id,
            "workspaceName": ws_name,
            "reason": f"{reason}; its last indexed definition is kept",
        })
        logging.warning(
            "PowerBI discovery: semantic model '%s' (workspace '%s') could not be read "
            "live (%s); its last indexed definition is kept.",
            ds_name, ws_name or ws_id, reason,
        )

    def _skip_model(self, ds_id, ds_name, ws_id, ws_name, reason, prior_entries=None):
        """Leave one semantic model out of this run without failing the rest.

        A model with no tables behind it, or one this identity cannot read,
        says nothing about the other models, so discovery carries on. The model
        is named in the log and in the indexing job's diagnostics, and reported
        as an unread part so tables an earlier run indexed for it are kept.
        """
        import logging

        self.discovery_diagnostics.append({
            "datasetId": ds_id,
            "datasetName": ds_name,
            "workspaceId": ws_id,
            "workspaceName": ws_name,
            "reason": reason,
        })
        # The stored name too: a model renamed since it was indexed still has
        # its tables under the old one.
        self._unread_models.add(str(ds_name))
        for _, entry in prior_entries or []:
            prior_name = ((entry.get("metadata_json") or {}).get("powerbi") or {}).get("datasetName")
            if prior_name:
                self._unread_models.add(str(prior_name))
        logging.warning(
            "PowerBI discovery: semantic model '%s' (workspace '%s') returned no "
            "tables (%s). It is not included in the index; the other models are "
            "indexed as usual.",
            ds_name, ws_name or ws_id, reason,
        )

    def unindexed_table_prefixes(self) -> List[str]:
        """Semantic models the last crawl skipped (see
        `DataSourceClient.unindexed_table_prefixes`): the refresh keeps their
        previously indexed tables instead of being rejected as a whole."""
        return sorted(self._unread_models)

    def index_stats(self) -> dict:
        """Fold discovery diagnostics into the indexing row so the job can
        report semantic models that were found-but-unreadable (no Build
        permission, RLS, DirectLake, ...) instead of them vanishing silently.

        Empty when every listed dataset was introspected successfully.
        """
        diags = self.discovery_diagnostics or []
        if not diags:
            return {}
        return {
            "unreadable_datasets": diags,
            "unreadable_dataset_count": len(diags),
        }

    def get_schema(self, table_name: str) -> Table:
        """
        Get schema for a single table by name.

        Accepts:
          - "Dataset/Table" name path (exact match)
          - Internal table name only (when unambiguous)
          - Dataset ID (returns first table in that dataset)
        """
        all_tables = self.get_schemas()

        # Try exact name match (Dataset/Table)
        for tbl in all_tables:
            if tbl.name == table_name:
                return tbl

        # A bare table name must not silently choose a different model.
        matches = [tbl for tbl in all_tables
                   if ((tbl.metadata_json or {}).get("powerbi") or {}).get("tableName") == table_name]
        if len(matches) > 1:
            raise ValueError(f"Ambiguous Power BI reference '{table_name}'; use the exact schema table name.")
        if matches:
            return matches[0]

        # Try by dataset ID (returns first table in that dataset)
        for tbl in all_tables:
            metadata = tbl.metadata_json or {}
            pbi = metadata.get("powerbi") or {}
            if pbi.get("datasetId") == table_name:
                return tbl

        raise RuntimeError(f"Table not found for '{table_name}'")

    def execute_query(
        self,
        query: str,
        table_name: Optional[str] = None,
        dataset_id: Optional[str] = None,
        workspace_id: Optional[str] = None,
        max_rows: Optional[int] = None,
    ) -> pd.DataFrame:
        """
        Execute a DAX query against a dataset and return results as DataFrame.

        Args:
            query: DAX query string (must start with EVALUATE)
            table_name: Table name (e.g., "SalesModel/Customers") - will look up dataset_id/workspace_id
            dataset_id: Power BI dataset ID (alternative to table_name)
            workspace_id: Power BI workspace ID
            max_rows: Maximum rows to return

        Example:
            df = client.execute_query("EVALUATE Customers", "SalesModel/Customers")
            # or with explicit IDs:
            df = client.execute_query("EVALUATE Customers", dataset_id="abc", workspace_id="xyz")
        """
        if not query:
            raise ValueError("DAX query is required")

        # If table_name provided (but not dataset_id), resolve the IDs:
        # 1. From the attached persisted metadata map — zero API calls.
        # 2. Fallback: live discovery (cached on the instance after first use).
        lookup_error: Optional[str] = None
        if table_name and not dataset_id:
            meta = self._resolve_ids_from_metadata(table_name)
            if meta:
                dataset_id = meta.get("datasetId")
                workspace_id = workspace_id or meta.get("workspaceId")
            elif getattr(self, "_table_metadata_attached", False):
                # The platform attached the activated-table map; a name it
                # does not contain is not an activated table. Do not fall back
                # to a live crawl, which would resolve tables the agent manager
                # left out of this agent.
                blocked_hit = self._blocked_schema_name(table_name)
                if blocked_hit:
                    allowed = self._activated_tables_in_dataset(
                        self._blocked_dataset_for(table_name) or ""
                    )
                    raise ValueError(
                        f"Table '{blocked_hit}' is not activated for this agent and cannot be queried. "
                        "Activated tables in this semantic model: "
                        f"{', '.join(allowed) if allowed else '(none)'}."
                    )
                lookup_error = "not an activated table of this agent"
            else:
                try:
                    table = self.get_schema(table_name)
                    pbi = (table.metadata_json or {}).get("powerbi") or {}
                    dataset_id = pbi.get("datasetId")
                    workspace_id = workspace_id or pbi.get("workspaceId")
                except Exception as e:
                    lookup_error = str(e)

        if not dataset_id:
            known = sorted(self._table_metadata_map.keys())
            hint = (
                f" Known schema tables include: {', '.join(known[:10])}"
                f"{', ...' if len(known) > 10 else ''}."
                if known else ""
            )
            if table_name:
                detail = f" Lookup failed: {lookup_error}" if lookup_error else ""
                raise ValueError(
                    f"Could not resolve Power BI dataset for table '{table_name}'.{detail} "
                    "Pass the schema table name EXACTLY as shown in the schema context "
                    "(format 'Dataset/Table'), or pass explicit dataset_id=/workspace_id= "
                    f"from the table's powerbi metadata.{hint}"
                )
            raise ValueError(
                "execute_query needs a target dataset: pass the schema table name as the "
                "second argument (format 'Dataset/Table', exactly as shown in the schema "
                "context), or explicit dataset_id=/workspace_id= from the table's powerbi "
                f"metadata. Do not ask the user for these IDs.{hint}"
            )

        self._assert_dax_tables_activated(query, dataset_id)
        # The ids go into the executeQueries URL path: each must be a GUID
        # before a URL is built or a token requested (a workspace may be absent).
        if not _is_guid(dataset_id) or not (workspace_id is None or _is_guid(workspace_id)):
            raise ReadOnlyViolation(
                "Power BI dataset_id and workspace_id must be GUIDs; pass the schema "
                "table name, or the ids from the table's powerbi metadata."
            )
        return self._execute_dax_internal(workspace_id, dataset_id, query, max_rows=max_rows)

    def _blocked_schema_name(self, table_name: str) -> str | None:
        """Schema name ('Dataset/Table') of a NOT-activated catalog table that
        `table_name` refers to, or None."""
        lowered = (table_name or "").strip().lower()
        if not lowered:
            return None
        for _ds_id, tables in (getattr(self, "_blocked_tables_by_dataset", None) or {}).items():
            for internal, schema_name in tables.items():
                if lowered in (schema_name.lower(), internal.lower()):
                    return schema_name
        return None

    def _blocked_dataset_for(self, table_name: str) -> str | None:
        lowered = (table_name or "").strip().lower()
        for ds_id, tables in (getattr(self, "_blocked_tables_by_dataset", None) or {}).items():
            for internal, schema_name in tables.items():
                if lowered in (schema_name.lower(), internal.lower()):
                    return ds_id
        return None

    def _dataset_query_url(self, workspace_id: Optional[str], dataset_id: str) -> str:
        """The executeQueries URL to use for this dataset.

        Workspace-scoped by default, but the tenant-level form once we've learned
        the caller has no role in that workspace (see `_execute_dax_internal`).
        """
        if workspace_id and workspace_id not in self._tenant_scoped_workspaces:
            return f"{self.BASE_URL}/groups/{workspace_id}/datasets/{dataset_id}/executeQueries"
        return f"{self.BASE_URL}/datasets/{dataset_id}/executeQueries"

    def execute_dax_rows(
        self,
        workspace_id: Optional[str],
        dataset_id: str,
        dax: str,
    ) -> tuple:
        """One executeQueries request, as the API answers it.

        Returns (rows, response_bytes): the rows are dicts keyed by the API's
        own column names ('Sales[Region]', '[Total]'), untouched. The
        extraction source needs both — the raw names are valid DAX column
        references it builds window filters from, and the byte size is one of
        the three ceilings at which a response may have been truncated.
        `_execute_dax_internal` frames the same result as a DataFrame for
        everyone else.
        """
        self.connect()
        url = self._dataset_query_url(workspace_id, dataset_id)

        body = {
            "queries": [{"query": dax}],
            "serializerSettings": {"includeNulls": True},
        }

        resp = self._request("POST", url, json_body=body, timeout=120)
        if resp.status_code in (401, 403) and workspace_id and workspace_id not in self._tenant_scoped_workspaces:
            fallback = f"{self.BASE_URL}/datasets/{dataset_id}/executeQueries"
            retry = self._request("POST", fallback, json_body=body, timeout=120)
            if retry.status_code < 300:
                self._tenant_scoped_workspaces.add(workspace_id)
                resp = retry
        if resp.status_code >= 300:
            detail = self._extract_pbi_error(resp)
            raise RuntimeError(
                f"DAX query failed: HTTP {resp.status_code} {detail or resp.text}"
            )

        payload = resp.json() or {}
        results = payload.get("results") or []
        tables = (results[0].get("tables") or []) if results else []
        rows = (tables[0].get("rows") or []) if tables else []
        return rows, len(resp.content or b"")

    def _execute_dax_internal(
        self,
        workspace_id: Optional[str],
        dataset_id: str,
        dax: str,
        max_rows: Optional[int] = None,
    ) -> pd.DataFrame:
        """Internal DAX execution.

        The workspace-scoped endpoint requires a workspace ROLE, not just access
        to the model: a user granted Build on a semantic model via item-level
        sharing gets 401 there, while the tenant-level
        `/datasets/{id}/executeQueries` answers 200 for the same identity and
        query. That topology is the norm under row-level security, where end
        users are deliberately kept out of the workspace (Contributor and above
        BYPASS RLS), so falling back is the difference between "works" and
        "every query 401s". The fallback result is remembered per workspace so
        each workspace costs at most one wasted request per client instance.
        """
        rows, _nbytes = self.execute_dax_rows(workspace_id, dataset_id, dax)

        if not rows:
            return pd.DataFrame()

        df = pd.DataFrame(rows)
        df.columns = self._clean_dax_columns(list(df.columns))

        if max_rows is not None and max_rows > 0 and len(df) > max_rows:
            df = df.head(max_rows)

        return df

    def prompt_schema(self) -> str:
        """Format schemas for LLM prompt."""
        schemas = self.get_schemas()
        return ServiceFormatter(schemas).table_str

    @property
    def description(self) -> str:
        text = "Power BI Client: discover semantic models and execute DAX queries."
        text += self.system_prompt()
        return text

    def system_prompt(self) -> str:
        return """
## Power BI DAX Query Guide

Execute DAX queries against Power BI semantic models.

### Schema Structure

Each Power BI table is exposed as a separate schema table named `Dataset/Table`:
- `SalesModel/Customers` - Customers table in SalesModel dataset
- `SalesModel/Orders` - Orders table in SalesModel dataset

Tables in the same dataset share the same `metadata.powerbi.datasetId` and can be joined via relationships (see `fks` field).

### Table Name vs DAX Table Name

- **Schema table name** (e.g., `SalesModel/Customers`) - Pass as second argument to `execute_query()`
- **DAX table name** - The part after `/` (e.g., `Customers`) - Use inside DAX queries

The DAX table name is also available in `metadata.powerbi.tableName`.

### How to Execute Queries

**Signature**: `execute_query(dax_query, table_name)` - BOTH arguments are REQUIRED!

```python
# Schema table name as 2nd arg, DAX table name in query
df = db_clients['powerbi'].execute_query(
    "EVALUATE TOPN(100, Customers)",  # DAX uses the table name (after /); always bounded
    "SalesModel/Customers"            # Schema table name (REQUIRED)
)

# Or with explicit IDs from the table's <powerbi datasetId=... workspaceId=.../> metadata:
df = db_clients['powerbi'].execute_query(
    "EVALUATE TOPN(100, Customers)",
    dataset_id="<datasetId>",
    workspace_id="<workspaceId>",
)
```

Every table's `datasetId`/`workspaceId` are shown in the schema context — NEVER ask the user for them.

### DAX Query Pattern

```dax
EVALUATE <table_expression>
```

### Examples

```dax
-- Aggregate at the grain the question needs (preferred)
EVALUATE
SUMMARIZECOLUMNS(
    Orders[Category],
    "Total", SUM(Orders[Amount])
)

-- Invoke a model measure by name instead of re-deriving it
EVALUATE
SUMMARIZECOLUMNS(
    Orders[Category],
    "Revenue", [Total Revenue]
)

-- Preview rows: ALWAYS bound with TOPN (quote table name if it has spaces)
EVALUATE TOPN(100, Customers)
EVALUATE TOPN(100, 'Order Details')

-- Filter and project inside the DAX, not in pandas
EVALUATE
CALCULATETABLE(
    SELECTCOLUMNS(Customers, "Name", Customers[Name], "Status", Customers[Status]),
    Customers[Status] = "Active"
)

-- Top N results
EVALUATE
TOPN(10,
    SUMMARIZECOLUMNS(Customers[Name], "Total", SUM(Orders[Value])),
    [Total], DESC
)

-- Two-step aggregation (group, then group the result): do BOTH steps in DAX.
-- Here: total per order first, then the average order total per segment.
EVALUATE
VAR PerOrder =
    ADDCOLUMNS(
        SUMMARIZE('Order Lines', 'Order Lines'[OrderId], Customers[Segment]),
        "OrderTotal", CALCULATE(SUM('Order Lines'[Amount]))
    )
RETURN
    GROUPBY(
        PerOrder,
        Customers[Segment],
        "Orders", COUNTX(CURRENTGROUP(), 1),
        "AvgOrderTotal", AVERAGEX(CURRENTGROUP(), [OrderTotal])
    )
```

### Query Cost and Performance

Every query is a LIVE evaluation on the semantic model over a REST endpoint
that serializes the whole result to JSON. Row count and column count drive
latency directly; an unbounded scan of a large table can take minutes.
- NEVER `EVALUATE <table>` on a fact table or any table that may be large.
  Aggregate with SUMMARIZECOLUMNS at the grain the question needs, or wrap
  the table in TOPN with an explicit row limit.
- Return only the columns you need (SELECTCOLUMNS / SUMMARIZECOLUMNS), not a
  whole table.
- Push filters into the DAX with CALCULATETABLE / FILTER. Never fetch
  everything and filter in pandas.
- When the answer needs two rounds of grouping (a total per order, then an
  average per segment; a value taken once per parent row, then summed), keep
  both rounds in ONE query: build the first grouping in a VAR with
  SUMMARIZE + ADDCOLUMNS, then GROUPBY that VAR. Inside GROUPBY only the X
  iterators over CURRENTGROUP() work (SUMX, AVERAGEX, MINX, MAXX, COUNTX) -
  plain SUM / AVERAGE on the VAR's column fail. Never download the detail
  rows to finish the grouping in pandas: that is the slow path, and a large
  detail result can be cut off by the API's response limits without an error.
- The row cap applied to the returned DataFrame does NOT make the query
  cheaper - the full result is fetched first. Bound the result in the DAX.
- Measures are the model's OWN business logic. When one exists for what is
  being asked (e.g. a total, a rate, an average), invoke it by name -
  `[Measure Name]` - instead of re-deriving it from raw columns with
  SUM/DIVIDE. A hand-rolled equivalent will not reproduce the measure's
  filter context and will disagree with the customer's own reports.
  `[measure -> Number]` shows what it returns; the definition is not always
  readable, and you do not need it to call it.

### Key DAX Syntax Rules
- Table names with spaces MUST use single quotes: 'Order Details'[Column]
- Column references: TableName[ColumnName] or 'Table Name'[ColumnName]
- Measure references: [MeasureName] (no table prefix)
- String literals use double quotes: "value"
- Relationships between tables are in `fks` - use RELATED() to traverse them
- An EMPTY `fks` list means the relationships could not be READ during indexing
  (that needs tenant-admin scope we may not have), NOT that the model has none.
  Never tell the user that tables cannot be joined, or that a table has no key
  to another, on the basis of missing `fks` - you cannot see that from here.
  The model's relationships are enforced by the DAX engine at query time
  regardless of what we indexed, so cross-table aggregation just works:
  `EVALUATE SUMMARIZECOLUMNS(Dim[Attr], "Total", SUM(Fact[Value]))` resolves the
  join itself. Try the query; a wrong-grain result is the signal there is no
  usable relationship, and a `[hidden]` column is still fully queryable.
- Row-level security may be filtering your results and you CANNOT tell. A
  row-filtered query returns HTTP 200 with fewer rows - indistinguishable from a
  genuinely small result - and whether a model is row-secured is not readable
  through the API with a normal user's token. A `rowLevelSecurity` marker in a
  table's Power BI metadata confirms RLS when present, but its ABSENCE proves
  nothing. So never describe a Power BI total as organization-wide, company-wide
  or complete: report it as the data visible to the current user. If the
  distinction matters for the answer, say so explicitly.
- The schema context already in this prompt is the primary description of the
  model. Do not spend queries re-discovering it. Bare INFO.TABLES() /
  INFO.COLUMNS() / INFO.RELATIONSHIPS() do NOT work via the REST API (HTTP 400).
  The INFO.VIEW.* family DOES work - INFO.VIEW.TABLES(), INFO.VIEW.COLUMNS(),
  INFO.VIEW.MEASURES(), INFO.VIEW.RELATIONSHIPS() - but each is another live
  request against the model, so use them ONLY when the indexed schema is
  actually missing something you need (a table or column you have reason to
  believe exists), never as a default exploration step.
- NEVER reference columns named `RowNumber-<GUID>` even if they appear in the
  schema - they are internal engine columns and any query using them fails
- In expression slots of SUMMARIZECOLUMNS / ADDCOLUMNS / ROW, a bare column
  reference fails with "A single value for column ... cannot be determined".
  Wrap it in an aggregation (MIN/MAX/COUNTROWS/...) or, for distinct values,
  group by the column instead: `EVALUATE SUMMARIZE(Users, Users[UserId])` or
  `EVALUATE DISTINCT(Users[UserId])`
"""

    # ----------------------------
    # Internal helpers
    # ----------------------------

    @staticmethod
    def _clean_dax_columns(columns: List[str]) -> List[str]:
        """
        Unwrap executeQueries column names to bare column names.

        The REST API returns '[Measure]' for measures/aliases and
        'Table[Column]' for table columns. str.strip("[]") only handles the
        first form — 'Sales[Region]' became 'Sales[Region'. Unwrap both forms,
        but keep the qualified 'Table[Column]' name whenever unwrapping would
        collide with another column in the same result set (e.g. both
        Customers[Name] and Products[Name] selected).
        """
        unwrapped = []
        for col in columns:
            m = re.match(r"^(?:[^\[\]]*\[)?([^\[\]]+)\]$", col or "")
            unwrapped.append(m.group(1) if m else col)

        counts = {}
        for name in unwrapped:
            counts[name] = counts.get(name, 0) + 1

        cleaned = []
        for original, bare in zip(columns, unwrapped):
            if counts[bare] > 1 and original != f"[{bare}]":
                # Ambiguous bare name: keep the table-qualified form, just
                # drop the trailing bracket noise ('Table[Column]' -> 'Table.Column').
                cleaned.append(original.rstrip("]").replace("[", "."))
            else:
                cleaned.append(bare)
        return cleaned

    def _build_headers(self) -> Dict[str, str]:
        if not self._access_token:
            raise RuntimeError("Not authenticated")
        return {
            "Authorization": f"Bearer {self._access_token}",
            "Content-Type": "application/json",
        }

    def _note_inconclusive(self, url: str) -> None:
        """Record that an executeQueries request for a model failed without
        saying anything about access to it."""
        if url.endswith("/executeQueries") and "/datasets/" in url:
            self._inconclusive_reads.add(url.split("/datasets/", 1)[1].split("/", 1)[0])

    def _request(self, method: str, url: str, json_body: Optional[Dict] = None,
                 timeout: int = 30, max_attempts: int = 3):
        """
        HTTP request with retry/backoff on 429 (throttling) and 5xx.
        Respects Retry-After when Power BI provides it. Returns the final
        response (does not raise on HTTP error status).
        """
        import time

        resp = None
        for attempt in range(1, max_attempts + 1):
            # Rate limit and token deadline apply to every attempt, retries
            # included (no-op outside a gated discovery phase).
            try:
                self._pass_query_gate(url)
                resp = self._http.request(
                    method, url, json=json_body, headers=self._build_headers(), timeout=timeout
                )
            except (QueryDeadlineReached, requests.RequestException):
                self._note_inconclusive(url)
                raise
            if resp.status_code in (401, 403) and self._token_expired():
                self._note_inconclusive(url)
            if resp.status_code != 429 and resp.status_code < 500:
                return resp
            if attempt >= max_attempts:
                self._note_inconclusive(url)
                return resp
            try:
                delay = float(resp.headers.get("Retry-After") or 0)
            except (TypeError, ValueError):
                delay = 0
            if delay <= 0:
                delay = 2 ** attempt  # 2s, 4s
            self._probe_sleep(min(delay, 30))
        return resp


# Compatibility alias for dynamic resolver expecting 'PowerbiClient'
PowerbiClient = PowerBIClient
