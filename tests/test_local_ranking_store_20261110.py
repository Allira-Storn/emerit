"""Synthetic checks of the isolated local result store."""

import sqlite3
import threading
from dataclasses import replace
from types import SimpleNamespace

import pytest

from emerit import candidates, i18n, local_ranking_scope
from emerit.app import local_ranking_owner, local_ranking_store, views
from emerit.storage import repo
from tests.test_candidates import NOW, _ago, _system


def _limits():
    return local_ranking_store.Limits(
        rows=10,
        row_bytes=64_000,
        total_bytes=128_000,
        database_bytes=1_048_576,
        free_reserve=0,
        page_rows=10,
        page_input_bytes=640_000,
        choices_input_bytes=128_000,
    )


def test_local_pages_use_readonly_private_database_and_keep_global_head(conn, tmp_path):
    for address in (1, 2, 3):
        _system(conn, address, f"Synthetic {address}", "Li Yong-Rui", "Exploited", x=address)
    scope = local_ranking_scope.Scope((0, 0, 0), 2)
    selection = local_ranking_scope.select(conn, {1: "one", 2: "two", 3: "three"}, scope, max_systems=10)
    rows = [
        repo.encode_candidate_values(rank, candidates.Candidate(address, f"Synthetic {address}").as_row())
        for rank, address in enumerate(selection.systems, 1)
    ]
    global_id = repo.insert_candidate_run(
        conn,
        generated_at=_ago(1),
        power="Global power",
        mode="global",
        reference_system=None,
        parameters={},
        candidate_count=0,
    )
    before = tuple(conn.execute("SELECT run_id, power, mode FROM candidate_runs").fetchone())
    journal = tmp_path / "journal"
    journal.mkdir(exist_ok=True)
    local = local_ranking_store.build(
        rows,
        selection,
        scope,
        temp_root=tmp_path,
        journal_dir=journal,
        generated_at=_ago(1),
        power="Arissa Lavigny-Duval",
        center_name="Synthetic center",
        limits=_limits(),
    )
    try:
        page = local.page(views.CandidateFilter(), (("system", False),), 10, now=NOW)
        assert page["run"]["mode"] == "local_partial"
        assert page["run"]["run_id"].startswith("local:")
        assert page["run"]["run_id"] == page["local_result_id"]
        assert page["run"]["run_id"] != global_id
        assert all("candidate_id" not in row and "run_id" not in row for row in page["rows"])
        assert [row["system_address"] for row in page["rows"]] == [1, 2]
        assert page["total"] == 2
        comparison = local.inspect(
            ((2, "Synthetic 2"), (3, "Synthetic 3")),
            views.CandidateFilter(),
            NOW,
            None,
            SimpleNamespace(lang=i18n.lang("fr"), terms_code="fr"),
        )
        inside, outside = comparison["rows"]
        assert inside["distance"] and "absent" not in inside
        assert outside == {"name": "Synthetic 3", "address": 3, "absent": ""}
        with pytest.raises(local_ranking_store.LocalStoreRefused, match="page"):
            local.page(views.CandidateFilter(), (("system", False),), 11, now=NOW)
        assert tuple(conn.execute("SELECT run_id, power, mode FROM candidate_runs").fetchone()) == before
        reader = local._reader()
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            reader.execute("DELETE FROM candidates")
        reader.close()
        local.choices()
        local_path = local._path
    finally:
        local.close()
    assert not local_path.exists()
    with pytest.raises(local_ranking_store.LocalStoreRefused, match="closed"):
        local.page(views.CandidateFilter(), (("system", False),), 10, now=NOW)


