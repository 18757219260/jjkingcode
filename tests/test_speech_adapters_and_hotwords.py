from __future__ import annotations

import json
import queue
import struct
import sys
import urllib.parse
from types import SimpleNamespace

import pytest

from test_fastapi_web import web_app  # noqa: F401
from jjkingcode.common.media import MediaError
from jjkingcode.voice import stt, ws_adapters, xasr
from jjkingcode.voice.streaming_asr import SpeechFailure, StreamingRecognizer


def _make_pcm(sample_val: int, ms: int) -> bytes:
    n_samples = (16000 * ms) // 1000
    return struct.pack(f"<{n_samples}h", *([sample_val] * n_samples))


def test_local_xasr_emits_partials_final_segments_and_flushes_on_stop(tmp_path, monkeypatch):
    texts = iter(["水稻", "水稻播种。", "核对用量"])

    class Stream:
        pending = False
        text = ""

        def accept_waveform(self, rate, samples):
            assert rate == 16000 and samples
            self.pending = True

        def input_finished(self):
            self.pending = False

    class Recognizer:
        def create_stream(self):
            return Stream()

        def is_ready(self, stream):
            return stream.pending

        def decode_stream(self, stream):
            stream.text = next(texts)
            stream.pending = False

        def get_result(self, stream):
            return stream.text

        def is_endpoint(self, stream):
            return stream.text.endswith("。")

        def reset(self, stream):
            stream.text = ""

    def load(**opts):
        assert opts["decoding_method"] == "modified_beam_search" and opts["max_active_paths"] == 4
        assert opts["enable_endpoint_detection"] is True and opts["provider"] == "cpu"
        assert "hotwords_file" not in opts
        assert opts["encoder"] == str(tmp_path / "encoder.int8.onnx")
        return Recognizer()

    monkeypatch.setitem(sys.modules, "sherpa_onnx", SimpleNamespace(OnlineRecognizer=SimpleNamespace(from_transducer=load)))
    control = SimpleNamespace(recv=lambda: (str(tmp_path), True), close=lambda: None)
    audio, events = queue.Queue(), queue.Queue()
    for sample in (100, 200, 300):
        audio.put(_make_pcm(sample, 100))
    audio.put(None)
    from threading import Event
    xasr._recognize_local(control, audio, events, Event())
    assert list(events.queue) == [
        {"type": "ready"},
        {"type": "result", "segment_id": 0, "text": "水稻", "final": False},
        {"type": "result", "segment_id": 0, "text": "水稻播种。", "final": True},
        {"type": "result", "segment_id": 1, "text": "核对用量", "final": False},
        {"type": "result", "segment_id": 1, "text": "核对用量", "final": True},
        {"type": "end"},
    ]


def test_local_xasr_reports_missing_model_without_starting_worker(tmp_path, monkeypatch):
    monkeypatch.setenv(xasr.MODEL_DIR_ENV, str(tmp_path))
    monkeypatch.setattr(StreamingRecognizer, "start", lambda *_: pytest.fail("unconfigured worker started"))
    assert not xasr.readiness()["available"]
    worker = xasr.XasrWorker()
    try:
        with pytest.raises(SpeechFailure) as failure:
            worker.start()
        assert failure.value.code == "not_configured"
    finally:
        worker.close()


@pytest.mark.parametrize("workspace", ["bad.workspace", "bad_workspace", "-workspace", "workspace-", "x" * 64])
def test_dashscope_rejects_invalid_workspace_labels(workspace):
    with pytest.raises(ValueError, match="Workspace ID"):
        ws_adapters.build_dashscope_url(workspace)


def test_dashscope_credentials_reject_non_workspace_id_before_saving(web_app):
    from test_fastapi_web import register, new_session

    client, _, _ = web_app
    _, headers = register(client)
    sid = new_session(client, headers)
    response = client.put("/api/speech/credentials/dashscope", headers=headers, json={
        "session_id": sid, "credentials": {"api_key": "offline-placeholder", "workspace_id": "not.a.label"},
    })
    assert response.status_code == 400
    assert "Workspace ID" in response.text
    selected = client.get(f"/api/speech/capabilities?session_id={sid}").json()["selected"]
    assert selected == "xasr_local"


