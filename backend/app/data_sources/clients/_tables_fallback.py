"""``get_tables`` for SQL clients that read their catalog two ways.

A client that defines ``_get_tables_enriched`` (one catalog query that also
returns comments, keys or statistics) and ``_get_tables_basic`` (the plain
listing) takes its ``get_tables`` from here::

    class SomeClient(DataSourceClient):
        get_tables = get_tables_with_fallback
"""
from typing import List

from app.ai.prompt_formatters import Table
from app.data_sources.clients.progress import IndexingCancelled


def get_tables_with_fallback(self) -> List[Table]:
    """Get tables with graceful fallback if enriched query fails."""
    try:
        return self._get_tables_enriched()
    except IndexingCancelled:
        raise
    except Exception:
        return self._get_tables_basic()
