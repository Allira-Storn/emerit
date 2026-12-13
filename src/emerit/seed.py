# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""The seed database (decision D165): a ready-made Emerit database of public galaxy data, built from the Spansh dump
and published as a downloadable file, so that a new installation starts full instead of importing a 4 GB dump.

`build` runs the normal dump import into a fresh database (no journal, no personal data by construction), vacuums
it into a single file, compresses it and writes a manifest (`seed.json`: schema version, date, sizes, sha256).
`fetch` reads the manifest, refuses a seed built by a newer schema, downloads the file with resume, checks its
hash, installs it as the local database when that database is missing or empty, then applies any pending
migration. Nothing is ever overwritten silently: an existing, non-empty database needs `force`.

An incoming schema must exactly match the immutable migrations at its recorded version. Rewritten equivalent
DDL, added ANALYZE statistics, or schema text normalised differently by another SQLite version are refused;
no SQL normalisation or arbitrary executable schema is admitted during local-setting restoration.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import stat
import tempfile
import urllib.parse
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from emerit import __version__, seed_preservation
from emerit.config import Settings
from emerit.i18n import interface
from emerit.msg import Msg
from emerit.net import HttpClient
from emerit.powerplay import now_iso
from emerit.storage import db, repo, schema, usage
from emerit.storage.schema import SCHEMA_VERSION

SEED_FILE = "seed.sqlite3.gz"
MANIFEST_FILE = "seed.json"
INSTALLED_META_KEY = "seed:installed"
DECLINED_META_KEY = "seed:declined"  # the player chose to start without the seed: not offered again
# This legacy offer filter is not proof that local data can be replaced.
OFFER_MAX_SYSTEMS = 1_000
DEFAULT_CENTER = (0.0, 0.0, 0.0)  # Sol: the whole inhabited bubble around it
DEFAULT_RADIUS_LY = 800.0
# tables that never belong in a seed, whatever the import wrote (a fresh database writes none of them)
PRIVATE_TABLES = (
    "pp_cycle_revisions",
    "archive_file_indexes",
    "station_owner_changes",
    "current_faction_state_evidence",
    "archive_zone_replays",
    "archive_faction_rechecks",
    "superseded_faction_presences",
    "journal_events",
    "journal_files",
    "system_visits",
    "mining_sessions",
    "sales",
    "handins",
    "bounties",
    "donations",
    "res_notes",
    "system_penalties",
    "penalty_readings",
    "system_focus",
    "strategy_targets",
    "share_alerts",
    "discord_alert_intents",
    "job_runs",
    "collector_runs",
    "source_requests",
    "candidates",
    "candidate_runs",
    "market_snapshots",
    # the ground survey (D215, D229, D232): your positions, spots, deposits, Rhino sorties and deposit letters
    "ground_samples",
    "ground_spots",
    "ground_deposits",
    "ground_sortie_resumptions",
    "ground_sorties",
    "ground_letters",
    # Purging the source tables above also records their owners. Remove that local history last.
    "ranking_input_changes",
)


class SeedError(RuntimeError):
    def __init__(self, message: str | Msg) -> None:
        super().__init__(message)
        self.message = message

    def __str__(self) -> str:
        return self.message.render(interface()) if isinstance(self.message, Msg) else self.message


@dataclass(frozen=True, slots=True)
class AutomaticOfferAdmission:
    """A perishable local observation, never an installation capability."""

    state: str
    reason: str


_AUTOMATIC_PROTECTED_TABLES = (
    (
        "personal_history",
        (
            "journal_files",
            "journal_events",
            "market_snapshots",
            "system_visits",
            "mining_sessions",
            "sales",
            "handins",
            "bounties",
            "donations",
            "res_notes",
            "system_penalties",
            "penalty_readings",
            "system_focus",
            "ground_samples",
            "ground_spots",
            "ground_deposits",
            "ground_sortie_resumptions",
            "ground_sorties",
            "ground_letters",
        ),
    ),
    (
        "local_choices",
        (
            "strategy_targets",
            "tracked_powers",
            "tracked_zone",
            "archive_days",
            "archive_zone_replays",
            "archive_faction_rechecks",
            "archive_file_indexes",
            "share_alerts",
            "discord_alert_intents",
        ),
    ),
    (
        "local_history",
        (
            "collector_runs",
            "source_requests",
            "job_runs",
            "candidate_runs",
            "candidates",
            "superseded_faction_presences",
            "current_faction_state_evidence",
            "station_owner_changes",
        ),
    ),
)
_AUTOMATIC_MIXED_TABLES = (
    "systems",
    "pp_observations",
    "stations",
    "signal_sightings",
    "ring_signals",
    "body_rings",
    "markets",
    "market_observations",
    "eddn_stats",
    "site_catalog",
    "community_goals",
    "bodies",
    "body_volcanism",
    "system_factions",
    "system_faction_rosters",
    "partial_faction_reports",
    "commodity_means",
    "faction_history",
    "conflict_history",
    "factions",
)


