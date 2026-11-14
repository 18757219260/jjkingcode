"""Owned, durable user input through native runs and public Web interfaces."""
import base64
import copy
import hashlib
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from sqlalchemy import event

from jjkingcode.core import agent
from jjkingcode.tools import registry as tool_registry
from jjkingcode.tools import execute_tool
from test_fastapi_web import hello, new_session, register, web_app


FORM = {'version': 1, 'title': '表格检查参数', 'fields': [
    {'name': 'start_date', 'label': '开始日期', 'type': 'date', 'required': True},
    {'name': 'end_date', 'label': '结束日期', 'type': 'date', 'required': True},
    {'name': 'make_report', 'label': '生成报告', 'type': 'checkbox', 'default': False},
], 'rules': [{'type': 'date_range', 'start': 'start_date', 'end': 'end_date', 'max_days': 180}]}


def completed(client, rid):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        response = client.get(f'/api/runs/{rid}')
        assert response.status_code == 200, response.text
        value = response.json()
        if value['status'] in {'completed', 'failed', 'cancelled', 'interrupted'}:
            return value
        time.sleep(.01)
    raise AssertionError('native run did not terminate')


def snapshot(client, sid):
    with client.websocket_connect('/ws', headers={'Origin': 'http://testserver'}) as socket:
        socket.send_json(hello(client, sid))
        value = socket.receive_json()
        assert value['type'] == 'ui_snapshot', value
        return value['data']


def requested_form(client, headers, sid, monkeypatch, form=FORM):
    calls = []

    def stream(**kwargs):
        calls.append(copy.deepcopy(kwargs['messages']))
        tools = [] if len(calls) > 1 else [{'id': 'ask-fixture', 'name': 'AskUserQuestion', 'input': {
            'question': '请补充必要参数。', 'form': form}}]
        yield agent.AssistantTurn(text='继续。' if not tools else '', tool_calls=tools, in_tokens=1, out_tokens=1)

    monkeypatch.setattr(agent, 'stream', stream)
    response = client.post('/api/prompt', headers=headers,
        json={'session_id': sid, 'prompt': '先核对参数。', 'request_key': 'request-form-fixture'})
    assert response.status_code == 200, response.text
    assert completed(client, response.json()['run_id'])['status'] == 'completed'
    return snapshot(client, sid)['user_interactions'][0], calls


def response_body(interaction, **changes):
    return {'action': 'submit', 'version': 1, 'schema_sha256': interaction['schema_sha256'],
            'request_key': 'form-response-fixture',
            'values': {'start_date': '2026-10-01', 'end_date': '2026-10-22', 'make_report': False}, **changes}


def test_multiselect_rejects_over_limit_without_consuming_then_continues_with_values(web_app, monkeypatch):
    client, _, _ = web_app
    _, headers = register(client)
    sid = new_session(client, headers)
    form = {'version': 1, 'title': '选择演示样例', 'fields': [
        {'name': 'samples', 'label': '样例', 'type': 'multiselect', 'required': True,
         'min_selected': 1, 'max_selected': 2,
         'options': [{'label': '样例 A', 'value': 'sample_a'},
                     {'label': '样例 B', 'value': 'sample_b'},
                     {'label': '样例 C', 'value': 'sample_c'}]},
    ]}
    interaction, calls = requested_form(client, headers, sid, monkeypatch, form)
    path = f'/api/interactions/{interaction["interaction_id"]}'
    before = {row['id'] for row in client.get('/api/runs').json()['runs']}
    for values in ({'samples': ['sample_a', 'sample_b', 'sample_c']},
                   {'samples': ['sample_a', 'sample_a']}, {'samples': ['unknown']},
                   {'samples': 'sample_a'}, {'samples': [True]}, {'samples': []}, {}):
        invalid = client.post(path + '/responses', headers=headers,
            json=response_body(interaction, values=values))
        assert invalid.status_code == 400, invalid.text
        assert client.get(path).json()['status'] == 'pending'
        assert {row['id'] for row in client.get('/api/runs').json()['runs']} == before
        assert len(calls) == 1

    selected = ['sample_b', 'sample_a']
    body = response_body(interaction, values={'samples': selected})
    accepted = client.post(path + '/responses', headers=headers, json=body)
    assert accepted.status_code == 200, accepted.text
    rid = accepted.json()['response_run_id']
    assert completed(client, rid)['status'] == 'completed'
    detail = client.get(path).json()
    assert detail['values'] == {'samples': selected}
    assert detail['response_run_id'] == rid
    assert len(calls) == 2
    assert '"samples": ["sample_b", "sample_a"]' in calls[-1][-1]['content']
    repeated = client.post(path + '/responses', headers=headers, json=body)
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()['response_run_id'] == rid
    assert len(calls) == 2


