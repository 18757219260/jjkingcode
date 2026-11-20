"""Image routing catalog integrity, route separation, and offline regressions."""
import io
import re
from urllib.parse import urlsplit

import pytest

from jjkingcode.core import agent, image_capabilities, providers
from jjkingcode.common.media import MediaError
from jjkingcode.tools import file
from jjkingcode.web.attachments import AttachmentStore


ROUTE = ('openai', 'https://api.openai.com/v1', 'vision-fixture')
MODEL = 'openai/vision-fixture'


@pytest.fixture
def png():
    from PIL import Image
    data = io.BytesIO()
    Image.new('RGB', (4, 4), 'red').save(data, format='PNG')
    return data.getvalue()


def enable(monkeypatch, *, with_tools=True):
    monkeypatch.setattr(image_capabilities, 'IMAGE_INPUT', {
        ROUTE: image_capabilities.ImageCapability(True, with_tools, 'fixture', '2026-11-18'),
    })


def test_capability_requires_exact_route_and_explicit_tools_support(monkeypatch):
    monkeypatch.setattr(image_capabilities, 'IMAGE_INPUT', {})
    assert image_capabilities.image_input_support({'model': MODEL}) is None
    enable(monkeypatch, with_tools=None)
    assert image_capabilities.image_input_support({'model': MODEL}) is True
    assert image_capabilities.image_input_support({'model': MODEL}, with_tools=True) is None
    assert image_capabilities.image_input_support({'model': 'custom/vision-fixture',
        'custom_base_url': ROUTE[1]}) is None
    assert image_capabilities.image_input_support({'model': 'openai/Vision-Fixture'}) is None


def test_backup_image_model_never_routes_from_an_alias_or_key(monkeypatch):
    enable(monkeypatch)
    assert file.vision_readiness({'image_vision_model': MODEL})['available'] is True
    assert file.vision_readiness({'zhipu_api_key': 'fixture-key'})['configured'] is False
    for invalid in ('vision-fixture', 'openai', 'openai/', 'unknown/fixture', 'openai/has spaces'):
        assert not image_capabilities.is_explicit_image_model(invalid)
        assert file.vision_readiness({'image_vision_model': invalid})['target'] is None
    assert image_capabilities.is_explicit_image_model('runcrate/Vendor/Model@eu')


def test_read_image_reaches_next_native_call_without_storing_bytes(tmp_path, png, monkeypatch):
    enable(monkeypatch)
    picture = tmp_path / 'picture.png'
    picture.write_bytes(png)
    calls = []

    def stream(**kwargs):
        messages = kwargs['messages']
        calls.append(messages)
        if len(calls) == 1:
            yield agent.AssistantTurn('', [{'id': 'read', 'name': 'Read', 'input': {'file_path': str(picture)}}], 1, 1)
        else:
            assert messages[-1].get('images') and messages[-2]['tool_call_id'] == 'read'
            yield agent.AssistantTurn('image received', [], 1, 1)

    monkeypatch.setattr(agent, 'stream', stream)
    state = agent.AgentState()
    list(agent.run('看照片', state, {'model': MODEL, 'permission_mode': 'accept-all',
        'allowed_root': str(tmp_path), 'log_level': 'off', '_allowed_tools': ['Read']}, 'test'))
    assert len(calls) == 2 and state.messages[-1]['content'] == 'image received'
    assert all('images' not in msg for msg in state.messages)


def test_unknown_read_uses_only_local_ocr(tmp_path, png, monkeypatch):
    picture = tmp_path / 'picture.png'
    picture.write_bytes(png)
    monkeypatch.setattr(file, 'ocr_image_bytes', lambda *_: '本地文字')
    monkeypatch.setattr(providers, 'stream', lambda **kwargs: pytest.fail('OCR must not invoke a provider'))
    result = file._read_image({'file_path': str(picture)}, {'model': 'custom/unlisted'})
    assert '本地文字' in result and '仅文字' in result
    assert '_native_image' not in result.meta