def test_dashscope_protocol_builders_and_parser():
    assert ws_adapters.build_dashscope_url() == "wss://dashscope.aliyuncs.com/api-ws/v1/inference"
    assert ws_adapters.build_dashscope_url("ws-123") == "wss://ws-123.cn-beijing.maas.aliyuncs.com/api-ws/v1/inference"
    headers = ws_adapters.build_dashscope_headers({"api_key": "k-1", "workspace_id": "ws-1"})
    assert headers == {"Authorization": "Bearer k-1", "X-DashScope-WorkSpace": "ws-1"}

    task = ws_adapters.build_dashscope_run_task("tid-1", keyterms=["拔节期", "Sentinel-2"])
    assert task["payload"]["parameters"]["vocabulary"] == {"拔节期": 4, "Sentinel-2": 4}
    assert "拔节期" in task["payload"]["input"]["context"]

    task_vid = ws_adapters.build_dashscope_run_task("tid-2", keyterms=["NDVI"], vocabulary_id="voc-9")
    assert task_vid["payload"]["parameters"]["vocabulary_id"] == "voc-9"
    assert "vocabulary" not in task_vid["payload"]["parameters"]
    assert "context" not in task_vid["payload"]["input"]

    state: dict = {}
    assert ws_adapters.parse_dashscope_event({"header": {"event": "task-started"}}, state) == [{"type": "ready"}]
    assert ws_adapters.parse_dashscope_event({
        "header": {"event": "result-generated"},
        "payload": {"output": {"sentence": {"sentence_id": 2, "text": "施蘖肥", "sentence_end": False}}},
    }, state) == [{"type": "result", "segment_id": 2, "text": "施蘖肥", "final": False}]
    assert ws_adapters.parse_dashscope_event({
        "header": {"event": "result-generated"},
        "payload": {"output": {"sentence": {"sentence_id": 2, "text": "施蘖肥十公斤。", "sentence_end": True}}},
    }, state) == [{"type": "result", "segment_id": 2, "text": "施蘖肥十公斤。", "final": True}]
    # Deduplicates already completed sentence_id
    assert ws_adapters.parse_dashscope_event({
        "header": {"event": "result-generated"},
        "payload": {"output": {"sentence": {"sentence_id": 2, "text": "重复", "sentence_end": True}}},
    }, state) == []
    assert ws_adapters.parse_dashscope_event({"header": {"event": "task-finished"}}, state) == [{"type": "end"}]
    assert ws_adapters.parse_dashscope_event({"header": {"event": "task-failed"}}, state) == [{"type": "error", "code": "provider_error"}]


def test_volcengine_binary_codec_and_parser():
    payload = ws_adapters.build_volcengine_start_payload(keyterms=["WOFOST", "叶面积指数"])
    assert json.loads(payload["request"]["corpus"]["context"])["hotwords"] == [
        {"word": "WOFOST"},
        {"word": "叶面积指数"},
    ]
    frame = ws_adapters.encode_volc_frame(0x1, 0x0, payload, is_json=True, compress=True)
    mtype, flags, decoded = ws_adapters.decode_volc_frame(frame)
    assert (mtype, flags) == (0x1, 0x0)
    assert isinstance(decoded, dict) and decoded["audio"]["rate"] == 16000

    # Simulate server 0x9 response with sequence header (flags=0x3 = has seq & last)
    import gzip
    server_json = gzip.compress(json.dumps({
        "result": {"utterances": [{"text": "拔节期灌溉", "start_time": 100, "definite": True}]}
    }).encode("utf-8"))
    hdr = bytes([0x11, (0x9 << 4) | 0x3, 0x11, 0x00]) + struct.pack(">iI", 1, len(server_json)) + server_json
    state: dict = {}
    evs = ws_adapters.parse_volcengine_frame(hdr, state)
    assert evs == [
        {"type": "result", "segment_id": 100, "text": "拔节期灌溉", "final": True},
        {"type": "end"},
    ]

    err_body = b'{"code":401}'
    err_hdr = bytes([0x11, (0xF << 4) | 0x0, 0x10, 0x00]) + struct.pack(">II", 401, len(err_body)) + err_body
    assert ws_adapters.parse_volcengine_frame(err_hdr, {}) == [{"type": "error", "code": "provider_error"}]


