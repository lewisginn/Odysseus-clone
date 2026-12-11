"""Run the fork's node:test suites for the Self-Improve frontend helpers."""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required")
@pytest.mark.parametrize("suite", ["tests/selfimprove_render.test.mjs", "tests/selfimprove_appearance.test.mjs"])
def test_selfimprove_js_suites(suite):
    result = subprocess.run(
        ["node", "--test", suite],
        cwd=ROOT, capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