def test_attachment_fallback_is_bound_to_consent_target_and_review(tmp_path, png, monkeypatch):
    enable(monkeypatch, with_tools=False)
    store = AttachmentStore(tmp_path / 'media.db')
    aid = store.save('1', 'session', 'picture.png', 'image/png', png)['attachment']['id']
    scoped = {'model': 'plain-text', 'image_vision_model': MODEL}
    calls = []

    def stream(**kwargs):
        calls.append(kwargs)
        yield providers.AssistantTurn('识别结果', [], 1, 1)

    monkeypatch.setattr(providers, 'stream', stream)
    with pytest.raises(MediaError, match='识图目标已变化'):
        store.extract('1', aid, scoped, cloud_consent=True, vision_target='old-model')
    assert calls == []
    target = file.vision_readiness(scoped)['target']
    result = store.extract('1', aid, scoped, cloud_consent=True, vision_target=target)
    assert result['attachment']['status'] == 'vision_unreviewed'
    assert len(calls) == 1 and calls[0]['model'] == MODEL and calls[0]['tool_schemas'] == []
    assert calls[0]['messages'][0]['images']
    with pytest.raises(MediaError, match='请先校对'):
        store.sources('1', 'session', [aid])
    store.set_transcript('1', aid, '校对后文字')
    sources, text = store.sources('1', 'session', [aid])
    assert '校对后文字' in text[0] and '备用模型描述' in text[0]
    assert len(sources) == 1 and sources[0]['raw'] == '校对后文字'


@pytest.mark.parametrize('native', [True, False])
def test_web_image_attachment_uses_native_or_local_ocr(tmp_path, png, monkeypatch, native):
    from jjkingcode.web import api, db
    from jjkingcode.web.attachment_routes import get_attachments

    monkeypatch.setenv('JJKINGCODE_AGRI_DIR', str(tmp_path / 'media'))
    monkeypatch.setattr(db, '_engine', None)
    monkeypatch.setattr(db, '_SessionLocal', None)
    monkeypatch.setattr(api, '_chat_sessions', {})
    db.init_db(tmp_path / 'web.db')
    owner = db.repo.create_user('test-owner', 'unused')['id']
    if native:
        enable(monkeypatch)
    else:
        monkeypatch.setattr(image_capabilities, 'IMAGE_INPUT', {})
    chat = api.create_chat_session({'model': MODEL, 'no_tools': True, 'log_level': 'off'}, owner)
    aid = get_attachments().save(str(owner), chat.session_id, 'picture.png', 'image/png', png)['attachment']['id']
    calls, ocr_calls = [], []

    def stream(**kwargs):
        from copy import deepcopy

        calls.append(deepcopy(kwargs['messages']))
        yield agent.AssistantTurn('done', [], 1, 1)

    def ocr(*args):
        ocr_calls.append(1)
        return '文字符号'

    monkeypatch.setattr(agent, 'stream', stream)
    monkeypatch.setattr(file, 'ocr_image_bytes', ocr)
    try:
        assert chat.submit_prompt('看这张图', [aid])
        chat._agent_thread.join(5)
        assert not chat._agent_thread.is_alive()
        assert len(calls) == 1
        message = calls[0][-1]
        assert bool(message.get('images')) is native
        assert len(ocr_calls) == int(not native)
        if not native:
            assert '文字符号' in message['content'] and '非画面理解' in message['content']
        assert all('images' not in msg for msg in chat._agent_state.messages)
    finally:
        if not chat.is_idle():
            chat.request_stop()
            chat._agent_thread.join(5)
        if chat.is_idle():
            api.remove_chat_session(chat.session_id, owner)
        db._engine.dispose()


def test_reviewed_catalog_entries_follow_schema_and_adapter_rules():
    assert image_capabilities.IMAGE_INPUT
    for (provider, endpoint, model_id), cap in image_capabilities.IMAGE_INPUT.items():
        assert provider in providers.PROVIDERS
        assert providers.PROVIDERS[provider]['type'] in {'anthropic', 'openai', 'ollama'}
        assert not endpoint.endswith('/')
        parsed = urlsplit(endpoint)
        assert parsed.scheme in {'http', 'https'} and parsed.hostname
        assert parsed.username is None and parsed.password is None
        assert not parsed.query and not parsed.fragment
        assert model_id and not any(ch.isspace() for ch in model_id)
        assert cap.image_input in (True, False, None)
        assert cap.with_tools in (True, False, None)
        if cap.image_input is False:
            assert cap.with_tools is not True
        assert cap.source.startswith('https://')
        assert re.fullmatch(r'\d{4}-\d{2}-\d{2}', cap.checked_on)


