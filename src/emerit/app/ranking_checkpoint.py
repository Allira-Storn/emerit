# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Resume a native ranking's dependency index on the same Windows profile after a restart."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import sys
from pathlib import Path

from emerit import candidates, checks, ranking_admission, ranking_refresh, vault
from emerit.powerplay import iso_utc, parse_timestamp
from emerit.storage import repo

_NAME = "ranking-inputs.cache"
# Bump when an evaluator input, clock boundary or calculation changes outside the
# versioned rules, projection, derivation and checklist. UI-only releases can resume the same work.
_POLICY_VERSION = 1
_LIMIT = 64 * 1024 * 1024
_LINE = 256 * 1024
_DOMAIN = "Emerit ranking inputs v1 "
_LOG = logging.getLogger("emerit.diagnostics.destinations")


def _identity(database: Path):
    stat = database.stat()
    if not stat.st_ino:
        raise ValueError("Database file identity unavailable")
    return [stat.st_dev, stat.st_ino]


def _line(value):
    line = json.dumps(value, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode("ascii") + b"\n"
    if len(line) > _LINE:
        raise ValueError("Ranking checkpoint record too large")
    return line


def save(database: Path, baseline, proof):
    """Replace the optional checkpoint only after the native ranking transaction has committed."""
    if sys.platform != "win32" or not baseline.rows:
        return
    import msvcrt

    temp = None
    try:
        header = [
            _POLICY_VERSION,
            checks.SIGNATURE,
            _identity(database),
            proof.run_id,
            proof.payload_digest,
            proof.context_digest,
            baseline.moment.isoformat(),
            baseline.revision,
            baseline.shared,
            baseline.means,
            len(baseline.rows),
            baseline.catalogue.parameter["digest"] if baseline.catalogue is not None else None,
        ]
        digest = hashlib.sha256()
        staging = database.with_name(_NAME + ".pending")
        if staging.is_symlink():
            return
        # A terminated process leaves at most this one staging file. Lock before truncating
        # so a second window cannot interleave its candidate receipts with this writer's.
        with staging.open("a+b") as file:
            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            temp = staging
            file.truncate(0)
            header_line = _line(header)
            file.write(header_line)
            digest.update(header_line)
            for address, row in baseline.rows.items():
                order = [None if value == math.inf else value for value in row.order]
                line = _line(
                    [
                        address,
                        order,
                        row.digest.hex(),
                        None if row.until == math.inf else row.until,
                        row.origins,
                        row.means,
                    ]
                )
                file.write(line)
                digest.update(line)
                if file.tell() > _LIMIT - 4096:
                    return
            seal = vault.protect(_DOMAIN + digest.hexdigest())
            if not seal.startswith(vault.DPAPI_PREFIX):
                return
            file.write(b"#" + seal.encode("ascii"))
        os.replace(temp, database.with_name(_NAME))
        temp = None
    except (OSError, ValueError, UnicodeError):
        _LOG.info("ranking_checkpoint write=unavailable")
    finally:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                _LOG.info("ranking_checkpoint cleanup=unavailable")


def _open_verified(file):
    end = file.seek(0, os.SEEK_END)
    if not 0 < end <= _LIMIT:
        raise ValueError("Invalid checkpoint length")
    file.seek(max(0, end - 4096))
    tail = file.read()
    marker = tail.rfind(b"\n#")
    if marker < 0:
        raise ValueError("Missing checkpoint receipt")
    seal = tail[marker + 2 :].decode("ascii")
    if not seal.startswith(vault.DPAPI_PREFIX):
        raise ValueError("Unprotected checkpoint")
    signed = vault.unprotect(seal)
    size = end - len(tail) + marker + 1
    file.seek(0)
    digest = hashlib.sha256()
    remaining = size
    while remaining:
        chunk = file.read(min(remaining, 256 * 1024))
        if not chunk:
            raise ValueError("Incomplete checkpoint")
        digest.update(chunk)
        remaining -= len(chunk)
    if _DOMAIN + digest.hexdigest() != signed:
        raise ValueError("Invalid checkpoint receipt")
    file.seek(0)
    return size, digest.digest()


def load(database, conn, owner, context):
    """Recover certificates, never a current publication. Each candidate binding is checked again on use."""
    if sys.platform != "win32":
        return None
    try:
        with database.with_name(_NAME).open("rb") as file:
            size, expected = _open_verified(file)
            header = file.readline(_LINE + 1)
            version, checklist, identity, run, payload, config, at, revision, shared, means, count, ships = json.loads(
                header
            )
            if (
                version != _POLICY_VERSION
                or checklist != checks.SIGNATURE
                or identity != _identity(database)
                or not 0 < count <= candidates.RANKING_MAX_ROWS
                or config != ranking_admission._context_digest(context)
            ):
                return None
            head = repo.latest_candidate_run(conn)
            if head is None or head["run_id"] != run:
                return None
            parameters = json.loads(head["parameters"])
            if not isinstance(parameters, dict) or parameters.get(checks.PARAMETER) != checks.SIGNATURE:
                return None
            proof = ranking_admission.parse_proof(parameters)
            if not isinstance(proof, ranking_admission.StoredProof) or (
                proof.payload_digest,
                proof.context_digest,
                proof.count,
                proof.run_id,
                proof.snapshot_at,
            ) != (payload, config, count, run, iso_utc(parse_timestamp(at))):
                return None
            baseline = ranking_refresh.Baseline(owner, context, parse_timestamp(at), shared, means, revision, run=run)
            catalogue = parameters.get(candidates.FLEET_CATALOGUE_PARAMETER)
            if (catalogue.get("digest") if isinstance(catalogue, dict) else None) != ships:
                return None
            if catalogue is not None:
                if candidates.received_ship_catalogue(catalogue) is None:
                    return None
                baseline.catalogue = candidates._FleetCatalogue()
                baseline.catalogue.parameter = catalogue
                baseline.catalogue.index = {entry["fingerprint"]: i for i, entry in enumerate(catalogue["entries"])}
            digest = hashlib.sha256(header)
            for _ in range(count):
                line = file.readline(_LINE + 1)
                if len(line) > _LINE or not line.endswith(b"\n"):
                    return None
                digest.update(line)
                address, order, frame, until, origins, commodities = json.loads(line)
                baseline.rows[address] = ranking_refresh.Row(
                    tuple(math.inf if value is None else value for value in order),
                    bytes.fromhex(frame),
                    math.inf if until is None else until,
                    None if origins is None else tuple(origins),
                    tuple(commodities),
                )
            if file.tell() == size and len(baseline.rows) == count and digest.digest() == expected:
                return baseline
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        _LOG.info("ranking_checkpoint read=unavailable")
    return None