def test_iflytek_rtasr_and_llm_codecs():
    url = ws_adapters.build_iflytek_rtasr_url("app1", "key1", ts=1700000000)
    parsed = urllib.parse.urlparse(url)
    qs = urllib.parse.parse_qs(parsed.query)
    assert parsed.netloc == "rtasr.xfyun.cn"
    assert qs["appid"] == ["app1"] and qs["ts"] == ["1700000000"] and qs["signa"]

    state: dict = {}
    assert ws_adapters.parse_iflytek_rtasr_message({"action": "started", "code": "0"}, state) == [{"type": "ready"}]
    msg = {
        "action": "result",
        "code": "0",
        "data": json.dumps({"seg_id": 0, "cn": {"st": {"type": "0", "rt": [{"ws": [{"cw": [{"w": "水稻"}]}]}]}}}),
    }
    assert ws_adapters.parse_iflytek_rtasr_message(msg, state) == [
        {"type": "result", "segment_id": 0, "text": "水稻", "final": True}
    ]
    assert ws_adapters.parse_iflytek_rtasr_message(msg, state) == []

    llm_url = ws_adapters.build_iflytek_llm_url(
        "app1", "ak1", "sk1", utc="2026-01-01T00:00:00+0800", uuid_str="u1", domain="agri"
    )
    llm_qs = urllib.parse.parse_qs(urllib.parse.urlparse(llm_url).query)
    assert llm_qs["pd"] == ["agri"] and llm_qs["signature"]
    llm_state: dict = {}
    assert ws_adapters.parse_iflytek_llm_message({
        "msg_type": "result",
        "data": {"seg_id": 0, "ls": True, "cn": {"st": {"type": "0", "rt": [{"ws": [{"cw": [{"w": "分蘖"}]}]}]}}},
    }, llm_state) == [
        {"type": "result", "segment_id": 0, "text": "分蘖", "final": True},
        {"type": "end"},
    ]


def test_baidu_protocol_and_rest_transcribe(monkeypatch):
    assert ws_adapters.baidu_auth({"api_key": "bce-token"}) == {
        "mode": "bearer",
        "access_token": "",
        "headers": {"Authorization": "Bearer bce-token"},
    }
    assert "access_token=tok" in ws_adapters.build_baidu_ws_url("sn1", "tok")
    assert ws_adapters.build_baidu_start_frame()["data"]["model"] == "qianfan-asr-v1"
    state: dict = {}
    assert ws_adapters.parse_baidu_message({"type": "MID_TEXT", "result": "追肥", "err_no": 0}, state) == [
        {"type": "result", "segment_id": 0, "text": "追肥", "final": False}
    ]
    assert ws_adapters.parse_baidu_message({"type": "FIN_TEXT", "result": "追肥十公斤", "err_no": 0}, state) == [
        {"type": "result", "segment_id": 0, "text": "追肥十公斤", "final": True}
    ]

    class FakeResp:
        status_code = 200
        def json(self):
            return {"err_no": 0, "result": ["水稻齐穗期"]}

    import httpx
    wav = stt._pcm_to_wav(_make_pcm(100, 100))
    monkeypatch.setattr(httpx, "post", lambda *args, **kwargs: FakeResp())
    res = ws_adapters.transcribe_baidu_file("a.wav", wav, {}, {"api_key": "bce-token"})
    assert res["text"] == "水稻齐穗期"
    assert res["status"] == "transcribed_unreviewed"


def test_deepgram_protocol_and_rest_transcribe(monkeypatch):
    url3 = ws_adapters.build_deepgram_url(model="nova-3", keyterms=["Sentinel-2", "NDVI"], live=True)
    assert "keyterm=Sentinel-2" in url3 and "encoding=linear16" in url3
    url2 = ws_adapters.build_deepgram_url(model="nova-2", keyterms=["WOFOST"], live=False)
    assert "keywords=WOFOST%3A2" in url2 and url2.startswith("https://")

    state: dict = {}
    assert ws_adapters.parse_deepgram_message({
        "type": "Results",
        "is_final": True,
        "channel": {"alternatives": [{"transcript": "LAI inversion"}]},
    }, state) == [{"type": "result", "segment_id": 0, "text": "LAI inversion", "final": True}]

    import httpx
    wav = stt._pcm_to_wav(_make_pcm(100, 100))

    class AuthErr:
        status_code = 401
        def json(self):
            return {}

    monkeypatch.setattr(httpx, "post", lambda *args, **kwargs: AuthErr())
    with pytest.raises(MediaError) as exc:
        ws_adapters.transcribe_deepgram_file("a.wav", wav, {}, {"api_key": "bad"})
    assert exc.value.code == "cloud_auth_failed"