@pytest.mark.parametrize('model, plain, tools', [
    ('zhipu/glm-5.3-flash', True, True),
    ('zhipu/glm-4.6v', True, True),
    ('zhipu/glm-5v-turbo', True, True),
    ('zhipu/glm-4v-flash', True, False),
    ('zhipu/glm-5.3', False, False),
    ('qwen/qwen4-max', True, True),
    ('qwen/qwen3.8-flash', True, True),
    ('qwen/qwen3-vl-plus', True, True),
    ('qwen/qwen-plus', False, False),
    ('openai/gpt-4o', True, True),
    ('openai/gpt-6-astra', True, False),
    ('openai/gpt-6-luna', True, None),
    ('openai/o3-mini', False, False),
    ('gemini/gemini-3.8-flash', True, True),
    ('gemini/gemini-2.5-flash', True, True),
    ('kimi/kimi-k3.1-pro', True, True),
    ('kimi/kimi-k2.6', False, False),
    ('deepseek/deepseek-flash', True, True),
    ('deepseek/deepseek-v4-flash', True, True),
    ('deepseek/deepseek-v4-pro', False, False),
    # Direct vs gateway must remain independent.
    ('openrouter/deepseek/deepseek-v4-flash', False, False),
    ('openrouter/deepseek/deepseek-v4.1-flash', True, True),
    ('openrouter/anthropic/claude-sonnet-4.6', True, True),
    ('openrouter/openai/gpt-6-astra', True, True),
    # Anthropic, MiniMax, OpenAI new models, and unverified channels.
    ('anthropic/claude-sonnet-4-6', True, True),
    ('anthropic/claude-3-5-haiku-20241022', False, False),
    ('minimax/MiniMax-M3.1-Flash', True, True),
    ('openai/gpt-6.2-astra', True, False),
    ('litellm/openai/gpt-4o', None, None),
    ('requesty/anthropic/claude-sonnet-4.6', None, None),
    ('runcrate/openai/gpt-4o', None, None),
    ('custom/glm-5.3-flash', None, None),
    ('openrouter/openai/gpt-4o@openai/fp8', None, None),
    # Local Ollama variants.
    ('ollama/gemma4:e4b', True, True),
    ('ollama/qwen3-vl', True, True),
    ('ollama/gemma3', True, False),
    ('ollama/gemma3:1b', False, False),
    ('ollama/llama3.3', False, False),
])
def test_reviewed_catalog_separates_direct_gateway_and_tool_capabilities(model, plain, tools):
    assert image_capabilities.image_input_support({'model': model}) is plain
    assert image_capabilities.image_input_support({'model': model}, with_tools=True) is tools


def test_overridden_ollama_endpoint_stays_unknown():
    assert image_capabilities.image_input_support({'model': 'ollama/gemma4:e4b'}) is True
    assert image_capabilities.image_input_support({
        'model': 'ollama/gemma4:e4b',
        'ollama_base_url': 'http://remote-ollama.invalid:11434',
    }) is None


