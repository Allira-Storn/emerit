# SPDX-License-Identifier: GPL-3.0-or-later
"""Owned first-launch observations and an atomic, pre-engine choice transaction."""

from __future__ import annotations

import json
import sqlite3
import stat
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from emerit import __version__, candidates, i18n, profile
from emerit.collector import prepare_database
from emerit.config import Settings
from emerit.journal import identity
from emerit.powerplay import parse_timestamp
from emerit.rules import METHODS, GameRules, SquadronChange, load_rules, parse_methods, plan_squadron_change
from emerit.seed_preservation import DEFAULT_LIMITS
from emerit.storage import db, repo, schema, usage

LANGUAGE_META_KEY = f"ui:{i18n.LANGUAGE_KEY}"
OPENING_ACTIONS = frozenset({"here", "destinations", "discord"})
CHOICE_KEYS = (
    "ui:welcomed",
    "ui:power",
    "squadron:faction",
    LANGUAGE_META_KEY,
    profile.JOURNAL_DIR_META_KEY,
    repo.ACTIVITIES_META_KEY,
    repo.MINING_METHODS_META_KEY,
    repo.SQUADRON_ABSENT_META_KEY,
    repo.SQUADRON_MEMBERSHIP_AT_META_KEY,
    repo.SQUADRON_PREVIOUS_META_KEY,
    repo.SQUADRON_STARTUP_META_KEY,
)
_WRITE_KEYS = tuple(dict.fromkeys((*CHOICE_KEYS, *repo.SQUADRON_META_KEYS.values(), repo.SQUADRON_HISTORY_META_KEY)))
type SqlValue = str | bytes | int | float | None


@dataclass(frozen=True, slots=True)
class StartupContext:
    owner: int
    serial: int
    settings_identity: int
    db_path: str
    journal_path: str
    db_identity: tuple[int, int] | None


@dataclass(frozen=True, slots=True)
class MetaField:
    key: str
    present: bool
    sql_type: str | None
    raw: SqlValue


@dataclass(frozen=True, slots=True)
class StartupSnapshot:
    state: str
    context: StartupContext
    fields: tuple[MetaField, ...]
    reason: str = ""


@dataclass(frozen=True, slots=True)
class StartupGameFacts:
    directory_state: str
    commander_name: str | None = None


@dataclass(frozen=True, slots=True)
class StartupActivityFacts:
    activities: frozenset[str] | None = None
    methods: frozenset[str] | None = None


@dataclass(frozen=True, slots=True)
class StartupFacts:
    snapshot: StartupSnapshot
    power_candidate: str | None
    context: StartupContext
    game: StartupGameFacts | None = None
    squadron: identity.SquadronObservation | None = None
    activity_choices: StartupActivityFacts | None = None


@dataclass(frozen=True, slots=True)
class InitialChoices:
    power: str
    faction: str
    language: str | None = None
    journal_dir: str | None = None
    activities: frozenset[str] | None = None
    methods: frozenset[str] | None = None
    no_squadron: bool | None = None


@dataclass(frozen=True, slots=True)
class InitialAttempt:
    context: StartupContext
    baseline: tuple[MetaField, ...]
    choices: InitialChoices
    now: datetime
    squadron_plan: SquadronChange
    journal_choice_allowed: bool = True


@dataclass(frozen=True, slots=True)
class InitialSaveResult:
    state: str
    commit_state: str
    rollback_state: str
    cleanup_confirmed: bool
    attempt: InitialAttempt | None
    warning_facts: tuple[str, str] | None
    reason: str = ""
    effective_settings: Settings | None = None


@dataclass(frozen=True, slots=True)
class FlowOutcome:
    kind: str
    reason: str = ""
    seed_effect: str = "none"
    effective_settings: Settings | None = None
    opening: str | None = None
    journal_selection: profile.JournalSelection | None = None

    def __post_init__(self) -> None:
        """Admit only explicit saved destinations without narrowing legacy fields."""
        if self.opening is not None and (
            self.kind != "saved" or type(self.opening) is not str or self.opening not in OPENING_ACTIONS
        ):
            raise ValueError("An opening action requires a saved outcome and a known destination")


class _Unavailable(RuntimeError):
    """A local observation cannot be qualified; its cause is never user prose."""