def test_openai_resampler_realtime_and_rest_protocols(monkeypatch):
    pcm16 = _make_pcm(1000, 20)  # 320 samples = 640 bytes @ 16kHz
    pcm24 = ws_adapters.resample_pcm16_16k_to_24k(pcm16)
    assert len(pcm24) == 480 * 2  # 480 samples @ 24kHz

    upd = ws_adapters.build_openai_session_update("gpt-live-transcribe", keyterms=["NDVI", "<bad>", "拔节期"])
    tx = upd["session"]["audio"]["input"]["transcription"]
    assert tx["model"] == "gpt-live-transcribe"
    assert tx["keywords"] == ["NDVI", "拔节期"]

    state: dict = {}
    assert ws_adapters.parse_openai_event({"type": "session.updated"}, state) == [{"type": "ready"}]
    assert ws_adapters.parse_openai_event({"type": "session.updated"}, state) == []
    assert ws_adapters.parse_openai_event({
        "type": "conversation.item.input_audio_transcription.delta",
        "delta": "拔节",
    }, state) == [{"type": "result", "segment_id": 0, "text": "拔节", "final": False}]
    assert ws_adapters.parse_openai_event({
        "type": "conversation.item.input_audio_transcription.completed",
        "transcript": "拔节期",
    }, state) == [{"type": "result", "segment_id": 0, "text": "拔节期", "final": True}]

    import httpx
    captured: list[dict] = []

    class FakeResp:
        status_code = 200
        def json(self):
            return {"text": "水稻分蘖"}

    def fake_post(url, **kwargs):
        captured.append({"url": url, **kwargs})
        return FakeResp()

    wav = stt._pcm_to_wav(pcm16)
    monkeypatch.setattr(httpx, "post", fake_post)
    out = ws_adapters.transcribe_openai_file("a.wav", wav, {}, {"api_key": "sk-o"}, keyterms=["分蘖"])
    assert out["text"] == "水稻分蘖"
    assert ("keywords", "分蘖") in captured[0]["data"]


def test_gemini_live_protocol_helpers():
    assert "key=gk-1" in ws_adapters.build_gemini_live_url("gk-1")
    setup = ws_adapters.build_gemini_setup("gemini-3.5-transcribe-live", keyterms=["Sentinel-2", "LAI"])
    assert setup["setup"]["model"] == "models/gemini-3.5-transcribe-live"
    assert setup["setup"]["inputAudioTranscription"]["customVocabulary"] == ["Sentinel-2", "LAI"]
    chunk = ws_adapters.build_gemini_audio_chunk(b"\x01\x00\x02\x00")
    assert chunk["realtimeInput"]["audio"]["mimeType"] == "audio/pcm;rate=16000"

    state: dict = {}
    assert ws_adapters.parse_gemini_message({"setupComplete": {}}, state) == [{"type": "ready"}]
    assert ws_adapters.parse_gemini_message({
        "serverContent": {"interimInputTranscription": {"text": "遥感"}}
    }, state) == [{"type": "result", "segment_id": 0, "text": "遥感", "final": False}]
    assert ws_adapters.parse_gemini_message({
        "serverContent": {"inputTranscription": {"text": "遥感反演"}}
    }, state) == [{"type": "result", "segment_id": 0, "text": "遥感反演", "final": True}]


def test_hotword_packs_sanitization_and_cloud_privacy_boundary():
    from jjkingcode.voice import keyterms

    assert set(keyterms.KEYTERM_PACKS) == {"agri", "rs_gis", "crop_model", "coding"}
    meta = keyterms.keyterm_packs_meta()
    assert [item["id"] for item in meta] == ["agri", "rs_gis", "crop_model", "coding"]
    assert all(item["count"] >= 30 for item in meta)

    assert keyterms.sanitize_keyterms("# comment\n  <bad>\nNDVI\nNDVI\n") == ["bad", "NDVI"]

    cfg = {
        "speech_keyterm_packs": ["rs_gis"],
        "speech_custom_keyterms": ["私密试验田", "籼稻9527"],
        "speech_send_custom_keyterms_to_cloud": False,
    }
    local_terms = keyterms.resolve_speech_keyterms(cfg, cloud=False, limit=60)
    assert "私密试验田" in local_terms
    assert "籼稻9527" in local_terms
    assert "Sentinel-2" in local_terms

    cloud_terms = keyterms.resolve_speech_keyterms(cfg, cloud=True, limit=60)
    assert "私密试验田" not in cloud_terms
    assert "籼稻9527" not in cloud_terms
    assert "Sentinel-2" in cloud_terms

    opted_in = keyterms.resolve_speech_keyterms(
        {**cfg, "speech_send_custom_keyterms_to_cloud": True},
        cloud=True,
        limit=60,
    )
    assert "私密试验田" in opted_in

    skill_terms = keyterms.resolve_speech_keyterms(
        cfg,
        cloud=True,
        limit=120,
        active_skill="agri-structed",
    )
    assert "尿素" in skill_terms
    assert "Sentinel-2" in skill_terms


