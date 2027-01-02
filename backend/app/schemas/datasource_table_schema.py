from pydantic import BaseModel, validator
from app.schemas.base import OptionalUTCDatetime
from typing import Optional, List, Dict, Any

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # names used only in annotations
    from app.ai.prompt_formatters import Table


def normalize_indexed_columns(cols) -> List[Dict[str, Any]]:
    """Column dicts as persisted on an indexed table.

    Carries `description` and `metadata` through. They are not decoration: a
    connector uses metadata to mark a column as a measure (with its return
    type), as hidden, or as a partition key, and the schema renderer reads
    exactly those keys. Reducing a column to {name, dtype} at persist time
    silently discards every one of those signals — a measure then reaches the
    agent as an untyped column, and a hidden join key looks like an ordinary
    report field.

    Accepts either ORM/pydantic objects or plain dicts. Keys are omitted rather
    than stored as None so existing rows stay byte-identical when a source
    supplies neither.
    """
    out: List[Dict[str, Any]] = []
    for c in cols or []:
        has_attrs = hasattr(c, "name")
        entry: Dict[str, Any] = {
            "name": c.name if has_attrs else c.get("name"),
            "dtype": (c.dtype if has_attrs else c.get("dtype")),
        }
        description = c.description if has_attrs else c.get("description")
        if description:
            entry["description"] = description
        metadata = getattr(c, "metadata", None) if has_attrs else c.get("metadata")
        if isinstance(metadata, dict) and metadata:
            entry["metadata"] = metadata
        out.append(entry)
    return out


class TableColumnSchema(BaseModel):
    name: str
    dtype: Optional[str] = None
    is_active: bool = True
    
    class Config:
        from_attributes = True


class ForeignKeySchema(BaseModel):
    column: TableColumnSchema
    references_name: str
    references_column: TableColumnSchema
    
    class Config:
        from_attributes = True


class DataSourceTableSchema(BaseModel):
    id: Optional[str] = None
    name: str
    columns: List[Dict[str, Any]]  # Keep as raw JSON
    no_rows: int = 0
    datasource_id: str
    pks: List[Dict[str, Any]]  # Keep as raw JSON
    fks: List[Dict[str, Any]]  # Keep as raw JSON
    is_active: bool = False
    metadata_json: Optional[Dict[str, Any]] = None
    # Column names hidden from this agent's schema context (None = none hidden).
    excluded_columns: Optional[List[str]] = None
    # Per-column usage, keyed by column name: {usage_count,
    # success_count, failure_count, pos_feedback_count, neg_feedback_count}.
    # Only columns with recorded usage appear; returned with with_stats.
    column_stats: Optional[Dict[str, Dict[str, int]]] = None
    # Connection info (for multi-connection support)
    connection_id: Optional[str] = None
    connection_name: Optional[str] = None
    connection_type: Optional[str] = None
    # Safe display metadata only; query SQL, artifacts and RLS policies stay on
    # the connection-admin endpoint.
    custom_query_id: Optional[str] = None
    # The connection catalog row (ConnectionTable) behind an introspected
    # table; addresses GET /connections/{id}/tables/{connection_table_id}/preview.
    connection_table_id: Optional[str] = None
    # Whether the connection can serve sample rows for this table (source type
    # and relation kind). Callers still need manage_connection to use it.
    preview_supported: bool = False
    last_refreshed_at: OptionalUTCDatetime = None
    last_refresh_status: Optional[str] = None
    rls_enabled: bool = False
    # Topology and richness metrics
    centrality_score: Optional[float] = None
    richness: Optional[float] = None
    degree_in: Optional[int] = None
    degree_out: Optional[int] = None
    entity_like: Optional[bool] = None
    metrics_computed_at: Optional[str] = None
    # Usage stats (populated when with_stats=True)
    last_used_at: OptionalUTCDatetime = None
    usage_count: Optional[int] = None
    success_count: Optional[int] = None
    failure_count: Optional[int] = None
    pos_feedback_count: Optional[int] = None
    neg_feedback_count: Optional[int] = None
    
    class Config:
        from_attributes = True

    def to_prompt_table(self) -> 'Table':
        """Convert to prompt formatter Table model."""
        from app.ai.prompt_formatters import Table, TableColumn, ForeignKey
        # columns/pks/fks are dict-shaped in this schema; normalize to prompt models
        cols = [
            TableColumn(name=(col.get('name') if isinstance(col, dict) else getattr(col, 'name', '')),
                        dtype=(col.get('dtype') if isinstance(col, dict) else getattr(col, 'dtype', None)))
            for col in (self.columns or [])
        ]
        pks = [
            TableColumn(name=(pk.get('name') if isinstance(pk, dict) else getattr(pk, 'name', '')),
                        dtype=(pk.get('dtype') if isinstance(pk, dict) else getattr(pk, 'dtype', None)))
            for pk in (self.pks or [])
        ]
        fks: List[ForeignKey] = []
        for fk in (self.fks or []):
            if isinstance(fk, dict):
                col_d = fk.get('column') or {}
                ref_col_d = fk.get('references_column') or {}
                fks.append(
                    ForeignKey(
                        column=TableColumn(name=col_d.get('name'), dtype=col_d.get('dtype')),
                        references_name=fk.get('references_name'),
                        references_column=TableColumn(name=ref_col_d.get('name'), dtype=ref_col_d.get('dtype')),
                    )
                )
            else:
                # Best-effort fallback if objects leak through
                fks.append(
                    ForeignKey(
                        column=TableColumn(name=getattr(getattr(fk, 'column', None), 'name', ''), dtype=getattr(getattr(fk, 'column', None), 'dtype', None)),
                        references_name=getattr(fk, 'references_name', ''),
                        references_column=TableColumn(name=getattr(getattr(fk, 'references_column', None), 'name', ''), dtype=getattr(getattr(fk, 'references_column', None), 'dtype', None)),
                    )
                )

        return Table(
            name=self.name,
            columns=cols,
            pks=pks,
            fks=fks,
            metadata_json=self.metadata_json,
        )