def capture_context(settings: Settings, *, owner: int, serial: int) -> StartupContext:
    """Capture the actual file identity without opening or creating a database."""
    path = settings.db_path
    canonical = usage.canonical(path)
    try:
        observed = canonical.stat(follow_symlinks=False)
    except FileNotFoundError:
        identity = None
    else:
        reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", None)
        if not stat.S_ISREG(observed.st_mode) or (
            reparse is not None and getattr(observed, "st_file_attributes", 0) & reparse
        ):
            raise _Unavailable("path")
        identity = (observed.st_dev, observed.st_ino)
        if any(type(value) is not int or value < 0 for value in identity) or identity[1] == 0:
            raise _Unavailable("identity")
    if type(owner) is not int or type(serial) is not int or owner <= 0 or serial < 0 or settings.db_path != path:
        raise _Unavailable("context")
    return StartupContext(owner, serial, id(settings), str(path), str(settings.journal_dir), identity)


def _current(settings: Settings, context: StartupContext) -> bool:
    try:
        return capture_context(settings, owner=context.owner, serial=context.serial) == context
    except Exception:
        return False


def _meta_shape(conn: sqlite3.Connection) -> None:
    objects = conn.execute("SELECT type FROM sqlite_schema WHERE name = 'meta' LIMIT 2").fetchall()
    columns = conn.execute("PRAGMA table_info(meta)").fetchmany(3)
    if len(objects) != 1 or objects[0][0] != "table" or len(columns) != 2:
        raise _Unavailable("schema")
    if [(row[1], row[2].upper(), row[3], row[5]) for row in columns] != [
        ("key", "TEXT", 0, 1),
        ("value", "TEXT", 1, 0),
    ]:
        raise _Unavailable("schema")


def _read_fields(conn: sqlite3.Connection, keys: tuple[str, ...]) -> tuple[MetaField, ...]:
    """Read only closed key sets, bounding transported values before materialization."""
    placeholders = ",".join("?" for _ in keys)
    limit = DEFAULT_LIMITS.value_bytes
    rows = conn.execute(
        "SELECT key, typeof(key), typeof(value), length(CAST(value AS BLOB)),"
        " CASE WHEN typeof(value) = 'text' AND length(CAST(value AS BLOB)) <= ? THEN value END"
        f" FROM meta WHERE key IN ({placeholders}) LIMIT ?",
        (limit, *keys, len(keys) + 1),
    ).fetchmany(len(keys) + 1)
    if len(rows) > len(keys):
        raise _Unavailable("values")
    received: dict[str, MetaField] = {}
    for key, key_type, value_type, size, raw in rows:
        if (
            type(key) is not str
            or key not in keys
            or key in received
            or key_type != "text"
            or value_type != "text"
            or type(size) is not int
            or not 0 <= size <= limit
            or type(raw) is not str
        ):
            raise _Unavailable("values")
        received[key] = MetaField(key, True, value_type, raw)
    return tuple(received.get(key, MetaField(key, False, None, None)) for key in keys)


def read_choice_snapshot(
    settings: Settings, context: StartupContext, *, stopped: Callable[[], bool]
) -> StartupSnapshot:
    """Receive the local choices without a power reader or writable connection."""
    unknown = StartupSnapshot("unknown", context, (), "probe_unknown")
    conn = None
    savepoint = False
    fields: tuple[MetaField, ...] = ()
    try:
        if stopped() or not _current(settings, context):
            return unknown
        if context.db_identity is None:
            if stopped() or not _current(settings, context):
                return unknown
            return StartupSnapshot(
                "database_absent", context, tuple(MetaField(k, False, None, None) for k in CHOICE_KEYS)
            )
        conn = db.connect_readonly(Path(context.db_path))
        if conn.in_transaction:
            raise _Unavailable("transaction")
        version = conn.execute("PRAGMA data_version").fetchone()[0]
        conn.execute("SAVEPOINT startup_choices_read")
        savepoint = True
        _meta_shape(conn)
        fields = _read_fields(conn, CHOICE_KEYS)
        conn.execute("RELEASE startup_choices_read")
        savepoint = False
        if conn.execute("PRAGMA data_version").fetchone()[0] != version:
            raise _Unavailable("changed")
    except Exception:
        fields = ()
    finally:
        if conn is not None:
            cleanup_ok = True
            try:
                if savepoint:
                    conn.execute("ROLLBACK TO startup_choices_read")
                    conn.execute("RELEASE startup_choices_read")
            except Exception:
                cleanup_ok = False
            try:
                conn.close()
            except Exception:
                cleanup_ok = False
            if not cleanup_ok:
                fields = ()
    if len(fields) != len(CHOICE_KEYS) or stopped() or not _current(settings, context):
        return unknown
    return StartupSnapshot("received", context, fields)


