"""search_agents — find agents (data sources); never loads their schema.

RESEARCH tool. When a report reaches many agents, the planner sees a thin
``<available_agents>`` roster. search_agents matches the query against each
agent's name/description/primary instruction AND its schema (table and column
names), and returns a ranked LIST: name, id, folder, one-liner, size, and the
tables/columns that matched. It returns no schema. Loading is
set_report_agents' job: the planner then appends the loaded agents' schema to
the conversation once (see AgentV2._append_loaded_agents). The one exception:
when exactly one agent matches by name/description, search loads it through
the same run working set.
"""
from typing import Any, AsyncIterator, Dict, List, Type
import logging
import os
import re
from dataclasses import dataclass, field

from pydantic import BaseModel

from app.ai.tools.base import Tool
from app.utils.safe_regex import compile_bounded
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas.search_agents import (
    SearchAgentsInput,
    SearchAgentsItem,
    SearchAgentsOutput,
)
from app.ai.tools.schemas.events import (
    ToolEvent,
    ToolStartEvent,
    ToolEndEvent,
    ToolErrorEvent,
)

logger = logging.getLogger(__name__)

# Schema evidence per hit: how many matched tables / columns per table are shown.
_EVIDENCE_TABLES = 3
_EVIDENCE_COLUMNS = 4
# Column matching reads every candidate table's column list. Above this many
# tables across the candidates, fall back to table names only.
_COLUMN_SCAN_TABLE_CAP = int(os.environ.get("BOW_SEARCH_AGENTS_COLUMN_SCAN_CAP", "20000"))
_SPECIAL = re.compile(r"[\^\$\.\*\+\?\[\]\(\)\{\}\|]")


class _GlobPattern:
    """Unanchored `*`/`?` glob, matched per line in linear time.

    fnmatch.translate("*a*b*") compiles to a regex whose failed search rescans
    from every start position — quadratic on a long haystack, and the joined
    table list of a wide warehouse is tens of KB. Here the literal pieces
    between `*`s are found in order with one forward scan.
    """

    def __init__(self, glob: str):
        self._pieces = [
            re.compile("".join("." if ch == "?" else re.escape(ch) for ch in part), re.IGNORECASE)
            for part in glob.split("*") if part
        ]

    def _search_line(self, line: str) -> bool:
        pos = 0
        for piece in self._pieces:
            m = piece.search(line, pos)
            if not m:
                return False
            pos = m.end()
        return True

    def search(self, haystack: str) -> bool:
        return any(self._search_line(line) for line in haystack.split("\n"))


def compile_query_patterns(queries) -> list:
    """Query terms → patterns, forgiving like describe_tables/get_connection.

    Case-insensitive substring, `*`/`?` globs, naive singular/plural folding of
    the query term ("albums" must find table "Album"), plus raw regex for terms
    that carry regex metacharacters. Every pattern exposes `.search(text)` and
    runs in bounded time on any haystack.
    """
    patterns: list = []
    for q in queries or []:
        if not isinstance(q, str) or not q.strip():
            continue
        s = q.strip()
        variants = {s}
        low = s.lower()
        if low.endswith("ies") and len(low) > 4:
            variants.add(s[:-3] + "y")   # countries -> country
        if low.endswith("es") and len(low) > 3:
            variants.add(s[:-2])          # invoices -> invoic(e substring)
        if low.endswith("s") and len(low) > 2:
            variants.add(s[:-1])          # albums -> album
        for v in variants:
            try:
                # Short terms ("PO", "AWS") substring-match everywhere
                # ("portal", "flaws") — anchor them on word boundaries.
                esc = re.escape(v)
                if len(v) <= 3:
                    esc = rf"\b{esc}\b"
                patterns.append(re.compile(esc, re.IGNORECASE))
            except re.error:
                pass
        if "*" in s or "?" in s:
            patterns.append(_GlobPattern(s))
        if _SPECIAL.search(s):
            # Model-written regex: time-bounded so backtracking can't block the loop.
            rx = compile_bounded(s, re.IGNORECASE)
            if rx is not None:
                patterns.append(rx)
    return patterns