def _offer_rows(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> list[Any]:
    cursor = conn.execute(sql, params)
    try:
        return cursor.fetchall()
    finally:
        cursor.close()


def _offer_version(conn: sqlite3.Connection) -> int:
    rows = _offer_rows(conn, "PRAGMA data_version")
    if len(rows) != 1 or len(rows[0]) != 1 or type(rows[0][0]) is not int or rows[0][0] < 0:
        raise ValueError("Invalid local observation version")
    return rows[0][0]


def _automatic_offer_snapshot(conn: sqlite3.Connection) -> AutomaticOfferAdmission:
    version = _offer_rows(conn, "PRAGMA user_version")
    if len(version) != 1 or type(version[0][0]) is not int or version[0][0] != SCHEMA_VERSION:
        return AutomaticOfferAdmission("unknown", "schema")
    trusted = _trusted_schema(SCHEMA_VERSION)
    local = _offer_rows(
        conn,
        "SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name,tbl_name,sql LIMIT ?",
        (len(trusted) + 1,),
    )
    classified = {
        "meta",
        "fleet_input_revision",
        "journal_event_revision",
        "pp_cycle_revisions",
        "ranking_input_changes",
        *_AUTOMATIC_MIXED_TABLES,
    }
    for _, tables in _AUTOMATIC_PROTECTED_TABLES:
        classified.update(tables)
    if tuple(tuple(row) for row in local) != trusted or {row[1] for row in trusted if row[0] == "table"} != classified:
        return AutomaticOfferAdmission("unknown", "schema")
    revision = _offer_rows(conn, "SELECT id,revision FROM fleet_input_revision LIMIT 2")
    if len(revision) != 1 or revision[0][0] != 1 or type(revision[0][1]) is not int or revision[0][1] < 0:
        return AutomaticOfferAdmission("unknown", "schema")
    journal = _offer_rows(conn, "SELECT id,typeof(token),length(token) FROM journal_event_revision LIMIT 2")
    if len(journal) != 1 or tuple(journal[0]) != (1, "blob", 16):
        return AutomaticOfferAdmission("unknown", "schema")
    if _offer_rows(
        conn,
        "SELECT 1 FROM pp_cycle_revisions WHERE typeof(cycle_id)!='integer'"
        " OR typeof(token)!='blob' OR length(token)!=16 LIMIT 1",
    ):
        return AutomaticOfferAdmission("unknown", "schema")
    if _offer_rows(
        conn,
        "SELECT 1 FROM meta WHERE typeof(key)='text' AND key COLLATE BINARY IN (?,?) LIMIT 1",
        (INSTALLED_META_KEY, DECLINED_META_KEY),
    ):
        return AutomaticOfferAdmission("protected", "settled_choice")
    for reason, tables in _AUTOMATIC_PROTECTED_TABLES:
        for table in tables:
            if _offer_rows(conn, f"SELECT 1 FROM {table} LIMIT 1"):
                return AutomaticOfferAdmission("protected", reason)
    for table in _AUTOMATIC_MIXED_TABLES:
        if _offer_rows(conn, f"SELECT 1 FROM {table} LIMIT 1"):
            return AutomaticOfferAdmission("unknown", "mixed_content")
    if _offer_rows(
        conn,
        "SELECT 1 FROM ranking_input_changes WHERE domain NOT IN ('system','port','shared')"
        " OR typeof(owner)!='integer' OR (domain='shared' AND owner!=0) OR revision<=0 LIMIT 1",
    ):
        return AutomaticOfferAdmission("unknown", "schema")
    if _offer_rows(conn, "SELECT 1 FROM meta WHERE typeof(key) NOT IN ('text','blob') LIMIT 1"):
        return AutomaticOfferAdmission("unknown", "unclassified_meta")
    preserved, params = seed_preservation._predicate(
        seed_preservation.PRESERVED_PREFIXES, seed_preservation.PRESERVED_KEYS
    )
    protected, private_params = seed_preservation._predicate(
        ("ground:", "ship:", "fleet:", "share:"),
        frozenset(
            {
                "journal_context",
                "trials_state",
                "trials_quay_cargo",
                "trials_backlog_cargo",
                "powerplay:pledged_at",
                "powerplay:rank",
                "powerplay:merits",
            }
        ),
    )
    if _offer_rows(
        conn, f"SELECT 1 FROM meta WHERE NOT {preserved} AND {protected} LIMIT 1", (*params, *private_params)
    ):
        return AutomaticOfferAdmission("protected", "personal_history")
    if _offer_rows(conn, f"SELECT 1 FROM meta WHERE NOT {preserved} LIMIT 1", params):
        return AutomaticOfferAdmission("unknown", "unclassified_meta")
    seed_preservation.capture(conn)
    return AutomaticOfferAdmission("eligible", "only_preserved_choices")


def automatic_offer_admission(conn: sqlite3.Connection) -> AutomaticOfferAdmission:
    """Read one local snapshot on a fresh, dedicated caller-owned readonly connection.

    Readonly provenance belongs to callers using db.connect_readonly; this API
    does not attempt to detect the access mode of an arbitrary SQLite connection.
    """
    result = AutomaticOfferAdmission("unknown", "unreadable")
    opened = False
    before = None
    try:
        if conn.in_transaction:
            return AutomaticOfferAdmission("unknown", "changed")
        before = _offer_version(conn)
        _offer_rows(conn, "SAVEPOINT seed_automatic_offer_read")
        opened = True
        result = _automatic_offer_snapshot(conn)
    except seed_preservation.PreservationError:
        result = AutomaticOfferAdmission("unknown", "preservation")
    except Exception:
        result = AutomaticOfferAdmission("unknown", "unreadable")
    finally:
        if opened:
            try:
                _offer_rows(conn, "RELEASE seed_automatic_offer_read")
            except Exception:
                result = AutomaticOfferAdmission("unknown", "unreadable")
    if opened:
        try:
            if conn.in_transaction or _offer_version(conn) != before:
                result = AutomaticOfferAdmission("unknown", "changed")
        except Exception:
            result = AutomaticOfferAdmission("unknown", "unreadable")
    return result


_AutomaticSource = tuple[Path, tuple[int, int] | None, str]


def _automatic_source(settings: Settings) -> _AutomaticSource:
    path = settings.db_path
    canonical = usage.canonical(path)
    try:
        source = canonical.stat(follow_symlinks=False)
    except FileNotFoundError:
        identity = None
    else:
        if not stat.S_ISREG(source.st_mode) or source.st_nlink != 1:
            raise usage.UsageError("Invalid automatic offer source")
        identity = (source.st_dev, source.st_ino)
        if any(type(value) is not int or value < 0 for value in identity) or identity[1] == 0:
            raise usage.UsageError("Invalid automatic offer source identity")
    if settings.db_path != path or usage.canonical(path) != canonical:
        raise usage.UsageError("The automatic offer source changed")
    return canonical, identity, str(path)


def _offer_reader_owned(conn: sqlite3.Connection, path: Path, lease: usage.Lease) -> bool:
    return getattr(conn, "_lease", None) is lease and not lease.closed and lease.path == path


def _automatic_source_unchanged(settings: Settings, source: _AutomaticSource | None) -> bool:
    try:
        return source is not None and _automatic_source(settings) == source
    except Exception:
        return False


def automatic_offer_status(settings: Settings) -> AutomaticOfferAdmission:
    """Qualify the actual configured path without creating a database or trusting is_file failures."""
    result = AutomaticOfferAdmission("unknown", "unreadable")
    conn = None
    source = None
    requested_path = str(settings.db_path)
    try:
        source = _automatic_source(settings)
        path, identity, _ = source
        if identity is None:
            result = AutomaticOfferAdmission("eligible", "database_absent")
        else:
            conn = db.connect_readonly(path)
            lease = getattr(conn, "_lease", None)
            if lease is None or not _offer_reader_owned(conn, path, lease) or _automatic_source(settings) != source:
                result = AutomaticOfferAdmission("unknown", "changed")
            else:
                result = automatic_offer_admission(conn)
                if not _offer_reader_owned(conn, path, lease):
                    result = AutomaticOfferAdmission("unknown", "changed")
    except usage.UsageError:
        result = AutomaticOfferAdmission("unknown", "in_use")
    except Exception:
        result = AutomaticOfferAdmission("unknown", "unreadable")
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                result = AutomaticOfferAdmission("unknown", "unreadable")
    if source is not None:
        try:
            if str(settings.db_path) != requested_path or _automatic_source(settings) != source:
                result = AutomaticOfferAdmission("unknown", "changed")
        except Exception:
            result = AutomaticOfferAdmission("unknown", "changed")
    return result


def _require_automatic_offer(admission: AutomaticOfferAdmission) -> None:
    if admission.state == "eligible":
        return
    if admission.state == "protected" and admission.reason == "settled_choice":
        raise SeedError(Msg("Une trace d'installation ou de refus existe déjà. Rien n'a été remplacé."))
    if admission.state == "protected":
        raise SeedError(Msg("Des données locales doivent être conservées. Rien n'a été remplacé."))
    raise SeedError(Msg("La conservation des données locales n'a pas pu être vérifiée. Rien n'a été remplacé."))


def _automatic_offer_capture(
    settings: Settings, conn: sqlite3.Connection, lease: usage.Lease, source: _AutomaticSource | None
) -> seed_preservation.Snapshot:
    snapshot = None
    try:
        if source is not None and _offer_reader_owned(conn, source[0], lease) and _automatic_source(settings) == source:
            before = _offer_version(conn)
            _require_automatic_offer(automatic_offer_admission(conn))
            snapshot = seed_preservation.capture(conn)
            if (
                _offer_version(conn) != before
                or not _offer_reader_owned(conn, source[0], lease)
                or _automatic_source(settings) != source
            ):
                snapshot = None
    except SeedError:
        raise
    except Exception:
        snapshot = None
    if snapshot is None:
        _require_automatic_offer(AutomaticOfferAdmission("unknown", "changed"))
    return snapshot


@dataclass(frozen=True, slots=True)
class Manifest:
    schema_version: int
    emerit_version: str
    built_at: str
    dump_modified: str
    center: tuple[float, float, float]
    radius_ly: float
    systems: int
    stations: int
    markets: int
    size: int
    size_gz: int
    sha256: str
    file: str = SEED_FILE
    community_quotes: int = 0
    community_latest: str = ""
    community_power_systems: int = 0
    community_faction_systems: int = 0
    community_ring_surveys: int = 0
    community_dates: dict[str, str] = field(default_factory=dict)

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2)

    @classmethod
    def from_json(cls, data: Any) -> Manifest:
        if not isinstance(data, dict):
            raise SeedError(Msg("Le manifeste de la base de départ est illisible."))
        try:
            center = data.get("center") or DEFAULT_CENTER
            return cls(
                schema_version=int(data["schema_version"]),
                emerit_version=str(data.get("emerit_version", "")),
                built_at=str(data.get("built_at", "")),
                dump_modified=str(data.get("dump_modified", "")),
                center=(float(center[0]), float(center[1]), float(center[2])),
                radius_ly=float(data.get("radius_ly", DEFAULT_RADIUS_LY)),
                systems=int(data.get("systems", 0)),
                stations=int(data.get("stations", 0)),
                markets=int(data.get("markets", 0)),
                size=int(data.get("size", 0)),
                size_gz=int(data.get("size_gz", 0)),
                sha256=str(data["sha256"]),
                file=str(data.get("file") or SEED_FILE),
                community_quotes=int(data.get("community_quotes", 0)),
                community_latest=str(data.get("community_latest") or ""),
                community_power_systems=int(data.get("community_power_systems", 0)),
                community_faction_systems=int(data.get("community_faction_systems", 0)),
                community_ring_surveys=int(data.get("community_ring_surveys", 0)),
                community_dates={
                    key: stamp
                    for key, stamp in dict(data.get("community_dates") or {}).items()
                    if key in ("powerplay", "factions", "rings") and isinstance(stamp, str)
                },
            )
        except (KeyError, TypeError, ValueError, IndexError) as exc:
            raise SeedError(Msg("Le manifeste de la base de départ est incomplet ou invalide.")) from exc


