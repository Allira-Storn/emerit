# SPDX-License-Identifier: GPL-3.0-or-later
"""Source transitions during a local snapshot on synthetic SQLite files."""

import os
from dataclasses import replace

import pytest

from emerit import rare_nearby
from emerit.storage import db, repo, schema
from tests.test_rare_ship_plan import AT
from tests.test_ship_roles_engine import owner as owner


def _seed(path):
    conn = db.connect(path)
    try:
        schema.initialize(conn)
        repo.upsert_system(conn, 1, "Center", 0, 0, 0, AT)
    finally:
        conn.close()


def test_configured_database_switch_during_read_is_refused(owner, monkeypatch, tmp_path):
    engine, settings, _requests = owner
    _seed(settings.db_path)
    new_dir = tmp_path / "other_database"
    new_dir.mkdir()
    new_settings = replace(settings, data_dir=new_dir)
    _seed(new_settings.db_path)
    original = rare_nearby.read

    def switch(conn, *args, **kwargs):
        engine.settings = new_settings
        return original(conn, *args, **kwargs)

    monkeypatch.setattr(rare_nearby, "read", switch)
    try:
        with pytest.raises(rare_nearby.SearchFailure, match="source_changed"):
            engine.search_rare_nearby(rare_nearby.Request("Center", 50))
    finally:
        engine.settings = settings


def test_replacement_attempt_during_real_read_is_never_misattributed(owner, monkeypatch, tmp_path):
    engine, settings, _requests = owner
    _seed(settings.db_path)
    replacement = tmp_path / "synthetic-replacement.sqlite"
    _seed(replacement)
    original = rare_nearby.read
    swapped = []

    def replace_while_open(conn, *args, **kwargs):
        try:
            os.replace(replacement, settings.db_path)
            swapped.append(True)
        except PermissionError:
            # Windows may refuse replacing an open SQLite file. Record that branch
            # explicitly rather than treating it as a successful replacement.
            swapped.append(False)
        return original(conn, *args, **kwargs)

    monkeypatch.setattr(rare_nearby, "read", replace_while_open)
    if swapped:
        pytest.fail("replacement attempted before the read")
    try:
        result = engine.search_rare_nearby(rare_nearby.Request("Center", 50))
    except rare_nearby.SearchFailure as exc:
        assert swapped == [True] and str(exc) == "source_changed"
    else:
        assert swapped == [False] and result.center_name == "Center"