def test_failed_or_incomplete_build_never_exposes_a_database(conn, tmp_path):
    _system(conn, 1, "Synthetic 1", "Li Yong-Rui", "Exploited", x=1)
    scope = local_ranking_scope.Scope((0, 0, 0), 2)
    selection = local_ranking_scope.select(conn, {1: "one"}, scope, max_systems=10)
    row = repo.encode_candidate_values(1, candidates.Candidate(1, "Synthetic 1").as_row())
    journal = tmp_path / "journal"
    journal.mkdir(exist_ok=True)
    params = dict(temp_root=tmp_path, journal_dir=journal, generated_at=_ago(1), power="A", center_name="B")
    for rows, limits in (([], _limits()), ([row], replace(_limits(), total_bytes=1))):
        with pytest.raises(local_ranking_store.LocalStoreRefused):
            local_ranking_store.build(rows, selection, scope, limits=limits, **params)
        assert not list(tmp_path.glob("emerit-local-ranking-*"))
    assert conn.execute("SELECT COUNT(*) FROM candidate_runs").fetchone()[0] == 0


def test_multibyte_frame_is_counted_before_full_encoding(monkeypatch):
    row = repo.encode_candidate_values(1, candidates.Candidate(1, "é\n" * 5000).as_row())
    expected = len(repo.encoded_candidate_bytes(row))
    assert local_ranking_store._bounded_frame_size(row, expected - 8) == expected
    monkeypatch.setattr(repo, "encoded_candidate_bytes", lambda _: pytest.fail("full encoding happened"))
    with pytest.raises(local_ranking_store.LocalStoreRefused, match="byte limit"):
        local_ranking_store._bounded_frame_size(row, expected - 9)


def test_page_and_choices_limits_checked_before_open(conn, tmp_path, monkeypatch):
    _system(conn, 1, "Synthetic 1", "Li Yong-Rui", "Exploited", x=1)
    scope = local_ranking_scope.Scope((0, 0, 0), 2)
    selection = local_ranking_scope.select(conn, {1: "one"}, scope, max_systems=10)
    row = repo.encode_candidate_values(1, candidates.Candidate(1, "Synthetic 1").as_row())
    journal = tmp_path / "journal"
    journal.mkdir(exist_ok=True)
    local = local_ranking_store.build(
        [row],
        selection,
        scope,
        temp_root=tmp_path,
        journal_dir=journal,
        generated_at=_ago(1),
        power="A",
        center_name="B",
        limits=replace(_limits(), page_input_bytes=1, choices_input_bytes=1),
    )
    try:
        monkeypatch.setattr(local, "_reader", lambda: pytest.fail("reader opened before admission"))
        with pytest.raises(local_ranking_store.LocalStoreRefused, match="input byte"):
            local.page(views.CandidateFilter(), (("system", False),), 1, now=NOW)
        with pytest.raises(local_ranking_store.LocalStoreRefused, match="input byte"):
            local.choices()
    finally:
        local.close()


def test_cleanup_can_be_retried_without_exposing_closing_result(conn, tmp_path, monkeypatch):
    _system(conn, 1, "Synthetic 1", "Li Yong-Rui", "Exploited", x=1)
    scope = local_ranking_scope.Scope((0, 0, 0), 2)
    selection = local_ranking_scope.select(conn, {1: "one"}, scope, max_systems=10)
    row = repo.encode_candidate_values(1, candidates.Candidate(1, "Synthetic 1").as_row())
    journal = tmp_path / "journal"
    journal.mkdir(exist_ok=True)
    local = local_ranking_store.build(
        [row],
        selection,
        scope,
        temp_root=tmp_path,
        journal_dir=journal,
        generated_at=_ago(1),
        power="A",
        center_name="B",
        limits=_limits(),
    )
    original = local._directory.cleanup
    called = []

    def flaky_cleanup():
        if not called:
            called.append(True)
            raise OSError("synthetic removal error")
        original()

    monkeypatch.setattr(local._directory, "cleanup", flaky_cleanup)
    with pytest.raises(OSError, match="synthetic"):
        local.close()
    with pytest.raises(local_ranking_store.LocalStoreRefused, match="closed"):
        local.page(views.CandidateFilter(), (("system", False),), 1, now=NOW)
    local.close()
    assert not local._path.exists()


