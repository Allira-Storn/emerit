# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Exercise an inactive role draft, native keyboard and correlated write receipts."""

from __future__ import annotations

import threading
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QFont, QFontDatabase, QRawFont
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit import i18n, ship_roles, terms
from emerit.app import ship_roles_qt
from emerit.app.ship_roles_qt import ShipChoice, ShipRolesForm, VehicleChoice
from emerit.rules import METHODS

NOW = datetime(2026, 9, 14, 20, tzinfo=UTC)
KEY_A = ("invented-dataset", "invented-scope", 0, "first-acquisition")
KEY_B = ("invented-dataset", "invented-scope", 1, "second-acquisition")
REF = ship_roles.LoadoutReference(7, "Synthetic.log", 12, "2026-09-14T19:00:00Z", "a" * 64)
_APP = None


def _document(*, role=None):
    return ship_roles.RoleDocument(
        status="valid",
        roles=tuple(
            role if role is not None and key == role.role else ship_roles.RoleConfig(key)
            for key in ship_roles.ROLE_KEYS
        ),
        assignments=tuple((key, values[0]) for key, values in ship_roles.ASSIGNMENTS.items()),
    )


def _set(field, value):
    field.mode.setCurrentIndex(field.mode.findData("unknown" if value is None else "user"))
    if value is not None:
        if field.name == "pad":
            field.pad.setCurrentIndex(field.pad.findData(value))
        else:
            field.edit.setText(str(value))


@pytest.fixture
def native(monkeypatch):
    global _APP
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("QT_QPA_FONTDIR", "C:/Windows/Fonts")
    # The form has no clock; all observations are supplied before construction.
    assert NOW.isoformat() == "2026-09-14T20:00:00+00:00"
    assert (
        Path(ship_roles_qt.__file__).resolve()
        == Path(__file__).resolve().parents[1] / "src/emerit/app/ship_roles_qt.py"
    )
    _APP = QApplication.instance() or QApplication([])
    assert _APP.platformName() == "offscreen"
    if not _APP.property("emerit_role_test_fonts"):
        for name in ("segoeui.ttf", "segoeuib.ttf", "segoeuii.ttf", "segoeuiz.ttf", "seguisym.ttf"):
            face = Path("C:/Windows/Fonts") / name
            if face.is_file():
                assert QFontDatabase.addApplicationFont(str(face)) >= 0
        _APP.setProperty("emerit_role_test_fonts", True)
    _APP.setFont(QFont("Segoe UI", 9))
    raw_font = QRawFont.fromFont(_APP.font())
    assert raw_font.isValid() and all(raw_font.glyphIndexesForString("Rôles Équipement 0123456789"))
    i18n.install("fr")
    widgets = []

    def build(callback=None):
        widget = ShipRolesForm(callback or (lambda _document, _finish: None))
        widget.resize(700, 1400)
        widget.show()
        widgets.append(widget)
        _APP.processEvents()
        return widget

    yield _APP, build
    for widget in widgets:
        if shiboken6.isValid(widget):
            widget.close()
            widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    _APP.processEvents()
    assert all(not shiboken6.isValid(widget) for widget in widgets)
    i18n.install("fr")


def test_absent_document_opens_a_five_role_draft_without_writing(native):
    _app, build = native
    writes = []
    form = build(lambda *args: writes.append(args))
    assert not writes
    assert len(form.roles) == 5
    assert [key for key, role in form.roles.items() if role.isVisible()] == ["laser_mining"]
    assert form.roles["laser_mining"].choice.isVisible() and not form.roles["laser_mining"].advanced_body.isVisible()
    draft = form.values()
    assert draft.status == "valid" and len(draft.roles) == 5
    assert dict(draft.assignments)["rare_goods"] == "long_range_cargo"
    assert form._document.status == "absent"


