"""Unit: the organization's branding as one line of a dashboard's code.

The promises: nothing is added unless the organization asked; what is added
is the first statement of the page's script and nothing else changes; a page
that speaks for itself is left alone; and a rebuild keeps what the page had.
"""
import json

import pytest

from app.services import artifact_brand as ab

ORG = "c81c2b69-fdf7-4ed9-a945-4f23161a0b76"
UI_PAGE = """<script type="text/babel">
setTheme("slate")
function App(){ return <UI.Dashboard title="Revenue"/> }
ReactDOM.createRoot(document.getElementById('root')).render(<App/>)
</script>"""
OLDER_PAGE = """<div id="note"></div>
<script type='text/babel' data-presets="react">
setTheme("ledger")
function App(){ return <PageHeader title="Revenue"/> }
ReactDOM.createRoot(document.getElementById('root')).render(<App/>)
</script>"""
# Not a page the runtime executes: there is no script for the line to live in.
MARKUP_ONLY = "<section><h1>Slides</h1><script>console.log(1)</script></section>"


def _config(**theme):
    return {"theme": theme, "general": {"icon_key": f"{ORG}-abc.png"}}


def test_nothing_is_applied_unless_the_organization_turned_it_on():
    assert ab.brand_for_artifacts({}, ORG, has_logo=True) is None
    assert ab.brand_for_artifacts(None, ORG, has_logo=True) is None
    off = _config(mode="dark", accent="#c9a46b", background="#0b0b0d", font="heebo")
    assert ab.brand_for_artifacts(off, ORG, has_logo=True) is None


def test_the_brand_carries_what_the_theme_sets_and_nothing_else():
    brand = ab.brand_for_artifacts(
        _config(apply_to_artifacts=True, mode="dark", accent="#c9a46b", background="#0b0b0d",
                font="heebo", heading_font="frank-ruhl-libre", radius="round", tagline="Acme"),
        ORG, has_logo=True,
    )
    assert brand == {"accent": "#c9a46b", "mode": "dark", "background": "#0b0b0d", "radius": "round",
                     "font": "heebo", "headingFont": "frank-ruhl-libre", "org": ORG}
    # Defaults are not restated: a "system" appearance or default corners say nothing.
    assert ab.brand_for_artifacts(_config(apply_to_artifacts=True, accent="#224466"), ORG) == {"accent": "#224466"}


def test_a_switch_with_nothing_to_carry_adds_no_line():
    assert ab.brand_for_artifacts(_config(apply_to_artifacts=True), ORG, has_logo=False) is None
    # A logo alone is something to carry.
    assert ab.brand_for_artifacts(_config(apply_to_artifacts=True), ORG, has_logo=True) == {"org": ORG}


def test_a_page_colour_outside_the_dark_appearance_is_not_carried():
    brand = ab.brand_for_artifacts(_config(apply_to_artifacts=True, mode="light", accent="#224466", background="#0b0b0d"), ORG)
    assert "background" not in brand and brand["mode"] == "light"


@pytest.mark.parametrize("page", [UI_PAGE, OLDER_PAGE])
def test_the_line_becomes_the_first_statement_and_the_rest_is_untouched(page):
    call = ab.brand_call({"accent": "#c9a46b", "mode": "dark", "org": ORG})
    branded = ab.with_brand(page, call)
    assert branded != page
    # Removing the one line gives back the page exactly.
    assert branded.replace(call + "\n", "", 1) == page
    # It runs before setTheme.
    assert branded.index("setBrand(") < branded.index("setTheme(")
    # And it is read back as written.
    assert ab.existing_brand_call(branded) == call
    assert ab.brand_org_id(branded) == ORG
    # Doing it twice changes nothing.
    assert ab.with_brand(branded, call) == branded


@pytest.mark.parametrize("own", ["setBrand(null)", 'setBrand({"accent":"#000000"})', "setBrand( null )"])
def test_a_page_that_calls_set_brand_itself_is_left_alone(own):
    page = UI_PAGE.replace('setTheme("slate")', own + '\nsetTheme("slate")')
    assert own in page
    assert ab.with_brand(page, ab.brand_call({"accent": "#c9a46b"})) == page