def _power_candidate(
    settings: Settings,
    context: StartupContext,
    fields: dict[str, MetaField],
    *,
    stopped: Callable[[], bool],
    rules: GameRules | None = None,
) -> str | None:
    """Keep the existing meta/configuration/journal priority in one owned helper."""
    candidate = None
    try:
        power = fields["ui:power"]
        if power.present and power.raw != "":
            candidate = power.raw
        elif type(settings.power) is not str:
            raise _Unavailable("power")
        elif settings.power != "":
            candidate = settings.power
        elif not stopped() and _current(settings, context):
            candidate = profile.resolve_power(settings, None, journal_dir=Path(context.journal_path))
        if stopped() or not _current(settings, context):
            raise _Unavailable("changed")
        if type(candidate) is not str:
            return None
        owned_rules = rules if rules is not None else load_rules(settings.rules_file)
        if candidate not in owned_rules.headquarters:
            candidate = None
    except Exception:
        candidate = None
    return candidate


def _directory_state(settings: Settings, journal_path: Path) -> str:
    """Qualify only the shared validator's closed states, never its private error."""
    directory_state = "unknown"
    try:
        refusal = profile.journal_dir_refusal(journal_path, settings.data_dir)
        if refusal is None:
            directory_state = "accepted"
        elif type(refusal) is str and refusal in (profile.NOT_A_FOLDER, profile.HOLDS_DATA):
            directory_state = refusal
    except Exception:  # noqa: BLE001 - optional local facts never expose private failures
        pass
    return directory_state


def _commander_name(context: StartupContext) -> str | None:
    """Receive the existing reader's normalized text without coercing unknown types."""
    try:
        name = identity.commander_name(Path(context.journal_path))
        if type(name) is str and name.strip():
            return name
    except Exception:  # noqa: BLE001 - unavailable identity remains unknown
        pass
    return None


def _unknown_facts(context: StartupContext) -> StartupFacts:
    return StartupFacts(StartupSnapshot("unknown", context, (), "probe_unknown"), None, context)


def _canonical_choice(value: object, keys: tuple[str, ...]) -> bool:
    return type(value) is frozenset and bool(value) and all(type(key) is str and key in keys for key in value)


def activity_facts(settings: Settings, fields: tuple[MetaField, ...]) -> StartupActivityFacts:
    """Project captured preferences without acquiring data or repairing unknown values."""
    if (
        type(fields) is not tuple
        or any(type(field) is not MetaField or type(field.key) is not str for field in fields)
        or len({field.key for field in fields}) != len(fields)
    ):
        return StartupActivityFacts()
    by_key = {field.key: field for field in fields}

    def raw(key: str) -> tuple[bool, str | None]:
        field = by_key.get(key)
        if field is None or type(field.present) is not bool:
            return False, None
        if not field.present:
            return field.sql_type is None and field.raw is None, None
        return field.sql_type == "text" and type(field.raw) is str, field.raw

    activities = methods = None
    valid, stored = raw(repo.ACTIVITIES_META_KEY)
    if valid:
        parsed = repo.parse_activities(stored, candidates.DEFAULT_ACTIVITIES)
        if all(type(key) is str and key in candidates.SCOREABLE_ACTIVITIES for key in parsed):
            activities = parsed
    valid, stored = raw(repo.MINING_METHODS_META_KEY)
    if valid:
        configured = settings.mining_methods
        default = configured if _canonical_choice(configured, METHODS) else frozenset()
        try:
            parsed = parse_methods(stored, default=default)
        except ValueError:
            pass
        else:
            if _canonical_choice(parsed, METHODS):
                methods = parsed
    return StartupActivityFacts(activities, methods)


def _squadron_observation(
    context: StartupContext, commander: str | None, *, stopped: Callable[[], bool]
) -> identity.SquadronObservation:
    """Acquire optional squadron evidence in the same owned startup worker."""
    if commander is not None:
        try:
            received = identity.squadron_observation(
                Path(context.journal_path), commander_name=commander, stopped=stopped
            )
            if type(received) is identity.SquadronObservation:
                return received
        except Exception:  # noqa: BLE001 - local optional evidence never exposes private failures
            pass
    return identity.SquadronObservation("unknown")