def test_confirmation_form_preserves_custom_submit_label_and_decision(web_app, monkeypatch):
    client, _, _ = web_app
    _, headers = register(client)
    sid = new_session(client, headers)
    form = {'version': 1, 'title': '确认执行', 'description': '本地界面演示',
            'submit_label': '确认我的选择', 'fields': [
                {'name': 'decision', 'label': '处理方式', 'type': 'radio', 'required': True,
                 'options': [{'label': '继续', 'value': 'yes'}, {'label': '返回修改', 'value': 'no'}]},
            ]}
    interaction, calls = requested_form(client, headers, sid, monkeypatch, form)
    assert interaction['form']['submit_label'] == '确认我的选择'
    path = f'/api/interactions/{interaction["interaction_id"]}'
    accepted = client.post(path + '/responses', headers=headers,
        json=response_body(interaction, values={'decision': 'no'}))
    assert accepted.status_code == 200, accepted.text
    assert completed(client, accepted.json()['response_run_id'])['status'] == 'completed'
    assert client.get(path).json()['values'] == {'decision': 'no'}
    assert len(calls) == 2


def test_batch_publication_survives_history_projection_and_downloads_real_bytes(web_app, monkeypatch):
    client, _, _ = web_app
    _, headers = register(client)
    sid = new_session(client, headers)
    configured = client.patch('/api/config', headers=headers,
        json={'session_id': sid, 'config': {'permission_mode': 'accept-all'}})
    assert configured.status_code == 200, configured.text
    params = {'title': '选择成果', 'items': [
        {'file_path': 'selection.csv', 'title': '选择结果', 'group': '数据', 'actions': ['download']},
        {'file_path': 'summary.md', 'title': '说明', 'group': '报告', 'actions': ['preview', 'download']},
    ]}
    calls = []

    def stream(**kwargs):
        calls.append(kwargs)
        tools = [] if len(calls) > 1 else [
            {'id': 'write-selection', 'name': 'Write', 'input': {'file_path': 'selection.csv', 'content': 'item,value\nB,2\nA,1\n'}},
            {'id': 'write-summary', 'name': 'Write', 'input': {'file_path': 'summary.md', 'content': '# 演示说明\n'}},
            {'id': 'publish-selection', 'name': 'PublishArtifact', 'input': params},
        ]
        yield agent.AssistantTurn(text='成果就绪。' if not tools else '', tool_calls=tools, in_tokens=1, out_tokens=1)

    monkeypatch.setattr(agent, 'stream', stream)
    accepted = client.post('/api/prompt', headers=headers,
        json={'session_id': sid, 'prompt': '生成并交付本地演示文件。', 'request_key': 'batch-publication-history'})
    assert accepted.status_code == 200, accepted.text
    assert completed(client, accepted.json()['run_id'])['status'] == 'completed'
    data = snapshot(client, sid)
    publication = next(call for message in data['messages'] for call in message.get('tool_calls', [])
                       if call['name'] == 'PublishArtifact')
    assert publication['inputs'] == params
    result = json.loads(publication['result'])
    assert result['status'] == 'published' and len(result['artifacts']) == 2
    assert len(publication['result']) <= 2000
    expected = [b'item,value\nB,2\nA,1\n', '# 演示说明\n'.encode()]
    for item in result['artifacts']:
        downloaded = client.get(f'/api/artifacts/{item["id"]}/download')
        assert downloaded.status_code == 200
        assert downloaded.content == expected[item['index']]
    history = client.get(f'/api/sessions/{sid}').json()['messages']
    restored = next(call for message in history for call in message.get('tool_calls', [])
                    if call['name'] == 'PublishArtifact')
    assert restored['inputs'] == params and restored['result'] == publication['result']


