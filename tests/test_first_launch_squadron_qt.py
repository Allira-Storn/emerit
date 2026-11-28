# SPDX-License-Identifier: GPL-3.0-or-later
"""Historical squadron facts stay distinct from the declared faction and folder draft."""

from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from emerit import i18n, profile, seed  # noqa: E402
from emerit.app import first_launch, welcome_qt  # noqa: E402
from emerit.journal import identity  # noqa: E402
from emerit.storage import db  # noqa: E402
from tests.test_first_launch_flow_qt import NOW, drain, facts  # noqa: E402
from tests.test_first_launch_journal_choice_qt import choose, seed_step  # noqa: E402

STAMP = "2026-10-20T10:00:00Z"
NAME = "SYNTHETIC <b>Escadron é & Ω</b>"


@pytest.fixture
def view(settings):
    app = QApplication.instance() or QApplication([])
    original = i18n.capture_interface()
    i18n.install("fr")
    cfg = replace(settings, seed_url="", offline_mode=True, jobs_enabled=False, update_check=False)
    session = welcome_qt.FirstLaunchSession(cfg)
    received = facts()
    received.squadron = identity.SquadronObservation("observed", NAME, STAMP)
    dialog = welcome_qt.FirstLaunchDialog(session, received, clock=lambda: NOW)
    session.dialog = dialog
    yield SimpleNamespace(app=app, session=session, dialog=dialog)
    if dialog._has_work():
        assert dialog._abort_before_engine()
    session.close()
    dialog.hide()
    dialog.deleteLater()
    app.processEvents()
    i18n.restore_interface(original)


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize(
    "state,stamp", [("observed", STAMP), ("observed", None), ("ended", STAMP), ("ended", None), ("unknown", None)]
)
def test_observed_ended_and_unknown_are_historical_plain_text(view, language, state, stamp):
    dialog = view.dialog
    name = NAME if state == "observed" else None
    dialog.facts.squadron = identity.SquadronObservation(state, name, stamp)
    i18n.install(language)
    dialog._retranslate()
    expected = {
        "fr": {
            "observed": f"Nom d'escadron relevé : {NAME}",
            "ended": "Fin d'appartenance à un escadron relevée",
            "unknown": "Nom d'escadron non reconnu",
        },
        "en": {
            "observed": f"Observed squadron name: {NAME}",
            "ended": "End of squadron membership recorded",
            "unknown": "Squadron name not recognised",
        },
    }
    assert dialog.squadron_observation.text() == expected[language][state]
    assert dialog.squadron_event_date.text() == (
        (
            "Date de l'événement : 20/10/2026 10:00:00 UTC"
            if language == "fr"
            else "Event date: 20 Oct 2026 10:00:00 UTC"
        )
        if stamp is not None
        else ("Date de l'événement inconnue" if language == "fr" else "Event date unknown")
    )
    assert dialog.squadron_scope.text() == (
        "Ce relevé peut être ancien. Il ne confirme pas ton appartenance actuelle à un escadron et n'indique pas ses avantages."
        if language == "fr"
        else "This observation may be old. It does not confirm your current squadron membership or identify the squadron's advantages."
    )
    assert dialog.faction_note.text() == (
        "Tu peux saisir le nom exact de la faction de ton escadron. Ce relevé ne la détermine pas. Après l'étape des données de départ, tu pourras compléter ce choix dans l'écran Réglages."
        if language == "fr"
        else "You can enter your squadron's exact faction name. This observation does not identify it. After the starter-data step, you can complete this choice on the Settings screen."
    )
    for label in (dialog.squadron_observation, dialog.squadron_event_date, dialog.squadron_scope, dialog.faction_note):
        assert label.textFormat() == Qt.TextFormat.PlainText
        assert label.focusPolicy() == Qt.FocusPolicy.NoFocus
    assert dialog.stack.count() == 5 and dialog.faction_edit.text() == ""
    assert not view.session.settings.db_path.exists()