def test_sqlite_full_is_a_capacity_refusal(conn, tmp_path):
    _system(conn, 1, "Synthetic 1", "Li Yong-Rui", "Exploited", x=1)
    scope = local_ranking_scope.Scope((0, 0, 0), 2)
    selection = local_ranking_scope.select(conn, {1: "one"}, scope, max_systems=10)
    row = repo.encode_candidate_values(
        1, candidates.Candidate(1, "Synthetic", evidence={"detail": "x" * 30_000}).as_row()
    )
    journal = tmp_path / "journal"
    journal.mkdir(exist_ok=True)
    with pytest.raises(local_ranking_store.LocalStoreRefused, match="capacity"):
        local_ranking_store.build(
            [row],
            selection,
            scope,
            temp_root=tmp_path,
            journal_dir=journal,
            generated_at=_ago(1),
            power="A",
            center_name="B",
            limits=replace(_limits(), database_bytes=32_768),
        )
    assert not list(tmp_path.glob("emerit-local-ranking-*"))


def test_database_limit_is_checked_before_schema_creation(conn, tmp_path, monkeypatch):
    _system(conn, 1, "Synthetic 1", "Li Yong-Rui", "Exploited", x=1)
    scope = local_ranking_scope.Scope((0, 0, 0), 2)
    selection = local_ranking_scope.select(conn, {1: "one"}, scope, max_systems=10)
    journal = tmp_path / "journal"
    journal.mkdir(exist_ok=True)
    real_connect = sqlite3.connect

    class SchemaGuardConnection(sqlite3.Connection):
        def executescript(self, sql):
            pytest.fail("schema was created before the database size limit was checked")

    def connect(*args, **kwargs):
        return real_connect(*args, factory=SchemaGuardConnection, **kwargs)

    monkeypatch.setattr(local_ranking_store.sqlite3, "connect", connect)
    with pytest.raises(local_ranking_store.LocalStoreRefused, match="size limit"):
        local_ranking_store.build(
            [],
            selection,
            scope,
            temp_root=tmp_path,
            journal_dir=journal,
            generated_at=_ago(1),
            power="A",
            center_name="B",
            limits=replace(_limits(), database_bytes=1),
        )
    assert not list(tmp_path.glob("emerit-local-ranking-*"))


def test_selection_limit_is_checked_before_copy(tmp_path):
    class NoCopyDict(dict):
        def keys(self):
            pytest.fail("selection copied before admission")

    scope = local_ranking_scope.Scope((0, 0, 0), 2)
    selection = local_ranking_scope.Selection(NoCopyDict({1: "one", 2: "two"}), {}, 0, 0)
    journal = tmp_path / "journal"
    journal.mkdir(exist_ok=True)
    with pytest.raises(local_ranking_store.LocalStoreRefused, match="selection"):
        local_ranking_store.build(
            [],
            selection,
            scope,
            temp_root=tmp_path,
            journal_dir=journal,
            generated_at=_ago(1),
            power="A",
            center_name="B",
            limits=replace(_limits(), rows=1),
        )
    assert not list(tmp_path.glob("emerit-local-ranking-*"))


