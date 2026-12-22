from typing import ClassVar, List, Optional, Any, Dict
import json
from pydantic import BaseModel
from app.ai.context.sections.base import ContextSection, xml_tag, xml_escape


class EntityItem(BaseModel):
    id: str
    type: str  # 'model' | 'metric' (or other)
    title: str
    description: Optional[str] = None
    ds_names: Optional[List[str]] = None
    code: Optional[str] = None
    data: Optional[Any] = None
    data_model: Optional[Any] = None
    # Declared ParamSpec dicts — rendered so the planner can pass VALUES to
    # describe_entity(params=...) instead of regenerating code.
    parameters: Optional[List[Dict[str, Any]]] = None
    # Live query (app.services.entity_live): its rows are run when loaded, so
    # no stored rows are shown here.
    live: bool = False
    # When the stored rows were produced (UTC, "YYYY-MM-DD HH:MM"), for a
    # query that is not live.
    refreshed_at: Optional[str] = None


class EntityIndexEntry(BaseModel):
    """A saved query listed by title only."""
    title: str
    parameters: List[str] = []
    # Set where the title does not identify the query (shared or empty).
    id: Optional[str] = None
    ds_names: List[str] = []


class EntitiesSection(ContextSection):
    tag_name: ClassVar[str] = "entities"

    # The saved queries that match the ask, in full.
    items: List[EntityItem] = []
    # The others on these agents, by title; ``index_total`` counts them all.
    index: List[EntityIndexEntry] = []
    index_total: int = 0
    allow_llm_see_data: bool = True  # Controls sample vs profile rendering

    def _build_profile(self, data: Any) -> Dict[str, Any]:
        """Build a data profile from entity data (stats only, no sample rows)."""
        if not data or not isinstance(data, dict):
            return {"row_count": 0, "column_count": 0, "columns": []}

        info = data.get("info", {}) if isinstance(data, dict) else {}
        column_info = info.get("column_info") or {}
        rows = data.get("rows", [])
        columns = data.get("columns", [])

        cols: List[Dict[str, Any]] = []
        for name, meta in (column_info.items() if isinstance(column_info, dict) else []):
            cols.append({
                "name": name,
                "dtype": meta.get("dtype"),
                "unique_count": meta.get("unique_count"),
                "null_count": meta.get("null_count"),
            })

        # If column_info is empty but we have columns list, build from that
        if not cols and columns:
            for col in columns:
                col_name = col.get("field") if isinstance(col, dict) else str(col)
                cols.append({"name": col_name, "dtype": None})

        return {
            "row_count": info.get("total_rows") or len(rows),
            "column_count": info.get("total_columns") or len(cols),
            "columns": cols,
        }

    def _render_sample(self, data: Any, max_rows: int = 5) -> str:
        """Render sample rows from entity data."""
        if not data or not isinstance(data, dict):
            return ""
        rows = data.get("rows", [])
        if not rows:
            return ""
        sample_rows = rows[:max_rows]
        try:
            sample_json = json.dumps(sample_rows, ensure_ascii=False)
        except Exception:
            sample_json = str(sample_rows)
        return xml_tag("sample", xml_escape(sample_json[:3000]), {"rows": str(len(sample_rows))})

    def _render_profile(self, data: Any) -> str:
        """Render data profile (stats only, no sample rows)."""
        profile = self._build_profile(data)
        if profile.get("row_count", 0) == 0 and profile.get("column_count", 0) == 0:
            return ""
        
        cols_xml: List[str] = []
        for col in profile.get("columns", [])[:20]:  # Cap columns to avoid bloat
            attrs = {"name": col.get("name", "")}
            if col.get("dtype"):
                attrs["dtype"] = str(col["dtype"])
            if col.get("unique_count") is not None:
                attrs["unique"] = str(col["unique_count"])
            if col.get("null_count") is not None:
                attrs["nulls"] = str(col["null_count"])
            attrs_str = "".join(f' {k}="{xml_escape(str(v))}"' for k, v in attrs.items())
            cols_xml.append(f"<col{attrs_str}/>")
        
        inner = "\n".join(cols_xml)
        return xml_tag(
            "profile",
            inner,
            {"row_count": str(profile.get("row_count", 0)), "column_count": str(profile.get("column_count", 0))},
        )

    def _render_parameters(self, parameters: Optional[List[Dict[str, Any]]]) -> str:
        """Render declared parameters (name, type, source, default, required,
        static options) so the planner knows which values it may pass."""
        if not parameters:
            return ""
        rows: List[str] = []
        for p in parameters:
            if not isinstance(p, dict) or not p.get("name"):
                continue
            attrs: Dict[str, str] = {
                "name": str(p.get("name")),
                "type": str(p.get("type") or "string"),
                "source": str(p.get("source") or "input"),
            }
            if p.get("default") is not None:
                attrs["default"] = str(p.get("default"))
            if p.get("required"):
                attrs["required"] = "true"
            opts = p.get("options")
            if isinstance(opts, list) and opts:
                vals = [
                    str(o.get("value")) if isinstance(o, dict) else str(o)
                    for o in opts[:20]
                ]
                attrs["options"] = ",".join(vals)
            label = p.get("label") or p.get("description")
            attrs_str = "".join(f' {k}="{xml_escape(str(v))}"' for k, v in attrs.items())
            rows.append(
                f"<param{attrs_str}>{xml_escape(str(label))}</param>" if label
                else f"<param{attrs_str}/>"
            )
        if not rows:
            return ""
        return xml_tag("parameters", "\n".join(rows))

    def _render_index(self) -> str:
        lines: List[str] = []
        # Said in words and up front: a model reads 200 titles as all of them.
        if self.index_total > len(self.index):
            lines.append(f"INCOMPLETE LIST: {self.index_total - len(self.index)} more saved queries "
                         "exist and are not listed here.")
        for entry in self.index:
            line = " ".join(entry.title.split())[:160] or "(untitled)"
            notes = []
            if entry.id:
                notes.append(f"id: {entry.id}")
            if entry.ds_names:
                notes.append(f"agent: {', '.join(entry.ds_names)}")
            if entry.parameters:
                notes.append(f"params: {', '.join(entry.parameters)}")
            lines.append("- " + xml_escape(line + (f" ({'; '.join(notes)})" if notes else "")))
        return xml_tag("saved_query_index", "\n".join(lines),
                       {"shown": str(len(self.index)), "total": str(self.index_total)})

    def render(self) -> str:
        if not self.items and not self.index:
            return xml_tag(self.tag_name, "No entities matched")
        
        parts: List[str] = []
        for ent in self.items:
            # Full description for matched entities
            desc = (ent.description or "")[:300]
            attrs = {
                "id": ent.id,
                "type": ent.type,
                "title": ent.title,
                "ds": ",".join(ent.ds_names or []),
            }
            
            inner_segments: List[str] = []
            
            # Description
            if desc:
                inner_segments.append(xml_tag("description", xml_escape(desc)))
            
            # Note: Code is NOT included in prompt - use describe_entity tool to get code

            params_xml = self._render_parameters(ent.parameters)
            if params_xml:
                inner_segments.append(params_xml)
            
            if ent.live:
                attrs["live"] = "true"
                inner_segments.append(xml_tag(
                    "data",
                    "Live query: its rows are run each time it is loaded "
                    "(describe_entity or load_entity), so no stored rows are shown here.",
                ))
            elif ent.refreshed_at:
                attrs["refreshed_at"] = ent.refreshed_at

            # Sample or Profile based on settings
            if ent.data is not None and not ent.live:
                if self.allow_llm_see_data:
                    sample_xml = self._render_sample(ent.data)
                    if sample_xml:
                        inner_segments.append(sample_xml)
                else:
                    profile_xml = self._render_profile(ent.data)
                    if profile_xml:
                        inner_segments.append(profile_xml)

            parts.append(
                xml_tag(
                    "entity",
                    "\n".join(inner_segments),
                    attrs,
                )
            )
        
        # Last, so a prompt cut to fit loses titles before it loses a match.
        if self.index:
            parts.append(self._render_index())

        return xml_tag(self.tag_name, "\n".join(parts), {"count": str(len(self.items))})