def test_messages_to_openai_encodes_cloud_and_ollama_image_formats():
    msgs = [{'role': 'user', 'content': 'describe', 'images': ['AAAA']}]
    cloud = providers.messages_to_openai(msgs, ollama_native_images=False)
    assert cloud == [{
        'role': 'user',
        'content': [
            {'type': 'text', 'text': 'describe'},
            {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,AAAA'}},
        ],
    }]
    local = providers.messages_to_openai(msgs, ollama_native_images=True)
    assert local == [{'role': 'user', 'content': 'describe', 'images': ['AAAA']}]


def test_image_only_model_blocks_tool_run_but_allows_no_tools_and_backup_vision(tmp_path, png, monkeypatch):
    picture = tmp_path / 'picture.png'
    picture.write_bytes(png)
    calls = []

    def fake_stream(**kwargs):
        calls.append(kwargs)
        yield providers.AssistantTurn('颜色说明', [], 1, 1)

    monkeypatch.setattr(agent, 'stream', fake_stream)
    monkeypatch.setattr(providers, 'stream', fake_stream)

    # zhipu/glm-4v-flash supports plain images (True) but not with tools (False).
    state = agent.AgentState()
    events = list(agent.run(
        '看图', state,
        {'model': 'zhipu/glm-4v-flash', '_input_images': ['AAAA'], 'log_level': 'off', '_allowed_tools': ['Read']},
        'sys',
    ))
    assert isinstance(events[-1], agent.RunFailure)
    assert events[-1].category == 'image_input_unavailable'
    assert calls == []

    # Same model with no_tools=True proceeds and sends the image.
    state2 = agent.AgentState()
    list(agent.run(
        '看图', state2,
        {'model': 'zhipu/glm-4v-flash', 'no_tools': True, '_input_images': ['AAAA'], 'log_level': 'off'},
        'sys',
    ))
    assert len(calls) == 1 and calls[0]['messages'][-1].get('images') == ['AAAA']

    # Read(mode='visual') refuses when with_tools=False, while mode='both' uses local OCR only.
    visual_outcome = file._read_image({'file_path': str(picture), 'mode': 'visual'}, {'model': 'zhipu/glm-4v-flash'})
    assert visual_outcome.status == 'error' and visual_outcome.error_code == 'image_input_unavailable'
    monkeypatch.setattr(file, 'ocr_image_bytes', lambda *_: 'OCR文字')
    ocr_outcome = file._read_image({'file_path': str(picture), 'mode': 'both'}, {'model': 'zhipu/glm-4v-flash'})
    assert 'OCR文字' in ocr_outcome and '_native_image' not in ocr_outcome.meta

    # Backup vision (no_tools=True) accepts image_input=True/with_tools=False, rejects text-only glm-5.3.
    assert file.vision_readiness({'image_vision_model': 'zhipu/glm-4v-flash'})['available'] is True
    assert file.vision_readiness({'image_vision_model': 'zhipu/glm-5.3'})['available'] is False
    result = file.understand_image(png, {'image_vision_model': 'zhipu/glm-4v-flash'})
    assert result['status'] == 'vision_unreviewed' and result['model'] == 'zhipu/glm-4v-flash'
    with pytest.raises(MediaError, match='未配置或图片输入能力未确认'):
        file.understand_image(png, {'image_vision_model': 'zhipu/glm-5.3'})


def test_api_models_and_config_expose_verified_vision_candidates(tmp_path, monkeypatch):
    from jjkingcode.web import api, db

    monkeypatch.setenv('JJKINGCODE_AGRI_DIR', str(tmp_path / 'media'))
    monkeypatch.setattr(db, '_engine', None)
    monkeypatch.setattr(db, '_SessionLocal', None)
    monkeypatch.setattr(api, '_chat_sessions', {})
    db.init_db(tmp_path / 'web.db')
    owner = db.repo.create_user('catalog-owner', 'unused')['id']
    chat = api.create_chat_session({'model': 'zhipu/glm-5.3', 'log_level': 'off'}, owner)
    try:
        catalogue = {item['provider']: item['models'] for item in api.get_available_models(owner)}
        assert 'glm-5.3-flash' in catalogue['zhipu']
        assert 'qwen3.8-flash' in catalogue['qwen']
        assert 'anthropic/claude-sonnet-4.6' in catalogue['openrouter']
        assert 'gemma4:e4b' in catalogue['ollama']

        updated = chat.update_config({'image_vision_model': 'zhipu/glm-5.3-flash'})
        assert updated['image_vision_model'] == 'zhipu/glm-5.3-flash'
        cleared = chat.update_config({'image_vision_model': ''})
        assert cleared.get('image_vision_model', '') == ''
    finally:
        api.remove_chat_session(chat.session_id, owner)
        db._engine.dispose()


def test_messages_to_anthropic_encodes_image_blocks():
    out = providers.messages_to_anthropic([
        {"role": "user", "content": "看这张叶斑", "images": ["QUFB"]},
    ])
    assert out == [
        {
            "role": "user",
            "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "QUFB"}},
                {"type": "text", "text": "看这张叶斑"},
            ],
        }
    ]