def test_zero_explicit_unknown_and_automatic_are_three_distinct_choices(native):
    _app, build = native
    form = build()
    field = form.roles["bulk_cargo"].fields["capacity"]
    _set(field, 0)
    assert dict(form.values().roles[2].overrides)["capacity"].value == 0
    _set(field, None)
    assert "capacity" in dict(form.values().roles[2].overrides)
    assert dict(form.values().roles[2].overrides)["capacity"].value is None
    field.mode.setCurrentIndex(field.mode.findData("automatic"))
    assert "capacity" not in dict(form.values().roles[2].overrides)


def test_unedited_legacy_and_other_method_equipment_values_are_preserved(native):
    _app, build = native
    capacity = ship_roles.EvidenceValue(192, "legacy", "t", NOW.isoformat(), "previous-setting")
    methods = ship_roles.EvidenceValue(METHODS, "user")
    original = ship_roles.RoleConfig(
        "laser_mining",
        overrides=(
            ("capacity", capacity),
            ("methods", methods),
            ("tools", ship_roles.EvidenceValue("synthetic-tools", "user")),
            ("vehicle", ship_roles.EvidenceValue("synthetic-vehicle", "user")),
            ("fuel", ship_roles.EvidenceValue(None, "user")),
        ),
    )
    form = build()
    form.load(_document(role=original))
    assert dict(form.values().roles[0].overrides) == dict(original.overrides)
    _set(form.roles["laser_mining"].fields["capacity"], 256)
    changed = dict(form.values().roles[0].overrides)
    assert changed["capacity"].value == 256 and changed["capacity"].origin == "user"
    assert {key: value for key, value in changed.items() if key != "capacity"} == {
        key: value for key, value in original.overrides if key != "capacity"
    }


def test_keyboard_opens_only_one_role_and_cancel_discards_its_draft(native):
    app, build = native
    form = build()
    cancelled = []
    form.cancelled.connect(lambda: cancelled.append(True))
    form.buttons["bulk_cargo"].setFocus()
    QTest.keyClick(form.buttons["bulk_cargo"], Qt.Key.Key_Space)
    app.processEvents()
    assert form.roles["bulk_cargo"].isVisible()
    _set(form.roles["bulk_cargo"].fields["capacity"], 123)
    QTest.keyClick(form.buttons["medium_cargo"], Qt.Key.Key_Space)
    assert form.roles["medium_cargo"].isVisible() and not form.roles["bulk_cargo"].isVisible()
    assert dict(form.values().roles[2].overrides)["capacity"].value == 123
    QTest.keyClick(form, Qt.Key.Key_Escape)
    assert cancelled == [True] and form.values().roles[2].overrides == ()


@pytest.mark.parametrize("raw", ["{", '{"version":99,"roles":{},"assignments":{}}'])
def test_unreadable_raw_is_preserved_and_cannot_be_replaced_by_apply(native, raw):
    _app, build = native
    writes = []
    form = build(lambda *args: writes.append(args))
    document = ship_roles.parse_roles(raw)
    form.load(document)
    form.apply()
    assert form._document.raw == raw and not writes
    assert not form.apply_button.isEnabled() and not form.body.isVisible()
    assert "n'est pas remplacé" in form.message.text()
    with pytest.raises(ValueError, match="document_unreadable"):
        form.values()


def test_structurally_invalid_valid_document_is_not_filled_with_defaults(native):
    _app, build = native
    form = build()
    document = ship_roles.RoleDocument(raw="untouched", status="valid", roles=())
    form.load(document)
    assert form._document is document and not form.apply_button.isEnabled()


def test_same_model_choices_keep_native_identities_and_pinned_reference(native):
    _app, build = native
    form = build()
    original = ship_roles.RoleConfig("medium_cargo", "pinned", KEY_A, REF)
    replayed = replace(REF, event_id=27)
    form.load(
        _document(role=original),
        choices=(ShipChoice(KEY_A, "Synthetic Python A", replayed), ShipChoice(KEY_B, "Synthetic Python B", REF)),
    )
    role = form.roles["medium_cargo"]
    assert "introuvable" not in role.choice.currentText()
    selected = form.values().roles[3]
    assert selected.ship_key == KEY_A and selected.loadout_reference.source_key == REF.source_key
    role.mode.setCurrentIndex(role.mode.findData("follow_latest"))
    role.choice.setCurrentIndex(2)
    selected = form.values().roles[3]
    assert selected.ship_key == KEY_B and selected.loadout_reference is None


