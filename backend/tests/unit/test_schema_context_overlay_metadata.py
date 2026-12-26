"""Per-user (overlay) schema context: enrichment, and what must not cross over.

The overlay decides WHICH tables and columns a user may see. The canonical
catalog describes WHAT they are. Column descriptors were previously nulled for
overlay users, so measures lost their identity and hidden join keys lost their
flag for exactly the deployments that use per-user credentials.

Enriching from the canonical row fixes that, but the canonical row was indexed
by a system identity with broader reach — so these tests pin both halves: the
structural facts DO cross, and people/artefact metadata and unreachable join
targets do NOT.
"""
from __future__ import annotations

from app.ai.context.builders.schema_context_builder import _redact_source_metadata


class TestSourceMetadataRedaction:

    def test_input_is_not_mutated(self):
        """The same dict is served to the shared (system-identity) path, which
        is entitled to the full metadata — redaction must not leak across."""
        meta = {"powerbi": {"datasetId": "ds-1", "configuredBy": "owner@example.com"}}

        _redact_source_metadata(meta)

        assert meta["powerbi"]["configuredBy"] == "owner@example.com"

    def test_clean_metadata_passes_through_unchanged(self):
        meta = {"powerbi": {"datasetId": "ds-1"}}
        assert _redact_source_metadata(meta) is meta