def match_quality(patterns, strong_haystack: str, weak_haystack: str):
    """(strength, hits) for one agent against the compiled patterns.

    strength: "strong" when any pattern hits the descriptive fields (name,
    description, one-liner, context), "weak" when only table/tool names hit,
    None when nothing matches. hits = how many patterns matched anywhere —
    multi-term coverage ranks a 3-term match above a 1-term match, so a music
    database matching only "invoices" sorts below a procurement source
    matching "purchase", "order" AND "invoices".
    """
    strong = any(p.search(strong_haystack) for p in patterns)
    hits = sum(1 for p in patterns if p.search(strong_haystack) or p.search(weak_haystack))
    if strong:
        return "strong", hits
    if hits:
        return "weak", hits
    return None, 0


@dataclass
class AgentScore:
    strong: bool = False
    hits: int = 0          # query terms that matched anywhere (generic terms excluded)
    weight: float = 0.0    # schema-match specificity, tie-break within equal hits
    evidence: List[str] = field(default_factory=list)


async def load_schema_index(db, ds_ids: List[str]) -> Dict[str, List[tuple]]:
    """{agent id: [(table, [visible columns])]} for active tables. Columns the
    admin excluded are left out: what the agent cannot see is not searchable.
    Above _COLUMN_SCAN_TABLE_CAP tables in total, table names only."""
    out: Dict[str, List[tuple]] = {i: [] for i in ds_ids}
    if not ds_ids:
        return out
    from sqlalchemy import func as _func, select as _select
    from app.models.datasource_table import DataSourceTable
    active = (DataSourceTable.datasource_id.in_(ds_ids), DataSourceTable.is_active == True)  # noqa: E712
    try:
        n = (await db.execute(_select(_func.count()).select_from(DataSourceTable).where(*active))).scalar() or 0
        with_cols = n <= _COLUMN_SCAN_TABLE_CAP
        cols = (DataSourceTable.datasource_id, DataSourceTable.name) + (
            (DataSourceTable.columns, DataSourceTable.excluded_columns) if with_cols else ())
        for row in (await db.execute(_select(*cols).where(*active))).all():
            names: List[str] = []
            if with_cols:
                hidden = {str(c).lower() for c in (row[3] or []) if c}
                names = [str(c.get("name")) for c in (row[2] or [])
                         if isinstance(c, dict) and c.get("name") and str(c.get("name")).lower() not in hidden]
            out.setdefault(str(row[0]), []).append((row[1] or "", names))
    except Exception:
        logger.debug("search_agents: schema index lookup failed", exc_info=True)
    return out


