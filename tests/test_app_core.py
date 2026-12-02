# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Noyau applicatif sans Qt : verrou de collecte, suivi temps réel, ordonnanceur, moteur et vues."""

from __future__ import annotations

import dataclasses
import json
import os
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from emerit import terms
from emerit.app import engine as engine_module
from emerit.app import lock, present
from emerit.app.engine import AppEngine
from emerit.app.jobs import Job, Scheduler
from emerit.app.live import LiveTracker
from emerit.config import Settings
from emerit.rules import load_rules
from emerit.storage import db, repo
from tests.conftest import commodity, write_journal
from tests.test_trials import NOW, journey

RULES = load_rules()


def test_shared_floor_defers_without_recording_a_success():
    from emerit.app.jobs import JobDeferred

    now = datetime(2026, 9, 14, 20, tzinfo=UTC)
    previous = now - timedelta(hours=1)
    records = []
    events = []
    scheduler = Scheduler(
        clock=lambda: now, record=lambda *args: records.append(args), on_run=lambda _job, status: events.append(status)
    )

    def blocked():
        raise JobDeferred(timedelta(minutes=5))

    job = scheduler.add(Job("discord", "Discord", blocked, interval=timedelta(minutes=15)), last_finished_at=previous)
    job.last_status = "erreur"
    assert scheduler.run_job(job) == "deferred"
    assert job.last_finished_at == previous and job.last_ok_at == previous and job.last_status == "erreur"
    assert job.due_at == now + timedelta(minutes=5) and not records
    assert events == ["deferred"]


def test_destination_diagnostics_record_tasks_without_private_trigger_or_error(caplog):
    import logging

    from emerit.app import ranking_diagnostics
    from emerit.net import HttpError

    now = datetime(2026, 11, 19, 12, tzinfo=UTC)
    scheduler = Scheduler(clock=lambda: now)
    ranking = scheduler.add(Job("candidates", "private label", lambda: "private summary"))

    def failed_market():
        raise HttpError(502, "private webhook or system")

    markets = scheduler.add(Job("markets", "private label", failed_market))
    with caplog.at_level(logging.INFO, logger=ranking_diagnostics.log.name):
        scheduler.request("candidates", trigger="private system", delay=timedelta(seconds=5), inputs_changed=True)
        assert scheduler.run_job(ranking) == "ok"
        assert scheduler.run_job(markets) == "erreur"
    lines = [record.getMessage() for record in caplog.records if record.name == ranking_diagnostics.log.name]
    assert any("request trigger=other" in line and "wait_seconds=5.0" in line for line in lines)
    assert any("task_start job=candidates pass=1 trigger=other" in line for line in lines)
    assert any("task_end job=candidates pass=1 status=ok" in line for line in lines)
    assert any("task_error job=markets category=http status=502" in line for line in lines)
    assert all("private" not in line for line in lines)
    assert ranking_diagnostics.error(ValueError("private data")) == "ValueError"
    assert ranking_diagnostics.error(RuntimeError("private data")) == "other"


def test_broken_diagnostic_handler_cannot_stop_a_ranking_request(monkeypatch):
    from emerit.app import ranking_diagnostics

    now = datetime(2026, 11, 19, 12, tzinfo=UTC)
    scheduler = Scheduler(clock=lambda: now)
    job = scheduler.add(Job("candidates", "synthetic", lambda: "ok"))

    def broken(*_args, **_kwargs):
        raise OSError("synthetic logging failure")

    monkeypatch.setattr(ranking_diagnostics.log, "info", broken)
    scheduler.request("candidates", trigger="marchés")
    assert job.requested == "marchés"
    assert scheduler.run_job(job) == "ok"
    assert job.runs == 1 and job.last_status == "ok"


def test_destination_diagnostics_reach_rotating_log_even_at_warning_level(tmp_path):
    import logging

    from emerit.app import ranking_diagnostics
    from emerit.logging_setup import configure_logging

    root = logging.getLogger()
    previous_handlers, previous_level = list(root.handlers), root.level
    try:
        configure_logging("WARNING", tmp_path)
        ranking_diagnostics.info("synthetic_event status=%s", "ok")
        for handler in root.handlers:
            handler.flush()
        assert "synthetic_event status=ok" in (tmp_path / "emerit.log").read_text(encoding="utf-8")
    finally:
        for handler in list(root.handlers):
            root.removeHandler(handler)
            handler.close()
        for handler in previous_handlers:
            root.addHandler(handler)
        root.setLevel(previous_level)


# --- verrou --------------------------------------------------------------------------------------------


def test_global_ranking_leaves_the_scheduled_queue_available_until_its_receipt_is_recorded():
    started, release, recording, recorded = (threading.Event() for _ in range(4))
    derived, network = threading.Event(), threading.Event()
    attempts = []

    def rank():
        attempts.append(True)
        started.set()
        assert release.wait(5)
        return "ranked"

    def record(job, *_args):
        if job.name == "candidates":
            recording.set()
            assert recorded.wait(5)

    scheduler = Scheduler(clock=lambda: NOW, record=record)
    scheduler.add(Job("candidates", "Ranking", rank), run_at_start=True)
    scheduler.add(Job("derive", "Derivation", lambda: derived.set()))
    scheduler.add(Job("markets", "Markets", lambda: network.set(), network=True, min_gap=timedelta(hours=1)))
    scheduler.start()
    try:
        assert started.wait(5)
        scheduler.request("derive")
        scheduler.request("markets")
        assert derived.wait(5) and network.wait(5)
        assert len(attempts) == 1
        release.set()
        assert recording.wait(5)
        scheduler.request("candidates", delay=timedelta(hours=1))
        derived.clear()
        scheduler.request("derive")
        assert derived.wait(5) and len(attempts) == 1
        assert scheduler.get("markets").last_finished_at == NOW
    finally:
        release.set()
        recorded.set()
        scheduler.stop()
    assert len(attempts) == 1


def test_ranking_observations_on_either_side_of_publication_respect_the_same_floor(settings):
    spacing = timedelta(minutes=10)
    for before in (False, True):
        scheduler = AppEngine(settings, clock=lambda: NOW, enable_journal=False, enable_eddn=False).scheduler
        job = scheduler.add(Job("candidates", "Ranking", lambda: None, interval=timedelta(hours=1)))
        if before:
            scheduler.request("candidates", trigger="enrichissement")
        scheduler.space_pending_ranking(NOW, spacing)
        scheduler.request("candidates", trigger="enrichissement")
        assert job.due_at == NOW + spacing
        scheduler.request("candidates", trigger="settings", delay=timedelta(seconds=2))
        scheduler.request("candidates", trigger="journaux")
        scheduler.space_pending_ranking(NOW, spacing)
        assert job.due_at == NOW + timedelta(seconds=2) and job.requested == "settings"


def test_the_scheduler_says_a_job_starts_before_it_finishes() -> None:
    """La barre d'état doit pouvoir dire ce qui tourne, pas seulement ce qui vient de finir (demande de
    l'utilisateur le 22 septembre 2026 : une table qui met une minute à se refaire doit se voir)."""
    seen: list[tuple[str, str, str]] = []
    scheduler = Scheduler(
        offline=True,
        on_start=lambda job, trigger: seen.append(("départ", job.name, trigger)),
        on_run=lambda job, status: seen.append(("fin", job.name, status)),
    )
    scheduler.add(Job("table", "table des destinations", lambda: "10 594 systèmes"), run_at_start=True)
    assert scheduler.tick() == 1
    assert seen == [("départ", "table", "intervalle"), ("fin", "table", "ok")]


