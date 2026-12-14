"""A <UI.Panel viz={…}> with nothing inside it is a contract error.

A Panel draws its title and its children only: its viz prop tags the card and
draws nothing. A page of such panels rendered empty cards with no render
error, so it passed validation and the user saw an empty dashboard. The check
names the empty panels and how to fill them; correct panels, panels without a
viz and, on an edit, the empty panels the page already had are never flagged.
"""
import sys
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.ai.tools.implementations._artifact_refs import empty_panel_errors  # noqa: E402
from app.ai.agents.planner import artifact_ui_reference  # noqa: E402

EMPTY_PAGE = """function App(){
  const top = vizById("d3269a4a-3baf-46c5-8b47-b77a830e01cc");
  return (<UI.Dashboard title="Revenue">
    <UI.Grid cols={2} gap={4}>
      <UI.Panel title="Top tracks" viz={top} variant="card" />
      <UI.Panel title={"By country"} viz={top} onClick={() => a > b}>
      </UI.Panel>
    </UI.Grid>
  </UI.Dashboard>);
}"""


def test_empty_viz_panels_are_flagged_by_title():
    errs = empty_panel_errors(EMPTY_PAGE, {})
    assert len(errs) == 1
    assert '"Top tracks"' in errs[0] and '"By country"' in errs[0]
    assert "<RankChart" in errs[0]


@pytest.mark.parametrize("code", [
    '<UI.Panel title="A" viz={b}><RankChart viz={b} label="x" value="y"/></UI.Panel>',
    '<UI.Panel title="A" viz={b}>\n  <DataTable viz={b}/>\n</UI.Panel>',
    '<UI.Panel title="Notes"/>',
    '<UI.Panel title="Notes"></UI.Panel>',
    '<UI.Metric label="Revenue" viz={b} value={1}/>',
])
def test_filled_panels_and_panels_without_viz_pass(code):
    assert empty_panel_errors(code, {}) == []


def test_an_edit_is_held_only_to_the_panels_it_adds():
    before = '<UI.Panel title="Old" viz={a}/>'
    assert empty_panel_errors(before + '<UI.Panel title="Fine" viz={b}><TrendChart viz={b}/></UI.Panel>', {}, previous_code=before) == []
    errs = empty_panel_errors(before + '<UI.Panel title="New" viz={b}/>', {}, previous_code=before)
    assert len(errs) == 1 and '"New"' in errs[0] and '"Old"' not in errs[0]


def test_the_reference_examples_pass_the_check():
    source = Path(artifact_ui_reference.__file__).read_text()
    assert "<UI.Panel" in source
    assert empty_panel_errors(source, {}) == []
