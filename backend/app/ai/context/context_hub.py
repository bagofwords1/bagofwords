"""
ContextHub - Main orchestrator for all agent context.
"""
import asyncio
import json
import logging
import os
import time
from typing import Optional, Dict, Any, Tuple, List
from sqlalchemy.ext.asyncio import AsyncSession

_hub_logger = logging.getLogger(__name__)

# Process-wide cache for the heaviest piece of `prime_static` —
# the schema build. Keyed by (org_id, sorted ds-ids tuple, build_id).
# Schemas only change when a data source is re-introspected or
# table_stats roll up; in steady state they're stable for minutes.
# Without this, every completion paid ~1.6s rebuilding the same
# TablesSchemaContext from scratch (the dominant chunk of "setup").
# TTL keeps freshness loose — out-of-band schema refreshes catch up
# within the window. For correctness-critical change events, callers
# can call `invalidate_schema_cache(org_id)` directly.
_SCHEMA_CACHE: Dict[Tuple[str, Tuple[str, ...], Optional[str]], Tuple[float, Any]] = {}
# 5 minutes: schemas only change on re-introspection / stats rollup,
# and a typical user reads + types between prompts longer than 60s.
# Bump cautiously — table_stats updates won't show up until the next
# refresh or explicit invalidate_schema_cache() call.
_SCHEMA_CACHE_TTL_S: float = 300.0

# Instructions are keyed on query, so cross-prompt hits are rare; the
# main win is when the same prompt fires twice (retries, scheduled
# reruns). 2 minutes covers that without giving stale rankings a long
# tail. Always-load instructions are query-independent so they're
# always correct; only LLM-ranked load_mode="auto" entries lag.
_INSTRUCTIONS_CACHE: Dict[Tuple[str, Tuple[str, ...], Optional[str], str], Tuple[float, Any]] = {}
_INSTRUCTIONS_CACHE_TTL_S: float = 120.0


def _cache_cap(env_name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(env_name, "") or default))
    except ValueError:
        return default


# Entries a worker keeps in each cache at most. A read never removes anything,
# so without a bound every distinct key stayed for the life of the process: the
# instructions cache is keyed on the prompt (one entry per question asked), and
# a schema entry holds a whole built catalog per data-source set, build and,
# for per-user connections, user.
_SCHEMA_CACHE_MAX: int = _cache_cap("BOW_SCHEMA_CACHE_MAX_ENTRIES", 64)
_INSTRUCTIONS_CACHE_MAX: int = _cache_cap("BOW_INSTRUCTIONS_CACHE_MAX_ENTRIES", 256)


def _cache_put(cache: Dict[Any, Tuple[float, Any]], key: Any, value: Any, ttl_s: float, max_entries: int) -> None:
    """Store one entry, then drop what can no longer be served (older than the
    TTL) and, past ``max_entries``, the entries stored longest ago."""
    now = time.monotonic()
    cache.pop(key, None)  # re-insert so dict order stays oldest-first
    cache[key] = (now, value)
    for k in [k for k, (stored_at, _) in cache.items() if now - stored_at >= ttl_s]:
        cache.pop(k, None)
    while len(cache) > max_entries:
        cache.pop(next(iter(cache)), None)


def invalidate_schema_cache(org_id: Optional[str] = None) -> None:
    """Drop cached schema entries. Pass org_id to scope; None drops all."""
    if org_id is None:
        _SCHEMA_CACHE.clear()
        return
    for k in list(_SCHEMA_CACHE.keys()):
        if k[0] == str(org_id):
            _SCHEMA_CACHE.pop(k, None)


def invalidate_instructions_cache(org_id: Optional[str] = None) -> None:
    """Drop cached instruction-build entries. Pass org_id to scope."""
    if org_id is None:
        _INSTRUCTIONS_CACHE.clear()
        return
    for k in list(_INSTRUCTIONS_CACHE.keys()):
        if k[0] == str(org_id):
            _INSTRUCTIONS_CACHE.pop(k, None)

from .context_specs import (
    ContextMetadata, ContextSnapshot, ContextBuildSpec,
    ContextObjectsSnapshot,
    SchemaContextConfig, MessageContextConfig, 
    WidgetContextConfig, InstructionContextConfig
)
from .builders.schema_context_builder import SchemaContextBuilder
from .builders.files_context_builder import FilesContextBuilder
from .builders.message_context_builder import MessageContextBuilder
from .builders.widget_context_builder import WidgetContextBuilder
from .builders.query_context_builder import QueryContextBuilder
from .builders.instruction_context_builder import InstructionContextBuilder, smart_instructions_on_demand
from .builders.code_context_builder import CodeContextBuilder
from .builders.resource_context_builder import ResourceContextBuilder
from .builders.observation_context_builder import ObservationContextBuilder
from .context_view import ContextView, StaticSections, WarmSections
from .builders.mention_context_builder import MentionContextBuilder
from .builders.entity_context_builder import EntityContextBuilder
from app.models.report import report_folder_ids
from app.ai.utils.token_counter import count_tokens


# Default caps to keep planner prompt small and predictable.
# messages_max is a count fallback — the real bound on conversation history
# is the token-budgeted compaction geometry (see context_compaction_service),
# which folds older turns into the rolling summary well before 40 heavy turns.
DEFAULT_CONTEXT_LIMITS = {
    "messages_max": 40,        # last N messages
    "observations_max": 8,   # last N observations
    "entities_max": 5,       # saved queries shown in full per turn (the rest by title)
}

# Hard ceiling for the assembled prompt (tokens).  Bedrock Sonnet caps at
# 200 K; even Anthropic direct benefits from staying well under the limit.
DEFAULT_TOKEN_BUDGET = 200_000
# Reserve room for the model's completion output so we don't fill the
# entire context window with the prompt.
_OUTPUT_RESERVE = 8_000


def _truncate_list(items, max_items):
    if not isinstance(items, list) or not max_items:
        return items
    return items[-max_items:]


def _safe_setattr_list(section, attr, max_items):
    """Safely truncate a list attribute on a section object."""
    try:
        if section and hasattr(section, attr):
            value = getattr(section, attr)
            if isinstance(value, list):
                setattr(section, attr, _truncate_list(value, max_items))
    except Exception:
        # Best-effort truncation only; never fail the refresh/build
        pass


def _section_token_length(text: Optional[str]) -> int:
    """Measure a section's size using token counts with safe fallbacks."""
    if not text:
        return 0
    try:
        return count_tokens(text)
    except Exception:
        # As a last resort, approximate via character length
        return len(text)


def _estimate_tokens_fast(text: str) -> int:
    """Fast token estimate without tiktoken overhead.

    3 chars/token, deliberately conservative: dense content (numeric data,
    JSON, non-Latin text) tokenizes closer to 2-3 chars/token, and this
    estimate gates the pre-send trim — an optimistic 4 chars/token let
    prompts pass the trim and still be rejected by the provider.
    """
    return len(text) // 3 if text else 0


def _trim_text_tail(text: str, keep_ratio: float, label: str = "") -> str:
    """Trim text keeping the tail (newest content). Returns trimmed string."""
    if not text:
        return text
    char_limit = int(len(text) * keep_ratio)
    if char_limit >= len(text):
        return text
    trimmed = text[-char_limit:]
    prefix = f"... ({label} trimmed to fit context budget)\n" if label else "... (trimmed)\n"
    return prefix + trimmed


def _trim_text_head(text: str, keep_ratio: float, label: str = "") -> str:
    """Trim text keeping its start, on a line break: for a section that lists
    the most relevant entries first."""
    kept = (text or "")[:int(len(text or "") * keep_ratio)]
    if not text or len(kept) == len(text):
        return text
    kept = kept.rsplit("\n", 1)[0]
    return f"{kept}\n... ({label} trimmed to fit context budget)" if label else f"{kept}\n... (trimmed)"


