# SPDX-License-Identifier: GPL-3.0-or-later
"""Squadron presentation retains inherited choices and never saves on disclosure."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

NOW = datetime(2026, 10, 25, 12, 34, 56, tzinfo=UTC)
STATE_KEYS = (
    "name",
    "faction",
    "principal",
    "faction_advantage",
    "changed_at",
    "id",
    "joined_at",
    "source",
    "history",
)


def test_declaring_no_squadron_and_rejoining_updates_the_same_settings_view(ui):
    state = empty_state()
    state.update(name="Orbits", source="journal")
    host = ui.make(state)
    host.engine.state = {**empty_state(), "declared_absent_at": "2026-10-25T10:00:00Z"}
    host.refresh_squadron()
    assert not host.squadron_save_button.isEnabled()
    assert not host.squadron_name.isEnabled() and not host.squadron_name.text()
    assert host.squadron_membership_button.isVisible() and host.squadron_membership_button.isEnabled()
    assert not host.squadron_name.isVisible() and not host.squadron_faction.isVisible()
    assert not host.squadron_details.isVisible() and not host.squadron_save_button.isVisible()
    assert "10:00 UTC" in host.squadron_info.text()
    assert "sans escadron" in host._squad_section_label(host.engine.state)
    assert ui.present.default_target_kind(host.engine.state) == "perso"
    host.engine.state = {**state, "joined_at": "2026-10-25T12:00:00Z", "faction": "Orbits Society"}
    host.refresh_squadron()
    assert host.squadron_save_button.isEnabled() and host.squadron_name.isReadOnly()
    assert host.squadron_name.isHidden() and host.observed_squadron_name.isVisible()
    assert host.observed_squadron_name.text() == "Orbits"
    assert host.squadron_name.text() == "Orbits" and host.squadron_faction.text() == "Orbits Society"
    assert ui.present.default_target_kind(host.engine.state) == "squad"
    assert host.engine.writes == []


def empty_state():
    return dict.fromkeys(STATE_KEYS, "")


def test_squadron_membership_can_be_saved_and_corrected_in_place_after_a_failed_write(ui):
    import threading

    host = ui.make()
    attempts = []
    done = threading.Event()
    handle = SimpleNamespace(done=done, committed=False, error=None, receipt=False, settlement_error=None)

    def submit(absent, expected):
        assert expected == host.engine.state
        attempts.append(absent)
        done.clear()
        return handle

    host.engine.set_squadron_absence = submit
    host.squadron_membership_button.setFocus()
    ui.QTest.keyClick(host.squadron_membership_button, ui.Qt.Key.Key_Space)
    assert attempts == [True] and not host.squadron_membership_button.isEnabled()
    assert host.squadron_fields.isVisible() and not host.squadron_fields.isEnabled()
    done.set()
    host._finish_squadron_membership()
    assert host.squadron_fields.isEnabled() and host.squadron_membership_button.isEnabled()
    assert "réessayer" in host.squadron_membership_status.text()
    for absent in (True, False):
        host.squadron_membership_button.click()
        host.engine.state = empty_state()
        if absent:
            host.engine.state["declared_absent_at"] = "2026-10-25T12:34:56Z"
        host.refresh_squadron()
        handle.committed = handle.receipt = True
        done.set()
        host._finish_squadron_membership()
        assert host.squadron_fields.isVisible() is not absent
        assert host.squadron_membership_status.text() == ui.i18n.tr("Déclaration enregistrée.")
    assert attempts == [True, True, False] and not host.engine.writes


@pytest.fixture
def ui(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QDateTime, Qt, QTimeZone
    from PySide6.QtGui import QFont
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QLabel, QMainWindow, QPushButton

    from emerit import i18n
    from emerit.app import present
    from emerit.app.settings_qt import SettingsMixin
    from emerit.rules import load_rules

    app = QApplication.instance() or QApplication([])
    previous_font = QFont(app.font())
    app.setFont(QFont("Segoe UI", 9))
    hosts = []

    class Engine:
        def __init__(self, state):
            self.state = dict(state)
            self.reads = 0
            self.writes = []
            self.moment = NOW

        def clock(self):
            return self.moment

        def squadron(self):
            self.reads += 1
            return dict(self.state)

        def set_squadron(self, values):
            self.writes.append(dict(values))
            self.state.update(values)
            return None

    class Host(SettingsMixin, QMainWindow):
        def __init__(self, state):
            super().__init__()
            self.engine = Engine(state)
            self.rules = load_rules()
            self.setCentralWidget(self._squadron_box())
            self.resize(760, 700)

    def settle():
        app.processEvents()
        QTest.qWait(1)
        app.processEvents()

    def make(state=None, *, language="fr"):
        assert i18n.install(language) == language
        host = Host(empty_state() if state is None else state)
        hosts.append(host)
        host.show()
        host.activateWindow()
        settle()
        return host

    def help_label(host):
        matches = [label for label in host.findChildren(QLabel) if label.text() == i18n.tr(present.SQUADRON_DATE_HELP)]
        assert len(matches) == 1
        return matches[0]

    def advanced(host, visible):
        for control in (host.squadron_principal, host.squadron_faction_advantage, host.squadron_changed):
            assert control.isVisibleTo(host) is visible
        assert help_label(host).isVisibleTo(host) is visible

    yield SimpleNamespace(
        app=app,
        make=make,
        settle=settle,
        advanced=advanced,
        help_label=help_label,
        Qt=Qt,
        QTest=QTest,
        QDateTime=QDateTime,
        QTimeZone=QTimeZone,
        QPushButton=QPushButton,
        i18n=i18n,
        present=present,
    )
    for host in reversed(hosts):
        host.close()
        host.deleteLater()
    app.processEvents()
    app.setFont(previous_font)
    i18n.install("fr")


def controls(host):
    return (host.squadron_principal, host.squadron_faction_advantage, host.squadron_changed)


def values(host):
    return (
        host.squadron_principal.currentData(),
        host.squadron_faction_advantage.currentData(),
        host.squadron_changed.dateTime().toSecsSinceEpoch(),
        host.squadron_changed.minimumDateTime().toSecsSinceEpoch(),
        host._squadron_date_set,
    )


def forbid_reads(host):
    def forbidden():
        pytest.fail("Disclosure must reuse the received squadron state")

    host.engine.squadron = forbidden


def test_empty_profile_keeps_identity_save_and_summary_reachable(ui):
    host = ui.make()
    ui.advanced(host, False)
    assert host.squadron_name.isVisibleTo(host)
    assert host.squadron_faction.isVisibleTo(host)
    assert host.squadron_info.isVisibleTo(host)
    saves = [b for b in host.findChildren(ui.QPushButton) if b.text() == ui.i18n.tr("Enregistrer l'escadron")]
    assert len(saves) == 1 and saves[0].isVisibleTo(host) and saves[0].isEnabled()
    assert host.engine.reads == 1 and host.engine.writes == []


@pytest.mark.parametrize("field", ["squadron_name", "squadron_faction"])
def test_either_identity_field_discloses_same_controls_without_reads_or_date_change(ui, field):
    host = ui.make()
    original_controls, original_values = controls(host), values(host)
    forbid_reads(host)
    edit = getattr(host, field)
    edit.setFocus()
    ui.QTest.keyClicks(edit, "Synthetic identity")
    ui.settle()
    ui.advanced(host, True)
    edit.clear()
    ui.settle()
    ui.advanced(host, False)
    assert controls(host) == original_controls and values(host) == original_values
    assert host.engine.writes == []


@pytest.mark.parametrize(
    ("key", "stored"),
    [
        ("name", "Stored synthetic squadron"),
        ("faction", "Stored synthetic faction"),
        ("principal", "powerplay_merits"),
        ("faction_advantage", "mining"),
        ("changed_at", "2026-10-20T09:10:11Z"),
        ("joined_at", "2026-10-19T09:10:11Z"),
        ("id", "synthetic identifier"),
        ("source", "manual"),
        ("history", "[]"),
        ("history", "unparseable synthetic history"),
    ],
)
def test_inherited_information_remains_accessible_when_identity_is_cleared(ui, key, stored):
    host = ui.make({**empty_state(), key: stored})
    original_controls, original_values = controls(host), values(host)
    forbid_reads(host)
    host.squadron_name.clear()
    host.squadron_faction.clear()
    ui.settle()
    ui.advanced(host, True)
    assert controls(host) == original_controls and values(host) == original_values
    assert host.engine.state[key] == stored and host.engine.writes == []


@pytest.mark.parametrize(
    "state",
    [{}, {key: "" for key in STATE_KEYS if key != "history"}, {**empty_state(), "history": None}],
    ids=["no-database-proof", "history-not-received", "history-not-text"],
)
def test_missing_or_unusable_history_proof_does_not_hide_controls(ui, state):
    host = ui.make(state)
    ui.advanced(host, True)
    assert host.engine.reads == 1 and host.engine.writes == []


@pytest.mark.parametrize(
    ("field", "key"), [("squadron_principal", "powerplay_merits"), ("squadron_faction_advantage", "mining")]
)
def test_current_advantage_choice_survives_empty_identity_without_becoming_a_date_edit(ui, field, key):
    host = ui.make()
    host.squadron_name.setText("Synthetic")
    combo = getattr(host, field)
    host.engine.moment = NOW + timedelta(hours=1)
    forbid_reads(host)
    combo.setCurrentIndex(combo.findData(key))
    proposed = host.squadron_changed.dateTime().toSecsSinceEpoch()
    host.squadron_name.clear()
    ui.settle()
    ui.advanced(host, True)
    assert combo.currentData() == key and host._squadron_date_set is False
    assert proposed == int(host.engine.moment.timestamp())
    assert host.engine.writes == []


def test_explicit_date_survives_identity_removal_and_advantage_change(ui):
    host = ui.make()
    host.squadron_name.setText("Synthetic")
    chosen = NOW - timedelta(days=3)
    forbid_reads(host)
    host.squadron_changed.setDateTime(ui.QDateTime.fromSecsSinceEpoch(int(chosen.timestamp()), ui.QTimeZone.utc()))
    assert host._squadron_date_set is True
    host.squadron_name.clear()
    host.squadron_principal.setCurrentIndex(host.squadron_principal.findData("mining"))
    ui.settle()
    ui.advanced(host, True)
    assert host.squadron_changed.dateTime().toSecsSinceEpoch() == int(chosen.timestamp())
    assert host.engine.writes == []


def test_returning_focused_advantage_to_none_restores_focus_to_visible_identity(ui):
    host = ui.make()
    host.squadron_name.setText("Synthetic")
    host.squadron_principal.setCurrentIndex(host.squadron_principal.findData("mining"))
    host.squadron_name.clear()
    host.squadron_principal.setFocus()
    ui.settle()
    assert host.squadron_principal.hasFocus()
    before = host.squadron_changed.dateTime().toSecsSinceEpoch()
    forbid_reads(host)
    ui.QTest.keyClick(host.squadron_principal, ui.Qt.Key.Key_Home)
    ui.settle()
    ui.advanced(host, False)
    assert host.squadron_principal.currentData() == ""
    assert host.squadron_changed.dateTime().toSecsSinceEpoch() == before
    assert host.squadron_name.hasFocus() and host.engine.writes == []


def test_journal_refresh_reuses_its_one_acquisition_and_keeps_existing_choices(ui):
    host = ui.make()
    original_controls = controls(host)
    entered = NOW - timedelta(days=5)
    host.engine.state = {
        **empty_state(),
        "name": "Synthetic observed squadron",
        "id": "synthetic observation",
        "source": "journal",
        "joined_at": entered.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    reads = host.engine.reads
    host.refresh_squadron()
    ui.settle()
    assert host.engine.reads == reads + 1
    ui.advanced(host, True)
    assert controls(host) == original_controls
    assert host.squadron_name.text() == "Synthetic observed squadron" and host.squadron_name.isReadOnly()
    assert host.squadron_changed.minimumDateTime().toSecsSinceEpoch() == int(entered.timestamp())
    assert host._squadron_date_set is False and host.engine.writes == []


def test_inherited_history_stays_accessible_after_unknown_then_empty_refresh(ui):
    history = (
        '[{"since":"2026-10-18T08:00:00Z","principal":"powerplay_merits",'
        '"faction_advantage":"mining","faction":"Synthetic historic faction"}]'
    )
    host = ui.make({**empty_state(), "history": history})
    original_controls, original_values = controls(host), values(host)
    assert host.squadron_name.text() == host.squadron_faction.text() == ""
    for refreshed in ({}, empty_state()):
        host.engine.state = refreshed
        reads = host.engine.reads
        host.refresh_squadron()
        ui.settle()
        assert host.engine.reads == reads + 1
        ui.advanced(host, True)
        assert controls(host) == original_controls and values(host) == original_values
        assert host.squadron_name.text() == host.squadron_faction.text() == ""
        assert host.engine.writes == []


@pytest.mark.parametrize("language", ["fr", "en"])
def test_inline_date_help_reuses_the_exact_translated_canonical_tooltip(ui, language):
    host = ui.make({**empty_state(), "name": "Synthetic squadron"}, language=language)
    label = ui.help_label(host)
    assert label.text() == host.squadron_changed.toolTip() == ui.i18n.tr(ui.present.SQUADRON_DATE_HELP)
    assert label.isVisibleTo(host) and label.wordWrap()
    assert host.engine.writes == []


def test_save_remains_an_explicit_action_and_disclosure_does_not_add_a_date(ui):
    host = ui.make()
    host.squadron_name.setText("Synthetic renamed squadron")
    host.squadron_name.clear()
    host.squadron_name.setText("Synthetic renamed squadron")
    ui.settle()
    assert host.engine.writes == [] and host._squadron_date_set is False
    save = next(b for b in host.findChildren(ui.QPushButton) if b.text() == ui.i18n.tr("Enregistrer l'escadron"))
    ui.QTest.mouseClick(save, ui.Qt.MouseButton.LeftButton)
    ui.settle()
    assert host.engine.writes == [
        {"name": "Synthetic renamed squadron", "faction": "", "principal": "", "faction_advantage": ""}
    ]
