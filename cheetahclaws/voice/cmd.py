"""Voice input slash command and plugin command definition."""
from __future__ import annotations

import sys

_C = {
    "cyan": "\033[36m", "green": "\033[32m", "yellow": "\033[33m",
    "red": "\033[31m", "bold": "\033[1m", "dim": "\033[2m",
    "reset": "\033[0m",
}


def _clr(text: str, *keys: str) -> str:
    return "".join(_C[k] for k in keys) + str(text) + _C["reset"]


def _info(msg: str):
    print(_clr(msg, "cyan"))


def _ok(msg: str):
    print(_clr(msg, "green"))


def _err(msg: str):
    print(_clr(f"Error: {msg}", "red"), file=sys.stderr)


def _ask(prompt: str, config) -> str:
    try:
        from cheetahclaws.tools import ask_input_interactive
        return ask_input_interactive(prompt, config)
    except ImportError:
        import re
        return input(re.sub(r'(\x1b\[[0-9;]*m)', r'\001\1\002', prompt))


_voice_language: str = "auto"


def cmd_voice(args: str, state, config):
    """Record, transcribe and submit; manage language and microphone settings."""
    from cheetahclaws import runtime
    global _voice_language

    subcmd = args.strip().lower().split()[0] if args.strip() else ""
    rest = args.strip()[len(subcmd):].strip()

    if subcmd == "device":
        try:
            from cheetahclaws.voice import list_input_devices
        except ImportError:
            _err("sounddevice not available. Install with: pip install sounddevice")
            return True
        try:
            devices = list_input_devices()
        except Exception as exc:
            _err(f"Could not list devices: {exc}")
            return True
        if not devices:
            _err("No input devices found.")
            return True
        current = runtime.get_ctx(config).voice_device_index
        print(_clr("  🎙  Available input devices:", "cyan", "bold"))
        for device in devices:
            marker = " ◀" if current == device["index"] else ""
            print(f"  {device['index']:3d}. {device['name']}{_clr(marker, 'green', 'bold')}")
        selected = _ask(_clr("  Select device # (Enter to cancel): ", "cyan"), config).strip()
        if selected.isdigit():
            index = int(selected)
            if index in [device["index"] for device in devices]:
                runtime.get_ctx(config).voice_device_index = index
                name = next(device["name"] for device in devices if device["index"] == index)
                _ok(f"Microphone set to: [{index}] {name}")
            else:
                _err(f"Invalid device index: {index}")
        return True

    if subcmd == "lang":
        if not rest:
            _info(f"Current STT language: {_voice_language}  (use '/voice lang auto' to reset)")
            return True
        _voice_language = rest.lower()
        _ok(f"STT language set to '{_voice_language}'")
        return True

    if subcmd == "status":
        try:
            from cheetahclaws.voice import check_recording_availability, check_stt_availability
            from cheetahclaws.voice.stt import get_stt_backend_name
        except ImportError as exc:
            _err(f"voice package not available: {exc}")
            return True
        rec_ok, rec_reason = check_recording_availability()
        stt_ok, stt_reason = check_stt_availability()
        print(_clr("  Voice status:", "cyan", "bold"))
        if rec_ok:
            _ok("  Recording backend: available")
        else:
            _err(f"  Recording: {rec_reason}")
        if stt_ok:
            _ok(f"  STT backend:       {get_stt_backend_name()}")
        else:
            _err(f"  STT: {stt_reason}")
        index = runtime.get_ctx(config).voice_device_index
        if index is not None:
            try:
                from cheetahclaws.voice import list_input_devices
                devices = list_input_devices()
                name = next((device["name"] for device in devices if device["index"] == index), f"#{index}")
            except Exception:
                name = f"#{index}"
            _info(f"  Microphone:    [{index}] {name}")
        else:
            _info("  Microphone:    system default")
        _info(f"  Language: {_voice_language}")
        _info("  Env override: NANO_CLAUDE_WHISPER_MODEL (default: base)")
        return True

    try:
        from cheetahclaws.voice import check_voice_deps, voice_input
    except ImportError:
        _err("voice/ package not found")
        return True
    available, reason = check_voice_deps()
    if not available:
        _err(f"Voice input not available:\n{reason}")
        return True

    bars = " ▁▂▃▄▅▆▇█"
    last_bar = [""]

    def on_energy(rms: float) -> None:
        bar = bars[min(int(rms * 8 / 0.08), 8)]
        if bar != last_bar[0]:
            last_bar[0] = bar
            print(f"\r\033[K  🎙  {bar}  ", end="", flush=True)

    print(_clr("  🎙  Listening… (speak now, auto-stops on silence, Ctrl+C to cancel)", "cyan"))
    try:
        text = voice_input(
            language=_voice_language,
            on_energy=on_energy,
            device_index=runtime.get_ctx(config).voice_device_index,
            config=config,
        )
    except KeyboardInterrupt:
        print()
        _info("  Voice input cancelled.")
        return True
    except Exception as exc:
        print()
        _err(f"Voice input error: {exc}")
        return True
    print()
    if not text:
        _info("  (nothing transcribed — no speech detected)")
        return True
    _ok(f'  Transcribed: “{text}”')
    print()
    return ("__voice__", text)


COMMAND_DEFS: dict[str, dict] = {
    "voice": {
        "func": cmd_voice,
        "help": ("Voice input (record → STT)", ["lang", "status", "device"]),
        "aliases": [],
    },
}
