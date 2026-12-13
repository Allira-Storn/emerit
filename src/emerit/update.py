# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Installed copies can prepare an official update for the next start or install on request.

The setup is downloaded into the `updates` folder of the data folder
and its sha256 checked against the manifest; then Emerit quits and a helper waits for the process to exit before
running the installer silently (the per-user Inno Setup upgrade in place), which relaunches Emerit. A portable copy
(no `install.ini` next to the executable) only gets the notice and the address of the page. The manifest request
carries nothing but the User-Agent, which already names Emerit and its version.

The project manifest can point to Emerit's installer under the matching GitHub release tag.
Same-host installers remain supported for existing manifests.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from emerit import PROJECT_URL, SOURCE_URL, __version__
from emerit.config import DEFAULT_UPDATE_URL, Settings
from emerit.i18n import N_, Refusal
from emerit.net import HttpClient

LATEST_FILE = "latest.json"
LEGACY_UPDATE_URL = f"{PROJECT_URL}/{LATEST_FILE}"
UPDATES_DIR = "updates"  # under the data folder: the downloaded setup, replaced at the next update
VERSION_RE = re.compile(r"^\s*v?(\d+)\.(\d+)\.(\d+)(?:[-+][0-9A-Za-z.+-]*)?\s*$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SETUP_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.exe$")  # a file name, nothing else
INSTALLER_SWITCHES = ("/SILENT", "/CLOSEAPPLICATIONS", "/NORESTART")


class UpdateError(RuntimeError):
    """A manifest that cannot be trusted, or a download that does not match it."""

    def __init__(self, template: str, *values: object) -> None:
        self.template = template
        self.values = values
        super().__init__(template.format(*values) if values else template)


@dataclass(frozen=True, slots=True)
class Release:
    version: str
    setup_url: str  # absolute, resolved against the manifest's address
    sha256: str
    size: int | None
    published: str
    notes_url: str

    @property
    def setup_name(self) -> str:
        """The last segment of the setup address; `read_latest` and `setup_path` accept a plain file name only."""
        return urllib.parse.urlsplit(self.setup_url).path.rsplit("/", 1)[-1]


def parse_version(text: str) -> tuple[int, int, int]:
    """`major.minor.patch` of a version string (a leading `v` and any suffix are ignored)."""
    found = VERSION_RE.match(text or "")
    if found is None:
        raise Refusal(N_("version illisible : {0!r}"), text)
    return int(found.group(1)), int(found.group(2)), int(found.group(3))


def is_newer(candidate: str, current: str = __version__) -> bool:
    return parse_version(candidate) > parse_version(current)


def github_setup_url(version: str) -> str:
    return f"{SOURCE_URL}/releases/download/v{version}/Emerit-{version}-setup.exe"


def github_release_url(version: str) -> str:
    return f"{SOURCE_URL}/releases/tag/v{version}"


def _same_origin(candidate: str, reference: str) -> bool:
    """Accept a legacy installer served from the same HTTPS authority as its manifest."""
    a, b = urllib.parse.urlsplit(candidate), urllib.parse.urlsplit(reference)
    return a.scheme == b.scheme == "https" and a.netloc.casefold() == b.netloc.casefold()


def read_latest(client: HttpClient, url: str) -> Release:
    """The published release described by `latest.json`, its fields checked before anything is trusted. One attempt:
    the check comes back at its next interval, and a page that does not answer (each refused connection took 23 s on
    6 October 2026, four attempts 102 s) must not hold anything up (D218)."""
    data = client.get_json(url, retries=0)
    if not isinstance(data, dict):
        raise UpdateError(N_("manifeste de mise à jour illisible"))
    setup = str(data.get("setup") or "")
    sha256 = str(data.get("sha256") or "").lower()
    try:
        major, minor, patch_level = parse_version(str(data.get("version") or ""))
    except ValueError as exc:
        raise UpdateError(
            N_("manifeste de mise à jour : version illisible : {0!r}"), str(data.get("version") or "")
        ) from exc
    if SHA256_RE.fullmatch(sha256) is None:
        raise UpdateError(N_("manifeste de mise à jour : empreinte absente ou illisible"))
    setup_url = urllib.parse.urljoin(url, setup)
    version = f"{major}.{minor}.{patch_level}"
    tagged_installer = setup == github_setup_url(version)
    if url == DEFAULT_UPDATE_URL:
        allowed = tagged_installer
    else:
        allowed = _same_origin(setup_url, url) or (url == LEGACY_UPDATE_URL and tagged_installer)
    if not setup or not allowed:
        raise UpdateError(N_("manifeste de mise à jour : installeur hébergé hors de la page du manifeste, refusé"))
    size = data.get("size")
    notes = str(data.get("notes") or "")
    notes_url = urllib.parse.urljoin(url, notes) if notes else PROJECT_URL
    if urllib.parse.urlsplit(notes_url).scheme != "https":
        notes_url = PROJECT_URL
    release = Release(
        version=version,
        setup_url=setup_url,
        sha256=sha256,
        size=int(size) if isinstance(size, int) and not isinstance(size, bool) and size > 0 else None,
        published=str(data.get("published") or ""),
        notes_url=notes_url,
    )
    if SETUP_NAME_RE.fullmatch(release.setup_name) is None:
        raise UpdateError(N_("manifeste de mise à jour : nom d'installeur illisible"))
    return release


def check(settings: Settings, client: HttpClient | None = None) -> Release | None:
    """The release to offer, or None when the running version is current (or no manifest address is set)."""
    if not settings.update_url:
        return None
    client = client or HttpClient(settings)
    release = read_latest(client, settings.update_url)
    return release if is_newer(release.version) else None


