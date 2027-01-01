"""MCP monitoring and evals follow the existing agent grants."""
import pytest

from tests.e2e.rbac.test_diagnosis_explorer_scope import world  # noqa: F401 - pytest fixture
from tests.e2e.rbac.test_rbac_eval_tools_scope import tool_world  # noqa: F401 - pytest fixture
from tests.mocks.bow_mcp_client import BowMCPClient

EVAL_TOOLS = {'search_evals', 'list_eval_suites', 'create_eval', 'edit_eval', 'run_eval',
              'stop_eval_run', 'get_eval_runs', 'get_eval_run'}


def client(test_client, w, actor):
    return BowMCPClient(test_client, bearer=w[actor]['token'], org_id=w['org_id'])


@pytest.mark.parametrize('actor,allowed', [('admin', True), ('manager_b', True), ('member', False)])
def test_mcp_discovers_monitoring_by_authority_in_chat(world, test_client, actor, allowed):
    c = client(test_client, world, actor)
    report = c.call('create_report', {'title': 'Monitoring from MCP'})
    assert report.ok, report.summary()
    result = c.call('get_context', {'report_id': report.payload['report_id'], 'patterns': ['bow\\.']})
    assert result.ok, result.summary()
    tables = {t['name'] for s in result.payload['data_sources'] if s['id'] == 'builtin:bow' for t in s['tables']}
    assert ('bow.runs' in tables) is allowed
    assert ('bow.tool_calls' in tables) is allowed


def test_mcp_eval_catalog_and_search_use_agent_authority(tool_world, test_client, invite_user_to_org):
    w = tool_world
    w['member'] = invite_user_to_org(org_id=w['org_id'], admin_token=w['admin']['token'])
    for actor, allowed in [('admin', True), ('mgr_a', True), ('member', False)]:
        c = client(test_client, w, actor)
        assert EVAL_TOOLS.issubset(c.tool_names()) is allowed
        result = c.call('search_evals', {'status': 'all', 'limit': 50})
        assert result.ok is allowed, result.summary()
        if actor == 'mgr_a':
            assert {item['id'] for item in result.payload['items']} == {w['case_a']}


@pytest.mark.parametrize('dataset', ['runs', 'tool_calls'])
@pytest.mark.parametrize('actor,allowed', [('admin', True), ('manager_b', True), ('member', False)])
def test_mcp_create_data_queries_only_authorized_history(
    world, test_client, monkeypatch, create_llm_provider_and_models, actor, allowed, dataset,
):
    from app.ai.llm import LLM
    from app.ai.llm.types import TextDeltaEvent

    # Stub only the LLM boundary: real context, code execution, source queries,
    # authorization, snapshot protection, and artifact persistence all run.
    monkeypatch.setenv('OPENAI_API_KEY_TEST', 'test-provider-key')
    create_llm_provider_and_models(user_token=world['admin']['token'], org_id=world['org_id'])
    request = {'dataset': dataset, 'columns': ['run_id'], 'time_range': {'relative': '7d'}}
    code = 'def generate_df(ds_clients, excel_files):\n    return ds_clients["bow"].execute_query(' + repr(request) + ')\n'

    async def scripted_llm(self, *args, **kwargs):
        yield TextDeltaEvent(text=code)
    monkeypatch.setattr(LLM, 'inference_stream_v2', scripted_llm)

    c = client(test_client, world, actor)
    report = c.call('create_report', {'title': 'History query'})
    assert report.ok, report.summary()
    result = c.call('create_data', {
        'report_id': report.payload['report_id'],
        'prompt': f'Show recent {dataset} for the last 7 days',
        'tables': [{'data_source_id': 'builtin:bow', 'tables': [f'bow.{dataset}']}],
    })
    assert result.ok is allowed, result.summary()
    if allowed:
        rows = result.payload['data_preview']['rows']
        # Preview rows are serialized by the regular data-table formatter.
        actual = {row['run_id'] for row in rows}
        expected = (set(world['ids']['b']) if actor == 'manager_b'
                    else {rid for ids in world['ids'].values() for rid in ids})
        if dataset == 'tool_calls':
            expected -= {world['ids']['b'][1]}  # this successful run made no calls
        assert actual == expected
        assert result.payload['query_id']
        assert result.payload['visualization_id']


def test_mcp_eval_authoring_preserves_all_target_authority(tool_world, test_client):
    w = tool_world
    c = client(test_client, w, 'mgr_a')
    for targets, allowed in [([w['ds_a']['id']], True), ([w['ds_b']['id']], False),
                             ([w['ds_a']['id'], w['ds_b']['id']], False), ([], False)]:
        result = c.call('create_eval', {
            'name': 'MCP permission contract', 'prompt': {'content': 'List recent orders'},
            'expectations': {'rules': []}, 'data_source_ids': targets,
        })
        assert result.ok is allowed, result.summary()
        if allowed:
            case_id = result.payload['case_id']
            edited = c.call('edit_eval', {'case_id': case_id, 'name': 'Updated MCP case'})
            assert edited.ok, edited.summary()
    for key in ('case_b', 'case_ab', 'case_global'):
        edited = c.call('edit_eval', {'case_id': w[key], 'name': 'Unauthorized edit'})
        assert edited.refused, edited.summary()
        run = c.call('run_eval', {'case_ids': [w[key]]})
        assert run.refused, run.summary()
    history = c.call('get_eval_runs', {})
    assert history.ok, history.summary()


