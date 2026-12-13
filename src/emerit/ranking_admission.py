# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Finite D419 ranking capture, immutable payload and use admission.

The origin assumes Emerit's cooperative lease protocol, not hostile SQL or
file replacement. Persisted provenance is not an authentication signature.
The trial digest identifies its marker, not all database or market content.
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import weakref
from collections.abc import Callable, Iterable, Mapping
from contextlib import closing, nullcontext
from copy import deepcopy
from dataclasses import dataclass, fields, is_dataclass, replace
from datetime import datetime
from pathlib import PurePath
from types import MappingProxyType
from typing import Any

from emerit import ranking_filters, trials
from emerit.powerplay import parse_timestamp
from emerit.rules import MINING_ACTIVITY, GameRules
from emerit.storage import db, repo
from emerit.storage.ranking_display import publication_guard
from emerit.storage.ranking_origin import RankingOrigin, RankingOriginError, RankingReader, WriterTimeline

VERSION = 1
SEMANTICS = 1
DERIVE_VERSION = trials.DERIVE_VERSION
MINING_POLICY_PARAMETER = "mining_basket_policy"
MINING_POLICY_VERSION = 11
CARGO_POLICY_PARAMETER = "cargo_loop_policy"
CARGO_POLICY_VERSION = 1
BGS_PRICE_POLICY_PARAMETER = "bgs_price_policy"
BGS_PRICE_POLICY_VERSION = 6
_CONTEXT_ENCODING_MAX_BYTES = 8 * 1024 * 1024
CONTEXT_FIELDS = frozenset(
    {"settings", "rules", "roles", "market_selection", "terms", "prose", "reference_system", "activities", "methods"}
)
_READS: weakref.WeakSet = weakref.WeakSet()
_CAPTURES: weakref.WeakSet = weakref.WeakSet()
_SEALED: weakref.WeakSet = weakref.WeakSet()
_RECEIPTS: weakref.WeakKeyDictionary[RankingReceipt, bytes | None] = weakref.WeakKeyDictionary()
_ADMISSIONS: weakref.WeakSet = weakref.WeakSet()
_PUBLICATIONS: weakref.WeakSet = weakref.WeakSet()


class RankingAdmissionError(RuntimeError):
    """A ranking proof is absent, incompatible, changed or outside its limits."""


class RankingSourceChanged(RankingAdmissionError):
    """The snapshot contains a readable derivation marker for an earlier set of inputs."""


@dataclass(frozen=True)
class RankingLimits:
    max_rows: int
    max_row_bytes: int
    max_payload_bytes: int
    max_parameters_bytes: int

    def __post_init__(self):
        if any(type(v) is not int or not 1 <= v <= (1 << 63) - 1 for v in vars(self).values()):
            raise RankingAdmissionError("Ranking limits must be finite positive integers")
        if self.max_parameters_bytes > repo._CANDIDATE_PARAMETER_LIMIT:
            raise RankingAdmissionError("Ranking parameters exceed the repository safety ceiling")


@dataclass(frozen=True, eq=False)
class RankingReadContext:
    origin: RankingOrigin
    reader: RankingReader
    timeline: WriterTimeline
    head: repo.CandidateHeadToken
    context_digest: str
    source_digest: str | None
    limits: RankingLimits
    head_proof: StoredProof | AdmissionRefusal
    source_stale: bool


@dataclass(frozen=True, eq=False)
class Capture:
    current: RankingReadContext
    snapshot_at: str
    projection_version: int | None = None


@dataclass(frozen=True, eq=False)
class RankingReceipt:
    capture: Capture
    payload_digest: str
    count: int
    filter_text: str | None = None


@dataclass(frozen=True)
class StoredProof:
    version: int
    semantics: int
    derive_version: int
    run_id: int
    head_revision: int
    source_digest: str
    context_digest: str
    payload_digest: str
    count: int
    snapshot_at: str
    freshness: str
    projection_version: int | None = None


@dataclass(frozen=True)
class HistoricalHead:
    """Recorded identifiers for browsing a table, without a ranking admission."""

    run_id: int
    head_revision: int
    count: int
    snapshot_at: str


@dataclass(frozen=True)
class AdmissionRefusal:
    reason: str


@dataclass(eq=False)
class StoreAdmission:
    receipt: RankingReceipt
    creation: repo.CandidateCreation
    before_store: WriterTimeline
    proof: StoredProof | None = None


@dataclass(frozen=True, eq=False)
class CommittedRanking:
    proof: StoredProof
    origin: RankingOrigin
    timeline: WriterTimeline | None
    current: bool


@dataclass(frozen=True)
class RankingUse:
    state: str
    reason: str
    snapshot_at: str | None = None


