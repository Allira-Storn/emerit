# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""An explicit client choice is tested once at the native store boundary."""

import json

import pytest

from emerit import candidates, terms
from emerit.storage import repo


@pytest.mark.parametrize("container", [list, tuple])
@pytest.mark.parametrize("accepted", [True, False])
def test_explicit_terms_truth_is_evaluated_once(conn, settings, monkeypatch, container, accepted):
    class ClientChoice(str):
        calls = 0

        def __bool__(self):
            self.calls += 1
            if self.calls > 1:
                raise AssertionError("The native client choice was tested twice")
            return accepted

    choice = ClientChoice("fr")
    candidate = candidates.Candidate(4001, "Opaque System")
    monkeypatch.setattr(candidates, "now_iso", lambda: "2026-09-14T18:00:00+00:00")
    with terms.using("en"):
        run = candidates.store(conn, settings, container([candidate]), {candidates.TERMS_PARAMETER: choice})
    assert choice.calls == 1
    saved = repo.latest_candidate_run(conn)
    assert saved["run_id"] == run
    assert json.loads(saved["parameters"])[candidates.TERMS_PARAMETER] == ("fr" if accepted else "en")
    assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == 0
