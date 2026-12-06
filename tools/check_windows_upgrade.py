# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Exercise the tagged client's update code with the unpublished release files on the Windows release runner."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from contextlib import closing
from pathlib import Path


class ReleaseFiles:
    """Supply only this build's manifest and installer at their future public URLs."""

    def __init__(self, folder: Path, version: str, manifest_url: str, installer_url: str):
        self.folder = folder
        self.version = version
        self.manifest_url = manifest_url
        self.installer_url = installer_url

    def get_json(self, url: str, *, retries: int) -> dict:
        if url != self.manifest_url:
            raise ValueError(f"Unexpected manifest URL: {url}")
        return json.loads((self.folder / "latest.json").read_text(encoding="utf-8"))

    def download(self, url: str, target: Path, *, progress=None) -> None:
        if url != self.installer_url:
            raise ValueError(f"Unexpected installer URL: {url}")
        shutil.copyfile(self.folder / f"Emerit-{self.version}-setup.exe", target)


def verify_setup(folder: Path, version: str) -> Path:
    """Check both release identity and every byte before the runner executes an installer."""
    name = f"Emerit-{version}-setup.exe"
    setup = folder / name
    manifest = json.loads((folder / "latest.json").read_text(encoding="utf-8"))
    official = f"https://github.com/Allira-Storn/emerit/releases/download/v{version}/{name}"
    if manifest["version"] != version or manifest["setup"] not in (name, official):
        raise ValueError(f"Unexpected release identity for {name}")
    with setup.open("rb") as stream:
        if (
            manifest["size"] != setup.stat().st_size
            or manifest["sha256"] != hashlib.file_digest(stream, "sha256").hexdigest()
        ):
            raise ValueError(f"Size or SHA-256 differs for {name}")
    return setup


def run(args: argparse.Namespace) -> None:
    if sys.platform != "win32" or os.environ.get("EMERIT_RUNNER_ENVIRONMENT") != "github-hosted":
        raise RuntimeError("The installer rehearsal requires a disposable GitHub-hosted Windows runner.")
    sys.path.insert(0, str(args.previous_src.resolve()))
    from emerit import __version__, config, seed, update
    from emerit.storage import db, repo, schema

    if __version__ != args.previous:
        raise ValueError("The checked-out update client differs from the previous installer.")
    settings = config.load_settings(env_file=None)
    sandbox = Path(os.environ["RUNNER_TEMP"]).resolve()
    for path in (settings.data_dir, settings.journal_dir):
        if not path.resolve().is_relative_to(sandbox) or path.resolve() == sandbox:
            raise ValueError("The rehearsal needs isolated journals and data under the runner's temp folder.")
    preferences = {
        "ui:welcomed": args.previous,
        "ui:language": "en",
        "ui:journal_dir": str(settings.journal_dir),
        seed.DECLINED_META_KEY: "2020-01-01T00:00:00Z",
    }
    if args.phase == "prepare":
        verify_setup(args.folder, args.previous)
        if settings.db_path.exists():
            raise FileExistsError(settings.db_path)
        with closing(db.connect(settings.db_path)) as conn:
            schema.initialize(conn)
            conn.execute("BEGIN IMMEDIATE")
            for key, value in preferences.items():
                repo.set_meta(conn, key, value)
            conn.commit()
        return
    with closing(db.connect_readonly(settings.db_path)) as conn:
        for key, value in preferences.items():
            if repo.get_meta(conn, key) != value:
                raise ValueError(f"The installed application lost the synthetic preference {key}.")
    if args.phase == "check":
        return
    if not args.pid or not args.installed or not update.installed_copy(args.installed):
        raise ValueError("Expected the running installed copy.")
    verify_setup(args.folder, args.candidate)
    client = ReleaseFiles(args.folder, args.candidate, settings.update_url, update.github_setup_url(args.candidate))
    release = update.check(settings, client)
    if release is None or release.version != args.candidate:
        raise ValueError("The previous client did not offer the candidate update.")
    setup = update.download(settings, release, client=client)
    update.launch_installer(setup, args.pid)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("prepare", "handoff", "check"))
    parser.add_argument("--previous-src", type=Path, required=True)
    parser.add_argument("--previous", required=True)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--installed", type=Path)
    parser.add_argument("--pid", type=int)
    run(parser.parse_args())
