"""Which saved entities the planner gets to see for a turn.

- Discovery runs against the agents in play (the run's resolved agents),
  so an Auto report — no attachments — still surfaces the entities saved on
  the agents it executes against.
- A wording that shares no word with any title/description ("rock albums"
  vs "Albums by Genre" once "albums" is gone, or a follow-up like "why not
  the saved query?") falls back to the most recent entities on those agents
  instead of hiding them.
- Entities on agents outside the run never appear.
- Keywords come from any script: a Hebrew or Arabic ask finds a saved query
  that shares a word with it, however many newer ones sit on the agent.
- Keyword matches rank first; the remaining slots are still filled with the
  most recent entities, so a partial match never hides the rest. Those
  fillers are listed without their stored rows.
- Each word of the ask counts once: a Hebrew word with a glued prefix does
  not outscore a saved query that matches more words of the ask.

Run:
    cd backend && uv run pytest tests/e2e/test_entity_context_discovery.py -v
"""
import asyncio
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.dependencies import async_session_maker
from app.models.organization import Organization
from app.models.report import Report
from app.models.user import User
from app.ai.context.builders.entity_context_builder import EntityContextBuilder
from tests.fixtures.http import auth_headers as _hdr


CODE = "def generate_df(ds_clients, excel_files, params):\n    import pandas as pd\n    return pd.DataFrame({'a': [1]})\n"


