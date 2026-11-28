# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Warm BGS presentations retain native admission and invalidate inactive facts."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from emerit import bgs_goals, i18n, terms
from emerit.storage import db, repo
from tests.test_bgs_goals_qt import ADDRESS, OTHER_ADDRESS
from tests.test_bgs_goals_qt import native as native


def test_warm_aba_uses_confirmed_facts_without_a_new_worker_and_rejects_old_reply(
    native: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, engine, main, panel = native
    original = main.controller.context_for(ADDRESS)
    assert original is not None and original.context is not None
    main.held = True
    panel.refresh()
    old = main.take()
    main.held = False
    panel.show_system(OTHER_ADDRESS, "Synthetic Beta", navigation_seq=2)
    app.processEvents()
    requests, request_seq = main.requests, panel._request_seq

    def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        pytest.fail("A compatible warm presentation must not read BGS facts")

    monkeypatch.setattr(engine, "bgs_goal_context", forbidden)
    panel.show_system(ADDRESS, "Synthetic Alpha", navigation_seq=3, reuse_confirmed=True)
    app.processEvents()
    assert main.requests == requests and panel._request_seq == request_seq
    assert panel._context is original
    assert panel._capture is None
    assert panel._presentation.original == original.context
    assert panel._presentation.navigation_seq == 3
    assert main.controller.presentation_current(panel)
    rendered = tuple(label.text() for label in panel.summary_labels)
    main.deliver(old)
    assert panel._context is original
    assert tuple(label.text() for label in panel.summary_labels) == rendered
    panel.hide()
    panel.show()
    app.processEvents()
    assert main.requests == requests


def test_global_invalidation_reaches_inactive_confirmed_context_without_reading_it(native: Any) -> None:
    _app, _engine, main, panel = native
    old = main.controller.context_for(ADDRESS)
    document = main.controller.confirmed[ADDRESS]
    panel.show_system(OTHER_ADDRESS, "Synthetic Beta", navigation_seq=2)
    before = main.requests
    received: list[int] = []
    main.controller.advice_changed.connect(received.append)
    main.held = True
    main.controller.invalidate()
    assert main.controller.context_for(ADDRESS) is None
    assert main.controller.confirmed[ADDRESS] == document
    assert main.controller.generation_for(ADDRESS) > old.context.facts_generation
    assert ADDRESS in received and OTHER_ADDRESS in received
    assert main.requests == before + 1
    assert len(main.waiting) == 1
    assert main.take()[1].capture.system_address == OTHER_ADDRESS


def test_global_invalidation_preserves_an_inactive_admitted_error(native: Any) -> None:
    _app, engine, main, panel = native
    connection = db.connect(engine.settings.db_path)
    try:
        connection.execute("BEGIN IMMEDIATE")
        repo.set_meta(connection, f"bgs:goals:v1:{ADDRESS}", '{"version":400}')
        connection.commit()
    finally:
        connection.close()
    panel.refresh()
    error = main.controller.accepted_read_errors[ADDRESS]
    panel.show_system(OTHER_ADDRESS, "Synthetic Beta", navigation_seq=2)
    before = main.requests
    main.held = True
    main.controller.invalidate()
    assert main.controller.accepted_read_errors[ADDRESS] == error
    assert main.controller.generation_for(ADDRESS) > error[0].facts_generation
    assert main.controller.context_for(ADDRESS) is None
    assert main.requests == before + 1
    panel.show_system(ADDRESS, "Synthetic Alpha", navigation_seq=3, reuse_confirmed=True)
    assert not main.controller.presentation_current(panel)
    assert panel._presentation is None
    assert panel._context is None
    assert main.controller.read_error_for(ADDRESS) == error[1]


@pytest.mark.parametrize("changed", ["generation", "document", "language", "terms", "pending"])
def test_warm_activation_requires_current_controller_proof(native: Any, changed: str) -> None:
    _app, _engine, main, panel = native
    original = main.controller.context_for(ADDRESS)
    panel.show_system(OTHER_ADDRESS, "Synthetic Beta", navigation_seq=2)
    if changed == "generation":
        main.controller._facts_generation[ADDRESS] = original.context.facts_generation + 1
    elif changed == "document":
        main.controller.confirmed[ADDRESS] = replace(original.document, revision=original.document.revision + 1)
    elif changed == "language":
        i18n.install("en")
    elif changed == "terms":
        terms.install("en")
    else:
        main.controller.pending[ADDRESS, "Synthetic faction"] = object()
    before = main.requests
    main.held = True
    panel.show_system(ADDRESS, "Synthetic Alpha", navigation_seq=3, reuse_confirmed=True)
    assert main.requests > before
    assert panel._presentation is None
    assert panel._context is None
    assert not main.controller.presentation_current(panel)
    if changed == "pending":
        main.controller.pending.clear()


def test_an_old_confirmed_document_cannot_restore_apply_after_an_admitted_read_error(native: Any) -> None:
    _app, engine, main, panel = native
    old = main.controller.context_for(ADDRESS)
    connection = db.connect(engine.settings.db_path)
    try:
        connection.execute("BEGIN IMMEDIATE")
        repo.set_meta(connection, f"bgs:goals:v1:{ADDRESS}", '{"version":400}')
        connection.commit()
    finally:
        connection.close()
    panel.refresh()
    assert main.controller.confirmed[ADDRESS] == old.document
    assert main.controller.context_for(ADDRESS) is None
    assert main.controller.read_error_for(ADDRESS) is not None
    assert not main.controller.activate_confirmed(panel)
    assert panel._context is None
    assert not panel.apply_button.isEnabled() and not panel.remove_button.isEnabled()
    assert isinstance(main.controller.accepted_read_errors[ADDRESS][0], bgs_goals.RequestContext)
