"""The desktop shell keeps a chosen data folder across its service starts and copies data on request."""
from pathlib import Path
import shutil
import subprocess

import pytest


def test_desktop_data_folder_bridge():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    result = subprocess.run([node, str(Path(__file__).with_name("desktop_data_folder.js"))],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == "ok\n"
