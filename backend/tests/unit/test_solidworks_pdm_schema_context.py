"""A SOLIDWORKS PDM connection must reach the planner as tables AND readable files."""
import pytest

from app.ai.context.sections.tables_schema_section import FileScopeItem, TablesSchemaContext
from app.schemas.data_source_schema import DataSourceSummarySchema
from tests.unit.test_teamcenter_schema_context import _conn, _scopes


def test_pdm_keeps_its_tables_and_adds_one_file_scope():
    scopes, tables = _scopes(_conn(type_="solidworks_pdm"))
    assert [s.type for s in scopes] == ["solidworks_pdm"] and len(tables) == 2
    assert _scopes(_conn(type_="solidworks_pdm", include_documents=False))[0] == []


@pytest.mark.parametrize("mode", ["combined", "full"])
@pytest.mark.parametrize("per_user", [False, True])
def test_the_planner_is_told_what_the_vault_holds(per_user, mode):
    ds = TablesSchemaContext.DataSource(
        info=DataSourceSummarySchema(id="v", name="Vault", type="solidworks_pdm"), tables=[],
        file_scopes=[FileScopeItem(connection_id="c1", name="Vault", type="solidworks_pdm", base="https://pdm.example.com",
                                   index_mode="none", supports_search=True, per_user=per_user, enforces_scope=False)])
    ctx = TablesSchemaContext(data_sources=[ds])
    out = ctx.render_combined(top_k_per_ds=10, index_limit=200) if mode == "combined" else ctx.render("full")
    block = out[out.index('type="solidworks_pdm" kind='):] if 'type="solidworks_pdm" kind=' in out else out
    block = block[: block.index("</connection>")]
    assert 'kind="documents"' in out and "<index " not in block
    assert all(t in block for t in ("search_files", "list_files", "read_file", "SOLIDWORKS"))
    assert ("each signed-in user" in block) is per_user