@pytest.mark.parametrize(
    "payload",
    [
        None,
        {"state": "observed", "name": NAME},
        SimpleNamespace(state="observed", name=NAME),
        identity.SquadronObservation("foreign", NAME, STAMP),
        identity.SquadronObservation("observed", None, STAMP),
        identity.SquadronObservation("observed", "  ", STAMP),
        identity.SquadronObservation("observed", "x" * 1025, STAMP),
        identity.SquadronObservation("observed", "\ud800", STAMP),
        identity.SquadronObservation("ended", NAME, STAMP),
        identity.SquadronObservation("unknown", None, STAMP),
        identity.SquadronObservation("observed", NAME, "bad date"),
        identity.SquadronObservation("observed", NAME, 17),
    ],
)
def test_foreign_or_incoherent_payload_never_becomes_an_observed_name(view, payload):
    view.dialog.facts.squadron = payload
    view.dialog._retranslate()
    assert view.dialog.squadron_observation.text() == "Nom d'escadron non reconnu"
    assert view.dialog.squadron_event_date.text() == "Date de l'événement inconnue"


def test_old_facts_without_squadron_remain_valid_and_no_reader_repairs_them(view, monkeypatch):
    del view.dialog.facts.squadron
    monkeypatch.setattr(
        identity, "squadron_observation", lambda *_a, **_kw: pytest.fail("Projection acquired an observation")
    )
    view.dialog._retranslate()
    assert view.dialog.squadron_observation.text() == "Nom d'escadron non reconnu"


def test_received_english_date_survives_cold_catalogue_without_any_business_read(view, monkeypatch):
    dialog = view.dialog
    i18n.install("en")
    active = i18n.capture_interface()
    with monkeypatch.context() as guard:
        for module, name in (
            (i18n, "_catalogue"),
            (i18n, "lang"),
            (identity, "squadron_observation"),
            (identity, "commander_name"),
            (identity, "pledged_power"),
            (first_launch, "capture_context"),
            (first_launch, "read_startup_facts"),
            (first_launch, "read_selected_journal_facts"),
            (first_launch, "read_choice_snapshot"),
            (profile, "journal_dir_refusal"),
            (db, "connect"),
            (db, "connect_readonly"),
        ):
            guard.setattr(
                module, name, lambda *_a, **_kw: pytest.fail("Projection performed a business/catalogue read")
            )
        dialog._retranslate()
        view.app.processEvents()
    after = i18n.capture_interface()
    assert after.code == active.code == "en" and after.catalogue is active.catalogue
    assert dialog.squadron_event_date.text() == "Event date: 20 Oct 2026 10:00:00 UTC"


def write_squadron(folder, name, *, ended=False, malformed=False):
    folder.mkdir(exist_ok=True)
    rows = [
        {"event": "Commander", "FID": "SYNTHETIC-FID", "Name": "SYNTHETIC Pilot"},
        {"event": "LoadGame", "FID": "SYNTHETIC-FID", "Commander": "SYNTHETIC Pilot"},
        {"event": "Powerplay", "Power": "Aisling Duval"},
        {"event": "SquadronStartup", "SquadronName": name, "timestamp": STAMP},
    ]
    if ended:
        rows.append({"event": "LeftSquadron"})
    path = folder / "Journal.2026-10-24T16.00.00.01.log"
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + ("\n{broken\n" if malformed else "\n"),
        encoding="utf-8",
    )
    return path


@pytest.fixture
def folders(settings):
    app = QApplication.instance() or QApplication([])
    original = i18n.capture_interface()
    i18n.install("fr")
    cfg = replace(settings, seed_url="", power="", offline_mode=True, jobs_enabled=False, update_check=False)
    write_squadron(cfg.journal_dir, "SYNTHETIC A")
    folder_b = cfg.journal_dir.with_name("synthetic squadron B")
    write_squadron(folder_b, "SYNTHETIC B")
    session = welcome_qt.FirstLaunchSession(cfg)
    context = first_launch.capture_context(cfg, owner=id(session), serial=0)
    received = first_launch.read_startup_facts(cfg, context, stopped=lambda: False)
    dialog = welcome_qt.FirstLaunchDialog(session, received, clock=lambda: NOW)
    session.dialog = dialog
    dialog._next()
    assert dialog.stack.currentIndex() == dialog.GAME
    yield SimpleNamespace(app=app, session=session, dialog=dialog, entry=cfg, folder_b=folder_b)
    if dialog._has_work():
        assert dialog._abort_before_engine()
    session.close()
    dialog.hide()
    dialog.deleteLater()
    app.processEvents()
    i18n.restore_interface(original)