def test_boolean_is_not_an_interaction_protocol_version(web_app, monkeypatch):
    client, _, _ = web_app
    _, headers = register(client)
    sid = new_session(client, headers)
    interaction, calls = requested_form(client, headers, sid, monkeypatch)
    response = client.post(f'/api/interactions/{interaction["interaction_id"]}/responses', headers=headers,
                           json=response_body(interaction, version=True))
    assert response.status_code == 400, response.text
    assert client.get(f'/api/interactions/{interaction["interaction_id"]}').json()['status'] == 'pending'
    assert len(calls) == 1


def test_form_file_is_read_from_owned_workspace_and_frozen(web_app, monkeypatch):
    client, _, _ = web_app
    _, headers = register(client)
    sid = new_session(client, headers)
    content = json.dumps(FORM, ensure_ascii=False) + '\n'
    calls = []

    def stream(**kwargs):
        calls.append(kwargs)
        tools = [] if len(calls) > 1 else [
            {'id': 'write-form', 'name': 'Write', 'input': {'file_path': 'form.json', 'content': content}},
            {'id': 'ask-file', 'name': 'AskUserQuestion', 'input': {'question': '请填写日期。', 'form_file': 'form.json'}},
        ]
        yield agent.AssistantTurn(text='', tool_calls=tools, in_tokens=1, out_tokens=1)

    monkeypatch.setattr(agent, 'stream', stream)
    response = client.post('/api/prompt', headers=headers,
        json={'session_id': sid, 'prompt': '读取任务内声明。', 'request_key': 'read-form-file-request'})
    assert response.status_code == 200, response.text
    rid = response.json()['run_id']
    assert completed(client, rid)['status'] == 'completed'
    interactions = snapshot(client, sid)['user_interactions']
    assert len(interactions) == 1
    detail = client.get(f'/api/interactions/{interactions[0]["interaction_id"]}').json()
    assert detail['form']['title'] == FORM['title']
    assert detail['source_sha256'] == hashlib.sha256(content.encode()).hexdigest()
    saved = client.put(f'/api/runs/{rid}/file', headers=headers, json={'path': 'form.json',
        'text': json.dumps({**FORM, 'title': '后来修改的声明'}, ensure_ascii=False),
        'sha256': hashlib.sha256(content.encode()).hexdigest()})
    assert saved.status_code == 200, saved.text
    unchanged = client.get(f'/api/interactions/{interactions[0]["interaction_id"]}').json()
    assert unchanged['form']['title'] == FORM['title']
    assert unchanged['schema_sha256'] == detail['schema_sha256']
    assert len(calls) == 1


def test_retry_uses_original_submitted_values_without_consuming_form_again(web_app, monkeypatch):
    client, _, _ = web_app
    _, headers = register(client)
    sid = new_session(client, headers)
    interaction, calls = requested_form(client, headers, sid, monkeypatch)
    path = f'/api/interactions/{interaction["interaction_id"]}'
    response = client.post(path + '/responses', headers=headers, json=response_body(interaction))
    assert response.status_code == 200, response.text
    first = response.json()['response_run_id']
    completed(client, first)
    retry = client.post(f'/api/runs/{first}/retry', headers=headers, json={'request_key': 'retry-submitted-input'})
    assert retry.status_code == 200, retry.text
    second = retry.json()['run_id']
    assert second != first
    assert completed(client, second)['parent_run_id'] == first
    detail = client.get(path).json()
    assert detail['response_run_id'] == first
    assert detail['values'] == response_body(interaction)['values']
    assert len(calls) == 3
    assert '"make_report": false' in calls[-1][-1]['content']
    assert '2026-10-01' not in json.dumps(snapshot(client, sid)['messages'], ensure_ascii=False)


