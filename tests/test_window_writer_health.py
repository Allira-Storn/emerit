# SPDX-License-Identifier: GPL-3.0-or-later
"""Independent post-commit callbacks on the actual synthetic window writer."""

import pytest

from emerit.app import engine as engine_module
from emerit.app.engine import _WindowWrites
from emerit.storage import db, repo


@pytest.mark.parametrize("health_fails,after_fails", [(False, False), (True, False), (False, True), (True, True)])
def test_callbacks_keep_commit_receipt_order_and_first_error(settings, conn, caplog, health_fails, after_fails):
    calls = []
    health_error = RuntimeError("Synthetic_Health_Secret_Sentinel")
    after_error = RuntimeError("Synthetic_After_Secret_Sentinel")

    def health():
        calls.append("health")
        if health_fails:
            raise health_error

    def after():
        calls.append("after")
        reader = db.connect_readonly(settings.db_path)
        try:
            assert repo.get_meta(reader, "synthetic:callbacks") == "committed"
        finally:
            reader.close()
        if after_fails:
            raise after_error

    def settled(handle):
        calls.append("settled")
        assert not handle.done.is_set() and handle.committed and handle.receipt == "safe receipt"
        assert handle.callback_error is (health_error if health_fails else after_error if after_fails else None)

    def write(connection):
        repo.set_meta(connection, "synthetic:callbacks", "committed")
        return "safe receipt"

    writer = _WindowWrites(settings.db_path, lambda *_args: calls.append("error"), health)
    try:
        handle = writer.submit("synthetic", write, after, on_settled=settled)
        assert handle.done.wait(10) and handle.committed and handle.error is None
        assert handle.settlement_error is None and calls == ["health", "after", "settled"]
        assert handle.callback_error is (health_error if health_fails else after_error if after_fails else None)
        handle.result(1)
        assert "Synthetic_Health_Secret_Sentinel" not in caplog.text
        assert "Synthetic_After_Secret_Sentinel" not in caplog.text
        assert (
            sum("window post-commit" in record.getMessage() for record in caplog.records) == health_fails + after_fails
        )
        writer.on_ok = None
        next_handle = writer.submit("next", lambda connection: repo.set_meta(connection, "synthetic:next", "ok"))
        assert next_handle.done.wait(10) and next_handle.committed
        assert repo.get_meta(conn, "synthetic:next") == "ok"
    finally:
        writer.stop(10)


def test_failed_postcommit_logger_does_not_skip_after_settlement_or_next(settings, conn, monkeypatch):
    calls = []
    health_error = RuntimeError("Synthetic_Health_Secret_Sentinel")

    def health():
        calls.append("health")
        raise health_error

    def broken_log(*_args, **_kwargs):
        calls.append("log")
        raise RuntimeError("Synthetic logging failure")

    def after():
        calls.append("after")
        raise RuntimeError("Synthetic_After_Secret_Sentinel")

    monkeypatch.setattr(engine_module.log, "error", broken_log)
    writer = _WindowWrites(settings.db_path, lambda *_args: calls.append("error"), health)
    try:
        handle = writer.submit(
            "synthetic",
            lambda connection: repo.set_meta(connection, "synthetic:log", "saved"),
            after,
            on_settled=lambda _handle: calls.append("settled"),
        )
        assert handle.done.wait(10) and handle.committed and handle.callback_error is health_error
        assert calls == ["health", "after", "log", "log", "settled"]
        writer.on_ok = None
        following = writer.submit("next", lambda connection: repo.set_meta(connection, "synthetic:next", "ok"))
        assert following.done.wait(10) and following.committed
    finally:
        writer.stop(10)


def test_rollback_skips_success_callbacks_and_keeps_settlement(settings, conn):
    calls = []
    failure = RuntimeError("synthetic rollback")
    writer = _WindowWrites(settings.db_path, lambda *_args: calls.append("error"), lambda: calls.append("health"))

    def write(connection):
        repo.set_meta(connection, "synthetic:rollback", "tentative")
        raise failure

    def settled(handle):
        assert not handle.done.is_set() and not handle.committed and handle.error is failure
        calls.append("settled")

    try:
        handle = writer.submit("synthetic", write, lambda: calls.append("after"), on_settled=settled)
        assert handle.done.wait(10) and not handle.committed and handle.error is failure
        assert calls == ["error", "settled"] and repo.get_meta(conn, "synthetic:rollback") is None
    finally:
        writer.stop(10)