def test_heartbeat_lock(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(lock, "process_alive", lambda pid: True)  # le processus 4242 est censé tourner
    now = datetime(2026, 9, 15, 12, 0, tzinfo=UTC)
    assert lock.other_collector(tmp_path, now=now) is None
    lock.write_heartbeat(tmp_path, "collect", pid=4242, now=now)
    assert lock.other_collector(tmp_path, pid=4242, now=now) is None  # mon propre battement
    other = lock.other_collector(tmp_path, pid=1, now=now + timedelta(seconds=30))
    assert other is not None and other["pid"] == 4242 and other["role"] == "collect" and other["age_seconds"] == 30.0
    assert lock.other_collector(tmp_path, pid=1, now=now + timedelta(minutes=10)) is None  # périmé
    lock.release(tmp_path, pid=1)  # pas le mien : rien
    assert lock.read_heartbeat(tmp_path) is not None
    lock.release(tmp_path, pid=4242)
    assert lock.read_heartbeat(tmp_path) is None


# --- suivi temps réel ----------------------------------------------------------------------------------


def test_live_tracker_follows_the_visit(settings: Settings) -> None:
    tracker = LiveTracker(settings, RULES)
    events = journey()
    honk_index = next(i for i, e in enumerate(events) if e["event"] == "FSSDiscoveryScan")
    assert tracker.feed_events(events[: honk_index + 1])
    state = tracker.snapshot(datetime(2026, 9, 14, 18, 6, 0, tzinfo=UTC))
    assert state["star_system"] == "Target" and state["visit"]["honk_at"] == "2026-09-14T18:05:10Z"
    assert state["visit"]["carrier_status"] == "en cours" and state["visit"]["dwell_seconds"] == 50
    later = tracker.snapshot(datetime(2026, 9, 14, 18, 11, 0, tzinfo=UTC))
    assert later["visit"]["carrier_status"] == "absent"
    sale_index = next(i for i, e in enumerate(events) if e["event"] == "PowerplayMerits")
    tracker.feed_events(events[honk_index + 1 : sale_index + 1])
    state = tracker.snapshot(datetime(2026, 9, 14, 18, 52, 0, tzinfo=UTC))
    assert state["visit"]["res_drops"][0]["body_name"] == "Target 2 A Ring"
    assert state["session"]["tons"] == 9 and state["session"]["materials"]["platinum"]["hits"] == 1
    assert state["session"]["materials"]["platinum"]["share"] == 0.315 and state["session"]["open"] is False
    docking = state["docking_sales"]
    assert docking["sales"][-1]["merits"] == 400 and state["docked"]["station_name"] == "Target Dock"
    assert docking["system_address"] == 1002 and docking["docked_at"] == "2026-09-14T18:50:00Z"
    sold = dict((task.label, (task.state, task.detail)) for task in present.here_tasks(None, state, RULES))
    assert sold["Dernière vente"] == (
        present.DONE,
        f"Dernière vente, 14/09 18:51 UTC : {commodity('platinum')} 8 t à 60 000 cr/t, Target Dock, 400 mérites",
    )
    # la fiche d'un autre système ne cite jamais cette vente (décision 16)
    elsewhere = present.here_tasks({"system_address": 900, "candidate": {"system_address": 900}}, state, RULES)
    assert "Dernière vente" not in [task.label for task in elsewhere]
    tracker.feed_events(events[sale_index + 1 :])
    end = tracker.snapshot(datetime(2026, 9, 14, 19, 20, 0, tzinfo=UTC))
    assert end["star_system"] == "Quiet" and end["visit"]["honk_at"] is None and end["session"] is None
    assert end["goals"][0]["market_name"] == "Target Dock"
    rows = present.here_tasks(None, end, RULES)
    assert rows[0].label == "Honk FSS" and rows[0].state == present.TODO and rows[0].group == "todo"
    # ailleurs, la vente de Target n'a plus de ligne : elle ne dit rien du système où tu es
    assert end["docking_sales"] is None and "Dernière vente" not in [task.label for task in rows]


def _sale_row(**fields: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "sold_at": "2026-07-14T10:15:00Z",
        "system_address": 5000,
        "station_name": "Alder Prospect",
        "commodity": "platinum",
        "tons": 115,
        "sell_price": 240_500,
        "total_sale": 115 * 240_500,
        "mined": 1,
        "merits": None,
        "rule_expects": 1,
        "expected_merits": None,
        "quay_tons": 0,
        "backlog_tons": 0,
        "from_carrier": 0,
        "mined_here": 1,
    }
    return {**base, **fields}


def test_the_last_sale_line_sums_up_the_whole_docking() -> None:
    """Décision 16 : trois formulations, la date de la vente, les nombres groupés, jamais « mérites non appariés » ;
    rien quand la vente n'a pas eu lieu dans le système affiché."""
    paid = _sale_row(merits=19_076)
    leftover = _sale_row(sold_at="2026-07-14T10:15:04Z", tons=4, total_sale=4 * 240_500, quay_tons=4, rule_expects=0)
    docking = {"system_address": 5000, "station_name": "Alder Prospect", "sold_at": leftover["sold_at"]}
    level, text = present.docking_sale({**docking, "sales": [paid, leftover]}, 5000)
    assert level == present.DONE
    assert text == (
        f"Dernière vente, 14/07 10:15 UTC : {commodity('platinum')} 119 t à 240 500 cr/t, Alder Prospect, 19 076 mérites (dont 4 t de"
        " reliquat sorti à quai, sans mérite)"
    )
    # le reliquat seul : aucun mérite attendu, et c'est conforme
    alone = present.docking_sale({**docking, "sales": [leftover]}, 5000)
    assert alone == (
        present.DONE,
        f"Dernière vente, 14/07 10:15 UTC : {commodity('platinum')} 4 t à 240 500 cr/t, Alder Prospect : aucun mérite attendu"
        " (reliquat sorti de la raffinerie à quai)",
    )
    # en attente : les mérites que la règle prévoit, pas encore écrits par le jeu
    waiting = present.docking_sale({**docking, "sales": [_sale_row(expected_merits=18_900.4)]}, 5000)
    assert waiting == (
        present.WAIT,
        f"Dernière vente, 14/07 10:15 UTC : {commodity('platinum')} 115 t à 240 500 cr/t, Alder Prospect : environ 18 900 mérites"
        " attendus, pas encore reçus",
    )
    # vendu ailleurs que dans le système affiché : pas de ligne
    assert present.docking_sale({**docking, "sales": [paid]}, 6000) is None
    assert present.docking_sale(None, 5000) is None
    for result in (text, alone[1], waiting[1]):
        assert "non apparié" not in result


def test_a_hold_sold_in_several_goes_is_one_docking(settings: Settings) -> None:
    """Combine separate partial sales made during one docking and exclude the previous visit."""
    tracker = LiveTracker(settings, RULES)
    here = {"StarSystem": "Willow", "SystemAddress": 7000}
    dock = {"StationName": "Willow Colony", "StationType": "Coriolis", "MarketID": 70, **here}

    def at(stamp: str, event: str, **fields: Any) -> dict[str, Any]:
        return {"timestamp": f"2026-07-14T{stamp}Z", "event": event, **fields}

    def sell(stamp: str, tons: int) -> dict[str, Any]:
        return at(
            stamp, "MarketSell", MarketID=70, Type="tritium", Count=tons, SellPrice=52_000, TotalSale=tons * 52_000,
            AvgPricePaid=0,
        )  # fmt: skip

    tracker.feed_events(
        [
            at("09:00:00", "FSDJump", ControllingPower="Li Yong-Rui", PowerplayState="Exploited", **here),
            at("09:01:00", "Docked", **dock),
            sell("09:01:30", 5),
            at("09:01:32", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=205, TotalMerits=1205),
            at("09:02:00", "Undocked", StationName="Willow Colony", MarketID=70),
            at("09:30:00", "Docked", **dock),
            sell("09:30:10", 1),
            at("09:30:12", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=41, TotalMerits=1246),
            sell("09:31:00", 2),
            at("09:31:02", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=82, TotalMerits=1328),
            sell("09:33:00", 80),
            at("09:33:02", "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=3280, TotalMerits=4608),
        ]
    )
    state = tracker.snapshot(datetime(2026, 7, 14, 9, 34, tzinfo=UTC))
    docking = state["docking_sales"]
    assert docking["docked_at"] == "2026-07-14T09:30:00Z" and [s["tons"] for s in docking["sales"]] == [1, 2, 80]
    level, text = present.docking_sale(docking, 7000)
    assert text.startswith(
        f"Dernière vente, 14/07 09:33 UTC : {commodity('tritium')} 83 t à 52 000 cr/t, Willow Colony, 3 403 mérites"
    )


# --- ordonnanceur --------------------------------------------------------------------------------------


def test_scheduler_intervals_requests_and_errors() -> None:
    moment = {"now": datetime(2026, 9, 15, 12, 0, tzinfo=UTC)}
    runs: list[str] = []
    records: list[tuple[str, str, str | None]] = []

    def clock() -> datetime:
        return moment["now"]

    scheduler = Scheduler(
        clock=clock,
        offline=True,
        record=lambda job, trigger, s, f, status, summary: records.append((job.name, trigger, status)),
    )
    scheduler.add(
        Job("periodic", "périodique", lambda: runs.append("periodic") or "ok", interval=timedelta(hours=1)),
        last_finished_at=clock() - timedelta(minutes=30),
    )
    scheduler.add(
        Job("net", "réseau", lambda: runs.append("net") or "ok", interval=timedelta(minutes=5), network=True),
        run_at_start=True,
    )
    scheduler.add(Job("boom", "explosive", lambda: 1 / 0), run_at_start=True)
    assert (
        scheduler.tick() == 1 and runs == [] and records[0] == ("boom", "intervalle", "erreur")
    )  # réseau ignoré hors ligne
    moment["now"] += timedelta(minutes=31)
    assert scheduler.tick() == 1 and runs == ["periodic"]
    assert scheduler.get("periodic").due_at == clock() + timedelta(hours=1)
    scheduler.request("periodic", trigger="manuel")
    assert scheduler.tick() == 1 and runs == ["periodic", "periodic"] and records[-1][1] == "manuel"
    scheduler.request("periodic", delay=timedelta(seconds=8))
    scheduler.request("periodic", delay=timedelta(seconds=8))
    assert scheduler.tick() == 0
    moment["now"] += timedelta(seconds=9)
    assert scheduler.tick() == 1
    scheduler.offline = False
    assert scheduler.tick() == 1 and runs[-1] == "net"
    described = {job["name"]: job for job in scheduler.describe()}
    assert (
        described["boom"]["failures"] == 1
        and described["net"]["runs"] == 1
        and described["periodic"]["due_in_seconds"] > 0
    )


def test_scheduler_floors_network_jobs_and_reruns_them_after_the_tick() -> None:
    """D168 : un plancher entre deux passages quel que soit le demandeur ; une tâche finie avant « tick + 1 h »
    est refaite une fois ce moment passé (jeudi 07:00 UTC + 1 h)."""
    thursday = datetime(2026, 9, 24, 7, 0, tzinfo=UTC)
    assert engine_module.tick_boundary(thursday + timedelta(hours=2)) == thursday + timedelta(hours=1)
    assert engine_module.tick_boundary(thursday + timedelta(minutes=30)) == thursday - timedelta(days=6, hours=23)
    moment = {"now": thursday + timedelta(hours=1)}
    runs: list[str] = []
    records: list[tuple[str, str, str]] = []
    scheduler = Scheduler(
        clock=lambda: moment["now"],
        record=lambda job, trigger, s, f, status, summary: records.append((job.name, trigger, status)),
    )
    job = scheduler.add(
        Job(
            "net",
            "réseau",
            lambda: runs.append("net") or "ok",
            interval=timedelta(days=30),
            network=True,
            min_gap=timedelta(minutes=30),
            boundary=engine_module.tick_boundary,
        ),
        last_finished_at=moment["now"] - timedelta(minutes=10),
    )
    scheduler.request("net", trigger="événement")
    assert job.due_at == moment["now"] + timedelta(minutes=20) and scheduler.tick() == 0  # pas avant le plancher
    moment["now"] += timedelta(minutes=20)
    assert scheduler.tick() == 1 and runs == ["net"] and records[-1][1] == "événement"
    assert scheduler.describe()[0]["min_gap_seconds"] == 1800
    # le jeudi suivant : rien avant « tick + 1 h », puis un passage « tick » ; un second passage attend le plancher
    moment["now"] = thursday + timedelta(days=7, minutes=30)
    assert scheduler.tick() == 0 and job.requested is None
    moment["now"] = thursday + timedelta(days=7, hours=1)
    assert scheduler.tick() == 1 and records[-1][1] == "tick" and job.requested is None
    scheduler.request("net", trigger="événement")
    assert job.due_at == moment["now"] + timedelta(minutes=30) and scheduler.tick() == 0
    # un passage en erreur a sollicité le service : il compte aussi, au plus jusqu'à sa reprise automatique
    job.last_status = "erreur"
    scheduler.request("net", trigger="événement")
    assert job.due_at == moment["now"] + timedelta(minutes=30) and scheduler.tick() == 0
    # un intervalle réglé sous le plancher vaut le plancher ; une demande arrivée pendant le passage attend le
    # plancher de ce passage, pas du précédent
    again = Scheduler(clock=lambda: moment["now"])
    inner = again.add(
        Job(
            "chatty",
            "bavarde",
            lambda: again.request("chatty", trigger="pendant") or "ok",
            interval=timedelta(minutes=1),
            min_gap=timedelta(minutes=30),
        ),
        run_at_start=True,
    )
    assert inner.interval == timedelta(minutes=30)
    assert again.tick() == 1 and inner.due_at == moment["now"] + timedelta(minutes=30) and again.tick() == 0


def test_a_recent_loadgame_requests_the_session_markets_but_a_replayed_one_does_not(settings: Settings) -> None:
    """D168 : les marchés de la session sont demandés sur un LoadGame vécu (à moins de 5 min de l'horloge),
    jamais sur un LoadGame rejoué depuis d'anciens journaux."""
    from emerit.powerplay import iso_utc
    from emerit.records import EventRow

    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    engine.scheduler.add(Job("derive", "dérivation", lambda: "ok"))  # demandée par tout lot d'événements suivis
    engine.scheduler.add(Job("markets", "marchés", lambda: "ok", network=True, min_gap=timedelta(minutes=30)))

    def load_game(stamp: str) -> EventRow:
        return EventRow(1, 0, stamp, "LoadGame", None, None, None, None, '{"event": "LoadGame"}')

    engine._on_rows([load_game("2026-09-14T17:59:10Z")])
    assert engine.scheduler.get("markets").requested is None
    engine._on_rows([load_game(iso_utc(engine.clock() - timedelta(minutes=2)))])
    assert engine.scheduler.get("markets").requested == "session"


# --- moteur --------------------------------------------------------------------------------------------


def _wait(predicate, timeout: float = 20.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.1)
    return False


def test_initial_import_reads_once_and_an_upgrade_restores_a_missing_loadout(settings, monkeypatch):
    settings = dataclasses.replace(settings, offline_mode=True, jobs_enabled=False)
    events = [
        {"timestamp": "2025-01-01T10:00:00Z", "event": "LoadGame", "FID": "F_SYNTHETIC", "ShipID": 3},
        {"timestamp": "2025-01-01T10:00:01Z", "event": "GameModeChange", "GameMode": "MainGame"},
        {"timestamp": "2025-01-01T10:00:02Z", "event": "Loadout", "ShipID": 3, "CargoCapacity": 192, "Modules": []},
    ]
    path = write_journal(settings.journal_dir, "Journal.synthetic.01.log", events)
    decoded = []
    process = engine_module.JournalTailer._process

    def observe(self, chunk, *args):
        decoded.extend(json.loads(line)["event"] for line in chunk.splitlines())
        return process(self, chunk, *args)

    monkeypatch.setattr(engine_module.JournalTailer, "_process", observe)
    for launch in ("new", "restart", "upgrade"):
        decoded.clear()
        engine = AppEngine(settings, clock=lambda: NOW, enable_eddn=False)
        engine.start()
        try:
            replay = engine.scheduler.get("rescan")
            if launch == "upgrade":
                assert replay.due_at is not None
                assert engine.scheduler.run_job(replay) == "ok"
            else:
                assert replay.due_at is None
            assert _wait(lambda current=engine: current._retention_ok)
            if launch == "new":
                assert decoded == ["LoadGame", "GameModeChange", "Loadout"]
            elif launch == "restart":
                assert not decoded
            with db.connect_readonly(settings.db_path) as conn:
                assert repo.get_meta(conn, engine_module.RETENTION_META_KEY) == engine_module.RETENTION_SIGNATURE
                assert conn.execute("SELECT offset_bytes FROM journal_files").fetchone()[0] == path.stat().st_size
                assert engine_module.fleet.load(conn, RULES, NOW)["selected"]["capacity"] == 192
        finally:
            engine.stop()
        if launch == "restart":
            with db.connect(settings.db_path) as conn, db.write_transaction(conn):
                repo.set_meta(conn, engine_module.RETENTION_META_KEY, "old rules")
                conn.execute("DELETE FROM journal_events WHERE event='Loadout'")


def test_engine_collects_derives_and_serves_views(settings: Settings, monkeypatch) -> None:
    monkeypatch.setattr(engine_module, "DERIVE_DELAY", timedelta(0))
    monkeypatch.setattr(engine_module, "CANDIDATES_DELAY", timedelta(0))
    monkeypatch.setattr(engine_module, "CANDIDATES_SPACING", timedelta(0))
    write_journal(settings.journal_dir, "Journal.2026-09-14T175900.01.log", journey())
    # hors ligne : les tâches réseau (dues 15 s après le départ) ne partent jamais vers les vrais services depuis un test
    engine = AppEngine(dataclasses.replace(settings, offline_mode=True), enable_eddn=False)
    events: list[tuple[str, dict]] = []
    seen = threading.Event()

    def listen(kind: str, payload: dict) -> None:
        events.append((kind, payload))
        if kind == "candidates":
            seen.set()

    engine.subscribe(listen)
    engine.start()
    try:
        assert engine.collecting and engine.enable_journal and not engine.enable_eddn
        assert _wait(lambda: engine.tailer is not None and engine.tailer.events_total > 0)
        assert seen.wait(30.0), [k for k, _ in events]
        assert _wait(
            lambda: (
                (table := engine.candidates())["run"] is not None
                and [row["system_name"] for row in table["rows"]] == ["Target"]
            )
        )
        live = engine.live.snapshot(NOW)
        assert live["star_system"] == "Quiet" and live["events_seen"] > 0
        table = engine.candidates()
        assert table["run"] is not None and [r["system_name"] for r in table["rows"]] == ["Target"]
        row = table["rows"][0]
        assert row["status"] in ("à vérifier", "recommandable") and row["checklist"] is not None
        guide = engine.guide(1002, "Target")
        assert guide is not None and "FICHE D'ESSAI : Target" in guide["text"] and guide["live"] is None
        current = engine.guide()
        assert current is not None and current["system_name"] == "Quiet" and current["live"]["star_system"] == "Quiet"
        assert engine.trials()["summary"]["sessions"] == 1
        assert engine.resolve("target") == (1002, "Target") and engine.resolve("Nowhere") is None
        dashboard = engine.dashboard()
        assert (
            dashboard["collecting"] and dashboard["journal"]["events"] > 0 and dashboard["status"]["journal_events"] > 0
        )
        jobs = {job["name"]: job for job in dashboard["jobs"]}
        assert jobs["derive"]["last_status"] == "ok" and jobs["candidates"]["runs"] >= 1
        # D168 : les tâches réseau ont leur plancher, les états et l'historique repassent après le tick, et le
        # LoadGame des journaux a demandé les marchés de la session
        markets = engine.scheduler.get("markets")
        assert markets.min_gap == timedelta(minutes=30) and engine.scheduler.get("sites").min_gap == timedelta(days=1)
        assert engine.scheduler.get("powerplay").boundary is engine_module.tick_boundary
        assert engine.scheduler.get("history").boundary is engine_module.tick_boundary
        # le LoadGame de ce journal date du 14 septembre : un rattrapage, pas une session (rien demandé)
        assert engine.scheduler.get("derive").runs >= 1 and markets.requested is None
        assert lock.other_collector(settings.data_dir, pid=1) is not None
        engine.request("prune")
        assert _wait(lambda: engine.scheduler.get("prune").runs >= 1)
    finally:
        engine.stop()
    assert lock.read_heartbeat(settings.data_dir) is None
    conn = db.connect_readonly(settings.db_path)
    try:
        names = {r["job"] for r in conn.execute("SELECT job FROM job_runs")}
        assert {"derive", "candidates", "prune"} <= names
        assert conn.execute("SELECT stopped_at FROM collector_runs").fetchone()[0] is not None
        assert conn.execute("SELECT value FROM meta WHERE key = 'job:prune:finished_at'").fetchone() is not None
    finally:
        conn.close()


def test_the_live_position_is_seeded_by_time_not_by_row_number(settings: Settings, conn) -> None:
    """Vérification du 04/10/2026 : une relecture des journaux ajoute d'anciens événements avec de grands numéros ;
    rejoués par numéro, ils plaçaient l'écran Ici dans un système quitté depuis dix jours. Le dernier saut daté gagne."""
    conn.execute(
        "INSERT INTO journal_files (file_id, file_name, first_seen_at) VALUES (1, 'a.log', '2026-10-02T00:00:00Z')"
    )

    def add(event_id: int, stamp: str, system: str, address: int) -> None:
        payload = json.dumps({"timestamp": stamp, "event": "FSDJump", "StarSystem": system, "SystemAddress": address})
        conn.execute(
            "INSERT INTO journal_events (event_id, file_id, line_no, byte_offset, timestamp, event, system_address,"
            " star_system, payload, ingested_at) VALUES (?, 1, ?, 0, ?, 'FSDJump', ?, ?, ?, ?)",
            (event_id, event_id, stamp, address, system, payload, stamp),
        )

    add(10, "2026-10-02T12:10:00Z", "Aster 42", 7000000101)  # le dernier saut, écrit avant la relecture
    add(20, "2026-09-18T08:20:00Z", "Col 999 Sector QQ-Q a0-01", 1234)  # relu ensuite : grand numéro, vieille date
    conn.commit()
    tracker = LiveTracker(settings, RULES, lambda: datetime(2026, 10, 2, 16, 0, tzinfo=UTC))
    assert tracker.seed_from_database(conn) == 2
    assert tracker.snapshot(datetime(2026, 10, 2, 16, 0, tzinfo=UTC))["star_system"] == "Aster 42"


def test_the_cargo_capacity_without_its_meta_comes_from_the_latest_loadout_by_time(conn) -> None:
    """La tâche suggérée du 04/10/2026, jusqu'au bout : sans la méta posée au fil de l'eau, la soute du vaisseau vient du
    dernier `Loadout` daté. Relu après coup par une relecture des journaux (la mise à jour du Rhino en impose une), un
    ancien `Loadout` a un plus grand numéro et une vieille date : il ne la remplace pas."""
    conn.execute(
        "INSERT INTO journal_files (file_id, file_name, first_seen_at) VALUES (1, 'a.log', '2026-10-04T00:00:00Z')"
    )

    def add(event_id: int, stamp: str, capacity: int) -> None:
        payload = json.dumps({"timestamp": stamp, "event": "Loadout", "Ship": "lakonminer", "CargoCapacity": capacity})
        conn.execute(
            "INSERT INTO journal_events (event_id, file_id, line_no, byte_offset, timestamp, event, payload, ingested_at)"
            " VALUES (?, 1, ?, 0, ?, 'Loadout', ?, ?)",
            (event_id, event_id, stamp, payload, stamp),
        )

    add(10, "2026-10-04T19:48:52Z", 214)  # le Type-11 d'aujourd'hui, avec sa grande baie à véhicule
    add(20, "2026-09-12T10:00:00Z", 192)  # relu ensuite : grand numéro, vieille date
    conn.commit()
    assert repo.get_meta(conn, repo.CARGO_CAPACITY_META_KEY) is None
    assert repo.cargo_capacity(conn) == 214


def test_engine_seeds_the_live_state_from_the_database(settings: Settings) -> None:
    settings = dataclasses.replace(settings, offline_mode=True, jobs_enabled=False)
    events = journey()
    write_journal(settings.journal_dir, "Journal.2026-09-14T175900.01.log", events)
    first = AppEngine(settings, clock=lambda: NOW, enable_eddn=False)
    first.start()
    try:
        assert events[-1]["event"] == "Shutdown"
        assert _wait(lambda: first.live.snapshot(NOW)["last_event_at"] == events[-1]["timestamp"])
        live = first.live.snapshot(NOW)
        assert live["star_system"] == "Quiet" and live["in_game"] is False
        assert first.writer is not None and first.writer.barrier(5)
    finally:
        first.stop()
    # Even the launcher's last-journal timestamp is unavailable on these SQLite-only restarts.
    settings = dataclasses.replace(settings, journal_dir=settings.journal_dir.with_name("unavailable-journals"))
    second = AppEngine(settings, clock=lambda: NOW, enable_journal=False, enable_eddn=False)
    second.start()
    try:
        state = second.live.snapshot(NOW)
        assert state["star_system"] == "Quiet" and state["in_game"] is False
        assert state["last_event_at"] == events[-1]["timestamp"]
        guide = second.guide()
        assert guide is not None and guide["system_name"] == "Quiet"
        assert second.mining_methods == frozenset({"laser"})
        second.set_mining_methods({"core", "laser"})
        assert second.dashboard()["mining_methods"] == ["core", "laser"]
        second.set_power("Edmund Mahon")
        assert second.power == "Edmund Mahon" and second.dashboard()["power"] == "Edmund Mahon"
        assert second.flush_writes()
    finally:
        second.stop()
    third = AppEngine(settings, clock=lambda: NOW, enable_journal=False, enable_eddn=False)
    third.start()
    try:
        assert third.mining_methods == frozenset({"laser", "core"})  # mémorisées en base
        assert third.power == "Edmund Mahon" and third.live.settings.power == "Edmund Mahon"
    finally:
        third.stop()


def test_engine_steps_aside_when_another_collector_runs(settings: Settings, monkeypatch) -> None:
    monkeypatch.setattr(lock, "process_alive", lambda pid: True)  # le collecteur 999999 est censé tourner
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    lock.write_heartbeat(settings.data_dir, "collect", pid=999999)
    engine = AppEngine(settings, enable_eddn=False)
    engine.start()
    try:
        assert not engine.collecting and engine.other_collector["pid"] == 999999
        assert any("autre collecteur" in w for w in engine.warnings)
        assert engine.guide() is None and engine.candidates()["rows"] == []
    finally:
        engine.stop()
    assert lock.read_heartbeat(settings.data_dir)["pid"] == 999999  # pas le nôtre, laissé en place


def test_a_window_in_retreat_takes_over_once_the_other_collector_is_gone(settings: Settings, monkeypatch) -> None:
    """Une fenêtre en retrait ne l'est plus pour de bon : tant que l'autre collecteur bat, elle attend ; dès qu'il
    s'arrête (battement retiré, processus mort ou battement périmé), elle lit les journaux, pose son battement et
    retire sa bannière, sans relancer Emerit."""
    alive = {999999}
    monkeypatch.setattr(lock, "process_alive", lambda pid: pid in alive or pid == os.getpid())
    monkeypatch.setattr(engine_module, "TAKEOVER_SECONDS", 0.05)
    write_journal(settings.journal_dir, "Journal.2026-09-14T175900.01.log", journey())
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    lock.write_heartbeat(settings.data_dir, "app", pid=999999)
    # hors ligne : aucune tâche réseau ne part vers les vrais services depuis un test
    engine = AppEngine(dataclasses.replace(settings, offline_mode=True), enable_eddn=False)
    seen: list[dict[str, Any]] = []
    engine.subscribe(lambda kind, data: seen.append(data) if kind == "started" else None)
    engine.start()
    try:
        assert not engine.collecting and engine.other_collector["pid"] == 999999
        assert not engine.take_over_if_free()  # l'autre bat encore
        assert engine.journal_status()["why"] == "other"
        alive.clear()  # l'autre fenêtre a été tuée sans retirer son battement
        # The completion signal follows tailer startup; collecting alone can precede it.
        assert _wait(lambda: any(data.get("took_over") is True for data in seen))
        assert engine.collecting
        assert engine.other_collector is None and engine.tailer is not None
        assert not any("autre collecteur" in w for w in engine.warnings)
        assert engine.journal_status()["reading"] and engine.health()["other_collector"] is None
        assert lock.read_heartbeat(settings.data_dir)["pid"] == os.getpid()
        assert [data.get("took_over") for data in seen] == [None, True]
        assert engine.take_over_if_free()  # déjà repris : rien ne se relance
        assert _wait(lambda: engine.dashboard()["journal"]["events"] > 0)
    finally:
        engine.stop()
    assert lock.read_heartbeat(settings.data_dir) is None  # le nôtre, retiré à la sortie


def test_a_window_in_retreat_stops_cleanly(settings: Settings, monkeypatch) -> None:
    monkeypatch.setattr(lock, "process_alive", lambda pid: True)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    lock.write_heartbeat(settings.data_dir, "collect", pid=999999)
    engine = AppEngine(dataclasses.replace(settings, offline_mode=True), enable_eddn=False)
    engine.start()
    started = time.monotonic()
    engine.stop()
    assert time.monotonic() - started < 5.0  # la veille de reprise s'arrête avec le moteur
    assert not engine.take_over_if_free() and not engine.collecting


def test_a_fresh_heartbeat_of_a_dead_process_does_not_stop_the_collection(settings: Settings, monkeypatch) -> None:
    """Relevé de l'auteur, 30/09/2026 : Emerit relancé juste après avoir été quitté a trouvé le battement de l'ancienne
    fenêtre, vieux de 29 s, et a démarré sans journaux ni EDDN, pour de bon. Un battement récent d'un processus mort ne
    compte plus : la nouvelle fenêtre collecte et pose son propre battement."""
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    lock.write_heartbeat(settings.data_dir, "app", pid=999999)  # 0 s : récent, mais le processus est mort
    monkeypatch.setattr(lock, "process_alive", lambda pid: pid == os.getpid())
    assert lock.other_collector(settings.data_dir) is None
    engine = AppEngine(settings, enable_eddn=False)
    engine.start()
    try:
        assert engine.collecting and engine.other_collector is None
        assert not any("autre collecteur" in w for w in engine.warnings)
        assert lock.read_heartbeat(settings.data_dir)["pid"] == os.getpid()
    finally:
        engine.stop()


def test_second_window_is_detected_only_for_a_living_app(settings: Settings, monkeypatch) -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    assert lock.process_alive(os.getpid()) and not lock.process_alive(-1)
    lock.write_heartbeat(settings.data_dir, "app", pid=999999)
    monkeypatch.setattr(lock, "process_alive", lambda pid: False)
    assert lock.other_app(settings.data_dir) is None  # battement d'un processus mort : la voie est libre
    monkeypatch.setattr(lock, "process_alive", lambda pid: True)
    assert lock.other_app(settings.data_dir)["pid"] == 999999
    lock.write_heartbeat(settings.data_dir, "collect", pid=999999)
    assert lock.other_app(settings.data_dir) is None  # un collecteur en ligne de commande n'est pas une fenêtre
    lock.write_heartbeat(settings.data_dir, "app", pid=os.getpid())
    assert lock.other_app(settings.data_dir) is None  # notre propre battement


# --- présentation -------------------------------------------------------------------------------------


def test_candidate_rows_and_filters() -> None:
    rows = [
        {
            "rank": 1,
            "system_name": "Alpha",
            "distance_ly": 30.0,
            "controlling_power": "Li Yong-Rui",
            "powerplay_state": "Stronghold",
            "res_level": "res_hazardous",
            "ring_classes": ["metallic"],
            "site_summary": "Alpha 2 A Ring",
            "best_station": "Alpha Port",
            "best_station_pad": "M",
            "best_commodity": "platinum",
            "best_sell_price": 57520,
            "best_share": 0.12,
            "best_demand": 2742,
            "best_price_observed_at": "2026-09-15T11:00:00Z",
            "carrier_status": "absent",
            "evidence": {"res_source": "drop"},
            "merits_per_ton": 50.0,
            "status": "recommandable",
            "checklist": [],
            "reasons": [],
            "alternatives": [],
            "community_goal": None,
        },
        {
            "rank": 2,
            "system_name": "Beta",
            "distance_ly": 900.0,
            "controlling_power": None,
            "powerplay_state": None,
            "res_level": None,
            "ring_classes": ["icy", "rocky"],
            "site_summary": None,
            "best_station": None,
            "best_commodity": None,
            "best_sell_price": None,
            "best_share": None,
            "best_demand": None,
            "carrier_status": "inconnu",
            "evidence": {},
            "merits_per_ton": None,
            "status": "à vérifier",
            "checklist": ["état Powerplay"],
            "reasons": [],
            "alternatives": [{"commodity": "lowtemperaturediamond"}],
            "community_goal": {"title": "cg"},
        },
        {
            "rank": 3,
            "system_name": "Gamma",
            "distance_ly": None,
            "status": "exclu",
            "checklist": [],
            "reasons": ["système ami"],
            "alternatives": [],
            "ring_classes": [],
            "evidence": {},
        },
    ]
    alpha = present.candidate_row(rows[0], datetime(2026, 9, 15, 12, 0, tzinfo=UTC))
    col = present.COLUMN_INDEX
    assert alpha[col["system"]] == "Alpha" and alpha[col["site"]] == "métal" and alpha[col["share"]] == "-"
    # la cellule montre le mot du statut, la base garde la clé
    assert (
        alpha[col["verif"]] == "C R T V" and alpha[col["status"]] == "vérifié" and rows[0]["status"] == "recommandable"
    )
    assert alpha[col["observed"]] == "1 h" and present.candidate_row(rows[1])[col["observed"]] == "-"
    assert alpha[col["hotspots"]] == "-"
    spotted = {
        **rows[0],
        "evidence": {
            "res_source": "drop",
            "hotspots_by_ring": {"alpha 2 a": {}},
            "hotspot_list": [
                {"commodity": "platinum", "ring": "Alpha 2 A Ring", "count": 2, "price": 57520},
                {"commodity": "painite", "ring": "Alpha 2 A Ring", "count": 1, "price": None},
            ],
        },
    }
    # la colonne étroite montre la forme courte du terme de chaque marchandise
    platinum, painite = (terms.term("commodity", key, short=True) for key in ("platinum", "painite"))
    assert present.candidate_row(spotted)[col["hotspots"]] == f"{platinum} ×2, {painite}"
    assert [
        r["system_name"]
        for r in present.filter_candidates([spotted, rows[1]], spec=present.CandidateFilter(hotspot="pain"))
    ] == ["Alpha"]
    assert present.sort_value("hotspots", spotted) == 57520.0 and present.sort_value("hotspots", rows[1]) is None
    assert alpha[present.COPY_COLUMN] == "" and alpha[col["score"]] == "-" and alpha[col["carrier"]] == "absent"
    assert len(alpha) == len(present.CANDIDATE_COLUMNS) == len(present.COLUMN_KEYS)
    beta = present.candidate_row(rows[1])
    assert beta[col["site"]] == "glace,roch ?" and beta[col["price"]] == "-" and beta[col["notes"]] == "état Powerplay"
    assert [r["system_name"] for r in present.filter_candidates(rows)] == ["Alpha", "Beta"]
    assert [r["system_name"] for r in present.filter_candidates(rows, hide_excluded=False)] == [
        "Alpha",
        "Beta",
        "Gamma",
    ]
    assert [r["system_name"] for r in present.filter_candidates(rows, commodity="LTD")] == ["Beta"]
    assert [r["system_name"] for r in present.filter_candidates(rows, max_distance=100)] == ["Alpha"]
    assert [r["system_name"] for r in present.filter_candidates(rows, status="exclu")] == ["Gamma"]
    # Sans reçu de panier, la cotation reste indicative malgré un prix connu.
    header = present.here_header({"candidate": rows[0]}, None, "Arissa Lavigny-Duval")
    assert header["name"] == "Alpha" and header["chip"] == "✓ vérifié" and header["status"] == "recommandable"
    assert "mining_basket_receipt" not in rows[0]["evidence"] and "merit_score" not in rows[0]
    retained = present.retained_sale(rows[0])
    price = present.fmt_merits(57520)
    assert (
        retained is not None
        and retained["text"] == f"Vente indicative : {commodity('platinum')} {price} cr/t à Alpha Port"
    )
    job = present.job_row(
        {
            "label": "marchés",
            "running": False,
            "enabled": True,
            "requested": None,
            "last_status": "ok",
            "last_finished_at": "2026-09-15T11:30:00Z",
            "due_in_seconds": 1800,
            "last_summary": "14 ordres",
        },
        datetime(2026, 9, 15, 12, 0, tzinfo=UTC),
    )
    assert job == ["marchés", "ok", "il y a 30 min", "dans 30 min", "14 ordres"]


def test_tooltips_explain_abbreviations() -> None:
    row = {
        "rank": 1,
        "system_name": "Alpha",
        "distance_ly": 30.0,
        "res_level": "res_hazardous",
        "res_source": "journal",
        "res_seen_at": "2026-09-14T18:00:00Z",
        "ring_classes": ["icy"],
        "site_summary": None,
        "best_station": "Alpha Port",
        "best_commodity": "lowtemperaturediamond",
        "best_sell_price": 317535,
        "best_price_observed_at": "2026-09-15T10:00:00Z",
        "best_demand": 1200,
        "best_share": 0.08,
        "prospected": 12,
        "carrier_status": "absent",
        "evidence": {"res_source": "journal", "verified": ["Porte-vaisseaux de forteresse absent"]},
        "merits_per_ton": None,
        "status": "à vérifier",
        "checklist": ["teneur en LTD à vérifier"],
        "reasons": [],
        "community_goal": {"title": "CG", "expiry": "2026-09-17T11:00:00Z"},
    }
    tips = present.candidate_tooltips(row, RULES, datetime(2026, 9, 15, 12, 0, tzinfo=UTC))
    assert len(tips) == len(present.CANDIDATE_COLUMNS) == len(present.CANDIDATE_COLUMN_HELP)
    col = present.COLUMN_INDEX
    commodity, price, share = tips[col["commodity"]], tips[col["price"]], tips[col["share"]]
    # le nom du client, l'autre client, puis méthodes et anneaux (la colonne montre la forme courte « LTD »)
    other = terms.term("commodity", "lowtemperaturediamond", "en")
    assert (
        commodity.startswith(terms.term("commodity", "lowtemperaturediamond"))
        and f"client anglais : {other}" in commodity
    )
    assert terms.term("ring_class", "icy") in commodity and "hotspots possibles" in commodity
    methods = commodity.splitlines()[-1]
    assert methods.split(";")[0].startswith("laser, abrasion (à confirmer), sous-surface, cœur")
    assert "objectif communautaire" in price and "17/09" in price and "relevé il y a 2 h" in price
    assert tips[col["observed"]].startswith("prix et demande relevés le 15/09 10:00 UTC, il y a 2 h")
    assert "relevé il y a 2 h" in tips[col["demand"]]
    assert "Part mesurée indisponible" in share and "12 astéroïde" not in share
    verif = tips[col["verif"]]
    assert (
        verif.startswith("C : absence de Porte-vaisseaux de forteresse")
        and "Non vérifié : R" in verif
        and "T :" in verif
    )
    assert tips[col["status"]].startswith("À confirmer sur place : teneur")
    assert "anneau du RES non identifié" in tips[col["site"]]
    assert tips[col["score"]] == "Aucune estimation retenue pour le classement."
    assert "non relevées" in tips[col["penalties"]]
    assert tips[col["front"]].startswith("Distance au front inconnue")
    assert present.commodity_help("bertrandite", RULES) == (
        "Bertrandite ; laser, abrasion (à confirmer), sous-surface (à confirmer) : anneaux riche en métaux, métallique"
    )
    done = present.HereTask("Honk FSS", present.DONE, "fait à 18:05", "done")
    tip = present.here_todo([done], [])["groups"][2]["tasks"][0]["tip"]
    assert tip.splitlines()[:2] == ["✓ fait, d'après tes journaux", "Fait, d'après tes journaux et tes relevés."]
    tip = present.job_tooltip({"label": "marchés", "name": "markets", "interval_seconds": 21600, "network": True})
    assert "intervalle 6 h" in tip and "jamais deux fois en moins de 30 min" in tip


def _sort_rows() -> list[dict[str, Any]]:
    return [
        {
            "rank": 1,
            "system_name": "Beta",
            "status": "à vérifier",
            "best_sell_price": 100,
            "distance_ly": 10.0,
            "controlling_power": "Zemina Torval",
            "powerplay_state": "Fortified",
            "res_level": "res_high",
            "best_station": "Beta Port",
            "best_station_pad": "M",
            "best_commodity": "platinum",
            "best_demand": 500,
            "best_share": 0.1,
            "merits_per_hour_est": 900.0,
            "score_confidence": "C",
            "carrier_status": "inconnu",
            "best_method": "laser",
            "best_price_observed_at": "2026-09-15T10:00:00Z",
            "ring_classes": ["metallic"],
            "site_summary": "Beta 1 A Ring",
            "faction_state": "Boom",
            "faction_states": ["Boom", "CivilLiberty"],
            "station_state": "Boom",
        },
        {
            "rank": 2,
            "system_name": "Alpha",
            "status": "recommandable",
            "best_sell_price": 300,
            "distance_ly": 5.0,
            "controlling_power": "Edmund Mahon",
            "powerplay_state": "Stronghold",
            "res_level": "res_hazardous",
            "best_station": "Alpha Hub",
            "best_station_pad": "L",
            "best_commodity": "lowtemperaturediamond",
            "best_demand": 2000,
            "best_prior": 0.3,
            "merits_per_hour_est": 4000.0,
            "score_confidence": "B",
            "carrier_status": "absent",
            "res_source": "drop",
            "best_method": "core",
            "best_price_observed_at": "2026-09-14T10:00:00Z",
            "ring_classes": ["icy"],
            "site_summary": "Alpha 2 A Ring",
        },
        {
            "rank": 3,
            "system_name": "Gamma",
            "status": "à vérifier",
            "best_sell_price": None,
            "distance_ly": None,
            "controlling_power": "Edmund Mahon",
            "powerplay_state": "Exploited",
            "carrier_status": "présent",
            "site_kind": "body",
            "site_label": "2 a (roch)",
            "best_method": "planetary",
            "ring_classes": [],
        },
    ]


def test_sort_spec_toggles_and_typed_multi_key_sort() -> None:
    rows = _sort_rows()
    assert [r["system_name"] for r in present.sort_rows(rows, present.DEFAULT_SORT)] == ["Alpha", "Beta", "Gamma"]
    spec = present.toggle_sort(present.DEFAULT_SORT, "price")
    assert spec == (("price", True),)  # premier clic sur Prix : décroissant
    assert [r["system_name"] for r in present.sort_rows(rows, spec)] == ["Alpha", "Beta", "Gamma"]  # sans prix en fin
    spec = present.toggle_sort(spec, "price")
    assert spec == (("price", False),) and [r["system_name"] for r in present.sort_rows(rows, spec)] == [
        "Beta",
        "Alpha",
        "Gamma",
    ]
    spec = present.toggle_sort((("status", False),), "price", extend=True)
    assert spec == (("status", False), ("price", True))
    assert [r["system_name"] for r in present.sort_rows(rows, spec)] == ["Alpha", "Beta", "Gamma"]
    spec = present.toggle_sort(spec, "status", extend=True)  # Maj+clic sur une clé présente : inverse son sens
    assert spec == (("status", True), ("price", True))
    assert [r["system_name"] for r in present.sort_rows(rows, spec)] == ["Beta", "Gamma", "Alpha"]
    assert present.toggle_sort(spec, "price", remove=True) == (("status", True),)
    assert present.toggle_sort((("price", True),), "price", remove=True) == present.DEFAULT_SORT
    assert present.toggle_sort(spec, "copy") == spec
    assert present.toggle_sort(present.DEFAULT_SORT, "distance") == (("distance", False),)
    by_distance = present.sort_rows(rows, (("distance", False),))
    assert [r["system_name"] for r in by_distance] == ["Alpha", "Beta", "Gamma"]
    assert [r["system_name"] for r in present.sort_rows(rows, (("score", True),))] == ["Alpha", "Beta", "Gamma"]
    assert [r["system_name"] for r in present.sort_rows(rows, (("carrier", False),))] == ["Alpha", "Beta", "Gamma"]
    assert present.site_text(rows[2]) == "2 a (roch)" and present.site_text(rows[0]) == "métal"
    assert [r["system_name"] for r in present.sort_rows(rows, (("site", False),))] == ["Gamma", "Alpha", "Beta"]
    assert [r["system_name"] for r in present.sort_rows(rows, (("verif", True),))] == ["Alpha", "Beta", "Gamma"]
    assert present.sort_value("share", rows[1]) == 0.3 and present.sort_value("pad", rows[0]) == present.PAD_RANK["M"]
    labels = present.header_labels((("status", True), ("price", True)))
    assert labels[present.STATUS_COLUMN] == "Statut ▼¹" and labels[present.COLUMN_INDEX["price"]] == "Prix ▼²"
    assert present.header_labels((("price", False),))[present.COLUMN_INDEX["price"]] == "Prix ▲"
    assert present.sort_label((("status", True), ("price", True))) == "Statut ▼ › Prix ▼"
    assert present.sort_levels((("status", True), ("price", True))) == {
        present.STATUS_COLUMN: 1,
        present.COLUMN_INDEX["price"]: 2,
    }
    assert present.sort_color(1) != present.sort_color(2) and present.sort_color(9) == present.sort_color(3)
    encoded = present.encode_sort((("status", True), ("price", False)))
    assert encoded == "status:desc,price:asc" and present.parse_sort(encoded) == (("status", True), ("price", False))
    assert present.parse_sort("bogus:desc") == present.DEFAULT_SORT and present.parse_sort("") == present.DEFAULT_SORT


def test_candidate_filters_cover_every_column() -> None:
    rows = _sort_rows()
    now = datetime(2026, 9, 15, 12, 0, tzinfo=UTC)
    names = lambda spec: [r["system_name"] for r in present.filter_candidates(rows, spec=spec, now=now)]  # noqa: E731
    F = present.CandidateFilter  # noqa: N806
    assert names(F()) == ["Beta", "Alpha", "Gamma"] and F().is_default
    assert names(F(power="edmund mahon")) == ["Alpha", "Gamma"]
    assert names(F(state="Fortified")) == ["Beta"]
    assert names(F(res="res_hazardous")) == ["Alpha"] and names(F(res="any")) == ["Beta", "Alpha"]
    assert names(F(site="roch")) == ["Gamma"] and names(F(site="métallique")) == ["Beta"]
    assert names(F(price_min=200)) == ["Alpha"] and names(F(price_max=200)) == ["Beta"]
    assert names(F(demand_min=1000)) == ["Alpha"]
    assert names(F(pad_min="L")) == ["Alpha"] and names(F(pad_min="M")) == ["Beta", "Alpha"]
    assert names(F(carrier="absent")) == ["Alpha"] and names(F(carrier="non présent")) == ["Beta", "Alpha"]
    assert names(F(method="planetary")) == ["Gamma"]
    assert names(F(verif="cr")) == ["Alpha"] and names(F(verif="C")) == ["Alpha"]
    assert names(F(max_age_hours=12)) == ["Beta"]
    assert names(F(commodity="LTD")) == ["Alpha"] and names(F(max_distance=6)) == ["Alpha", "Gamma"]
    assert names(F(status="à vérifier", power="Edmund Mahon")) == ["Gamma"]
    assert names(F(bgs_state="Boom")) == ["Beta"] and names(F(bgs_state="civilliberty")) == ["Beta"]
    # Boom dans le terme du client français (capture F10 du 5 octobre 2026, D219) ; la clé filtre toujours
    assert present.bgs_text(rows[0]) == "Essor économique" and present.bgs_text(rows[2]) == "-"
    assert [r["system_name"] for r in present.sort_rows(rows, (("bgs", False),))] == ["Beta", "Alpha", "Gamma"]
    spec = F(power="Edmund Mahon", price_min=10, verif="C")
    assert F.from_dict(spec.as_dict()) == spec and F.from_dict({"price_min": "", "bogus": 1}) == F()
    assert F.from_dict(None) == F() and not spec.is_default
    choices = present.filter_choices(rows)
    assert choices["power"] == ["Edmund Mahon", "Zemina Torval"] and choices["method"] == ["laser", "core", "planetary"]
    assert choices["state"] == ["Exploited", "Fortified", "Stronghold"]


def test_sql_page_matches_python_filters_and_sorts(conn: Any, settings: Settings) -> None:
    from emerit.app import views
    from emerit.candidates import Candidate, store

    beta = Candidate(
        system_address=1,
        system_name="Beta",
        status="à vérifier",
        score=100.0,
        controlling_power="Zemina Torval",
        powerplay_state="Fortified",
        res_level="res_high",
        best_commodity="platinum",
        best_sell_price=100,
        best_demand=500,
        best_station="Beta Port",
        best_station_pad="M",
        best_price_observed_at="2026-09-15T10:00:00Z",
        distance_ly=10.0,
        carrier_status="sans objet",
        ring_classes=["metallic"],
        site_summary="Beta 1 A Ring",
        best_share=0.1,
        merits_per_hour_est=900.0,
        score_confidence="C",
        best_method="laser",
        pp_activity="undermining",
        frontline_distance_ly=12.0,
        population=4_000_000,
        faction_state="Boom",
        faction_states=["Boom", "CivilLiberty"],
        station_state="Boom",
        vulnerability=1.5,
        system_factor=1.5,
        system_factor_estimated=False,
        alternatives=[{"commodity": "osmium", "station": "Beta Port", "dist_ls": 10.0}],
        best_activity="sell_mined_resources",
        evidence={
            "hotspot_list": [{"commodity": "platinum", "ring": "Beta 1 A Ring", "count": 2, "price": 100}],
            "hotspot_best": {"commodity": "platinum", "ring": "Beta 1 A Ring", "count": 2, "price": 100},
            "overlaps": [
                {
                    "commodity": "platinum",
                    "ring": "Beta 1 A Ring",
                    "count": 2,
                    "price": 100,
                    "res_class": "res_high",
                    "proof": "liste",
                }
            ],
            "overlap_best": {
                "commodity": "platinum",
                "ring": "Beta 1 A Ring",
                "count": 2,
                "price": 100,
                "res_class": "res_high",
                "proof": "liste",
            },
        },
    )
    alpha = Candidate(
        system_address=2,
        system_name="Alpha",
        status="recommandable",
        score=300.0,
        controlling_power="Edmund Mahon",
        powerplay_state="Stronghold",
        res_level="res_hazardous",
        res_source="drop",
        best_commodity="lowtemperaturediamond",
        best_sell_price=300,
        best_demand=2000,
        best_station="Alpha Hub",
        best_station_pad="L",
        best_price_observed_at="2026-09-14T10:00:00Z",
        distance_ly=5.0,
        carrier_status="absent",
        ring_classes=["icy"],
        site_summary="Alpha 2 A Ring",
        best_prior=0.3,
        merits_per_hour_est=4000.0,
        score_confidence="B",
        best_method="core",
        pp_activity="undermining",
        ssp="high",
        bfp="standard",
        frontline_distance_ly=40.0,
        population=100_000,
        merits_per_ton=5.0,
        best_activity="sell_mined_resources",
    )
    gamma = Candidate(
        system_address=3,
        system_name="Gamma",
        status="à vérifier",
        controlling_power="Edmund Mahon",
        powerplay_state="Exploited",
        carrier_status="présent",
        site_kind="body",
        site_label="2 a (roch)",
        best_method="planetary",
        pp_activity="acquisition",
        locations_seen=3,
        best_activity="bounty_hunting",
        alternatives=[{"commodity": "painite", "station": "Kepler Relay", "dist_ls": 90.0}],
    )
    delta = Candidate(system_address=4, system_name="Delta", status="exclu", controlling_power="Arissa Lavigny-Duval")
    store(conn, settings, [beta, alpha, gamma, delta], {"trigger": "test"})
    now = datetime(2026, 9, 15, 12, 0, tzinfo=UTC)
    everything = views.candidates_view(conn)["rows"]
    F = present.CandidateFilter  # noqa: N806
    specs = [
        F(),
        F(hide_excluded=False),
        F(status="exclu"),
        F(power="edmund mahon"),
        F(power_not="Edmund Mahon", hide_excluded=False),
        F(state="Fortified"),
        F(res="any"),
        F(res="res_hazardous"),
        F(commodity="LTD"),
        F(commodity="osmium"),
        F(commodity="zzz"),
        F(site="roch"),
        F(site="métallique"),
        F(hotspot="platin"),
        F(hotspot="zzz"),
        F(overlap=True),
        F(price_min=200),
        F(price_max=200),
        F(demand_min=1000),
        F(pad_min="L"),
        F(carrier="non présent"),
        F(carrier="sans objet"),
        F(method="planetary"),
        F(verif="CR"),
        F(verif="E"),
        F(verif="V"),
        F(max_age_hours=12),
        F(max_distance=6),
        F(activity="acquisition"),
        F(max_front=20),
        F(max_population=1_000_000),
        F(ssp_max="moderate"),
        F(bfp_max="standard"),
        F(bgs_state="Boom"),
        F(bgs_state="CivilLiberty"),
        F(status="à vérifier", power="Edmund Mahon"),
        F(vulnerable=True),
        F(vulnerable=True, hide_excluded=False),
        # la recherche par nom : le système, la station retenue, une autre station évaluée ; l'activité en tête
        F(search="alp"),
        F(search=" PORT "),
        F(search="kepler"),
        F(search="zzz"),
        F(doing="bounty_hunting"),
        F(doing="sell_mined_resources", hide_excluded=False),
        F(verif="cx"),  # une lettre inconnue ne filtre pas, en base comme en Python
    ]
    # tous les tris possibles, dans les deux sens, plus un tri à deux niveaux
    sorts = [((key, descending),) for key in sorted(present.SORTABLE_KEYS) for descending in (False, True)]
    sorts.extend([present.DEFAULT_SORT, (("status", False), ("price", True))])
    # couverture : chaque champ du filtre est exercé par au moins un des specs ci-dessus
    default = F()
    exercised = {name for spec in specs for name, value in spec.as_dict().items() if value != getattr(default, name)}
    assert exercised == {f.name for f in dataclasses.fields(F)}
    for spec in specs:
        kept = present.filter_candidates(everything, spec=spec, now=now)
        expected = [r["system_name"] for r in present.sort_rows(kept, present.DEFAULT_SORT)]
        page = views.candidates_page(conn, spec, present.DEFAULT_SORT, 100, now=now)
        assert [r["system_name"] for r in page["rows"]] == expected, spec
        assert page["filtered"] == len(expected) and page["total"] == 4
    for sort in sorts:
        expected = [r["system_name"] for r in present.sort_rows(present.filter_candidates(everything, spec=F()), sort)]
        got = [r["system_name"] for r in views.candidates_page(conn, F(), sort, 100, now=now)["rows"]]
        assert got == expected, sort
    limited = views.candidates_page(conn, F(), (("price", True),), 1, now=now)
    assert [r["system_name"] for r in limited["rows"]] == ["Alpha"] and limited["filtered"] == 3
    pages = [views.candidates_page(conn, F(), (("price", True),), 1, now=now, offset=i) for i in range(3)]
    all_sorted = views.candidates_page(conn, F(), (("price", True),), 10, now=now)
    assert [row["candidate_id"] for page in pages for row in page["rows"]] == [
        row["candidate_id"] for row in all_sorted["rows"]
    ]
    assert all(page["filtered"] == 3 and page["total"] == 4 for page in pages)
    choices = views.candidate_choices(conn)
    assert {name: values for name, values in choices.items() if name != "lead"} == {
        "power": ["Arissa Lavigny-Duval", "Edmund Mahon", "Zemina Torval"],
        "state": ["Exploited", "Fortified", "Stronghold"],
        "method": ["laser", "core", "planetary"],
        "activity": ["undermining", "acquisition"],
        "bgs": ["Boom"],
        "doing": ["bounty_hunting", "sell_mined_resources"],
    }
    # le menu « Activité en tête » : où chaque activité est en tête, systèmes écartés mis de côté (`lead`) ou non
    # (`rows`), lu dans la même passe que les listes
    lead = views.lead_activity_stats(conn)
    assert lead == choices["lead"]
    assert lead["sell_mined_resources"]["lead"] == 2 and lead["bounty_hunting"]["lead"] == 1


def test_candidates_page_recomputes_distances_from_the_departure(conn: Any, settings: Settings) -> None:
    from emerit.app import views
    from emerit.candidates import Candidate, store
    from emerit.storage import repo

    repo.upsert_system(conn, 1, "Beta", 10.0, 0.0, 0.0, "2026-09-15T10:00:00Z")
    repo.upsert_system(conn, 2, "Alpha", 5.0, 0.0, 0.0, "2026-09-15T10:00:00Z")
    beta = Candidate(system_address=1, system_name="Beta", status="à vérifier", distance_ly=99.0)
    alpha = Candidate(system_address=2, system_name="Alpha", status="à vérifier", distance_ly=98.0)
    gamma = Candidate(system_address=3, system_name="Gamma", status="à vérifier", distance_ly=7.0)  # sans coordonnées
    store(conn, settings, [beta, alpha, gamma], {"trigger": "test"})
    F = present.CandidateFilter  # noqa: N806
    by_distance = (("distance", False),)
    stored = views.candidates_page(conn, F(), by_distance, 10)
    assert [(r["system_name"], r["distance_ly"]) for r in stored["rows"]] == [
        ("Gamma", 7.0),
        ("Alpha", 98.0),
        ("Beta", 99.0),
    ]
    # depuis l'origine : distances recalculées, Gamma garde celle de la table faute de coordonnées
    live = views.candidates_page(conn, F(), by_distance, 10, reference=(0.0, 0.0, 0.0))
    assert [(r["system_name"], r["distance_ly"]) for r in live["rows"]] == [
        ("Alpha", 5.0),
        ("Gamma", 7.0),
        ("Beta", 10.0),
    ]
    # depuis Beta : le filtre de distance suit le nouveau départ
    moved = views.candidates_page(conn, F(max_distance=6.0), by_distance, 10, reference=(10.0, 0.0, 0.0))
    assert [(r["system_name"], r["distance_ly"]) for r in moved["rows"]] == [("Beta", 0.0), ("Alpha", 5.0)]
    assert moved["filtered"] == 2 and moved["total"] == 3


def test_engine_departure_is_your_choice_then_your_position_then_the_profile(settings: Settings) -> None:
    from emerit.app.engine import AppEngine
    from emerit.storage import db, repo

    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    engine.start()
    try:
        assert engine.reference_system == settings.reference_system and engine.reference_info()["mode"] == "profil"
        try:
            engine.set_reference_system("Nulle Part")
        except ValueError as exc:
            assert "inconnu" in str(exc)
        else:
            raise AssertionError("un système inconnu localement a été accepté")
        conn = db.connect(settings.data_dir / "emerit.sqlite3")
        repo.upsert_system(conn, 5, "Start", 1.0, 2.0, 3.0, "2026-09-15T10:00:00Z")
        conn.commit()
        conn.close()
        info = engine.set_reference_system("start")
        assert info == {"name": "Start", "mode": "choisi", "known": True}
        assert engine.reference_system == "Start" and engine.ui_state("reference_system") == "Start"
        assert engine.reference_position() == (1.0, 2.0, 3.0)
        assert engine.candidates_page(present.CandidateFilter(), present.DEFAULT_SORT, 5)["rows"] == []
        assert engine.set_reference_system("")["mode"] == "profil" and engine.ui_state("reference_system") == ""
    finally:
        engine.stop()


def test_every_filter_reaches_the_query_and_every_column_can_be_sorted() -> None:
    """Garde-fou : un filtre ou un tri ajouté sans clause SQL serait silencieusement ignoré par la fenêtre."""
    from emerit.app import views

    default = present.CandidateFilter()
    base, base_params = views.candidates_where(default)
    values: dict[str, Any] = {
        "status": "exclu",
        "hide_excluded": False,
        "commodity": "platin",
        "max_distance": 100.0,
        "power": "Zemina Torval",
        "power_not": "Zemina Torval",
        "state": "Fortified",
        "res": "res_high",
        "site": "roch",
        "hotspot": "platin",
        "overlap": True,
        "price_min": 1000,
        "price_max": 9000,
        "demand_min": 500,
        "pad_min": "L",
        "carrier": "absent",
        "method": "laser",
        "verif": "C",
        "max_age_hours": 12.0,
        "activity": "undermining",
        "max_front": 50.0,
        "max_population": 1_000_000,
        "ssp_max": "moderate",
        "bfp_max": "standard",
        "bgs_state": "Boom",
        "vulnerable": True,
        "search": "HR 19",
        "doing": "bounty_hunting",
    }
    assert set(values) == {f.name for f in dataclasses.fields(present.CandidateFilter)}
    for name, value in values.items():
        clause, params = views.candidates_where(present.CandidateFilter(**{name: value}))
        assert (clause, params) != (base, base_params), f"filtre ignoré par la requête : {name}"
    for key in present.SORTABLE_KEYS:
        assert views._sort_expression(key) is not None, f"colonne sans expression de tri : {key}"
    assert views._sort_expression("copy") is None  # la colonne de copie ne se trie pas


# --- réactivité de la fenêtre ----------------------------------------------------------------------------


def test_window_writes_never_wait_for_a_job(settings: Settings) -> None:
    """Une tâche qui garde le verrou pendant ses téléchargements ne fige plus la fenêtre : réglages et pénalités
    partent sur le fil des écritures de la fenêtre, et se relisent sans verrou."""
    from emerit.collector import prepare_database
    from emerit.storage import repo

    prepare_database(settings)
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, background_writes=True)
    events: list[tuple[str, Any]] = []
    engine.subscribe(lambda kind, payload: events.append((kind, payload)))
    held, release = threading.Event(), threading.Event()

    def long_job() -> None:
        with engine._job_lock:  # une tâche réseau qui garde le verrou (jusqu'à deux minutes en vrai)
            held.set()
            release.wait(10)

    # A ranking already owns its SQLite writer when the next network job starts.
    with engine._job_lock:
        engine._connection()
    job = threading.Thread(target=long_job)
    job.start()
    try:
        assert held.wait(5)
        started = time.monotonic()
        engine.set_ui_state("candidates_sort", "score")
        engine.set_system_penalties(42, "Quelque part", "standard", "high")
        assert engine.ui_state("absent", "défaut") == "défaut"
        assert time.monotonic() - started < 1.0  # ni l'écriture ni la relecture n'ont attendu la tâche
        assert engine.flush_writes(3) and job.is_alive()
        assert engine.ui_state("candidates_sort") == "score"
        conn = db.connect_readonly(settings.db_path)
        try:
            row = repo.system_penalties(conn, 42)
        finally:
            conn.close()
        assert row is not None and row["bfp"] == "high"
        assert ("penalties", {"system_address": 42}) in events
        # une écriture impossible ne se perd pas en silence : la fenêtre en est avertie
        engine._write("essai", lambda conn: conn.execute("INSERT INTO table_absente VALUES (1)"))
        assert engine.flush_writes(10)
        assert any(kind == "write_error" and payload["label"] == "essai" for kind, payload in events)
    finally:
        release.set()
        job.join(10)
        engine.stop()


def test_schema_has_the_indexes_the_views_need(settings: Settings) -> None:
    """Sans eux, sur une base réelle : 1,9 s pour les carriers forteresses et 3,2 s pour le registre des
    prédictions, à chaque fiche du guide et à chaque onglet Essais."""
    from emerit.collector import prepare_database

    prepare_database(settings)
    conn = db.connect_readonly(settings.db_path)
    try:
        names = {
            row[1] for table in ("candidates", "stations") for row in conn.execute(f"PRAGMA index_list('{table}')")
        }
        plan = " ".join(
            str(row[3])
            for row in conn.execute(
                "EXPLAIN QUERY PLAN SELECT system_address FROM stations WHERE is_stronghold_carrier = 1"
            )
        )
    finally:
        conn.close()
    assert {"ix_candidates_system", "ix_stations_stronghold_carrier"} <= names
    assert "ix_stations_stronghold_carrier" in plan


def test_a_second_sort_level_without_ties_says_so() -> None:
    """Taux en niveau 2 sous Mérites/h (18/09/2026) : sans égalité de mérites, le niveau 2 ne change rien, et la
    barre de tri le dit avec la manœuvre qui trie d'abord par taux."""
    rows = [
        {"system_name": "A", "merits_per_hour_est": 900.0, "system_factor": 1.0, "controlling_power": "Zemina Torval"},
        {"system_name": "B", "merits_per_hour_est": 800.0, "system_factor": 3.0, "controlling_power": "Zemina Torval"},
    ]
    hint = present.sort_hint((("score", True), ("rate", True)), rows)
    assert (
        hint is not None and "(« Taux ») ne départage que les égalités de « Mérites/h » : ici il ne change rien" in hint
    )
    assert "clic sur « Taux », puis Maj+clic sur « Mérites/h »" in hint
    # une égalité isolée dans une longue page ne rend pas le niveau 2 visible : on le dit encore
    page = [dict(rows[0], system_name=f"S{i}", merits_per_hour_est=1000.0 - i) for i in range(20)]
    page[1].update(merits_per_hour_est=page[0]["merits_per_hour_est"], system_factor=3.0)
    hint = present.sort_hint((("score", True), ("rate", True)), page)
    assert hint is not None and "ici il ne déplace que 2 lignes sur 20" in hint
    same_rate = [dict(row, system_factor=1.0) for row in page]  # égalités de mérites, même taux : rien ne bouge
    assert "ici il ne change rien" in (present.sort_hint((("score", True), ("rate", True)), same_rate) or "")
    assert present.sort_hint((("power", False), ("rate", True)), rows) is None  # égalité de puissance : départagée
    assert present.sort_hint((("score", True),), rows) is None  # un seul niveau
    assert present.sort_hint((("score", True), ("rate", True)), rows[:1]) is None
    ties = [dict(rows[0]), dict(rows[1], merits_per_hour_est=900.0)]
    assert present.sort_hint((("score", True), ("rate", True)), ties) is None
    assert [r["system_name"] for r in present.sort_rows(ties, (("score", True), ("rate", True)))] == ["B", "A"]


def test_sheet_detail_reuses_personal_rates_and_reads_the_current_destination(settings, conn, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from emerit import score

    moment = datetime(2026, 11, 27, 8, tzinfo=UTC)
    repo.upsert_system(conn, 7, "Synthetic", None, None, None, moment.isoformat(), population=10000)
    conn.execute(
        "UPDATE systems SET powerplay_state='Exploited', controlling_power='Archon Delaine' WHERE system_address=7"
    )
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: moment)
    observed = []
    original = score._calibrate

    def capture(*args):
        calibration = original(*args)
        observed.append(calibration)
        return calibration

    monkeypatch.setattr(score, "_calibrate", capture)
    try:
        engine._job_role_context()
        context = engine.ranking_prose()

        def guide(history):
            return engine.guide(
                7,
                "Synthetic",
                allow_enrichment=False,
                prose=context,
                include_rare_plan=False,
                include_activity_history=history,
                document_lang=context.lang,
                document_terms_code=context.terms_code,
            )

        preview = guide(False)
        moment += timedelta(seconds=4)
        with ThreadPoolExecutor(max_workers=1) as worker:
            detail = worker.submit(guide, True).result()
            assert detail["candidate"]["controlling_power"] == preview["candidate"]["controlling_power"]
            assert detail["generated_at"] != preview["generated_at"]
            assert len(observed) == 1
            guide(False)
            conn.execute("UPDATE systems SET controlling_power='Li Yong-Rui' WHERE system_address=7")
            changed = worker.submit(guide, True).result()
        assert changed["candidate"]["controlling_power"] == "Li Yong-Rui"
        assert len(observed) == 3
    finally:
        engine.stop()


def test_the_guide_shows_estimated_penalties_without_choosing_them() -> None:
    """« Les dropdown restaient en ? » (18/09/2026) : sans relevé, le guide dit l'estimation que le score compte,
    mais les listes restent sur « non relevé » pour qu'« Enregistrer » ne mémorise jamais une estimation."""
    now = datetime(2026, 9, 18, 12, 0, tzinfo=UTC)
    guessed = {"ssp_estimated": "moderate", "bfp_estimated": "standard"}
    text = present.penalties_info_text(guessed, now)
    assert text.startswith(
        f"non relevées ; estimation SSP ~{terms.term('penalty_level', 'moderate')} / BFP ~{terms.term('penalty_level', 'standard')}, comptée dans le score"
    )
    seen = {"ssp": "high", "bfp": None, "bfp_estimated": "very_high", "penalties_observed_at": "2026-09-15T12:00:00Z"}
    assert present.penalties_info_text(seen, now) == (
        f"relevées il y a 3 j ; estimation BFP ~{terms.term('penalty_level', 'very_high')}, comptée dans le score"
    )
    assert present.penalties_info_text({}, now) == "non relevées : lis le panneau Powerplay du système en jeu"


def test_a_failed_periodic_job_retries_after_half_an_hour() -> None:
    """La tâche d'historique en erreur (« database is locked », 25/09/2026) attendait douze heures pour retenter."""
    from emerit.app.jobs import Job, Scheduler

    now = datetime(2026, 9, 25, 15, 53, tzinfo=UTC)
    scheduler = Scheduler(clock=lambda: now, offline=True)
    scheduler.add(Job("flaky", "fragile", lambda: 1 / 0, interval=timedelta(hours=12)), run_at_start=True)
    scheduler.add(Job("fine", "sans souci", lambda: "ok", interval=timedelta(hours=12)), run_at_start=True)
    assert scheduler.tick() == 2  # les deux tâches dues passent au même tour
    assert scheduler.get("flaky").due_at == now + timedelta(minutes=30)
    assert scheduler.get("fine").due_at == now + timedelta(hours=12)


def test_closing_the_window_persists_accepted_display_choices_in_order(settings: Settings) -> None:
    import pytest

    from emerit.collector import prepare_database

    prepare_database(settings)
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, background_writes=True)
    with engine._job_lock:
        engine._connection()
        engine.set_ui_state("candidates_sort", "score")
        engine.set_ui_state("candidates_sort", "system")
        engine.set_ui_state("candidates_columns", "system,distance")
    engine.stop()
    with pytest.raises(RuntimeError, match="closed"):
        engine.set_ui_state("candidates_sort", "distance")
    restored = AppEngine(settings, enable_journal=False, enable_eddn=False)
    try:
        assert restored.ui_state("candidates_sort") == "system"
        assert restored.ui_state("candidates_columns") == "system,distance"
    finally:
        restored.stop()
