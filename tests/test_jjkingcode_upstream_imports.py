from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


def test_package_exports_version_without_cli_symbol_fallback():
    import jjkingcode
    assert isinstance(jjkingcode.VERSION, str)
    for name in ("cmd_save", "cmd_init", "cmd_tts"):
        with pytest.raises(AttributeError):
            getattr(jjkingcode, name)
    assert "jjkingcode.cli" not in sys.modules


@pytest.mark.parametrize("module,disabled_modules", [
    ("jjkingcode.optional.proactive", ["jjkingcode.daemon"]),
    ("jjkingcode.daemon.proactive_methods", ["jjkingcode.daemon.proactive_scheduler"]),
    ("jjkingcode.daemon.server", ["jjkingcode.daemon.agent_methods",
                                    "jjkingcode.daemon.session_methods"]),
])
def test_import_does_not_require_unused_background_services(tmp_path, module, disabled_modules):
    script = """
import importlib
import importlib.abc
import json
import sys

module, disabled = json.loads(sys.argv[1])
class DisabledServices(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if any(fullname == name or fullname.startswith(name + '.') for name in disabled):
            raise ModuleNotFoundError('background service is unavailable: ' + fullname)

sys.meta_path.insert(0, DisabledServices())
importlib.import_module(module)
"""
    environment = {**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path),
                   "PYTHONPATH": str(Path(__file__).parents[1]), "PYTHONDONTWRITEBYTECODE": "1"}
    result = subprocess.run([sys.executable, "-c", script, json.dumps([module, disabled_modules])],
                            capture_output=True, text=True, timeout=30, env=environment)
    assert result.returncode == 0, result.stderr