def test_mcp_lists_eval_suites_with_only_the_cases_the_caller_may_see(tool_world, test_client):
    w = tool_world
    cases = {}
    for actor in ('admin', 'mgr_a'):
        listed = client(test_client, w, actor).call('list_eval_suites', {})
        assert listed.ok, listed.summary()
        cases[actor] = sum(s['case_count'] for s in listed.payload['items'])
    assert cases['admin'] == 4  # case_a, case_b, case_ab, case_global
    assert cases['mgr_a'] == 1  # case_a


def test_mcp_eval_schemas_accept_what_they_advertise(tool_world, test_client):
    """The schemas are written for MCP; the in-app models validate the call."""
    w = tool_world
    c = client(test_client, w, 'mgr_a')
    expectations = {'rules': [
        {'type': 'tool.calls', 'tool': 'create_data', 'min_calls': 1, 'max_calls': 3},
        {'type': 'judge', 'prompt': 'One number: the count of orders. Reject a list.'},
        {'type': 'ordering', 'sequence': [{'tool_or_bind': 'create_data'}, {'tool_or_bind': 'create_artifact'}]},
    ]}
    offered = {t['name']: t['inputSchema']['properties'] for t in c.list_tools()}
    create = {'name': 'Orders', 'prompt': {'content': 'How many orders?', 'mode': 'chat'}, 'tags': ['smoke'],
              'expectations': expectations, 'data_source_ids': [w['ds_a']['id']], 'status': 'draft'}
    assert set(create) <= set(offered['create_eval'])
    made = c.call('create_eval', create)
    assert made.ok and made.payload['status'] == 'draft', made.summary()
    edit = {'case_id': made.payload['case_id'], 'status': 'active', 'expectations': expectations, 'tags': []}
    assert set(edit) <= set(offered['edit_eval'])
    edited = c.call('edit_eval', edit)
    assert edited.ok and edited.payload['status'] == 'active', edited.summary()


def test_mcp_eval_runs_preserve_read_stop_and_dedup_authority(
    tool_world, test_client, monkeypatch, create_llm_provider_and_models,
):
    w = tool_world
    monkeypatch.setenv("OPENAI_API_KEY_TEST", "test-provider-key")
    # Four runs are open at once below; how many an org may have is not the point.
    monkeypatch.setattr("app.services.test_run_service.DEFAULT_MAX_CONCURRENT_EVAL_RUNS", 4)
    create_llm_provider_and_models(user_token=w["admin"]["token"], org_id=w["org_id"])
    admin_headers = {'Authorization': f"Bearer {w['admin']['token']}", 'X-Organization-Id': w['org_id']}
    mgr_a_headers = {'Authorization': f"Bearer {w['mgr_a']['token']}", 'X-Organization-Id': w['org_id']}
    runs = {}
    for key in ('case_a', 'case_b', 'case_ab', 'case_global'):
        # The REST API creates pending runs without opening an execution stream.
        # This also exercises MCP run_eval's existing-run deduplication contract,
        # which adopts only the caller's own run (21717b7ba), so mgr_a requests
        # the case_a run; the admin requests the runs mgr_a must not reach.
        headers = mgr_a_headers if key == 'case_a' else admin_headers
        created = test_client.post('/api/tests/runs', json={'case_ids': [w[key]]}, headers=headers)
        assert created.status_code == 200, created.text
        runs[key] = created.json()['id']
    c = client(test_client, w, 'mgr_a')
    listed = c.call('get_eval_runs', {'limit': 50})
    assert listed.ok, listed.summary()
    assert {run['run_id'] for run in listed.payload['items']} == {runs['case_a']}
    for key, run_id in runs.items():
        allowed = key == 'case_a'
        detail = c.call('get_eval_run', {'run_id': run_id, 'include_transcript': True})
        assert detail.ok is allowed, detail.summary()
        if allowed:
            started = c.call('run_eval', {'case_ids': [w[key]], 'wait_s': 0})
            assert started.ok, started.summary()
            assert started.payload['run_id'] == run_id
            assert started.payload['detached']
        stopped = c.call('stop_eval_run', {'run_id': run_id})
        assert stopped.ok is allowed, stopped.summary()
    detail = c.call('get_eval_run', {'run_id': runs['case_a']})
    assert detail.ok, detail.summary()
    assert detail.payload['status'] == 'stopped'
