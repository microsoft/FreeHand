"""Git's path quoting must not become part of a file-completion suggestion."""
from __future__ import annotations

import os
import subprocess

import pytest

from freehand.inputs import FileIndex
from freehand.server import Hub

# Windows rejects these characters in a file name, so the file cannot exist there at all.
WINDOWS_ILLEGAL_NAMES = {'quoted"name.py', "back\\slash.py", "tab\tname.py", "line\nname.py"}


def skip_on_windows(name):
    if os.name == "nt" and name in WINDOWS_ILLEGAL_NAMES:
        pytest.skip("Windows does not allow this character in a file name")


@pytest.mark.parametrize("name", ['quoted"name.py', "back\\slash.py", "tab\tname.py", "line\nname.py", "中文.py"])
@pytest.mark.parametrize("tracked", [False, True])
def test_git_file_completion_preserves_the_actual_filename(tmp_path, name, tracked):
    skip_on_windows(name)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / name).write_text("content", encoding="utf-8")
    if tracked:
        subprocess.run(["git", "add", "--", name], cwd=tmp_path, check=True)
    index = FileIndex(tmp_path)
    assert index.list() == [name]
    assert index.matches(".py") == [name]


@pytest.mark.parametrize("name", ['quoted"name.py', "back\\slash.py", "tab\tname.py", "中文.py", "résumé.py"])
@pytest.mark.parametrize("tracked", [False, True])
def test_the_browser_lists_and_finds_files_by_their_actual_names(tmp_path, name, tracked):
    # The page's @ menu (/api/files) reads git too; split on lines, Git's quoted form reached the message box.
    skip_on_windows(name)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / name).write_text("content", encoding="utf-8")
    (tmp_path / "plain.py").write_text("content", encoding="utf-8")
    if tracked:
        subprocess.run(["git", "add", "--", name, "plain.py"], cwd=tmp_path, check=True)
    hub = Hub(tmp_path)
    assert sorted(hub.files(tmp_path, ".py")) == sorted([name, "plain.py"])
    assert hub.files(tmp_path, name[:4]) == [name]
