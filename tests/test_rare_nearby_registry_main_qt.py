# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic Main publication ordering and native nearby-panel admission."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication

from emerit import i18n, terms
from emerit import rare_nearby_registry as registry
from emerit.app import qt
from emerit.app.rare_nearby_qt import SearchPanel
from emerit.rare_nearby import Offer, Request, Result


class Engine:
    reference_system = "Center"

    def __init__(self):
        self.generation = 1
        self.token = "synthetic-path-token"

    def rare_nearby_ram_key(self):
        return self.token, self.generation

    def rare_nearby_source(self):
        raise AssertionError("publication must not stat the source")


class Controller:
    def __init__(self, owner, events):
        self.owner, self.events = owner, events

    def nearby_retired(self, center):
        self.events.append(("retired", self.owner, center))

    def nearby_changed(self, center):
        self.events.append(("changed", self.owner, center))


class Main:
    _publish_rare_nearby = qt.MainWindow._publish_rare_nearby
    _nearby_reference = qt.MainWindow._nearby_reference
    _release_nearby_owner = qt.MainWindow._release_nearby_owner

    def __init__(self):
        self.engine = Engine()
        self._nearby_registry = registry.RegistryState()
        self.quitting = self._rare_stopping = False
        self.events = []
        self.opened, self.copied = [], []
        self.sheets = tuple(SimpleNamespace(rare_circuit=Controller(key, self.events)) for key in ("here", "consulted"))

    def open_system(self, address, name, *, allow_enrichment):
        self.opened.append((address, name, allow_enrichment))

    def _copy_name(self, name):
        self.copied.append(name)


def received(*, address=1, price=100, empty=False):
    item = Offer(
        system="Seller",
        system_address=2,
        station="Synthetic Port",
        station_type="Coriolis",
        market_id=11,
        commodity="syntheticrare",
        coordinates=(3.0, 4.0, 0.0),
        distance=5.0,
        coordinates_at=None,
        kind="offer",
        rarity_at="2026-11-04T10:00:00Z",
        rarity_relation="at_or_before",
        snapshot_ids=(1,),
        snapshot_hashes=("synthetic-hash",),
        price=price,
        stock=30,
        quote_at="2026-11-04T10:00:00Z",
        quote_source="local",
        quote_not_unique=False,
        station_status=None,
        station_status_at=None,
        station_closed=None,
    )
    return Result(
        request=Request(f"Center {address}", 50.0),
        center_address=address,
        center_name=f"Center {address}",
        center_coordinates=(0.0, 0.0, 0.0),
        searched_at="2026-11-04T12:00:00Z",
        offers=() if empty else (item,),
        leads=(),
        reasons=("local_snapshots_only",),
        markets_seen=1,
        markets_inspected=1,
        candidate_pairs=0 if empty else 1,
        discovery_usage=(),
        proof_usage=(),
        database_identity=("synthetic-path-token", 1, 2),
        database_generation=1,
    )


def test_main_purges_both_caches_before_notifying_either_controller():
    main = Main()
    for address in range(1, 9):
        main._publish_rare_nearby(received(address=address))
    main.events.clear()
    main._publish_rare_nearby(received(address=9))
    assert main.events == [
        ("retired", "here", 1),
        ("retired", "consulted", 1),
        ("changed", "here", 9),
        ("changed", "consulted", 9),
    ]


def test_main_binding_protects_native_centres_and_release_does_not_withdraw():
    main = Main()
    for address in range(1, 9):
        main._publish_rare_nearby(received(address=address))
    captured = main._nearby_reference("here", 1)
    main._nearby_reference("consulted", 2)
    main.events.clear()
    main._publish_rare_nearby(received(address=9))
    assert ("retired", "here", 3) in main.events
    assert main._nearby_reference("here", 1) is captured
    main.events.clear()
    main._release_nearby_owner("here")
    assert main.events == [] and registry.reference_for(main._nearby_registry, 1) is captured