def test_missing_selected_reference_does_not_choose_another_ship(native):
    _app, build = native
    original = ship_roles.RoleConfig("bulk_cargo", "pinned", KEY_B, REF)
    form = build()
    form.load(_document(role=original), choices=(ShipChoice(KEY_A, "Other ship", REF),))
    assert "introuvable" in form.roles["bulk_cargo"].choice.currentText()
    assert form.values().roles[2].ship_key == KEY_B


def test_changed_identity_does_not_borrow_the_former_observed_capacity(native):
    _app, build = native
    config = ship_roles.RoleConfig("bulk_cargo", "follow_latest", KEY_A)
    resolved = ship_roles.resolve_role(
        config,
        (
            ship_roles.ShipObservation(
                KEY_A,
                REF,
                (
                    ("capacity", ship_roles.EvidenceValue(200, "observed", at=REF.timestamp)),
                    ("reserves", ship_roles.EvidenceValue(10, "observed", at=REF.timestamp)),
                ),
            ),
        ),
    )
    form = build()
    form.load(
        _document(role=config),
        choices=(ShipChoice(KEY_A, "A", REF), ShipChoice(KEY_B, "B", REF)),
        resolved={"bulk_cargo": resolved},
    )
    role = form.roles["bulk_cargo"]
    assert "190" in role.useful.text() and "200" in role.fields["capacity"].source.text()
    role.choice.setCurrentIndex(2)
    assert "190" not in role.useful.text() and "200" not in role.fields["capacity"].source.text()
    assert "inconnu" in role.fields["capacity"].source.text()


def test_cargo_assignments_are_explicit_and_do_not_reassign_rare_advice(native):
    app, build = native
    form = build()
    form.assignments_button.setFocus()
    QTest.keyClick(form.assignments_button, Qt.Key.Key_Space)
    assert form.assignments_body.isVisible()
    for box in form.assignment_boxes.values():
        box.setFocus()
        QTest.keyClick(box, Qt.Key.Key_End)
    app.processEvents()
    assignments = dict(form.values().assignments)
    assert assignments["power_transport"] == assignments["flood"] == "medium_cargo"
    assert assignments["rare_goods"] == "medium_cargo"


def test_pending_failure_and_retry_commit_keep_the_draft_and_ignore_old_callbacks(native):
    _app, build = native
    writes, accepted = [], []
    form = build(lambda document, finish: writes.append((document, finish)))
    form.applied.connect(accepted.append)
    _set(form.roles["bulk_cargo"].fields["capacity"], 96)
    form.apply()
    assert len(writes) == 1 and not accepted
    assert form._document.status == "absent" and "en cours" in form.message.text()
    assert not form.cancel_button.isEnabled() and not form.load(_document())
    writes[0][1](False, "Synthetic failure")
    assert form.message.text() == "Synthetic failure" and form._document.status == "absent"
    assert dict(form.values().roles[2].overrides)["capacity"].value == 96
    form.apply()
    writes[0][1](True, None)
    assert not accepted and form._pending
    writes[1][1](True, None)
    writes[1][1](True, None)
    assert len(accepted) == 1 and form._document == writes[1][0]
    assert "enregistrés" in form.message.text()


def test_worker_receipt_is_applied_only_on_the_gui_thread(native):
    app, build = native
    callbacks, threads = [], []
    form = build(lambda _document, finish: callbacks.append(finish))
    gui_thread = threading.get_ident()
    form.applied.connect(lambda _document: threads.append(threading.get_ident()))
    form.apply()
    worker = threading.Thread(target=lambda: callbacks[0](True, None))
    worker.start()
    worker.join(timeout=2)
    assert not worker.is_alive() and not threads
    app.processEvents()
    assert threads == [gui_thread]