def _observe_choice_facts(
    settings: Settings,
    context: StartupContext,
    snapshot: StartupSnapshot,
    *,
    stopped: Callable[[], bool],
    selected: bool,
    rules: GameRules | None = None,
) -> StartupFacts:
    """Share the bounded observations while each caller retains its own admission."""
    if snapshot.state == "unknown":
        return StartupFacts(snapshot, None, context)
    fields = {field.key: field for field in snapshot.fields}
    activity_choices = activity_facts(settings, snapshot.fields)
    candidate = None
    if not selected:
        candidate = _power_candidate(
            settings, context, fields, stopped=stopped, **({"rules": rules} if rules is not None else {})
        )
        if stopped() or not _current(settings, context):
            return _unknown_facts(context)
    directory_state = _directory_state(settings, Path(context.journal_path))
    if stopped() or not _current(settings, context):
        return _unknown_facts(context)
    commander = None
    if directory_state == "accepted":
        if selected:
            candidate = _power_candidate(
                settings, context, fields, stopped=stopped, **({"rules": rules} if rules is not None else {})
            )
            if stopped() or not _current(settings, context):
                return _unknown_facts(context)
        commander = _commander_name(context)
    if stopped() or not _current(settings, context):
        return _unknown_facts(context)
    squadron = _squadron_observation(context, commander, stopped=stopped)
    if stopped() or not _current(settings, context):
        return _unknown_facts(context)
    return StartupFacts(
        snapshot, candidate, context, StartupGameFacts(directory_state, commander), squadron, activity_choices
    )


def read_startup_facts(settings: Settings, context: StartupContext, *, stopped: Callable[[], bool]) -> StartupFacts:
    """Acquire optional initial power and local game facts in their received order."""
    snapshot = read_choice_snapshot(settings, context, stopped=stopped)
    if snapshot.state == "unknown":
        return StartupFacts(snapshot, None, context)
    fields = {field.key: field for field in snapshot.fields}
    welcomed = fields["ui:welcomed"]
    if welcomed.present and welcomed.raw != "":
        return StartupFacts(snapshot, None, context)
    return _observe_choice_facts(settings, context, snapshot, stopped=stopped, selected=False)


def read_selected_journal_facts(
    settings: Settings, context: StartupContext, *, stopped: Callable[[], bool]
) -> StartupFacts:
    """Validate a detached selected folder before any optional journal acquisition."""
    snapshot = read_choice_snapshot(settings, context, stopped=stopped)
    if snapshot.state == "unknown":
        return StartupFacts(snapshot, None, context)
    fields = {field.key: field for field in snapshot.fields}
    welcomed = fields["ui:welcomed"]
    if welcomed.present and welcomed.raw != "":
        return StartupFacts(snapshot, None, context)
    return _observe_choice_facts(settings, context, snapshot, stopped=stopped, selected=True)


def _validate_journal_choice(
    settings: Settings,
    effective_settings: Settings,
    context: StartupContext,
    *,
    stopped: Callable[[], bool],
) -> None:
    """Reject a pre-save choice without losing a concurrent stop or source change."""
    if stopped() or not _current(settings, context):
        raise _Unavailable("changed")
    state = _directory_state(effective_settings, effective_settings.journal_dir)
    if stopped() or not _current(settings, context):
        raise _Unavailable("changed")
    if state != "accepted":
        raise _Unavailable(f"journal_{state}")


def _strict_squadron(fields: tuple[MetaField, ...]) -> dict[str, str]:
    by_key = {field.key: field for field in fields}
    current = {key: by_key[meta].raw if by_key[meta].present else "" for key, meta in repo.SQUADRON_META_KEYS.items()}
    history = by_key[repo.SQUADRON_HISTORY_META_KEY]
    current["history"] = history.raw if history.present else ""
    absent = by_key[repo.SQUADRON_ABSENT_META_KEY]
    if absent.present and absent.raw:
        parse_timestamp(absent.raw)
        current["declared_absent_at"] = absent.raw
    for key in ("changed_at", "joined_at"):
        if current[key] != "":
            parse_timestamp(current[key])
    if current["history"] != "":
        rows = json.loads(current["history"])
        if type(rows) is not list:
            raise _Unavailable("history")
        dates = set()
        for row in rows:
            if (
                type(row) is not dict
                or set(row) != {"since", "principal", "faction_advantage", "faction"}
                or any(type(value) is not str for value in row.values())
                or row["since"] in dates
            ):
                raise _Unavailable("history")
            parse_timestamp(row["since"])
            dates.add(row["since"])
    return current


