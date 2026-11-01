"""Message/privacy/Markdown acceptance against the production React/FastAPI UI.

Usage: .venv/bin/python tests/browser_web_contract_acceptance.py [--output NEW_DIRECTORY]
Only provider.stream is offline; authentication, persistence and rendering are real.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import socket

from browser_agri_acceptance import ROOT, start_fixture_server
from modern_contract_checks import FACT, MARKDOWN


def serve(port, home, *, stream_provider=None, dist_dir=None):
    if os.environ.get("AGRI_ACCEPTANCE_CHILD") != "1":
        raise RuntimeError("isolated child only")
    directory = home / ".jjkingcode/skills"
    directory.mkdir(parents=True, exist_ok=True)
    for name in ("agri_structed",):
        target = directory / name
        if not target.exists():
            target.symlink_to(ROOT / name, target_is_directory=True)
    helper = directory / "contract-helper"
    helper.mkdir(exist_ok=True)
    (helper / "SKILL.md").write_text("---\nname: contract-helper\ndescription: Offline acceptance helper\n---\nReply concisely.", encoding="utf-8")
    connect = socket.socket.connect

    def local_connect(sock, address):
        if isinstance(address, tuple) and address[0] not in {"127.0.0.1", "localhost", "::1"}:
            raise RuntimeError("external connection blocked in offline acceptance")
        return connect(sock, address)

    socket.socket.connect = local_connect
    from jjkingcode.core import agent
    from jjkingcode.common import config as config_module
    original = config_module.load_config

    def config(*args, **kwargs):
        result = original(*args, **kwargs)
        result.update(model="openai/gpt-4o-mini", tool_profile="full", permission_mode="accept-all",
                      context_window=131072, max_tokens=2048, log_level="off")
        return result

    def stream(model, system, messages, tool_schemas, config):
        users = [message["content"] for message in messages if message["role"] == "user"]
        if users[-1] == "重载后检查历史":
            text = "历史事实完整" if any(FACT in value for value in users[:-1]) else "历史事实丢失"
        elif users[-1] == "检查Markdown契约":
            text = MARKDOWN
        else:
            text = "附件事实已接收，待核对。" if FACT in users[-1] else "本轮已收到。"
        # Real incremental events exercise the React renderer, not a test-only HTML helper.
        if text == MARKDOWN:
            for character in text:
                yield agent.TextChunk(character)
        else:
            yield agent.TextChunk(text)
        yield agent.AssistantTurn(text=text, tool_calls=[], in_tokens=1, out_tokens=1)

    config_module.load_config = config
    agent.stream = stream_provider or stream
    start_fixture_server(port, dist_dir)


def run(output=None):
    from browser_modern_acceptance import run as modern_run
    return modern_run("contract", output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--serve", type=int)
    parser.add_argument("--home", type=Path)
    args = parser.parse_args()
    if args.serve is not None:
        serve(args.serve, args.home)
    else:
        run(args.output)


if __name__ == "__main__":
    main()