@pytest.mark.parametrize("value", ["", "nan", "inf", "-1", "12.5"])
def test_invalid_capacity_never_submits_and_keeps_the_input(native, value):
    _app, build = native
    writes = []
    form = build(lambda *args: writes.append(args))
    field = form.roles["bulk_cargo"].fields["capacity"]
    field.mode.setCurrentIndex(field.mode.findData("user"))
    field.edit.setText(value)
    form.apply()
    assert not writes and field.edit.text() == value
    assert "Vérifie" in form.message.text() and form.roles["bulk_cargo"].isVisible()


def test_reserves_over_capacity_are_not_silently_clamped(native):
    _app, build = native
    writes = []
    form = build(lambda *args: writes.append(args))
    role = form.roles["bulk_cargo"]
    _set(role.fields["capacity"], 32)
    _set(role.fields["reserves"], 40)
    form.apply()
    assert not writes and role.fields["reserves"].edit.text() == "40"
    assert "réservées" in form.message.text()


def test_a_receipt_after_owned_widget_destruction_is_harmless(native):
    app, build = native
    callbacks = []
    form = build(lambda _document, finish: callbacks.append(finish))
    form.apply()
    form.close()
    form.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    assert not shiboken6.isValid(form)
    callbacks[0](True, None)


def test_missing_pinned_equipment_opens_the_correct_role_without_submitting(native):
    _app, build = native
    writes = []
    form = build(lambda *args: writes.append(args))
    role = form.roles["medium_cargo"]
    role.mode.setCurrentIndex(role.mode.findData("pinned"))
    form.apply()
    assert not writes and role.isVisible() and "Vérifie" in form.message.text()
    assert role.choice.hasFocus()


def test_unchanged_declared_provenance_keeps_its_date_and_plain_text(native):
    _app, build = native
    original = ship_roles.RoleConfig(
        "bulk_cargo", "custom", overrides=(("capacity", ship_roles.EvidenceValue(64, "user", "t", REF.timestamp)),)
    )
    form = build()
    form.load(_document(role=original))
    source = form.roles["bulk_cargo"].fields["capacity"].source
    assert "19:00:00 UTC" in source.text() and source.textFormat() == Qt.TextFormat.PlainText
    assert dict(form.values().roles[2].overrides)["capacity"] == original.overrides[0][1]


def test_long_native_names_remain_complete_without_forcing_a_wider_form(native):
    app, build = native
    config = ship_roles.RoleConfig("bulk_cargo", "follow_latest", KEY_A)
    name = "<b>Synthetic name</b> " + "long received name " * 10
    form = build()
    form.load(_document(role=config), choices=(ShipChoice(KEY_A, name, REF),))
    form.open_role("bulk_cargo")
    form.resize(700, 2000)
    app.processEvents()
    assert form.width() <= 760 and name in form.summaries["bulk_cargo"].text()
    assert form.summaries["bulk_cargo"].textFormat() == Qt.TextFormat.PlainText
    assert form.roles["bulk_cargo"].choice.geometry().right() <= form.roles["bulk_cargo"].width()


def test_current_override_is_not_relabelled_as_its_automatic_fallback(native):
    _app, build = native
    config = ship_roles.RoleConfig(
        "bulk_cargo", "custom", overrides=(("capacity", ship_roles.EvidenceValue(64, "user")),)
    )
    resolved = ship_roles.resolve_role(config)
    form = build()
    form.load(_document(role=config), resolved={"bulk_cargo": resolved})
    field = form.roles["bulk_cargo"].fields["capacity"]
    field.mode.setCurrentIndex(field.mode.findData("automatic"))
    assert "64" not in field.source.text() and "inconnu" in field.source.text()
    assert "capacity" not in dict(form.values().roles[2].overrides)


