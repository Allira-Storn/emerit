"""Development-only witness of role and capacity error ordering."""

import pytest

from emerit import candidates
from emerit.app import engine as engine_module
from emerit.app.jobs import JobInputsRejected
from emerit.storage import repo
from tests.test_candidates import _res, _system

pytest_plugins = ("tests.test_ship_roles_engine",)


def test_concurrent_capacity_error_changes_priority_without_publishing(owner, monkeypatch):
    engine, _settings, _requests = owner
    with engine._job_lock:
        _system(engine._connection(), 3331, "Synthetic priority", "Li Yong-Rui", "Exploited")
        _res(engine._connection(), 3331, "res_high", "eddn", 1)
        engine._ensure_derived(engine._connection())
    monkeypatch.setattr(candidates, "RANKING_MAX_ROW_BYTES", 1)

    def refuse_roles(*_args):
        raise engine_module.RoleContextChanged("synthetic role refusal")

    monkeypatch.setattr(engine, "_admit_worker_roles", refuse_roles)
    previous = repo.latest_candidate_run(engine._job_conn)
    real_generate = candidates.generate_messages

    def historical(*args, **kwargs):
        kwargs.pop("_stream_sink")
        return real_generate(*args, **kwargs)

    with monkeypatch.context() as old:
        old.setattr(candidates, "generate_messages", historical)
        with pytest.raises(engine_module.RoleContextChanged, match="synthetic role refusal"):
            engine._job_candidates()
    with pytest.raises(JobInputsRejected, match="row bytes"):
        engine._job_candidates()
    assert repo.latest_candidate_run(engine._job_conn) == previous
