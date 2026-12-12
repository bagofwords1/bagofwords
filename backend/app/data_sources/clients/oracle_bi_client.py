from app.data_sources.clients.progress import discovery_progress, discovery_items, IndexingCancelled
from app.data_sources.clients.base import DataSourceClient
from app.ai.code_execution.sql_guard import ReadOnlyViolation
from app.ai.prompt_formatters import Table, TableColumn, ServiceFormatter
from contextlib import contextmanager
from typing import Callable, List, Dict, Optional, Tuple
import logging
import re
import threading
import time
import unicodedata
import requests
from app.core.egress import pinned_session
import pandas as pd
from defusedxml import ElementTree as ET
from xml.etree.ElementTree import Element
from xml.sax.saxutils import escape as xml_escape


logger = logging.getLogger(__name__)

# The web services are versioned by namespace: an instance serves the versions
# its WSDL lists at /analytics-ws/saw.dll/wsdl/<version>. v12 is the default;
# older OBIEE releases document v6 / v7 and Oracle Analytics Cloud v13.
DEFAULT_API_VERSION = "v12"
_API_VERSION = re.compile(r"v\d{1,2}")
SOAP_NS = f"urn://oracle.bi.webservices/{DEFAULT_API_VERSION}"
XMLA_ROWSET_NS = "urn:schemas-microsoft-com:xml-analysis:rowset"
XSD_NS = "http://www.w3.org/2001/XMLSchema"
SOAP_ENV_NS = "http://schemas.xmlsoap.org/soap/envelope/"

_NS = {
    "soap": SOAP_ENV_NS,
    "rs": XMLA_ROWSET_NS,
    "xsd": XSD_NS,
}


# Logical SQL, as the Oracle BI Logical SQL Reference (12c, E77717) states it:
# the BI Server accepts SELECT statements (with subqueries and UNION / UNION
# ALL / INTERSECT / EXCEPT; a WITH ... SELECT is let through for the server
# to read or reject); comments are /* */, // and # (to the line end);
# character literals are in single quotes and names with spaces in double
# quotes. `SET VARIABLE ...;` or `...:` may lead a SELECT, so ';' and ':' end
# a statement. Rules the reference does not settle are refused rather than
# guessed at: a backslash in a literal or a quoted name, '--', and a line
# end other than LF or CR (CR LF and a lone CR reach the server as LF: the
# text travels inside XML), '#' in code anywhere but at the start of the text
# or right after a space, a tab or a line end (a reader that allows '#' in
# names would not start a comment there), and '@{' anywhere
# (presentation variables are substituted before the BI Server reads the
# text, inside literals and comments too).
_LOGICAL_READ_VERBS = frozenset({"SELECT", "WITH"})
# EXECUTE PHYSICAL sends its text to a physical connection pool as it is and
# SELECT_PHYSICAL (also printed SELECT PHYSICAL) reads physical tables, so
# PHYSICAL is refused as a word of its own (a column of that name must be
# quoted); CALL runs a procedure, in a subquery or a WITH item too; the
# EVALUATE functions (every word starting with EVALUATE, EVALUATE_SCRIPT and
# later ones included) insert physical SQL expressions or run scripts (the
# reference's Database Functions section); AGGREGATES is the word of
# CREATE / DELETE AGGREGATES. INSERT is not refused: in Logical SQL it is a
# string function.
_LOGICAL_REFUSED_WORDS = frozenset({"EXECUTE", "SELECT_PHYSICAL", "PHYSICAL", "CALL", "AGGREGATES"})
# '#' starts a comment only at the start of the text or right after one of these.
_LOGICAL_HASH_COMMENT_AFTER = " \t\r\n"
_LOGICAL_REFUSED_PREFIX = "EVALUATE"
_LOGICAL_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*", re.ASCII)
_LOGICAL_LINE_ENDS = "\n\r"
_LOGICAL_AMBIGUOUS_LINE_ENDS = re.compile("[\x0b\x0c\x85\N{LINE SEPARATOR}\N{PARAGRAPH SEPARATOR}]")


def _logical_refuse(reason: str) -> ReadOnlyViolation:
    return ReadOnlyViolation(f"Logical SQL refused: {reason}.")


def _skip_logical_quoted(statement: str, i: int, close: str) -> int:
    """Index after the literal or quoted name that opens at i (a doubled
    `close` stands for itself)."""
    j = i + 1
    while True:
        k = statement.find(close, j)
        if k < 0:
            raise _logical_refuse("unterminated string or quoted name")
        if "\\" in statement[j:k]:
            raise _logical_refuse("a backslash in a string or a quoted name")
        if statement.startswith(close * 2, k):
            j = k + 2
            continue
        return k + 1