def test_continuation_keeps_original_attachment_bytes_and_reviewed_text(web_app, monkeypatch):
    client, _, _ = web_app
    _, headers = register(client)
    sid = new_session(client, headers)
    original = b'PRIVATE_ORIGINAL_ATTACHMENT'
    uploaded = client.post('/api/attachments', headers=headers, json={'session_id': sid,
        'filename': 'record.txt', 'content_type': 'text/plain', 'data_base64': base64.b64encode(original).decode()})
    assert uploaded.status_code == 200, uploaded.text
    attachment_id = uploaded.json()['attachment']['id']
    seen = []

    def stream(**kwargs):
        seen.append({'messages': copy.deepcopy(kwargs['messages']), 'inputs': copy.deepcopy(kwargs['config'].get('_input_files', []))})
        tools = [] if len(seen) > 1 else [{'id': 'ask-attachment', 'name': 'AskUserQuestion', 'input': {
            'question': '请确认日期。', 'form': FORM}}]
        yield agent.AssistantTurn(text='继续。' if not tools else '', tool_calls=tools, in_tokens=1, out_tokens=1)

    monkeypatch.setattr(agent, 'stream', stream)
    accepted = client.post('/api/prompt', headers=headers, json={'session_id': sid,
        'prompt': '核对后处理原附件。', 'attachment_ids': [attachment_id], 'request_key': 'input-with-attachment'})
    assert accepted.status_code == 200, accepted.text
    completed(client, accepted.json()['run_id'])
    interaction = snapshot(client, sid)['user_interactions'][0]
    edited = client.post(f'/api/attachments/{attachment_id}/transcript', headers=headers, json={'text': 'PRIVATE_CHANGED_AFTER_QUESTION'})
    assert edited.status_code == 200, edited.text
    response = client.post(f'/api/interactions/{interaction["interaction_id"]}/responses', headers=headers,
                           json=response_body(interaction))
    assert response.status_code == 200, response.text
    rid = response.json()['response_run_id']
    completed(client, rid)
    assert len(seen) == 2
    assert seen[-1]['inputs'], 'continuation must stage the original declared inputs in its new workspace'
    path = seen[-1]['inputs'][0]['path']
    frozen = client.get(f'/api/runs/{rid}/file', params={'path': path})
    assert frozen.status_code == 200, frozen.text
    assert frozen.json()['sha256'] == hashlib.sha256(original).hexdigest()
    model_text = seen[-1]['messages'][-1]['content']
    assert 'PRIVATE_ORIGINAL_ATTACHMENT' in model_text
    assert 'PRIVATE_CHANGED_AFTER_QUESTION' not in model_text
    public = json.dumps(snapshot(client, sid)['messages'], ensure_ascii=False)
    assert 'PRIVATE_ORIGINAL_ATTACHMENT' not in public and 'PRIVATE_CHANGED_AFTER_QUESTION' not in public


def test_cancelled_source_invalidates_input_and_busy_submit_does_not_consume(web_app, monkeypatch):
    client, _, _ = web_app
    _, headers = register(client)
    sid = new_session(client, headers)
    ready, release = threading.Event(), threading.Event()

    def hold(params, config):
        value = execute_tool('AskUserQuestion', {'question': '请确认日期。', 'form': FORM},
                             permission_mode='accept-all', config=config)
        ready.set()
        release.wait(timeout=10)
        return value

    tool_registry.register_tool(tool_registry.ToolDef(name='QuestionThenHold', schema={
        'name': 'QuestionThenHold', 'description': 'test fixture', 'input_schema': {'type': 'object', 'properties': {}}},
        func=hold, concurrent_safe=False, may_request_input=True, profiles=frozenset({'full'})))

    def stream(**kwargs):
        yield agent.AssistantTurn(text='', tool_calls=[{'id': 'hold-question', 'name': 'QuestionThenHold', 'input': {}}],
                                  in_tokens=1, out_tokens=1)

    monkeypatch.setattr(agent, 'stream', stream)
    try:
        response = client.post('/api/prompt', headers=headers,
            json={'session_id': sid, 'prompt': '等待输入。', 'request_key': 'hold-input-source'})
        assert response.status_code == 200, response.text
        source = response.json()['run_id']
        assert ready.wait(timeout=5)
        interaction = snapshot(client, sid)['user_interactions'][0]
        path = f'/api/interactions/{interaction["interaction_id"]}'
        busy = client.post(path + '/responses', headers=headers, json=response_body(interaction))
        assert busy.status_code == 409
        assert client.get(path).json()['status'] == 'pending'
        stopped = client.post('/api/stop', headers=headers, json={'session_id': sid, 'run_id': source})
        assert stopped.status_code == 200, stopped.text
        release.set()
        assert completed(client, source)['status'] == 'cancelled'
        assert client.get(path).json()['status'] == 'superseded'
        assert client.post(path + '/responses', headers=headers, json=response_body(interaction)).status_code == 409
    finally:
        release.set()