def test_speech_credential_vault_encrypts_in_db_never_leaks_and_deletes(web_app):
    import sqlite3
    from jjkingcode.web import api

    client, _, root = web_app
    # Borrow test_fastapi_web register/new_session flow via HTTP calls
    reg = client.post("/api/auth/register", json={"username": "vault-owner", "password": "Offline-test-password!"})
    assert reg.status_code == 200, reg.text
    headers = {"X-CSRF-Token": client.cookies["ccsrf"]}
    sess = client.post("/api/sessions", json={"title": "Vault Chat"}, headers=headers)
    assert sess.status_code == 200, sess.text
    sid = sess.json()["session"]["id"]

    # Chat provider key alone never enables cloud speech
    uid = reg.json()["user"]["id"]
    api.get_chat_session(sid, uid).config.update(openai_api_key="chat-only-openai-secret")

    put_no_activate = client.put(
        "/api/speech/credentials/volcengine",
        headers=headers,
        json={
            "session_id": sid,
            "credentials": {"app_id": "12345", "access_key": "super-secret-volc"},
            "activate": False,
        },
    )
    assert put_no_activate.status_code == 200, put_no_activate.text
    cap1 = put_no_activate.json()
    assert cap1["selected"] == "xasr_local"
    assert cap1["live"]["selected"] == "xasr_local"
    volc1 = next(item for item in cap1["backends"] if item["id"] == "volcengine")
    assert volc1["configured"] is True
    assert volc1["verified"] is False
    assert volc1["cloud_consent_granted"] is False
    assert volc1["target_fingerprint"].startswith("volcengine|")

    # Secrets must never appear in capabilities or /api/config responses
    assert "super-secret-volc" not in put_no_activate.text
    cap_get = client.get(f"/api/speech/capabilities?session_id={sid}")
    assert cap_get.status_code == 200
    assert "super-secret-volc" not in cap_get.text
    cfg_get = client.get(f"/api/config?session_id={sid}")
    assert cfg_get.status_code == 200
    assert "super-secret-volc" not in cfg_get.text

    # DB row must be encrypted with enc:v1:
    with sqlite3.connect(root / "web.sqlite3") as conn:
        row = conn.execute(
            "SELECT api_key FROM api_credentials WHERE user_id = ? AND provider = ?",
            (uid, "speech:volcengine"),
        ).fetchone()
    assert row is not None
    assert row[0].startswith("enc:v1:")
    assert "super-secret-volc" not in row[0]

    # activate=True + confirm_cloud_target=True persists one-time consent for that exact target
    put_activate = client.put(
        "/api/speech/credentials/volcengine",
        headers=headers,
        json={
            "session_id": sid,
            "credentials": {"app_id": "12345", "access_key": "super-secret-volc"},
            "activate": True,
            "confirm_cloud_target": True,
            "target_fingerprint": volc1["target_fingerprint"],
        },
    )
    assert put_activate.status_code == 200
    cap_act = put_activate.json()
    assert cap_act["selected"] == "volcengine"
    assert cap_act["cloud_consent_required"] is False
    volc_act = next(item for item in cap_act["backends"] if item["id"] == "volcengine")
    assert volc_act["cloud_consent_granted"] is True
    fp1 = volc_act["target_fingerprint"]

    # Changing target parameters invalidates prior target consent automatically
    put_changed = client.put(
        "/api/speech/credentials/volcengine",
        headers=headers,
        json={
            "session_id": sid,
            "credentials": {"resource_id": "volc.bigasr.sauc.concurrent"},
            "activate": True,
            "confirm_cloud_target": False,
        },
    )
    assert put_changed.status_code == 200
    cap_chg = put_changed.json()
    volc_chg = next(item for item in cap_chg["backends"] if item["id"] == "volcengine")
    assert volc_chg["target_fingerprint"] != fp1
    assert volc_chg["cloud_consent_granted"] is False
    assert cap_chg["cloud_consent_required"] is True

    # DELETE clears DB row, resets persisted consent target, and falls back to whisper_local
    deleted = client.delete(
        f"/api/speech/credentials/volcengine?session_id={sid}",
        headers=headers,
    )
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["selected"] == "xasr_local"
    assert api.get_chat_session(sid, uid).config.get("speech_cloud_consent_target", "") == ""
    volc2 = next(item for item in deleted.json()["backends"] if item["id"] == "volcengine")
    assert volc2["configured"] is False
    with sqlite3.connect(root / "web.sqlite3") as conn:
        row2 = conn.execute(
            "SELECT api_key FROM api_credentials WHERE user_id = ? AND provider = ?",
            (uid, "speech:volcengine"),
        ).fetchone()
    assert row2 is None


