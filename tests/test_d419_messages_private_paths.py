# SPDX-License-Identifier: GPL-3.0-or-later
"""Catalogue discovery prunes private names before it descends or reads files."""

import os
import subprocess

import pytest

from tools import messages


@pytest.mark.parametrize("name", [".env", ".ENV", ".EnV.secret", ".env.file.py"])
def test_private_component_matches_all_windows_case_variants(name):
    assert messages._private_component(name)


def test_discovery_prunes_case_variants_before_descending(tmp_path, monkeypatch):
    root = tmp_path / "synthetic"
    source = root / "src"
    source.mkdir(parents=True)
    (source / "public.py").write_text("x = 1\n", encoding="utf-8")
    (source / ".PrB.secret.py").write_text("x = 2\n", encoding="utf-8")
    nested = source / ".pRb.secret"
    nested.mkdir()
    (nested / "hidden.py").write_text("x = 3\n", encoding="utf-8")
    seen = []
    native_walk = os.walk

    def recorded_walk(*args, **kwargs):
        for directory, children, files in native_walk(*args, **kwargs):
            seen.append(directory)
            yield directory, children, files

    monkeypatch.setattr(messages, "ROOT", root)
    monkeypatch.setattr(messages, "SRC", source)
    monkeypatch.setattr(messages, "_private_component", lambda name: name.casefold().startswith(".prb."))
    monkeypatch.setattr(messages.os, "walk", recorded_walk)
    assert messages.source_files() == ("src/public.py",)
    assert all(".prb." not in str(directory).casefold() for directory in seen)


def test_discovery_does_not_follow_a_directory_symlink(tmp_path, monkeypatch):
    """Use a real symlink when allowed; otherwise test real junction plus the symlink flag."""
    root = tmp_path / "synthetic"
    source = root / "src"
    source.mkdir(parents=True)
    target = root / "elsewhere"
    target.mkdir()
    (target / "unrelated.py").write_text("x = 1\n", encoding="utf-8")
    link = source / "redirected"
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError as error:
        if os.name != "nt" or getattr(error, "winerror", None) != 1314:
            raise
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
        assert link.is_junction()
        with pytest.raises(ValueError, match="Redirected"):
            messages._ordinary_path(link)
        flagged = source / "synthetic_symlink_flag"
        flagged.mkdir()
        original_is_symlink = type(flagged).is_symlink
        with monkeypatch.context() as scoped:
            scoped.setattr(type(flagged), "is_symlink", lambda path: path == flagged or original_is_symlink(path))
            with pytest.raises(ValueError, match="Redirected"):
                messages._ordinary_path(flagged)
        flagged.rmdir()
    monkeypatch.setattr(messages, "ROOT", root)
    monkeypatch.setattr(messages, "SRC", source)
    with pytest.raises(ValueError, match="Redirected"):
        messages.source_files()
    if link.is_junction():
        link.rmdir()
        assert target.is_dir() and (target / "unrelated.py").is_file()


@pytest.mark.skipif(os.name != "nt", reason="Windows junctions are not available on this platform")
def test_discovery_does_not_follow_a_directory_junction(tmp_path, monkeypatch):
    root = tmp_path / "synthetic"
    source = root / "src"
    source.mkdir(parents=True)
    target = root / "elsewhere"
    target.mkdir()
    (target / "unrelated.py").write_text("x = 1\n", encoding="utf-8")
    link = source / "redirected"
    created = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, check=False)
    assert created.returncode == 0 and link.is_junction()
    monkeypatch.setattr(messages, "ROOT", root)
    monkeypatch.setattr(messages, "SRC", source)
    with pytest.raises(ValueError, match="Redirected"):
        messages.source_files()


def test_discovery_propagates_enumeration_failure(tmp_path, monkeypatch):
    source = tmp_path / "src"
    source.mkdir()
    monkeypatch.setattr(messages, "ROOT", tmp_path)
    monkeypatch.setattr(messages, "SRC", source)

    def failed_walk(_path, *, topdown, followlinks, onerror):
        assert topdown and not followlinks
        onerror(OSError("synthetic enumeration failure"))
        yield  # pragma: no cover

    monkeypatch.setattr(messages.os, "walk", failed_walk)
    with pytest.raises(OSError, match="synthetic enumeration failure"):
        messages.source_files()


@pytest.mark.skipif(os.name != "nt", reason="Windows junctions are not available on this platform")
def test_discovery_refuses_a_redirected_source_root(tmp_path, monkeypatch):
    target = tmp_path / "actual"
    target.mkdir()
    link = tmp_path / "redirected"
    result = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, check=False)
    assert result.returncode == 0 and link.is_junction()
    monkeypatch.setattr(messages, "ROOT", tmp_path)
    monkeypatch.setattr(messages, "SRC", link)
    with pytest.raises(ValueError, match="Redirected"):
        messages.source_files()
