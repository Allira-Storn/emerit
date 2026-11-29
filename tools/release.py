# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Cut a release: bump the version, turn the "Unreleased" section of the changelog into a dated version section,
commit and tag. A version tag pushed to the public repository builds and publishes the Windows downloads.

Usage:
    python tools/release.py --check-source-history  # require a complete public source history before packaging
    python tools/release.py --patch|--minor|--major [--dry-run]
    python tools/release.py --notes v0.3.0        # print the changelog section of a version
    python tools/release.py --latest installer/Output/Emerit-0.3.0-setup.exe   # write latest.json

The version has a single source, `src/emerit/__init__.py`; `pyproject.toml` reads it.
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INIT = ROOT / "src" / "emerit" / "__init__.py"
CHANGELOG = ROOT / "CHANGELOG.md"
VERSION_RE = re.compile(r'^__version__ = "(\d+)\.(\d+)\.(\d+)"$', re.MULTILINE)


def current_version(init: Path = INIT) -> tuple[int, int, int]:
    match = VERSION_RE.search(init.read_text(encoding="utf-8"))
    if match is None:
        raise SystemExit("version not found in src/emerit/__init__.py")
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def bump(version: tuple[int, int, int], part: str) -> tuple[int, int, int]:
    major, minor, patch = version
    if part == "major":
        return major + 1, 0, 0
    if part == "minor":
        return major, minor + 1, 0
    return major, minor, patch + 1


def section(text: str, heading: str) -> str:
    """The body of the changelog section whose heading starts with `heading` (e.g. "## [0.3.0]")."""
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if line.startswith(heading)), None)
    if start is None:
        return ""
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    return "\n".join(lines[start + 1 : end]).strip()


def release_changelog(text: str, version: str, day: dt.date) -> str:
    """Rename "Unreleased" into the version section and open a fresh empty "Unreleased" above it."""
    body = section(text, "## [Unreleased]")
    if not body:
        raise SystemExit("the Unreleased section of CHANGELOG.md is empty: nothing to release")
    return text.replace("## [Unreleased]", f"## [Unreleased]\n\n## [{version}] - {day.isoformat()}", 1)


def run(*args: str, dry_run: bool = False) -> None:
    print("$", " ".join(args))
    if not dry_run:
        subprocess.run(args, cwd=ROOT, check=True)


def check_source_history(root: Path = ROOT) -> None:
    """Refuse a release whose reachable Git history contains private working files."""
    git = ("git", "--no-replace-objects", "-C", str(root))
    shallow = subprocess.check_output([*git, "rev-parse", "--is-shallow-repository"], text=True).strip()
    if shallow != "false":
        raise SystemExit("Release checks need the full history of the tagged revision.")
    paths = (
        ":(icase,glob)**/work/**",
        ":(icase,glob)**/.claude/**",
        ":(icase,glob)**/.worktrees/**",
        ":(icase,glob)**/scratchpad/**",
        ":(icase,glob)**/.codex/**",
        ":(icase,glob)**/.env",
        ":(icase,glob)**/AGENTS.md",
        ":(icase,glob)**/CLAUDE*.md",
        ":(icase,glob)**/*.sqlite*",
        ":(icase,glob)**/*.log",
        ":(icase,glob)**/*.log.gz",
        ":(icase,glob)**/*.log.bz2",
        ":(icase,glob)**/Journal.*",
        ":(icase,glob)**/Market.json",
        ":(icase,glob)**/Cargo.json",
        ":(icase,glob)**/Status.json",
        ":(icase,glob)**/NavRoute.json",
        ":(icase,glob)**/Shipyard.json",
        ":(icase,glob)**/Backpack.json",
        ":(icase,glob)**/export_journals.py",
        ":(icase,glob)**/test_export_journals.py",
    )
    # The template exception applies only to the configuration check. A private folder remains private.
    local_config = (":(icase,glob)**/.env.*", ":(exclude,glob)**/.env.example")
    for pathspec in (paths, local_config):
        found = subprocess.check_output(
            [*git, "log", "--full-history", "--no-renames", "-1", "--format=%H", "HEAD", "--", *pathspec], text=True
        )
        if found.strip():
            raise SystemExit("The release history contains private paths. Use the audited public source branch.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--major", action="store_const", const="major", dest="part")
    group.add_argument("--minor", action="store_const", const="minor", dest="part")
    group.add_argument("--patch", action="store_const", const="patch", dest="part")
    parser.add_argument("--notes", metavar="vX.Y.Z", help="print the changelog section of that version and exit")
    parser.add_argument(
        "--latest",
        metavar="SETUP",
        help="write latest.json (version, setup, sha256, size, published, notes) for that built setup",
    )
    group.add_argument("--check-source-history", action="store_true", help="check the entire reachable release history")
    parser.add_argument("--dry-run", action="store_true", help="show what would change without writing")
    args = parser.parse_args(argv)
    if args.check_source_history:
        check_source_history()
        return 0
    text = CHANGELOG.read_text(encoding="utf-8")
    if args.latest:
        from emerit import update

        setup = Path(args.latest)
        version = ".".join(str(n) for n in current_version())
        if setup.name != f"Emerit-{version}-setup.exe":
            raise SystemExit("Installer filename differs from the source version.")
        manifest = update.manifest_for(
            version, setup, published=dt.date.today().isoformat(), notes_url=update.github_release_url(version)
        )
        manifest["setup"] = update.github_setup_url(version)
        (ROOT / update.LATEST_FILE).write_text(update.dumps_manifest(manifest), encoding="utf-8", newline="\n")
        print(f"{update.LATEST_FILE}: {version}, {setup.name}, {manifest['sha256'][:12]}…")
        return 0
    if args.notes:
        version = args.notes.removeprefix("v")
        body = section(text, f"## [{version}]")
        if not body:
            raise SystemExit(f"no changelog section for {version}")
        print(body)
        return 0
    if not args.part:
        parser.error("choose --major, --minor, --patch, --check-source-history, --notes or --latest")
    if not args.dry_run:
        check_source_history()
    status = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True, check=True)
    if status.stdout.strip() and not args.dry_run:
        raise SystemExit("the working tree is not clean: commit or stash first")
    old = current_version()
    new = bump(old, args.part)
    version = ".".join(str(n) for n in new)
    print(f"{'.'.join(str(n) for n in old)} -> {version}")
    new_changelog = release_changelog(text, version, dt.date.today())
    new_init = VERSION_RE.sub(f'__version__ = "{version}"', INIT.read_text(encoding="utf-8"))
    if not args.dry_run:
        CHANGELOG.write_text(new_changelog, encoding="utf-8", newline="\n")
        INIT.write_text(new_init, encoding="utf-8", newline="\n")
    run("git", "add", str(CHANGELOG.relative_to(ROOT)), str(INIT.relative_to(ROOT)), dry_run=args.dry_run)
    run("git", "commit", "-m", f"chore(release): v{version}", dry_run=args.dry_run)
    run("git", "tag", "-a", f"v{version}", "-m", f"Emerit {version}", dry_run=args.dry_run)
    print(f"Push the source commit and tag v{version} to the public repository to build the release.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