def _json(value: Any) -> bytes:
    # Count UTF-8 and JSON escapes before constructing the complete JSON text.
    # This bounds the encoding, not memory already owned by callers or the
    # intermediate canonical tree built by input_digest.
    remaining = _CONTEXT_ENCODING_MAX_BYTES
    nodes = 0
    active: set[int] = set()

    def take(size):
        nonlocal remaining
        remaining -= size
        if remaining < 0:
            raise RankingAdmissionError("Ranking context encoding exceeds its byte limit")

    def inspect(item, depth=0):
        nonlocal nodes
        nodes += 1
        if nodes > 1_000_000 or depth > 256:
            raise RankingAdmissionError("Ranking context encoding exceeds its structural limits")
        if item is None:
            take(4)
        elif type(item) is bool:
            take(4 if item else 5)
        elif type(item) is int:
            if item.bit_length() > 4096:
                raise RankingAdmissionError("Ranking context integer exceeds its safety limit")
            take(len(str(item)))
        elif type(item) is float:
            if not math.isfinite(item):
                raise RankingAdmissionError("Ranking context number is not finite")
            take(len(repr(item)))
        elif type(item) is str:
            take(2)
            if len(item) <= remaining and item.isascii() and item.isprintable():
                take(len(item) + item.count('"') + item.count("\\"))
            else:
                for char in item:
                    ordinal = ord(char)
                    if 0xD800 <= ordinal <= 0xDFFF:
                        raise RankingAdmissionError("Ranking context contains invalid Unicode")
                    if char in ('"', "\\", "\b", "\f", "\n", "\r", "\t"):
                        take(2)
                    elif ordinal < 32:
                        take(6)
                    else:
                        take(1 if ordinal < 128 else 2 if ordinal < 2048 else 3 if ordinal < 65536 else 4)
        elif type(item) in (dict, list, tuple):
            identity = id(item)
            if identity in active:
                raise RankingAdmissionError("Ranking context contains a cycle")
            active.add(identity)
            try:
                take(2)
                if type(item) is dict:
                    for index, (key, child) in enumerate(item.items()):
                        if type(key) is not str:
                            raise RankingAdmissionError("Ranking context JSON keys must be strings")
                        take(1 + (index > 0))  # Colon and optional comma.
                        inspect(key, depth + 1)
                        inspect(child, depth + 1)
                else:
                    for index, child in enumerate(item):
                        take(index > 0)
                        inspect(child, depth + 1)
            finally:
                active.remove(identity)
        else:
            raise RankingAdmissionError("Ranking context has an unsupported JSON value")

    inspect(value)
    try:
        encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        return encoded.encode("utf-8")
    except (ValueError, TypeError, UnicodeError, RecursionError) as exc:
        raise RankingAdmissionError("Invalid ranking context") from exc


def input_digest(value: Any) -> str:
    """Hash supported in-memory input values without reading paths or files.

    Entire Settings/GameRules instances are covered, including their nested
    fields. Private names and path values are never returned by this function.
    Unsupported values, cycles, excessive depth or non-finite numbers refuse.
    """
    active: set[int] = set()
    remaining = 200_000

    def node(item, depth=0):
        nonlocal remaining
        remaining -= 1
        if remaining < 0 or depth > 64:
            raise RankingAdmissionError("Ranking input canonicalization exceeds its safety limits")
        if item is None:
            return ["none"]
        if type(item) is bool:
            return ["bool", item]
        if type(item) is int:
            if item.bit_length() > 4096:
                raise RankingAdmissionError("Ranking input integer exceeds its safety limit")
            return ["int", str(item)]
        if type(item) is float:
            if not math.isfinite(item):
                raise RankingAdmissionError("Ranking input number is not finite")
            return ["float", item.hex()]
        if type(item) is str:
            return ["str", item]
        if isinstance(item, PurePath):
            return ["path", str(item)]
        identity = id(item)
        if identity in active:
            raise RankingAdmissionError("Ranking input contains a cycle")
        active.add(identity)
        try:
            if is_dataclass(item) and not isinstance(item, type):
                return [
                    "dataclass",
                    type(item).__module__ + "." + type(item).__qualname__,
                    [[field.name, node(getattr(item, field.name), depth + 1)] for field in fields(item)],
                ]
            if isinstance(item, Mapping):
                pairs = [[node(k, depth + 1), node(v, depth + 1)] for k, v in item.items()]
                pairs.sort(key=lambda pair: _json(pair[0]))
                return ["mapping", pairs]
            if type(item) in (list, tuple, set, frozenset):
                values = [node(v, depth + 1) for v in item]
                if type(item) in (set, frozenset):
                    values.sort(key=_json)
                return [type(item).__name__, values]
            raise RankingAdmissionError("Ranking input has an unsupported value type")
        finally:
            active.remove(identity)

    return hashlib.sha256(b"emerit-ranking-input-v1\x00" + _json(node(value))).hexdigest()


def make_context(
    settings: Any,
    rules: Any,
    *,
    roles: Any,
    market_selection: Any,
    terms: str,
    prose: Any,
    reference_system: str | None,
    activities: Iterable[str],
    methods: Iterable[str],
    evaluation: Mapping[str, Any],
) -> dict[str, Any]:
    """Receive all effective producer context, even for an empty/CLI ranking.

    evaluation carries actual extra generate options (for example commodities),
    excluding the separately recorded evaluation timestamp. Only digests of
    settings, rules, roles, selection, prose and reference leave this helper.
    """
    chosen_activities, chosen_methods = sorted(activities), sorted(methods)
    if (
        type(terms) is not str
        or terms not in ("fr", "en")
        or any(type(v) is not str for v in (*chosen_activities, *chosen_methods))
        or not isinstance(evaluation, Mapping)
    ):
        raise RankingAdmissionError("Invalid effective ranking context")
    model = {
        "settings": settings,
        "evaluation": dict(evaluation),
        MINING_POLICY_PARAMETER: MINING_POLICY_VERSION,
        CARGO_POLICY_PARAMETER: CARGO_POLICY_VERSION,
        BGS_PRICE_POLICY_PARAMETER: BGS_PRICE_POLICY_VERSION,
    }
    mining = rules.activities.get(MINING_ACTIVITY) if isinstance(rules, GameRules) else None
    if (
        mining is not None
        and mining.key == MINING_ACTIVITY
        and (mining.targets or mining.undermining_against)
        and not {"acquisition", "reinforcement", "undermining"}.issubset(mining.targets)
    ):
        # Older evaluations ignored a custom restriction on mining targets.
        # Rankings with the bundled targets have identical payment semantics.
        model["mining_target_policy"] = 1
    return {
        "settings": input_digest(model),
        "rules": input_digest(rules),
        "roles": input_digest(roles),
        "market_selection": input_digest(market_selection),
        "terms": terms,
        "prose": input_digest(prose),
        "reference_system": input_digest(reference_system),
        "activities": chosen_activities,
        "methods": chosen_methods,
    }