def test_local_xasr_slot_is_shared_and_released_after_worker_close(monkeypatch, tmp_path):
    from jjkingcode.voice import asr_backends

    monkeypatch.setenv(xasr.MODEL_DIR_ENV, str(tmp_path))
    for name in xasr.MODEL_FILES:
        (tmp_path / name).write_bytes(b"model-placeholder")
    launched = []
    monkeypatch.setattr(StreamingRecognizer, "start", lambda self, value: launched.append(value))
    close = StreamingRecognizer._close
    active = xasr.XasrWorker()
    active.start()
    try:
        with pytest.raises(MediaError) as busy:
            asr_backends._local_transcribe("clip.wav", stt._pcm_to_wav(_make_pcm(2500, 100)), {})
        assert busy.value.code == "speech_busy"
        def not_confirmed(worker):
            if worker is active:
                raise SpeechFailure("service_unavailable")
            close(worker)
        with monkeypatch.context() as patch:
            patch.setattr(StreamingRecognizer, "_close", not_confirmed)
            with pytest.raises(SpeechFailure):
                active.close()
            other = xasr.XasrWorker()
            try:
                with pytest.raises(SpeechFailure) as quota:
                    other.start()
                assert quota.value.code == "quota_exceeded"
            finally:
                other.close()
        assert launched == [(str(tmp_path), True)]
    finally:
        active.close()
    next_worker = xasr.XasrWorker()
    try:
        next_worker.start()
        assert len(launched) == 2
    finally:
        next_worker.close()


def test_dashscope_file_prefers_dedicated_speech_key_and_chat_reuse_requires_opt_in(monkeypatch):
    from jjkingcode.voice import asr_backends, qwen_asr

    seen_keys: list[str] = []

    def fake_qwen_transcribe(filename: str, data: bytes, scoped_cfg: dict) -> dict:
        seen_keys.append(scoped_cfg.get("dashscope_api_key", ""))
        return {"text": "ok", "segments": [{"raw": "ok"}], "processor": "cloud_asr", "complete": True, "status": "transcribed_unreviewed"}

    monkeypatch.setattr(qwen_asr, "transcribe", fake_qwen_transcribe)
    monkeypatch.setattr(asr_backends, "_has_websockets", lambda: True)
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    cfg = {
        "dashscope_api_key": "legacy-key",
        "_speech_credentials": {"dashscope": {"api_key": "dedicated-speech-key"}},
    }
    asr_backends._dashscope_file("a.wav", b"wav", cfg)
    assert seen_keys == ["dedicated-speech-key"]

    # Chat API keys alone must NOT configure speech unless user opted in via speech_reuse_llm_keys
    chat_only = {"qwen_api_key": "qwen-chat-only", "openai_api_key": "openai-chat-only"}
    ds_pub = asr_backends.BACKENDS["dashscope"].public(chat_only)
    oa_pub = asr_backends.BACKENDS["openai_asr"].public(chat_only)
    assert ds_pub["configured"] is False
    assert ds_pub["reused_llm_key"] is False
    assert ds_pub["llm_key_available"] is True
    assert oa_pub["configured"] is False
    assert oa_pub["llm_key_available"] is True

    opted_in = {**chat_only, "speech_reuse_llm_keys": ["dashscope", "openai_asr"]}
    ds_opt = asr_backends.BACKENDS["dashscope"].public(opted_in)
    oa_opt = asr_backends.BACKENDS["openai_asr"].public(opted_in)
    assert ds_opt["configured"] is True
    assert ds_opt["reused_llm_key"] is True
    assert oa_opt["configured"] is True
    assert oa_opt["reused_llm_key"] is True
