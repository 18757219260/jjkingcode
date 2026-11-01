"""Run migrated UI regression assertions at the real React/store seam once."""
from functools import lru_cache
import json
from pathlib import Path
import subprocess


@lru_cache(maxsize=1)
def frontend_results():
    directory = Path(__file__).resolve().parents[1] / "jjkingcode/web/frontend"
    command = ["node", "node_modules/vitest/vitest.mjs", "run", "--reporter=json",
               "src/store/useMediaStore.test.ts", "src/store/useChatStore.test.ts",
               "src/store/chatReducer.test.ts", "src/components/chat/MediaPanel.test.tsx",
               "src/components/workbench/tabs/SettingsTab.test.tsx"]
    result = subprocess.run(command, cwd=directory, text=True, capture_output=True, timeout=90)
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report["success"] is True
    return [item for file in report["testResults"] for item in file["assertionResults"]]


def require_frontend_suite(prefix):
    assertions = [item for item in frontend_results() if item["fullName"].startswith(prefix)]
    assert assertions, f"No migrated frontend assertions matched {prefix!r}"
    assert all(item["status"] == "passed" for item in assertions), assertions
    return assertions