def _context_digest(context: Mapping[str, Any]) -> str:
    if not isinstance(context, Mapping) or set(context) != CONTEXT_FIELDS:
        raise RankingAdmissionError("The ranking context fields are incomplete or unsupported")
    return hashlib.sha256(b"emerit-ranking-context-v1\x00" + _json(dict(context))).hexdigest()


def _timestamp(value: str) -> str:
    try:
        if type(value) is not str or len(value) > 64:
            raise ValueError
        original = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if original.tzinfo is None or original.utcoffset() is None:
            raise ValueError
        parsed = parse_timestamp(value)
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError
        return parsed.isoformat().replace("+00:00", "Z")
    except (ValueError, TypeError, OverflowError) as exc:
        raise RankingAdmissionError("Invalid ranking capture timestamp") from exc


def read_context(
    origin: RankingOrigin,
    reader: RankingReader,
    settings: Any,
    rules: Any,
    *,
    context: Mapping[str, Any],
    limits: RankingLimits,
) -> RankingReadContext:
    """Read a head and source in R; an unready present source remains explicit."""
    if type(origin) is not RankingOrigin or type(reader) is not RankingReader or reader.origin is not origin:
        raise RankingAdmissionError("The ranking reader belongs to a different origin")
    reader.check()
    if type(limits) is not RankingLimits:
        raise RankingAdmissionError("Ranking limits are required")
    context_digest = _context_digest(context)
    head = repo.candidate_head_token(reader.connection, max_parameters_bytes=limits.max_parameters_bytes)
    head_run = repo.candidate_head_run(reader.connection, max_parameters_bytes=limits.max_parameters_bytes)
    head_proof = parse_proof(head_run["parameters"] if head_run is not None else None)
    captured_settings, captured_rules = deepcopy(settings), deepcopy(rules)
    row = reader.connection.execute(
        "SELECT CASE WHEN length(CAST(value AS BLOB)) <= ? THEN value END FROM meta WHERE key = ?",
        (limits.max_parameters_bytes, trials.META_KEY),
    ).fetchone()
    marker = row[0] if row is not None else None
    expected = trials.fingerprint(reader.connection, captured_settings, captured_rules)
    source = None
    compatible = trials.DERIVE_VERSION == DERIVE_VERSION
    if compatible and marker == expected:
        source = hashlib.sha256(b"emerit-ranking-trial-marker-v1\x00" + expected.encode("utf-8")).hexdigest()
    current = RankingReadContext(
        origin,
        reader,
        reader.baseline,
        head,
        context_digest,
        source,
        limits,
        head_proof,
        source_stale=compatible and isinstance(marker, str) and marker != expected,
    )
    _READS.add(current)
    return current


def begin_capture(
    origin: RankingOrigin,
    reader: RankingReader,
    settings: Any,
    rules: Any,
    *,
    context: Mapping[str, Any],
    snapshot_at: str,
    limits: RankingLimits,
    projection_version: int | None = None,
) -> Capture:
    if projection_version is not None and (
        type(projection_version) is not int or projection_version != repo.CANDIDATE_PROJECTION_VERSION
    ):
        raise RankingAdmissionError("Unsupported candidate projection version")
    current = read_context(origin, reader, settings, rules, context=context, limits=limits)
    if current.source_digest is None:
        error = RankingSourceChanged if current.source_stale else RankingAdmissionError
        raise error("The ranking source is not derived in this reader snapshot")
    capture = Capture(current, _timestamp(snapshot_at), projection_version)
    _CAPTURES.add(capture)
    return capture


def seal_capture(
    capture: Capture, encoded_rows: Iterable[tuple[Any, ...]], *, checkpoint: Callable[[], None] | None = None
) -> RankingReceipt:
    from emerit.candidates import _RankingSpool

    if capture not in _CAPTURES or capture in _SEALED:
        raise RankingAdmissionError("The ranking capture is not owned or is already sealed")
    capture.current.reader.check()
    digest, count, total = repo.candidate_payload_hasher(), 0, 0
    limits = capture.current.limits
    filters = ranking_filters.FilterValues() if capture.projection_version is not None else None
    native = type(encoded_rows) is _RankingSpool
    hashes = bytearray() if native and _RankingSpool.uses_prefetch(encoded_rows) else None
    source = closing(_RankingSpool._checked_rows(encoded_rows)) if native else nullcontext(encoded_rows)
    with source as rows:
        for item in rows:
            if checkpoint is not None and count % 64 == 0:
                checkpoint()
            if native:
                values, frame, evidence = item
            else:
                values = item
                frame, evidence = repo.checked_candidate_frame(values)
            try:
                if repo.candidate_projection_version(evidence) != capture.projection_version:
                    raise RankingAdmissionError("The ranking row projection differs from its capture")
            except repo.CandidateWriteError as exc:
                raise RankingAdmissionError("The ranking row projection is unsupported") from exc
            count += 1
            total += len(frame)
            if count > limits.max_rows or len(frame) - 8 > limits.max_row_bytes or total > limits.max_payload_bytes:
                raise RankingAdmissionError("The ranking payload exceeds its captured limits")
            if values[0] != count:
                raise RankingAdmissionError("The ranking row order is not contiguous")
            digest.update(frame)
            if hashes is not None:
                hashes.extend(hashlib.sha256(frame).digest())
            if filters is not None and not filters.add_captured(values, evidence):
                filters = None
    capture.current.reader.check()
    receipt = RankingReceipt(capture, digest.hexdigest(), count, filters.encode() if filters is not None else None)
    _SEALED.add(capture)
    _RECEIPTS[receipt] = bytes(hashes) if hashes is not None else None
    return receipt


