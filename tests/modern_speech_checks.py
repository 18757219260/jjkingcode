"""Live speech acceptance: real browser PCM/WS/worker, offline ASR only."""
from __future__ import annotations

import json
from pathlib import Path
import time

from playwright.sync_api import expect

from browser_modern_acceptance import new_conversation, request, select_session, wait_run

FIRST = "实时识别第一段。"
SECOND = "停止后的最终文字。"


def offline_speech_worker(secret, audio, events, overflow):
    # Only this synthetic provider is replaced; process/IPC/transport remain real.
    local = secret.recv()
    secret.close()
    assert local == ({}, [])
    events.put({"type": "ready"})
    frames, size, nonzero = 0, 0, False
    probe = Path.home() / "speech-probe.json"

    def save_probe(stopped):
        temporary = probe.with_suffix(".tmp")
        temporary.write_text(json.dumps({"frames": frames, "bytes": size, "nonzero": nonzero,
                                         "even_pcm": size % 2 == 0, "stopped": stopped}), encoding="utf-8")
        temporary.replace(probe)

    while True:
        frame = audio.get(timeout=20)
        if frame is None:
            events.put({"type": "result", "segment_id": 1, "text": SECOND, "final": True})
            save_probe(True)
            events.put({"type": "end"})
            return
        assert isinstance(frame, bytes) and 0 < len(frame) <= 16384 and len(frame) % 2 == 0
        frames += 1
        size += len(frame)
        nonzero = nonzero or any(frame)
        if frames == 1:
            events.put({"type": "result", "segment_id": 0, "text": "实时识别", "final": False})
        elif frames == 3:
            events.put({"type": "result", "segment_id": 0, "text": FIRST, "final": True})
        save_probe(False)


def configure_offline_speech(_home):
    from dataclasses import replace
    from jjkingcode.voice.asr_backends import BACKENDS, LOCAL_BACKEND_ID
    from jjkingcode.voice.streaming_asr import StreamingRecognizer

    class OfflineLocalAdapter(StreamingRecognizer):
        def start(self, credentials, *, keyterms=None):
            super().start((credentials, keyterms))

    BACKENDS[LOCAL_BACKEND_ID] = replace(
        BACKENDS[LOCAL_BACKEND_ID],
        probe=lambda _: {"configured": True, "sdk": True, "available": True},
        live_factory=lambda: OfflineLocalAdapter(target=offline_speech_worker),
    )


def speech_checks(page, output, home, checks, frames):
    sid = new_conversation(page)
    page.locator('#prompt-input').fill('前待替换后')
    initial_mic = page.evaluate('window.__micCalls')

    capabilities = request(page, f'/api/speech/capabilities?session_id={sid}')['data']
    assert capabilities['configured'] and capabilities['audio_saved'] is False
    assert capabilities['connection_verified'] is False
    local = [item for item in capabilities['backends'] if not item['cloud']]
    assert len(local) == 1 and local[0]['id'] == capabilities['selected']
    assert local[0]['hotword_mode'] == 'none' and not local[0]['credential_fields']
    checks.append('speech_capability_safe_and_local_only_by_default')

    def begin(text):
        field = page.locator('#prompt-input')
        field.fill(text)
        field.evaluate('(field) => field.setSelectionRange(1, 4)')
        page.get_by_role('button', name='实时语音输入', exact=True).click()
        page.get_by_role('button', name='停止实时语音', exact=True).wait_for()
        page.wait_for_function('text => document.querySelector("#prompt-input").value.includes(text)', arg=FIRST)
        return field

    field = begin('前待替换后')
    expect(field).to_have_value('前' + FIRST + '后')
    assert page.evaluate('window.__micCalls') == initial_mic + 1
    assert page.locator('#media-record-btn').count() == 0
    page.screenshot(path=str(output / '01-live-speech-listening.png'), full_page=True)
    page.get_by_role('button', name='停止实时语音', exact=True).click()
    page.get_by_role('button', name='实时语音输入', exact=True).wait_for()
    expect(field).to_have_value('前' + FIRST + SECOND + '后')
    probe = json.loads((home / 'speech-probe.json').read_text())
    assert probe['stopped'] and probe['frames'] >= 3 and probe['bytes'] >= 9600
    assert probe['even_pcm'] and probe['nonzero']
    assert request(page, f'/api/runs?session_id={sid}')['data']['runs'] == []
    checks.extend(['real_browser_worklet_pcm_and_spawned_worker', 'live_partial_final_selection_replacement',
                   'live_stop_flush_includes_last_final_without_auto_send', 'single_microphone_entry'])
    page.get_by_role('button', name='撤销本次语音填入', exact=True).click()
    expect(field).to_have_value('前待替换后')
    checks.append('live_undo_restores_pre_capture_draft')

    field = begin('前待替换后')
    field.fill('识别期间人工编辑，不应覆盖。')
    page.get_by_role('button', name='停止实时语音', exact=True).click()
    page.get_by_role('button', name='实时语音输入', exact=True).wait_for()
    expect(field).to_have_value('识别期间人工编辑，不应覆盖。')
    page.get_by_text(FIRST + SECOND, exact=True).wait_for()
    assert page.get_by_role('button', name='撤销本次语音填入', exact=True).count() == 0
    checks.append('manual_draft_kept_and_recognition_separate')

    page.set_viewport_size({'width': 390, 'height': 844})
    page.get_by_role('navigation', name='工作台导航').get_by_role('button', name='对话', exact=True).click()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
    page.screenshot(path=str(output / '02-live-speech-mobile.png'), full_page=True)
    checks.append('live_voice_mobile_composer_no_horizontal_overflow')
    page.set_viewport_size({'width': 1440, 'height': 1000})

    field = begin('前待替换后')
    page.locator('#send-btn').click()
    run = wait_run(page, sid)
    assert run['status'] == 'completed'
    user = page.locator('.msg.user .bubble').last
    expect(user).to_contain_text(FIRST + SECOND)
    expect(field).to_have_value('')
    assert len(request(page, f'/api/runs?session_id={sid}')['data']['runs']) == 1
    checks.append('send_waits_for_stop_and_submits_final_draft_once')

    field = begin('前待替换后')
    other = new_conversation(page)
    assert other != sid
    expect(page.locator('#prompt-input')).to_have_value('')
    assert page.get_by_role('button', name='停止实时语音', exact=True).count() == 0
    select_session(page, sid)
    expect(page.locator('#prompt-input')).to_have_value('前' + FIRST + '后')
    page.wait_for_timeout(250)
    expect(page.locator('#prompt-input')).to_have_value('前' + FIRST + '后')
    checks.append('session_switch_cancels_capture_and_rejects_late_results')
    starts = [frame for frame in frames if frame.get('type') == 'start']
    assert starts and all(frame.get('cloud_consent') is False and frame.get('backend') == local[0]['id'] for frame in starts)
    assert any(frame.get('type') == 'stop' and frame.get('speech_id') for frame in frames)
    assert all('api_key' not in frame and 'target_fingerprint' not in frame for frame in starts)
    checks.append('local_ws_without_cloud_credentials_or_consent')
