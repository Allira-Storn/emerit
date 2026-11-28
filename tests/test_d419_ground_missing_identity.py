"""Proposed synthetic tests for current ground reads and removed identities."""

from types import SimpleNamespace

import pytest

from emerit import i18n
from emerit.app import ground_qt
from emerit.storage import db, repo
from tests import test_ground_read_lane_qt as ground_lane_cases
from tests.test_d419_ground_context_sync_qt import _open_existing, _spots
from tests.test_ground_read_lane_qt import wait

lane = ground_lane_cases.lane


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("state", ["revoked", "pending", "failed", "stale_command"])
@pytest.mark.parametrize("identities_present", [False, True])
def test_non_current_read_never_infers_absence(language, state, identities_present, monkeypatch):
    previous = i18n.current()
    i18n.install(language)
    try:
        messages = []
        spot, deposit = SimpleNamespace(id=1), SimpleNamespace(id=2)

        def unexpected(*_args, **_kwargs):
            raise AssertionError("A non-current read must not inspect identities or access a database")

        monkeypatch.setattr(db, "connect", unexpected)
        monkeypatch.setattr(db, "connect_readonly", unexpected)
        owner = SimpleNamespace(
            _form_authority_revoked=state == "revoked",
            _read_pending=state == "pending",
            _read_status="error" if state == "failed" else "ready",
            _command_capture=lambda: ("synthetic",),
            _command_current=lambda _capture: state != "stale_command",
            _spots=unexpected,
            _noted=unexpected,
            _say=messages.append,
            deposit_home={"spot": spot} if identities_present else None,
            editing=spot if identities_present else None,
            editing_deposit=deposit if identities_present else None,
            address=42,
            body="Synthetic 1",
            system_name="Synthetic",
        )
        assert ground_qt.GroundPanel._form_context_current(owner) is False
        expected = ground_qt.RESELECT_ROW_WORDS if state == "revoked" else ground_qt.READ_OLD_WORDS
        assert messages == [i18n.tr(expected).format("Synthetic")]
    finally:
        i18n.install(previous)


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("missing", ["spot", "deposit", "both", "none"])
def test_current_read_distinguishes_missing_identity(language, missing, monkeypatch):
    previous = i18n.current()
    i18n.install(language)
    try:
        messages = []
        spot, deposit = SimpleNamespace(id=1), SimpleNamespace(id=2)

        def unexpected(*_args, **_kwargs):
            raise AssertionError("Current-read inspection must not open a database")

        monkeypatch.setattr(db, "connect", unexpected)
        monkeypatch.setattr(db, "connect_readonly", unexpected)
        owner = SimpleNamespace(
            _form_authority_revoked=False,
            _read_pending=False,
            _read_status="ready",
            _command_capture=lambda: ("synthetic",),
            _command_current=lambda _capture: True,
            _spots=lambda _body: [] if missing in {"spot", "both"} else [spot],
            _noted=lambda _body: [] if missing in {"deposit", "both"} else [deposit],
            _say=messages.append,
            deposit_home={"spot": spot},
            editing=spot,
            editing_deposit=deposit,
            address=42,
            body="Synthetic 1",
            system_name="Synthetic",
        )
        accepted = ground_qt.GroundPanel._form_context_current(owner)
        assert accepted is (missing == "none")
        words = {
            "fr": {
                "deposit": "Ce gisement ne figure pas dans les derniers relevés reçus pour ce corps.",
                "spot": "Cet emplacement ne figure pas dans les derniers relevés reçus pour ce corps.",
            },
            "en": {
                "deposit": "This deposit is not listed in the latest observations received for this body.",
                "spot": "This mining location is not listed in the latest observations received for this body.",
            },
        }
        kind = "deposit" if missing in {"deposit", "both"} else "spot"
        assert messages == ([] if missing == "none" else [words[language][kind]])
    finally:
        i18n.install(previous)


def test_deletion_after_validation_is_still_refused_in_writer_and_keeps_draft(lane, monkeypatch):
    panel, engine = lane.panel, lane.engine
    _open_existing(panel)
    panel.note.setText("synthetic draft preserved across writer race")
    target_id = panel.editing.id
    original = engine.save_ground_spot
    attempted = []

    def remove_then_write(*args, **kwargs):
        attempted.append(args[2])
        conn = db.connect(engine.settings.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            repo.delete_ground_spot(conn, target_id)
            conn.commit()
        finally:
            conn.close()
        return original(*args, **kwargs)

    monkeypatch.setattr(engine, "save_ground_spot", remove_then_write)
    panel.save()
    assert attempted == [target_id]
    assert engine.flush_writes(5)
    assert wait(lambda: not panel._pending_form)
    assert _spots(lane) == []
    assert panel.note.text() == "synthetic draft preserved across writer race" and panel.form_toggle.isChecked()
    assert i18n.tr("Cet emplacement n'existe plus sur ce corps.") in panel.message.text()