def captured_frame_hashes(receipt: RankingReceipt) -> bytes | None:
    """Return canonical frame hashes only for an outstanding native receipt."""
    return _RECEIPTS.get(receipt) if type(receipt) is RankingReceipt else None


def admit_store(conn, receipt: RankingReceipt, *, current_context: Mapping[str, Any]) -> StoreAdmission:
    """Admit before mutations, inside repo.candidate_write_transaction."""
    if receipt not in _RECEIPTS:
        raise RankingAdmissionError("The ranking receipt is not owned")
    current = receipt.capture.current
    before = current.origin.check_writer(conn)
    if current.reader.active:
        raise RankingAdmissionError("Close the reader snapshot before candidate storage")
    if _context_digest(current_context) != current.context_digest:
        raise RankingAdmissionError("The ranking context changed before storage")
    if repo.candidate_head_token(conn, max_parameters_bytes=current.limits.max_parameters_bytes) != current.head:
        raise RankingAdmissionError("The physical candidate head changed before storage")
    proof = {
        "version": VERSION,
        "semantics": SEMANTICS,
        "derive_version": DERIVE_VERSION,
        "source_digest": current.source_digest,
        "context_digest": current.context_digest,
        "payload_digest": receipt.payload_digest,
        "count": receipt.count,
        "snapshot_at": receipt.capture.snapshot_at,
        "freshness": "current_at_commit" if before.same_sources(current.timeline) else "dated",
    }
    if receipt.capture.projection_version is not None:
        proof["projection_version"] = receipt.capture.projection_version
    limits = current.limits
    creation = repo._native_candidate_creation(
        conn,
        proof=proof,
        payload_digest=receipt.payload_digest,
        count=receipt.count,
        limits=(limits.max_parameters_bytes, limits.max_row_bytes, limits.max_payload_bytes),
    )
    admission = StoreAdmission(receipt, creation, before)
    del _RECEIPTS[receipt]
    _ADMISSIONS.add(admission)
    return admission


def finish_payload(admission: StoreAdmission) -> StoredProof:
    if admission not in _ADMISSIONS or admission.proof is not None:
        raise RankingAdmissionError("The native candidate admission is unavailable")
    data = repo._seal_candidate_creation(
        admission.creation.scope.connection, admission.creation, filter_text=admission.receipt.filter_text
    )
    parameters = {repo.CANDIDATE_PROOF_PARAMETER: data}
    if "projection_version" in data:
        parameters[repo.CANDIDATE_PROJECTION_PARAMETER] = data["projection_version"]
    proof = parse_proof(parameters)
    if type(proof) is not StoredProof:
        raise RankingAdmissionError("The native candidate proof is incomplete")
    admission.proof = proof
    return proof


def complete_store(admission: StoreAdmission) -> CommittedRanking:
    """Receive a confirmed first commit into RAM; this performs no SQL write."""
    if admission not in _ADMISSIONS or admission.proof is None or not admission.creation.scope.committed:
        raise RankingAdmissionError("The native candidate commit is not confirmed")
    origin = admission.receipt.capture.current.origin
    try:
        timeline = origin.check_writer(origin.writer)
    except RankingOriginError:
        timeline = None
    current = (
        admission.proof.freshness == "current_at_commit"
        and timeline is not None
        and timeline.data_version == admission.before_store.data_version
        and timeline.total_changes == admission.creation.scope.committed_changes
    )
    publication = CommittedRanking(admission.proof, origin, timeline, current)
    _PUBLICATIONS.add(publication)
    _ADMISSIONS.remove(admission)
    return publication


def parse_proof(parameters: Mapping[str, Any] | None) -> StoredProof | AdmissionRefusal:
    return _parse_proof(parameters, historical=False)


def historical_head(parameters: Mapping[str, Any] | None) -> HistoricalHead | AdmissionRefusal:
    """Read the identifiers and date needed by the historical Destinations page."""
    proof = _parse_proof(parameters, historical=True)
    if isinstance(proof, AdmissionRefusal):
        return proof
    return HistoricalHead(proof.run_id, proof.head_revision, proof.count, proof.snapshot_at)


