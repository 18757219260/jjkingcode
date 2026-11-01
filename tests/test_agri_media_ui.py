"""Legacy media assertions now execute against the actual React/store modules."""
from frontend_regressions import require_frontend_suite


def test_media_processing_consent_cache_and_session_switch():
    require_frontend_suite("media consent UI parity")
    require_frontend_suite("reviewed attachment text")


def test_settings_show_asr_credentials_independent_of_chat_provider():
    require_frontend_suite("settings parity shows independent ASR credentials")
