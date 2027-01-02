"""Git's path quoting must not become part of a file-completion suggestion."""
from __future__ import annotations

import os
import subprocess

import pytest

from freehand.inputs import FileIndex
from freehand.server import Hub


def names(*candidates):
    # Windows has no file names with these characters in them (and a backslash separates folders there)
    return [n for n in candidates if os.name != "nt" or not set(n) & set('"\\\t\n\r')]


@pytest.mark.parametrize("name", names('quoted"name.py', "back\\slash.py", "tab\tname.py", "line\nname.py",
                                       "中文.py"))
@pytest.mark.parametrize("tracked", [False, True])
def test_git_file_completion_preserves_the_actual_filename(tmp_path, name, tracked):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / name).write_text("content")
    if tracked:
        subprocess.run(["git", "add", "--", name], cwd=tmp_path, check=True)
    index = FileIndex(tmp_path)
    assert index.list() == [name]
    assert index.matches(".py") == [name]


@pytest.mark.parametrize("name", names('quoted"name.py', "back\\slash.py", "tab\tname.py", "中文.py", "résumé.py"))
@pytest.mark.parametrize("tracked", [False, True])
def test_the_browser_lists_and_finds_files_by_their_actual_names(tmp_path, name, tracked):
    # The page's @ menu (/api/files) reads git too; split on lines, Git's quoted form reached the message box.
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / name).write_text("content")
    (tmp_path / "plain.py").write_text("content")
    if tracked:
        subprocess.run(["git", "add", "--", name, "plain.py"], cwd=tmp_path, check=True)
    hub = Hub(tmp_path)
    assert sorted(hub.files(tmp_path, ".py")) == sorted([name, "plain.py"])
    assert hub.files(tmp_path, name[:4]) == [name]


@pytest.mark.parametrize("menu", ["terminal", "browser"])
def test_one_non_utf8_git_name_does_not_break_other_completions(tmp_path, menu):
    # Put the raw name in the index only, so the test needs no special filesystem support.
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    blob = subprocess.check_output(["git", "hash-object", "-w", "--stdin"], cwd=tmp_path, input=b"").strip()
    record = b"100644 " + blob + b"\tlegacy-\xff.py\0"
    subprocess.run(["git", "update-index", "-z", "--index-info"], cwd=tmp_path, input=record, check=True)
    expected = names("中文.py", "legacy-\ufffd.py", "line\rname.py")
    for name in expected:
        (tmp_path / name).touch()
    hits = FileIndex(tmp_path).matches(".py") if menu == "terminal" else Hub(tmp_path).files(tmp_path, ".py")
    assert sorted(hits) == sorted(expected)
