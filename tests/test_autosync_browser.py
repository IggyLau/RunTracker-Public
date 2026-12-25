"""Dependency-free browser checks for the autosync script embedded in base.html."""
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js")
def test_autosync_browser_lifecycle():
    result = subprocess.run(
        ["node", str(ROOT / "tests" / "autosync_browser.js")],
        cwd=ROOT,
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "autosync browser behavior: ok" in result.stdout
