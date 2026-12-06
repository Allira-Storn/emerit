# SPDX-License-Identifier: GPL-3.0-or-later
"""The UI diagnostic records only fixed, bounded view families."""

from datetime import datetime
from types import SimpleNamespace

import pytest

from emerit import collector
from emerit.app import engine as engine_module
from emerit.app import live, qt
from emerit.app.engine import AppEngine
from emerit.collector import prepare_database
from emerit.storage import repo
from tests.test_candidates import NOW
from tests.test_fit import qapp  # noqa: F401


class Frozen(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)


@pytest.mark.parametrize(
    ("kind", "family"),
    [
        ("view:choices", "choices"),
        ("view:system_names", "system_names"),
        ("view:committed_merits", "context"),
        ("view:context", "context"),
        ("view:guide", "guide"),
        ("view:consulted:guide", "guide"),
        ("view:here", "sheet"),
        ("view:consulted:fleet", "sheet"),
        ("view:rare_sellers:here", "rare"),
        ("view:consulted:rare_circuit", "rare"),
        ("view:markets_selection", "markets"),
        ("view:consulted:markets", "markets"),
        ("view:strategy_activity", "strategy"),
        ("view:sessions", "strategy"),
        ("view:bgs-goal:secret-sentinel", "other"),
        ("view:" + "secret-sentinel" * 20, "other"),
    ],
)
def test_view_families_are_fixed_and_payload_is_not_inspected(kind, family, caplog):
    class Poison:
        def __repr__(self):
            raise AssertionError("payload inspected")

        __str__ = __repr__

    clock = iter([0.0, 6.0])
    owner = SimpleNamespace(_ui_work=qt._UIWork(lambda: next(clock)))
    payload = Poison()

    @qt._observe_ui_work("engine_event")
    def callback(_owner, _kind, value):
        return value

    assert callback(owner, kind, payload) is payload
    assert len(caplog.records) == 1
    message = caplog.records[0].getMessage()
    assert "view_other=1/6000/6000" in message
    assert f"{family}=1/6000/6000" in message.split()
    assert "secret-sentinel" not in message and "Poison" not in message


def test_family_window_reset_and_unrounded_totals(caplog):
    state = qt._UIWork()
    state.record("view_other", 0.0, 0.101, "choices")
    state.record("view_other", 0.2, 0.303, "choices")
    state.record("view_other", 0.4, 0.509, "guide")
    assert sum(bucket[0] for bucket in state.families.values()) == state.values["view_other"][0]
    assert sum(bucket[1] for bucket in state.families.values()) == pytest.approx(
        state.values["view_other"][1], abs=1e-12
    )
    assert max(bucket[2] for bucket in state.families.values()) == state.values["view_other"][2]
    state.record("frame", 5.1, 5.11)
    assert not caplog.records
    assert all(bucket == [0, 0.0, 0.0] for bucket in state.families.values())
    state.record("view_other", 6.0, 6.3, "unknown")
    state.record("frame", 11.0, 11.01)
    assert len(caplog.records) == 1
    assert "other=1/300/300" in caplog.records[0].getMessage().split()


def test_tables_and_non_strings_do_not_enter_a_view_family(caplog):
    clock = iter([0.0, 0.3, 0.4, 0.7, 5.0, 5.01])
    owner = SimpleNamespace(_ui_work=qt._UIWork(lambda: next(clock)))

    @qt._observe_ui_work("engine_event")
    def callback(_owner, kind):
        return kind

    marker = object()
    assert callback(owner, "view:table") == "view:table"
    assert callback(owner, marker) is marker
    assert callback(owner, "view:table_first_paint") == "view:table_first_paint"
    message = caplog.records[0].getMessage()
    assert "view_table=2/310/300" in message and "engine_event=1/300/300" in message
    assert all(f"{family}=0/0/0" in message.split() for family in qt._VIEW_FAMILY_NAMES)


def test_classification_failure_cannot_change_the_callback(monkeypatch, caplog):
    class BrokenMap:
        def get(self, *_args):
            raise RuntimeError("synthetic classifier failure")

    monkeypatch.setattr(qt, "_VIEW_FAMILIES", BrokenMap())
    clock = iter([0.0, 6.0])
    owner = SimpleNamespace(_ui_work=qt._UIWork(lambda: next(clock)))
    result = object()

    @qt._observe_ui_work("engine_event")
    def callback(_owner, _kind):
        return result

    assert callback(owner, "view:choices") is result
    assert "other=1/6000/6000" in caplog.records[0].getMessage().split()