class DataSourceTableCreateSchema(DataSourceTableSchema):
    """Schema for creating a new DataSourceTable."""
    pass


class DataSourceTableUpdateSchema(BaseModel):
    """Schema for updating an existing DataSourceTable."""
    name: Optional[str] = None
    columns: Optional[list[TableColumnSchema]] = None
    no_rows: Optional[int] = None
    pks: Optional[list[TableColumnSchema]] = None
    fks: Optional[list[ForeignKeySchema]] = None
    is_active: Optional[bool] = None
    centrality_score: Optional[float] = None
    richness: Optional[float] = None
    degree_in: Optional[int] = None
    degree_out: Optional[int] = None
    entity_like: Optional[bool] = None
    metrics_computed_at: Optional[str] = None
    
    class Config:
        from_attributes = True


class ConnectionInfo(BaseModel):
    """Minimal connection info for filter dropdown."""
    id: str
    name: str
    type: str

    class Config:
        from_attributes = True


class PaginatedTablesResponse(BaseModel):
    """Paginated response for large table lists."""
    tables: List[DataSourceTableSchema]
    total: int  # Total tables matching current filter
    page: int
    page_size: int
    total_pages: int
    schemas: List[str]  # Distinct schema names for filter dropdown
    connections: List[ConnectionInfo]  # Connections for filter dropdown
    selected_count: int  # Count of is_active=True across ALL tables
    total_tables: int  # Total count of ALL tables for this datasource (no filters)
    # With a connection filter: the same two counts for those connections only
    # (search, schema and selection filters do not change them). None otherwise.
    scoped_selected_count: Optional[int] = None
    scoped_total: Optional[int] = None
    has_more: bool

    class Config:
        from_attributes = True


class BulkUpdateTablesRequest(BaseModel):
    """Request schema for bulk activate/deactivate tables."""
    action: str  # "activate" or "deactivate"
    filter: Optional[Dict[str, Any]] = None  # {"schema": "...", "search": "..."}

    @validator("filter")
    def _validate_filter_types(cls, v):
        # The service consumes these keys as str / list[str]; anything else
        # (numbers, nested objects) used to crash deep in query building.
        if not v:
            return v
        for key in ("schema", "schemas", "connection"):
            val = v.get(key)
            if val is None or isinstance(val, str):
                continue
            if not isinstance(val, list) or not all(isinstance(s, str) for s in val):
                raise ValueError(f"filter.{key} must be a string or a list of strings")
        search = v.get("search")
        if search is not None and not isinstance(search, str):
            raise ValueError("filter.search must be a string")
        return v

    class Config:
        from_attributes = True


class DeltaUpdateTablesRequest(BaseModel):
    """Request schema for delta-based table status updates."""
    activate: List[str] = []  # Table names to set is_active=True
    deactivate: List[str] = []  # Table names to set is_active=False
    # Per-table column visibility: table id -> the COMPLETE list of column
    # names to hide from the agent's context (replaces the stored list; an
    # empty list shows every column again). Context curation, not access control.
    excluded_columns: Dict[str, List[str]] = {}
    
    class Config:
        from_attributes = True


class DeltaUpdateTablesResponse(BaseModel):
    """Response schema for delta-based updates."""
    activated_count: int
    deactivated_count: int
    total_selected: int  # New total of is_active=True tables
    columns_updated_count: int = 0  # Tables whose excluded_columns changed
    
    class Config:
        from_attributes = True
