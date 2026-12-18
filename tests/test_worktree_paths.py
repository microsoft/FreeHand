"""Worktree paths use Git's NUL-delimited format, not its C-style quoted display."""
from __future__ import annotations

import pytest

from freehand import gitflow, workbench
from test_gitflow import git, repo


@pytest.mark.parametrize("name", ['quoted"project', "tab\tproject", "line\nproject", "项目"])
def test_worktree_locations_preserve_literal_directory_names(tmp_path, name):
    root = tmp_path / name
    root.mkdir()
    repo(root)
    linked = tmp_path / (name + "-linked")
    git(root, "worktree", "add", "-b", "task", str(linked))
    assert gitflow.main_worktree(root) == root.resolve()
    assert gitflow.main_worktree(linked) == root.resolve()
    assert {item["worktree"] for item in workbench.git_status(root)["worktrees"]} == {str(root), str(linked)}
