"""User-input requests at the native Agent event/history interface."""
import json

from jjkingcode.core import agent
from jjkingcode.core import runtime
from jjkingcode.tools import registry as tool_registry


def test_model_visible_question_schema_exposes_strict_forms():
    schema = next(item['input_schema'] for item in tool_registry.get_tool_schemas('full')
                  if item['name'] == 'AskUserQuestion')
    assert {'question', 'options', 'allow_freetext', 'form', 'form_file'} <= set(schema['properties'])
    assert schema['additionalProperties'] is False
    assert 'checkbox' in json.dumps(schema) and 'date' in json.dumps(schema)
    assert not {'user_id', 'session_id', 'role'} & set(schema['properties'])


def test_question_does_not_request_permission_for_deferred_write(tmp_path, monkeypatch):
    sid = 'interaction-permission-order'
    target = tmp_path / 'existing.txt'
    target.write_text('keep original', encoding='utf-8')
    ctx = runtime.get_session_ctx(sid)
    ctx.in_web_turn = True
    ctx.on_user_input = lambda spec, origin: {'interaction_id': 'permission-i1', 'status': 'pending'}
    requests = []

    def stream(**kwargs):
        requests.append(kwargs)
        tools = [] if len(requests) > 1 else [
            {'id': 'ask-first', 'name': 'AskUserQuestion', 'input': {'question': '请选择下一步。'}},
            {'id': 'write-later', 'name': 'Write', 'input': {'file_path': str(target), 'content': 'changed'}},
        ]
        yield agent.AssistantTurn(text='', tool_calls=tools, in_tokens=0, out_tokens=0)

    monkeypatch.setattr(agent, 'stream', stream)
    try:
        events = list(agent.run('先确认再修改。', agent.AgentState(), {
            'model': 'test-model', 'permission_mode': 'auto', 'tool_profile': 'full',
            'context_window': 65536, 'max_tokens': 4096, 'log_level': 'off',
            '_session_id': sid, '_web_run_id': 'r3', 'allowed_root': str(tmp_path)}, 'test'))
        assert not any(isinstance(event, agent.PermissionRequest) for event in events)
        assert target.read_text(encoding='utf-8') == 'keep original'
        assert len(requests) == 1
    finally:
        runtime.release_session_ctx(sid)


def test_question_yields_turn_without_executing_later_tools(tmp_path, monkeypatch):
    sid = 'interaction-native-tracer'
    target = tmp_path / 'not-executed.txt'
    created, requests = [], []
    ctx = runtime.get_session_ctx(sid)
    ctx.in_web_turn = True

    def create(spec, origin):
        created.append((spec, origin))
        return {'interaction_id': 'i1', 'status': 'pending'}

    ctx.on_user_input = create

    def stream(**kwargs):
        requests.append(kwargs)
        if len(requests) == 1:
            yield agent.AssistantTurn(text='', tool_calls=[
                {'id': 'question-1', 'name': 'AskUserQuestion', 'input': {'question': '选择检查范围？'}},
                {'id': 'write-1', 'name': 'Write', 'input': {'file_path': str(target), 'content': 'must not execute'}},
            ], in_tokens=0, out_tokens=0)
        else:
            yield agent.AssistantTurn(text='unexpected continuation', tool_calls=[], in_tokens=0, out_tokens=0)

    monkeypatch.setattr(agent, 'stream', stream)
    config = {'model': 'test-model', 'permission_mode': 'accept-all', 'tool_profile': 'full',
              'context_window': 65536, 'max_tokens': 4096, 'log_level': 'off',
              '_session_id': sid, '_web_run_id': 'r1', 'allowed_root': str(tmp_path)}
    state = agent.AgentState()
    try:
        events = list(agent.run('需要选择后再继续。', state, config, 'test'))
        assert not target.exists(), 'tools after a user-input request must not execute'
        assert len(requests) == 1, 'no additional model request while awaiting user input'
        assert len(created) == 1
        assert created[0][0]['question'] == '选择检查范围？'
        assert created[0][1]['tool_call_id'] == 'question-1'
        results = {message['tool_call_id']: message['content'] for message in state.messages if message['role'] == 'tool'}
        assert set(results) == {'question-1', 'write-1'}
        assert json.loads(results['question-1'])['interaction_id'] == 'i1'
        assert json.loads(results['write-1'])['status'] == 'not_executed'
        assert len([event for event in events if isinstance(event, agent.UserInputRequested)]) == 1
    finally:
        runtime.release_session_ctx(sid)


def test_nested_skill_yields_parent_and_preserves_skill_origin(tmp_path, monkeypatch):
    sid = 'interaction-nested-tracer'
    home = tmp_path / 'home'
    skill_dir = home / '.jjkingcode/skills/input-fixture'
    skill_dir.mkdir(parents=True)
    (skill_dir / 'SKILL.md').write_text(
        '---\nname: input-fixture\ndescription: Ask for missing input.\nallowed-tools: [AskUserQuestion]\n---\nAsk for the missing date.',
        encoding='utf-8')
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('USERPROFILE', str(home))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(tool_registry, '_registry', dict(tool_registry._registry))
    effects, created, requests = [], [], []
    tool_registry.register_tool(tool_registry.ToolDef(
        name='AfterSkill', schema={'name': 'AfterSkill', 'description': 'test', 'input_schema': {'type': 'object', 'properties': {}}},
        func=lambda params, config: effects.append('executed') or 'executed',
        concurrent_safe=True, profiles=frozenset({'full'})))
    ctx = runtime.get_session_ctx(sid)
    ctx.in_web_turn = True

    def create(spec, origin):
        created.append(origin)
        return {'interaction_id': 'nested-i1', 'status': 'pending'}

    ctx.on_user_input = create

    def stream(**kwargs):
        requests.append(kwargs)
        if kwargs['config'].get('_skill_run'):
            tools = [{'id': 'nested-question', 'name': 'AskUserQuestion', 'input': {'question': '开始日期？'}}]
        elif len(requests) == 1:
            tools = [{'id': 'skill-1', 'name': 'Skill', 'input': {'name': 'input-fixture', 'args': '确认开始日期后再执行。'}},
                     {'id': 'after-1', 'name': 'AfterSkill', 'input': {}}]
        else:
            tools = []
        yield agent.AssistantTurn(text='', tool_calls=tools, in_tokens=0, out_tokens=0)

    monkeypatch.setattr(agent, 'stream', stream)
    config = {'model': 'test-model', 'permission_mode': 'accept-all', 'tool_profile': 'full',
              'context_window': 65536, 'max_tokens': 4096, 'log_level': 'off',
              '_session_id': sid, '_web_run_id': 'r2', 'allowed_root': str(tmp_path)}
    state = agent.AgentState()
    try:
        events = list(agent.run('请使用 input-fixture。', state, config, 'test'))
        assert effects == [], 'a nested user-input request must be a parent batch barrier'
        assert len(requests) == 2
        assert len(created) == 1
        assert created[0]['skill']['name'] == 'input-fixture'
        assert created[0]['tool_path'] == ['skill-1', 'nested-question']
        assert len([event for event in events if isinstance(event, agent.UserInputRequested)]) == 1
        results = {message['tool_call_id']: message['content'] for message in state.messages if message['role'] == 'tool'}
        assert set(results) == {'skill-1', 'after-1'}
        assert json.loads(results['skill-1'])['interaction_id'] == 'nested-i1'
    finally:
        runtime.release_session_ctx(sid)