def _trim_messages_keep_pinned(text: str, keep_ratio: float) -> str:
    """Trim conversation history without ever cutting what is pinned.

    The rolling compaction summary (``<history_summary>``) and the report's
    opening exchange (``<opening_exchange>``) render ahead of
    ``<conversation>``. A plain tail-keeping cut removes them FIRST — the
    agent then forgets everything behind the compaction watermark exactly when
    the prompt is under the most pressure. Here the pinned prefix is kept
    verbatim and only the conversation body loses its OLDEST whole lines.
    """
    if not text:
        return text
    marker = "<conversation>"
    idx = text.find(marker)
    if idx < 0 and text.lstrip().startswith(("<history_summary>", "<opening_exchange>")):
        # Only pinned blocks (summary / opening exchange), no live window:
        # nothing here may be cut.
        return text
    if idx < 0:
        pinned, body, open_tag, close_tag = "", text, "", ""
    else:
        pinned = text[:idx]
        rest = text[idx + len(marker):]
        close = "</conversation>"
        end = rest.rfind(close)
        body = rest[:end] if end >= 0 else rest
        open_tag, close_tag = marker, (close if end >= 0 else "")
    # Trailing blank lines are formatting, not content: they must never take
    # the newest message's place in the kept tail.
    lines = body.rstrip("\n").split("\n")
    nonempty = [l for l in lines if l.strip()]
    if len(nonempty) <= 1:
        # One giant line (or unstructured text): no line boundary to cut at,
        # so cut its oldest characters — still never the pinned prefix.
        if len(body) <= _TRIM_FLOOR_CHARS:
            return text
        new_body = _trim_text_tail(body, keep_ratio, "conversation")
        return f"{pinned}{open_tag}{new_body}{close_tag}" if open_tag else pinned + new_body
    budget_chars = max(int(len(body) * keep_ratio), 1)
    kept: list = []
    size = 0
    for line in reversed(lines):
        if not kept:
            if len(line) + 1 > budget_chars:
                # The newest message alone is over budget: keep its end
                # (where the answer lands) rather than losing it entirely.
                kept.append("…" + line[-(budget_chars - 1):] if budget_chars > 1 else line[-1:])
                break
        elif size + len(line) + 1 > budget_chars:
            break
        kept.append(line)
        size += len(line) + 1
    kept.reverse()
    if kept == lines:
        kept = lines[1:]  # always make progress
    dropped = len(lines) - len(kept)
    note = f"... ({dropped} older conversation line(s) trimmed to fit context budget)"
    new_body = "\n".join([note] + kept) + "\n"
    if open_tag:
        return f"{pinned}{open_tag}{new_body}{close_tag}"
    return new_body


# Sections trim_context_to_budget may cut, first → last. Ordered by how
# recoverable the content is: file previews and old messages can be re-read
# on demand; schemas and instructions are cut only when nothing else is left.
# Every section IS cuttable — a section with no cutting stage is how a single
# oversized field (a multi-MB always-load instruction, a warehouse-wide
# schema render) used to sail through untouched and get the whole prompt
# rejected identically on every retry.
_TRIM_STAGES = (
    "files_context",
    "messages_context",
    "resources_combined",
    "resources_context",
    "schemas_combined",
    "schemas_excerpt",
    "entities_context",
    "mentions_context",
    "instructions",
)
# Don't bother halving a section below this size — the floor keeps a stub of
# every section so the model still knows the section exists, and guarantees
# the halving loop terminates.
_TRIM_FLOOR_CHARS = 2_000


def trim_context_to_budget(
    planner_input,
    model_context_window: Optional[int] = None,
) -> None:
    """Trim PlannerInput fields in priority order until the prompt fits.

    Mutates *planner_input* in place. Unlike the previous ratio-based
    best-effort (one fixed cut per section, then give up), this ENFORCES the
    budget: each section in ``_TRIM_STAGES`` is halved repeatedly — keeping
    the tail, newest content (the head, best matches, for entities) — until the total estimate fits or the section
    hits the floor, then the next section is attacked. A prompt only stays
    over budget when every section is already at its floor, which is logged
    as a warning instead of silently sending a prompt the provider will
    reject on every retry.
    """
    budget = (model_context_window or DEFAULT_TOKEN_BUDGET) - _OUTPUT_RESERVE
    if budget <= 0:
        budget = DEFAULT_TOKEN_BUDGET - _OUTPUT_RESERVE

    # Collect all string fields for a rough total estimate
    _str_fields = [
        "instructions", "schemas_combined", "schemas_excerpt",
        "files_context", "messages_context", "resources_context",
        "resources_combined", "mentions_context", "entities_context",
        "history_summary", "user_message",
    ]

    def _estimate_total() -> int:
        total = 0
        for f in _str_fields:
            total += _estimate_tokens_fast(getattr(planner_input, f, None) or "")
        # past_observations is a list of dicts – estimate via JSON dump
        past = getattr(planner_input, "past_observations", None)
        if past:
            try:
                total += _estimate_tokens_fast(json.dumps(past))
            except Exception:
                total += len(past) * 200  # rough fallback per observation
        # last_observation
        last = getattr(planner_input, "last_observation", None)
        if last:
            try:
                total += _estimate_tokens_fast(json.dumps(last))
            except Exception:
                total += 500
        return total

    if _estimate_total() <= budget:
        return  # nothing to do

    # --- Pass 0: drop old observations (cheap, biggest win on tool-heavy runs) ---
    past = getattr(planner_input, "past_observations", None)
    if past and len(past) > 2:
        planner_input.past_observations = past[-2:]
        if _estimate_total() <= budget:
            return

    # --- Halve sections in priority order until the estimate fits ---
    # Strict priority: a later section is only touched once every earlier one
    # is at its floor. Halving is geometric, so even a pathologically large
    # single section converges in ~log2(size/floor) steps.
    for field in _TRIM_STAGES:
        cut_from = None
        while _estimate_total() > budget:
            text = getattr(planner_input, field, None) or ""
            if not isinstance(text, str) or len(text) <= _TRIM_FLOOR_CHARS:
                break
            if cut_from is None:
                cut_from = len(text)
            if field == "messages_context":
                trimmed = _trim_messages_keep_pinned(text, 0.5)
                if trimmed == text:
                    break  # only the pinned summary/opening exchange is left
                setattr(planner_input, field, trimmed)
                continue
            # Saved queries that match the ask come first, the index after.
            trim = _trim_text_head if field == "entities_context" else _trim_text_tail
            setattr(planner_input, field, trim(text, 0.5, field))
        if cut_from is not None and field == "instructions":
            # Cutting into admin-authored instructions is a last resort the
            # org should hear about — it means the always-load corpus (or the
            # model's window) is undersized for this workspace.
            _hub_logger.warning(
                "[trim] context over budget after all other sections — cut "
                "<instructions> from %d chars to fit window (budget=%d tokens)",
                cut_from, budget,
            )
        if _estimate_total() <= budget:
            return

    # --- Everything at floor: drop to the single newest observation ---
    past = getattr(planner_input, "past_observations", None)
    if past and len(past) > 1:
        planner_input.past_observations = past[-1:]

    if _estimate_total() > budget:
        _hub_logger.warning(
            "[trim] prompt still over budget after trimming every section to "
            "floor (estimate=%d tokens, budget=%d) — provider may reject it",
            _estimate_total(), budget,
        )