def test_failed_build_and_cleanup_keep_reserved_handle_until_retry(conn, tmp_path, monkeypatch):
    _system(conn, 1, "Synthetic 1", "Li Yong-Rui", "Exploited", x=1)
    scope = local_ranking_scope.Scope((0, 0, 0), 2)
    selection = local_ranking_scope.select(conn, {1: "one"}, scope, max_systems=10)
    journal = tmp_path / "journal"
    journal.mkdir(exist_ok=True)
    real_directory = local_ranking_store.tempfile.TemporaryDirectory

    class FlakyDirectory:
        def __init__(self, *args, **kwargs):
            self.inner = real_directory(*args, **kwargs)
            self.name = self.inner.name
            self.failures = 2

        def cleanup(self):
            if self.failures:
                self.failures -= 1
                raise OSError("synthetic cleanup failure")
            self.inner.cleanup()

    monkeypatch.setattr(local_ranking_store.tempfile, "TemporaryDirectory", FlakyDirectory)
    authority = object()
    owner = local_ranking_owner.LocalOwner(1, authority)
    generation = owner.transition(authority, b"a" * 32)
    ticket = owner.begin(authority, generation)
    with pytest.raises(local_ranking_store.LocalCleanupPending) as failure:
        local_ranking_store.build(
            [],
            selection,
            scope,
            temp_root=tmp_path,
            journal_dir=journal,
            generated_at=_ago(1),
            power="A",
            center_name="B",
            limits=_limits(),
        )
    owner.discard(ticket, failure.value.handle)
    assert owner.cleanup() == 1
    with pytest.raises(local_ranking_owner.LocalOwnerRefused, match="budget"):
        owner.begin(authority, generation)
    assert list(tmp_path.glob("emerit-local-ranking-*"))
    assert owner.cleanup() == 0
    assert not list(tmp_path.glob("emerit-local-ranking-*"))


def test_failed_connection_close_can_be_retried_exclusively_on_another_thread(conn, tmp_path, monkeypatch):
    _system(conn, 1, "Synthetic 1", "Li Yong-Rui", "Exploited", x=1)
    scope = local_ranking_scope.Scope((0, 0, 0), 2)
    selection = local_ranking_scope.select(conn, {1: "one"}, scope, max_systems=10)
    journal = tmp_path / "journal"
    journal.mkdir(exist_ok=True)
    real_connect = sqlite3.connect

    class FlakyConnection(sqlite3.Connection):
        failed = False

        def close(self):
            if not self.failed:
                self.failed = True
                raise OSError("synthetic connection close failure")
            return super().close()

    def connect(*args, **kwargs):
        return real_connect(*args, factory=FlakyConnection, **kwargs)

    monkeypatch.setattr(local_ranking_store.sqlite3, "connect", connect)
    with pytest.raises(local_ranking_store.LocalCleanupPending) as failure:
        local_ranking_store.build(
            [],
            selection,
            scope,
            temp_root=tmp_path,
            journal_dir=journal,
            generated_at=_ago(1),
            power="A",
            center_name="B",
            limits=_limits(),
        )
    authority = object()
    owner = local_ranking_owner.LocalOwner(1, authority)
    generation = owner.transition(authority, b"a" * 32)
    owner.discard(owner.begin(authority, generation), failure.value.handle)
    outcomes = []
    thread = threading.Thread(target=lambda: outcomes.append(owner.cleanup()))
    thread.start()
    thread.join(5)
    assert not thread.is_alive() and outcomes == [0]
    assert not list(tmp_path.glob("emerit-local-ranking-*"))


def test_store_build_checks_cancellation_during_row_insertion(conn, tmp_path):
    for address in range(1, 41):
        _system(conn, address, f"Synthetic {address}", "Li Yong-Rui", "Exploited", x=address)
    scope = local_ranking_scope.Scope((0, 0, 0), 50)
    selection = local_ranking_scope.select(
        conn, {address: str(address) for address in range(1, 41)}, scope, max_systems=40
    )
    rows = [
        repo.encode_candidate_values(rank, candidates.Candidate(address, f"Synthetic {address}").as_row())
        for rank, address in enumerate(selection.systems, 1)
    ]
    journal = tmp_path / "journal"
    journal.mkdir(exist_ok=True)
    calls = []

    def cancel():
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("synthetic cancellation")

    with pytest.raises(RuntimeError, match="synthetic cancellation"):
        local_ranking_store.build(
            rows,
            selection,
            scope,
            temp_root=tmp_path,
            journal_dir=journal,
            generated_at=_ago(1),
            power="A",
            center_name="B",
            limits=replace(_limits(), rows=40),
            pace=cancel,
        )
    assert len(calls) == 2
    assert not list(tmp_path.glob("emerit-local-ranking-*"))
