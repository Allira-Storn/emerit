# SPDX-License-Identifier: GPL-3.0-or-later
"""Preserve actual revisit admissions when the health callback fails."""

from tests.test_revisit_choices_engine import attempt, change_meta, finish, metadata, observed
from tests.test_revisit_choices_engine import engine as engine


def test_applied_revisit_runs_projection_but_stays_conservatively_unconfirmed(engine):
    current = observed(engine)
    candidate = attempt(engine, current)
    error = RuntimeError("Synthetic_Health_Secret_Sentinel")

    def health():
        raise error

    engine._writes.on_ok = health
    handle, result = finish(engine, candidate)
    assert handle.committed and handle.callback_error is error
    assert result.state == "saved_projection_failed" and engine._revisit_admission.projected.is_set()
    assert metadata(engine)["squadron:faction"] == "Synthetic new faction"


def test_committed_revisit_admission_refusal_stays_distinct_from_rollback(engine, monkeypatch):
    current = observed(engine)
    candidate = attempt(engine, current)
    change_meta(engine, "squadron:faction", "Synthetic concurrent faction")
    before = metadata(engine)
    error = RuntimeError("Synthetic_Health_Secret_Sentinel")

    def health():
        raise error

    engine._writes.on_ok = health
    calls = []
    submit = engine._writes.submit

    def tracked(label, write, after=None, **kwargs):
        def followup():
            calls.append("entered")
            result = after()
            calls.append("returned")
            return result

        return submit(label, write, followup, **kwargs)

    monkeypatch.setattr(engine._writes, "submit", tracked)
    handle, result = finish(engine, candidate)
    assert handle.committed and handle.error is None and handle.callback_error is error
    assert result.state == "admission_refused" and result.receipt.reason == "changed"
    assert result.receipt.changed == () and metadata(engine) == before
    assert calls == ["entered", "returned"] and not engine._revisit_admission.projected.is_set()
