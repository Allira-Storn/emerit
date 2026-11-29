# Contributing to Emerit

Emerit is a Windows desktop application written in Python 3.13 with PySide6.

## Set up

```powershell
py -3.13 -m venv .venv
.venv\Scripts\python -m pip install -e .[dev,ui]
.venv\Scripts\python tools\run_tests.py
.venv\Scripts\python -m ruff check src tests tools
.venv\Scripts\python -m ruff format src tests tools
```

`tools\run_tests.py` runs the whole suite in groups of 250 tests, each group in its own process, eight at a time.
The local release build runs the same groups and prints the last 32 KiB of output from each failing group.
Use `python -m pytest <file>` to run one test file while you work on it.
Tests use synthetic journals and temporary folders only: never point them at real game files or a real `.env`.
To try the application on real journals, run it with `--no-env-file --data-dir <folder outside the journals>`.

For a Windows executable, install `.[build]` and run `.\build_exe.ps1`. The script writes the result under `dist/`,
uses a unique system temporary directory for PyInstaller's work, specification and cache, and removes it afterward.
Close any instance running from `dist/` before rebuilding.

## Versions and releases

- The version lives in `src/emerit/__init__.py` (`__version__`) and follows `major.minor.patch`. `pyproject.toml`
  reads it; the window title, the CLI (`emerit --version`) and the HTTP User-Agent show it.
- Every user-visible change gets a line under `## [Unreleased]` in `CHANGELOG.md`, in the commit that makes it.
- Release from a complete checkout of the audited public history. `python tools/release.py --check-source-history`
  checks all reachable revisions for private paths, including files removed in a later commit. Review source text,
  test fixtures, translations and bundled assets for personal data before tagging.
- On the clean source branch, run `python tools/release.py --patch` (or `--minor`, `--major`) to date the changelog,
  commit the version and create the matching tag. Use Python 3.13, 64-bit Windows and Inno Setup 6.
- Run `python tools/package_windows.py` from that checkout. It exports the tagged revision to a temporary folder,
  installs its build dependencies using `tools/windows-build-constraints.txt`, runs lint and the full test suite, builds the installer and portable ZIP,
  and starts the extracted portable offline with an empty profile. It verifies the bundled notices and the
  installer size and SHA-256 recorded in the update manifest. The completed downloads are in `dist/release-X.Y.Z/`.
  For a local rehearsal before tagging, use `--rehearsal`. Rehearsal files go into a separate folder.
- Push the verified source commit and its matching tag to the [source repository](https://github.com/Allira-Storn/emerit).
  Make the tag accessible to players before offering the corresponding binaries. Link to it from the download page.
- Upload the two versioned Windows downloads and `SHA256SUMS` to `https://allira.space/emerit/`. Add the matching
  changelog section to the page at `#vX.Y.Z`. Download the two files and compare their SHA-256 with the local sums.
  Replace `latest.json` last, then check the installer URL, size and hash from the published manifest.
- Patch for fixes, minor for features, major for a change that breaks the database schema compatibility or the
  command line.

## Where things live

- `src/emerit`: the core (journals, EDDN, sources, rules, scoring, strategy) with no Qt dependency; `src/emerit/app`:
  the engine, jobs and the Qt window.
- `src/emerit/data`: game rules and measured tables (TOML), each with its sources and dates.
- `tests`: pytest; `tools`: measurement and maintenance scripts; `installer`: the Inno Setup script.
