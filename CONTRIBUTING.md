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
Both Windows workflows run the same groups and print the last 32 KiB of output from each failing group.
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
- To release, on a clean tree: `python tools/release.py --patch` (or `--minor`, `--major`). The script bumps the
  version, dates the changelog section, commits `chore(release): vX.Y.Z` and creates the tag. Then
  Push that tag with `git push origin refs/tags/vX.Y.Z`, using the version just created. The Windows job archives
  the tagged sources and extracts them into a fresh directory to run the tests and build the portable ZIP and
  installer. It starts the extracted portable on an empty profile and compares its licence and attribution files
  with the source package. A separate job checks the transferred files and publishes the portable, installer,
  source ZIP, `SHA256SUMS` and `latest.json`. The matching changelog entry supplies the release notes.
  The same five files are then put on the project page, which is where players download them and where the
  application reads `latest.json` to offer the update.
- Patch for fixes, minor for features, major for a change that breaks the database schema compatibility or the
  command line.

## Where things live

- `src/emerit`: the core (journals, EDDN, sources, rules, scoring, strategy) with no Qt dependency; `src/emerit/app`:
  the engine, jobs and the Qt window.
- `src/emerit/data`: game rules and measured tables (TOML), each with its sources and dates.
- `tests`: pytest; `tools`: measurement and maintenance scripts; `installer`: the Inno Setup script.