def offer_wanted(path: Path) -> bool:
    """Whether the first-launch offer still makes sense: no seed installed nor declined, and a database that is
    missing or holds fewer than OFFER_MAX_SYSTEMS systems."""
    if not path.is_file():
        return True
    try:
        conn = db.connect_readonly(path)
    except Exception:  # noqa: BLE001 - unreadable file: not ours to overwrite
        return False
    try:
        try:
            settled = conn.execute(
                "SELECT 1 FROM meta WHERE key IN (?, ?) LIMIT 1", (INSTALLED_META_KEY, DECLINED_META_KEY)
            ).fetchone()
            if settled is not None:
                return False
            return int(conn.execute("SELECT count(*) FROM systems").fetchone()[0]) < OFFER_MAX_SYSTEMS
        except sqlite3.Error:
            return True
    finally:
        conn.close()


def decline(settings: Settings) -> None:
    """Remember that the player starts without the seed: the offer is not repeated at the next launch."""
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = db.connect(settings.db_path)
    try:
        schema.initialize(conn)
        conn.execute("BEGIN IMMEDIATE")
        try:
            repo.set_meta(conn, DECLINED_META_KEY, now_iso())
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()


def database_is_empty(path: Path) -> bool:
    """No database, or one without a single system: a seed can be installed without losing anything."""
    if not path.is_file():
        return True
    try:
        conn = db.connect_readonly(path)
    except Exception:  # noqa: BLE001 - unreadable file: not ours to overwrite
        return False
    try:
        try:
            return int(conn.execute("SELECT count(*) FROM systems").fetchone()[0]) == 0
        except sqlite3.Error:
            return True
    finally:
        conn.close()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _schema_objects(conn: sqlite3.Connection) -> tuple[tuple[Any, ...], ...]:
    """Receive every schema object, including SQLite's migration-created autoindices."""
    return tuple(
        tuple(row)
        for row in conn.execute("SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name,tbl_name,sql")
    )