def _entity(test_client, token, org_id, title, ds_ids, description=None, data=None):
    resp = test_client.post(
        "/api/entities/global",
        json={"type": "model", "title": title, "slug": f"q-{uuid.uuid4().hex[:10]}",
              "description": description, "code": CODE, "data": data or {}, "status": "published",
              "parameters": [{"name": "genre", "type": "string", "source": "input", "default": None, "required": False}],
              "data_source_ids": ds_ids},
        headers=_hdr(token, org_id),
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _section(org_id, user_id, report_id, text, data_source_ids=None, top_k=5):
    async with async_session_maker() as db:
        org = await db.get(Organization, org_id)
        user = await db.get(User, user_id)
        report = None
        if report_id:
            report = (await db.execute(
                select(Report).options(selectinload(Report.data_sources)).where(Report.id == report_id)
            )).scalars().first()
        return await EntityContextBuilder(db, org, report, user=user).build_for_turn(
            top_k=top_k, require_source_assoc=True, user_text=text, data_source_ids=data_source_ids,
        )


async def _titles(org_id, user_id, report_id, text, data_source_ids=None, top_k=5):
    section = await _section(org_id, user_id, report_id, text, data_source_ids, top_k)
    return [i.title for i in (section.items if section else [])]


@pytest.fixture
def world(test_client, create_user, login_user, whoami, create_data_source, dynamic_sqlite_db, create_report):
    user = create_user()
    token = login_user(user["email"], user["password"])
    info = whoami(token)
    org_id = info["organizations"][0]["id"]
    admin = {"token": token, "user_id": info["id"]}

    def agent(name):
        return create_data_source(name=name, type="sqlite", config={"database": dynamic_sqlite_db},
                                  credentials={}, user_token=token, org_id=org_id)

    music = agent(f"music_{uuid.uuid4().hex[:4]}")
    other = agent(f"other_{uuid.uuid4().hex[:4]}")
    albums = _entity(test_client, token, org_id, "Albums by Genre", [music["id"]])
    _entity(test_client, token, org_id, "Payroll by Department", [other["id"]])
    attached = create_report(title="attached", user_token=token, org_id=org_id, data_sources=[music["id"]])
    auto = create_report(title="auto", user_token=token, org_id=org_id, data_sources=[])
    return {"admin": admin, "org_id": org_id, "music": music, "other": other, "albums": albums,
            "attached": attached["id"], "auto": auto["id"]}


@pytest.mark.e2e
def test_keyword_match_surfaces_the_entity_on_an_attached_report(world):
    titles = asyncio.run(_titles(world["org_id"], world["admin"]["user_id"], world["attached"], "show me all rock albums"))
    assert titles == ["Albums by Genre"]


@pytest.mark.e2e
def test_auto_report_discovers_entities_on_the_runs_agents(world):
    """No attachments on the report, but the run resolves to the music agent."""
    with_run_agents = asyncio.run(_titles(
        world["org_id"], world["admin"]["user_id"], world["auto"], "show me all rock albums",
        data_source_ids=[world["music"]["id"]],
    ))
    assert with_run_agents == ["Albums by Genre"]
    without = asyncio.run(_titles(world["org_id"], world["admin"]["user_id"], world["auto"], "show me all rock albums"))
    assert without == [], "no agents in play means no entities, never the whole org"


@pytest.mark.e2e
@pytest.mark.parametrize("text", ["which rock records do we have?", "why didnt u use the saved query?"])
def test_no_keyword_overlap_falls_back_to_recent_entities_on_those_agents(world, text):
    titles = asyncio.run(_titles(world["org_id"], world["admin"]["user_id"], world["attached"], text))
    assert titles == ["Albums by Genre"], "the planner must at least see what exists on its agents"


@pytest.mark.e2e
def test_entities_on_agents_outside_the_run_never_appear(world):
    titles = asyncio.run(_titles(world["org_id"], world["admin"]["user_id"], world["attached"], "payroll by department"))
    assert "Payroll by Department" not in titles


@pytest.mark.e2e
def test_discovered_entities_carry_their_declared_parameters(world):
    """An entity reaches the planner with the values it accepts.

    Without them the reader cannot tell a parameterized saved query from a
    fixed one, and asks for a rebuild instead of passing values.
    """
    section = asyncio.run(_section(
        world["org_id"], world["admin"]["user_id"], world["attached"], "show me all rock albums",
    ))
    item = next(i for i in section.items if i.title == "Albums by Genre")
    assert [p["name"] for p in (item.parameters or [])] == ["genre"]
    assert '<param name="genre"' in section.render()


def _fillers(test_client, world, n):
    """``n`` saved queries on the music agent, newer than anything created before."""
    for i in range(n):
        _entity(test_client, world["admin"]["token"], world["org_id"],
                f"Filler report {i} {uuid.uuid4().hex[:4]}", [world["music"]["id"]])


@pytest.mark.e2e
@pytest.mark.parametrize("title,text", [
    ("העברות בינלאומיות - דוח יומי", "כמה העברות יצאו לספקים השבוע"),
    # One-letter prefixes glued on: "ההעברות" must still find "העברות".
    ("העברות בינלאומיות - דוח יומי", "מה המצב היום עם ההעברות?"),
    ("دفعات الموردين الشهرية", "كم دفعات تمت هذا الأسبوع"),
])
def test_non_latin_ask_finds_the_matching_saved_query_behind_newer_ones(test_client, world, title, text):
    """The match is older than ``top_k`` other entities on the same agent, so
    only a keyword hit (not the recency fallback) can surface it."""
    _entity(test_client, world["admin"]["token"], world["org_id"], title, [world["music"]["id"]])
    _fillers(test_client, world, 6)
    titles = asyncio.run(_titles(world["org_id"], world["admin"]["user_id"], world["attached"], text, top_k=5))
    assert title in titles
    assert len(titles) == 5


@pytest.mark.e2e
def test_keyword_matches_rank_first_and_recent_entities_fill_the_rest(test_client, world):
    _fillers(test_client, world, 3)
    titles = asyncio.run(_titles(world["org_id"], world["admin"]["user_id"], world["attached"],
                                 "show me all rock albums", top_k=10))
    assert titles[0] == "Albums by Genre"
    assert len(titles) == 4, "every entity on the agent fits within top_k, so none is hidden"


ROWS = {"rows": [{"a": 1}], "columns": [{"field": "a", "headerName": "a"}]}


@pytest.mark.e2e
def test_fillers_are_listed_without_their_stored_rows(test_client, world):
    token, org_id, music = world["admin"]["token"], world["org_id"], [world["music"]["id"]]
    match = _entity(test_client, token, org_id, f"Payments ledger {uuid.uuid4().hex[:4]}", music, data=ROWS)
    filler = _entity(test_client, token, org_id, f"Inventory {uuid.uuid4().hex[:4]}", music, data=ROWS)
    section = asyncio.run(_section(org_id, world["admin"]["user_id"], world["attached"],
                                   "show the payments ledger", top_k=10))
    by_title = {i.title: i for i in section.items}
    assert by_title[match["title"]].data, "the matched saved query carries its rows"
    assert filler["title"] in by_title, "the filler is still offered"
    assert not by_title[filler["title"]].data, "a filler's rows stay out of the prompt"


@pytest.mark.e2e
def test_each_word_of_the_ask_scores_once(test_client, world):
    """A prefixed Hebrew word expands to its bare forms; together they are one
    word, so a saved query matching two words of the ask ranks above one
    matching only the prefixed word."""
    token, org_id, music = world["admin"]["token"], world["org_id"], [world["music"]["id"]]
    _entity(test_client, token, org_id, "העברות יומיות", music)
    _entity(test_client, token, org_id, "supplier monthly summary", music)
    titles = asyncio.run(_titles(org_id, world["admin"]["user_id"], world["attached"],
                                 "ההעברות supplier monthly", top_k=1))
    assert titles == ["supplier monthly summary"]