def test_a_fresh_receipt_does_not_replace_an_open_draft(native):
    _app, build = native
    form = build()
    original = _document()
    form.load(original)
    field = form.roles["bulk_cargo"].fields["capacity"]
    _set(field, 96)
    replacement = _document(role=ship_roles.RoleConfig("bulk_cargo", "custom"))
    assert not form.load(replacement, choices=(ShipChoice(KEY_B, "New received ship", REF),))
    assert field.edit.text() == "96" and form._document is original
    assert "modifications sont conservées" in form.message.text()
    form.cancel()
    assert form.load(replacement) and form.values().roles[2].mode == "custom"


@pytest.mark.parametrize("key", ["laser_mining", "planetary_mining"])
def test_all_five_methods_can_be_declared_and_known_empty_is_not_unknown(native, key):
    app, build = native
    form = build()
    form.open_role(key)
    role = form.roles[key]
    role.advanced.click()
    field = role.fields["methods"]
    assert tuple(field.boxes) == METHODS
    field.mode.setCurrentIndex(field.mode.findData("user"))
    for box in field.boxes.values():
        box.setFocus()
        QTest.keyClick(box, Qt.Key.Key_Space)
    app.processEvents()
    selected = next(item for item in form.values().roles if item.role == key)
    assert dict(selected.overrides)["methods"].value == METHODS
    field.mode.setFocus()
    QTest.keyClick(field.mode, Qt.Key.Key_End)
    selected = next(item for item in form.values().roles if item.role == key)
    assert dict(selected.overrides)["methods"].value is None
    field.mode.setCurrentIndex(field.mode.findData("user"))
    for box in field.boxes.values():
        box.setChecked(False)
    selected = next(item for item in form.values().roles if item.role == key)
    assert dict(selected.overrides)["methods"].value == () and field.empty_notice.isVisible()
    field.mode.setCurrentIndex(field.mode.findData("automatic"))
    selected = next(item for item in form.values().roles if item.role == key)
    assert "methods" not in dict(selected.overrides)


def test_planetary_vehicle_comes_only_from_host_choices_and_keeps_its_label_qualification(native):
    _app, build = native
    form = build()
    form.load(_document(), vehicle_choices=(VehicleChoice("synthetic_vehicle", "Véhicule inventé"),))
    form.open_role("planetary_mining")
    field = form.roles["planetary_mining"].fields["vehicle"]
    assert field.combo.currentData() is None
    field.mode.setCurrentIndex(field.mode.findData("user"))
    field.combo.setFocus()
    QTest.keyClick(field.combo, Qt.Key.Key_End)
    selected = form.values().roles[1]
    assert dict(selected.overrides)["vehicle"].value == "synthetic_vehicle"
    assert field.combo.currentText() == "Véhicule inventé" and "Emerit" in field.notice.text()
    assert "vehicle" not in form.roles["laser_mining"].fields
    assert "vehicle" not in form.roles["medium_cargo"].fields
    field.mode.setCurrentIndex(field.mode.findData("unknown"))
    assert dict(form.values().roles[1].overrides)["vehicle"].value is None


def test_a_vehicle_no_longer_proposed_keeps_its_raw_choice_without_a_replacement(native):
    _app, build = native
    original = ship_roles.EvidenceValue("previous_vehicle", "user", at=REF.timestamp)
    config = ship_roles.RoleConfig("planetary_mining", "custom", overrides=(("vehicle", original),))
    form = build()
    form.load(_document(role=config), vehicle_choices=(VehicleChoice("other_vehicle", "Autre choix"),))
    field = form.roles["planetary_mining"].fields["vehicle"]
    assert field.combo.currentData() == "previous_vehicle"
    assert field.combo.currentText() == "Véhicule déclaré non proposé"
    assert "previous_vehicle" not in field.source.text()
    assert dict(form.values().roles[1].overrides)["vehicle"] == original


def test_no_vehicle_choices_allows_unknown_without_inventing_a_default_vehicle(native):
    _app, build = native
    form = build()
    field = form.roles["planetary_mining"].fields["vehicle"]
    assert field.combo.count() == 1 and "Aucun véhicule" in field.notice.text()
    field.mode.setCurrentIndex(field.mode.findData("unknown"))
    assert dict(form.values().roles[1].overrides)["vehicle"].value is None


