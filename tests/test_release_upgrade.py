# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Verify the offline artifact transport and failure gates of the Windows release rehearsal."""

import argparse
import hashlib
import json
import sys
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

from emerit import __version__, config, seed, update
from emerit.storage import db, repo
from tools.check_windows_upgrade import ReleaseFiles, run, verify_setup


@pytest.fixture
def candidate(tmp_path):
    version = "5.4.3"
    setup = tmp_path / f"Emerit-{version}-setup.exe"
    setup.write_bytes(b"synthetic release fixture")
    manifest = {
        "version": version,
        "setup": update.github_setup_url(version),
        "size": setup.stat().st_size,
        "sha256": hashlib.sha256(setup.read_bytes()).hexdigest(),
    }
    (tmp_path / "latest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return version, setup, manifest


def test_rehearsal_offers_and_verifies_the_packaged_bytes(candidate, settings):
    version, setup, manifest = candidate
    assert verify_setup(setup.parent, version) == setup
    client = ReleaseFiles(setup.parent, version, config.DEFAULT_UPDATE_URL, manifest["setup"])
    release = update.check(replace(settings, update_url=config.DEFAULT_UPDATE_URL), client)
    assert release.version == version
    downloaded = update.download(settings, release, client=client)
    assert downloaded.parent == settings.data_dir / "updates"
    assert downloaded.read_bytes() == setup.read_bytes()


@pytest.mark.parametrize("field", ["version", "setup", "size", "sha256"])
def test_runner_rejects_mismatched_release_before_install(candidate, field):
    version, setup, manifest = candidate
    manifest[field] = {"version": "0.0.0", "setup": "https://example.test/other.exe", "size": 1, "sha256": "0" * 64}[
        field
    ]
    (setup.parent / "latest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError):
        verify_setup(setup.parent, version)


def test_rehearsal_serves_only_the_candidate_urls(candidate):
    version, setup, manifest = candidate
    client = ReleaseFiles(setup.parent, version, config.DEFAULT_UPDATE_URL, manifest["setup"])
    with pytest.raises(ValueError, match="manifest URL"):
        client.get_json("https://example.test/other.json", retries=0)
    with pytest.raises(ValueError, match="installer URL"):
        client.download("https://example.test/other.exe", Path("unused"))


@pytest.mark.skipif(sys.platform != "win32", reason="Windows release rehearsal")
def test_rehearsal_reads_back_the_same_profile_and_reports_a_lost_preference(candidate, tmp_path, monkeypatch):
    version, setup, manifest = candidate
    previous = tmp_path / "baseline"
    previous.mkdir()
    previous_name = f"Emerit-{__version__}-setup.exe"
    (previous / previous_name).write_bytes(setup.read_bytes())
    previous_manifest = dict(manifest, version=__version__, setup=update.github_setup_url(__version__))
    (previous / "latest.json").write_text(json.dumps(previous_manifest), encoding="utf-8")
    data_dir = tmp_path / "data"
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("EMERIT_RUNNER_ENVIRONMENT", "github-hosted")
    monkeypatch.setenv("EMERIT_DATA_DIR", str(data_dir))
    monkeypatch.setenv("EMERIT_JOURNAL_DIR", str(tmp_path / "journals"))
    monkeypatch.syspath_prepend(str(tmp_path))
    args = argparse.Namespace(
        phase="prepare",
        previous=__version__,
        candidate=version,
        previous_src=Path(__file__).resolve().parents[1] / "src",
        folder=previous,
    )
    run(args)
    assert not seed.offer_wanted(data_dir / "emerit.sqlite3")
    args.phase = "check"
    run(args)
    with closing(db.connect(data_dir / "emerit.sqlite3")) as conn:
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, "ui:language", "fr")
        conn.commit()
    with pytest.raises(ValueError, match="ui:language"):
        run(args)
