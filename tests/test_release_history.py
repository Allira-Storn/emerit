# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Release checks operate on the tagged history, including files removed before packaging."""

from __future__ import annotations

import subprocess
import zipfile
from pathlib import Path

import pytest

from tools.release import check_source_history


@pytest.fixture
def history(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    repo = tmp_path / "sources"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(
            [
                "git",
                "-C",
                str(repo),
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "-c",
                "commit.gpgsign=false",
                *args,
            ],
            text=True,
        ).strip()

    git("init", "--quiet", "--initial-branch=clean")
    return repo, git


@pytest.mark.parametrize("private_name", ["placeholder.md", ".env.example"])
def test_private_ancestry_is_refused_even_when_the_final_tree_is_identical(history, tmp_path, private_name):
    repo, git = history
    (repo / "README.md").write_text("Synthetic public source", encoding="utf-8")
    (repo / "examples").mkdir()
    (repo / "examples" / ".env.example").write_text("SAMPLE=public", encoding="utf-8")
    git("add", "--", "README.md", "examples/.env.example")
    git("commit", "--quiet", "-m", "Public root")
    root_tree = git("rev-parse", "HEAD^{tree}")
    check_source_history(repo)

    git("switch", "--quiet", "-c", "work-in-progress")
    (repo / "work").mkdir()
    (repo / "work" / private_name).write_text("SAMPLE=public", encoding="utf-8")
    git("add", "--", f"work/{private_name}")
    git("commit", "--quiet", "-m", "Add working file")
    git("rm", "--quiet", "--", f"work/{private_name}")
    git("commit", "--quiet", "-m", "Remove working file")
    assert git("rev-parse", "HEAD^{tree}") == root_tree
    with pytest.raises(SystemExit, match="private paths"):
        check_source_history(repo)

    git("switch", "--quiet", "clean")
    check_source_history(repo)
    shallow = tmp_path / "shallow"
    subprocess.run(["git", "clone", "--quiet", "--depth=1", "--no-tags", repo.as_uri(), str(shallow)], check=True)
    with pytest.raises(SystemExit, match="full history"):
        check_source_history(shallow)

    git("merge", "--quiet", "--no-ff", "-m", "Merge working history", "work-in-progress")
    assert git("rev-parse", "HEAD^{tree}") == root_tree
    with pytest.raises(SystemExit, match="private paths"):
        check_source_history(repo)


def test_source_archive_omits_private_files_and_keeps_build_inputs(history, tmp_path):
    repo, git = history
    attributes = Path(__file__).resolve().parents[1] / ".gitattributes"
    (repo / ".gitattributes").write_bytes(attributes.read_bytes())
    public = {"README.md", "tools/release.py", "tests/test_release_history.py"}
    private = {"work/notes.md", "AGENTS.md", "CLAUDE.md", "tools/export_journals.py", "tests/test_export_journals.py"}
    for name in public | private:
        item = repo / name
        item.parent.mkdir(exist_ok=True)
        item.write_text("Synthetic file", encoding="utf-8")
    git("add", "--", ".gitattributes", *sorted(public | private))
    git("commit", "--quiet", "-m", "Create sample archive contents")
    output = tmp_path / "source.zip"
    git("archive", "--format=zip", f"--output={output}", "HEAD")
    with zipfile.ZipFile(output) as archive:
        assert {name for name in archive.namelist() if not name.endswith("/")} == public | {".gitattributes"}
