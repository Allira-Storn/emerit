# SPDX-License-Identifier: GPL-3.0-or-later
"""Prepare an official installer for a single handoff at the next interactive start."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import sys
from contextlib import closing

from emerit import __version__, update, vault
from emerit.config import DEFAULT_UPDATE_URL, Settings
from emerit.storage import db, repo, usage

log = logging.getLogger(__name__)
READY = "ui:update:ready"
ATTEMPT = "ui:update:attempt"
OFFER = "ui:update:offer"


def enabled(settings: Settings) -> bool:
    return (
        settings.update_install
        and settings.update_check
        and settings.jobs_enabled
        and not settings.offline_mode
        and settings.update_url == DEFAULT_UPDATE_URL
        and update.installed_copy()
        and update.standard_launch()
    )


def offered(conn: sqlite3.Connection, release: update.Release | None) -> bool:
    """Revoke a replaced or withdrawn offer before starting another download."""
    digest = release.sha256 if release else ""
    with db.write_transaction(conn):
        if repo.get_meta(conn, OFFER) != digest:
            repo.delete_meta(conn, READY)
            repo.set_meta(conn, OFFER, digest)
        return bool(digest and repo.get_meta(conn, ATTEMPT) != digest)


def _binding(settings: Settings) -> list[str]:
    return ["Emerit setup v1", __version__, sys.executable, str(settings.db_path.resolve())]


def prepare(settings: Settings, release: update.Release) -> bool:
    """Only seal the result of a verified download under the current Windows account."""
    if not enabled(settings) or release.setup_url != update.github_setup_url(release.version):
        return False
    receipt = vault.protect(json.dumps([_binding(settings), release.version, release.sha256, release.size]))
    if not receipt.startswith(vault.DPAPI_PREFIX):
        return False
    with closing(db.connect(settings.db_path)) as conn, db.write_transaction(conn):
        if repo.get_meta(conn, OFFER) != release.sha256 or repo.get_meta(conn, ATTEMPT) == release.sha256:
            return False
        repo.set_meta(conn, READY, receipt)
    return True


def _release(settings: Settings, receipt: str) -> update.Release | None:
    if not receipt.startswith(vault.DPAPI_PREFIX):
        return None
    binding, version, digest, size = json.loads(vault.unprotect(receipt))
    if (
        binding != _binding(settings)
        or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version)
        or not update.is_newer(version)
        or not update.SHA256_RE.fullmatch(digest)
        or (size is not None and (type(size) is not int or size <= 0))
    ):
        return None
    return update.Release(version, update.github_setup_url(version), digest, size, "", "")


def launch_ready(settings: Settings) -> bool:
    """No network at startup. Claim once before handing off so a failed installer cannot loop."""
    if not enabled(settings) or not settings.db_path.is_file():
        return False
    try:
        with closing(db.connect_readonly(settings.db_path)) as reader:
            receipt = repo.get_meta(reader, READY)
        if not isinstance(receipt, str) or not receipt:
            return False
        release = _release(settings, receipt)
        if release is None:
            return False
        target = update.setup_path(settings, release)
        intact = update.verified(target, release)
        with closing(db.connect(settings.db_path)) as conn, db.write_transaction(conn):
            if repo.get_meta(conn, READY) != receipt or repo.get_meta(conn, OFFER) != release.sha256:
                return False
            repo.delete_meta(conn, READY)
            if not intact or repo.get_meta(conn, ATTEMPT) == release.sha256:
                return False
            repo.set_meta(conn, ATTEMPT, release.sha256)
        update.launch_installer(target, sha256=release.sha256, recover=True)
        return True
    except (OSError, sqlite3.Error, usage.UsageError, ValueError, TypeError, RecursionError):
        log.warning("Could not start the prepared update. Continuing with the current version.", exc_info=True)
        return False
