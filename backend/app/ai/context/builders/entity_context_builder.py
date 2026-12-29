import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from sqlalchemy import exists, select  # type: ignore
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload, lazyload

from app.core.entity_scope import offered_clause
from app.models.entity import Entity, entity_data_source_association
from app.models.organization import Organization
from app.ai.context.sections.entities_section import EntitiesSection, EntityIndexEntry, EntityItem

# Titles listed in the prompt's index of saved queries. Past this the index
# says how many there are in total.
INDEX_MAX = 200

# A run of one script: "ב" + "Salesforce" are two words, not one.
_WORD_RE = re.compile(r"[A-Za-z0-9_]+|(?:(?![A-Za-z0-9_])\w)+")


@dataclass
class CatalogRow:
    """What discovery reads of a saved query: its names, never its code or
    rows (both encrypted, both possibly large)."""
    id: str
    title: str
    type: str = ""
    description: str = ""
    slug: str = ""
    former_names: List[str] = field(default_factory=list)
    parameter_specs: List[dict] = field(default_factory=list)  # declared ParamSpec dicts
    agents: Dict[str, str] = field(default_factory=dict)  # id -> name


class EntityContextBuilder:
    """
    Helper for fetching catalog entities relevant to the current turn.

    Filters by organization, published status, optional entity types, and
    keyword matches across title and description. Optionally restricts to
    entities associated with the current report's data sources. What does not
    match is still listed by title, so the planner can recognise a query the
    keywords missed (another language, a synonym, an inflected word).
    """

    def __init__(self, db: AsyncSession, organization: Organization, report=None, user=None):
        self.db = db
        self.organization = organization
        self.report = report
        # The requesting user: entity snapshots are credential-scoped on
        # user_required/RLS sources and must be resolved per reader.
        self.user = user

    # ------------------------------------------------------------------ #
    # Keywords (kept local to the builder to avoid leaking heuristics     #
    # into ContextHub)                                                    #
    # ------------------------------------------------------------------ #
    _STOPWORDS = frozenset({
        "the", "a", "an", "and", "or", "to", "of", "in", "on", "for", "is", "are", "be", "it",
        "this", "that", "with", "by", "as", "at", "from", "have", "has",
        # Hebrew function words (3+ letters; shorter ones drop on length).
        "אני", "אתה", "האם", "איזה", "איזו", "אילו", "כמה", "שלי", "שלנו", "הוא", "היא",
        "זאת", "אין", "לנו", "בבקשה", "עוד", "מתוך", "לפי", "בין", "עבור", "אחרי",
        "לפני", "כמו", "תביא", "תראה", "הראה",
    })

    @classmethod
    def _extract_keywords_from_context(cls, user_text: Optional[str], mentions_section: object | None, limit: int = 10) -> List[str]:
        """The words of the ask, in any script. No stemming: a word this
        misses is still in the index the planner reads."""
        keywords: List[str] = []
        for tok in _WORD_RE.findall(user_text or ""):
            tok = tok.casefold()
            if len(tok) >= 3 and tok not in cls._STOPWORDS and tok not in keywords:
                keywords.append(tok)
        return keywords[:limit]

    @staticmethod
    def _score(row: CatalogRow, keywords: List[str]) -> int:
        """Each word of the ask counts once: 3 in the title, 1 in the
        description or another name of the query."""
        title = row.title.casefold()
        rest = " ".join([row.description, row.slug, *row.former_names]).casefold()
        return sum(3 if kw in title else 1 if kw in rest else 0 for kw in keywords)

    # ------------------------------------------------------------------ #
    # The catalog                                                         #
    # ------------------------------------------------------------------ #
    async def catalog_rows(
        self,
        *,
        types: Optional[List[str]] = None,
        require_source_assoc: bool = True,
        data_source_ids: Optional[List[str]] = None,
    ) -> List[CatalogRow]:
        """Every saved query on the agents in play that this user may use,
        most recently refreshed first. Matching is done by the caller in
        Python: SQLite folds case for ASCII only, and a LIMIT before ranking
        would drop the best match behind newer ones."""
        from app.models.data_source import DataSource
        from app.services.bow_source_access import visible_entities_clause
        from app.services.entity_former_names import entity_former_names

        assoc = entity_data_source_association
        conditions = [
            Entity.organization_id == self.organization.id,
            Entity.deleted_at.is_(None),
            # The catalog tier, as the /agents list shows it, or the
            # caller's own (app.core.entity_scope.offered_clause).
            offered_clause(Entity, getattr(self.user, "id", None)),
            await visible_entities_clause(self.db, self.organization.id, self.user),
        ]
        if types:
            conditions.append(Entity.type.in_(types))  # type: ignore[attr-defined]

        # Restrict to the agents in play: the caller's explicit set (the run's
        # resolved agents — an Auto report has none attached), else the
        # report's attachments.
        run_ids: set = set()
        if require_source_assoc:
            ids = data_source_ids
            if not ids:
                try:
                    ids = [str(ds.id) for ds in (getattr(self.report, "data_sources", []) or [])]
                except Exception:
                    ids = []
            if not ids:
                # No agents in play: nothing, never the whole organization.
                return []
            run_ids = {str(i) for i in ids}
            # EXISTS, not a join: a query on three of the agents is one row.
            conditions.append(exists().where(
                assoc.c.entity_id == Entity.id, assoc.c.data_source_id.in_(ids),
            ).correlate(Entity))

        found = (await self.db.execute(
            select(Entity.id, Entity.title, Entity.type, Entity.description, Entity.slug,
                   Entity.previous_names, Entity.parameters)
            .where(*conditions)
            .order_by(Entity.last_refreshed_at.desc().nullslast(), Entity.updated_at.desc(), Entity.id)
        )).all()
        if not found:
            return []
        agents: Dict[str, Dict[str, str]] = {}
        for entity_id, ds_id, name in (await self.db.execute(
            select(assoc.c.entity_id, DataSource.id, DataSource.name)
            .join(DataSource, DataSource.id == assoc.c.data_source_id)
            .where(assoc.c.entity_id.in_(select(Entity.id).where(*conditions)))
            .order_by(DataSource.name)
        )).all():
            agents.setdefault(str(entity_id), {})[str(ds_id)] = name or ""

        hidden = await self._inaccessible_agents(
            {ds_id for by_id in agents.values() for ds_id in by_id} - run_ids)
        return [
            CatalogRow(
                id=str(r.id), title=r.title or "", type=r.type or "", description=r.description or "",
                slug=r.slug or "", former_names=entity_former_names(r),
                parameter_specs=[p for p in (r.parameters or []) if isinstance(p, dict) and p.get("name")],
                agents=agents.get(str(r.id), {}),
            )
            for r in found
            # describe_entity refuses a query that also reads an agent this
            # user cannot reach, so it is not named to them either.
            if not hidden.intersection(agents.get(str(r.id), {}))
        ]

    async def _inaccessible_agents(self, ds_ids: set) -> set:
        """Of the agents outside the run, those the user has no access to."""
        user_id = getattr(self.user, "id", None)
        if not ds_ids or not user_id:
            return set()
        from app.core.permission_resolver import user_can_access_data_source
        from app.models.data_source import DataSource
        rows = (await self.db.execute(
            select(DataSource).options(lazyload("*")).where(DataSource.id.in_(ds_ids))
        )).scalars().all()
        return {
            str(ds.id) for ds in rows
            if not await user_can_access_data_source(self.db, str(user_id), str(self.organization.id), ds)
        }

    @classmethod
    def _split_matches(cls, rows: List[CatalogRow], keywords: List[str]) -> Tuple[List[CatalogRow], List[CatalogRow]]:
        """``(matches, others)``: matches best first, ties and others most
        recent first."""
        words = list(dict.fromkeys(kw.casefold() for kw in keywords))
        scored = [(cls._score(r, words), r) for r in rows]
        matches = [r for score, r in sorted((s for s in scored if s[0]), key=lambda s: -s[0])]
        return matches, [r for score, r in scored if not score]

    async def _load(self, rows: List[CatalogRow]) -> List[Entity]:
        """The full entities behind ``rows``, in that order."""
        if not rows:
            return []
        found = (await self.db.execute(
            select(Entity)
            .options(selectinload(Entity.data_sources).options(lazyload("*")))
            .where(Entity.id.in_([r.id for r in rows]))
        )).scalars().all()
        by_id = {str(e.id): e for e in found}
        return [by_id[r.id] for r in rows if r.id in by_id]

    async def load_entities(
        self,
        *,
        keywords: List[str],
        types: Optional[List[str]] = None,
        top_k: int = 10,
        require_source_assoc: bool = True,
        data_source_ids: Optional[List[str]] = None,
        matches_only: bool = False,
    ) -> List[Entity]:
        """Keyword matches first, then the most recent entities, up to
        ``top_k``. ``matches_only``: leave the rest out when there are
        keywords (an explicit search)."""
        rows = await self.catalog_rows(
            types=types, require_source_assoc=require_source_assoc, data_source_ids=data_source_ids)
        matches, others = self._split_matches(rows, keywords)
        if matches_only and keywords:
            others = []
        return await self._load((matches + others)[:top_k])

    @staticmethod
    def _index(rows: List[CatalogRow], catalog: List[CatalogRow]) -> List[EntityIndexEntry]:
        """The newest ``INDEX_MAX`` of ``rows``, by title. An id is given only
        where the title alone would not say which query of the whole
        ``catalog`` is meant."""
        titles = Counter(r.title.casefold() for r in catalog)
        return [
            EntityIndexEntry(
                title=r.title, parameters=[str(p["name"]) for p in r.parameter_specs],
                id=None if r.title.strip() and titles[r.title.casefold()] == 1 else r.id,
                ds_names=[] if titles[r.title.casefold()] == 1 else [n for n in r.agents.values() if n],
            )
            for r in sorted(rows[:INDEX_MAX], key=lambda r: (r.title.casefold(), r.id))
        ]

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
        """The best ``top_k`` matches in full, and every other saved query on
        these agents by title."""
        rows = await self.catalog_rows(
            types=types, require_source_assoc=require_source_assoc, data_source_ids=data_source_ids)
        matches, _ = self._split_matches(rows, keywords)
        ents = await self._load(matches[:top_k])
        shown = {str(e.id) for e in ents}
        rest = [r for r in rows if r.id not in shown]
        from app.services.viewer_data_policy import resolve_entity_data

        items: List[EntityItem] = []
        for e in ents:
            try:
                ds_names = [str(getattr(ds, 'name', getattr(ds, 'id', '')) or '') for ds in (getattr(e, "data_sources", []) or [])]
                ds_names = [n for n in ds_names if n]
            except Exception:
                ds_names = []
            # Per-reader snapshot resolution: on a user-scoped source the
            # cached rows are the OWNER's slice — withheld readers get the
            # entity without data (title/description/code stay discoverable).
            from app.services.entity_live import runs_on_read
            live = runs_on_read(e)
            # A live query's stored rows are not current, and one that never
            # ran has none: none are shown, and loading it runs it.
            data = None if live else await resolve_entity_data(self.db, e, self.user)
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
        return EntitiesSection(
            items=items, index=self._index(rest, rows), index_total=len(rest),
            allow_llm_see_data=allow_llm_see_data,
        )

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
        # No keywords at all still builds: the index then lists every saved
        # query on the agents in play.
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