def _parse_proof(parameters: Mapping[str, Any] | None, *, historical: bool) -> StoredProof | AdmissionRefusal:
    if not isinstance(parameters, Mapping):
        return AdmissionRefusal("missing_provenance")
    data = parameters.get(repo.CANDIDATE_PROOF_PARAMETER)
    fields = set(StoredProof.__dataclass_fields__) - {"projection_version"}
    if type(data) is not dict or set(data) not in (fields, fields | {"projection_version"}):
        return AdmissionRefusal("invalid_provenance")
    try:
        projection_version = repo.candidate_projection_version(parameters)
        if projection_version != repo.candidate_projection_version(data, key="projection_version"):
            return AdmissionRefusal("projection_mismatch")
    except repo.CandidateWriteError:
        return AdmissionRefusal("unsupported_projection")
    if any(
        type(data[key]) is not int
        for key in ("version", "semantics", "derive_version", "run_id", "head_revision", "count")
    ):
        return AdmissionRefusal("invalid_provenance")
    versions = (data["version"], data["semantics"], data["derive_version"])
    # These earlier derivations used the same stored row format. Only the historical reader may show them.
    if versions != (VERSION, SEMANTICS, DERIVE_VERSION) and not (
        historical and (*versions, projection_version) in ((1, 1, 41, 1), (1, 1, 42, 1))
    ):
        return AdmissionRefusal("unsupported_semantics")
    if (
        any(not 1 <= data[key] <= (1 << 63) - 1 for key in ("run_id", "head_revision"))
        or not 0 <= data["count"] <= (1 << 63) - 1
    ):
        return AdmissionRefusal("invalid_provenance")
    for key in ("source_digest", "context_digest", "payload_digest"):
        value = data[key]
        if type(value) is not str or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
            return AdmissionRefusal("invalid_provenance")
    if data["freshness"] not in ("current_at_commit", "dated"):
        return AdmissionRefusal("invalid_provenance")
    try:
        if _timestamp(data["snapshot_at"]) != data["snapshot_at"]:
            return AdmissionRefusal("invalid_provenance")
    except RankingAdmissionError:
        return AdmissionRefusal("invalid_provenance")
    return StoredProof(**data)


def qualify_dated_snapshot(current: RankingReadContext, received: RankingReadContext) -> RankingUse:
    """Receive the same compatible projection at R2's SQL instant, never current use.

    Both readers must still belong to the actual origin. Later SQL commits are
    outside this dated claim; the application separately fences its RAM owner.
    """
    if (
        current not in _READS
        or received not in _READS
        or current.origin is not received.origin
        or current.reader is received.reader
    ):
        return RankingUse("unavailable", "origin_closed_or_changed")
    try:
        current.reader.check()
        received.reader.check()
    except RankingOriginError:
        return RankingUse("unavailable", "origin_closed_or_changed")
    proof = current.head_proof
    if type(proof) is not StoredProof or type(received.head_proof) is not StoredProof:
        return RankingUse("unavailable", "missing_provenance")
    if proof.context_digest != current.context_digest or proof.context_digest != received.context_digest:
        return RankingUse("unavailable", "context_changed")
    if (
        current.head != received.head
        or proof.run_id != current.head.run_id
        or proof.head_revision != current.head.revision
    ):
        return RankingUse("unavailable", "head_changed")
    if proof != received.head_proof:
        return RankingUse("unavailable", "head_proof_changed")
    return RankingUse("dated", "compatible_snapshot_received", proof.snapshot_at)


def qualify_use(
    proof: StoredProof | AdmissionRefusal,
    current: RankingReadContext,
    *,
    usage: str,
    publication: CommittedRanking | None = None,
) -> RankingUse:
    """Qualify one acquired projection, serializing final W use at its owner.

    Call from acquisition/admission, never a paint. The caller also fences
    later cache/paint responses using its received origin/publication epoch.
    """
    if usage == "ledger_prediction":
        return RankingUse("unavailable", "publication_order_unproved")
    if usage not in ("destinations", "automatic", "current_comparison", "activity_ranges"):
        return RankingUse("unavailable", "unsupported_usage")
    if type(proof) is not StoredProof or current not in _READS:
        return RankingUse("unavailable", "missing_provenance")
    try:
        current.reader.check()
    except RankingOriginError:
        return RankingUse("unavailable", "origin_closed_or_changed")
    if proof.context_digest != current.context_digest:
        return RankingUse("unavailable", "context_changed")
    if proof.run_id != current.head.run_id or proof.head_revision != current.head.revision:
        return RankingUse("unavailable", "head_changed")
    if type(current.head_proof) is not StoredProof or proof != current.head_proof:
        return RankingUse("unavailable", "head_proof_changed")
    try:
        if (
            repo.candidate_head_token(current.origin.writer, max_parameters_bytes=current.limits.max_parameters_bytes)
            != current.head
        ):
            return RankingUse("unavailable", "head_changed")
        fresh = (
            publication in _PUBLICATIONS
            and publication is not None
            and publication.current
            and publication.origin is current.origin
            and publication.proof == proof
            and current.timeline.same_sources(publication.timeline)
            and proof.source_digest == current.source_digest
            and current.origin.check_writer(current.origin.writer).same_sources(current.timeline)
        )
    except RankingOriginError:
        return RankingUse("unavailable", "origin_closed_or_changed")
    except repo.CandidateWriteError:
        return RankingUse("unavailable", "head_unavailable")
    if fresh:
        return RankingUse("current", "received_current_interval", proof.snapshot_at)
    if usage == "destinations":
        return RankingUse("dated", "freshness_unknown_or_changed", proof.snapshot_at)
    return RankingUse("unavailable", "ranking_is_dated", proof.snapshot_at)


# This exception belongs only to successful candidates job recording. It is
# neither a generic metadata exemption nor a durable ranking/ledger receipt.
_JOB_READ_PRAGMAS = frozenset({"data_version", "database_list", "schema_version", "user_version", "query_only"})
_JOB_READ_FUNCTIONS = frozenset(
    {
        "abs",
        "avg",
        "coalesce",
        "count",
        "group_concat",
        "ifnull",
        "iif",
        "instr",
        "json",
        "json_array",
        "json_array_length",
        "json_extract",
        "json_group_array",
        "json_group_object",
        "json_object",
        "json_quote",
        "json_type",
        "json_valid",
        "length",
        "lower",
        "ltrim",
        "max",
        "min",
        "nullif",
        "printf",
        "replace",
        "round",
        "rtrim",
        "substr",
        "substring",
        "sum",
        "total",
        "trim",
        "typeof",
        "upper",
    }
)
_JOB_INPUT_INSTRUCTION_BUDGET = 2_000_000
_JOB_RECORDS: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
_JOB_CONTEXT_ARGUMENTS = frozenset(
    {"roles", "market_selection", "terms", "prose", "reference_system", "activities", "methods", "evaluation"}
)