def test_all_declared_view_names_have_the_documented_family():
    expected = {
        "choices": ("choices",),
        "system_names": ("system_names",),
        "context": ("context", "committed_merits"),
        "guide": ("guide", "consulted:guide", "side:guide"),
        "sheet": tuple(
            prefix + name
            for prefix in ("", "consulted:", "side:")
            for name in (
                "guide_origin",
                "here",
                "here_gauge",
                "here_focus",
                "fleet",
                "combat",
                "bgs_consignes",
                "here_powerplay",
                "physical_rigs",
            )
        ),
        "rare": (
            "rare_circuit",
            "consulted:rare_circuit",
            "side:rare_circuit",
            "rare_history_draft",
            "consulted:rare_history_draft",
            "side:rare_history_draft",
            "rare_sellers:here",
            "rare_sellers:consulted",
            "rare_sellers:side",
        ),
        "markets": tuple(
            prefix + name
            for prefix in ("", "consulted:", "side:")
            for name in ("markets", "markets_around", "markets_selection")
        ),
        "strategy": ("strategy", "strategy_factions", "strategy_activity", "squad", "sessions"),
    }
    assert qt._VIEW_FAMILIES == {"view:" + name: family for family, names in expected.items() for name in names}


def test_diagnostic_bookkeeping_failure_discards_the_entire_window():
    class BrokenFamilies(dict):
        def __getitem__(self, _key):
            raise RuntimeError("synthetic family failure")

    clock = iter([0.0, 0.5, 1.0, 1.3])
    owner = SimpleNamespace(_ui_work=qt._UIWork(lambda: next(clock)))
    owner._ui_work.families = BrokenFamilies(owner._ui_work.families)

    @qt._observe_ui_work("engine_event")
    def callback(_owner, kind):
        return kind

    assert callback(owner, "view:choices") == "view:choices"
    assert owner._ui_work.since is None
    assert all(item == [0, 0.0, 0.0] for item in owner._ui_work.values.values())
    assert callback(owner, "view:guide") == "view:guide"
    assert owner._ui_work.values["view_other"][0] == owner._ui_work.families["guide"][0] == 1


def test_three_argument_record_keeps_the_old_prefix(caplog):
    state = qt._UIWork()
    state.record("view_other", 0.0, 0.3)
    state.record("frame", 5.0, 5.01)
    message = caplog.records[0].getMessage()
    assert message.split(" view_families=")[0] == (
        "Slow UI callbacks: window_ms=5010 total_ms=310 max_ms=300 phases=count/total_ms/max_ms "
        "view_table=0/0/0 view_other=1/300/300 engine_event=0/0/0 frame=1/10/10 header=0/0/0 flush=0/0/0"
    )
    assert "other=1/300/300" in message.split()


def test_nested_view_exception_is_preserved_and_counted_once(caplog):
    clock = iter([0.0, 6.0])
    owner = SimpleNamespace(_ui_work=qt._UIWork(lambda: next(clock)))
    failure = ValueError("synthetic callback")

    @qt._observe_ui_work("engine_event")
    def inner(_owner, _kind):
        raise failure

    @qt._observe_ui_work("engine_event")
    def outer(current, _kind):
        inner(current, "view:guide")

    with pytest.raises(ValueError) as caught:
        outer(owner, "view:choices")
    assert caught.value is failure
    tokens = caplog.records[0].getMessage().split()
    assert "choices=1/6000/6000" in tokens and "guide=0/0/0" in tokens
    assert not owner._ui_work.active


def test_real_bridge_delivers_view_callbacks_once(settings, qapp, monkeypatch, caplog):  # noqa: F811
    for module in (collector, engine_module, live, qt):
        if hasattr(module, "datetime"):
            monkeypatch.setattr(module, "datetime", Frozen)
    monkeypatch.setattr(repo, "now_iso", lambda: NOW.isoformat())
    prepare_database(settings)
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    window = qt.MainWindow(engine, settings, background_views=False)
    try:
        window.timer.stop()
        assert not caplog.records
        clock = iter([0.0, 0.2, 1.0, 1.2, 2.0, 2.2, 5.0, 5.3])
        window._ui_work = qt._UIWork(lambda: next(clock))
        received = []
        choices = engine.candidate_choices()
        initial_selection = window.tabs.currentIndex()
        refreshes = []
        monkeypatch.setattr(window, "refresh_candidates_table", lambda **kwargs: refreshes.append(kwargs))
        window.here.here_pp_line.setText("synthetic sentinel")
        for name, apply in (("choices", window._apply_choices), ("here_gauge", window.here._apply_here_gauge)):

            def receive(payload, name=name, apply=apply):
                received.append(name)
                apply(payload)

            window._appliers[name] = receive
        window._appliers["bgs-goal:private"] = lambda _payload: received.append("bgs-goal:private")
        for name, payload in (
            ("choices", choices),
            ("here_gauge", None),
            ("bgs-goal:private", None),
            ("choices", choices),
        ):
            window.bridge.event.emit("view:" + name, payload)
        assert received == ["choices", "here_gauge", "bgs-goal:private", "choices"]
        assert refreshes == [{"force": True}, {"force": True}]
        assert window.tabs.currentIndex() == initial_selection
        assert window.here.here_pp_line.text() == ""
        warnings = [record for record in caplog.records if record.name == qt.__name__ and record.levelname == "WARNING"]
        assert len(warnings) == 1
        message = warnings[0].getMessage()
        assert "choices=2/500/300" in message and "sheet=1/200/200" in message and "other=1/200/200" in message
        assert "private" not in message
    finally:
        window.stop_views()
        window.deleteLater()
        engine.stop()