def _choice_squadron_plan(current: dict[str, str], choices: InitialChoices, now: datetime) -> SquadronChange:
    """An inactive faction editor cannot supply a faction or create a benefit period."""
    absent = bool(current.get("declared_absent_at")) if choices.no_squadron is None else choices.no_squadron
    return plan_squadron_change(current, {} if absent else {"faction": choices.faction}, now)


def _apply_membership_choice(
    conn: sqlite3.Connection, current: dict[str, str], choices: InitialChoices, now: datetime
) -> bool:
    """Change membership only for a new, explicit choice in the caller's transaction."""
    if choices.no_squadron is None or choices.no_squadron == bool(current.get("declared_absent_at")):
        return False
    if choices.no_squadron:
        repo.declare_no_squadron(conn, now)
    else:
        repo.clear_declared_squadron_absence(conn, now)
    if bool(repo.get_meta(conn, repo.SQUADRON_ABSENT_META_KEY)) != choices.no_squadron:
        raise _Unavailable("changed")
    return True


def _baseline_matches(current: tuple[MetaField, ...], expected: tuple[MetaField, ...]) -> bool:
    if type(expected) is not tuple or any(type(field) is not MetaField for field in expected):
        return False
    by_key = {field.key: field for field in current}
    return (
        type(expected) is tuple
        and len(expected) in (len(CHOICE_KEYS), len(_WRITE_KEYS))
        and len({field.key for field in expected}) == len(expected)
        and all(
            type(field) is MetaField
            and type(field.present) is bool
            and field.key in by_key
            and (
                (field.present and field.sql_type == "text" and type(field.raw) is str)
                or (not field.present and field.sql_type is None and field.raw is None)
            )
            and by_key[field.key] == field
            for field in expected
        )
        and set(CHOICE_KEYS) <= {field.key for field in expected}
    )