@dataclass(frozen=True)
class CandidatesJobInputs:
    """Actual inputs resolved by the audited owner; no precomputed context."""

    settings: Any
    rules: Any
    context_arguments: Mapping[str, Any]


@dataclass(frozen=True)
class CandidatesJobOutcome:
    state: str
    publication: CommittedRanking | None = None
    reason: str = ""


@dataclass
class _CandidatesJobAttempt:
    digest: str
    state: str = "ambiguous"
    job_id: int | None = None
    head: repo.CandidateHeadToken | None = None
    generation: tuple[Any, ...] = ()
    renewed: Any = None


class _JobCheckFailed(RuntimeError):
    pass


class _JobInputWroteWriter(_JobCheckFailed):
    pass


class _JobReadCursor:
    __slots__ = ("__cursor", "__view")

    def __init__(self, cursor, view):
        self.__cursor, self.__view = cursor, view

    def fetchone(self):
        self.__view._check()
        return self.__cursor.fetchone()

    def fetchall(self):
        self.__view._check()
        return self.__cursor.fetchall()

    def fetchmany(self, size=1):
        self.__view._check()
        return self.__cursor.fetchmany(size)

    def close(self):
        self.__cursor.close()

    def __getattr__(self, _name):
        self.__view._deny()
        raise AttributeError("The job reader cursor exposes read results only")

    def __iter__(self):
        return self

    def __next__(self):
        row = self.fetchone()
        if row is None:
            raise StopIteration
        return row


class _JobReadView:
    """Internal capability facade, not a sandbox against Python introspection."""

    __slots__ = ("__connection", "__active", "__violated")

    def __init__(self, connection):
        self.__connection, self.__active = connection, True
        self.__violated = False

    def _check(self):
        if not self.__active or self.__violated:
            raise _JobCheckFailed("input_reader_closed")

    def _deny(self):
        self.__violated = True

    def __getattr__(self, _name):
        self._deny()
        raise AttributeError("The job reader exposes read operations only")

    def _retire(self):
        self.__active = False

    @property
    def in_transaction(self):
        self._check()
        return self.__connection.in_transaction

    @property
    def row_factory(self):
        self._check()
        return self.__connection.row_factory

    def execute(self, sql, parameters=()):
        self._check()
        if type(sql) is not str or len(sql) > 65_536:
            raise _JobCheckFailed("input_statement_limit")
        try:
            return _JobReadCursor(self.__connection.execute(sql, parameters), self)
        except Exception:
            self._deny()
            raise


def _job_read_authorizer(action, arg1, arg2, _database, _trigger):
    if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_RECURSIVE):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and (arg2 or "").lower() in _JOB_READ_FUNCTIONS:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_PRAGMA and (arg1 or "").lower() in _JOB_READ_PRAGMAS and arg2 is None:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _job_generation(version_reader) -> tuple[Any, ...]:
    value = version_reader()
    if type(value) is not tuple or not 1 <= len(value) <= 16:
        raise _JobCheckFailed("owner_generation_missing")
    for item in value:
        if type(item) is int and 0 <= item <= (1 << 63) - 1:
            continue
        if type(item) is str and item and len(item) <= 128 and len(item.encode("utf-8")) <= 128:
            continue
        raise _JobCheckFailed("owner_generation_invalid")
    return value


def _freeze_job_inputs(raw):
    """Copy one graph, including native immutable mapping views, with one memo."""
    pending, seen, proxies = [(raw, 0)], set(), []
    while pending:
        value, depth = pending.pop()
        identity = id(value)
        if identity in seen:
            continue
        seen.add(identity)
        if len(seen) > 200_000 or depth > 64:
            raise _JobCheckFailed("job_input_copy_limit")
        if isinstance(value, MappingProxyType):
            proxies.append((value, {}))
        if is_dataclass(value) and not isinstance(value, type):
            children = [getattr(value, field.name) for field in fields(value)]
        elif isinstance(value, Mapping):
            children = [child for pair in value.items() for child in pair]
        elif type(value) in (list, tuple, set, frozenset):
            children = value
        else:
            children = ()
        pending.extend((child, depth + 1) for child in children)
    memo = {id(original): MappingProxyType(copied) for original, copied in proxies}
    for original, copied in proxies:
        for key, value in original.items():
            copied[deepcopy(key, memo)] = deepcopy(value, memo)
    return deepcopy(raw, memo)


