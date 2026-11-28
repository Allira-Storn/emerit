"""Keep acquisition copying aligned with a pending origin's current context."""

import json
import time

from emerit.app import present

pytest_plugins = ("tests.test_acquisition_mining_source",)


def test_pending_origin_immediately_retires_only_changed_acquisition_copy(native_window, monkeypatch):
    """A slow origin request keeps current copy, then retires it on profile change."""
    app, engine, main = native_window
    panel = main.consulted
    # Open the real job writer and origin on the synthetic database.
    with engine._job_lock:
        engine._connection()
    assert engine.prepare_ranking_origin()
    panel.refresh_guide()
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        app.processEvents()
        if (
            panel._guide_origin_pending is None
            and engine.ranking_origin_ready()
            and main._market_selection_stamp is not None
            and not main._market_strict_verification_required
            and panel._acquisition_copy_current()
            and panel.acquisition_advice_copy.isEnabled()
        ):
            break
        from PySide6.QtTest import QTest

        QTest.qWait(20)
    assert panel._guide_origin_pending is None
    assert engine.ranking_origin_ready()
    assert main._market_selection_stamp is not None and not main._market_strict_verification_required
    assert panel._acquisition_copy_current() and panel.acquisition_advice_copy.isEnabled()
    advice = panel._acquisition_advice

    requests = []
    monkeypatch.setattr(engine, "ranking_origin_ready", lambda: False)
    monkeypatch.setattr(main, "_request_view", lambda name, compute, apply: requests.append((name, compute, apply)))
    monkeypatch.setattr(main, "_hurry_view", lambda _name: None)
    panel.refresh_guide()
    assert panel._guide_origin_pending is not None
    assert any(name == panel._view("guide_origin") for name, _, _ in requests)
    assert panel._acquisition_copy_current() and panel.acquisition_advice_copy.isEnabled()
    assert panel.acquisition_advice_age.isHidden()

    engine.mining_methods = frozenset({"planetary"})
    panel.refresh_guide()
    before_click = panel.acquisition_advice_copy.isEnabled()
    current = panel._acquisition_copy_current()
    has_pending = panel._guide_origin_pending is not None
    copies = []
    monkeypatch.setattr(main, "_copy_name", copies.append)
    panel.copy_acquisition_name()
    after_click = panel.acquisition_advice_copy.isEnabled()
    unchanged = not copies
    print(
        json.dumps(
            {
                "pending_after_profile_change": has_pending,
                "copy_current_after_profile_change": current,
                "button_enabled_before_click": before_click,
                "button_enabled_after_click": after_click,
                "copy_was_not_requested": unchanged,
            },
            sort_keys=True,
        )
    )
    assert has_pending and not current
    assert not before_click and not after_click and unchanged
    assert not panel.acquisition_advice_age.isHidden()
    assert panel._acquisition_advice is advice
    assert panel.acquisition_advice_age.text() == present.acquisition_stale_text(advice)
