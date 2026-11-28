# SPDX-License-Identifier: GPL-3.0-or-later
"""A real local seed exchange retains concurrent preferences before welcome confirmation."""

from __future__ import annotations

import os
import threading
from contextlib import closing
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace

import pytest

from emerit import i18n, seed
from emerit.app import first_launch, lock, welcome_qt
from emerit.storage import db, repo
from tests.test_first_launch_flow import NEVER, NOW, POWER, create
from tests.test_first_launch_flow_qt import app as app
from tests.test_first_launch_flow_qt import drain, finish_ready_here
from tests.test_seed_preservation_install import _incoming


@pytest.mark.skipif(os.name != "nt", reason="Existing database exchange is deliberately Windows-only")
@pytest.mark.parametrize(
    "key,concurrent",
    [(repo.ACTIVITIES_META_KEY, "scan_ships_wakes"), (repo.MINING_METHODS_META_KEY, "planetary")],
)
def test_real_seed_exchange_preserves_each_concurrent_preference_and_requires_reconfirmation(
    settings, tmp_path, app, monkeypatch, key, concurrent
):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)

    monkeypatch.setattr(seed, "datetime", Clock)
    monkeypatch.setattr(lock, "datetime", Clock)
    monkeypatch.setattr(repo, "now_iso", lambda: NOW.isoformat())
    cfg = replace(
        settings,
        power=POWER,
        seed_url="https://allira.space/synthetic-seed.json",
        offline_mode=False,
        jobs_enabled=False,
        update_check=False,
        eddn_enabled=False,
    )
    incoming = _incoming(tmp_path, monkeypatch)
    incoming_bytes = incoming.read_bytes()
    create(cfg, [(repo.ACTIVITIES_META_KEY, "bounty_hunting"), (repo.MINING_METHODS_META_KEY, "laser")])
    before_language = i18n.capture_interface()
    session = welcome_qt.FirstLaunchSession(cfg)
    context = first_launch.capture_context(cfg, owner=id(session), serial=0)
    facts = first_launch.read_startup_facts(cfg, context, stopped=NEVER)
    assert len(facts.snapshot.fields) == len(first_launch.CHOICE_KEYS) and facts.snapshot.state == "received"
    dialog = welcome_qt.FirstLaunchDialog(session, facts, clock=lambda: NOW)
    session.dialog = dialog
    page, calls, ui_thread = dialog.seed_page, [], threading.get_ident()

    # Admission and the transport result are synthetic seams. The owned worker,
    # gzip validation, preservation, Windows exchange and final saves are real.
    monkeypatch.setattr(seed, "offer_wanted", lambda _path: True)
    monkeypatch.setattr(seed, "automatic_offer_status", lambda _cfg: SimpleNamespace(state="eligible"))

    def receive_local_file(selected, _url, *, progress, force, automatic_offer):
        assert selected is cfg and force is True and automatic_offer is True
        assert threading.get_ident() != ui_thread
        seed.install_file(selected, incoming, progress=progress, force=True)
        calls.append(threading.get_ident())
        return SimpleNamespace(built_at=NOW.isoformat())

    monkeypatch.setattr(seed, "fetch", receive_local_file)
    try:
        for expected in (dialog.GAME, dialog.CHOICES, dialog.ACTIVITIES):
            dialog._next()
            assert dialog.stack.currentIndex() == expected
        dialog.activity_choices.activity_boxes["sell_mined_resources"].setChecked(True)
        dialog.activity_choices.method_boxes["core"].setChecked(True)
        draft = dialog.activity_choices.values()
        dialog._next()
        drain(app, dialog)
        assert dialog.stack.currentIndex() == dialog.SEED and dialog._seed_admitted
        assert dialog._activity_intent == (draft["activities"], draft["methods"])
        with closing(db.connect(cfg.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            repo.set_meta(conn, key, concurrent)
            conn.execute("COMMIT")
        page.start()
        drain(app, dialog)
        assert len(calls) == 1 and session.seed_effect == "installed" and dialog._seed_ready
        assert page is dialog.seed_page and page._thread is not None and not page._thread.is_alive()
        assert not page._terminal_due and not page.timer.isActive() and not dialog._has_work()
        after = first_launch.capture_context(cfg, owner=id(session), serial=0)
        assert after.db_identity != context.db_identity
        with closing(db.connect_readonly(cfg.db_path)) as conn:
            assert repo.get_meta(conn, key) == concurrent
            assert repo.get_meta(conn, "ui:welcomed") is None
            assert conn.execute("SELECT name FROM systems").fetchone()[0] == "NEW"
        dialog._save()
        drain(app, dialog)
        assert session.outcome is None and dialog._changed_visible and dialog._attempt is None
        assert len(dialog._baseline) == len(first_launch.CHOICE_KEYS) and dialog._save_choices is None
        assert next(field.raw for field in dialog._baseline if field.key == key) == concurrent
        assert dialog.activity_choices.values() == draft and dialog.seed_page is page
        with closing(db.connect_readonly(cfg.db_path)) as conn:
            assert repo.get_meta(conn, key) == concurrent and repo.get_meta(conn, "ui:welcomed") is None
        dialog._save()
        drain(app, dialog)
        finish_ready_here(dialog, session)
        assert session.outcome.kind == "saved" and session.outcome.effective_settings is cfg
        assert len(calls) == 1 and incoming.read_bytes() == incoming_bytes
        with closing(db.connect_readonly(cfg.db_path)) as conn:
            assert repo.get_meta(conn, repo.ACTIVITIES_META_KEY) == "bounty_hunting,sell_mined_resources"
            assert repo.get_meta(conn, repo.MINING_METHODS_META_KEY) == "laser,core"
            assert conn.execute("SELECT name FROM systems").fetchone()[0] == "NEW"
    finally:
        drain(app, dialog)
        if page._thread is not None:
            page._thread.join(10)
            assert not page._thread.is_alive()
        session.close()
        dialog.hide()
        dialog.deleteLater()
        app.processEvents()
        i18n.restore_interface(before_language)