def check_logical_sql(statement) -> None:
    """Refuse Logical SQL that is not one SELECT, before it is sent.

    The statement must be an exact str. '@{' is refused anywhere. Comments
    and literals are skipped by the rules above; the first word (after any
    opening parentheses) must be SELECT or WITH; a WITH statement must reach
    a SELECT after its list of named subqueries; no word of
    `_LOGICAL_REFUSED_WORDS` and no word starting with EVALUATE may appear in
    code; '#' in code must start the text or follow a space, a tab or a line
    end; nothing but comments may follow a ';' or a ':'.
    """
    if type(statement) is not str:
        raise _logical_refuse("the statement must be text (a plain str)")
    if _LOGICAL_AMBIGUOUS_LINE_ENDS.search(statement):
        raise _logical_refuse("use only LF or CR LF line ends")
    if "\x00" in statement:
        raise _logical_refuse("a NUL character")
    if "@{" in statement:
        raise _logical_refuse("'@{' (a presentation variable) is not allowed")
    first = None
    ended = False
    depth = 0
    # For a WITH statement: the depth of its list of named subqueries, and
    # where the scan stands in it ("list"; "closed": a subquery's parenthesis
    # just closed; "open": the main statement opened with a parenthesis;
    # "select": the main SELECT reached).
    with_depth, with_state = None, None
    i, n = 0, len(statement)
    while i < n:
        ch = statement[i]
        if ch == "#" and i > 0 and statement[i - 1] not in _LOGICAL_HASH_COMMENT_AFTER:
            raise _logical_refuse("'#' not after a space or a line end; put a space before a '#' comment")
        if statement.startswith(("//", "#"), i):
            while i < n and statement[i] not in _LOGICAL_LINE_ENDS:
                i += 1
            continue
        if statement.startswith("/*", i):
            end = statement.find("*/", i + 2)
            if end < 0 or "/*" in statement[i + 2:end]:
                raise _logical_refuse("unterminated or nested block comment")
            i = end + 2
            continue
        if statement.startswith("--", i):
            raise _logical_refuse("'--' is not a Logical SQL comment; use /* */ or //")
        if ch.isspace() or unicodedata.category(ch) in ("Cc", "Cf", "Zs", "Zl", "Zp"):
            i += 1
            continue
        if ended:
            raise _logical_refuse("only one statement may be sent")
        if first is None and ch == "(":
            depth += 1
            i += 1
            continue
        word = _LOGICAL_WORD.match(statement, i)
        upper = word.group().upper() if word else ch
        if first is None:
            first = upper
            if first not in _LOGICAL_READ_VERBS:
                raise _logical_refuse("only SELECT and WITH statements are allowed")
            if first == "WITH":
                with_depth, with_state = depth, "list"
        elif with_state in ("closed", "open"):
            if upper == "SELECT":
                with_state = "select"
            elif ch == "(":
                with_state = "open"
            elif with_state == "closed" and upper in ("AS", ","):
                with_state = "list"
            else:
                raise _logical_refuse("a WITH statement must end in a SELECT")
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if with_state == "list" and depth == with_depth:
                with_state = "closed"
            elif with_state != "select" and with_depth is not None and depth < with_depth:
                raise _logical_refuse("a WITH statement must end in a SELECT")
        if word:
            if upper in _LOGICAL_REFUSED_WORDS or upper.startswith(_LOGICAL_REFUSED_PREFIX):
                raise _logical_refuse(f"{upper} is not allowed")
            i = word.end()
        elif ch in "'\"":
            i = _skip_logical_quoted(statement, i, ch)
        elif ch in ";:":
            ended = True
            i += 1
        else:
            i += 1
    if first is None:
        raise _logical_refuse("no statement")
    if first == "WITH" and with_state != "select":
        raise _logical_refuse("a WITH statement must end in a SELECT")


class OracleBIFault(RuntimeError):
    """A SOAP fault the BI Presentation Services answered with."""


