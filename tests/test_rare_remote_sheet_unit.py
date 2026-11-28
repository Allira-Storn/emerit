# SPDX-License-Identifier: GPL-3.0-or-later
"""RAM-only admission of a remote reading into the system sheet."""

from types import SimpleNamespace

from emerit.app.system_sheet import SystemSheet
from tests.test_rare_remote_controller_qt_20261107 import _stamp
from tests.test_rare_remote_present import remote_evaluation


def sheet():
    stamp = _stamp()
    renders = []
    value = SimpleNamespace(
        _remote_rare=None,
        _remote_rare_error=None,
        _scenario_synthesis=object(),
        _rare_activity_display_state=None,
        _current_rare_activity_display=lambda: None,
        _fleet_snapshot=None,
        _document_navigation=5,
        guide_address=3,
        engine=SimpleNamespace(rare_plan_source="session", rare_circuit_context_stamp=stamp),
        main=SimpleNamespace(_market_selection_stamp="selection-1"),
        rare_circuit=SimpleNamespace(_navigation=lambda: (False, (3, "Start"), None)),
        _render_scenarios=lambda **kwargs: renders.append(kwargs),
        _sync_scenario_bar=lambda: None,
    )
    return value, stamp, renders


def test_receipt_is_bound_to_departure_ship_and_market_selection():
    value, stamp, renders = sheet()
    packet = remote_evaluation()["automatic"]["remote"]
    SystemSheet.receive_remote_rare(value, packet, 3, stamp)
    assert value._remote_rare is not None and len(renders) == 1
    value.engine.rare_circuit_context_stamp = _stamp(ship="different")
    SystemSheet.receive_remote_rare(value, packet, 3, stamp)
    assert len(renders) == 1
    SystemSheet.receive_remote_rare(value, None, 3, value.engine.rare_circuit_context_stamp)
    assert value._remote_rare is None and len(renders) == 2


def test_failed_read_does_not_discard_previous_remote_advice():
    value, stamp, renders = sheet()
    packet = remote_evaluation()["automatic"]["remote"]
    SystemSheet.receive_remote_rare(value, packet, 3, stamp)
    previous = value._remote_rare
    SystemSheet.remote_rare_failed(value, "remote_deadline", 3, stamp)
    assert value._remote_rare == previous and value._remote_rare_error[1] == "remote_deadline"
    assert len(renders) == 2
    SystemSheet.receive_remote_rare(value, None, 3, stamp)
    assert value._remote_rare is None and value._remote_rare_error is None


def test_remote_success_does_not_clear_an_independent_guide_failure():
    value, stamp, _renders = sheet()
    packet = remote_evaluation()["automatic"]["remote"]
    value._rare_activity_display_state = "failed"
    SystemSheet.remote_rare_failed(value, "remote_deadline", 3, stamp)
    SystemSheet.receive_remote_rare(value, packet, 3, stamp)
    assert value._rare_activity_display_state == "failed"