@lru_cache(maxsize=SCHEMA_VERSION + 1)
def _trusted_schema(version: int) -> tuple[tuple[Any, ...], ...]:
    """Build the exact trusted DDL at a supported version without any incoming data."""
    if type(version) is not int or not 0 <= version <= SCHEMA_VERSION:
        raise ValueError("Unsupported seed schema version")
    conn = sqlite3.connect(":memory:", isolation_level=None)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        for target in range(1, version + 1):
            schema.apply_migration(conn, target)
        return _schema_objects(conn)
    finally:
        conn.close()


def _admit_schema(conn: sqlite3.Connection) -> None:
    """Refuse noncanonical SQL before integrity checks, migrations or private restoration."""
    version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if version > SCHEMA_VERSION:
        raise SeedError(Msg("La base reçue appartient à une version plus récente d'Emerit."))
    if version < 0 or _schema_objects(conn) != _trusted_schema(version):
        raise SeedError(
            Msg("Le format de la base reçue ne correspond pas à cette version d'Emerit. Rien n'a été remplacé.")
        )


def _supplement(conn, settings, community_db, public_archives, cutoff, center, radius):
    from contextlib import closing

    from emerit import seed_archive, seed_markets, seed_observations
    from emerit.rules import load_rules

    powers = load_rules().headquarters
    seed_observations.prepare(conn)
    rosters, excluded_markets = (
        seed_archive.read(conn, public_archives, settings, cutoff, center, radius, powers)
        if public_archives
        else (0, set())
    )
    quotes, latest, rings = 0, "", 0
    if community_db is not None:
        definitions = {name: sql for kind, name, _, sql in _trusted_schema(SCHEMA_VERSION) if kind == "table"}
        with closing(db.connect_readonly(community_db)) as source:
            source.execute("PRAGMA query_only=ON")
            source.execute("PRAGMA trusted_schema=OFF")
            source.execute("SAVEPOINT seed_public_receipts")
            tables = dict(
                source.execute(
                    "SELECT name,sql FROM main.sqlite_schema WHERE type='table'"
                    " AND name IN ('market_observations','pp_observations','ring_signals')"
                )
            )
            if tables.get("market_observations") != definitions["market_observations"]:
                raise ValueError("Missing public market observation table")
            if tables.get("pp_observations") == definitions["pp_observations"]:
                seed_observations.database_powers(conn, source, cutoff, powers, settings.eddn_future_tolerance_seconds)
            if tables.get("ring_signals") == definitions["ring_signals"]:
                rings = seed_observations.database_rings(conn, source, cutoff)
            quotes, latest = seed_markets.supplement(conn, source, cutoff, excluded_markets)
            source.execute("RELEASE seed_public_receipts")
    pp = seed_observations.install_powers(conn, powers)
    conn.execute("DROP TABLE temp.seed_receipts")
    return quotes, latest, pp, rosters, rings