def test_status_read_correlates_accepted_response_without_reexecuting(web_app, monkeypatch):
    client, _, _ = web_app
    _, headers = register(client)
    sid = new_session(client, headers)
    interaction, calls = requested_form(client, headers, sid, monkeypatch)
    path = f'/api/interactions/{interaction["interaction_id"]}'
    body = response_body(interaction)
    # Ignore the first acknowledgement as if it was lost in transit.
    assert client.post(path + '/responses', headers=headers, json=body).status_code == 200
    detail = client.get(path).json()
    assert detail['response_request_key'] == body['request_key']
    assert detail['status'] == 'submitted' and detail['response_run_id']
    completed(client, detail['response_run_id'])
    again = client.post(path + '/responses', headers=headers, json=body)
    assert again.status_code == 200 and again.json()['response_run_id'] == detail['response_run_id']
    assert len(calls) == 2


def test_acceptance_transaction_rolls_back_run_message_and_consumption(web_app, monkeypatch):
    from jjkingcode.web import db
    client, _, _ = web_app
    _, headers = register(client)
    sid = new_session(client, headers)
    interaction, calls = requested_form(client, headers, sid, monkeypatch)
    path = f'/api/interactions/{interaction["interaction_id"]}'
    before = {row['id'] for row in client.get('/api/runs').json()['runs']}
    injected = []

    def fail_message(connection, cursor, statement, parameters, context, executemany):
        if statement.lstrip().lower().startswith('insert into messages') and any(
                isinstance(value, str) and value.startswith('已提交') for value in parameters):
            injected.append(True)
            raise RuntimeError('injected interaction message persistence failure')

    event.listen(db._engine, 'before_cursor_execute', fail_message)
    try:
        with pytest.raises(RuntimeError, match='injected interaction'):
            client.post(path + '/responses', headers=headers, json=response_body(interaction))
    finally:
        event.remove(db._engine, 'before_cursor_execute', fail_message)
    assert injected
    assert client.get(path).json()['status'] == 'pending'
    assert {row['id'] for row in client.get('/api/runs').json()['runs']} == before
    assert not any(message['content'].startswith('已提交') for message in snapshot(client, sid)['messages'])
    assert len(calls) == 1
    retry = client.post(path + '/responses', headers=headers, json=response_body(interaction))
    assert retry.status_code == 200, retry.text
    assert completed(client, retry.json()['response_run_id'])['status'] == 'completed'
    assert len(calls) == 2


def test_expired_interaction_cannot_start_a_followup(web_app, monkeypatch):
    from jjkingcode.web import interaction_repository
    client, _, _ = web_app
    _, headers = register(client)
    sid = new_session(client, headers)
    interaction, calls = requested_form(client, headers, sid, monkeypatch)
    monkeypatch.setattr(interaction_repository, 'time', SimpleNamespace(time=lambda: interaction['expires_at'] + 1))
    path = f'/api/interactions/{interaction["interaction_id"]}'
    assert client.get(path).json()['status'] == 'expired'
    assert client.post(path + '/responses', headers=headers, json=response_body(interaction)).status_code == 409
    assert len(calls) == 1


