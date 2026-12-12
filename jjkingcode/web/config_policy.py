"""Shared Web session configuration policy, independent of runtime and transport."""
from __future__ import annotations

SPEECH_CONFIG_KEYS = frozenset({
    'speech_backend', 'speech_keyterm_packs', 'speech_custom_keyterms',
    'speech_send_custom_keyterms_to_cloud', 'speech_reuse_llm_keys',
    'speech_cloud_consent_target',
    'speech_recording_backend', 'speech_live_backend',
})

MODEL_LIMIT_CONFIG_KEYS = frozenset({
    'max_model_requests_per_run', 'model_limits',
})
BUDGET_CONFIG_KEYS = MODEL_LIMIT_CONFIG_KEYS
SAFE_CONFIG_KEYS = BUDGET_CONFIG_KEYS | SPEECH_CONFIG_KEYS | frozenset({
    'model', 'permission_mode', 'max_tokens', 'thinking', 'show_thinking',
    'thinking_budget', 'reasoning_effort', 'max_tool_output', 'max_agent_depth',
    'shell_policy', 'log_level', 'optional_features',
    'custom_base_url', 'ollama_base_url', 'always_allow', 'image_vision_model',
    'custom_image_input', 'custom_vision_declaration', 'custom_audio_declaration',
})
SECRET_KEYS = frozenset({
    'anthropic_api_key', 'openai_api_key', 'gemini_api_key',
    'kimi_api_key', 'qwen_api_key', 'zhipu_api_key', 'dashscope_api_key',
    'deepseek_api_key', 'minimax_api_key', 'custom_api_key', 'requesty_api_key', 'runcrate_api_key',
    'amap_key', 'amap_security_key', 'tianditu_key',
})
PROJECT_CONFIG_BLOCKED_KEYS = SECRET_KEYS | frozenset({'custom_base_url'})
WRITABLE_CONFIG_KEYS = BUDGET_CONFIG_KEYS | SPEECH_CONFIG_KEYS | SECRET_KEYS | frozenset({
    'model', 'permission_mode', 'thinking', 'show_thinking',
    'thinking_budget', 'reasoning_effort', 'max_tokens', 'optional_features',
    'custom_base_url', 'ollama_base_url', 'image_vision_model', 'custom_image_input',
    'custom_vision_declaration', 'custom_audio_declaration',
})
API_KEY_CONFIG_MAP = {
    'anthropic': 'anthropic_api_key',
    'openai': 'openai_api_key',
    'gemini': 'gemini_api_key',
    'kimi': 'kimi_api_key',
    'qwen': 'qwen_api_key',
    'dashscope': 'dashscope_api_key',
    'zhipu': 'zhipu_api_key',
    'deepseek': 'deepseek_api_key',
    'minimax': 'minimax_api_key',
    'custom': 'custom_api_key',
    'requesty': 'requesty_api_key',
    'runcrate': 'runcrate_api_key',
    'amap': 'amap_key',
    'amap_security': 'amap_security_key',
    'tianditu': 'tianditu_key',
}
CONFIG_KEY_TO_PROVIDER = {value: key for key, value in API_KEY_CONFIG_MAP.items()}


def safe_session_config(config: dict) -> dict:
    """Return only persistable/public settings; never include provider secrets."""
    return {key: value for key, value in config.items() if key in SAFE_CONFIG_KEYS}


def load_safe_project_config(project_root: str) -> dict:
    """Load non-secret project-level overrides without allowing API endpoint redirection."""
    from jjkingcode.common.config import load_project_config
    return load_project_config(project_root, allowed_keys=SAFE_CONFIG_KEYS - PROJECT_CONFIG_BLOCKED_KEYS)


def validate_command_updates(values: dict) -> None:
    """Commands cannot write secrets; use the authenticated Web settings flow."""
    if set(values) - (WRITABLE_CONFIG_KEYS - SECRET_KEYS):
        raise ValueError('此配置请使用网页设置面板，或不是可写的会话配置。')
