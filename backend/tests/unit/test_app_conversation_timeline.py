from app.services.artifact_conversations import _Translator, timeline
from app.services.artifact_conversation_results import Redaction


def test_timeline_orders_text_and_tools_and_preserves_identity():
    blocks = [
        {'id':'end','block_index':8,'content':'Answer'},
        {'id':'tool','block_index':3,'tool_execution':{'tool_name':'execute_mcp','arguments_json':{'tool_name':'get_file_contents'},'status':'error'}},
        {'id':'start','block_index':1,'content':'Looking'},
    ]
    out = timeline(blocks, Redaction(None, True))
    assert [b['id'] for b in out] == ['start','tool','end']
    assert out[1]['title'] == 'Get file contents'
    assert out[1]['status'] == 'error'


def test_timeline_titles_fail_closed_and_prefer_authored_labels():
    blocks = [{'id':'tool','tool_execution':{'tool_name':'execute_mcp','status':'error','error_message':'Private error','arguments_json':{'title':'Private title','tool_name':'search_code'}}}]
    assert timeline(blocks, Redaction(None, False))[0]['title'] is None
    assert timeline(blocks, Redaction(lambda x:x.replace('Private','Masked'), True))[0]['title'] == 'Masked title'


def test_tool_errors_are_redacted_and_bounded():
    blocks=[{'id':'error','tool_execution':{'tool_name':'read_file','status':'error','error_message':'Secret ' * 1000}}]
    assert timeline(blocks,Redaction(None,False))[0]['detail'] is None
    shown=timeline(blocks,Redaction(lambda s:s.replace('Secret','Hidden'),True))[0]['detail']
    assert 'Secret' not in shown
    assert len(shown)<=500


def _quiet_check(checks=()):
    return {'id': 'check', 'block_index': 1, 'status': 'completed', 'tool_execution': {
        'tool_name': 'decision', 'status': 'success', 'result_json': {'decision': 'custom', 'checks': list(checks)}}}


def test_a_check_the_viewer_may_not_see_leaves_no_step():
    answer = {'id': 'answer', 'block_index': 2, 'content': 'Not that.'}
    assert [b['id'] for b in timeline([_quiet_check(), answer], Redaction(None, True))] == ['answer']
    shown = timeline([_quiet_check([{'question': 'Is it urgent?'}]), answer], Redaction(None, True))
    assert [b['id'] for b in shown] == ['check', 'answer']


def _stream(*frames):
    out = _Translator(1.0)
    return [op for event, data in frames for op in out.on_event({'event': event, 'data': data}, 0.0)]


def test_an_answer_that_was_never_streamed_is_sent_whole_once():
    """A blocked message is answered with a fixed text: no tokens, only the finished block."""
    running = {'id': 'b1', 'status': 'in_progress', 'content': None}
    done = {'id': 'b1', 'status': 'completed', 'content': 'Not that.'}
    ops = _stream(('block.upsert', {'block': _quiet_check()}), ('block.upsert', {'block': running}),
                  ('block.upsert', {'block': done}), ('block.upsert', {'block': done}))
    assert ops == [{'type': 'text', 'block': 'b1', 'text': 'Not that.'}]


def test_a_streamed_answer_is_not_sent_again_by_its_finished_block():
    ops = _stream(('block.delta.token', {'block_id': 'b1', 'field': 'content', 'token': 'Hi'}),
                  ('block.upsert', {'block': {'id': 'b1', 'status': 'completed', 'content': 'Hi'}}))
    assert ops == [{'type': 'text_delta', 'block': 'b1', 'text': 'Hi'}]