def test_ram_source_change_retires_caches_without_a_changed_notification_or_io():
    main = Main()
    main._publish_rare_nearby(received())
    next_epoch = main._nearby_registry.next_epoch
    main.events.clear()
    main.engine.generation = 2
    assert main._nearby_reference("here", 1) is None
    assert main.events == [("retired", "here", 1), ("retired", "consulted", 1)]
    assert main._nearby_registry.next_epoch == next_epoch


def test_main_date_only_and_empty_initial_do_not_notify_controllers():
    main = Main()
    main._publish_rare_nearby(received(empty=True))
    assert main.events == [] and registry.reference_for(main._nearby_registry, 1) is None
    main._publish_rare_nearby(received())
    captured = main._nearby_reference("here", 1)
    main.events.clear()
    main._publish_rare_nearby(replace(received(), searched_at="2026-11-04T12:05:00Z"))
    assert main.events == [] and main._nearby_reference("here", 1) is captured


class Worker:
    def __init__(self, _deliver, *, thread_name):
        self.jobs = []

    def request(self, _name, compute):
        self.jobs.append(compute)

    def stop(self):
        pass


@pytest.fixture
def panel(monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(qt, "ViewWorker", Worker)
    main = Main()
    widget = SearchPanel(main, lambda: None)
    yield widget, main, app
    widget.stop()
    widget.close()


def test_native_panel_publishes_only_admitted_a_after_aba(panel):
    widget, main, _app = panel
    widget.center.setText("Center 1")
    widget.start()
    old_serial = widget._serial
    widget.center.setText("Other")
    widget.center.setText("Center 1")
    widget.start()
    languages = i18n.interface(), terms.current()
    widget._receive("rare_nearby", (old_serial, languages, received()))
    assert main._nearby_registry.entries == () and main.events == []
    widget._receive("rare_nearby", (widget._serial, languages, received()))
    assert main.events == [("changed", "here", 1), ("changed", "consulted", 1)]
    assert registry.reference_for(main._nearby_registry, 1).hint.center_address == 1


def test_form_start_cancel_error_and_source_refusal_preserve_shared_admission(panel):
    widget, main, _app = panel
    widget.center.setText("Center 1")
    widget.start()
    languages = i18n.interface(), terms.current()
    widget._receive("rare_nearby", (widget._serial, languages, received()))
    captured = registry.reference_for(main._nearby_registry, 1)
    main.events.clear()
    widget.center.setText("Other")
    widget.start()
    widget.invalidate()
    widget.start()
    widget._receive("rare_nearby", (widget._serial, languages, "unavailable"))
    assert registry.reference_for(main._nearby_registry, 1) is captured
    widget.start()
    foreign = replace(received(), database_identity=("different-path", 1, 2))
    widget._receive("rare_nearby", (widget._serial, languages, foreign))
    assert registry.reference_for(main._nearby_registry, 1) is captured
    assert main.events == []


def test_native_panel_empty_withdraws_once_without_lending_old_menu(panel):
    widget, main, _app = panel
    widget.center.setText("Center 1")
    widget.start()
    languages = i18n.interface(), terms.current()
    widget._receive("rare_nearby", (widget._serial, languages, received()))
    main.events.clear()
    widget.start()
    widget._receive("rare_nearby", (widget._serial, languages, received(empty=True)))
    tombstone = registry.reference_for(main._nearby_registry, 1)
    assert tombstone.hint is None and tombstone.content_key is None
    assert main.events == [("changed", "here", 1), ("changed", "consulted", 1)]
    main.events.clear()
    widget.start()
    newer_empty = replace(received(empty=True), searched_at="2026-11-04T12:10:00Z")
    widget._receive("rare_nearby", (widget._serial, languages, newer_empty))
    assert registry.reference_for(main._nearby_registry, 1) is tombstone
    assert main.events == []