def test_parallel_background_tool_cannot_create_foreground_interaction(web_app, monkeypatch):
    client, _, _ = web_app
    _, headers = register(client)
    sid = new_session(client, headers)
    calls = []
    tool_registry.register_tool(tool_registry.ToolDef(name='WorkerQuestion', schema={
        'name': 'WorkerQuestion', 'description': 'test fixture', 'input_schema': {'type': 'object', 'properties': {}}},
        func=lambda params, config: execute_tool('AskUserQuestion', {'question': '后台不得发起前台输入'},
            permission_mode='accept-all', config=config), concurrent_safe=True, profiles=frozenset({'full'})))

    def stream(**kwargs):
        calls.append(kwargs)
        tools = [] if len(calls) > 1 else [
            {'id': 'worker-question', 'name': 'WorkerQuestion', 'input': {}},
            {'id': 'parallel-read', 'name': 'Read', 'input': {'file_path': 'not-present.txt'}},
        ]
        yield agent.AssistantTurn(text='已处理。' if not tools else '', tool_calls=tools, in_tokens=1, out_tokens=1)

    monkeypatch.setattr(agent, 'stream', stream)
    response = client.post('/api/prompt', headers=headers,
        json={'session_id': sid, 'prompt': '保持后台任务隔离。', 'request_key': 'background-no-user-input'})
    assert response.status_code == 200, response.text
    completed(client, response.json()['run_id'])
    assert snapshot(client, sid)['user_interactions'] == []
    assert len(calls) == 2


def test_plain_model_reply_does_not_create_interactions(web_app):
    client, _, _ = web_app
    _, headers = register(client)
    sid = new_session(client, headers)
    response = client.post('/api/prompt', headers=headers,
        json={'session_id': sid, 'prompt': '解释普通文本即可。', 'request_key': 'plain-no-input-request'})
    assert response.status_code == 200, response.text
    assert completed(client, response.json()['run_id'])['status'] == 'completed'
    assert snapshot(client, sid)['user_interactions'] == []


def test_native_question_is_persisted_and_restored_in_snapshot(web_app, monkeypatch):
    client, _, _ = web_app
    _, headers = register(client)
    sid = new_session(client, headers)
    calls = []

    def stream(**kwargs):
        calls.append(kwargs)
        tools = [] if len(calls) > 1 else [{'id': 'ask-dates', 'name': 'AskUserQuestion', 'input': {
            'question': '请补充检查范围。', 'form': FORM}}]
        yield agent.AssistantTurn(text='', tool_calls=tools, in_tokens=1, out_tokens=1)

    monkeypatch.setattr(agent, 'stream', stream)
    accepted = client.post('/api/prompt', headers=headers,
        json={'session_id': sid, 'prompt': '先选择检查日期。', 'request_key': 'create-input-request'})
    assert accepted.status_code == 200, accepted.text
    rid = accepted.json()['run_id']
    assert completed(client, rid)['status'] == 'completed'
    data = snapshot(client, sid)
    interactions = data.get('user_interactions', [])
    assert len(interactions) == 1, 'created user input must survive subscription/snapshot'
    interaction = interactions[0]
    assert interaction['origin_run_id'] == rid
    assert interaction['status'] == 'pending'
    assert interaction['form']['title'] == '表格检查参数'
    detail = client.get(f'/api/interactions/{interaction["interaction_id"]}')
    assert detail.status_code == 200, detail.text
    assert detail.json()['schema_sha256'] == interaction['schema_sha256']
    assert len(calls) == 1, 'the model must not continue before user submission'


def test_submission_starts_one_linked_run_and_keeps_typed_values_private(web_app, monkeypatch):
    client, _, _ = web_app
    _, headers = register(client)
    sid = new_session(client, headers)
    seen = []

    def stream(**kwargs):
        seen.append(copy.deepcopy(kwargs['messages']))
        tools = [] if len(seen) > 1 else [{'id': 'ask-submit', 'name': 'AskUserQuestion', 'input': {
            'question': '请补充检查范围。', 'form': FORM}}]
        yield agent.AssistantTurn(text='继续处理。' if not tools else '', tool_calls=tools, in_tokens=1, out_tokens=1)

    monkeypatch.setattr(agent, 'stream', stream)
    accepted = client.post('/api/prompt', headers=headers,
        json={'session_id': sid, 'prompt': '确认参数后继续。', 'request_key': 'create-input-for-submit'})
    source = accepted.json()['run_id']
    assert completed(client, source)['status'] == 'completed'
    interaction = snapshot(client, sid)['user_interactions'][0]
    path = f'/api/interactions/{interaction["interaction_id"]}/responses'
    body = {'action': 'submit', 'version': 1, 'schema_sha256': interaction['schema_sha256'],
            'request_key': 'answer-input-001',
            'values': {'start_date': '2026-10-01', 'end_date': '2026-10-22', 'make_report': False}}
    response = client.post(path, headers=headers, json=body)
    assert response.status_code == 200, response.text
    receipt = response.json()
    assert receipt['status'] == 'submitted'
    followup = receipt['response_run_id']
    assert followup and followup != source
    repeated = client.post(path, headers=headers, json=body)
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()['response_run_id'] == followup
    assert completed(client, followup)['parent_run_id'] == source
    assert len(seen) == 2
    assert any('"make_report": false' in str(message.get('content'))
               and '2026-10-01' in str(message.get('content')) for message in seen[-1] if message['role'] == 'user')
    detail = client.get(f'/api/interactions/{interaction["interaction_id"]}').json()
    assert detail['status'] == 'submitted' and detail['values'] == body['values']
    assert '2026-10-01' not in json.dumps(snapshot(client, sid)['messages'], ensure_ascii=False)