class ContextHub:
    """
    Central hub for all agent context orchestration.
    
    Coordinates existing and new context builders to provide
    comprehensive context for agent execution.
    """
    
    def __init__(
        self,
        db: AsyncSession,
        organization,
        report,
        data_sources,
        user=None,
        head_completion=None,
        widget=None,
        organization_settings=None,
        build_id: Optional[str] = None,
        mode: Optional[str] = None,
        channel: Optional[str] = None,
    ):
        self.db = db
        # Guards `self.db` across the context builders. Every builder here is
        # constructed with this one AsyncSession, and an AsyncSession is not
        # safe for concurrent use — see `_run_builders`.
        self._db_lock = asyncio.Lock()
        self.organization = organization
        self.organization_settings = organization_settings
        self.data_sources = data_sources
        self.report = report
        self.mode = mode if mode is not None else getattr(report, "mode", None)
        from app.core.request_origin import conversation_application_id
        self.application_id = conversation_application_id(report)
        self._surface = channel
        self.user = user
        self.head_completion = head_completion
        self.widget = widget
        self.prompt_content = head_completion.prompt if head_completion else ""
        # Build system: specific instruction build to use (None = main build)
        self.build_id = build_id
        # Query the last prime_static() matched instructions against.
        self.last_instruction_query = None
        # Smart instructions the agent read (read_instruction) in this report,
        # by id. Handed to tool-less consumers via InstructionsSection.read_items.
        self.read_instruction_items = {}
        self._prior_reads_loaded = False
        # Instructions a decision found not to apply to this request, by id:
        # tool-less consumers stop getting them. Reading one again brings it
        # back for the rest of the run (kept_instruction_ids).
        self.cleared_instruction_ids = set()
        self.kept_instruction_ids = set()
        # Whether the org runs smart instructions on demand (set from the built
        # instructions section in prime_static). The read hand-off only runs
        # when it's on; off keeps the previous behavior unchanged.
        self.smart_on_demand = False
        
        # Initialize metadata
        self.metadata = ContextMetadata(
            organization_id=organization.id,
            user_id=user.id if user else None,
            report_id=report.id if report else None,
            completion_id=head_completion.id if head_completion else None,
            widget_id=widget.id if widget else None,
            external_platform=getattr(head_completion, 'external_platform', None) if head_completion else None,
            external_user_id=getattr(head_completion, 'external_user_id', None) if head_completion else None,
        )
        
        # Initialize builders
        self._init_builders()
        
        # Static context cache (will be added later)
        self._static_cache: Dict[str, Any] = {}
        self._warm_cache: Dict[str, Any] = {}
    
    def _init_builders(self):
        """Initialize all context builders."""
        
        # Existing builders (enhanced)
        # Resolve the current request mode (chat/deep/training) and delivery
        # channel so per-instruction applicable_modes / applicable_channels
        # scoping can be honored. A null external_platform is the in-app web
        # chat, which we represent as the 'app' channel.
        _mode = self.mode
        _external_platform = getattr(self.head_completion, 'external_platform', None) if self.head_completion else None
        # MCP tools have no head completion and name their channel instead.
        _channel = self._surface or _external_platform or 'app'
        self.instruction_channel = _channel
        # The connection the conversation arrived on. A web turn in a WhatsApp
        # conversation is an 'app' turn, not one on that number.
        self.instruction_platform_id = (
            getattr(self.report, 'external_platform_id', None) if _channel != 'app' else None
        )
        self.instruction_builder = InstructionContextBuilder(
            self.db,
            self.organization,
            # Without the caller, the builder's per-user table-accessibility
            # filter is dead code in the agent path: instructions that only
            # reference tables the caller cannot see would still be injected.
            current_user=self.user,
            folder_id=report_folder_ids(self.report),
            organization_settings=self.organization_settings,
            data_source_ids=[str(ds.id) for ds in self.data_sources] if self.data_sources else None,
            mode=_mode,
            channel=_channel,
            application_id=self.application_id,
            platform_id=self.instruction_platform_id,
        )
        self.code_builder = CodeContextBuilder(self.db, self.organization)
        self.resource_builder = ResourceContextBuilder(self.db, self.data_sources, self.organization, self.prompt_content)
        self.files_builder = FilesContextBuilder(self.db, self.organization, self.report, user=self.user, head_completion=self.head_completion, data_sources=self.data_sources)
        
        # New builders (port from agent.py)
        self.schema_builder = SchemaContextBuilder(self.db, self.data_sources, self.organization, self.report, user=self.user, organization_settings=self.organization_settings, mode=self.mode)
        self.message_builder = MessageContextBuilder(self.db, self.organization, self.report, self.user)
        self.widget_builder = WidgetContextBuilder(self.db, self.organization, self.report)
        self.query_builder = QueryContextBuilder(self.db, self.organization, self.report)
        self.mention_builder = MentionContextBuilder(self.db, self.organization, self.report, self.head_completion, user=self.user, data_sources=self.data_sources)
        self.entity_builder = EntityContextBuilder(self.db, self.organization, self.report, user=self.user)
        
        # Observation context builder (tracks tool execution results)
        self.observation_builder = ObservationContextBuilder()

    def _schema_identity_key(self) -> str:
        """Identity component of the schema cache key.

        `SchemaContextBuilder` serves the caller's per-user overlay whenever a
        data source is backed by a `user_required` connection, so the built
        section is user-specific there and MUST NOT be shared between users.
        For purely `system_only` sources every caller gets the same canonical
        catalog, so they can all share one cache entry (which is where the cache
        pays for itself).

        Fails safe: if the connections aren't loaded / can't be inspected, key on
        the user (correct, just a lower hit rate).
        """
        identity_scoped = True
        try:
            identity_scoped = any(
                (getattr(conn, "auth_policy", None) or "system_only") == "user_required"
                for ds in (self.data_sources or [])
                for conn in (getattr(ds, "connections", None) or [])
            )
        except Exception:
            identity_scoped = True
        if not identity_scoped:
            return "system"
        return f"user:{getattr(self.user, 'id', None) or 'anonymous'}"

    async def build_context(
        self,
        spec: Optional[ContextBuildSpec] = None,
        research_context: Optional[Dict[str, Any]] = None,
        loop_index: int = 0
    ) -> ContextSnapshot:
        """
        Build comprehensive context snapshot for agent execution.
        
        Args:
            spec: What context sections to include
            research_context: Accumulated research findings
            loop_index: Current execution loop index
            
        Returns:
            Complete context snapshot with metadata
        """
        start_time = time.time()
        
        # Use default spec if not provided
        if spec is None:
            spec = ContextBuildSpec()
        
        # Update metadata
        self.metadata.loop_index = loop_index
        self.metadata.research_step_count = len(research_context or {})
        
        # Build context sections
        context = ContextSnapshot(metadata=self.metadata)
        section_sizes: Dict[str, int] = {}
        
        # Core sections
        if spec.include_schemas:
            # Build object using config params
            schema_cfg = spec.schema_config or SchemaContextConfig()
            schemas_section = await self.schema_builder.build(
                with_stats=schema_cfg.with_stats,
                top_k=schema_cfg.top_k,
                active_only=schema_cfg.active_only,
            )
            context.schemas_excerpt = schemas_section.render()
            # Prefer object-based count of tables if available; fallback to rendered lines
            try:
                data_sources = getattr(schemas_section, 'data_sources', []) or []
                table_count = 0
                for ds in data_sources:
                    tables = getattr(ds, 'tables', None)
                    if tables is None and isinstance(ds, dict):
                        tables = (ds.get('tables') or [])
                    if tables is None:
                        tables = []
                    try:
                        table_count += len(list(tables))
                    except Exception:
                        pass
                # Only set if we found a meaningful count; else fallback
                self.metadata.schemas_count = table_count if table_count > 0 else len(context.schemas_excerpt.split('\n'))
            except Exception:
                self.metadata.schemas_count = len(context.schemas_excerpt.split('\n'))
            section_sizes['schemas'] = _section_token_length(context.schemas_excerpt or '')
        
        if spec.include_messages:
            # Use new config or fallback to legacy parameters
            message_config = spec.message_config
            if not message_config:
                # Create config from legacy parameters
                message_config = MessageContextConfig(
                    max_messages=spec.max_messages or DEFAULT_CONTEXT_LIMITS["messages_max"],
                    role_filter=spec.message_role_filter
                )
            
            context.messages_context = await self.message_builder.build_context(
                max_messages=message_config.max_messages,
                role_filter=message_config.role_filter
            )
            self.metadata.messages_count = len(context.messages_context.split('\n'))
            section_sizes['messages'] = _section_token_length(context.messages_context or '')
        
        if spec.include_widgets:
            # Use new config or fallback to legacy parameters
            widget_config = spec.widget_config
            if not widget_config:
                widget_config = WidgetContextConfig(
                    max_widgets=spec.max_widgets or 5,
                    status_filter=spec.widget_status_filter
                )
            
            context.widgets_context = await self.widget_builder.build_context(
                max_widgets=widget_config.max_widgets,
                status_filter=widget_config.status_filter,
                include_data_preview=widget_config.include_data_preview
            )
            self.metadata.widgets_count = len(context.widgets_context.split('\n'))
            section_sizes['widgets'] = _section_token_length(context.widgets_context or '')
        
        if spec.include_instructions:
            # Build object, then render for legacy ContextSnapshot
            instruction_config = spec.instruction_config or InstructionContextConfig()
            # Use instruction_config.build_id if specified, otherwise fall back to hub's build_id
            effective_build_id = instruction_config.build_id or self.build_id
            inst_section = await self.instruction_builder.build(
                category=instruction_config.category,
                build_id=effective_build_id,
            )
            context.instructions_context = inst_section.render()
            section_sizes['instructions'] = _section_token_length(context.instructions_context or '')
        
        # Optional sections
        if spec.include_code:
            # CodeContextBuilder has complex interface, skip for now
            # TODO: Implement when code context is needed
            context.code_context = ""
            section_sizes['code'] = _section_token_length(context.code_context or '')
        
        if spec.include_resource:
            context.resource_context = await self.resource_builder.build()
            section_sizes['resources'] = _section_token_length(context.resource_context or '')

        # Files section (object cached, string rendered into legacy snapshot)
        if getattr(spec, 'include_files', True):
            files_section = await self.files_builder.build()
            # Not attached to ContextSnapshot, but its size is real prompt cost —
            # record it so the Context Browser shows a `files` line item.
            try:
                section_sizes['files'] = _section_token_length(files_section.render() if files_section else '')
                self.metadata.__dict__["files_count"] = len(getattr(files_section, 'files', []) or [])
            except Exception:
                pass

        # Entities section (delegated to builder; no inline heuristics)
        try:
            if getattr(spec, 'include_entities', False):
                # Get allow_llm_see_data setting
                allow_llm_see_data = True
                try:
                    org_settings = await self.organization.get_settings(self.db)
                    cfg = org_settings.get_config("allow_llm_see_data") if org_settings else None
                    allow_llm_see_data = bool(cfg.value) if cfg is not None else True
                except Exception:
                    pass
                
                ent_cfg = getattr(spec, 'entities_config', None)
                ent_section = await self.entity_builder.build_for_turn(
                    types=(getattr(ent_cfg, 'types', None) if ent_cfg else None),
                    top_k=(getattr(ent_cfg, 'top_k', 10) if ent_cfg else 10),
                    require_source_assoc=(getattr(ent_cfg, 'require_data_source_association', True) if ent_cfg else True),
                    keywords=(getattr(ent_cfg, 'keywords', None) if ent_cfg else None),
                    user_text=(self.prompt_content.get("content") if isinstance(self.prompt_content, dict) else str(self.prompt_content or "")),
                    allow_llm_see_data=allow_llm_see_data,
                    data_source_ids=self._run_agent_ids(),
                )
                if ent_section:
                    context.entities_context = ent_section.render()
                    self._warm_cache["entities"] = ent_section
                    try:
                        self.metadata.entities_count = len(getattr(ent_section, 'items', []) or [])
                    except Exception:
                        pass
                    section_sizes['entities'] = _section_token_length(context.entities_context or '')
        except Exception:
            pass
        
        # Research context
        if spec.include_research_context and research_context:
            context.research_context = research_context
        
        # Build history summary (simplified for now)
        context.history_summary = await self._build_history_summary(context)
        
        # Update metadata  
        self.metadata.build_duration_ms = (time.time() - start_time) * 1000
        
        # Count warm section items from object-based cache (more accurate than text line counting)
        messages_section = self._warm_cache.get("messages", None)
        if messages_section and hasattr(messages_section, 'items'):
            self.metadata.messages_count = len(messages_section.items)
            # Add messages section size for total_tokens calculation
            messages_text = messages_section.render() if messages_section else ""
            section_sizes['messages'] = _section_token_length(messages_text)
        
        widgets_section = self._warm_cache.get("widgets", None)
        if widgets_section and hasattr(widgets_section, 'items'):
            self.metadata.widgets_count = len(widgets_section.items)
            # Add widgets section size for total_tokens calculation
            widgets_text = widgets_section.render() if widgets_section else ""
            section_sizes['widgets'] = _section_token_length(widgets_text)
        
        queries_section = self._warm_cache.get("queries", None)
        if queries_section and hasattr(queries_section, 'items'):
            self.metadata.queries_count = len(queries_section.items)
            # Add queries section size for total_tokens calculation
            queries_text = queries_section.render() if queries_section else ""
            section_sizes['queries'] = _section_token_length(queries_text)
        
        # Mentions section counts (mirror pattern used above)
        mentions_section = self._warm_cache.get("mentions", None)
        if mentions_section is not None:
            try:
                files_len = len(getattr(mentions_section, 'files', []) or [])
                ds_len = len(getattr(mentions_section, 'data_sources', []) or [])
                tables_len = len(getattr(mentions_section, 'tables', []) or [])
                entities_len = len(getattr(mentions_section, 'entities', []) or [])
                # Expose a total mentions count in metadata for diagnostics
                self.metadata.__dict__["mentions_count"] = files_len + ds_len + tables_len + entities_len
            except Exception:
                pass
            # Add mentions section size for total_tokens calculation
            try:
                mentions_text = mentions_section.render()
                section_sizes['mentions'] = _section_token_length(mentions_text or '')
            except Exception:
                pass
        
        # Expose section sizes for UI diagnostics and calculate total_tokens as sum
        try:
            self.metadata.section_sizes = section_sizes
            # Calculate total_tokens as sum of all section sizes
            self.metadata.total_tokens = sum(section_sizes.values())
        except Exception:
            pass
        context.metadata = self.metadata
        
        return context

    async def build(self, spec: Optional[ContextBuildSpec] = None, research_context: Optional[Dict[str, Any]] = None, loop_index: int = 0) -> ContextObjectsSnapshot:
        """Build and return object-based snapshot."""
        if spec is None:
            spec = ContextBuildSpec()
        self.metadata.loop_index = loop_index
        self.metadata.research_step_count = len(research_context or {})

        # Build sections as objects
        schemas_obj = None
        files_obj = None
        if spec.include_schemas:
            schema_cfg = spec.schema_config or SchemaContextConfig()
            schemas_obj = await self.schema_builder.build(
                with_stats=schema_cfg.with_stats,
                top_k=schema_cfg.top_k,
                active_only=schema_cfg.active_only,
            )

        # Files
        files_obj = await self.files_builder.build()

        snapshot = ContextObjectsSnapshot(
            schemas=schemas_obj,
            files=files_obj,
            metadata=self.metadata,
        )
        # Cache
        self._static_cache["schemas"] = schemas_obj or self._static_cache.get("schemas")
        self._apply_mcp_catalog()
        self._static_cache["files"] = files_obj or self._static_cache.get("files")
        return snapshot

    # --------------------------------------------------------------
    # Simple lifecycle helpers to prime static and refresh warm
    # --------------------------------------------------------------
    async def _instruction_query(self, query: str | None, max_messages: int = 3) -> str | None:
        """Combine the current prompt with the last few user prompts of this
        report, so intelligent-instruction matching sees the conversation topic
        rather than just the newest message."""
        if not self.report:
            return query
        try:
            from sqlalchemy import select
            from app.models.completion import Completion
            from app.services.context_compaction_service import ContextCompactionService
            stmt = (
                select(Completion.prompt)
                .where(
                    Completion.report_id == self.report.id,
                    Completion.role == "user",
                    Completion.deleted_at.is_(None),
                )
                .order_by(Completion.created_at.desc())
                .limit(max_messages)
            )
            # After /clear the old topic must not steer instruction matching.
            cleared_at = await ContextCompactionService.clear_boundary_created_at(
                self.db, str(self.report.id)
            )
            if cleared_at is not None:
                stmt = stmt.where(Completion.created_at > cleared_at)
            result = await self.db.execute(stmt)
            parts: list[str] = []
            for (prompt,) in result.all():
                content = prompt.get("content") if isinstance(prompt, dict) else None
                if content and isinstance(content, str):
                    parts.append(content)
            # Oldest first; the current prompt is usually the newest row already,
            # but include `query` explicitly in case it isn't persisted yet.
            parts.reverse()
            if query and (not parts or parts[-1] != query):
                parts.append(query)
            combined = " \n".join(p for p in parts if p).strip()
            return combined or query
        except Exception as e:
            _hub_logger.warning(f"[context_hub] _instruction_query failed: {e}")
            return query

    def _run_agent_ids(self) -> Optional[List[str]]:
        """Ids of the agents this run executes against. Entities are
        discovered against THIS set, not the report's attachments: an Auto
        (unattached) report has no attachments yet resolves to the user's
        accessible agents at run time, and its saved queries live on those."""
        try:
            ids = [str(ds.id) for ds in (self.data_sources or []) if getattr(ds, "id", None)]
        except Exception:
            ids = []
        return ids or None

    def set_mcp_catalog(self, available, *, gateway: bool = False) -> bool:
        """Make <mcp_tools> show exactly the MCP tools the run registered.

        ``available``: {(connection_id, tool_name): {"deferred", "policy"}}
        from the run's tool catalog. Tools not in it are dropped (disabled or
        denied under the strictest setting, or MCP not offered at all), and
        the rest take its deferred flag and policy, so the prompt never
        lists a tool the run cannot call. ``None`` leaves the tools as built.
        ``gateway``: the catalog could not be built and the run calls MCP
        tools through execute_mcp, so the block says so and inlines schemas.
        Re-applied whenever schemas are rebuilt. Returns True when the
        rendered block changes.
        """
        before = self._mcp_render_state()
        self._mcp_available = available
        self._mcp_gateway = bool(gateway)
        self._apply_mcp_catalog()
        return self._mcp_render_state() != before

    def _mcp_sections(self):
        schemas = self._static_cache.get("schemas")
        return [ds for ds in (getattr(schemas, "data_sources", None) or []) if hasattr(ds, "mcp_tools")]

    def _mcp_render_state(self):
        return [
            (getattr(ds, "native_mcp", True),
             [(str(t.connection_id), str(t.name), bool(getattr(t, "deferred", False)), getattr(t, "policy", None))
              for t in (ds.mcp_tools or [])])
            for ds in self._mcp_sections()
        ]

    def _apply_mcp_catalog(self) -> None:
        self.apply_mcp_catalog_to(self._mcp_sections())

    def apply_mcp_catalog_to(self, sections) -> None:
        """Apply the run's MCP catalog to schema sections built outside the
        hub (the planner's mid-run agent loader renders its own), so every
        listing of MCP tools the model sees agrees with its tool list."""
        available = getattr(self, "_mcp_available", None)
        gateway = getattr(self, "_mcp_gateway", False)
        for ds in sections or []:
            if not hasattr(ds, "mcp_tools"):
                continue
            try:
                ds.native_mcp = not gateway
                if available is None:
                    continue
                kept = []
                for t in (ds.mcp_tools or []):
                    entry = available.get((str(t.connection_id), str(t.name)))
                    if entry is None:
                        continue
                    t.deferred = bool(entry.get("deferred"))
                    t.policy = entry.get("policy") or t.policy
                    kept.append(t)
                ds.mcp_tools = kept
            except Exception:
                pass

    async def prime_entities(
        self,
        *,
        user_text: str | None = None,
        data_source_ids: Optional[List[str]] = None,
        top_k: int = DEFAULT_CONTEXT_LIMITS["entities_max"],
    ) -> None:
        """Build the saved-queries (entities) section on its own.

        ``refresh_warm`` builds entities as part of the agent's per-turn
        refresh. One-shot consumers that never run that loop — the MCP tools,
        which prime static context and generate code once — need the section
        too: without it the coder writes a definition for a term the org has
        already saved. Stores into the same warm slot, so ``get_view()`` and
        ``build_codegen_context`` pick it up unchanged.
        """
        allow_llm_see_data = True
        try:
            org_settings = await self.organization.get_settings(self.db)
            cfg = org_settings.get_config("allow_llm_see_data") if org_settings else None
            allow_llm_see_data = bool(cfg.value) if cfg is not None else True
        except Exception:
            allow_llm_see_data = True

        async with self._db_lock:
            try:
                section = await self.entity_builder.build_for_turn(
                    top_k=top_k,
                    require_source_assoc=True,
                    user_text=user_text or "",
                    allow_llm_see_data=allow_llm_see_data,
                    data_source_ids=data_source_ids or self._run_agent_ids(),
                )
            except Exception:
                _hub_logger.exception("[context_hub:prime_entities] build failed")
                return
        if section is None:
            return
        self._warm_cache["entities"] = section
        try:
            self.metadata.entities_count = len(getattr(section, "items", []) or [])
        except Exception:
            pass

    def _settings_variant_key(self) -> Optional[str]:
        """What a harness changes about this run's settings, for the process
        caches: None without one, else its overrides (so an edit to the harness
        applies on the next turn instead of when the entry expires)."""
        overrides = getattr(self.organization_settings, "overrides", None)
        if not overrides:
            return None
        try:
            return json.dumps(overrides, sort_keys=True, default=str)
        except Exception:
            return str(getattr(self.organization_settings, "harness_id", "") or "")

    async def prime_static(self, query: str | None = None) -> None:
        """Build and cache static sections once (schemas, instructions, code, resources).

        Holds ``self._db_lock`` for its whole body — see ``_run_builders``.
        ``agent_v2`` gathers this with ``refresh_warm()`` on the same hub and the
        same session at startup, so every touch of ``self.db`` here, including
        ``_instruction_query()``, has to be inside the guard.

        Parameters
        ----------
        query : str | None, optional
            The user's query/prompt. If provided, enables intelligent instruction
            search to find relevant instructions beyond just 'always' load mode.
        """
        async with self._db_lock:
            await self._prime_static_locked(query)

    async def _prime_static_locked(self, query: str | None = None) -> None:
        """Body of ``prime_static``; runs with ``self._db_lock`` held."""
        _t0 = time.monotonic()

        async def _timed(name, coro):
            t = time.monotonic()
            result = await coro
            _hub_logger.info(f"[context_hub:prime_static] {name} done +{(time.monotonic()-t)*1000:.0f}ms")
            return result

        # Schema cache: by (org, ds-ids, build_id, identity). Schemas dominate
        # the prime_static cost (~1.6s of ~1.9s) and are stable across user
        # prompts; the `query` only affects instructions, not schemas.
        #
        # The identity component is REQUIRED for correctness: SchemaContextBuilder
        # is identity-scoped for `user_required` sources (it serves the caller's
        # per-user overlay), so the built section differs per user. Without it,
        # whichever user warmed the cache had their table list served to every
        # other user of the same org+agents for the whole TTL.
        org_id = str(self.organization.id) if self.organization else ""
        ds_ids: Tuple[str, ...] = tuple(sorted(str(d.id) for d in (self.data_sources or [])))
        cache_key = (
            org_id,
            ds_ids,
            str(self.build_id) if self.build_id else None,
            self._schema_identity_key(),
            # A request that disabled execute_mcp builds its sections without
            # MCP tools; it must neither be served nor seed the shared entry.
            self.schema_builder.hide_mcp_tools,
            # A harness can change how much schema is rendered, so a run with
            # one must not share an entry with a run without it.
            self._settings_variant_key(),
        )
        now = time.monotonic()
        held = getattr(self.organization, "withhold_unverified_company_content", False) is True
        cached = None if held else _SCHEMA_CACHE.get(cache_key)

        async def _build_or_get_schemas():
            if cached is not None and (now - cached[0]) < _SCHEMA_CACHE_TTL_S:
                _hub_logger.info(
                    f"[context_hub:prime_static] schemas cache hit (age={now - cached[0]:.1f}s)"
                )
                return cached[1]
            t = time.monotonic()
            built = await self.schema_builder.build()
            _hub_logger.info(
                f"[context_hub:prime_static] schemas done (cache miss) +{(time.monotonic()-t)*1000:.0f}ms"
            )
            if not held:
                _cache_put(_SCHEMA_CACHE, cache_key, built, _SCHEMA_CACHE_TTL_S, _SCHEMA_CACHE_MAX)
            return built

        # Enrich the instruction-search query with recent user prompts from this
        # report so follow-ups ("now break it down by month") keep matching the
        # instructions the opening message matched.
        instr_query = await self._instruction_query(query)
        # Kept so mid-run instruction rebuilds match the same query.
        self.last_instruction_query = instr_query

        # Same identity component as the schema cache: instructions are filtered
        # by per-user table accessibility, so they must not cross users either.
        # The builder's data_source_ids scope is part of the key: it is narrowed
        # to the roster focus per turn (globals only until an agent is picked),
        # so two turns with different focus must not share a cache entry.
        instr_scope = getattr(self.instruction_builder, "data_source_ids", None)
        instr_key = (
            org_id,
            ds_ids,
            str(self.build_id) if self.build_id else None,
            str(instr_query or ""),
            self._schema_identity_key(),
            tuple(sorted(instr_scope)) if instr_scope is not None else None,
            # Flipping the on-demand setting must apply on the next turn, not
            # after the cache entry expires.
            smart_instructions_on_demand(self.organization_settings),
            # Instructions are scoped by mode, channel, connection and app, so
            # an in-app turn and a Slack or embedded-app turn with the same
            # prompt must not share an entry.
            getattr(self.instruction_builder, "mode", None),
            getattr(self.instruction_builder, "channel", None),
            getattr(self.instruction_builder, "application_id", None),
            getattr(self.instruction_builder, "platform_id", None),
            self._settings_variant_key(),
        )
        exact_folder = getattr(self.instruction_builder, "folder_id", None)
        instr_cached = None if exact_folder else _INSTRUCTIONS_CACHE.get(instr_key)

        async def _build_or_get_instructions():
            if instr_cached is not None and (now - instr_cached[0]) < _INSTRUCTIONS_CACHE_TTL_S:
                _hub_logger.info(
                    f"[context_hub:prime_static] instructions cache hit (age={now - instr_cached[0]:.1f}s)"
                )
                return instr_cached[1]
            t = time.monotonic()
            built = await self.instruction_builder.build(instr_query, build_id=self.build_id)
            _hub_logger.info(
                f"[context_hub:prime_static] instructions done (cache miss) +{(time.monotonic()-t)*1000:.0f}ms"
            )
            if not exact_folder:
                _cache_put(_INSTRUCTIONS_CACHE, instr_key, built, _INSTRUCTIONS_CACHE_TTL_S, _INSTRUCTIONS_CACHE_MAX)
            return built

        # Static builders share self.db too, so they run serially for the same
        # reason as the warm ones — see _run_builders. The stakes are higher
        # here: a lost section is the schema or the instructions, and the agent
        # would go on to plan against a connection it thinks has no tables.
        schemas, instructions, resources, files = await self._run_builders("prime_static", [
            ("schemas", _build_or_get_schemas),
            ("instructions", _build_or_get_instructions),
            ("resources", lambda: _timed("resources", self.resource_builder.build())),
            ("files", lambda: _timed("files", self.files_builder.build())),
        ])
        _hub_logger.info(f"[context_hub:prime_static] all_done +{(time.monotonic()-_t0)*1000:.0f}ms")

        # Store results (handle exceptions gracefully)
        self._static_cache["schemas"] = schemas if not isinstance(schemas, Exception) else None
        self._apply_mcp_catalog()
        # A per-hub copy: the built section may be shared through
        # _INSTRUCTIONS_CACHE, and read_items belong to this run's report only.
        self._static_cache["instructions"] = (
            instructions.model_copy(update={"read_items": [], "cleared_ids": []})
            if instructions is not None and not isinstance(instructions, Exception)
            else None
        )
        section = self._static_cache["instructions"]
        self.smart_on_demand = bool(getattr(section, "on_demand", False))
        if self.smart_on_demand:
            await self._load_prior_instruction_reads()
            self._attach_read_instructions()
        self._static_cache["code"] = None
        self._static_cache["resources"] = resources if not isinstance(resources, Exception) else None
        self._static_cache["files"] = files if not isinstance(files, Exception) else None

    # Max earlier reads (this report) handed to tool-less consumers.
    PRIOR_READS_LIMIT = 10

    def record_instruction_read(self, item) -> None:
        """Remember a smart instruction the agent read via read_instruction, so
        tool-less consumers (coder, chart step) get its full text."""
        if item is not None and str(getattr(item, "id", "") or "") in self.cleared_instruction_ids:
            # The agent wants it after all.
            self.cleared_instruction_ids.discard(str(item.id))
            self.kept_instruction_ids.add(str(item.id))
            self._attach_read_instructions()
        if not self.smart_on_demand or item is None or not getattr(item, "id", None):
            return
        self.read_instruction_items[str(item.id)] = item
        self._attach_read_instructions()

    def add_instructions_for_coder(self, items) -> None:
        """Hand instructions to the tool-less consumers (coder, chart step) in
        full, whatever the smart-instructions setting. The MCP data tools use it
        for the ids the external client read and passed in; the in-app planner
        goes through record_instruction_read instead."""
        for item in items or []:
            if getattr(item, "id", None):
                self.read_instruction_items[str(item.id)] = item
        self._attach_read_instructions()

    def _attach_read_instructions(self) -> None:
        section = self._static_cache.get("instructions")
        if section is not None:
            section.read_items = list(self.read_instruction_items.values())
            section.cleared_ids = sorted(self.cleared_instruction_ids)

    def set_instructions_cleared(self, ids, cleared: bool = True) -> None:
        """Stop (or resume) handing these instructions to the tool-less
        consumers. The items stay known, so resuming needs no reload."""
        ids = {str(i) for i in ids or []}
        if cleared:
            self.cleared_instruction_ids |= ids - self.kept_instruction_ids
        else:
            self.cleared_instruction_ids -= ids
        self._attach_read_instructions()

    async def _load_prior_instruction_reads(self) -> None:
        """Seed read_instruction_items with smart instructions read earlier in
        this report, so a follow-up turn's coder still gets them even when the
        planner doesn't re-read. Caller holds ``self._db_lock``. Best-effort."""
        if self._prior_reads_loaded or not self.report:
            return
        self._prior_reads_loaded = True
        try:
            from sqlalchemy import select, func
            from app.models.instruction_usage_event import InstructionUsageEvent
            from app.models.instruction import Instruction

            res = await self.db.execute(
                select(InstructionUsageEvent.instruction_id, func.max(InstructionUsageEvent.used_at).label("last"))
                .join(Instruction, Instruction.id == InstructionUsageEvent.instruction_id)
                .where(
                    InstructionUsageEvent.org_id == str(self.organization.id),
                    InstructionUsageEvent.report_id == str(self.report.id),
                    InstructionUsageEvent.load_reason == "on_demand",
                    # Skills are procedures for the planner, not rules for the coder.
                    (Instruction.kind.is_(None)) | (Instruction.kind != "skill"),
                )
                .group_by(InstructionUsageEvent.instruction_id)
                .order_by(func.max(InstructionUsageEvent.used_at).desc())
                .limit(self.PRIOR_READS_LIMIT)
            )
            ids = [str(r[0]) for r in res.all()]
            if not ids:
                return
            # Scope, status and per-user table access are applied by the builder.
            items = await self.instruction_builder.load_instructions_by_ids(ids, load_mode_filter="intelligent")
            for it in items:
                self.read_instruction_items.setdefault(str(it.id), it)
        except Exception:
            _hub_logger.warning("[context_hub] loading prior instruction reads failed", exc_info=True)

    async def _run_builders(self, phase: str, builders):
        """Run context builders that share ``self.db``, one at a time.

        **The caller must already hold ``self._db_lock``.** The lock lives at the
        public entry points (``prime_static`` / ``refresh_warm``) rather than
        here, because those methods touch the session outside the builder list
        too — ``_instruction_query()``, the org-settings read, the scheduled-tasks
        read — and ``agent_v2`` gathers both methods concurrently on one hub at
        startup. Guarding only this loop left those reads racing, which is the
        same failure one layer up.

        These used to go through ``asyncio.gather(..., return_exceptions=True)``,
        which was wrong twice over.

        It was never parallel. Every builder is constructed with the *same*
        AsyncSession, which owns exactly one DBAPI connection, so their queries
        could not have overlapped on the wire even in principle. What overlapped
        was the bookkeeping around them — and an AsyncSession rejects that:
        whichever builder called ``execute()`` while another was still
        provisioning the connection got ``This session is provisioning a new
        connection; concurrent operations are not permitted``. The window is
        widest when the session holds no connection yet, which is precisely the
        state ``agent_v2._release_db_between_steps()`` leaves it in before each
        loop iteration's refresh — so this fired on ordinary turns, not just
        under load. Measured against Postgres: every one of 20 refreshes
        following a commit lost at least one section, and a 10-agent concurrent
        run logged 26 swallowed occurrences across 98 refreshes.

        And the damage was silent. Each builder catches its own failure and
        returns an empty section, so the planner was handed
        ``<queries>``-with-no-items — the agent's record of what it had already
        queried — as though the report genuinely had none. A user refining a
        previous answer ("now break that down by month") got an agent that had
        forgotten the thing it was refining.

        Serializing costs nothing because there was no parallelism to lose:
        benchmarked over three interleaved repetitions of 40 refreshes on a warm
        session, p50 was 14.34 ms gathered versus 14.19 ms serialized. (On a
        session that has just committed, the gathered version *is* a few ms
        faster — because a builder that loses the race returns an empty section
        without running its query at all.)

        Anything that still fails is logged at WARNING with the section named
        instead of vanishing into a ``return_exceptions`` tuple. Returns results
        positionally, exceptions included, so callers keep their existing shape.

        ``builders`` is a list of ``(name, factory)`` where ``factory`` is a
        zero-argument callable returning the coroutine. Building each coroutine
        only when its turn comes means a cancellation part-way through leaves no
        never-awaited coroutine objects behind to surface as ``RuntimeWarning``
        during loop teardown.
        """
        if not self._db_lock.locked():
            raise RuntimeError(
                "_run_builders requires self._db_lock to be held by the caller "
                "(see its docstring — the lock must span the whole of "
                "prime_static/refresh_warm, not just the builder list)"
            )
        results = []
        for name, factory in builders:
            try:
                results.append(await factory())
            except Exception as exc:
                _hub_logger.warning(
                    "[context_hub:%s] %s builder failed — that section will be "
                    "missing from the planner's context: %r",
                    phase, name, exc, exc_info=True,
                )
                results.append(exc)
        return results

    async def refresh_warm(self) -> None:
        """Rebuild warm sections each loop (messages, queries, observations, entities).

        Builders run one at a time — see `_run_builders` for why gathering them
        was never actually parallel. The lock spans the whole body, not just the
        builder list: the org-settings read below and the scheduled-tasks read at
        the end touch the same session, and ``agent_v2`` gathers this with
        ``prime_static()`` at startup.
        """
        async with self._db_lock:
            await self._refresh_warm_locked()

    async def _refresh_warm_locked(self) -> None:
        """Body of ``refresh_warm``; runs with ``self._db_lock`` held."""
        _t0 = time.monotonic()

        async def _timed(name, coro):
            t = time.monotonic()
            result = await coro
            _hub_logger.info(f"[context_hub:refresh_warm] {name} done +{(time.monotonic()-t)*1000:.0f}ms")
            return result

        # Get org settings first (needed for queries and entities)
        allow_llm_see_data = True
        try:
            org_settings = await self.organization.get_settings(self.db)
            cfg = org_settings.get_config("allow_llm_see_data") if org_settings else None
            allow_llm_see_data = bool(cfg.value) if cfg is not None else True
        except Exception:
            allow_llm_see_data = True

        # Extract user text for entity keyword matching
        user_text = ""
        try:
            if isinstance(self.prompt_content, dict):
                user_text = self.prompt_content.get("content", "")
            else:
                user_text = str(self.prompt_content or "")
        except Exception:
            user_text = ""

        # Warm builders all share self.db, so they run serially — see
        # _run_builders.
        messages, queries, mentions, entities = await self._run_builders("refresh_warm", [
            ("messages", lambda: _timed("messages", self.message_builder.build(max_messages=DEFAULT_CONTEXT_LIMITS["messages_max"]))),
            ("queries", lambda: _timed("queries", self.query_builder.build(max_queries=5, include_data_preview=allow_llm_see_data))),
            ("mentions", lambda: _timed("mentions", self.mention_builder.build())),
            ("entities", lambda: _timed("entities", self.entity_builder.build_for_turn(
                top_k=DEFAULT_CONTEXT_LIMITS["entities_max"],
                require_source_assoc=True,
                user_text=user_text,
                allow_llm_see_data=allow_llm_see_data,
                data_source_ids=self._run_agent_ids(),
            ))),
        ])
        _hub_logger.info(f"[context_hub:refresh_warm] all_done +{(time.monotonic()-_t0)*1000:.0f}ms")
        
        # Build observations synchronously (it's fast, no DB calls)
        observations = self.observation_builder.build()
        _safe_setattr_list(observations, "items", DEFAULT_CONTEXT_LIMITS["observations_max"])

        # Scheduled tasks for this report (warm: changes when created/cancelled mid-session)
        try:
            scheduled_tasks = await self._build_scheduled_tasks_section()
        except Exception as e:
            _hub_logger.warning(f"[context_hub:refresh_warm] scheduled_tasks failed: {e}")
            scheduled_tasks = None

        try:
            watches = await self._build_watches_section()
        except Exception as e:
            _hub_logger.warning(f"[context_hub:refresh_warm] watches failed: {e}")
            watches = None

        try:
            broadcasts = await self._build_broadcasts_section()
        except Exception as e:
            _hub_logger.warning(f"[context_hub:refresh_warm] broadcasts failed: {e}")
            broadcasts = None

        # App activity: computed once per turn (the first loop marks the
        # events as seen by this completion; later loops keep the same text).
        if "app_activity" not in self._warm_cache:
            try:
                self._warm_cache["app_activity"] = await self._build_app_activity_section()
            except Exception as e:
                _hub_logger.warning(f"[context_hub:refresh_warm] app_activity failed: {e}")
                self._warm_cache["app_activity"] = None

        self._warm_cache.update({
            "messages": messages if not isinstance(messages, Exception) else None,
            "widgets": None,  # Deprecated
            "queries": queries if not isinstance(queries, Exception) else None,
            "observations": observations,
            "mentions": mentions if not isinstance(mentions, Exception) else None,
            "entities": entities if not isinstance(entities, Exception) else None,
            "scheduled_tasks": scheduled_tasks,
            "watches": watches,
            "broadcasts": broadcasts,
        })

    async def _build_app_activity_section(self):
        """Failures in this conversation's apps the agent has not seen yet."""
        from app.ai.context.sections.app_activity_section import AppActivitySection
        from app.services import artifact_activity

        if not self.report or not self.head_completion:
            return None
        text = await artifact_activity.context_section(
            self.db, report_id=str(self.report.id), completion_id=str(self.head_completion.id))
        return AppActivitySection(text=text) if text else None

    async def _build_broadcasts_section(self):
        """<broadcasts>: the message a recipient is asking about, and the
        broadcasts this report owns (app/ai/context/sections/broadcast_section.py)."""
        if not self.report:
            return None
        from sqlalchemy import select
        from app.ai.context.sections.broadcast_section import BroadcastItem, BroadcastSection, ReceivedBroadcast
        from app.models.broadcast import Broadcast, BroadcastDelivery, BroadcastDeliveryReport, BroadcastRun
        from app.models.user import User
        received = None
        did = await self.db.scalar(select(BroadcastDeliveryReport.delivery_id).where(
            BroadcastDeliveryReport.report_id == str(self.report.id),
            BroadcastDeliveryReport.deleted_at.is_(None)).limit(1))
        if did:
            d = await self.db.get(BroadcastDelivery, did)
            b = await self.db.get(Broadcast, d.broadcast_id) if d else None
            if d is not None and b is not None and str(d.user_id or "") == str(self.report.user_id or ""):
                sender = await self.db.get(User, b.user_id)
                received = ReceivedBroadcast(
                    title=b.title, sender=getattr(sender, "name", None) or getattr(sender, "email", None),
                    sent_at=d.sent_at.isoformat(timespec="minutes") if d.sent_at else None,
                    subject=d.subject, body=d.body, facts=d.facts or {}, detail_rows=d.detail_rows or {})
        rows = (await self.db.execute(select(Broadcast).where(
            Broadcast.report_id == str(self.report.id), Broadcast.deleted_at.is_(None))
            .order_by(Broadcast.created_at.desc()).limit(10))).scalars().all()
        items = []
        for b in rows:
            run = (await self.db.execute(select(BroadcastRun).where(BroadcastRun.broadcast_id == b.id)
                                         .order_by(BroadcastRun.created_at.desc()).limit(1))).scalars().first()
            last = f"{run.status}: {run.sent}/{run.to_send} sent, {run.failed} failed" if run else None
            schedule = None
            if b.scheduled_prompt_id:
                from app.models.scheduled_prompt import ScheduledPrompt
                sp = await self.db.get(ScheduledPrompt, b.scheduled_prompt_id)
                if sp is not None and sp.deleted_at is None and sp.cron_schedule:
                    how = "agent redoes the analysis" if sp.target_type == "prompt" else "reruns saved queries"
                    schedule = f"{sp.cron_schedule} ({how}; org timezone)" + ("" if sp.is_active else " [paused]")
            items.append(BroadcastItem(id=b.id, title=b.title, status=b.status,
                                       recipients_step_id=b.recipients_step_id, last_run=last, schedule=schedule))
        if received is None and not items:
            return None
        return BroadcastSection(received=received, items=items)

    async def _build_watches_section(self):
        """<watches>: the person's watches, this conversation's first. One that
        was only proposed shows in its own conversation. Nothing when none."""
        from sqlalchemy import and_, or_, select

        from app.ai.context.sections.watches_section import WatchesSection, WatchItem
        from app.models.user import User
        from app.models.watch import SharedWatch, Watch
        from app.services.watch_text import rule as rule_text
        if not self.report or not self.user:
            return None
        org_id = str(self.report.organization_id)
        here = or_(Watch.source_report_id == str(self.report.id),
                   Watch.id == str(getattr(self.report, "watch_id", None) or ""))
        rows = (await self.db.execute(
            select(Watch, here, User.name, User.email)
            .outerjoin(SharedWatch, and_(SharedWatch.id == Watch.template_id, SharedWatch.organization_id == org_id,
                                         SharedWatch.created_by != str(self.user.id)))
            .outerjoin(User, User.id == SharedWatch.created_by)
            .where(Watch.organization_id == org_id, Watch.user_id == str(self.user.id),
                   Watch.deleted_at.is_(None), or_(here, Watch.is_draft.is_(False)))
            .order_by(here.desc(), Watch.created_at.desc()).limit(20))).all()

        def state(w) -> str:
            if w.is_draft:
                return "proposed, not started by the user yet"
            if not w.is_active:
                return "paused"
            return "running: started by the user, " + (
                "first check still to come" if w.status == "waiting" else f"last check {w.status}")

        if not rows:
            return None
        from app.services.watch_service import org_settings
        limits = await org_settings(self.db, org_id)
        return WatchesSection(shortest_interval_minutes=limits.watch_min_interval_minutes, items=[WatchItem(
            id=str(w.id), title=w.title, rule=rule_text("en", w.rule),
            schedule=f"every {w.interval_minutes} minutes" if w.interval_minutes else f"cron {w.cron_schedule}",
            status=state(w), prompt=((w.prompt or {}).get("content") or "")[:200] or None,
            from_here=bool(is_here), shared_by=name or email,
        ) for w, is_here, name, email in rows])

    async def _build_scheduled_tasks_section(self):
        """Build the <scheduled_tasks> section for the current report.

        Lists active (non-deleted) recurring tasks so the agent can avoid
        duplicates and has task ids available for cancellation.
        """
        from app.ai.context.sections.scheduled_tasks_section import (
            ScheduledTasksSection,
            ScheduledTaskItem,
        )
        if not self.report:
            return ScheduledTasksSection(items=[])

        from sqlalchemy import select, or_
        from app.models.scheduled_prompt import ScheduledPrompt, describe_schedule

        cron_labels = {
            "0 * * * *": "Hourly",
            "0 8 * * *": "Daily at 8am",
            "0 9 * * *": "Daily at 9am",
            "0 0 * * *": "Daily at midnight",
            "0 9 * * 1": "Weekly on Monday at 9am",
            "0 8 * * 1": "Weekly on Monday at 8am",
            "0 0 * * 1": "Weekly on Monday at midnight",
        }

        result = await self.db.execute(
            select(ScheduledPrompt)
            # The report's own schedules, plus — in a report-per-run report —
            # the schedule that spawned it, so the owner can edit/cancel it here.
            .filter(or_(
                ScheduledPrompt.report_id == self.report.id,
                ScheduledPrompt.id == (getattr(self.report, "scheduled_prompt_id", None) or "__none__"),
            ))
            .filter(ScheduledPrompt.is_active == True)  # noqa: E712
            .filter(ScheduledPrompt.deleted_at == None)  # noqa: E711
            .filter(ScheduledPrompt.target_type != "broadcast")
            .order_by(ScheduledPrompt.created_at.asc())
        )
        rows = list(result.scalars().all())

        items: list = []
        for sp in rows:
            content = ""
            try:
                content = (sp.prompt or {}).get("content", "") if isinstance(sp.prompt, dict) else ""
            except Exception:
                content = ""
            snippet = content.strip()
            if len(snippet) > 200:
                snippet = snippet[:200] + "…"
            items.append(ScheduledTaskItem(
                id=str(sp.id),
                title=sp.title,
                cron_schedule=sp.cron_schedule,
                cron_label=(
                    describe_schedule(sp.cron_schedule, sp.run_once_at) if sp.run_once_at
                    else cron_labels.get(sp.cron_schedule)
                ),
                prompt_snippet=snippet or None,
                last_run_at=sp.last_run_at.isoformat() if sp.last_run_at else None,
            ))
        return ScheduledTasksSection(items=items)

    def get_view(self) -> ContextView:
        """Return a read-only grouped view over current static + warm context."""
        static = StaticSections(
            schemas=self._static_cache.get("schemas", None),
            instructions=self._static_cache.get("instructions", None),
            resources=self._static_cache.get("resources", None),
            code=self._static_cache.get("code", None),
            files=self._static_cache.get("files", None),
        )
        warm = WarmSections(
            messages=self._warm_cache.get("messages", None),
            observations=self._warm_cache.get("observations", None),
            widgets=self._warm_cache.get("widgets", None),
            queries=self._warm_cache.get("queries", None),
            mentions=self._warm_cache.get("mentions", None),
            entities=self._warm_cache.get("entities", None),
            scheduled_tasks=self._warm_cache.get("scheduled_tasks", None),
            watches=self._warm_cache.get("watches", None),
            broadcasts=self._warm_cache.get("broadcasts", None),
            app_activity=self._warm_cache.get("app_activity", None),
        )
        meta = self.metadata.model_dump()
        return ContextView(static=static, warm=warm, meta=meta)
    
    async def _build_history_summary(self, context: ContextSnapshot) -> str:
        """Build a summary of conversation history for planner context."""
        # Simplified implementation - can be enhanced later
        summary_parts = []
        
        if context.messages_context:
            summary_parts.append(f"Previous conversation: {len(context.messages_context.split('user:'))} exchanges")
        
        if context.widgets_context:
            summary_parts.append(f"Created widgets: {self.metadata.widgets_count}")
        
        if context.research_context:
            research_tools = list(context.research_context.keys())
            summary_parts.append(f"Research completed: {', '.join(research_tools)}")
        
        return "; ".join(summary_parts) if summary_parts else "No previous context"
    
    async def get_schemas(self) -> str:
        """Quick access to schemas context only."""
        section = await self.schema_builder.build()
        return section.render()
    
    async def get_messages_context(self, max_messages: int = 20) -> str:
        """Quick access to messages context only."""
        section = await self.message_builder.build(max_messages=max_messages)
        return section.render()
    
    async def get_resources_context(self) -> str:
        """Quick access to resources context from metadata resources."""
        section = await self.resource_builder.build()
        return section.render()
    
    def get_history_summary(self, research_context: Optional[Dict[str, Any]] = None) -> str:
        """Quick access to history summary from cached warm sections.
        
        This is a fast synchronous method that uses already-cached data from
        refresh_warm() instead of rebuilding context via build_context().
        """
        summary_parts = []
        
        # Use cached messages section
        messages_section = self._warm_cache.get("messages")
        if messages_section:
            try:
                items = getattr(messages_section, 'items', []) or []
                user_count = sum(1 for m in items if getattr(m, 'role', '') == 'user')
                summary_parts.append(f"Previous conversation: {user_count} exchanges")
            except Exception:
                pass
        
        # Use cached widgets section
        widgets_section = self._warm_cache.get("widgets")
        if widgets_section:
            try:
                items = getattr(widgets_section, 'items', []) or []
                if items:
                    summary_parts.append(f"Created widgets: {len(items)}")
            except Exception:
                pass
        
        # Use cached queries section
        queries_section = self._warm_cache.get("queries")
        if queries_section:
            try:
                items = getattr(queries_section, 'items', []) or []
                if items:
                    summary_parts.append(f"Queries executed: {len(items)}")
            except Exception:
                pass
        
        # Include research context if provided
        if research_context:
            research_tools = list(research_context.keys())
            if research_tools:
                summary_parts.append(f"Research completed: {', '.join(research_tools)}")
        
        return "; ".join(summary_parts) if summary_parts else "No previous context"
    
    async def render(self, format_for_prompt: bool = True, include_metadata: bool = False) -> str:
        """
        Render context for prompt inclusion or debugging.
        
        Args:
            format_for_prompt: If True, format for LLM prompt inclusion (compact).
                             If False, format for debugging/inspection (detailed).
            include_metadata: Whether to include metadata in the output
            
        Returns:
            Formatted string representation of all context
        """
        context = await self.build_context()
        
        if format_for_prompt:
            return self._render_for_prompt(context, include_metadata)
        else:
            return self._render_for_debug(context, include_metadata)
    
    def _render_for_prompt(self, context: ContextSnapshot, include_metadata: bool) -> str:
        """Render context optimized for LLM prompt inclusion (compact format)."""
        parts = []
        
        if include_metadata:
            parts.append(f"<context_meta org={self.metadata.organization_id} report={self.metadata.report_id} loop={self.metadata.loop_index}/>")
        
        if context.schemas_excerpt:
            parts.append(f"<schemas>\n{context.schemas_excerpt}\n</schemas>")
        
        if context.messages_context:
            # Compact message format for prompts
            parts.append(f"<conversation>\n{context.messages_context[:2000]}...\n</conversation>")
        
        if context.widgets_context:
            parts.append(f"<widgets>\n{context.widgets_context}\n</widgets>")
        
        if context.instructions_context:
            parts.append(f"<instructions>\n{context.instructions_context}\n</instructions>")
        
        if context.research_context:
            research_summary = "; ".join([f"{k}: {v}" for k, v in context.research_context.items()])
            parts.append(f"<research>\n{research_summary}\n</research>")
        
        return "\n\n".join(parts)
    
    def _render_for_debug(self, context: ContextSnapshot, include_metadata: bool) -> str:
        """Render context for debugging/inspection (detailed format)."""
        parts = []
        
        if include_metadata:
            parts.append("=== CONTEXT METADATA ===")
            parts.append(f"Organization: {self.metadata.organization_id}")
            parts.append(f"Report: {self.metadata.report_id}")
            parts.append(f"User: {self.metadata.user_id}")
            parts.append(f"Loop: {self.metadata.loop_index}")
            parts.append(f"Research Steps: {self.metadata.research_step_count}")
            parts.append(f"Generated: {self.metadata.generation_time}")
            parts.append("")
        
        if context.schemas_excerpt:
            parts.append("=== SCHEMAS ===")
            parts.append(context.schemas_excerpt)
            parts.append("")
        
        if context.messages_context:
            parts.append("=== CONVERSATION HISTORY ===")
            parts.append(context.messages_context)
            parts.append("")
        
        if context.widgets_context:
            parts.append("=== WIDGETS ===")
            parts.append(context.widgets_context)
            parts.append("")
        
        if context.instructions_context:
            parts.append("=== INSTRUCTIONS ===")
            parts.append(context.instructions_context)
            parts.append("")
        
        # Add observation context if available
        observation_context = self.observation_builder.build_context(format_for_prompt=False)
        if observation_context:
            parts.append("=== OBSERVATION CONTEXT ===")
            parts.append(observation_context)
            parts.append("")
        
        if context.history_summary:
            parts.append("=== SUMMARY ===")
            parts.append(context.history_summary)
        
        return "\n".join(parts)
