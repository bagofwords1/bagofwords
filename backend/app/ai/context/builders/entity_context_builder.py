from typing import List, Optional
from sqlalchemy import select, or_  # type: ignore
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload, lazyload

from app.core.entity_scope import offered_clause
from app.models.entity import Entity, entity_data_source_association
from app.models.organization import Organization
from app.ai.context.sections.entities_section import EntitiesSection, EntityItem


class EntityContextBuilder:
    """
    Helper for fetching catalog entities relevant to the current turn.

    Filters by organization, published status, optional entity types, and
    keyword matches across title and description. Optionally restricts to
    entities associated with the current report's data sources.
    """

    def __init__(self, db: AsyncSession, organization: Organization, report=None, user=None):
        self.db = db
        self.organization = organization
        self.report = report
        # The requesting user: entity snapshots are credential-scoped on
        # user_required/RLS sources and must be resolved per reader.
        self.user = user

    # ------------------------------------------------------------------ #
    # Keyword extraction helpers (kept local to the builder to avoid      #
    # leaking heuristics into ContextHub)                                 #
    # ------------------------------------------------------------------ #
    _STOPWORDS = frozenset({
        "the", "a", "an", "and", "or", "to", "of", "in", "on", "for", "is", "are", "be", "it",
        "this", "that", "with", "by", "as", "at", "from", "have", "has",
        # Hebrew function words (3+ letters; shorter ones drop on length).
        "אני", "אתה", "האם", "איזה", "איזו", "אילו", "כמה", "שלי", "שלנו", "הוא", "היא",
        "הם", "זאת", "אין", "לנו", "בבקשה", "עוד", "מתוך", "לפי", "בין", "עבור", "אחרי",
        "לפני", "כמו", "תביא", "תראה", "הראה",
    })
    # One-letter Hebrew prefixes (ו ה ב ל מ ש כ) glue onto the next word:
    # "ההעברות", "ללקוחות". A substring match on the glued form misses the
    # title's bare "העברות", so the bare form is added as a variant.
    _HEB_PREFIXES = "והבלמשכ"

    @classmethod
    def _hebrew_bare_forms(cls, tok: str) -> list[str]:
        if not all("\u0590" <= ch <= "\u05ff" for ch in tok):
            return []
        out: list[str] = []
        cur = tok
        for _ in range(2):  # at most two stacked prefixes: "וה", "שב", "ול"
            if len(cur) >= 5 and cur[0] in cls._HEB_PREFIXES:
                cur = cur[1:]
                out.append(cur)
            else:
                break
        return out

    @classmethod
    def _extract_keywords_from_context(cls, user_text: Optional[str], mentions_section: object | None, limit: int = 10) -> List[str]:
        source = user_text or ""

        # Any script, not only ASCII: a Hebrew (or Arabic, Cyrillic...) ask
        # used to yield no keyword at all and fell back to "most recent".
        import re as _re
        tokens = [t.lower() for t in _re.findall(r"\w+", source, flags=_re.UNICODE)]
        keywords: List[str] = []
        for tok in tokens:
            if len(tok) < 3 or tok in cls._STOPWORDS:
                continue
            if tok not in keywords:
                keywords.append(tok)
        keywords = keywords[:limit]
        for tok in list(keywords):
            for bare in cls._hebrew_bare_forms(tok):
                if bare not in keywords and bare not in cls._STOPWORDS:
                    keywords.append(bare)
        # Bounded: every keyword becomes two ILIKE clauses.
        return keywords[: limit * 2]

    @classmethod
    def _keyword_groups(cls, keywords: List[str]) -> list[list[str]]:
        """A word and its bare forms ("ההעברות", "העברות", "עברות") score as
        one keyword, so a prefixed word doesn't outrank another word of the ask."""
        groups: list[list[str]] = []
        grouped: set[str] = set()
        for kw in keywords:
            if kw in grouped:
                continue
            group = [kw] + [b for b in cls._hebrew_bare_forms(kw) if b in keywords and b not in grouped]
            grouped.update(group)
            groups.append(group)
        return groups

    async def load_entities(
        self,
        *,
        keywords: List[str],
        types: Optional[List[str]] = None,
        top_k: int = 10,
        require_source_assoc: bool = True,
        data_source_ids: Optional[List[str]] = None,
    ) -> List[Entity]:
        """Keyword matches first, then the most recent entities, up to ``top_k``."""
        primary, fillers = await self._load_ranked(
            keywords=keywords, types=types, top_k=top_k,
            require_source_assoc=require_source_assoc, data_source_ids=data_source_ids,
        )
        return (primary + fillers)[:top_k]

    async def _load_ranked(
        self,
        *,
        keywords: List[str],
        types: Optional[List[str]] = None,
        top_k: int = 10,
        require_source_assoc: bool = True,
        data_source_ids: Optional[List[str]] = None,
    ) -> tuple[list[Entity], list[Entity]]:
        """``(primary, fillers)``: primary are the keyword matches, or the most
        recent entities when nothing matched; fillers are the most recent
        entities that pad keyword matches up to ``top_k``."""
        stmt = (
            select(Entity)
            .options(selectinload(Entity.data_sources).options(lazyload("*")))
            .where(
                Entity.organization_id == self.organization.id,
                # The catalog tier, as the /agents list shows it, or the
                # caller's own (app.core.entity_scope.offered_clause).
                offered_clause(Entity, getattr(getattr(self, "user", None), "id", None)),
            )
        )

        if types:
            stmt = stmt.where(Entity.type.in_(types))  # type: ignore[attr-defined]

        # Restrict to the agents in play: the caller's explicit set (the run's
        # resolved agents — an Auto report has none attached), else the
        # report's attachments.
        if require_source_assoc:
            ids = data_source_ids
            if not ids:
                try:
                    ids = [str(ds.id) for ds in (getattr(self.report, "data_sources", []) or [])]
                except Exception:
                    ids = []
            if ids:
                stmt = (
                    stmt.join(
                        entity_data_source_association,
                        entity_data_source_association.c.entity_id == Entity.id,
                    )
                    .where(entity_data_source_association.c.data_source_id.in_(ids))
                )
            else:
                # No agents in play - return empty to avoid showing unrelated entities
                return [], []
        from app.services.bow_source_access import visible_entities_clause
        stmt = stmt.where(await visible_entities_clause(self.db, self.organization.id, self.user))
        stmt_base = stmt

        recent_first = stmt_base.order_by(
            Entity.last_refreshed_at.desc().nullslast(), Entity.updated_at.desc()
        ).limit(top_k)

        # Keyword match on title OR description (case-insensitive). Bounded:
        # a common word ("report", "דוח") may match most of the catalog, and
        # ranking happens in Python on what is fetched.
        if keywords:
            like_terms = [f"%{kw}%" for kw in keywords]
            title_clauses = [Entity.title.ilike(t) for t in like_terms]  # type: ignore[attr-defined]
            desc_clauses = [Entity.description.ilike(t) for t in like_terms]  # type: ignore[attr-defined]
            stmt = stmt.where(or_(or_(*title_clauses), or_(*desc_clauses))).order_by(
                Entity.last_refreshed_at.desc().nullslast(), Entity.updated_at.desc()
            ).limit(max(top_k * 5, 50))
        else:
            stmt = recent_first

        res = await self.db.execute(stmt)
        # De-duplicate while preserving order
        entities: List[Entity] = list(dict.fromkeys(res.scalars().all()))
        if not keywords:
            return entities[:top_k], []

        # Naive relevance scoring: one point per occurrence of each word of
        # the ask (a word and its bare forms count once).
        groups = self._keyword_groups([kw.lower() for kw in keywords])

        def score(e: Entity) -> int:
            text = f"{e.title} {(e.description or '')}".lower()
            return sum(max(text.count(v) for v in group) for group in groups)

        entities.sort(key=score, reverse=True)
        entities = entities[:top_k]
        if not entities:
            # Nothing in the title/description shares a word with the ask
            # (a parameterized saved query, "rock albums" vs "Albums by Genre";
            # a follow-up, "why not the saved query?"): the most recent ones,
            # so the planner can at least see what exists.
            return list((await self.db.execute(recent_first)).scalars().all()), []

        # Pad keyword matches with the most recent entities, so one incidental
        # word in common doesn't hide the rest of the catalog. The caller
        # offers these as listings only (no stored rows).
        fillers: list[Entity] = []
        seen = {e.id for e in entities}
        if len(entities) < top_k:
            for e in (await self.db.execute(recent_first)).scalars().all():
                if len(entities) + len(fillers) >= top_k:
                    break
                if e.id not in seen:
                    seen.add(e.id)
                    fillers.append(e)
        return entities, fillers

    async def build(
        self,
        *,
        keywords: List[str],
        types: Optional[List[str]] = None,
        top_k: int = 10,
        require_source_assoc: bool = True,
        data_source_ids: Optional[List[str]] = None,
        allow_llm_see_data: bool = True,
    ) -> EntitiesSection:
        primary, fillers = await self._load_ranked(
            keywords=keywords,
            types=types,
            top_k=top_k,
            require_source_assoc=require_source_assoc,
            data_source_ids=data_source_ids,
        )
        filler_ids = {e.id for e in fillers}
        from app.services.viewer_data_policy import resolve_entity_data

        items: List[EntityItem] = []
        for e in (primary + fillers)[:top_k]:
            try:
                ds_names = [str(getattr(ds, 'name', getattr(ds, 'id', '')) or '') for ds in (getattr(e, "data_sources", []) or [])]
                ds_names = [n for n in ds_names if n]
            except Exception:
                ds_names = []
            # Per-reader snapshot resolution: on a user-scoped source the
            # cached rows are the OWNER's slice — withheld readers get the
            # entity without data (title/description/code stay discoverable).
            from app.services.entity_live import is_live
            live = is_live(e)
            # A live query's stored rows are not current: none are shown,
            # and loading it runs it.
            # A filler (padding next to keyword matches) is listed without its
            # stored rows: the ask isn't about it, so its data stays out of
            # the prompt and out of the conversation's protection markers.
            data = None if (live or e.id in filler_ids) else await resolve_entity_data(self.db, e, self.user)
            refreshed = getattr(e, "last_refreshed_at", None)
            from app.services.bow_source_access import entity_marker
            marker = entity_marker(e)
            if marker and data:
                # Only an older query's stored monitoring rows, actually placed
                # in this conversation, mark it. Listing a query (title, code)
                # reads no monitoring data and marks nothing.
                from app.services.bow_source_access import protect_report
                await protect_report(self.db, getattr(self.report, "id", None), marker)
            items.append(
                EntityItem(
                    id=str(e.id),
                    type=e.type,
                    title=e.title,
                    description=e.description or "",
                    code=getattr(e, 'code', None),
                    data=data or None,
                    data_model=(getattr(e, 'original_data_model', None) or getattr(e, 'view', None)),
                    ds_names=ds_names,
                    # Declared ParamSpec dicts: the section renders them so the
                    # reader can pass VALUES to describe_entity instead of
                    # regenerating the code.
                    parameters=list(getattr(e, 'parameters', None) or []) or None,
                    live=live,
                    refreshed_at=(
                        refreshed.strftime("%Y-%m-%d %H:%M UTC")
                        if refreshed is not None and not live else None
                    ),
                )
            )
        return EntitiesSection(items=items, allow_llm_see_data=allow_llm_see_data)

    async def build_for_turn(
        self,
        *,
        types: Optional[List[str]] = None,
        top_k: int = 10,
        require_source_assoc: bool = True,
        keywords: Optional[List[str]] = None,
        user_text: Optional[str] = None,
        allow_llm_see_data: bool = True,
        data_source_ids: Optional[List[str]] = None,
    ) -> Optional[EntitiesSection]:
        # Prefer explicit keywords; else derive from current context inputs.
        # No keywords at all still builds: load_entities then lists the most
        # recent published entities on the agents in play (bounded by top_k).
        kw = [k for k in (keywords or []) if isinstance(k, str) and len(k.strip()) >= 2]
        if not kw:
            kw = self._extract_keywords_from_context(user_text, None)
        return await self.build(
            keywords=kw,
            types=types,
            top_k=top_k,
            require_source_assoc=require_source_assoc,
            data_source_ids=data_source_ids,
            allow_llm_see_data=allow_llm_see_data,
        )


