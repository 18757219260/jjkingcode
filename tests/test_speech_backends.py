"""Explicit Web speech routing and no silent cloud fallback."""
from dataclasses import replace

import pytest

from jjkingcode.common.media import MediaError
from jjkingcode.voice import asr_backends, stt, xasr
from jjkingcode.web.attachments import AttachmentStore


def attachment(tmp_path):
    store = AttachmentStore(tmp_path / 'media.db')
    audio = stt._pcm_to_wav(b'\x01\x00' * 1600)
    return store, store.save('owner', 'session', 'voice.wav', 'audio/wav', audio)['attachment']['id']


def test_credentials_do_not_select_either_voice_mode():
    config = {'dashscope_api_key': 'fixture-key'}
    assert asr_backends.selected(config, asr_backends.RECORDING_SETTING).id == 'xasr_local'
    assert asr_backends.selected(config, asr_backends.LIVE_SETTING).id == 'xasr_local'
    assert asr_backends.active_backend(config).id == 'xasr_local'
    assert asr_backends.active_backend({'dashscope_api_key': 'fixture-key', 'speech_backend': 'none'}) is None
    asr_backends.validate_updates({'speech_live_backend': 'xasr_local', 'speech_recording_backend': 'xasr_local'})
    with pytest.raises(ValueError):
        asr_backends.validate_updates({'speech_backend': 'unknown_engine'})


def test_old_local_selection_migrates_without_exposing_a_second_engine():
    assert asr_backends.active_backend({'speech_backend': 'whisper_local'}).id == 'xasr_local'
    assert [item.id for item in asr_backends.BACKENDS.values() if not item.cloud] == ['xasr_local']
    with pytest.raises(ValueError):
        asr_backends.validate_updates({'speech_backend': 'whisper_local'})


def test_recording_consent_and_backend_are_checked_before_dispatch(tmp_path, monkeypatch):
    store, aid = attachment(tmp_path)
    cloud = asr_backends.BACKENDS['dashscope']
    monkeypatch.setitem(asr_backends.BACKENDS, cloud.id, replace(cloud,
        transcribe=lambda *args: pytest.fail('audio must not leave before consent')))
    config = {'dashscope_api_key': 'fixture-key'}
    with pytest.raises(MediaError) as switched:
        store.transcribe('owner', aid, config, cloud_consent=True, backend_id='dashscope')
    assert switched.value.code == 'speech_backend_changed'
    with pytest.raises(MediaError) as disabled:
        store.transcribe('owner', aid, {**config, 'speech_backend': 'none'}, cloud_consent=True, backend_id='dashscope')
    assert disabled.value.code == 'asr_not_configured'
    config['speech_backend'] = 'dashscope'
    with pytest.raises(MediaError) as stale:
        store.transcribe('owner', aid, config, cloud_consent=True, backend_id='xasr_local')
    assert stale.value.code == 'speech_backend_changed'
    with pytest.raises(MediaError) as no_consent:
        store.transcribe('owner', aid, config, backend_id='dashscope')
    assert no_consent.value.code == 'cloud_consent_required'


def test_local_recording_stays_local_and_requires_review(tmp_path, monkeypatch):
    store, aid = attachment(tmp_path)
    local = asr_backends.BACKENDS['xasr_local']
    monkeypatch.setitem(asr_backends.BACKENDS, local.id, replace(local,
        probe=lambda _: {'sdk': True, 'configured': True, 'available': True}))
    cloud = asr_backends.BACKENDS['dashscope']
    monkeypatch.setitem(asr_backends.BACKENDS, cloud.id, replace(cloud,
        transcribe=lambda *args: pytest.fail('local must not fall back to cloud')))
    seen = []
    def recognize(pcm):
        seen.append(len(pcm))
        return [{'raw': '本地转写文字'}]
    monkeypatch.setattr(xasr, 'transcribe_pcm', recognize)
    config = {'dashscope_api_key': 'fixture-key', 'speech_recording_backend': 'xasr_local',
              'speech_custom_keyterms': ['只给云端的词']}
    result = store.transcribe('owner', aid, config, backend_id='xasr_local')['attachment']
    assert seen == [3200]
    assert result['metadata']['model'] == 'xasr'
    assert result['metadata']['processor'] == 'local_asr'
    assert result['metadata']['review_required'] is True
    with pytest.raises(MediaError) as failure:
        store.sources('owner', 'session', [aid])
    assert failure.value.code == 'attachment_not_reviewed'
    store.set_transcript('owner', aid, '核对后的本地文字')
    assert store.sources('owner', 'session', [aid])[1] == ['核对后的本地文字']