def _job_state(publication, inputs_reader, version_reader, generation, expected_timeline, expected_head=None):
    """Read one private input graph, then check the same W LAST."""
    origin = publication.origin
    if _job_generation(version_reader) != generation:
        raise _JobCheckFailed("context_generation_changed")
    before = origin.check_writer(origin.writer)
    if before != expected_timeline:
        raise _JobCheckFailed("writer_timeline_changed")
    connection = db.connect_readonly(origin._lease.path)
    view = None
    remaining = _JOB_INPUT_INSTRUCTION_BUDGET
    fault = None
    denied = False
    internal_reads = False

    def authorize(*arguments):
        nonlocal denied
        action, arg1, arg2, _database, _trigger = arguments
        # The existing native fingerprint inspects this schema itself. This
        # read is never delegated: the callback facade is already retired.
        result = (
            sqlite3.SQLITE_OK
            if internal_reads and action == sqlite3.SQLITE_PRAGMA and arg1 == "table_info" and arg2 == "system_focus"
            else _job_read_authorizer(*arguments)
        )
        denied |= result != sqlite3.SQLITE_OK
        return result

    def progress():
        nonlocal remaining
        remaining -= 1000
        return int(remaining < 0)

    try:
        origin._check_connection(connection)
        connection.execute("SAVEPOINT candidates_job_inputs")
        connection.execute("SELECT rootpage FROM sqlite_schema LIMIT 1").fetchone()
        connection.set_authorizer(authorize)
        connection.set_progress_handler(progress, 1000)
        view = _JobReadView(connection)
        raw = inputs_reader(view)
        view._check()
        view._retire()
        if denied or remaining < 0:
            raise _JobCheckFailed("input_reader_guard_refused")
        if type(raw) is not CandidatesJobInputs or set(raw.context_arguments) != _JOB_CONTEXT_ARGUMENTS:
            raise _JobCheckFailed("job_inputs_invalid")
        if _job_generation(version_reader) != generation:
            raise _JobCheckFailed("context_generation_changed")
        if denied or remaining < 0:
            raise _JobCheckFailed("input_reader_guard_refused")
        frozen = _freeze_job_inputs(raw)
        if _job_generation(version_reader) != generation:
            raise _JobCheckFailed("context_generation_changed")
        context = make_context(frozen.settings, frozen.rules, **dict(frozen.context_arguments))
        if _context_digest(context) != publication.proof.context_digest:
            raise _JobCheckFailed("context_changed")
        if _job_generation(version_reader) != generation:
            raise _JobCheckFailed("context_generation_changed")
        internal_reads = True
        marker = connection.execute(
            "SELECT CASE WHEN length(CAST(value AS BLOB)) <= ? THEN value END FROM meta WHERE key=?",
            (repo._CANDIDATE_PARAMETER_LIMIT, trials.META_KEY),
        ).fetchone()
        fingerprint = trials.fingerprint(connection, frozen.settings, frozen.rules)
        source = hashlib.sha256(b"emerit-ranking-trial-marker-v1\x00" + fingerprint.encode("utf-8")).hexdigest()
        if (
            trials.DERIVE_VERSION != DERIVE_VERSION
            or marker is None
            or marker[0] != fingerprint
            or source != publication.proof.source_digest
        ):
            raise _JobCheckFailed("source_changed_or_unready")
        head = repo.candidate_head_token(connection, max_parameters_bytes=repo._CANDIDATE_PARAMETER_LIMIT)
        run = repo.candidate_head_run(connection, max_parameters_bytes=repo._CANDIDATE_PARAMETER_LIMIT)
        if (
            run is None
            or parse_proof(run["parameters"]) != publication.proof
            or (expected_head is not None and head != expected_head)
        ):
            raise _JobCheckFailed("head_changed")
        if _job_generation(version_reader) != generation:
            raise _JobCheckFailed("context_generation_changed")
    except BaseException as exc:
        fault = exc
    finally:
        if view is not None:
            view._retire()
        connection.set_authorizer(None)
        connection.set_progress_handler(None, 0)
        connection.close()
    after = origin.check_writer(origin.writer)
    if after.total_changes != expected_timeline.total_changes:
        raise _JobInputWroteWriter("input_reader_changed_writer")
    if after != expected_timeline:
        raise _JobCheckFailed("writer_timeline_changed")
    if fault is not None:
        raise fault
    return head


def _job_record_values(trigger, started_at, finished_at, summary):
    for text, limit in ((trigger, 256), (started_at, 64), (finished_at, 64), (summary, 8192)):
        if text is None and limit == 8192:
            continue
        if type(text) is not str or len(text) > limit or len(text.encode("utf-8")) > limit:
            raise _JobCheckFailed("job_record_value_limit")
    return ("candidates", trigger, _timestamp(started_at), _timestamp(finished_at), "ok", summary)


def _check_job_record(conn, job_id, values):
    row = conn.execute(
        "SELECT job,trigger,started_at,finished_at,status,summary FROM job_runs WHERE run_id=?",
        (job_id,),
    ).fetchone()
    meta = conn.execute(
        "SELECT CASE WHEN length(CAST(value AS BLOB)) <= 64 THEN value END FROM meta"
        " WHERE key='job:candidates:finished_at'"
    ).fetchone()
    if row is None or tuple(row) != values or meta is None or meta[0] != values[3]:
        raise _JobCheckFailed("technical_record_changed")


def record_candidates_job(
    publication: CommittedRanking | None,
    *,
    inputs_reader: Callable,
    version_reader: Callable,
    trigger: str,
    started_at: str,
    finished_at: str,
    summary: str | None,
) -> CandidatesJobOutcome:
    """Record only candidates/ok, preserving RAM continuity when fully proved.

    The Engine owner holds its W lock and supplies a dedicated audited reader
    with no W capture, plus actual non-recycled generations covering all mutable
    settings/rules/choices. The reader receives only a controlled R facade.
    This is not a general Python sandbox or a durable publication-time proof.
    """
    if type(publication) is not CommittedRanking:
        return CandidatesJobOutcome("refused_before_write", reason="missing_publication")
    if publication not in _PUBLICATIONS and publication not in _JOB_RECORDS:
        return CandidatesJobOutcome("refused_before_write", reason="publication_not_current")
    with publication_guard(publication.origin.writer):
        return _record_checked_job(
            publication, inputs_reader, version_reader, trigger, started_at, finished_at, summary
        )


