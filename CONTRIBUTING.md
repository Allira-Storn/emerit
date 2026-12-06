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
- The public repository runs CI on standard GitHub-hosted Windows runners for branches and pull requests.
  Push the release commit and its matching tag to [Allira-Storn/emerit](https://github.com/Allira-Storn/emerit).
  The version tag runs `tools/package_windows.py` on Windows. It exports the audited revision, installs the build
  dependencies in `tools/windows-build-constraints.txt`, runs lint and the full test suite, and builds the installer
  and portable ZIP. It starts the extracted portable offline and checks its bundled notices.
- Before publication, the runner installs the most recent earlier stable release in a fresh Windows profile with
  synthetic preferences and empty journals. The previous tag’s update code reads the candidate manifest, verifies
  the installer and starts its normal Windows handoff for that running installation. The local build supplies the
  two unpublished files. The check requires a responsive window showing the new version in the same installation,
  ownership of the same data folder, the new registered version and the saved preferences after shutdown.
  The publish job verifies the checksums and uploads both downloads, `SHA256SUMS` and `latest.json` with the release notes.
  If a build stops before publication, open **Actions → Windows release → Run workflow**, select `main` and enter
  the existing version tag. Leave **Publish verified files to GitHub Releases** unchecked for a verification-only run,
  or check it to publish after all checks pass. GitHub uses the workflow and packaging driver from `main`. The application, dependencies,
  tests and release notes come from the tag. For the Windows release each test file gets its own process and
  Qt application lifetime. The runner executes four files at a time and requires every file to pass.
- The allira.space Django site renders the project page. `https://allira.space/emerit` redirects visitors to
  `/fr/emerit/` or `/en/emerit/` according to their language.
- Once the release is public, verify that the [latest GitHub manifest](https://github.com/Allira-Storn/emerit/releases/latest/download/latest.json)
  names the new version and matches the downloaded installer's size and SHA-256. Publishing a stable GitHub
  release makes its manifest available to Emerit. For versions 1.0.0 and 1.0.1, the site can redirect
  `https://allira.space/emerit/latest.json` to that same GitHub address.
- For a new starter catalogue, upload to `/srv/allira/ops/emerit/` as described in the **Emerit** section of
  the site's `ops/DEPLOY.md`. Upload each file under a temporary name and rename it into place.
  Publish `seed/seed-<sha256>.sqlite3.gz` before replacing `seed/seed.json`.
- To rehearse locally on 64-bit Windows before tagging, run `python tools/package_windows.py --rehearsal`.
  The rehearsal folder under `dist/` is for verification. Release downloads come from the tagged build.
- Patch for fixes, minor for features, major for a change that breaks the database schema compatibility or the
  command line.

## Where things live

- `src/emerit`: the core (journals, EDDN, sources, rules, scoring, strategy) with no Qt dependency; `src/emerit/app`:
  the engine, jobs and the Qt window.
- `src/emerit/data`: game rules and measured tables (TOML), each with its sources and dates.
- `tests`: pytest; `tools`: measurement and maintenance scripts; `installer`: the Inno Setup script.