def setup_path(settings: Settings, release: Release) -> Path:
    """Where the setup lands: a plain file name inside the `updates` folder, whatever a release object says."""
    folder = settings.data_dir / UPDATES_DIR
    target = folder / release.setup_name
    if SETUP_NAME_RE.fullmatch(release.setup_name) is None or target.parent != folder:
        raise UpdateError(N_("nom d'installeur refusé : ce n'est pas un simple nom de fichier"))
    return target


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def verified(path: Path, release: Release) -> bool:
    """Revalidate cached bytes against the exact release, including a declared length."""
    return (
        path.is_file()
        and not path.is_symlink()
        and (release.size is None or path.stat().st_size == release.size)
        and _sha256(path) == release.sha256
    )


def download(
    settings: Settings,
    release: Release,
    *,
    client: HttpClient | None = None,
    progress: Callable[[int, int | None], None] | None = None,
) -> Path:
    """Download the setup of `release` (resumable) and check its sha256; returns its path. Older downloads are
    removed; a file that does not match the manifest is deleted and refused."""
    client = client or HttpClient(settings)
    target = setup_path(settings, release)
    target.parent.mkdir(parents=True, exist_ok=True)
    for other in target.parent.iterdir():
        if other != target and re.fullmatch(r"Emerit-\d+\.\d+\.\d+-setup\.exe", other.name) and other.is_file():
            other.unlink()
    if target.is_symlink():
        raise UpdateError(N_("nom d'installeur refusé : ce n'est pas un simple nom de fichier"))
    if verified(target, release):
        if progress is not None:
            progress(target.stat().st_size, target.stat().st_size)
        return target
    if target.is_file() and release.size and target.stat().st_size >= release.size:
        target.unlink()
    client.download(release.setup_url, target, progress=progress)
    if not verified(target, release):
        target.unlink()
        raise UpdateError(N_("empreinte de l'installeur différente du manifeste : téléchargement refusé, à relancer"))
    return target


def installed_copy(executable: Path | None = None) -> bool:
    """True for a copy installed by the setup (`install.ini` next to the frozen executable): it can upgrade in
    place. A portable folder or a source checkout cannot."""
    if executable is None:
        if not getattr(sys, "frozen", False):
            return False
        executable = Path(sys.executable)
    return (executable.parent / "install.ini").is_file()


def standard_launch() -> bool:
    """Inno relaunches the installed application without any profile or service overrides."""
    return not getattr(sys, "frozen", False) or len(sys.argv) == 1


def _ps_path(path: Path) -> str:
    # Keep path text (including PowerShell's typographic quote characters) out of the script.
    encoded = base64.b64encode(str(path).encode("utf-8")).decode("ascii")
    return f"[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{encoded}'))"


def launch_command(setup: Path, pid: int, *, sha256: str | None = None, recover: bool = False) -> list[str]:
    """The helper that waits for Emerit (`pid`) to exit, then runs the setup silently: PowerShell is on every
    Windows, and Emerit itself must be gone before the installer replaces its files."""
    resolve = f"$setup = {_ps_path(setup)}; "
    guard = ""
    if sha256 is not None:
        if not SHA256_RE.fullmatch(sha256):
            raise ValueError("Invalid installer checksum")
        guard = (
            "$file = [IO.File]::OpenRead($setup); "
            "$hash = [Security.Cryptography.SHA256]::Create(); "
            "$actual = [BitConverter]::ToString($hash.ComputeHash($file)).Replace('-',''); "
            f"if (-not ($actual -eq '{sha256}')) {{throw 'checksum'}}; "
        )
    switches = ",".join(f"'{switch}'" for switch in INSTALLER_SWITCHES)
    run = f"$p = Start-Process -FilePath $setup -ArgumentList {switches} -ErrorAction Stop -PassThru; "
    if guard:
        run = f"try {{ {guard}{run} }} finally {{ if ($file) {{$file.Dispose()}}; if ($hash) {{$hash.Dispose()}} }}; "
    if recover:
        # Wait only for Setup, never for the application spawned by its successful [Run] entry.
        run = (
            f"try {{ {run}$null = $p.Handle; $p.WaitForExit(); "
            "if (-not ($p.ExitCode -eq 0)) {throw 'installer'} } catch { "
            f"$app = {_ps_path(Path(sys.executable))}; Start-Process -FilePath $app }}"
        )
    script = (
        f"Wait-Process -Id {int(pid)} -ErrorAction SilentlyContinue; $ErrorActionPreference = 'Stop'; {resolve}{run}"
    )
    return [_powershell(), "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", script]


def _powershell() -> str:
    """Windows PowerShell by its full path when it is where Windows puts it, else by name through PATH."""
    root = os.environ.get("SystemRoot", r"C:\Windows")
    candidate = Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return str(candidate) if candidate.is_file() else "powershell.exe"


def launch_installer(setup: Path, pid: int | None = None, *, sha256: str | None = None, recover: bool = False) -> None:
    """Start the helper detached from this process; the caller quits right after."""
    flags = 0
    if sys.platform == "win32":
        # Windows PowerShell can exit successfully without executing -Command with DETACHED_PROCESS.
        flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
    subprocess.Popen(  # noqa: S603 - our own command, no shell
        launch_command(setup, pid or os.getpid(), sha256=sha256, recover=recover),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=flags,
    )


def manifest_for(version: str, setup: Path, *, published: str, notes_url: str) -> dict[str, Any]:
    """The `latest.json` written by the release tooling for a built setup."""
    return {
        "version": version,
        "setup": setup.name,
        "sha256": _sha256(setup),
        "size": setup.stat().st_size,
        "published": published,
        "notes": notes_url,
    }


def dumps_manifest(manifest: dict[str, Any]) -> str:
    return json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"