def save_initial_choices(
    settings: Settings,
    choices: InitialChoices,
    *,
    now: datetime,
    expected_context: StartupContext,
    expected_fields: tuple[MetaField, ...],
    stopped: Callable[[], bool],
    retry_attempt: InitialAttempt | None = None,
    journal_choice_allowed: bool = True,
    retain_usage: Callable[[], None] | None = None,
) -> InitialSaveResult:
    """Commit only the confirmed local choices; a doubtful commit/cleanup is fatal."""
    conn = None
    commit = "not_attempted"
    rollback = "not_needed"
    cleaned = True
    reason = ""
    attempt = None
    warning = None
    began = False
    preparing = False
    context = expected_context
    effective_settings = None
    try:
        if (
            type(choices) is not InitialChoices
            or type(choices.power) is not str
            or type(choices.faction) is not str
            or (choices.no_squadron is not None and type(choices.no_squadron) is not bool)
            or type(journal_choice_allowed) is not bool
            or (choices.journal_dir is not None and (type(choices.journal_dir) is not str or not choices.journal_dir))
            or (
                choices.language is not None
                and (type(choices.language) is not str or choices.language not in i18n.LANGUAGES)
            )
        ):
            raise _Unavailable("choices")
        if type(now) is not datetime or now.tzinfo is None:
            raise _Unavailable("date")
        if choices.activities is None:
            if choices.methods is not None:
                raise _Unavailable("choices")
        elif not _canonical_choice(choices.activities, candidates.SCOREABLE_ACTIVITIES):
            raise _Unavailable("choices")
        elif "sell_mined_resources" in choices.activities:
            if not _canonical_choice(choices.methods, METHODS):
                raise _Unavailable("choices")
        elif choices.methods is not None:
            raise _Unavailable("choices")
        now = now.astimezone(UTC)
        if choices.journal_dir is not None and not journal_choice_allowed:
            raise _Unavailable("journal_policy")
        selected = None if choices.journal_dir is None else str(Path(choices.journal_dir).expanduser())
        choices = InitialChoices(
            profile.normalize_power(choices.power),
            choices.faction.strip(),
            choices.language,
            selected,
            choices.activities,
            choices.methods,
            choices.no_squadron,
        )
        effective_settings = settings if selected is None else replace(settings, journal_dir=Path(selected))
        if retry_attempt is not None:
            if (
                retry_attempt.context != expected_context
                or retry_attempt.choices != choices
                or retry_attempt.now != now
                or retry_attempt.baseline != expected_fields
                or retry_attempt.journal_choice_allowed != journal_choice_allowed
            ):
                raise _Unavailable("changed")
        if stopped() or not _current(settings, context):
            raise _Unavailable("changed")
        rules = load_rules(settings.rules_file)
        if choices.power not in rules.headquarters:
            raise _Unavailable("choices")
        if choices.journal_dir is not None:
            _validate_journal_choice(settings, effective_settings, context, stopped=stopped)
        path = Path(context.db_path)
        # Reuse the maintenance owner; its successful return includes closing its connection.
        preparing = True
        prepared_identity = prepare_database(settings, expected_identity=context.db_identity)
        preparing = False
        if stopped() or settings.db_path != path:
            raise _Unavailable("changed")
        conn = db.connect(path, _expected=(prepared_identity, schema.SCHEMA_VERSION))
        if conn.in_transaction:
            raise _Unavailable("transaction")
        opened = capture_context(settings, owner=context.owner, serial=context.serial)
        expected_opened = replace(context, db_identity=prepared_identity)
        if opened != expected_opened:
            raise _Unavailable("changed")
        context = opened
        if retain_usage is not None:
            retain_usage()
        if stopped():
            raise _Unavailable("stopped")
        if choices.journal_dir is not None:
            _validate_journal_choice(settings, effective_settings, context, stopped=stopped)
        conn.execute("BEGIN IMMEDIATE")
        began = True
        _meta_shape(conn)
        fields = _read_fields(conn, _WRITE_KEYS)
        if not _baseline_matches(fields, expected_fields):
            raise _Unavailable("changed")
        current = _strict_squadron(fields)
        plan = _choice_squadron_plan(current, choices, now)
        attempt = InitialAttempt(context, fields, choices, now, plan, journal_choice_allowed)
        if retry_attempt is not None and plan != retry_attempt.squadron_plan:
            raise _Unavailable("changed")
        if (plan.changed or plan.redate) and plan.since:
            warning = repo.squadron_change_warning(conn, current, plan, rules)
        repo.set_meta(conn, profile.POWER_META_KEY, choices.power)
        _apply_membership_choice(conn, current, choices, now)
        if plan.payload:
            repo.apply_squadron_change(conn, plan)
        if choices.language is not None:
            repo.set_meta(conn, LANGUAGE_META_KEY, choices.language)
        if choices.journal_dir is not None:
            repo.set_meta(conn, profile.JOURNAL_DIR_META_KEY, choices.journal_dir)
        if choices.activities is not None:
            repo.set_chosen_activities(conn, choices.activities)
        if choices.methods is not None:
            repo.set_mining_methods(conn, choices.methods)
        repo.set_meta(conn, "ui:welcomed", __version__)
        if stopped() or not _current(settings, context):
            raise _Unavailable("changed")
        commit = "unknown"
        conn.execute("COMMIT")
        commit = "confirmed"
        began = False
    except Exception as exc:
        reason = str(exc) if type(exc) is _Unavailable else "save_failed"
        if isinstance(exc, db.MigrationBusy):
            reason = "database_busy"
        elif isinstance(exc, usage.DatabaseChanged):
            reason = "changed"
        elif preparing:
            # The owner's exception may itself be a failed close, so a safe retry is unproven.
            cleaned = False
        if conn is not None and began:
            try:
                conn.execute("ROLLBACK")
                rollback = "confirmed"
                began = False
            except Exception:
                rollback = "unconfirmed"
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                cleaned = False
    if commit == "confirmed" and cleaned and _current(settings, context):
        return InitialSaveResult(
            "saved", commit, rollback, True, attempt, warning, effective_settings=effective_settings
        )
    if commit != "not_attempted" or not cleaned or rollback == "unconfirmed":
        return InitialSaveResult("fatal", commit, rollback, cleaned, attempt, warning, reason or "cleanup")
    return InitialSaveResult("safe_failure", commit, rollback, True, attempt, warning, reason)