def test_gateway_capabilities_and_custom_image_input_tiers():
    import time
    from jjkingcode.core import gateway_models

    assert gateway_models._parse_gateway_capabilities(
        "requesty", {"supports_vision": True, "supports_tool_calling": True}
    ) == (True, True)
    assert gateway_models._parse_gateway_capabilities(
        "requesty", {"supports_vision": True, "supports_tool_calling": False}
    ) == (True, False)
    assert gateway_models._parse_gateway_capabilities(
        "runcrate", {"input_modalities": ["text", "image"], "supported_features": ["tools"]}
    ) == (True, True)

    cache_key = gateway_models._key(7, "requesty", "k")
    try:
        with gateway_models._lock:
            gateway_models._cache[cache_key] = (
                time.monotonic() + 60,
                {
                    "provider": "requesty",
                    "models": [
                        {
                            "id": "anthropic/claude-sonnet-4.6",
                            "image_input": True,
                            "with_tools": True,
                        }
                    ],
                },
            )
        req_cfg = {
            "model": "requesty/anthropic/claude-sonnet-4.6",
            "requesty_api_key": "k",
            "_authenticated_user_id": 7,
        }
        assert image_capabilities.image_input_support(req_cfg, with_tools=False) is True
        assert image_capabilities.image_input_support(req_cfg, with_tools=True) is True
        assert image_capabilities.image_input_support({**req_cfg, "_authenticated_user_id": 8}) is None
        assert image_capabilities.image_input_support({**req_cfg, "requesty_api_key": "other"}) is None
    finally:
        gateway_models.invalidate_owner(7)

    decl = {
        "provider": "custom",
        "endpoint": "https://custom.example/v1",
        "model": "my-vl",
        "image_input": True,
        "with_tools": False,
    }
    assert image_capabilities.image_input_support(
        {"model": "custom/my-vl", "custom_base_url": "https://custom.example/v1", "custom_image_input": True}
    ) is None
    assert image_capabilities.image_input_support(
        {"model": "custom/my-vl", "custom_base_url": "https://custom.example/v1", "custom_vision_declaration": decl},
        with_tools=False,
    ) is True
    assert image_capabilities.image_input_support(
        {"model": "custom/my-vl", "custom_base_url": "https://custom.example/v1", "custom_vision_declaration": decl},
        with_tools=True,
    ) is False
    decl_tools = {**decl, "with_tools": True}
    assert image_capabilities.image_input_support(
        {"model": "custom/my-vl", "custom_base_url": "https://custom.example/v1", "custom_vision_declaration": decl_tools},
        with_tools=True,
    ) is True
    # Changing model or endpoint invalidates the declaration automatically.
    assert image_capabilities.image_input_support(
        {"model": "custom/other-vl", "custom_base_url": "https://custom.example/v1", "custom_vision_declaration": decl_tools}
    ) is None
    assert image_capabilities.image_input_support(
        {"model": "custom/my-vl", "custom_base_url": "https://other.example/v1", "custom_vision_declaration": decl_tools}
    ) is None

    lm_decl = {
        "provider": "lmstudio",
        "endpoint": "http://localhost:1234/v1",
        "model": "local-vl",
        "image_input": True,
        "with_tools": False,
    }
    assert image_capabilities.image_input_support(
        {"model": "lmstudio/local-vl", "custom_vision_declaration": lm_decl},
        with_tools=False,
    ) is True
    assert image_capabilities.image_input_support(
        {"model": "lmstudio/local-vl", "custom_vision_declaration": lm_decl},
        with_tools=True,
    ) is False

    with pytest.raises(ValueError):
        image_capabilities.normalize_custom_vision_declaration(
            {"provider": "custom", "endpoint": "https://custom.example/v1", "model": "my-vl", "image_input": False, "with_tools": True}
        )
    with pytest.raises(ValueError):
        image_capabilities.normalize_custom_vision_declaration(
            {"provider": "custom", "endpoint": "ftp://invalid.example/v1", "model": "my-vl", "image_input": True}
        )