def _record_checked_job(publication, inputs_reader, version_reader, trigger, started_at, finished_at, summary):
    previous = _JOB_RECORDS.get(publication)
    if previous is not None:
        # A new argument set cannot make an existing commit safe to repeat.
        # Inspect its outcome before any validation that could permit fallback.
        if previous.state == "rolled_back":
            return CandidatesJobOutcome("refused_before_write", reason="previous_confirmed_rollback")
        if previous.state != "recorded":
            return CandidatesJobOutcome("ambiguous", reason="previous_ambiguous_attempt")
    try:
        values = _job_record_values(trigger, started_at, finished_at, summary)
        digest = hashlib.sha256(_json(values)).hexdigest()
    except Exception:
        if previous is not None:
            return CandidatesJobOutcome("already_recorded", reason="invalid_record_reprise")
        return CandidatesJobOutcome("refused_before_write", reason="invalid_job_record")
    if previous is not None:
        if previous.digest != digest:
            return CandidatesJobOutcome("already_recorded", reason="different_record_reprise")
        renewed = previous.renewed() if previous.renewed is not None else None
        try:
            if renewed not in _PUBLICATIONS or renewed is None or renewed.timeline is None:
                raise _JobCheckFailed("renewed_receipt_unavailable")
            entry = renewed.origin.check_writer(renewed.origin.writer)
            if not entry.same_sources(renewed.timeline):
                raise _JobCheckFailed("writer_timeline_changed")
            _check_job_record(renewed.origin.writer, previous.job_id, values)
            _job_state(renewed, inputs_reader, version_reader, previous.generation, entry, previous.head)
        except Exception:
            if renewed is not None:
                _PUBLICATIONS.discard(renewed)
            renewed = None
        return CandidatesJobOutcome("already_recorded", renewed, "exact_record_reprise")
    if publication not in _PUBLICATIONS or not publication.current or publication.timeline is None:
        return CandidatesJobOutcome("refused_before_write", reason="publication_not_current")
    origin, conn = publication.origin, publication.origin.writer
    try:
        if conn.in_transaction:
            return CandidatesJobOutcome("refused_before_write", reason="foreign_writer_transaction")
        entry = origin.check_writer(conn)
        if not entry.same_sources(publication.timeline):
            return CandidatesJobOutcome("refused_before_write", reason="publication_timeline_changed")
    except Exception:
        return CandidatesJobOutcome("refused_before_write", reason="writer_unavailable_before_read")
    try:
        generation = _job_generation(version_reader)
        head = _job_state(publication, inputs_reader, version_reader, generation, entry)
    except _JobInputWroteWriter:
        _PUBLICATIONS.discard(publication)
        _JOB_RECORDS[publication] = _CandidatesJobAttempt(digest)
        return CandidatesJobOutcome("ambiguous", reason="input_reader_changed_writer")
    except Exception:
        try:
            unchanged_own_writes = origin.check_writer(conn).total_changes == entry.total_changes
        except Exception:
            unchanged_own_writes = False
        if not unchanged_own_writes:
            _PUBLICATIONS.discard(publication)
            _JOB_RECORDS[publication] = _CandidatesJobAttempt(digest)
            return CandidatesJobOutcome("ambiguous", reason="entry_writer_effect_unproved")
        return CandidatesJobOutcome("refused_before_write", reason="entry_readmission_refused")
    attempt = _CandidatesJobAttempt(digest, head=head, generation=generation)
    _JOB_RECORDS[publication] = attempt
    _PUBLICATIONS.discard(publication)
    began, committing = False, False
    try:
        conn.execute("BEGIN IMMEDIATE")
        began = True
        _job_state(publication, inputs_reader, version_reader, generation, entry, head)
        cursor = conn.execute(
            "INSERT INTO job_runs (job,trigger,started_at,finished_at,status,summary) VALUES (?,?,?,?,?,?)",
            values,
        )
        attempt.job_id = int(cursor.lastrowid)
        conn.execute(
            "INSERT INTO meta (key,value) VALUES ('job:candidates:finished_at',?)"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (values[3],),
        )
        expected = replace(entry, total_changes=entry.total_changes + 2)
        _check_job_record(conn, attempt.job_id, values)
        _job_state(publication, inputs_reader, version_reader, generation, expected, head)
        committing = True
        conn.execute("COMMIT")
        attempt.state = "recorded"
    except BaseException as exc:
        try:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
                attempt.state = "rolled_back"
                if not isinstance(exc, Exception):
                    raise
                return CandidatesJobOutcome("refused_before_write", reason="confirmed_rollback")
        except Exception:
            return CandidatesJobOutcome("ambiguous", reason="rollback_unproved")
        if not isinstance(exc, Exception):
            raise
        if committing or began:
            return CandidatesJobOutcome("ambiguous", reason="commit_outcome_unproved")
        attempt.state = "rolled_back"
        return CandidatesJobOutcome("refused_before_write", reason="begin_refused")
    try:
        _check_job_record(conn, attempt.job_id, values)
        _job_state(publication, inputs_reader, version_reader, generation, expected, head)
        received = origin.check_writer(conn)
        if received != expected:
            raise _JobCheckFailed("writer_timeline_changed")
        renewed = CommittedRanking(publication.proof, origin, received, True)
        _PUBLICATIONS.add(renewed)
        attempt.renewed = weakref.ref(renewed)
        _JOB_RECORDS[renewed] = attempt
        return CandidatesJobOutcome("recorded", renewed, "technical_record_received")
    except Exception:
        return CandidatesJobOutcome("recorded_without_continuity", reason="postcommit_readmission_refused")
