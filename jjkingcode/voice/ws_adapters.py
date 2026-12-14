"""Pure speech protocol codecs and isolated subprocess WS/REST adapters.

Every vendor protocol builder/parser is a pure, offline-testable function.
Live WebSocket streaming runs inside a killable spawn subprocess (same watchdog
and 512 MiB RLIMIT_AS envelope as streaming_asr.py) using `websockets`.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import datetime as dt
import gzip
import hashlib
import hmac
import json
import os
from pathlib import Path
import queue
import re
import struct
import time
import urllib.parse
import uuid
import zlib

from jjkingcode.common.media import MediaError
from .pcm import SAMPLE_RATE
from .stt import _audio_file_to_compact_audio, _audio_file_to_pcm, _pcm_to_wav, split_pcm_chunks
from .streaming_asr import (
    MAX_AUDIO_BYTES,
    MAX_SEGMENT_CHARS,
    MAX_TEXT_CHARS,
    MAX_TRANSCRIPT_CHARS,
    SpeechFailure,
    StreamingRecognizer,
)

# ── Single-source vendor endpoints & defaults ────────────────────────────
DEFAULT_DASHSCOPE_MODEL = "qwen-audio-3.1-asr-flash-streaming"
DEFAULT_DASHSCOPE_REGION = "cn-beijing"
DASHSCOPE_REGION_ENV = "JJKINGCODE_DASHSCOPE_REGION"
DEFAULT_VOLCENGINE_RESOURCE_ID = "volc.seedasr.sauc.duration"
VOLCENGINE_WS_URL = "wss://openspeech.bytedance.com/api/v3/sauc/bigmodel_async"
IFLYTEK_RTASR_WS_URL = "wss://rtasr.xfyun.cn/v1/ws"
IFLYTEK_LLM_WS_URL = "wss://office-api-ast-dx.iflyaisol.com/ast/communicate/v1"
DEFAULT_BAIDU_MODEL = "qianfan-asr-v1"
BAIDU_OAUTH_URL = "https://aip.baidubce.com/oauth/2.0/token"
BAIDU_WS_URL = "wss://aip.baidubce.com/ws/2.0/speech/publiccloudspeech/v1/asr"
BAIDU_REST_URL = "https://aip.baidubce.com/rest/2.0/speech/publiccloudspeech/v1/asr/topspeed"
DEFAULT_DEEPGRAM_MODEL = "nova-3"
DEFAULT_DEEPGRAM_LANGUAGE = "multi"
DEEPGRAM_HOST = "api.deepgram.com"
DEFAULT_OPENAI_LIVE_MODEL = "gpt-live-transcribe"
DEFAULT_OPENAI_FILE_MODEL = "gpt-transcribe"
OPENAI_REALTIME_URL = "wss://api.openai.com/v1/realtime?intent=transcription"
OPENAI_REST_URL = "https://api.openai.com/v1/audio/transcriptions"
DEFAULT_GEMINI_LIVE_MODEL = "models/gemini-transcribe-live-1"
DEFAULT_GEMINI_FILE_MODEL = "gemini-3.8-flash"
GEMINI_LIVE_HOST = "generativelanguage.googleapis.com"
MAX_VOLC_DECOMPRESSED_BYTES = 2 * 1024 * 1024
BAIDU_HTTP_TIMEOUT_S = 60.0
BAIDU_CHUNK_SECONDS = 50
DEEPGRAM_HTTP_TIMEOUT_S = 60.0
DEEPGRAM_CHUNK_SECONDS = 120
OPENAI_HTTP_TIMEOUT_S = 90.0
OPENAI_CHUNK_SECONDS = 300
GEMINI_HTTP_TIMEOUT_S = 120.0
GEMINI_INLINE_MAX_BYTES = 15 * 1024 * 1024
GEMINI_CHUNK_SECONDS = 1800
GEMINI_MIN_CHUNK_SECONDS = 600


@contextlib.contextmanager
def _http_post_session(timeout: float):
    """Reuse an httpx.Client connection pool while honoring monkeypatched httpx.post."""
    import httpx
    try:
        import httpx._api as _httpx_api
        orig = getattr(_httpx_api, "post", None)
    except Exception:
        orig = None
    if (orig is not None and httpx.post is not orig) or not hasattr(httpx, "Client"):
        yield httpx.post
        return
    with httpx.Client(timeout=timeout) as client:
        yield client.post

_DNS_LABEL_RE = re.compile(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?")


# ── Pure helpers & resampler ──────────────────────────────────────────────

def resample_pcm16_16k_to_24k(pcm: bytes) -> bytes:
    """Upsample 16 kHz mono int16 PCM to 24 kHz using 2:3 linear interpolation."""
    n_in = len(pcm) // 2
    if n_in <= 0:
        return b""
    n_out = (n_in * 3) // 2
    if n_out <= 0:
        return b""
    try:
        import numpy as np
    except ImportError:
        np = None  # type: ignore[assignment]
    if np is not None:
        samples = np.frombuffer(pcm, dtype="<i2", count=n_in).astype(np.float64)
        j = np.arange(n_out, dtype=np.float64)
        pos = (j * 2.0) / 3.0
        idx = pos.astype(np.intp)
        frac = pos - idx
        s0 = samples[idx]
        s1 = samples[np.minimum(idx + 1, n_in - 1)]
        return np.clip(np.rint(s0 + (s1 - s0) * frac), -32768, 32767).astype("<i2").tobytes()
    samples = struct.unpack(f"<{n_in}h", pcm[: n_in * 2])
    out = []
    for j in range(n_out):
        pos = (j * 2.0) / 3.0
        idx = int(pos)
        frac = pos - idx
        s0 = samples[idx]
        s1 = samples[idx + 1] if idx + 1 < n_in else s0
        val = int(round(s0 + (s1 - s0) * frac))
        if val > 32767:
            val = 32767
        elif val < -32768:
            val = -32768
        out.append(val)
    return struct.pack(f"<{len(out)}h", *out)


def _normalize_credentials(credentials: dict | str | None) -> dict[str, str]:
    if isinstance(credentials, str):
        return {"api_key": credentials} if credentials else {}
    if isinstance(credentials, dict):
        return {str(k): str(v) for k, v in credentials.items() if v is not None and str(v) != ""}
    return {}


# ── 1. DashScope Inference WS ─────────────────────────────────────────────

def build_dashscope_url(workspace_id: str = "", *, region: str = "") -> str:
    workspace = workspace_id.strip()
    # Only single DNS labels may vary. The scheme, host suffix and path are fixed.
    if workspace and not _DNS_LABEL_RE.fullmatch(workspace):
        raise ValueError("DashScope Workspace ID 必须是长度不超过 63 的单个 DNS 标签。")
    reg = (region or os.environ.get(DASHSCOPE_REGION_ENV, "") or DEFAULT_DASHSCOPE_REGION).strip().lower()
    if not _DNS_LABEL_RE.fullmatch(reg):
        raise ValueError("DashScope Region 必须是有效的地域标签。")
    host = f"{workspace.lower()}.{reg}.maas.aliyuncs.com" if workspace else "dashscope.aliyuncs.com"
    return f"wss://{host}/api-ws/v1/inference"


def build_dashscope_headers(credentials: dict[str, str]) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {credentials['api_key']}"}
    ws = credentials.get("workspace_id", "").strip()
    if ws:
        headers["X-DashScope-WorkSpace"] = ws
    return headers


def build_dashscope_run_task(
    task_id: str,
    model: str = DEFAULT_DASHSCOPE_MODEL,
    keyterms: list[str] | None = None,
    vocabulary_id: str = "",
) -> dict:
    terms = list(keyterms or [])[:50]
    params: dict = {"format": "pcm", "sample_rate": 16000}
    vid = vocabulary_id.strip()
    if vid:
        params["vocabulary_id"] = vid
    elif terms:
        params["vocabulary"] = {term: 4 for term in terms}
    payload: dict = {
        "task_group": "audio",
        "task": "asr",
        "function": "recognition",
        "model": model or DEFAULT_DASHSCOPE_MODEL,
        "parameters": params,
        "input": {},
    }
    if terms and not vid:
        payload["input"]["context"] = [
            {
                "role": "user",
                "content": [{"type": "input_text", "text": ", ".join(terms)}],
            }
        ]
    return {
        "header": {"action": "run-task", "task_id": task_id, "streaming": "duplex"},
        "payload": payload,
    }


def build_dashscope_finish_task(task_id: str) -> dict:
    return {
        "header": {"action": "finish-task", "task_id": task_id, "streaming": "duplex"},
        "payload": {"input": {}},
    }


def parse_dashscope_event(msg: dict, state: dict) -> list[dict]:
    if not isinstance(msg, dict):
        return []
    event = (msg.get("header") or {}).get("event")
    if event == "task-started":
        return [{"type": "ready"}]
    if event == "task-finished":
        return [{"type": "end"}]
    if event == "task-failed":
        return [{"type": "error", "code": "provider_error"}]
    if event != "result-generated":
        return []
    sentence = ((msg.get("payload") or {}).get("output") or {}).get("sentence")
    if not isinstance(sentence, dict):
        return []
    text = sentence.get("text", "")
    if not isinstance(text, str) or not text:
        return []
    done = state.setdefault("done", set())
    raw_id = sentence.get("sentence_id", sentence.get("begin_time"))
    seg_id = raw_id if isinstance(raw_id, int) and 0 <= raw_id <= 2**31 - 1 else state.get("seg", 0)
    if seg_id in done:
        return []
    final = bool(sentence.get("sentence_end") is True or sentence.get("end_time") is not None)
    if final:
        done.add(seg_id)
        state["seg"] = state.get("seg", 0) + 1
    return [{"type": "result", "segment_id": seg_id, "text": text, "final": final}]


# ── 2. Volcengine / Doubao v3 Binary WS ───────────────────────────────────

def build_volcengine_headers(credentials: dict[str, str], req_id: str | None = None) -> dict[str, str]:
    headers = {
        "X-Api-App-Key": credentials["app_id"],
        "X-Api-Access-Key": credentials["access_key"],
        "X-Api-Resource-Id": credentials.get("resource_id") or DEFAULT_VOLCENGINE_RESOURCE_ID,
        "X-Api-Request-Id": req_id or str(uuid.uuid4()),
        "X-Api-Sequence": "-1",
    }
    return headers


def encode_volc_frame(
    msg_type: int,
    flags: int,
    payload: dict | bytes,
    *,
    is_json: bool = True,
    compress: bool = True,
) -> bytes:
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8") if is_json else bytes(payload)
    body = gzip.compress(raw) if compress else raw
    ser = 0x1 if is_json else 0x0
    comp = 0x1 if compress else 0x0
    header = bytes([
        0x11,
        ((msg_type & 0x0F) << 4) | (flags & 0x0F),
        ((ser & 0x0F) << 4) | (comp & 0x0F),
        0x00,
    ])
    return header + struct.pack(">I", len(body)) + body


def decode_volc_frame(raw: bytes) -> tuple[int, int, dict | bytes]:
    if len(raw) < 8:
        raise ValueError("Volcengine frame too short")
    hdr_bytes = (raw[0] & 0x0F) * 4
    if hdr_bytes < 4 or len(raw) < hdr_bytes:
        raise ValueError("Volcengine frame header truncated")
    msg_type = (raw[1] >> 4) & 0x0F
    flags = raw[1] & 0x0F
    ser = (raw[2] >> 4) & 0x0F
    comp = raw[2] & 0x0F
    offset = hdr_bytes
    if msg_type == 0xF:
        # 4B error code + 4B size
        offset += 4
    elif msg_type == 0x9 and flags in (0x1, 0x3):
        offset += 4  # sequence number
    if len(raw) < offset + 4:
        raise ValueError("Volcengine frame header missing payload length")
    size = struct.unpack_from(">I", raw, offset)[0]
    offset += 4
    if size > MAX_VOLC_DECOMPRESSED_BYTES or len(raw) < offset + size:
        raise ValueError("Volcengine frame body truncated or oversized")
    body = raw[offset : offset + size]
    if comp == 0x1:
        decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
        out = decomp.decompress(body, MAX_VOLC_DECOMPRESSED_BYTES + 1)
        if len(out) > MAX_VOLC_DECOMPRESSED_BYTES or decomp.unconsumed_tail:
            raise ValueError("Volcengine compressed payload exceeds size limit")
        tail = decomp.flush()
        if len(out) + len(tail) > MAX_VOLC_DECOMPRESSED_BYTES:
            raise ValueError("Volcengine compressed payload exceeds size limit")
        body = out + tail
    if ser == 0x1:
        return msg_type, flags, json.loads(body.decode("utf-8"))
    return msg_type, flags, body


def build_volcengine_start_payload(uid: str = "jjkingcode", keyterms: list[str] | None = None) -> dict:
    req: dict = {
        "model_name": "bigmodel",
        "enable_itn": True,
        "enable_punc": True,
        "show_utterances": True,
    }
    terms = list(keyterms or [])[:40]
    if terms:
        req["corpus"] = {
            "context": json.dumps({"hotwords": [{"word": w} for w in terms]}, ensure_ascii=False),
        }
    return {
        "user": {"uid": uid},
        "audio": {"format": "pcm", "codec": "raw", "rate": 16000, "bits": 16, "channel": 1},
        "request": req,
    }


def parse_volcengine_frame(raw: bytes, state: dict) -> list[dict]:
    msg_type, flags, payload = decode_volc_frame(raw)
    if msg_type == 0xF:
        return [{"type": "error", "code": "provider_error"}]
    if msg_type != 0x9 or not isinstance(payload, dict):
        return []
    events: list[dict] = []
    done = state.setdefault("done", set())
    result = payload.get("result") or {}
    utterances = result.get("utterances")
    if isinstance(utterances, list) and utterances:
        for idx, utt in enumerate(utterances):
            if not isinstance(utt, dict):
                continue
            text = utt.get("text", "")
            if not isinstance(text, str) or not text:
                continue
            seg_id = utt.get("start_time") if isinstance(utt.get("start_time"), int) and utt["start_time"] >= 0 else idx
            if seg_id in done:
                continue
            final = bool(utt.get("definite") is True)
            events.append({"type": "result", "segment_id": seg_id, "text": text, "final": final})
            if final:
                done.add(seg_id)
    elif isinstance(result.get("text"), str) and result["text"]:
        seg_id = state.get("seg", 0)
        final = bool(flags & 0x02)
        if seg_id not in done:
            events.append({"type": "result", "segment_id": seg_id, "text": result["text"], "final": final})
            if final:
                done.add(seg_id)
    if flags & 0x02:
        events.append({"type": "end"})
    return events


# ── 3. iFlytek Standard RTASR & LLM RTASR ─────────────────────────────────

def build_iflytek_rtasr_url(app_id: str, api_key: str, *, ts: int | None = None) -> str:
    ts_str = str(int(time.time()) if ts is None else ts)
    md5_hex = hashlib.md5((app_id + ts_str).encode("utf-8")).hexdigest()
    signa = base64.b64encode(
        hmac.new(api_key.encode("utf-8"), md5_hex.encode("utf-8"), hashlib.sha1).digest()
    ).decode("ascii")
    return f"{IFLYTEK_RTASR_WS_URL}?" + urllib.parse.urlencode({
        "appid": app_id,
        "ts": ts_str,
        "signa": signa,
    })


def _extract_iflytek_st_text(st: dict) -> str:
    parts = []
    for rt in st.get("rt") or []:
        for ws in rt.get("ws") or []:
            for cw in ws.get("cw") or []:
                w = cw.get("w")
                if isinstance(w, str):
                    parts.append(w)
    return "".join(parts)


def parse_iflytek_rtasr_message(msg: dict, state: dict) -> list[dict]:
    if not isinstance(msg, dict):
        return []
    action = msg.get("action")
    if action == "started":
        return [{"type": "ready"}]
    if action == "error" or (msg.get("code") not in (None, "0", 0)):
        return [{"type": "error", "code": "provider_error"}]
    if action != "result":
        return []
    raw_data = msg.get("data")
    data = json.loads(raw_data) if isinstance(raw_data, str) else raw_data
    if not isinstance(data, dict):
        return []
    st = (data.get("cn") or {}).get("st") or {}
    text = _extract_iflytek_st_text(st)
    if not text:
        return []
    final = st.get("type") == "0"
    seg_id = data.get("seg_id")
    if not isinstance(seg_id, int) or seg_id < 0:
        seg_id = state.get("seg", 0)
    done = state.setdefault("done", set())
    if seg_id in done:
        return []
    if final:
        done.add(seg_id)
        state["seg"] = max(state.get("seg", 0) + 1, seg_id + 1)
    return [{"type": "result", "segment_id": seg_id, "text": text, "final": final}]


def build_iflytek_llm_url(
    app_id: str,
    access_key_id: str,
    access_key_secret: str,
    *,
    utc: str | None = None,
    uuid_str: str | None = None,
    domain: str = "",
) -> str:
    utc_val = utc or dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%dT%H:%M:%S+0800")
    params: dict[str, str] = {
        "accessKeyId": access_key_id,
        "appId": app_id,
        "audio_encode": "pcm_s16le",
        "lang": "autodialect",
        "samplerate": "16000",
        "utc": utc_val,
        "uuid": uuid_str or uuid.uuid4().hex,
    }
    if domain:
        params["pd"] = domain
    base_str = urllib.parse.urlencode(sorted(params.items()))
    sig = base64.b64encode(
        hmac.new(access_key_secret.encode("utf-8"), base_str.encode("utf-8"), hashlib.sha1).digest()
    ).decode("ascii")
    params["signature"] = sig
    return f"{IFLYTEK_LLM_WS_URL}?" + urllib.parse.urlencode(sorted(params.items()))


def parse_iflytek_llm_message(msg: dict, state: dict) -> list[dict]:
    if not isinstance(msg, dict):
        return []
    mtype = msg.get("msg_type")
    if mtype == "action":
        data = msg.get("data") or {}
        if data.get("action") == "started" or msg.get("code") in ("0", 0):
            return [{"type": "ready"}]
    if mtype == "error":
        return [{"type": "error", "code": "provider_error"}]
    if mtype != "result":
        return []
    data = msg.get("data")
    if not isinstance(data, dict):
        return []
    events: list[dict] = []
    st = (data.get("cn") or {}).get("st") or {}
    text = _extract_iflytek_st_text(st)
    if text:
        final = st.get("type") == "0"
        seg_id = data.get("seg_id")
        if not isinstance(seg_id, int) or seg_id < 0:
            seg_id = state.get("seg", 0)
        done = state.setdefault("done", set())
        if seg_id not in done:
            events.append({"type": "result", "segment_id": seg_id, "text": text, "final": final})
            if final:
                done.add(seg_id)
                state["seg"] = max(state.get("seg", 0) + 1, seg_id + 1)
    if data.get("ls") is True:
        events.append({"type": "end"})
    return events


# ── 4. Baidu Speech (Qianfan LLM WS + Topspeed REST) ──────────────────────

def _parse_json_response(resp, provider_label: str) -> dict:
    try:
        body = resp.json()
    except (ValueError, TypeError) as exc:
        raise MediaError(f"{provider_label} 语音返回格式无效；原附件已保留。", code="invalid_cloud_output", status=502) from exc
    if not isinstance(body, dict):
        raise MediaError(f"{provider_label} 语音返回格式无效；原附件已保留。", code="invalid_cloud_output", status=502)
    return body


def baidu_auth(credentials: dict[str, str]) -> dict:
    if credentials.get("api_key"):
        return {
            "mode": "bearer",
            "access_token": "",
            "headers": {"Authorization": f"Bearer {credentials['api_key']}"},
        }
    cid = credentials.get("client_id", "")
    csec = credentials.get("client_secret", "")
    if not (cid and csec):
        raise SpeechFailure("not_configured")
    import httpx
    resp = httpx.post(
        BAIDU_OAUTH_URL,
        params={"grant_type": "client_credentials", "client_id": cid, "client_secret": csec},
        timeout=10.0,
    )
    if resp.status_code != 200:
        raise SpeechFailure("provider_error")
    token = (_parse_json_response(resp, "百度") or {}).get("access_token", "")
    if not token:
        raise SpeechFailure("provider_error")
    return {"mode": "token", "access_token": token, "headers": {}}


def build_baidu_ws_url(sn: str, access_token: str = "") -> str:
    params = {"sn": sn}
    if access_token:
        params["access_token"] = access_token
    return f"{BAIDU_WS_URL}?" + urllib.parse.urlencode(params)


def build_baidu_start_frame() -> dict:
    return {"type": "START", "data": {"model": DEFAULT_BAIDU_MODEL, "format": "pcm", "sample": 16000}}


def parse_baidu_message(msg: dict, state: dict) -> list[dict]:
    if not isinstance(msg, dict):
        return []
    err_no = msg.get("err_no")
    if err_no not in (None, 0):
        return [{"type": "error", "code": "provider_error"}]
    mtype = msg.get("type")
    if mtype not in ("MID_TEXT", "FIN_TEXT"):
        return []
    text = msg.get("result", "")
    if not isinstance(text, str) or not text:
        return []
    seg_id = state.get("seg", 0)
    final = mtype == "FIN_TEXT"
    done = state.setdefault("done", set())
    if seg_id in done:
        return []
    if final:
        done.add(seg_id)
        state["seg"] = seg_id + 1
    return [{"type": "result", "segment_id": seg_id, "text": text, "final": final}]


def _transcribe_wav_chunks(pcm: bytes, transcribe_chunk, *, chunk_seconds: int = 50) -> str:
    """Chunk decoded PCM at quiet valleys and concatenate cloud chunk transcripts."""
    chunks = split_pcm_chunks(pcm, chunk_seconds=chunk_seconds, min_chunk_seconds=20)
    parts: list[str] = []
    total_chars = 0
    for chunk in chunks:
        piece = (transcribe_chunk(_pcm_to_wav(chunk)) or "").strip()
        if not piece:
            continue
        total_chars += len(piece) + (1 if parts else 0)
        if total_chars > MAX_TRANSCRIPT_CHARS:
            raise MediaError("识别文字超过 128K 字符上限，请拆分音频。", code="recognition_too_large", status=413)
        parts.append(piece)
    text = "\n".join(parts).strip()
    if not text:
        raise MediaError("云端识别未返回文字，请手工整理。", code="empty_recognition")
    return text


def transcribe_baidu_file(filename: str, data: bytes, config: dict, credentials: dict[str, str]) -> dict:
    del config
    pcm = _audio_file_to_pcm(data, Path(filename).suffix)
    try:
        auth_info = baidu_auth(credentials)
    except SpeechFailure as exc:
        if exc.code == "not_configured":
            raise MediaError("百度语音凭据未配置完整。", code="cloud_not_configured", status=503) from exc
        raise MediaError("百度语音授权失败，请核对凭据。", code="cloud_auth_failed", status=503) from exc
    except MediaError:
        raise
    except Exception as exc:
        raise MediaError("百度语音授权请求失败；原附件已保留。", code="cloud_unavailable", status=503) from exc
    params = {"access_token": auth_info["access_token"]} if auth_info["access_token"] else {}

    with _http_post_session(BAIDU_HTTP_TIMEOUT_S) as post:
        def _call_chunk(wav: bytes) -> str:
            payload = {
                "model": DEFAULT_BAIDU_MODEL,
                "format": "wav",
                "rate": SAMPLE_RATE,
                "channel": 1,
                "speech": base64.b64encode(wav).decode("ascii"),
                "len": len(wav),
            }
            try:
                resp = post(
                    BAIDU_REST_URL,
                    params=params,
                    headers=auth_info["headers"],
                    json=payload,
                    timeout=BAIDU_HTTP_TIMEOUT_S,
                )
            except Exception as exc:
                raise MediaError("百度语音转写请求失败；原附件已保留。", code="cloud_unavailable", status=503) from exc
            if resp.status_code in (401, 403):
                raise MediaError("百度语音授权失败，请核对凭据。", code="cloud_auth_failed", status=503)
            if resp.status_code == 429:
                raise MediaError("百度语音频率或额度受限，请稍后重试。", code="cloud_rate_limited", status=429)
            if resp.status_code != 200:
                raise MediaError("百度语音转写服务返回错误，请核对凭据或额度。", code="cloud_unavailable", status=503)
            body = _parse_json_response(resp, "百度")
            if body.get("err_no") not in (None, 0):
                raise MediaError("百度语音识别失败，请核对参数与权限。", code="cloud_unavailable", status=503)
            res = body.get("result")
            return "".join(res).strip() if isinstance(res, list) else str(res or "").strip()

        text = _transcribe_wav_chunks(pcm, _call_chunk, chunk_seconds=BAIDU_CHUNK_SECONDS)
    return {
        "text": text,
        "segments": [{"raw": text}],
        "processor": "cloud_asr",
        "model": DEFAULT_BAIDU_MODEL,
        "complete": True,
        "status": "transcribed_unreviewed",
    }


# ── 5. Deepgram (Nova-3 / Flux WS + REST) ─────────────────────────────────

def build_deepgram_url(
    model: str = DEFAULT_DEEPGRAM_MODEL,
    language: str = DEFAULT_DEEPGRAM_LANGUAGE,
    keyterms: list[str] | None = None,
    *,
    live: bool = True,
) -> str:
    m = (model or DEFAULT_DEEPGRAM_MODEL).strip()
    pairs: list[tuple[str, str]] = [
        ("model", m),
        ("language", (language or DEFAULT_DEEPGRAM_LANGUAGE).strip()),
    ]
    if live:
        pairs.extend([
            ("encoding", "linear16"),
            ("sample_rate", str(SAMPLE_RATE)),
            ("channels", "1"),
            ("interim_results", "true"),
            ("endpointing", "300"),
        ])
    else:
        pairs.append(("smart_format", "true"))
    terms = list(keyterms or [])[:100]
    if m.startswith("nova-2"):
        for term in terms:
            pairs.append(("keywords", f"{term}:2"))
    else:
        for term in terms:
            pairs.append(("keyterm", term))
    scheme = "wss" if live else "https"
    return f"{scheme}://{DEEPGRAM_HOST}/v1/listen?" + urllib.parse.urlencode(pairs)


def parse_deepgram_message(msg: dict, state: dict) -> list[dict]:
    if not isinstance(msg, dict):
        return []
    mtype = msg.get("type")
    if mtype == "Error":
        return [{"type": "error", "code": "provider_error"}]
    if mtype != "Results":
        return []
    alts = (msg.get("channel") or {}).get("alternatives") or []
    transcript = alts[0].get("transcript", "") if alts and isinstance(alts[0], dict) else ""
    if not isinstance(transcript, str) or not transcript:
        return []
    seg_id = state.get("seg", 0)
    final = bool(msg.get("is_final") or msg.get("speech_final"))
    done = state.setdefault("done", set())
    if seg_id in done:
        return []
    if final:
        done.add(seg_id)
        state["seg"] = seg_id + 1
    return [{"type": "result", "segment_id": seg_id, "text": transcript, "final": final}]


def transcribe_deepgram_file(
    filename: str,
    data: bytes,
    config: dict,
    credentials: dict[str, str],
    keyterms: list[str] | None = None,
) -> dict:
    del config
    pcm = _audio_file_to_pcm(data, Path(filename).suffix)
    model = credentials.get("model") or DEFAULT_DEEPGRAM_MODEL
    language = credentials.get("language") or DEFAULT_DEEPGRAM_LANGUAGE
    url = build_deepgram_url(model=model, language=language, keyterms=keyterms, live=False)

    with _http_post_session(DEEPGRAM_HTTP_TIMEOUT_S) as post:
        def _call_chunk(wav: bytes) -> str:
            try:
                resp = post(
                    url,
                    headers={
                        "Authorization": f"Token {credentials['api_key']}",
                        "Content-Type": "audio/wav",
                    },
                    content=wav,
                    timeout=DEEPGRAM_HTTP_TIMEOUT_S,
                )
            except Exception as exc:
                raise MediaError("Deepgram 转写请求失败；原附件已保留。", code="cloud_unavailable", status=503) from exc
            if resp.status_code in (401, 403):
                raise MediaError("Deepgram 授权失败，请核对 API Key。", code="cloud_auth_failed", status=503)
            if resp.status_code == 429:
                raise MediaError("Deepgram 频率或额度受限，请稍后重试。", code="cloud_rate_limited", status=429)
            if resp.status_code != 200:
                raise MediaError("Deepgram 语音转写失败；原附件已保留。", code="cloud_unavailable", status=503)
            body = _parse_json_response(resp, "Deepgram")
            channels = (body.get("results") or {}).get("channels") or []
            alts = channels[0].get("alternatives") if channels else []
            return (alts[0].get("transcript") or "").strip() if alts else ""

        text = _transcribe_wav_chunks(pcm, _call_chunk, chunk_seconds=DEEPGRAM_CHUNK_SECONDS)
    return {
        "text": text,
        "segments": [{"raw": text}],
        "processor": "cloud_asr",
        "model": model,
        "complete": True,
        "status": "transcribed_unreviewed",
    }


# ── 6. OpenAI Realtime & Transcriptions REST ──────────────────────────────

def build_openai_session_update(
    model: str = DEFAULT_OPENAI_LIVE_MODEL,
    keyterms: list[str] | None = None,
) -> dict:
    m = (model or DEFAULT_OPENAI_LIVE_MODEL).strip()
    tx: dict = {"model": m, "delay": "low"}
    terms = [t for t in (keyterms or [])[:100] if t and not any(c in t for c in ("<", ">", "\r", "\n"))]
    if terms:
        tx["keywords"] = terms
    input_cfg: dict = {
        "format": {"type": "audio/pcm", "rate": 24000},
        "transcription": tx,
    }
    if m == DEFAULT_OPENAI_FILE_MODEL:
        input_cfg["turn_detection"] = {"type": "server_vad"}
    return {
        "type": "session.update",
        "session": {
            "type": "transcription",
            "audio": {"input": input_cfg},
        },
    }


def parse_openai_event(msg: dict, state: dict) -> list[dict]:
    if not isinstance(msg, dict):
        return []
    etype = msg.get("type")
    if etype == "session.updated":
        if not state.get("ready_sent"):
            state["ready_sent"] = True
            return [{"type": "ready"}]
        return []
    if etype == "error":
        return [{"type": "error", "code": "provider_error"}]
    if etype == "conversation.item.input_audio_transcription.delta":
        delta = msg.get("delta", "")
        if not isinstance(delta, str) or not delta:
            return []
        if state.get("ipc_delta"):
            buf_len = state.get("buf_len", 0) + len(delta)
            if buf_len > MAX_SEGMENT_CHARS:
                return [{"type": "error", "code": "backpressure"}]
            state["buf_len"] = buf_len
            return [{"type": "result_delta", "segment_id": state.get("seg", 0), "delta": delta, "final": False}]
        state["buf"] = state.get("buf", "") + delta
        return [{"type": "result", "segment_id": state.get("seg", 0), "text": state["buf"], "final": False}]
    if etype == "conversation.item.input_audio_transcription.completed":
        transcript = msg.get("transcript")
        seg_id = state.get("seg", 0)
        if state.get("ipc_delta"):
            state["buf_len"] = 0
            text = transcript if isinstance(transcript, str) else ""
            state["seg"] = seg_id + 1
            return [{"type": "result", "segment_id": seg_id, "text": text, "final": True}]
        text = transcript if isinstance(transcript, str) and transcript else state.get("buf", "")
        state["buf"] = ""
        if not text:
            return []
        state["seg"] = seg_id + 1
        return [{"type": "result", "segment_id": seg_id, "text": text, "final": True}]
    return []


def transcribe_openai_file(
    filename: str,
    data: bytes,
    config: dict,
    credentials: dict[str, str],
    keyterms: list[str] | None = None,
) -> dict:
    del config
    pcm = _audio_file_to_pcm(data, Path(filename).suffix)
    model = credentials.get("file_model") or DEFAULT_OPENAI_FILE_MODEL
    form_data: list[tuple[str, str]] = [("model", model)]
    terms = [t for t in (keyterms or [])[:100] if t and not any(c in t for c in ("<", ">", "\r", "\n"))]
    if model.startswith("whisper"):
        if terms:
            form_data.append(("prompt", ", ".join(terms[:40])))
    else:
        for term in terms:
            form_data.append(("keywords", term))

    with _http_post_session(OPENAI_HTTP_TIMEOUT_S) as post:
        def _call_chunk(wav: bytes) -> str:
            try:
                resp = post(
                    OPENAI_REST_URL,
                    headers={"Authorization": f"Bearer {credentials['api_key']}"},
                    files={"file": ("audio.wav", wav, "audio/wav")},
                    data=form_data,
                    timeout=OPENAI_HTTP_TIMEOUT_S,
                )
            except Exception as exc:
                raise MediaError("OpenAI 语音转写请求失败；原附件已保留。", code="cloud_unavailable", status=503) from exc
            if resp.status_code in (401, 403):
                raise MediaError("OpenAI 语音授权失败，请核对 API Key。", code="cloud_auth_failed", status=503)
            if resp.status_code == 429:
                raise MediaError("OpenAI 频率或额度受限，请稍后重试。", code="cloud_rate_limited", status=429)
            if resp.status_code != 200:
                raise MediaError("OpenAI 语音转写失败；原附件已保留。", code="cloud_unavailable", status=503)
            return (_parse_json_response(resp, "OpenAI").get("text") or "").strip()

        text = _transcribe_wav_chunks(pcm, _call_chunk, chunk_seconds=OPENAI_CHUNK_SECONDS)
    return {
        "text": text,
        "segments": [{"raw": text}],
        "processor": "cloud_asr",
        "model": model,
        "complete": True,
        "status": "transcribed_unreviewed",
    }


# ── 7. Google Gemini Live WS ──────────────────────────────────────────────

def build_gemini_live_url(api_key: str) -> str:
    return (
        f"wss://{GEMINI_LIVE_HOST}/ws/"
        "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent?"
        + urllib.parse.urlencode({"key": api_key})
    )


def transcribe_gemini_file(
    filename: str,
    data: bytes,
    config: dict,
    credentials: dict[str, str],
    keyterms: list[str] | None = None,
) -> dict:
    """Transcribe an uploaded audio file via Gemini REST generateContent inline_data."""
    del config
    api_key = str(credentials.get("api_key") or "").strip()
    if not api_key:
        raise MediaError("Gemini 凭据未配置完整。", code="cloud_not_configured", status=503)
    file_model = (credentials.get("file_model") or "").strip()
    if not file_model:
        candidate = (credentials.get("model") or "").strip()
        file_model = candidate if candidate and "live" not in candidate.lower() else DEFAULT_GEMINI_FILE_MODEL
    model_path = file_model if file_model.startswith("models/") else f"models/{file_model}"
    url = f"https://{GEMINI_LIVE_HOST}/v1beta/{model_path}:generateContent"

    terms = [t for t in (keyterms or [])[:100] if t and not any(c in t for c in ("\r", "\n"))]
    prompt_text = "请逐字转写这段音频中的全部语音内容，保留原意、数字、日期、农事操作和农药化肥名称，并添加合理标点；只输出转写正文，不要添加解释或总结。"
    if terms:
        prompt_text += f"\n参考词表：{', '.join(terms)}"

    with _http_post_session(GEMINI_HTTP_TIMEOUT_S) as post:
        def _call_inline(audio_payload: bytes, fmt: str) -> str:
            body = {
                "contents": [{
                    "role": "user",
                    "parts": [
                        {"text": prompt_text},
                        {"inline_data": {
                            "mime_type": f"audio/{fmt}",
                            "data": base64.b64encode(audio_payload).decode("ascii"),
                        }},
                    ],
                }],
                "generationConfig": {"temperature": 0},
            }
            try:
                resp = post(
                    url,
                    headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                    json=body,
                    timeout=GEMINI_HTTP_TIMEOUT_S,
                )
            except Exception as exc:
                raise MediaError("Gemini 语音转写请求失败；原附件已保留。", code="cloud_unavailable", status=503) from exc
            if resp.status_code in (401, 403):
                raise MediaError("Gemini 授权失败，请核对 API Key。", code="cloud_auth_failed", status=503)
            if resp.status_code == 429:
                raise MediaError("Gemini 频率或额度受限，请稍后重试。", code="cloud_rate_limited", status=429)
            if resp.status_code != 200:
                raise MediaError("Gemini 语音转写失败；原附件已保留。", code="cloud_unavailable", status=503)
            parsed = _parse_json_response(resp, "Gemini")
            candidates = parsed.get("candidates") or []
            parts = ((candidates[0].get("content") or {}).get("parts") or []) if candidates else []
            return "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()

        suffix = Path(filename).suffix
        parts: list[str] = []
        try:
            compact_bytes, fmt = _audio_file_to_compact_audio(data, suffix, max_output_bytes=GEMINI_INLINE_MAX_BYTES)
            single = _call_inline(compact_bytes, fmt)
            if single:
                parts.append(single)
        except MediaError as exc:
            if exc.code != "audio_too_long":
                raise
            pcm = _audio_file_to_pcm(data, suffix)
            total_chars = 0
            for chunk in split_pcm_chunks(pcm, chunk_seconds=GEMINI_CHUNK_SECONDS, min_chunk_seconds=GEMINI_MIN_CHUNK_SECONDS):
                c_bytes, c_fmt = _audio_file_to_compact_audio(_pcm_to_wav(chunk), ".wav", max_output_bytes=GEMINI_INLINE_MAX_BYTES)
                piece = _call_inline(c_bytes, c_fmt)
                if piece:
                    total_chars += len(piece) + (1 if parts else 0)
                    if total_chars > MAX_TRANSCRIPT_CHARS:
                        raise MediaError("识别文字超过 128K 字符上限，请拆分音频。", code="recognition_too_large", status=413) from exc
                    parts.append(piece)

    text = "\n".join(parts).strip()
    if not text:
        raise MediaError("云端识别未返回文字，请手工整理。", code="empty_recognition")
    if len(text) > MAX_TRANSCRIPT_CHARS:
        raise MediaError("识别文字超过 128K 字符上限，请拆分音频。", code="recognition_too_large", status=413)
    return {
        "text": text,
        "segments": [{"raw": text}],
        "processor": "cloud_asr",
        "model": file_model,
        "complete": True,
        "status": "transcribed_unreviewed",
    }


def build_gemini_setup(
    model: str = DEFAULT_GEMINI_LIVE_MODEL,
    keyterms: list[str] | None = None,
) -> dict:
    m = (model or DEFAULT_GEMINI_LIVE_MODEL).strip()
    if not m.startswith("models/"):
        m = f"models/{m}"
    tx_cfg: dict = {}
    terms = list(keyterms or [])[:100]
    if terms:
        tx_cfg["customVocabulary"] = terms
    return {"setup": {"model": m, "inputAudioTranscription": tx_cfg}}


def build_gemini_audio_chunk(pcm_bytes: bytes) -> dict:
    return {
        "realtimeInput": {
            "audio": {
                "mimeType": "audio/pcm;rate=16000",
                "data": base64.b64encode(pcm_bytes).decode("ascii"),
            }
        }
    }


def parse_gemini_message(msg: dict, state: dict) -> list[dict]:
    if not isinstance(msg, dict):
        return []
    events: list[dict] = []
    if "setupComplete" in msg:
        events.append({"type": "ready"})
    sc = msg.get("serverContent")
    if isinstance(sc, dict):
        interim = (sc.get("interimInputTranscription") or {}).get("text")
        if isinstance(interim, str) and interim:
            events.append({"type": "result", "segment_id": state.get("seg", 0), "text": interim, "final": False})
        final_tx = (sc.get("inputTranscription") or {}).get("text")
        if isinstance(final_tx, str) and final_tx:
            seg_id = state.get("seg", 0)
            state["seg"] = seg_id + 1
            events.append({"type": "result", "segment_id": seg_id, "text": final_tx, "final": True})
    return events


# ── Subprocess WebSocket Driver ───────────────────────────────────────────

def _emit_ws_event(ev: dict, events_q, overflow) -> None:
    if ev.get("type") == "result" and len(ev.get("text", "")) > MAX_SEGMENT_CHARS:
        overflow.set()
        return
    try:
        events_q.put_nowait(ev)
    except queue.Full:
        if ev.get("type") != "result" or ev.get("final"):
            overflow.set()


async def _run_ws_session(
    backend_id: str,
    credentials: dict[str, str],
    keyterms: list[str],
    audio_q,
    events_q,
    overflow,
) -> None:
    import websockets.asyncio.client as ws_client

    def emit(ev: dict) -> None:
        _emit_ws_event(ev, events_q, overflow)

    state: dict = {"seg": 0, "done": set(), "buf": "", "buf_len": 0, "ipc_delta": backend_id == "openai_asr"}
    headers: dict[str, str] = {}
    task_id = uuid.uuid4().hex
    wait_for_ready = True
    ready_ev = asyncio.Event()

    model_opt = credentials.get("model", "")
    live_model_opt = credentials.get("live_model", "")
    vocab_opt = credentials.get("vocabulary_id", "")

    if backend_id == "dashscope":
        url = build_dashscope_url(credentials.get("workspace_id", ""))
        headers = build_dashscope_headers(credentials)
    elif backend_id == "volcengine":
        url = VOLCENGINE_WS_URL
        headers = build_volcengine_headers(credentials, req_id=task_id)
        wait_for_ready = False
    elif backend_id == "iflytek_rtasr":
        url = build_iflytek_rtasr_url(credentials["app_id"], credentials["api_key"])
    elif backend_id == "iflytek_llm":
        url = build_iflytek_llm_url(
            credentials["app_id"],
            credentials["access_key_id"],
            credentials["access_key_secret"],
        )
    elif backend_id == "baidu_llm":
        auth_info = baidu_auth(credentials)
        url = build_baidu_ws_url(task_id, auth_info["access_token"])
        headers = auth_info["headers"]
        wait_for_ready = False
    elif backend_id == "deepgram":
        url = build_deepgram_url(
            model=model_opt or DEFAULT_DEEPGRAM_MODEL,
            language=credentials.get("language") or DEFAULT_DEEPGRAM_LANGUAGE,
            keyterms=keyterms,
            live=True,
        )
        headers = {"Authorization": f"Token {credentials['api_key']}"}
        wait_for_ready = False
    elif backend_id == "openai_asr":
        url = OPENAI_REALTIME_URL
        headers = {"Authorization": f"Bearer {credentials['api_key']}"}
    elif backend_id == "gemini_live":
        url = build_gemini_live_url(credentials["api_key"])
    else:
        emit({"type": "error", "code": "not_supported"})
        return

    class _NoRedirectConnect(ws_client.connect):
        def process_redirect(self, exc: Exception) -> Exception:
            # Refuse redirects so a second handshake cannot forward vendor credentials.
            return exc

    terminal_sent = False
    async with _NoRedirectConnect(url, additional_headers=headers or None, open_timeout=10) as ws:
        credentials.clear()
        headers.clear()
        if backend_id == "dashscope":
            await ws.send(json.dumps(build_dashscope_run_task(
                task_id,
                model=model_opt or DEFAULT_DASHSCOPE_MODEL,
                keyterms=keyterms,
                vocabulary_id=vocab_opt,
            )))
        elif backend_id == "volcengine":
            await ws.send(encode_volc_frame(0x1, 0x0, build_volcengine_start_payload(keyterms=keyterms), is_json=True))
        elif backend_id == "baidu_llm":
            await ws.send(json.dumps(build_baidu_start_frame()))
        elif backend_id == "openai_asr":
            await ws.send(json.dumps(build_openai_session_update(
                model=live_model_opt or DEFAULT_OPENAI_LIVE_MODEL,
                keyterms=keyterms,
            )))
        elif backend_id == "gemini_live":
            await ws.send(json.dumps(build_gemini_setup(
                model=model_opt or DEFAULT_GEMINI_LIVE_MODEL,
                keyterms=keyterms,
            )))

        if not wait_for_ready:
            emit({"type": "ready"})
            ready_ev.set()

        async def receiver() -> None:
            nonlocal terminal_sent
            async for raw in ws:
                if overflow.is_set():
                    break
                if backend_id == "volcengine" and isinstance(raw, bytes):
                    events = parse_volcengine_frame(raw, state)
                else:
                    msg = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
                    if backend_id == "dashscope":
                        events = parse_dashscope_event(msg, state)
                    elif backend_id == "iflytek_rtasr":
                        events = parse_iflytek_rtasr_message(msg, state)
                    elif backend_id == "iflytek_llm":
                        events = parse_iflytek_llm_message(msg, state)
                    elif backend_id == "baidu_llm":
                        events = parse_baidu_message(msg, state)
                    elif backend_id == "deepgram":
                        events = parse_deepgram_message(msg, state)
                    elif backend_id == "openai_asr":
                        events = parse_openai_event(msg, state)
                    elif backend_id == "gemini_live":
                        events = parse_gemini_message(msg, state)
                    else:
                        events = []
                for ev in events:
                    if ev["type"] == "ready":
                        ready_ev.set()
                    if ev["type"] in ("end", "error"):
                        terminal_sent = True
                    emit(ev)
                    if ev["type"] in ("end", "error"):
                        return

        async def sender() -> None:
            nonlocal terminal_sent
            await ready_ev.wait()
            sent = 0
            while not overflow.is_set():
                try:
                    frame = audio_q.get_nowait()
                except queue.Empty:
                    try:
                        frame = await asyncio.to_thread(audio_q.get, timeout=0.1)
                    except queue.Empty:
                        continue
                if frame is None:
                    break
                sent += len(frame)
                if sent > MAX_AUDIO_BYTES:
                    terminal_sent = True
                    emit({"type": "error", "code": "invalid_audio"})
                    return
                if backend_id in ("dashscope", "iflytek_rtasr", "iflytek_llm", "baidu_llm", "deepgram"):
                    await ws.send(frame)
                elif backend_id == "volcengine":
                    await ws.send(encode_volc_frame(0x2, 0x0, frame, is_json=False, compress=True))
                elif backend_id == "openai_asr":
                    pcm24 = resample_pcm16_16k_to_24k(frame)
                    if pcm24:
                        await ws.send(json.dumps({
                            "type": "input_audio_buffer.append",
                            "audio": base64.b64encode(pcm24).decode("ascii"),
                        }))
                elif backend_id == "gemini_live":
                    await ws.send(json.dumps(build_gemini_audio_chunk(frame)))

            # Send finish/close signals
            if backend_id == "dashscope":
                await ws.send(json.dumps(build_dashscope_finish_task(task_id)))
            elif backend_id == "volcengine":
                await ws.send(encode_volc_frame(0x2, 0x2, b"", is_json=False, compress=True))
            elif backend_id == "iflytek_rtasr":
                await ws.send(json.dumps({"end": True}))
            elif backend_id == "iflytek_llm":
                await ws.send(json.dumps({"end": True, "sessionId": task_id}))
            elif backend_id == "baidu_llm":
                await ws.send(json.dumps({"type": "FINISH"}))
            elif backend_id == "deepgram":
                await ws.send(json.dumps({"type": "Finalize"}))
                await ws.send(json.dumps({"type": "CloseStream"}))
            elif backend_id == "openai_asr":
                await ws.send(json.dumps({"type": "input_audio_buffer.commit"}))
            elif backend_id == "gemini_live":
                await ws.send(json.dumps({"realtimeInput": {"audioStreamEnd": True}}))

        rx_task = asyncio.create_task(receiver())
        tx_task = asyncio.create_task(sender())
        try:
            done, _ = await asyncio.wait({rx_task, tx_task}, return_when=asyncio.FIRST_COMPLETED)
            if tx_task in done:
                await tx_task
                try:
                    await asyncio.wait_for(rx_task, timeout=5.0)
                except asyncio.TimeoutError:
                    rx_task.cancel()
                    await asyncio.gather(rx_task, return_exceptions=True)
            else:
                tx_task.cancel()
                await asyncio.gather(tx_task, return_exceptions=True)
                await rx_task
        finally:
            for task in (rx_task, tx_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(rx_task, tx_task, return_exceptions=True)
        if not terminal_sent:
            emit({"type": "end"})


def _ws_child_entry(secret, audio_q, events_q, overflow) -> None:
    try:
        raw = secret.recv()
        secret.close()
        payload = json.loads(raw)
        backend_id = payload["backend"]
        credentials = _normalize_credentials(payload.get("credentials"))
        keyterms = list(payload.get("keyterms") or [])
        payload = None
        asyncio.run(_run_ws_session(backend_id, credentials, keyterms, audio_q, events_q, overflow))
    except ImportError:
        _emit_ws_event({"type": "error", "code": "not_supported"}, events_q, overflow)
    except SpeechFailure as exc:
        _emit_ws_event({"type": "error", "code": exc.code}, events_q, overflow)
    except Exception:
        _emit_ws_event({"type": "error", "code": "provider_error"}, events_q, overflow)


class CloudWebSocketWorker(StreamingRecognizer):
    """Killable spawn-subprocess WS streaming worker for all cloud ASR vendors."""

    def __init__(self, backend_id: str):
        super().__init__(target=_ws_child_entry)
        self.backend_id = backend_id
        self._delta_bufs: dict[int, str] = {}

    def poll(self) -> dict | None:
        while True:
            ev = super().poll()
            if ev is None:
                return None
            etype = ev.get("type")
            if etype == "result_delta":
                seg = ev["segment_id"]
                text = self._delta_bufs.get(seg, "") + ev["delta"]
                self._delta_bufs[seg] = text
                return {"type": "result", "segment_id": seg, "text": text, "final": False}
            if etype == "result" and ev.get("final"):
                seg = ev["segment_id"]
                buffered = self._delta_bufs.pop(seg, "")
                text = ev.get("text") or buffered
                if not text:
                    continue
                return {"type": "result", "segment_id": seg, "text": text, "final": True}
            return ev

    def _close(self):
        self._delta_bufs.clear()
        super()._close()

    def start(self, credentials: dict | str, *, keyterms: list[str] | None = None, config: dict | None = None) -> None:
        del config
        payload = json.dumps({
            "backend": self.backend_id,
            "credentials": _normalize_credentials(credentials),
            "keyterms": list(keyterms or []),
        }, ensure_ascii=False)
        super().start(payload)