def build(
    settings: Settings,
    dump: Path,
    out_dir: Path,
    *,
    center: tuple[float, float, float] = DEFAULT_CENTER,
    radius_ly: float = DEFAULT_RADIUS_LY,
    progress: Callable[[Any], None] | None = None,
    community_db: Path | None = None,
    public_archives: Path | None = None,
) -> Manifest:
    """Build a public starter database from the catalog and original community receipts."""
    from emerit.collector import prepare_database
    from emerit.config import holds_data_dir
    from emerit.sources.spansh import import_dump

    if not dump.is_file():
        raise SeedError(f"dump introuvable : {dump}")
    if holds_data_dir(settings.journal_dir.resolve(), out_dir.resolve()):
        raise SeedError("Seed output is inside the game journal directory")
    community = community_db is not None or public_archives is not None
    if public_archives is not None and (
        not public_archives.is_dir()
        or public_archives.is_symlink()
        or public_archives.is_junction()
        or holds_data_dir(settings.journal_dir.resolve(), public_archives.resolve())
    ):
        raise SeedError("A public archive directory outside the game journal directory is required")
    inputs = {dump.resolve(), settings.db_path.resolve()}
    if community_db is not None:
        if not community_db.is_file() or holds_data_dir(settings.journal_dir.resolve(), community_db.resolve()):
            raise SeedError("A community source database outside the game journal directory is required")
        inputs.add(community_db.resolve())
    if any((out_dir / name).resolve() in inputs for name in (MANIFEST_FILE, SEED_FILE)):
        raise SeedError("A seed output would replace an input")
    cutoff = datetime.now(UTC)
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".seed-build-", dir=out_dir) as directory:
        work = Path(directory)
        if not community:
            fresh = replace(settings, data_dir=work, offline_mode=True)
        else:
            # A distributable snapshot uses the standard commodity list and station classifications.
            fresh = Settings(journal_dir=work / "unused", data_dir=work, offline_mode=True, eddn_enabled=False)
        prepare_database(fresh)
        conn = db.connect(fresh.db_path)
        seed_path = work / "seed.sqlite3"
        quotes, latest, pp, rosters, rings = 0, "", 0, 0, 0
        try:
            import_dump(conn, fresh, dump, reference=center, radius_ly=radius_ly, progress=progress)
            with db.write_transaction(conn):
                if community:
                    from emerit.sources.spansh import GALAXY_DUMP_NAME

                    repo.set_meta(conn, "import:galaxy_dump:file", GALAXY_DUMP_NAME)
                    try:
                        quotes, latest, pp, rosters, rings = _supplement(
                            conn, fresh, community_db, public_archives, cutoff, center, radius_ly
                        )
                    except (OSError, EOFError, sqlite3.Error, ValueError, usage.UsageError) as exc:
                        raise SeedError("Unable to read the public observations") from exc
                for table in PRIVATE_TABLES:
                    if conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
                    ).fetchone():
                        conn.execute(f"DELETE FROM {table}")
                seed_preservation.purge_private_meta(conn)
                conn.execute("UPDATE fleet_input_revision SET revision=0 WHERE id=1")
            dates = {}
            if community:
                for key, query in (
                    ("powerplay", "SELECT MAX(pp_observed_at) FROM systems WHERE pp_source IN ('archive','eddn')"),
                    ("factions", "SELECT MAX(observed_at) FROM system_factions WHERE source='archive'"),
                    ("rings", "SELECT MAX(observed_at) FROM ring_signals WHERE source='eddn' AND coverage='complete'"),
                ):
                    if at := conn.execute(query).fetchone()[0]:
                        dates[key] = at
            counts = {
                name: int(conn.execute(f"SELECT count(*) FROM {name}").fetchone()[0])
                for name in ("systems", "stations", "markets")
            }
            conn.execute("VACUUM INTO ?", (str(seed_path),))
        finally:
            conn.close()
        gz_path = work / SEED_FILE
        with seed_path.open("rb") as source, gzip.open(gz_path, "wb", compresslevel=6) as target:
            shutil.copyfileobj(source, target, 1 << 20)
        modified = datetime.fromtimestamp(dump.stat().st_mtime, tz=UTC)
        digest = _sha256(gz_path)
        filename = SEED_FILE if not community else f"seed-{digest}.sqlite3.gz"
        if (out_dir / filename).resolve() in inputs:
            raise SeedError("A seed output would replace an input")
        manifest = Manifest(
            schema_version=SCHEMA_VERSION,
            emerit_version=__version__,
            built_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            dump_modified=modified.strftime("%Y-%m-%dT%H:%M:%SZ"),
            center=center,
            radius_ly=radius_ly,
            systems=counts["systems"],
            stations=counts["stations"],
            markets=counts["markets"],
            size=seed_path.stat().st_size,
            size_gz=gz_path.stat().st_size,
            sha256=digest,
            file=filename,
            community_quotes=quotes,
            community_latest=latest,
            community_power_systems=pp,
            community_faction_systems=rosters,
            community_ring_surveys=rings,
            community_dates=dates,
        )
        manifest_path = work / MANIFEST_FILE
        manifest_path.write_text(manifest.to_json() + "\n", encoding="utf-8")
        # A community snapshot is immutable. Readers holding the previous
        # manifest can finish installing it while a new snapshot is published.
        try:
            os.replace(gz_path, out_dir / filename)
            os.replace(manifest_path, out_dir / MANIFEST_FILE)
        except OSError as exc:
            raise SeedError("Unable to publish the seed package") from exc
    return manifest


def _require_supported_schema(manifest: Manifest) -> None:
    if manifest.schema_version > SCHEMA_VERSION:
        raise SeedError(
            Msg(
                "La base de départ demande une version plus récente d’Emerit (schéma {0}, schéma pris en charge {1})."
                " Mets Emerit à jour puis réessaie.",
                manifest.schema_version,
                SCHEMA_VERSION,
            )
        )


def read_manifest(client: HttpClient, manifest_url: str) -> Manifest:
    try:
        data = client.get_json(manifest_url)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise SeedError(Msg("Le manifeste de la base de départ est illisible.")) from exc
    manifest = Manifest.from_json(data)
    _require_supported_schema(manifest)
    return manifest