def test_relabelling_received_choices_and_terms_keeps_the_open_draft(native):
    _app, build = native
    form = build()
    form.load(_document(), vehicle_choices=(VehicleChoice("synthetic", "Nom Emerit"),))
    role = form.roles["planetary_mining"]
    field = role.fields["vehicle"]
    field.mode.setCurrentIndex(field.mode.findData("user"))
    field.combo.setCurrentIndex(1)
    _set(role.fields["capacity"], 0)
    before = form.values()
    terms.install("en")
    form.relabel(vehicle_choices=(VehicleChoice("synthetic", "Received new name", client_term=True),))
    assert form.values() == before and form._dirty
    assert field.combo.currentText() == "Received new name" and not field.notice.text()
    assert form.assignment_labels["flood"].text() == terms.term("activity", "flood_markets")


@pytest.mark.parametrize(
    "choices",
    [
        (VehicleChoice("same", "A"), VehicleChoice("same", "B")),
        tuple(VehicleChoice(str(index), "Invented") for index in range(101)),
    ],
    ids=["duplicate", "over-budget"],
)
def test_bad_vehicle_choices_refuse_without_changing_the_form(native, choices):
    _app, build = native
    form = build()
    before = form._document
    with pytest.raises(ValueError, match="vehicle_choice"):
        form.load(_document(), vehicle_choices=choices)
    assert form._document is before


def test_automatic_preview_restores_the_same_native_value_and_source_without_reading(native):
    _app, build = native
    override = ship_roles.EvidenceValue(32, "user", "t")
    config = ship_roles.RoleConfig("laser_mining", "pinned", KEY_A, REF, (("capacity", override),))
    effective = ship_roles.ResolvedRole(
        "laser_mining", "pinned", KEY_A, REF, (("capacity", override),), (), "effective"
    )
    observed = ship_roles.EvidenceValue(72, "observed", "t", REF.timestamp, "Loadout", REF)
    automatic = replace(effective, fields=(("capacity", observed),), fingerprint="preview-only")
    form = build()
    assert form.load(
        _document(role=config),
        choices=(ShipChoice(KEY_A, "Native A", REF),),
        resolved={"laser_mining": effective},
        automatic={"laser_mining": automatic},
    )
    role = form.roles["laser_mining"]
    capacity = role.fields["capacity"]
    assert "72" in capacity.source.text() and "observé le" in capacity.source.text()
    capacity.mode.setCurrentIndex(capacity.mode.findData("automatic"))
    assert capacity.effective() == 72 and capacity.value() is None
    assert "32" not in capacity.source.text() and "72" in capacity.source.text()
    role.mode.setCurrentIndex(role.mode.findData("follow_latest"))
    assert capacity.effective() is None and "72" not in capacity.source.text()


def test_a_foreign_automatic_preview_does_not_replace_a_declared_value(native):
    _app, build = native
    override = ship_roles.EvidenceValue(32, "user", "t")
    config = ship_roles.RoleConfig("laser_mining", "pinned", KEY_A, REF, (("capacity", override),))
    effective = ship_roles.ResolvedRole(
        "laser_mining", "pinned", KEY_A, REF, (("capacity", override),), (), "effective"
    )
    other = replace(
        effective, ship_key=KEY_B, fields=(("capacity", ship_roles.EvidenceValue(999, "observed", "t", REF.timestamp)),)
    )
    form = build()
    assert form.load(
        _document(role=config),
        choices=(ShipChoice(KEY_A, "Native A", REF),),
        resolved={"laser_mining": effective},
        automatic={"laser_mining": other},
    )
    field = form.roles["laser_mining"].fields["capacity"]
    assert field.effective() == 32 and "999" not in field.source.text()
    field.mode.setCurrentIndex(field.mode.findData("automatic"))
    assert field.effective() is None