@pytest.mark.parametrize("kind", ["observed", "ended", "unknown"])
def test_real_selected_folder_receives_its_own_observation_and_refusal_retains_it(folders, monkeypatch, kind):
    dialog = folders.dialog
    assert "SYNTHETIC A" in dialog.squadron_observation.text()
    write_squadron(folders.folder_b, "SYNTHETIC B", ended=kind == "ended", malformed=kind == "unknown")
    before = next(folders.folder_b.glob("Journal.*.log")).read_bytes()
    dialog.faction_edit.setText("SYNTHETIC declared faction")
    choose(folders, monkeypatch)
    assert dialog.facts.squadron.state == kind
    expected = {
        "observed": "Nom d'escadron relevé : SYNTHETIC B",
        "ended": "Fin d'appartenance à un escadron relevée",
        "unknown": "Nom d'escadron non reconnu",
    }
    assert dialog.squadron_observation.text() == expected[kind]
    retained = dialog.facts
    missing = folders.folder_b.with_name("synthetic missing squadron folder")
    choose(folders, monkeypatch, missing)
    assert dialog.facts is retained and dialog._journal_refusal == "missing"
    assert dialog.squadron_observation.text() == expected[kind]
    assert dialog.faction_edit.text() == "SYNTHETIC declared faction"
    assert next(folders.folder_b.glob("Journal.*.log")).read_bytes() == before
    assert not folders.entry.db_path.exists()


def test_navigation_and_preview_keep_observation_form_and_seed_without_reacquisition(folders, monkeypatch):
    dialog = folders.dialog
    choose(folders, monkeypatch)
    seed_step(folders)
    owners = (
        dialog.facts,
        dialog._baseline,
        dialog.power_box,
        dialog.faction_edit,
        dialog.data_value,
        dialog.seed_page,
        dialog.choices_scroll,
    )
    dialog.faction_edit.setText("SYNTHETIC declared faction")
    with monkeypatch.context() as guard:
        for module, name in (
            (identity, "squadron_observation"),
            (identity, "commander_name"),
            (first_launch, "read_selected_journal_facts"),
            (first_launch, "read_startup_facts"),
            (db, "connect"),
            (db, "connect_readonly"),
            (seed, "offer_wanted"),
            (seed, "automatic_offer_status"),
        ):
            guard.setattr(module, name, lambda *_a, **_kw: pytest.fail("Compatible navigation acquired facts"))
        for expected in (dialog.ACTIVITIES, dialog.CHOICES, dialog.GAME, dialog.WELCOME):
            dialog._back()
            assert dialog.stack.currentIndex() == expected
        for code in ("en", "fr"):
            dialog._choose_language(dialog.language_box.findData(code))
        for expected in (dialog.GAME, dialog.CHOICES, dialog.ACTIVITIES, dialog.SEED):
            dialog._next()
            assert dialog.stack.currentIndex() == expected
    assert (
        dialog.facts,
        dialog._baseline,
        dialog.power_box,
        dialog.faction_edit,
        dialog.data_value,
        dialog.seed_page,
        dialog.choices_scroll,
    ) == owners
    assert dialog.faction_edit.text() == "SYNTHETIC declared faction"
    assert "SYNTHETIC B" in dialog.squadron_observation.text()


def test_long_name_remains_exact_and_faction_enter_reaches_seed_with_accessible_footer(view):
    dialog = view.dialog
    name = ("SYNTHETIC <&é Ω> " * 100)[:1024]
    dialog.facts.squadron = identity.SquadronObservation("observed", name, STAMP)
    dialog._retranslate()
    dialog.resize(944, 640)
    dialog.show()
    dialog._next()
    dialog._next()
    view.app.processEvents()
    assert dialog.stack.currentIndex() == dialog.CHOICES
    assert dialog.squadron_observation.text() == "Nom d'escadron relevé : " + name
    assert dialog.squadron_observation.wordWrap()
    assert dialog.choices_scroll.focusPolicy() == Qt.FocusPolicy.NoFocus
    assert dialog.rect().contains(dialog.next_button.mapTo(dialog, dialog.next_button.rect().center()))
    dialog.faction_edit.setFocus()
    view.app.processEvents()
    assert dialog.faction_edit.hasFocus()
    QTest.keyClick(dialog.faction_edit, Qt.Key.Key_Return)
    assert dialog.stack.currentIndex() == dialog.ACTIVITIES and not dialog._seed_checked
    QTest.keyClick(dialog, Qt.Key.Key_Return)
    drain(view.app, dialog)
    assert dialog.stack.currentIndex() == dialog.SEED and dialog._seed_ready