def _admit_offered_source(settings: Settings) -> _AutomaticSource:
    """Capture and recheck the destination identity before opening any offered catalogue."""
    try:
        automatic_source = _automatic_source(settings)
    except Exception:
        automatic_source = None
    if automatic_source is None:
        _require_automatic_offer(AutomaticOfferAdmission("unknown", "unreadable"))
    _require_automatic_offer(automatic_offer_status(settings))
    try:
        unchanged = _automatic_source(settings) == automatic_source
    except Exception:
        unchanged = False
    if not unchanged:
        _require_automatic_offer(AutomaticOfferAdmission("unknown", "changed"))
    return automatic_source


def fetch(
    settings: Settings,
    manifest_url: str,
    *,
    client: HttpClient | None = None,
    progress: Callable[[str, int, int | None], None] | None = None,
    force: bool = False,
    automatic_offer: bool = False,
) -> Manifest:
    """Download and install the seed as `settings.db_path`.

    Non-empty databases require `force`. Automatic offers additionally require
    fresh local admission before download and under the final replacement guards;
    `force` never bypasses that admission.
    """
    if type(automatic_offer) is not bool:
        raise TypeError("automatic_offer must be a bool")
    automatic_source = _admit_offered_source(settings) if automatic_offer else None
    if not manifest_url:
        raise SeedError(Msg("Aucune adresse de téléchargement n’est configurée pour la base de départ."))
    if not force and not database_is_empty(settings.db_path):
        raise SeedError(Msg("la base contient déjà des systèmes : rien n'est remplacé (relance avec --force)"))
    requests: list[dict[str, Any]] = []
    client = client or HttpClient(settings, request_log=requests.append)
    manifest = read_manifest(client, manifest_url)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    gz_path = settings.data_dir / SEED_FILE
    installed = False
    try:
        with usage.Lease(gz_path, exclusive=True, timeout=0):
            identity_path = gz_path.with_name(gz_path.name + ".resume.json")
            identity = {"sha256": manifest.sha256.lower(), "size_gz": manifest.size_gz}
            try:
                previous = json.loads(identity_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                previous = None
            if previous != identity or (gz_path.exists() and gz_path.stat().st_size > manifest.size_gz > 0):
                gz_path.unlink(missing_ok=True)
            identity_path.write_text(json.dumps(identity), encoding="utf-8")

            def on_download(done: int, total: int | None) -> None:
                if progress is not None:
                    progress("download", done, total or manifest.size_gz or None)

            file_url = urllib.parse.urljoin(manifest_url, manifest.file)
            client.download(file_url, gz_path, progress=on_download)
            if _sha256(gz_path) != manifest.sha256.lower():
                gz_path.unlink()
                raise SeedError(
                    Msg("L’empreinte du fichier téléchargé diffère de celle du manifeste. Relance le téléchargement.")
                )
            if automatic_offer:
                _install_gz(
                    settings,
                    gz_path,
                    manifest.size or None,
                    manifest.built_at,
                    progress,
                    requests,
                    force=force,
                    automatic_offer=True,
                    _automatic_origin=automatic_source,
                )
            else:
                _install_gz(
                    settings, gz_path, manifest.size or None, manifest.built_at, progress, requests, force=force
                )
            installed = True
            for owned in (gz_path, identity_path):
                try:
                    owned.unlink(missing_ok=True)
                except OSError:
                    pass  # The installation receipt takes priority over cleanup.
    except usage.UsageError as exc:
        if installed:
            return manifest
        raise SeedError(Msg("Ces données sont utilisées par un autre programme. Ferme-le puis réessaie.")) from exc
    except seed_preservation.PreservationError as exc:
        raise SeedError(
            Msg("Les réglages locaux ne peuvent pas être conservés intégralement. Rien n'a été remplacé.")
        ) from exc
    except (sqlite3.Error, OSError) as exc:
        raise SeedError(Msg("La base n'a pas pu être installée. Les données existantes sont conservées.")) from exc
    return manifest


def _require_seed_file(path: Path) -> None:
    if not path.is_file():
        raise SeedError(f"fichier introuvable : {path}")


def install_file(
    settings: Settings,
    path: Path,
    *,
    progress: Callable[[str, int, int | None], None] | None = None,
    force: bool = False,
) -> str:
    """Install a seed received as a file (`seed.sqlite3.gz`, or the manifest `seed.json` next to it, whose sha256
    is then checked): the way a squadron shares a seed without a public release. Returns the seed's build date
    when a manifest was found, else an empty string."""
    manifest = _install_local(settings, path, progress, force=force)
    return manifest.built_at if manifest is not None else ""


def install_offered_file(
    settings: Settings, path: Path, *, progress: Callable[[str, int, int | None], None] | None = None
) -> Manifest:
    """Install the selected manifest after the same profile checks as a first-launch download."""
    origin = _admit_offered_source(settings)
    if path.name.casefold() != MANIFEST_FILE:
        raise SeedError(Msg("Choisis le fichier seed.json fourni avec la base de départ."))
    try:
        manifest = _install_local(settings, path, progress, force=True, automatic_origin=origin)
    except SeedError as exc:
        if isinstance(exc.message, Msg):
            raise
        raise SeedError(
            Msg("Vérifie que seed.json et son archive sont présents et lisibles dans le même dossier.")
        ) from exc
    assert manifest is not None
    return manifest


def _install_local(
    settings: Settings,
    path: Path,
    progress: Callable[[str, int, int | None], None] | None,
    *,
    force: bool,
    automatic_origin: _AutomaticSource | None = None,
) -> Manifest | None:
    if not force and not database_is_empty(settings.db_path):
        raise SeedError(Msg("la base contient déjà des systèmes : rien n'est remplacé (relance avec --force)"))
    if automatic_origin is None and path.is_dir():
        path = path / MANIFEST_FILE if (path / MANIFEST_FILE).is_file() else path / SEED_FILE
    from_manifest = path.suffix.lower() == ".json"
    manifest_path = path if from_manifest else path.with_name(MANIFEST_FILE)
    gz_path = path.with_name(SEED_FILE) if from_manifest else path
    built_at, size, manifest = "", None, None
    _require_seed_file(path)
    if from_manifest or manifest_path.is_file():
        try:
            manifest = Manifest.from_json(json.loads(manifest_path.read_text(encoding="utf-8")))
        except (OSError, UnicodeError, ValueError) as exc:
            raise SeedError(Msg("Le manifeste de la base de départ est illisible.")) from exc
        if from_manifest:
            expected = f"seed-{manifest.sha256.lower()}.sqlite3.gz"
            if manifest.file != SEED_FILE and (
                manifest.file != expected
                or len(manifest.sha256) != 64
                or any(c not in "0123456789abcdef" for c in manifest.sha256.lower())
            ):
                raise SeedError(
                    Msg(
                        "Le nom d’archive indiqué dans seed.json n’est pas pris en charge. Choisis le fichier seed.json"
                        " fourni avec la base de départ."
                    )
                )
            gz_path = manifest_path.with_name(manifest.file)
        _require_supported_schema(manifest)
        built_at, size = manifest.built_at, manifest.size or None
    _require_seed_file(gz_path)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    owned = settings.data_dir / f"seed-input-{uuid.uuid4().hex}.gz"
    spool_lease = None
    installed = False
    try:
        if gz_path.resolve() == (settings.data_dir / SEED_FILE).resolve():
            spool_lease = usage.Lease(gz_path, timeout=0)
        digest = hashlib.sha256()
        copied = 0
        with gz_path.open("rb") as source, owned.open("xb") as target:
            while chunk := source.read(1 << 20):
                target.write(chunk)
                digest.update(chunk)
                copied += len(chunk)
                if automatic_origin is not None and progress is not None:
                    progress("copy", copied, manifest.size_gz or None)
        if manifest is not None and digest.hexdigest() != manifest.sha256.lower():
            raise SeedError(
                Msg("L’empreinte du fichier local diffère de celle du manifeste. Vérifie le fichier choisi.")
            )
        if automatic_origin is None:
            _install_gz(settings, owned, size, built_at, progress, [], force=force)
        else:
            _install_gz(
                settings,
                owned,
                size,
                built_at,
                progress,
                [],
                force=True,
                automatic_offer=True,
                _automatic_origin=automatic_origin,
            )
        installed = True
    except usage.UsageError as exc:
        raise SeedError(Msg("Ces données sont utilisées par un autre programme. Ferme-le puis réessaie.")) from exc
    except seed_preservation.PreservationError as exc:
        raise SeedError(
            Msg("Les réglages locaux ne peuvent pas être conservés intégralement. Rien n'a été remplacé.")
        ) from exc
    except (sqlite3.Error, OSError) as exc:
        raise SeedError(Msg("La base n'a pas pu être installée. Les données existantes sont conservées.")) from exc
    finally:
        if spool_lease is not None:
            try:
                spool_lease.close()
            except usage.UsageError:
                if not installed:
                    raise
        try:
            owned.unlink(missing_ok=True)
        except OSError:
            pass
    return manifest


def _install_gz(
    settings: Settings,
    gz_path: Path,
    size: int | None,
    built_at: str,
    progress: Callable[[str, int, int | None], None] | None,
    requests: list[dict[str, Any]],
    *,
    force: bool,
    automatic_offer: bool = False,
    _automatic_origin: _AutomaticSource | None = None,
) -> None:
    """Prepare a complete private stage, preserve named local settings, then exchange once."""
    if type(automatic_offer) is not bool:
        raise TypeError("automatic_offer must be a bool")
    if automatic_offer:
        try:
            current_source = _automatic_source(settings)
        except Exception:
            current_source = None
        if current_source is None or (_automatic_origin is not None and current_source != _automatic_origin):
            _require_automatic_offer(AutomaticOfferAdmission("unknown", "changed"))
        _automatic_origin = current_source
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    staged = settings.db_path.with_name(settings.db_path.name + f".seed-{uuid.uuid4().hex}")
    exchanged = False
    frozen = None

    def received() -> None:
        nonlocal exchanged
        exchanged = True

    try:
        with gzip.open(gz_path, "rb") as source, staged.open("xb") as target:
            done = 0
            for block in iter(lambda: source.read(1 << 20), b""):
                target.write(block)
                done += len(block)
                if progress is not None:
                    progress("install", done, size)  # may raise to cancel: nothing is swapped yet
        with staged.open("rb") as handle:
            if handle.read(16) != b"SQLite format 3\x00":
                raise SeedError(Msg("Ce fichier ne contient pas de base SQLite compressée."))
        # Only this newly decompressed, owned single-file stage is immutable.
        # Never use this mode to ignore an existing database's WAL.
        _no_sidecars(staged)
        conn = db.connect_readonly(staged, _immutable=True)
        try:
            conn.execute("PRAGMA trusted_schema=OFF")
            _admit_schema(conn)
            if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise SeedError(Msg("La base reçue est endommagée ; rien n'a été remplacé."))
        finally:
            conn.close()
        conn = db.connect(staged)
        try:
            schema.initialize(conn)
            _admit_schema(conn)
            conn.execute("BEGIN IMMEDIATE")
            try:
                # The stage has a new file identity and cannot inherit a fleet read from the seed.
                conn.execute("INSERT OR REPLACE INTO fleet_input_revision(id,revision) VALUES(1,0)")
                for table in PRIVATE_TABLES:
                    conn.execute(f"DELETE FROM {table}")
                seed_preservation.purge_private_meta(conn)
                conn.execute("INSERT OR REPLACE INTO journal_event_revision(id,token) VALUES(1,randomblob(16))")
                schema.initialize_pp_cycle_revisions(conn)
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()
        with usage.Lease(settings.db_path, exclusive=True) as lease:
            from emerit.app import lock

            if lock.other_collector(settings.data_dir) is not None:
                raise usage.UsageError("Another collector is active")
            if automatic_offer and not _automatic_source_unchanged(settings, _automatic_origin):
                _require_automatic_offer(AutomaticOfferAdmission("unknown", "changed"))
            snapshot = seed_preservation.Snapshot((), seed_preservation.DEFAULT_LIMITS)
            alert_receipts: tuple[tuple[seed_preservation.SqlValue, ...], ...] = ()
            if settings.db_path.exists():
                if os.name != "nt":
                    raise SeedError(
                        Msg("Le remplacement d'une base existante n'est pas pris en charge sur ce système.")
                    )
                old = db.connect_readonly(settings.db_path, _lease=lease)
                try:
                    if automatic_offer and not _offer_reader_owned(old, lease.path, lease):
                        _require_automatic_offer(AutomaticOfferAdmission("unknown", "changed"))
                    version = int(old.execute("PRAGMA user_version").fetchone()[0])
                    if version > SCHEMA_VERSION:
                        raise SeedError(Msg("La base existante appartient à une version plus récente d'Emerit."))
                    if not force and old.execute("SELECT 1 FROM systems LIMIT 1").fetchone() is not None:
                        raise SeedError(
                            Msg("la base contient déjà des systèmes : rien n'est remplacé (relance avec --force)")
                        )
                finally:
                    old.close()
                old = db.connect(settings.db_path, _lease=lease)
                try:
                    _standalone(old)
                finally:
                    old.close()
                frozen = usage.NativeGuard(settings.db_path)
                _no_sidecars(settings.db_path)
                with settings.db_path.open("rb") as handle:
                    header = handle.read(20)
                if len(header) != 20 or header[18:20] != b"\x01\x01":
                    raise usage.UsageError("The database is not autonomous")
                old = db.connect_readonly(settings.db_path, _lease=lease)
                try:
                    # This is the final admitted committed state, not the earlier precheck.
                    if int(old.execute("PRAGMA user_version").fetchone()[0]) > SCHEMA_VERSION:
                        raise usage.UsageError("The database version changed")
                    if (
                        int(old.execute("PRAGMA user_version").fetchone()[0]) >= 55
                        and old.execute("SELECT 1 FROM discord_alert_intents LIMIT 1").fetchone() is not None
                    ):
                        raise SeedError(
                            Msg("Vérifie les alertes Discord en attente dans Réglages avant de remplacer la base.")
                        )
                    if not force and old.execute("SELECT 1 FROM systems LIMIT 1").fetchone() is not None:
                        raise SeedError(
                            Msg("la base contient déjà des systèmes : rien n'est remplacé (relance avec --force)")
                        )
                    if automatic_offer:
                        snapshot = _automatic_offer_capture(settings, old, lease, _automatic_origin)
                    else:
                        snapshot = seed_preservation.capture(old)
                    alert_receipts = seed_preservation.capture_alert_receipts(old)
                finally:
                    old.close()
            if automatic_offer and not _automatic_source_unchanged(settings, _automatic_origin):
                _require_automatic_offer(AutomaticOfferAdmission("unknown", "changed"))
            conn = db.connect(staged)
            try:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    seed_preservation.restore(conn, snapshot)
                    seed_preservation.restore_alert_receipts(conn, alert_receipts)
                    for entry in requests:
                        repo.record_source_request(
                            conn,
                            entry["requested_at"],
                            entry["method"],
                            entry["host"],
                            entry["path"],
                            entry["status"],
                            entry["bytes"],
                            entry["duration_ms"],
                            entry.get("error"),
                        )
                    if built_at:
                        repo.set_meta(conn, INSTALLED_META_KEY, built_at)
                    conn.execute("COMMIT")
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise
                _standalone(conn)
            finally:
                conn.close()
            _no_sidecars(staged)
            if frozen is not None:
                frozen.verify()
                _no_sidecars(settings.db_path)
            if progress is not None:
                progress("install", size or 0, size)
            if automatic_offer and not _automatic_source_unchanged(settings, _automatic_origin):
                _require_automatic_offer(AutomaticOfferAdmission("unknown", "changed"))
            usage.install(staged, settings.db_path, frozen=frozen, received=received)
    except BaseException:
        if not exchanged:
            raise
    finally:
        if frozen is not None:
            try:
                frozen.close()
            except usage.UsageError:
                if not exchanged:
                    raise
        for suffix in ("", "-wal", "-shm", "-journal"):
            try:
                Path(str(staged) + suffix).unlink(missing_ok=True)
            except OSError:
                pass


def _standalone(conn: sqlite3.Connection) -> None:
    result = tuple(conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone())
    if result not in {(0, 0, 0), (0, -1, -1)}:
        raise usage.UsageError("The database checkpoint is occupied")
    if conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0].lower() != "delete":
        raise usage.UsageError("The database cannot be made autonomous")


def _no_sidecars(path: Path) -> None:
    if any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
        raise usage.UsageError("The database still has journal sidecars")