def test_an_exact_received_pin_outside_the_latest_choices_keeps_its_own_observation(native):
    _app, build = native
    latest = replace(REF, event_id=12, line_no=18, timestamp="2026-09-14T19:30:00Z", sha256="b" * 64)
    config = ship_roles.RoleConfig("laser_mining", "pinned", KEY_A, REF)
    observed = ship_roles.EvidenceValue(72, "observed", "t", REF.timestamp, "Loadout", REF)
    resolved = ship_roles.ResolvedRole(
        "laser_mining", "pinned", KEY_A, REF, (("capacity", observed),), (), "received-A"
    )
    form = build()
    assert form.load(
        _document(role=config),
        choices=(ShipChoice(KEY_A, "Same native hull", latest),),
        resolved={"laser_mining": resolved},
        automatic={"laser_mining": resolved},
    )
    role = form.roles["laser_mining"]
    assert role.choice.currentData() == "received_pin" and "19:00:00 UTC" in role.choice.currentText()
    assert "19:30:00 UTC" not in role.choice.currentText()
    assert "n'est pas reçue" not in role.reference.text() and "introuvable" not in role.choice.currentText()
    assert "Équipement conservé du" in role.reference.text()
    assert role.fields["capacity"].effective() == 72 and "observé le" in role.fields["capacity"].source.text()
    unchanged = next(item for item in form.values().roles if item.role == "laser_mining")
    assert unchanged == config
    # Selecting B is a new draft reference; it cannot borrow the received A fields.
    role.choice.setCurrentIndex(role.choice.findData(0))
    changed = next(item for item in form.values().roles if item.role == "laser_mining")
    assert changed.loadout_reference == latest and role.fields["capacity"].effective() is None


@pytest.mark.parametrize("refusal", ["configuration_unavailable", "foreign_source"])
def test_a_truly_refused_pin_does_not_adopt_the_latest_equipment_or_a_false_receipt(native, refusal):
    _app, build = native
    latest = replace(REF, event_id=12, line_no=18, timestamp="2026-09-14T19:30:00Z", sha256="b" * 64)
    config = ship_roles.RoleConfig("laser_mining", "pinned", KEY_A, REF)
    resolved = ship_roles.ResolvedRole(
        "laser_mining",
        "pinned",
        KEY_A,
        latest if refusal == "foreign_source" else REF,
        (),
        ("configuration_unavailable",) if refusal != "foreign_source" else (),
        "refused",
    )
    form = build()
    assert form.load(
        _document(role=config),
        choices=(ShipChoice(KEY_A, "Same native hull", latest),),
        resolved={"laser_mining": resolved},
        automatic={"laser_mining": resolved},
    )
    role = form.roles["laser_mining"]
    assert role.choice.currentData() == "unavailable" and "introuvable" in role.choice.currentText()
    assert "n'est pas reçue" in role.reference.text()
    assert next(item for item in form.values().roles if item.role == "laser_mining") == config
    assert role.fields["capacity"].effective() is None


def test_a_received_selected_pin_uses_only_the_existing_extra_slot_at_the_choice_bound(native):
    _app, build = native
    config = ship_roles.RoleConfig("laser_mining", "pinned", KEY_A, REF)
    resolved = ship_roles.ResolvedRole("laser_mining", "pinned", KEY_A, REF, (), (), "received-A")
    choices = tuple(
        ShipChoice((KEY_A[0], KEY_A[1], index + 1, KEY_A[3]), f"Synthetic hull {index}", None)
        for index in range(ship_roles_qt.MAX_CHOICES)
    )
    form = build()
    assert form.load(_document(role=config), choices=choices, resolved={"laser_mining": resolved})
    role = form.roles["laser_mining"]
    assert len(role._choices) == ship_roles_qt.MAX_CHOICES and form._choices == choices
    assert role.choice.count() == ship_roles_qt.MAX_CHOICES + 2
    assert role.choice.currentData() == "received_pin"
    assert "Équipement conservé du" in role.reference.text()