def _local(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _descendants(el: Element, name: str) -> List[Element]:
    """Elements named `name` under `el`, whatever their namespace: the
    response namespace follows the web services version the server speaks."""
    return [e for e in el.iter() if _local(e.tag) == name]


def _children(el: Element, name: str) -> List[Element]:
    return [e for e in el if _local(e.tag) == name]


def _child_text(el: Element, name: str) -> str:
    for child in el:
        if _local(child.tag) == name:
            return (child.text or "").strip()
    return ""


def split_identifier(name: str) -> List[str]:
    """The parts of a Logical SQL name as the metadata service prints it:
    `"A - Sample Sales"."Products"."Product"` -> the three names, without
    their quotes (a doubled quote inside a quoted part stands for one)."""
    text = (name or "").strip()
    parts: List[str] = []
    i, n = 0, len(text)
    while i < n:
        if text[i] == '"':
            j, buf = i + 1, []
            while j < n:
                if text[j] == '"':
                    if text.startswith('""', j):
                        buf.append('"')
                        j += 2
                        continue
                    break
                buf.append(text[j])
                j += 1
            parts.append("".join(buf))
            i = j + 1
        else:
            j = text.find(".", i)
            j = n if j < 0 else j
            parts.append(text[i:j].strip())
            i = j
        if i < n and text[i] == ".":
            i += 1
    return [p for p in parts if p]


def quote_identifier(name: str) -> str:
    return '"' + (name or "").replace('"', '""') + '"'


def _last_part(name: str) -> str:
    parts = split_identifier(name)
    return parts[-1] if parts else (name or "").strip()


def _subject_area_plain(name: str) -> str:
    """A subject area's name without its quotes. Only a fully quoted name is
    unwrapped: a bare one is kept whole, dots included."""
    parts = split_identifier(name)
    text = (name or "").strip()
    return parts[0] if len(parts) == 1 and text.startswith('"') else text


_NO_AGGREGATION = frozenset({"", "none", "invalid", "unknown"})


class OracleBIClient(DataSourceClient):
    """
    Oracle Business Intelligence client (OBIEE / OAS / Oracle Analytics Cloud).

    Uses the BI Web Services SOAP API at /analytics-ws/saw.dll to:
      - authenticate via SAWSessionService.logon (SoapImpl=nQSessionService)
      - list subject areas via MetadataService.getSubjectAreas
      - describe subject areas (tables + columns) via MetadataService.describeSubjectArea
      - execute Logical SQL via XmlViewService.executeXMLQuery, reading every
        page with fetchNext

    Each operation (a connection test, a catalog crawl, a query) logs on, does
    its work and logs off, so no Presentation Services session outlives it and
    none can expire between two queries. `connect()` holds one session for a
    caller that wants to reuse it; that caller ends it with `close()`.
    """

    # Logical SQL: '' is a quote (Oracle BI EE Logical SQL Reference);
    # doubling the backslash too keeps one literal whether or not a backslash
    # escapes.
    sql_literal_style = "doubled"

    relative_date_hint = (
        "Logical SQL: CURRENT_DATE and TIMESTAMPADD(SQL_TSI_DAY, -7, CURRENT_DATE) "
        "(also SQL_TSI_MONTH / SQL_TSI_YEAR); never a literal date for a relative period."
    )

    # A query is a blocking SOAP call per page with no connection to cancel
    # from the side: a stopped chart stops waiting, the BI Server finishes
    # the page (app/data_sources/query_cancellation.py).
    source_cancel_unsupported = "Oracle BI answers a page in one blocking SOAP call"

    # Rows asked for per SOAP page. A page is one XML document held in memory
    # on both sides, so the page stays moderate and the total comes from paging.
    PAGE_ROWS = 5000
    DEFAULT_MAX_ROWS = 10000
    # An unfinished query may answer a page with no rows yet (the service's
    # fetchNext contract): how many such answers in a row are waited through.
    EMPTY_PAGE_POLLS = 30

    def __init__(
        self,
        host: str,
        username: Optional[str] = None,
        password: Optional[str] = None,
        verify_ssl: bool = True,
        timeout_sec: int = 60,
        subject_areas: Optional[str] = None,
        api_version: Optional[str] = None,
    ):
        self.host = (host or "").rstrip("/")
        self.username = username
        self.password = password
        self.verify_ssl = verify_ssl
        self.timeout_sec = timeout_sec
        version = (api_version or DEFAULT_API_VERSION).strip().lower()
        if not _API_VERSION.fullmatch(version):
            raise ValueError("api_version must look like v12 (the web services version of the WSDL)")
        self.api_version = version
        self._soap_ns = f"urn://oracle.bi.webservices/{version}"
        # Optional comma-separated subject area names limiting discovery
        # (mirrors the workspace filter on the Power BI connector).
        self.subject_areas = subject_areas
        self._subject_area_filter = {
            v.strip().strip('"').casefold() for v in (subject_areas or "").split(",") if v.strip()
        }

        self._session_id: Optional[str] = None
        # The HTTP session of the held BI session (`connect()`), cookies
        # included. An operation without a held session uses one of its own,
        # per thread: logon sets a session cookie, and two queries in flight
        # on one client must not send each other's.
        self._http: Optional[requests.Session] = None
        self._own = threading.local()
        # Subject areas the last crawl listed but could not describe: reported
        # by unindexed_table_prefixes() / index_stats() instead of failing the
        # whole crawl or silently dropping what an earlier crawl indexed.
        self.discovery_diagnostics: List[Dict] = []
        self._unread_subject_areas: List[str] = []
        self._sleep: Callable[[float], None] = time.sleep

    # ------------------------------------------------------------------
    # Connection / auth
    # ------------------------------------------------------------------

    def _logon(self) -> str:
        if not self.host:
            raise RuntimeError("host is required")
        if not (self.username and self.password):
            raise RuntimeError("username and password are required")
        body = (
            f"<v:logon>"
            f"<v:name>{xml_escape(self.username)}</v:name>"
            f"<v:password>{xml_escape(self.password)}</v:password>"
            f"</v:logon>"
        )
        root = self._soap_call("nQSessionService", body)
        for el in _descendants(root, "sessionID"):
            if (el.text or "").strip():
                return el.text.strip()
        raise RuntimeError("Oracle BI logon did not return a sessionID")

    def _logoff_session(self, session_id: str) -> None:
        try:
            self._soap_call(
                "nQSessionService",
                f"<v:logoff><v:sessionID>{xml_escape(session_id)}</v:sessionID></v:logoff>",
            )
        except Exception as e:  # the session then ends at its idle timeout
            logger.debug("Oracle BI logoff failed: %s", e)

    def connect(self):
        """Hold one logged-on session until `close()`. The client's own
        operations do not need it: each opens and ends a session of its own."""
        if self._session_id:
            return
        if self._http is None:
            self._http = pinned_session()
        self._session_id = self._logon()

    def close(self) -> None:
        """End the held session, if any."""
        session_id, self._session_id = self._session_id, None
        if session_id:
            self._logoff_session(session_id)
        http, self._http = self._http, None
        if http is not None:
            http.close()

    def _logoff(self):
        self.close()

    @contextmanager
    def _session(self):
        """A session ID for one operation: the held one, or one logged on here
        and logged off when the operation ends, however it ends."""
        if self._session_id:
            yield self._session_id
            return
        own = self._http is None
        if own:
            self._own.http = pinned_session()
        try:
            session_id = self._logon()
            try:
                yield session_id
            finally:
                self._logoff_session(session_id)
        finally:
            if own:
                http, self._own.http = self._own.http, None
                http.close()

    def test_connection(self) -> Dict:
        try:
            with self._session() as sid:
                try:
                    areas = self._list_subject_areas(sid)
                except Exception as e:
                    return {
                        "success": False,
                        "connectivity": True,
                        "message": f"Authenticated but failed to list subject areas: {e}",
                    }
        except Exception as e:
            return {"success": False, "message": f"Authentication failed: {e}"}

        msg = f"Connected to Oracle BI. Found {len(areas)} subject area(s)."
        if not areas and self._subject_area_filter:
            msg += " (None matches the Subject Areas filter of this connection.)"
        elif not areas:
            msg += " (Instance has no deployed semantic model — deploy an RPD or Semantic Model to enable queries.)"
        return {"success": True, "message": msg, "subject_areas": len(areas)}

    # ------------------------------------------------------------------
    # Discovery
    # ------------------------------------------------------------------

    def _subject_area_selected(self, name: str, display_name: str = "") -> bool:
        if not self._subject_area_filter:
            return True
        candidates = {name.strip().casefold(), _subject_area_plain(name).casefold(), (display_name or "").strip().casefold()}
        return bool(candidates & self._subject_area_filter)

    def _list_subject_areas(self, session_id: str) -> List[Dict[str, str]]:
        """Subject areas the account sees (and the filter keeps), as
        {name, display_name}: `name` is what Logical SQL and the metadata
        service take, quotes included as the server prints it."""
        body = f"<v:getSubjectAreas><v:sessionID>{xml_escape(session_id)}</v:sessionID></v:getSubjectAreas>"
        root = self._soap_call("metadataService", body)
        areas: List[Dict[str, str]] = []
        for sa in _descendants(root, "subjectArea"):
            name = _child_text(sa, "name")
            display = _child_text(sa, "displayName")
            if name and self._subject_area_selected(name, display):
                areas.append({"name": name, "display_name": display})
        return areas

    def _list_subject_area_names(self) -> List[str]:
        with self._session() as sid:
            return [a["name"] for a in self._list_subject_areas(sid)]

    def _describe_subject_area(self, subject_area_name: str, session_id: Optional[str] = None) -> Dict:
        """Describe one subject area with tables and columns."""
        if session_id is None:
            with self._session() as sid:
                return self._describe_subject_area(subject_area_name, sid)
        body = (
            f"<v:describeSubjectArea>"
            f"<v:subjectAreaName>{xml_escape(subject_area_name)}</v:subjectAreaName>"
            f"<v:detailsLevel>IncludeTablesAndColumns</v:detailsLevel>"
            f"<v:sessionID>{xml_escape(session_id)}</v:sessionID>"
            f"</v:describeSubjectArea>"
        )
        root = self._soap_call("metadataService", body)
        found = _descendants(root, "subjectArea")
        if not found:
            return {}
        sa = found[0]

        # Guard against the phantom-echo behaviour: when the subject area
        # does not exist the BI Server still echoes the name back with an
        # empty businessModel and no tables.
        business_model = _child_text(sa, "businessModel")
        table_elements = _children(sa, "tables")
        if not business_model and not table_elements:
            return {}

        tables: List[Dict] = []
        for tbl in table_elements:
            tbl_name = _child_text(tbl, "name")
            columns: List[Dict] = []
            for col in _children(tbl, "columns"):
                columns.append({
                    "name": _child_text(col, "name"),
                    "display_name": _child_text(col, "displayName"),
                    "data_type": _child_text(col, "dataType") or "unknown",
                    "description": _child_text(col, "description") or None,
                    # Set for a column the semantic model aggregates by itself.
                    "aggr_rule": _child_text(col, "aggrRule") or None,
                    "aggregateable": _child_text(col, "aggregateable").lower() == "true",
                })
            tables.append({
                "name": tbl_name,
                "display_name": _child_text(tbl, "displayName") or _last_part(tbl_name),
                "description": _child_text(tbl, "description") or None,
                "columns": columns,
            })

        return {
            "name": _child_text(sa, "name") or subject_area_name,
            "display_name": _child_text(sa, "displayName"),
            "description": _child_text(sa, "description") or None,
            "business_model": business_model or None,
            "tables": tables,
        }

    @staticmethod
    def _column(col: Dict) -> Optional[TableColumn]:
        """One presentation column, under the name Logical SQL takes."""
        name = _last_part(col.get("name") or "") or (col.get("display_name") or "")
        if not name:
            return None
        description = col.get("description")
        caption = col.get("display_name") or ""
        if caption and caption != name:
            # The caption is what users see in Oracle BI and may be localized;
            # a query still needs the name.
            shown = f'Shown to users as "{caption}".'
            description = f"{shown} {description}" if description else shown
        metadata = None
        rule = (col.get("aggr_rule") or "").strip()
        if rule.lower() not in _NO_AGGREGATION:
            metadata = {"role": "measure", "summarize_by": rule}
        return TableColumn(
            name=name,
            dtype=(col.get("data_type") or "unknown"),
            description=description,
            metadata=metadata,
        )

    def _tables_of(self, sa_name: str, desc: Dict) -> List[Table]:
        sa_plain = _subject_area_plain(desc.get("name") or sa_name)
        sa_caption = desc.get("display_name") or sa_plain
        tables: List[Table] = []
        for t in desc.get("tables", []):
            table_plain = _last_part(t.get("name") or "") or (t.get("display_name") or "")
            if not table_plain:
                continue
            table_caption = t.get("display_name") or table_plain
            cols = [c for c in (self._column(c) for c in t.get("columns", [])) if c is not None]
            meta = {
                "subjectArea": sa_name,
                "subjectAreaDisplayName": sa_caption,
                "tableName": t.get("name"),
                "tableDisplayName": table_caption,
            }
            # Rendered to the agent (tables_schema_section._TABLE_META_KEYS)
            # only where the caption users know differs from the name.
            if table_caption != table_plain:
                meta["caption"] = table_caption
            if sa_caption != sa_plain:
                meta["subjectAreaCaption"] = sa_caption
            tables.append(Table(
                name=f"{sa_plain}/{table_plain}",
                description=t.get("description") or desc.get("description"),
                columns=cols,
                pks=[],
                fks=[],
                is_active=True,
                metadata_json={"oracle_bi": meta},
            ))
        return tables

    @discovery_progress
    def get_schemas(self, progress_callback=None) -> List[Table]:
        """One Table per presentation table, named `SubjectArea/Table` by the
        names Logical SQL takes (not the captions, which may be localized).

        A subject area that cannot be described is skipped and reported
        (`index_stats`, `unindexed_table_prefixes`); the crawl fails only
        when none could be read.
        """
        self.discovery_diagnostics = []
        self._unread_subject_areas = []
        tables: List[Table] = []
        with self._session() as sid:
            areas = self._list_subject_areas(sid)
            for area in discovery_items(areas, 'subject_areas', label=lambda a: _subject_area_plain(a["name"])):
                sa_name = area["name"]
                try:
                    desc = self._describe_subject_area(sa_name, sid)
                except IndexingCancelled:
                    raise
                except Exception as e:
                    reason = str(e)[:300]
                    logger.warning("Oracle BI: subject area %s could not be described: %s", sa_name, reason)
                    self.discovery_diagnostics.append({"subjectArea": _subject_area_plain(sa_name), "reason": reason})
                    self._unread_subject_areas.append(_subject_area_plain(sa_name))
                    continue
                if desc:
                    tables.extend(self._tables_of(sa_name, desc))
        if areas and len(self._unread_subject_areas) == len(areas):
            raise RuntimeError(
                "Oracle BI: no subject area could be described. "
                f"First error: {self.discovery_diagnostics[0]['reason']}"
            )
        return tables

    def unindexed_table_prefixes(self) -> List[str]:
        """Subject areas the last crawl skipped (see
        `DataSourceClient.unindexed_table_prefixes`): a refresh keeps the
        tables an earlier crawl indexed for them."""
        return sorted(self._unread_subject_areas)

    def index_stats(self) -> dict:
        diags = self.discovery_diagnostics or []
        if not diags:
            return {}
        return {"unreadable_subject_areas": diags, "unreadable_subject_area_count": len(diags)}

    def get_schema(self, table_name: str) -> Table:
        """Resolve a single Table by its schema name, or by a table name or
        caption when only one subject area has it."""
        all_tables = self.get_schemas()
        for tbl in all_tables:
            if tbl.name == table_name:
                return tbl
        matches = []
        for tbl in all_tables:
            meta = (tbl.metadata_json or {}).get("oracle_bi") or {}
            if table_name in (meta.get("tableName"), meta.get("tableDisplayName"), tbl.name.split("/", 1)[-1]):
                matches.append(tbl)
        if len(matches) > 1:
            raise ValueError(f"Ambiguous Oracle BI reference '{table_name}'; use the exact schema table name.")
        if matches:
            return matches[0]
        raise RuntimeError(f"Table not found for '{table_name}'")

    # ------------------------------------------------------------------
    # Query execution
    # ------------------------------------------------------------------

    def execute_query(
        self,
        query: str,
        table_name: Optional[str] = None,
        max_rows: Optional[int] = DEFAULT_MAX_ROWS,
    ) -> pd.DataFrame:
        """
        Execute a Logical SQL statement via XmlViewService.executeXMLQuery.

        Args:
            query: Logical SQL (uses presentation column names, e.g.
                   `SELECT "Products"."Product" FROM "A - Sample Sales"`).
            table_name: optional hint; not required because the subject area
                        is named directly in the Logical SQL.
            max_rows: most rows returned. Pages are read until the result is
                      complete or passes this; a result cut here says so in
                      `df.attrs["bow_notice"]`.
        """
        if not query or (isinstance(query, str) and not query.strip()):
            raise ValueError("Logical SQL query is required")
        check_logical_sql(query)
        limit = int(max_rows) if max_rows and int(max_rows) > 0 else self.DEFAULT_MAX_ROWS
        # One row past the limit is enough to know the result was cut.
        page_rows = min(self.PAGE_ROWS, limit + 1)

        report_xml = (
            '<report xmlns="com.siebel.analytics.web/report/v1.1">'
            '<criteria xsi:type="sawx:expr" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
            f"<logicalSQL>{xml_escape(query)}</logicalSQL>"
            "</criteria>"
            "</report>"
        )
        # The report travels as CDATA; xml_escape left no '>' in the statement,
        # so the CDATA end marker cannot occur in it.

        with self._session() as sid:
            body = (
                "<v:executeXMLQuery>"
                "<v:report><v:reportXml>"
                f"<![CDATA[{report_xml}]]>"
                "</v:reportXml></v:report>"
                # Schema and data: the column headings live in the schema.
                "<v:outputFormat>SAWRowsetSchemaAndData</v:outputFormat>"
                "<v:executionOptions>"
                "<v:async>false</v:async>"
                f"<v:maxRowsPerPage>{page_rows}</v:maxRowsPerPage>"
                "<v:refresh>false</v:refresh>"
                "<v:presentationInfo>true</v:presentationInfo>"
                "</v:executionOptions>"
                f"<v:sessionID>{xml_escape(sid)}</v:sessionID>"
                "</v:executeXMLQuery>"
            )
            columns, rows, query_id, finished = self._read_page(self._soap_call("xmlViewService", body))
            empty_polls = 0
            try:
                while not finished and len(rows) <= limit:
                    if not query_id:
                        raise RuntimeError("Oracle BI returned an unfinished result without a query ID")
                    page_columns, page, next_id, finished = self._read_page(self._soap_call(
                        "xmlViewService",
                        f"<v:fetchNext><v:queryID>{xml_escape(query_id)}</v:queryID>"
                        f"<v:sessionID>{xml_escape(sid)}</v:sessionID></v:fetchNext>",
                    ))
                    columns = columns or page_columns
                    query_id = next_id or query_id
                    rows.extend(page)
                    if page or finished:
                        empty_polls = 0
                        continue
                    empty_polls += 1
                    if empty_polls >= self.EMPTY_PAGE_POLLS:
                        raise RuntimeError("Oracle BI query did not finish: the server kept answering empty pages")
                    self._sleep(min(0.25 * 2 ** (empty_polls - 1), 2.0))
            finally:
                if not finished and query_id:
                    self._cancel_query(query_id, sid)

        truncated = len(rows) > limit
        df = self._frame(columns, rows[:limit])
        if truncated:
            df.attrs["bow_notice"] = (
                f"Oracle BI result cut at {limit} rows: the query returns more. Totals over this frame "
                "are incomplete; aggregate in the Logical SQL, narrow the filter, or raise max_rows."
            )
        return df

    def _cancel_query(self, query_id: str, session_id: str) -> None:
        """Release a query that was not read to its last row."""
        try:
            self._soap_call(
                "xmlViewService",
                f"<v:cancelQuery><v:queryID>{xml_escape(query_id)}</v:queryID>"
                f"<v:sessionID>{xml_escape(session_id)}</v:sessionID></v:cancelQuery>",
            )
        except Exception as e:
            logger.debug("Oracle BI cancelQuery failed: %s", e)

    def _read_page(self, root: Element) -> Tuple[List[Dict], List[Dict], str, bool]:
        """(columns, rows, queryID, finished) of one QueryResults answer. A
        missing `finished` reads as finished: there is then nothing to page."""
        rowsets = _descendants(root, "rowset")
        text = (rowsets[0].text or "") if rowsets else ""
        ids = _descendants(root, "queryID")
        query_id = (ids[0].text or "").strip() if ids else ""
        flags = _descendants(root, "finished")
        finished = (flags[0].text or "").strip().lower() != "false" if flags else True
        columns, rows = self._read_rowset(text)
        return columns, rows, query_id, finished

    @staticmethod
    def _read_rowset(rowset_xml: str) -> Tuple[List[Dict], List[Dict]]:
        """(columns, rows) of a rowset XML string.

        The BI Server returns an XMLA rowset whose inline xsd schema defines
        each column (`Column0`...) with its type and, with presentationInfo,
        its `saw-sql:columnHeading` / `tableHeading`. Rows carry one element
        per non-null column. Error payloads reuse the <rowset> wrapper but
        hold free text with 'Error Codes:' instead of rows.
        """
        text = (rowset_xml or "").strip()
        if not text:
            return [], []
        try:
            rs_root = ET.fromstring(text)
        except ET.ParseError as e:
            raise RuntimeError(f"Failed to parse Oracle BI rowset: {e}")

        row_elements = rs_root.findall(f"{{{XMLA_ROWSET_NS}}}Row")
        if not row_elements and "Error Codes:" in text:
            err_text = (rs_root.text or "").strip() or text
            raise RuntimeError(f"Oracle BI query error: {err_text}")

        columns: List[Dict] = []
        for el in rs_root.iter(f"{{{XSD_NS}}}element"):
            name = el.get("name")
            if not name or name == "Row":
                continue
            column = {"name": name, "type": (el.get("type") or "").split(":", 1)[-1].lower()}
            for attr, val in el.attrib.items():
                key = _local(attr)
                if key in ("columnHeading", "tableHeading") and val:
                    column[key] = val
            columns.append(column)

        rows = [{_local(child.tag): child.text for child in row_el} for row_el in row_elements]
        return columns, rows

    @staticmethod
    def _headings(columns: List[Dict]) -> Dict[str, str]:
        """Frame column name per rowset column: its heading, made unique. Two
        columns with one heading get their table heading in front; a column
        without a heading keeps its rowset name (Column0...)."""
        raw = [c.get("columnHeading") or c["name"] for c in columns]
        names: List[str] = []
        for c, heading in zip(columns, raw):
            if raw.count(heading) > 1 and c.get("tableHeading"):
                heading = f"{c['tableHeading']}.{heading}"
            names.append(heading)
        seen: Dict[str, int] = {}
        out: Dict[str, str] = {}
        for c, heading in zip(columns, names):
            seen[heading] = seen.get(heading, 0) + 1
            out[c["name"]] = heading if seen[heading] == 1 else f"{heading} ({seen[heading]})"
        return out

    @classmethod
    def _frame(cls, columns: List[Dict], rows: List[Dict]) -> pd.DataFrame:
        order = [c["name"] for c in columns]
        if not rows:
            headings = cls._headings(columns)
            return pd.DataFrame(columns=[headings[c] for c in order] if order else None)

        df = pd.DataFrame(rows)
        if order:
            # A column null in every row has no element at all: add it back.
            for name in order:
                if name not in df.columns:
                    df[name] = None
            df = df[order + [c for c in df.columns if c not in order]]

        for column in columns:
            col, xsd_type = column["name"], column["type"]
            if xsd_type in {"double", "float", "decimal"}:
                df[col] = pd.to_numeric(df[col], errors="coerce")
            elif xsd_type in {"int", "integer", "long", "short", "byte",
                              "unsignedint", "unsignedlong", "unsignedshort"}:
                df[col] = pd.to_numeric(df[col], errors="coerce").astype("Int64")
            elif xsd_type in {"datetime", "date"}:
                df[col] = pd.to_datetime(df[col], errors="coerce")
            elif xsd_type == "boolean":
                df[col] = df[col].map(lambda v: None if v is None else str(v).strip().lower() in {"true", "1"})

        return df.rename(columns=cls._headings(columns))

    @classmethod
    def _parse_rowset(cls, rowset_xml: str) -> pd.DataFrame:
        """One rowset XML string as a DataFrame."""
        columns, rows = cls._read_rowset(rowset_xml)
        return cls._frame(columns, rows)

    # ------------------------------------------------------------------
    # Prompt / description
    # ------------------------------------------------------------------

    def prompt_schema(self) -> str:
        schemas = self.get_schemas()
        return ServiceFormatter(schemas).table_str

    @property
    def description(self) -> str:
        return (
            "Oracle BI Client: discover subject areas (MetadataService) and "
            "execute Logical SQL against the Oracle BI Server (XmlViewService). "
            "Works with OBIEE, Oracle Analytics Server, and Oracle Analytics Cloud."
        ) + self.system_prompt()

    def system_prompt(self) -> str:
        return """

## Oracle BI Logical SQL Guide

Execute Logical SQL against Oracle BI subject areas. Logical SQL is NOT
database SQL: it addresses the semantic model, and the BI Server works out
the joins and the aggregation itself.

### Schema Structure

Each presentation table is a schema table named `SubjectArea/Table`
(`A - Sample Sales/Products`, `A - Sample Sales/Base Facts`). Those are the
names a query takes. A `caption` on a table, or `Shown to users as "..."` in
a column description, is only the label Oracle BI displays: say it to the
user, never write it in a query.

### Writing a query

```sql
SELECT "Products"."Product Category", "Base Facts"."Revenue"
FROM "A - Sample Sales"
ORDER BY 2 DESC
FETCH FIRST 10 ROWS ONLY
```

- FROM names ONE subject area, in double quotes. A query never spans two.
- Reference every column as `"Table"."Column"`, both in double quotes,
  exactly as named in the schema (a double quote inside a name is doubled).
- No JOIN and no join conditions: the semantic model joins the tables of a
  subject area.
- No GROUP BY: the result is grouped by the non-measure columns of the
  SELECT list automatically.
- A column with `role="measure"` is aggregated by the model's own rule
  (`summarize_by`: Sum, Avg, CountDistinct, a ratio...). Select it BARE, as
  above. Do NOT wrap it in SUM()/AVG(): that aggregates a second time and is
  wrong for averages, distinct counts and ratios.
- Use an aggregate function only on a column that is not a measure
  (`COUNT(DISTINCT "Customers"."Customer ID")`).
- Row limit: `ORDER BY ... FETCH FIRST N ROWS ONLY`. `LIMIT` and `TOP` do
  not exist.
- Dates: `CURRENT_DATE`, `TIMESTAMPADD(SQL_TSI_MONTH, -12, CURRENT_DATE)`,
  `DATE '2024-01-31'`. Use BI Server functions, not a database dialect's.
- One SELECT per call (a WITH ... SELECT is accepted). Comments are
  `/* */`; `--` is not a comment.

```python
df = client.execute_query('''
    SELECT "Time"."Month", "Base Facts"."Revenue"
    FROM "A - Sample Sales"
    WHERE "Time"."Date" >= TIMESTAMPADD(SQL_TSI_MONTH, -12, CURRENT_DATE)
    ORDER BY 1
''')
```

### Results

- The DataFrame's columns are named by each column's heading in Oracle BI,
  which need not be the name or alias you wrote. Do not index by a name you
  assumed: set your own names by position first
  (`df.columns = ["month", "revenue"]`).
- `execute_query(..., max_rows=N)` returns at most N rows (default 10000).
  Let the query aggregate rather than fetching detail rows to total in pandas.
"""

    # ------------------------------------------------------------------
    # SOAP transport
    # ------------------------------------------------------------------

    def _soap_call(self, service: str, body_xml: str) -> Element:
        """
        POST a SOAP request to /analytics-ws/saw.dll?SoapImpl=<service> and
        return the parsed response root element. `body_xml` uses the `v`
        prefix for the web services namespace. Raises on HTTP errors and
        SOAP faults.
        """
        http = self._http or getattr(self._own, "http", None)
        if http is None:
            raise RuntimeError("Oracle BI: no session is open")

        url = f"{self.host}/analytics-ws/saw.dll?SoapImpl={service}"
        envelope = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<soapenv:Envelope '
            f'xmlns:soapenv="{SOAP_ENV_NS}" '
            f'xmlns:v="{self._soap_ns}">'
            "<soapenv:Body>"
            f"{body_xml}"
            "</soapenv:Body>"
            "</soapenv:Envelope>"
        )
        headers = {"Content-Type": "text/xml; charset=utf-8", "SOAPAction": ""}
        resp = http.post(
            url,
            data=envelope.encode("utf-8"),
            headers=headers,
            timeout=self.timeout_sec,
            verify=self.verify_ssl,
        )
        if resp.status_code >= 300:
            raise RuntimeError(
                f"Oracle BI SOAP call failed: {service} HTTP {resp.status_code} {resp.text[:500]}"
            )

        try:
            root = ET.fromstring(resp.content)
        except ET.ParseError as e:
            start = (resp.content or b"")[:200].lstrip().lower()
            if start.startswith((b"<!doctype html", b"<html")):
                raise RuntimeError(
                    f"Oracle BI answered {service} with a web page, not SOAP: /analytics-ws is probably "
                    "behind single sign-on or a proxy that does not forward it"
                )
            raise RuntimeError(f"Invalid SOAP response from {service}: {e}")

        fault = root.find(".//soap:Fault", _NS)
        if fault is not None:
            faultstring = (fault.findtext("faultstring") or "").strip()
            code = fault.find(".//{com.siebel.analytics.web/soap/error/v1}Code")
            code_text = (code.text.strip() if code is not None and code.text else "")
            msg = faultstring or "Oracle BI SOAP fault"
            if code_text:
                msg = f"{msg} [{code_text}]"
            raise OracleBIFault(msg)

        return root