@pytest.mark.parametrize('changes', [
    {'make_report': 'false'}, {'start_date': 'not-a-date'},
    {'end_date': '2026-09-01'}, {'unknown_field': 'unexpected'},
])
def test_invalid_values_do_not_consume_interaction_or_start_model(web_app, monkeypatch, changes):
    client, _, _ = web_app
    _, headers = register(client)
    sid = new_session(client, headers)
    interaction, calls = requested_form(client, headers, sid, monkeypatch)
    body = response_body(interaction)
    body['values'].update(changes)
    response = client.post(f'/api/interactions/{interaction["interaction_id"]}/responses', headers=headers, json=body)
    assert response.status_code == 400, response.text
    assert client.get(f'/api/interactions/{interaction["interaction_id"]}').json()['status'] == 'pending'
    assert len(calls) == 1


def test_cancel_is_idempotent_and_does_not_start_a_model(web_app, monkeypatch):
    client, _, _ = web_app
    _, headers = register(client)
    sid = new_session(client, headers)
    interaction, calls = requested_form(client, headers, sid, monkeypatch)
    path = f'/api/interactions/{interaction["interaction_id"]}/responses'
    body = response_body(interaction, action='cancel', values={})
    for _ in range(2):
        response = client.post(path, headers=headers, json=body)
        assert response.status_code == 200, response.text
        assert response.json()['status'] == 'cancelled'
        assert response.json()['response_run_id'] is None
    stale = client.post(path, headers=headers, json=response_body(interaction, request_key='after-cancel-submit'))
    assert stale.status_code == 409
    assert len(calls) == 1


def test_user_input_requires_csrf_and_owner(web_app, monkeypatch):
    client, _, _ = web_app
    _, headers = register(client)
    sid = new_session(client, headers)
    interaction, calls = requested_form(client, headers, sid, monkeypatch)
    path = f'/api/interactions/{interaction["interaction_id"]}'
    assert client.post(path + '/responses', json=response_body(interaction)).status_code == 403
    assert client.get(path).json()['status'] == 'pending'
    _, visitor_headers = register(client, 'visitor')
    assert client.get(path).status_code == 404
    assert client.post(path + '/responses', headers=visitor_headers, json=response_body(interaction)).status_code == 404
    assert len(calls) == 1


def test_new_ordinary_prompt_supersedes_old_user_input(web_app, monkeypatch):
    client, _, _ = web_app
    _, headers = register(client)
    sid = new_session(client, headers)
    interaction, calls = requested_form(client, headers, sid, monkeypatch)
    response = client.post('/api/prompt', headers=headers,
        json={'session_id': sid, 'prompt': '改成直接解释文件格式。', 'request_key': 'replace-pending-input'})
    assert response.status_code == 200, response.text
    completed(client, response.json()['run_id'])
    detail = client.get(f'/api/interactions/{interaction["interaction_id"]}').json()
    assert detail['status'] == 'superseded'
    stale = client.post(f'/api/interactions/{interaction["interaction_id"]}/responses',
        headers=headers, json=response_body(interaction))
    assert stale.status_code == 409
    assert len(calls) == 2

