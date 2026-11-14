"""Real Web/Agent/Skill/SQLite acceptance through the production React UI.

Usage: .venv/bin/python tests/browser_agri_acceptance.py [--output NEW_DIRECTORY]
Only the LLM stream and cloud ASR provider are offline fixtures, not Agent/Skill storage.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import secrets
import shlex
import socket
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
TEXT = "2026年6月10日，2026早稻作季，东田2亩水稻追施尿素，用量待补充。"


def isolated_environment(home: Path) -> dict[str, str]:
    environment = {key: value for key, value in os.environ.items()
                   if not any(word in key.upper() for word in ("API_KEY", "APIKEY", "TOKEN", "SECRET", "ACCESS_KEY", "PROXY"))}
    environment.update({"HOME": str(home), "USERPROFILE": str(home), "PYTHONPATH": str(ROOT),
        "PYTHONDONTWRITEBYTECODE": "1", "PYTHON_DOTENV_DISABLED": "1", "PYTHONUNBUFFERED": "1",
        "JJKINGCODE_WEB_DB": str(home / "web.sqlite3"), "JJKINGCODE_AGRI_DIR": str(home / "agri"),
        "JJKINGCODE_WEB_SECRET": secrets.token_urlsafe(40), "AGRI_ACCEPTANCE_CHILD": "1"})
    return environment


def browser_font_environment(output: Path) -> dict[str, str]:
    environment = dict(os.environ)
    directory = Path("/mnt/c/Windows/Fonts")
    if directory.is_dir():
        config = output / "fonts.conf"
        cache = output / "font-cache"
        cache.mkdir()
        config.write_text('<?xml version="1.0"?><!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">'
            '<fontconfig><include ignore_missing="yes">/etc/fonts/fonts.conf</include>'
            f'<dir>{directory}</dir><cachedir>{cache}</cachedir></fontconfig>', encoding="utf-8")
        environment["FONTCONFIG_FILE"] = str(config)
    return environment


def start_fixture_server(port: int, dist_dir: Path | None = None) -> None:
    if dist_dir is None:
        from jjkingcode.web.server import start_web_server
        start_web_server(host="127.0.0.1", port=port, no_auth=False)
        return
    import uvicorn
    from jjkingcode.web.asgi import create_app
    application = create_app(no_auth=False, dist_dir=dist_dir)
    uvicorn.Server(uvicorn.Config(application, host="127.0.0.1", port=port,
                                  workers=1, log_level="warning")).run()


def serve(port: int, home: Path, *, dist_dir: Path | None = None) -> None:
    if os.environ.get("AGRI_ACCEPTANCE_CHILD") != "1":
        raise RuntimeError("--serve is only for the isolated acceptance child")
    directory = home / ".jjkingcode/skills"
    directory.mkdir(parents=True)
    for name in ("agri_structed",):
        (directory / name).symlink_to(ROOT / name, target_is_directory=True)
    connect = socket.socket.connect

    def local_connect(sock, address):
        if isinstance(address, tuple) and address[0] not in {"127.0.0.1", "localhost", "::1"}:
            raise RuntimeError("offline acceptance blocked an external connection")
        return connect(sock, address)

    socket.socket.connect = local_connect
    from jjkingcode.core import agent
    from jjkingcode.common import config as config_module
    from jjkingcode.core.providers import AssistantTurn, TextChunk
    from jjkingcode.skill.loader import load_skills
    from jjkingcode.voice import qwen_asr

    original_config = config_module.load_config

    def fixture_config(*args, **kwargs):
        result = original_config(*args, **kwargs)
        result.update(model="openai/gpt-4o-mini", tool_profile="full", permission_mode="accept-all",
                      context_window=65536, max_tokens=4096, log_level="off")
        return result

    config_module.load_config = fixture_config
    agri_skill = next(skill for skill in load_skills() if skill.name == "agri-structed")
    variety = Path(agri_skill.file_path).resolve().parent / "tools/variety.py"

    def transcribe(filename, data, config):
        with (home / "asr-calls.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"filename": filename, "bytes": len(data)}) + "\n")
        return {"text": TEXT, "segments": [{"raw": TEXT, "start_seconds": 0, "end_seconds": 1}],
                "processor": "cloud_asr", "model": "offline-provider-fixture", "complete": True,
                "status": "transcribed_unreviewed"}

    def turn(text="", calls=None):
        return AssistantTurn(text=text, tool_calls=calls or [], in_tokens=1, out_tokens=1)

    def call(name, inputs, identifier=None):
        return {"id": identifier or uuid.uuid4().hex, "name": name, "input": inputs}

    def output(text):
        yield TextChunk(text)
        yield turn(text)

    def stream(model, system, messages, tool_schemas, config):
        latest = messages[-1]
        users = [message["content"] for message in messages if message["role"] == "user"]
        latest_user = users[-1]
        calls = {item["id"]: item for message in messages if message["role"] == "assistant"
                 for item in message.get("tool_calls", []) or []}
        tool_name = calls.get(latest.get("tool_call_id"), {}).get("name")
        if config.get("_skill_run"):
            responses = {message.get("tool_call_id"): message["content"] for message in messages if message["role"] == "tool"}
            if "read-pending" not in responses:
                yield turn(calls=[call("AgriRead", {"action": "pending"}, "read-pending"),
                    call("Bash", {"command": f"{shlex.quote(sys.executable)} {shlex.quote(str(variety))} --name 南粳46"}, "variety")])
            elif "preview" not in responses:
                (home / "variety-check.json").write_text(json.dumps({
                    "result": responses.get("variety"), "tool": calls.get("variety"),
                }, ensure_ascii=False), encoding="utf-8")
                previous = json.loads(responses["read-pending"]).get("preview")
                row = {"category": "fertilization", "date": "2026-06-10", "period": "追肥", "fertilizer_name": "尿素", "application_method": "撒施"}
                if previous and previous.get("events"):
                    row.update(target_event_id=previous["events"][0]["event_id"], intent="supplement")
                if "2斤/亩" in latest_user:
                    row["quantity"] = {"raw": "2斤/亩"}
                data = {"record": {"season_info": {"crop_type": "rice"}, "basic_info": {"area_mu": 2, "plot_name": "东田"}}, "events": [row]}
                raw = [TEXT] + (["本次用量2斤/亩。"] if "2斤/亩" in latest_user else [])
                yield turn(calls=[call("AgriPreview", {"data": data,
                    "raw_inputs": raw, "context": {"plot_name": "东田", "season_label": "2026早稻"}}, "preview")])
            elif "after-preview" not in responses:
                summary = json.loads(responses["preview"])
                if summary.get("status") == "error":
                    yield from output("预览失败，未保存：" + summary["error"])
                else:
                    yield turn(calls=[call("AgriRead", {"action": "pending"}, "after-preview")])
            else:
                snapshot = json.loads(responses["after-preview"])["preview"]
                with (home / "previews.jsonl").open("a", encoding="utf-8") as trace:
                    trace.write(json.dumps({"preview_id": snapshot["id"], "event_id": snapshot["events"][0]["event_id"],
                        "amount_kg_per_mu": snapshot["calculated"]["measurements"].get("fertilization_records[0].quantity", {}).get("value")}) + "\n")
                yield from output(snapshot["markdown"] + ("\n可以补充本次用量及单位，也可以确认先保存。" if snapshot["questions"] else "\n请核对预览和警告，确认后保存。"))
            return
        if latest["role"] == "user":
            if latest_user == "start offline reply":
                yield TextChunk("offline acceptance started")
                for _ in range(200):
                    time.sleep(.05)
                    yield TextChunk("")
                yield turn("offline acceptance started")
            elif latest_user == "xss-check":
                yield from output('[危险链接](javascript:alert(1))\n<img src=x onerror="window.__xss=1">')
            elif latest_user.startswith("确认保存"):
                yield turn(calls=[call("AgriRead", {"action": "pending"})])
            else:
                yield turn(calls=[call("Skill", {"name": "agri-structed", "args": "\n".join(users)})])
        elif tool_name == "Skill":
            yield from output(latest["content"])
        elif tool_name == "AgriRead":
            snapshot = json.loads(latest["content"])["preview"]
            yield turn(calls=[call("AgriCommit", {"preview_id": snapshot["id"], "acknowledge_warnings": True})])
        elif tool_name == "AgriCommit":
            if latest["content"].startswith("Denied"):
                yield from output("已拒绝提交，记录未保存。")
            else:
                result = json.loads(latest["content"])
                yield from output("已保存，record_id=" + result["record_id"] if result.get("status") == "saved" else "未保存：" + str(result))
        else:
            yield from output("未保存。")

    agent.stream = stream
    qwen_asr.transcribe = transcribe
    start_fixture_server(port, dist_dir)


def run(output: Path | None = None) -> Path:
    from browser_modern_acceptance import run as modern_run
    return modern_run("agri", output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="new directory for disposable data, logs and screenshots")
    parser.add_argument("--serve", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--home", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.serve is not None:
        if args.home is None:
            parser.error("internal child requires --home")
        serve(args.serve, args.home)
    else:
        run(args.output)


if __name__ == "__main__":
    main()