def test_markup_with_no_page_script_is_left_alone():
    call = ab.brand_call({"accent": "#c9a46b"})
    assert ab.with_brand(MARKUP_ONLY, call) == MARKUP_ONLY
    assert ab.with_brand("function App(){}", call) == "function App(){}"


def test_no_brand_means_no_change():
    assert ab.with_brand(UI_PAGE, None) == UI_PAGE
    assert ab.with_brand("", ab.brand_call({"accent": "#c9a46b"})) == ""
    assert ab.existing_brand_call(UI_PAGE) is None
    assert ab.brand_org_id(UI_PAGE) is None


def test_a_rebuild_keeps_the_line_the_page_had():
    old_call = ab.brand_call({"accent": "#111111", "mode": "light"})
    previous = ab.with_brand(UI_PAGE, old_call)
    rebuilt = UI_PAGE.replace("Revenue", "Revenue by region")
    # The organization has since rebranded; the dashboard keeps what it had.
    carried = ab.with_brand(rebuilt, ab.existing_brand_call(previous))
    assert ab.existing_brand_call(carried) == old_call
    # And a dashboard that never had one does not acquire one on rebuild.
    assert ab.with_brand(rebuilt, ab.existing_brand_call(UI_PAGE)) == rebuilt


def test_the_line_is_plain_json_that_cannot_close_its_script():
    call = ab.brand_call({"accent": "#c9a46b", "org": ORG})
    assert "\n" not in call and "</" not in call
    assert json.loads(call[len("setBrand("):-1]) == {"accent": "#c9a46b", "org": ORG}


@pytest.mark.parametrize("org", ["", "../../etc", "x" * 100, "<script>", None])
def test_only_a_well_formed_organization_id_is_named(org):
    brand = ab.brand_for_artifacts(_config(apply_to_artifacts=True, accent="#224466"), org, has_logo=True)
    assert "org" not in brand


def test_the_author_is_told_what_the_brand_decides():
    text = ab.brand_prompt({"accent": "#c9a46b", "mode": "dark", "font": "heebo", "org": ORG})
    assert "#c9a46b" in text and "dark" in text
    assert "setBrand" in text and "OrgLogo" in text
    # ...and how to turn it down when the user asks for another look entirely.
    assert "setBrand(null)" in text
    # Without a logo, nothing is said about one.
    assert "OrgLogo" not in ab.brand_prompt({"accent": "#c9a46b"})


# --- what the create tool stores ---------------------------------------------

def test_a_new_page_is_stamped_and_a_rebuild_keeps_what_it_replaces():
    brand = {"accent": "#c9a46b", "mode": "dark"}
    other = {"accent": "#0f766e", "mode": "light"}
    new = ab.stamp(UI_PAGE, prior_code=None, brand=brand)
    assert new.split("\n")[1] == ab.brand_call(brand)
    # No branding in force: a new page is stored as written.
    assert ab.stamp(UI_PAGE, prior_code=None, brand=None) == UI_PAGE
    # A rebuild of a branded page keeps ITS line, not today's brand...
    rebuilt = ab.stamp(UI_PAGE, prior_code=new, brand=other)
    assert rebuilt.split("\n")[1] == ab.brand_call(brand)
    # ...and a rebuild of an unbranded page stays unbranded, flag on or not.
    assert ab.stamp(UI_PAGE, prior_code=UI_PAGE, brand=other) == UI_PAGE
    # A page that turned the brand down keeps turning it down.
    declined = UI_PAGE.replace('<script type="text/babel">', '<script type="text/babel">\nsetBrand(null)', 1)
    assert "setBrand(null)" in ab.stamp(UI_PAGE, prior_code=declined, brand=other)
    assert ab.stamp(declined, prior_code=None, brand=brand) == declined


# --- the workspace's own look is not a dashboard --------------------------------

def test_an_admin_is_pointed_at_the_branding_tool_for_the_workspace_itself():
    alone = ab.workspace_branding_note(False)
    after_dashboards = ab.workspace_branding_note(True)
    for text in (alone, after_dashboards):
        assert "`update_branding`" in text and "search_tools" in text
        assert "Do not build or restyle a dashboard" in text
    # Said after the dashboard note, it has to draw the line between the two.
    assert "The above is about dashboards." in after_dashboards
    assert "The above" not in alone