def score_agents(terms: List[list], strong_text: Dict[str, str], schema: Dict[str, List[tuple]]) -> Dict[str, AgentScore]:
    """Score every agent against the query; only agents with a hit are returned.

    ``terms`` holds one pattern list per query term (compile_query_patterns of
    that term alone), so a term's plural/regex variants count once.
    strong = a term hit the descriptive text (name, description, one-liner).
    Schema hits (table or column names) add evidence. A term that hits the
    schema of most agents (``id``, ``created_at``, ``campaigns``) says nothing
    about which agent to pick: it neither counts toward ``hits`` nor shows up
    as evidence.
    """
    def hit(pats, text):
        return any(p.search(text) for p in pats)

    per_agent: Dict[str, Dict[int, List[tuple]]] = {}
    for sid, tables in schema.items():
        found: Dict[int, List[tuple]] = {}
        for t_name, cols in tables:
            for ti, pats in enumerate(terms):
                t_hit = bool(t_name) and hit(pats, t_name)
                c_hit = [c for c in cols if hit(pats, c)]
                if t_hit or c_hit:
                    found.setdefault(ti, []).append((t_name, c_hit))
        per_agent[sid] = found
    spread = {ti: sum(1 for f in per_agent.values() if ti in f) for ti in range(len(terms))}
    generic_at = max(3, (len(strong_text) + 1) // 2)
    out: Dict[str, AgentScore] = {}
    for sid, text in strong_text.items():
        strong_terms = {ti for ti, pats in enumerate(terms) if hit(pats, text)}
        found = per_agent.get(sid, {})
        specific = {ti for ti in found if spread[ti] < generic_at}
        if not strong_terms and not specific:
            continue
        sc = AgentScore(strong=bool(strong_terms), hits=len(strong_terms | specific))
        tables: Dict[str, set] = {}
        for ti in sorted(specific):
            sc.weight += len(found[ti]) / spread[ti]
            for t_name, c_hit in found[ti]:
                tables.setdefault(t_name, set()).update(c_hit)
        for t_name, cols in list(tables.items())[:_EVIDENCE_TABLES]:
            shown = sorted(cols)[:_EVIDENCE_COLUMNS]
            sc.evidence.append(f"{t_name}({', '.join(shown)})" if shown else t_name)
        if len(tables) > _EVIDENCE_TABLES:
            sc.evidence.append(f"+{len(tables) - _EVIDENCE_TABLES} more tables")
        out[sid] = sc
    return out


def render_hit(it) -> str:
    """One line per agent: what the model needs to pick without the schema."""
    bits = [f"id={it.id}"]
    if it.item_count:
        bits.append(f"{it.item_count} {it.item_kind or 'tables'}")
    if it.folder_path:
        bits.append(f"folder: {it.folder_path}")
    if it.status and it.status != "published":
        bits.append(it.status)
    if it.surface == "email":
        bits.append("EMAIL agent — use search_email/read_email/list_emails, not file tools")
    elif it.surface == "chat":
        bits.append("CHAT agent — use search_chat_messages/read_chat_thread/list_chat_messages, not file tools")
    elif it.surface == "browser":
        bits.append("BROWSER agent — use the browser tools")
    if it.loaded:
        bits.append("LOADED — schema in context")
    if not it.attached:
        bits.append("not attached to this report yet")
    if it.needs_signin:
        bits.append("SIGN-IN REQUIRED — do not load it; if the request needs it, call request_agent_signin with its id")
    line = f"- {it.name} ({', '.join(bits)})"
    if it.description:
        line += f" — {it.description}"
    if it.matched_on:
        line += f"\n    matched: {'; '.join(it.matched_on)}"
    return line


def matches_directory_path(path: str, pattern: str) -> bool:
    """Match slash-delimited segments. A ** segment consumes zero or more."""
    from fnmatch import fnmatchcase
    segments = path.casefold().split("/")
    positions = {0}
    for part in pattern.strip("/").casefold().split("/"):
        if not positions:
            return False
        if part == "**":
            positions = set(range(min(positions), len(segments) + 1))
        else:
            positions = {i + 1 for i in positions if i < len(segments) and fnmatchcase(segments[i], part)}
    return len(segments) in positions


class SearchAgentsTool(Tool):
    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="search_agents",
            description=(
                "RESEARCH: Find agents (data sources). Returns a ranked LIST — name, id, folder, "
                "one-line description, size, and the tables/columns that matched — and NO schema. "
                "Matches your `query` terms (keyword, glob or regex, unioned) against each agent's "
                "name, description and primary instruction, and against its table and column names. "
                "To work with an agent, load it with set_report_agents(agent_ids=[...]): its schema "
                "is added to your context at the next step. (When exactly one agent matches by name "
                "or description, the search loads it for you — the result says so.) Omit `query` to "
                "list all candidate agents. For agent folders use directory=true, folder_id, or "
                "path_glob (Marketing/**); these browse organization folders, including empty "
                "folders, within report scope."
            ),
            category="research",
            version="2.0.0",
            input_schema=SearchAgentsInput.model_json_schema(),
            output_schema=SearchAgentsOutput.model_json_schema(),
            max_retries=1,
            timeout_seconds=25,
            idempotent=True,
            required_permissions=[],
            tags=["agent", "data_source", "search", "schema"],
            allowed_modes=["chat", "training"],
            examples=[
                {"input": {"query": ["revenue", "orders", "sales"], "limit": 5},
                 "description": "Find the agent that covers revenue/sales."},
                {"input": {"limit": 20}, "description": "List all candidate agents."},
            ],
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return SearchAgentsInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return SearchAgentsOutput

    async def run_stream(
        self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]
    ) -> AsyncIterator[ToolEvent]:
        try:
            data = SearchAgentsInput(**(tool_input or {}))
        except Exception as e:
            yield ToolErrorEvent(type="tool.error", payload={"error": f"Invalid input: {e}", "code": "INVALID_INPUT"})
            return

        yield ToolStartEvent(type="tool.start", payload={"query": data.query, "limit": data.limit, "title": data.title})

        db = runtime_ctx.get("db")
        organization = runtime_ctx.get("organization")
        user = runtime_ctx.get("user")
        report = runtime_ctx.get("report")
        mode = runtime_ctx.get("mode") or "chat"
        if not all([db, organization]):
            yield ToolErrorEvent(type="tool.error", payload={"error": "Missing required runtime context (db, organization)", "code": "MISSING_CONTEXT"})
            return

        try:
            from app.ai.tools.implementations.agent_focus_common import resolve_candidate_agents
            from app.ai.context.agent_roster import load_agent_one_liners, rank_agents_for_user

            browsing = data.directory or data.folder_id is not None or data.path_glob is not None
            if browsing:
                result = await self._browse_directory(data, db, organization, user, report, mode)
                yield ToolEndEvent(type="tool.end", payload={
                    "output": result.model_dump(),
                    "observation": {"summary": result.model_dump_json(exclude_none=True), "artifacts": []},
                })
                return

            # Same-query dedupe: an identical search this run already returned
            # (and its schemas stay loaded in context) — don't re-fetch.
            _seen: dict = runtime_ctx.setdefault("_search_agents_seen", {})
            _qkey = "|".join(sorted(q.strip().lower() for q in (data.query or []) if isinstance(q, str)))
            if data.same_folder_as:
                _qkey = f"folder:{data.same_folder_as}:{_qkey}"
            if _qkey and _qkey in _seen:
                prev = _seen[_qkey]
                msg = (
                    f"You already searched for this ({prev.get('head', 'same query')}); the result "
                    "is above. Load the agent(s) you need with set_report_agents, or work with "
                    "the ones already loaded — do not search again."
                )
                out = SearchAgentsOutput(success=True, agents=[], total=prev.get("total", 0), message=msg)
                yield ToolEndEvent(type="tool.end", payload={"output": out.model_dump(),
                                    "observation": {"summary": msg, "artifacts": []}})
                return

            candidates, scope, attached_ids = await resolve_candidate_agents(db, organization, user, report, mode)
            # Connectors are not searched for: the connected ones are already in
            # the <connectors> block with their tools.
            from app.services.data_source_kind import is_connector
            candidates = [c for c in candidates if not is_connector(c)]
            from app.services.folder_service import visible_agent_paths
            paths = await visible_agent_paths(db, organization, user, candidates)
            if data.same_folder_as:
                home = next((a.folder_id for a in candidates if str(a.id) == data.same_folder_as
                             and str(a.id) in paths), None)
                candidates = [a for a in candidates if home and a.folder_id == home]
            if not candidates:
                out = SearchAgentsOutput(success=True, agents=[], total=0,
                                         message=f"No {scope} agents available to search in {mode} mode.")
                yield ToolEndEvent(type="tool.end", payload={"output": out.model_dump(),
                                    "observation": {"summary": out.message, "artifacts": []}})
                return

            cand_ids = [str(ds.id) for ds in candidates]
            schema = await load_schema_index(db, cand_ids)
            one_liners = await load_agent_one_liners(db, candidates, organization, user)

            queries = [q for q in (data.query or []) if isinstance(q, str) and q.strip()]
            patterns = compile_query_patterns(queries)
            term_patterns = [compile_query_patterns([q]) for q in queries]

            from app.ai.tools.implementations.agent_focus_common import signin_required_ids
            needs_signin = await signin_required_ids(db, candidates, user)
            usage = await rank_agents_for_user(db, str(organization.id), str(user.id) if user else None, cand_ids)
            focus_ids = set(str(x) for x in (getattr(report, "focused_data_source_ids", None) or [])) if report else set()
            loaded = runtime_ctx.get("loaded_agent_ids")
            loaded_ids = set(loaded) if isinstance(loaded, set) else set()

            # Folder paths are NOT ranking signal: every agent in a folder shares
            # its path, so a query naming the folder would mark all of them
            # strong. Folders are browsed with directory/path_glob instead.
            strong_text = {
                str(ds.id): "\n".join([
                    getattr(ds, "name", "") or "", one_liners.get(str(ds.id), ""),
                    getattr(ds, "description", "") or "", getattr(ds, "context", "") or "", str(ds.id),
                ])
                for ds in candidates
            }
            scored = score_agents(term_patterns, strong_text, schema) if patterns else {}

            matched = [ds for ds in candidates if not patterns or str(ds.id) in scored]
            no_match_fallback = bool(patterns) and not matched
            folder_no_match = no_match_fallback and bool(getattr(report, "agent_folder_id", None))
            if no_match_fallback and not folder_no_match:
                matched = list(candidates)

            def _rank(ds):
                s = scored.get(str(ds.id))
                return (bool(s and s.strong), s.hits if s else 0, s.weight if s else 0.0, usage.get(str(ds.id), 0.0))
            matched.sort(key=_rank, reverse=True)
            total = len(matched)
            # What the search says about the agent meant is read from every
            # match: the limit only cuts what is listed.
            ranks = [(s.strong, s.hits, s.weight) for s in (scored.get(str(ds.id)) for ds in matched) if s]
            strong_total = sum(1 for strong, _, _ in ranks if strong)
            best_id = str(matched[0].id) if ranks and (len(ranks) == 1 or ranks[0] > ranks[1]) else None
            matched = matched[: data.limit]

            from app.ai.context.agent_roster import agent_tool_surface
            items = []
            for ds in matched:
                sid = str(ds.id)
                s = scored.get(sid)
                tables = schema.get(sid) or []
                items.append(SearchAgentsItem(
                    id=sid, name=getattr(ds, "name", "") or "",
                    folder_path=paths.get(sid),
                    description=one_liners.get(sid, "") or None,
                    status=getattr(ds, "publish_status", None),
                    reliability_status=getattr(ds, "reliability_status", None),
                    item_kind="tables" if tables else None,
                    item_count=len(tables),
                    focused=sid in focus_ids,
                    loaded=sid in focus_ids or sid in loaded_ids,
                    attached=sid in attached_ids,
                    needs_signin=sid in needs_signin,
                    surface=agent_tool_surface(ds) or None,
                    matched_on=(s.evidence if s else None) or None,
                    score=round(float(usage.get(sid, 0.0)), 3),
                    **self._icon_hints(ds),
                ))

            # Exactly one agent matched the request by name/description: load it
            # now (one fewer step). Anything else waits for an explicit
            # set_report_agents — loading on a guess is what floods context.
            auto = []
            strong_items = [it for it in items if (scored.get(it.id) and scored[it.id].strong)]
            only_strong = strong_total == 1 and len(strong_items) == 1
            if patterns and not no_match_fallback:
                from app.ai.tools.implementations.agent_focus_common import note_agents_chosen, note_best_match
                note_best_match(runtime_ctx, best_id)
                if only_strong:
                    note_agents_chosen(runtime_ctx, [strong_items[0].id])
            if (patterns and not no_match_fallback and only_strong
                    and strong_items[0].attached and not strong_items[0].needs_signin
                    and not strong_items[0].loaded and isinstance(loaded, set)):
                loaded.add(strong_items[0].id)
                strong_items[0].loaded = True
                auto = [strong_items[0]]

            if folder_no_match:
                head = ("No matching agent in this folder. If a published instruction names an agent, "
                        "search for its exact name. If that search also fails, ask for clarification.")
            elif no_match_fallback:
                head = (f"No direct match for {queries}; showing the {total} available {scope} "
                        "agent(s) ranked by your recent usage — pick from these.")
            else:
                head = f"Found {total} agent(s)" + (f" matching {queries}" if queries else "") + f" among {scope} agents."
            listing = "\n".join(render_hit(it) for it in items)
            if auto:
                tail = (f"Loaded {auto[0].name} (the only agent matching by name/description): its schema "
                        "is added to your context at the next step.")
            elif any(not it.loaded and not it.needs_signin for it in items):
                tail = ("No schema is loaded by this search. Pick the agent(s) you need and call "
                        "set_report_agents(agent_ids=[...]) — their schema is added to your context at "
                        "the next step. Do not query an agent before loading it.")
            else:
                tail = ""
            if total > len(items):
                tail += f"\n{total - len(items)} more not shown — narrow the query or raise limit."
            summary = f"{head}\n{listing}\n\n{tail}".strip()

            if _qkey:
                _seen[_qkey] = {"head": head, "summary": summary, "total": total}
            out = SearchAgentsOutput(success=True, agents=items, total=total, message=head)
            yield ToolEndEvent(type="tool.end", payload={
                "output": out.model_dump(),
                "observation": {
                    "summary": summary,
                    "artifacts": [{
                        "type": "agent_search_result",
                        "count": len(items),
                        "total": total,
                        "items": [{"id": it.id, "name": it.name, "focused": it.focused} for it in items],
                    }],
                },
            })
        except Exception as e:
            logger.exception(f"search_agents failed: {e}")
            yield ToolErrorEvent(type="tool.error", payload={"error": f"Search failed: {e}", "code": "SEARCH_FAILED"})

    async def _browse_directory(self, data, db, organization, user, report, mode):
        from fastapi import HTTPException
        from app.ai.tools.implementations.agent_focus_common import resolve_candidate_agents
        from app.services.data_source_kind import is_connector
        from app.services.folder_service import folder_path, load_report_folders, queryable_folder_tree

        if report is None or user is None:
            return SearchAgentsOutput(success=True, total=0, message="No directory in this report scope.")
        tree = await queryable_folder_tree(db, organization, user)
        try:
            candidates, scope, _ = await resolve_candidate_agents(db, organization, user, report, mode)
        except HTTPException as exc:
            if exc.status_code != 409 or exc.detail != "No available agents in this folder":
                raise
            candidates, scope = [], "folder"
        # A saved manual selection may outlive a grant or publishing change.
        # Re-check current eligibility before disclosing names or descriptions.
        if scope in {"attached", "managed"}:
            from app.ai.tools.implementations.agent_focus_common import accessible_agents
            eligible = {str(agent.id) for agent in await accessible_agents(db, organization, user)}
            candidates = [agent for agent in candidates if str(agent.id) in eligible]
        candidates = [agent for agent in candidates if not is_connector(agent)]
        selected = set(await load_report_folders(db, report)) if report else set()
        allowed = set()
        if scope == "accessible" and report is not None:
            allowed.update(tree)
        else:
            # Pinned agents reveal only their visible home paths. Explicitly
            # selected folders additionally expose their queryable descendants.
            for agent in candidates:
                node = getattr(agent, "folder_id", None)
                while node in tree and node not in allowed:
                    allowed.add(node)
                    node = tree[node][0]
            children = {}
            for fid, (parent, _) in tree.items():
                children.setdefault(parent, []).append(fid)
            pending = list(selected.intersection(tree))
            while pending:
                node = pending.pop()
                allowed.add(node)
                pending.extend(children.get(node, []))

        paths = {fid: folder_path(tree, fid, "/") for fid in allowed}
        if data.path_glob is not None:
            matched = {fid for fid, path in paths.items() if matches_directory_path(path, data.path_glob)}
            if data.folder_id is not None:
                matched &= {data.folder_id}
            folders = homes = matched
        elif data.folder_id is not None:
            homes = {data.folder_id} & allowed
            folders = {fid for fid in allowed if tree[fid][0] in homes}
        else:
            folders = {fid for fid in allowed if tree[fid][0] not in allowed}
            homes = {None}

        entries = [("folder", fid, paths[fid]) for fid in sorted(folders, key=lambda fid: (paths[fid].casefold(), fid))]
        agents = {str(a.id): a for a in candidates if getattr(a, "folder_id", None) in homes}
        entries.extend(("agent", aid, a.name) for aid, a in sorted(agents.items(), key=lambda pair: (pair[1].name.casefold(), pair[0])))
        result = SearchAgentsOutput(success=True, total=len(entries),
            message="Agent directory entries. Use offset to continue if more entries remain.")
        for kind, ident, name in entries[data.offset:data.offset + data.limit]:
            if kind == "folder":
                result.folders.append({"id": ident, "path": name})
            else:
                agent = agents[ident]
                result.agents.append(SearchAgentsItem(id=ident, name=name, folder_path=paths.get(agent.folder_id),
                    description=getattr(agent, "description", None)))
        return result

    @staticmethod
    def _icon_hints(ds: Any) -> Dict[str, Any]:
        """Icon props for DataSourceIcon: per-agent icon override, connection type,
        and catalog/connector key (best-effort; connections may not be loaded)."""
        hints: Dict[str, Any] = {"icon": getattr(ds, "icon", None)}
        try:
            conns = list(getattr(ds, "connections", None) or [])
            if conns:
                c0 = conns[0]
                hints["type"] = getattr(c0, "type", None)
                cfg = getattr(c0, "config", None) or {}
                if isinstance(cfg, dict):
                    hints["connector_key"] = cfg.get("catalog_key")
        except Exception:
            pass
        return hints
