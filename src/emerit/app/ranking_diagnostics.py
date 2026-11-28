# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded, local diagnostics for ranking and destination display transitions."""

import logging

# The existing rotating application log receives these events even when the
# general log level is above INFO. No private payload or exception is logged.
log = logging.getLogger("emerit.diagnostics.destinations")
log.setLevel(logging.INFO)

STARTUP_VALIDATION = "startup validation"

_TRIGGERS = {
    "enrichissement": "enrichment",
    STARTUP_VALIDATION: "startup_validation",
    "intervalle": "interval",
    "tick": "tick",
    "manuel": "manual",
    "interface": "interface",
    "journaux": "journals",
    "classement non admis": "ranking_reprobe",
    "marchés": "markets",
    "powerplay": "powerplay",
    "vaisseaux": "ships",
    "vaisseaux modifiés": "ships_changed",
    "profil": "profile",
    "activités": "activities",
    "méthodes de minage": "mining_methods",
    "escadron": "squadron",
    "soute de minage": "mining_capacity",
    "puissance": "power",
    "pénalités": "penalties",
    "ciblage": "focus",
    "note RES": "site_note",
    "départ": "departure",
    "termes du jeu": "game_terms",
    "listes": "community_lists",
    "factions": "factions",
    "market selection": "market_selection",
    "market selection local repair": "market_selection_repair",
    "market selection changed during calculation": "market_selection_changed",
}


def info(message: str, *args: object) -> None:
    """A broken log handler must never change a calculation or display decision."""
    try:
        log.info(message, *args)
    except Exception:  # noqa: BLE001 - diagnostics cannot become a product failure
        pass


def capture_writes(trace: str, origin: object, writer: object, baseline: object) -> None:
    """Compare owned and other-connection changes without recording their data."""
    try:
        current = origin.check_writer(writer)
        if current.origin is not baseline.origin:
            info("capture_writes trace=%s phase=pre_store status=origin_changed", trace)
            return
        info(
            "capture_writes trace=%s phase=pre_store other_commit_seen=%s owner_mutations_seen=%s display_changes=%d",
            trace,
            current.data_version != baseline.data_version,
            current.total_changes != baseline.total_changes,
            current.display.display_changes - baseline.display.display_changes
            if current.display and baseline.display
            else 0,
        )
    except Exception:  # noqa: BLE001 - observation must never affect ranking publication
        info("capture_writes trace=%s phase=pre_store status=unavailable", trace)


def store_timeline(trace: str, reports, rows: int) -> None:
    """Emit wall-clock anchored offsets after the job has released its writer."""
    stages = (
        "requested",
        "acquired",
        "header",
        "inserted",
        "sealed",
        "pruned",
        "committed",
        "writer_finished",
        "receipt",
        "returned",
    )
    try:
        if not reports:
            return
        timing = reports[-1]
        offsets = dict(timing.offsets)
        info(
            "publication_storage trace=%s started_unix_ns=%d rows=%d outcome=%s cache=%s pruned_runs=%d "
            "requested_ms=%.3f acquired_ms=%.3f header_ms=%.3f inserted_ms=%.3f sealed_ms=%.3f "
            "pruned_ms=%.3f committed_ms=%.3f writer_finished_ms=%.3f receipt_ms=%.3f returned_ms=%.3f",
            trace,
            timing.started_unix_ns,
            rows,
            timing.outcome,
            timing.cache,
            timing.pruned_runs,
            *(offsets.get(stage, -1) for stage in stages),
        )
    except Exception:  # noqa: BLE001 - reporting must preserve both a committed table and a storage error
        pass


def trigger(value: object) -> str:
    """Never emit arbitrary caller-supplied text as a trigger."""
    return _TRIGGERS.get(value, "other") if type(value) is str else "other"


def error(value: BaseException) -> str:
    """Classify known failures without recording their potentially private text."""
    name = type(value).__name__
    if name == "OperationalError" and value.args == ("database is locked",):
        return "database_locked"
    return (
        name
        if name
        in {
            "RankingAdmissionError",
            "RankingOriginError",
            "RoleReadFailure",
            "RoleContextChanged",
            "JobInputsRejected",
            "JobStorageFailure",
            "RankingCapacityExceeded",
            "RankingDataRejected",
            "RankingSpoolError",
            "CandidateSelectionChanged",
            "OperationalError",
            "OSError",
            "ValueError",
        }
        else "other"
    )
