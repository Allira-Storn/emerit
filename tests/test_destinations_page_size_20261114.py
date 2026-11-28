"""Page-size preference is initialized once without discarding intentional choices."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from emerit.app import present


@pytest.mark.parametrize(
    ("stored", "legacy", "expected"),
    [
        (None, None, 25),
        (None, "150", 25),
        (None, "500", 150),
        (None, "75", 75),
        ("150", "150", 150),
        ("50", "500", 50),
        ("broken", "75", 25),
    ],
)
def test_candidate_page_size_migration(stored, legacy, expected):
    assert present.candidate_page_size(stored, legacy) == expected


def test_age_filter_time_is_shared_by_pages_and_reset_for_a_new_query():
    from emerit.app.qt import MainWindow

    instant = datetime(2026, 11, 14, 12, tzinfo=UTC)
    current = [instant]
    cleared = []
    owner = SimpleNamespace(
        engine=SimpleNamespace(clock=lambda: current[0]),
        _page_query_context=None,
        _page_filter_time=None,
        _page_run_identity=None,
        _page_pending_previous=None,
        page_index=0,
        _clear_candidate_page=lambda: cleared.append(True),
    )
    spec = present.CandidateFilter(max_age_hours=12)
    MainWindow._pagination_context(owner, spec, present.DEFAULT_SORT, 25, "Synthetic", None, "epoch-1")
    assert owner._page_filter_time == instant
    owner.page_index = 1
    current[0] += timedelta(minutes=4)
    MainWindow._pagination_context(owner, spec, present.DEFAULT_SORT, 25, "Synthetic", None, "epoch-1")
    assert owner._page_filter_time == instant and owner.page_index == 1 and not cleared
    current[0] += timedelta(minutes=2)
    owner._page_pending_previous = 0
    MainWindow._pagination_context(owner, spec, present.DEFAULT_SORT, 25, "Synthetic", None, "epoch-1")
    assert owner._page_filter_time == instant and owner.page_index == 1 and not cleared
    owner._page_pending_previous = None
    owner._page_table_inflight = 42
    MainWindow._pagination_context(owner, spec, present.DEFAULT_SORT, 25, "Synthetic", None, "epoch-1")
    assert owner._page_filter_time == instant and owner.page_index == 1 and not cleared
    owner._page_table_inflight = None
    owner._page_first_paint_inflight = 43
    MainWindow._pagination_context(owner, spec, present.DEFAULT_SORT, 25, "Synthetic", None, "epoch-1")
    assert owner._page_filter_time == instant and owner.page_index == 1 and not cleared
    owner._page_first_paint_inflight = None
    MainWindow._pagination_context(owner, spec, present.DEFAULT_SORT, 25, "Synthetic", None, "epoch-1")
    assert owner._page_filter_time == current[0] and owner.page_index == 1 and not cleared
    owner.page_index = 1
    current[0] += timedelta(minutes=1)
    MainWindow._pagination_context(owner, spec, present.DEFAULT_SORT, 25, "Synthetic", None, "epoch-2")
    assert owner._page_filter_time == current[0] and owner.page_index == 0 and cleared == [True]
    owner.page_index = 1
    current[0] -= timedelta(hours=1)
    MainWindow._pagination_context(owner, spec, present.DEFAULT_SORT, 25, "Synthetic", None, "epoch-2")
    assert owner._page_filter_time == current[0] and owner.page_index == 1 and cleared == [True]
    owner.page_index = 1
    current[0] += timedelta(days=1)
    MainWindow._pagination_context(owner, spec, present.DEFAULT_SORT, 25, "Synthetic", None, "epoch-2")
    assert owner._page_filter_time == current[0] and owner.page_index == 1 and cleared == [True]


def test_context_change_diagnostics_do_not_record_filter_or_reference_values(monkeypatch):
    from emerit.app import ranking_diagnostics
    from emerit.app.qt import MainWindow

    messages = []
    monkeypatch.setattr(ranking_diagnostics, "info", lambda message, *args: messages.append(message % args))
    owner = SimpleNamespace(
        engine=SimpleNamespace(clock=lambda: datetime(2026, 11, 14, tzinfo=UTC)),
        _page_query_context=None,
        _page_filter_time=None,
        _page_run_identity=None,
        _page_pending_previous=None,
        page_index=0,
        _clear_candidate_page=lambda: None,
    )
    first = present.CandidateFilter(search="Private search one")
    second = present.CandidateFilter(search="Private search two")
    MainWindow._pagination_context(owner, first, present.DEFAULT_SORT, 25, "Private system one", None, "epoch-1")
    MainWindow._pagination_context(owner, second, present.DEFAULT_SORT, 25, "Private system two", None, "epoch-2")
    assert messages == ["display_context_changed fields=filter,reference,epoch"]
    assert "Private" not in messages[0]


def test_age_filter_renews_without_overwriting_a_retained_context_page():
    from emerit.app.qt import MainWindow

    current = [datetime(2026, 11, 14, 12, tzinfo=UTC)]
    owner = SimpleNamespace(
        engine=SimpleNamespace(clock=lambda: current[0]),
        _page_query_context=None,
        _page_filter_time=None,
        _page_run_identity=None,
        _page_pending_previous=None,
        _page_context_pending=True,
        _page_table_inflight=None,
        _page_first_paint_inflight=None,
        visible_rows=[{"synthetic": True}],
        page_index=0,
    )
    spec = present.CandidateFilter(max_age_hours=12)
    MainWindow._pagination_context(owner, spec, present.DEFAULT_SORT, 25, "Synthetic", None, "epoch")
    current[0] += timedelta(minutes=6)
    MainWindow._pagination_context(owner, spec, present.DEFAULT_SORT, 25, "Synthetic", None, "epoch")
    assert owner._page_filter_time == current[0]
    assert owner._page_pending_previous is None and owner._page_context_pending


def test_local_reader_receives_the_page_offset_and_captured_age_time():
    from emerit.app.local_ranking_engine import Coordinator

    received = []
    moment = datetime(2026, 11, 14, 12, tzinfo=UTC)
    store = SimpleNamespace(page=lambda spec, sort, limit, **kwargs: received.append((limit, kwargs)) or {"rows": []})
    owner = SimpleNamespace(
        _engine=SimpleNamespace(clock=lambda: moment + timedelta(hours=1)),
        _read=lambda _request, callback: (callback(store), "current"),
    )
    page = Coordinator.page(
        owner, object(), present.CandidateFilter(), present.DEFAULT_SORT, 25, offset=25, filter_at=moment
    )
    assert received == [(25, {"now": moment, "offset": 25})]
    assert page["local_source_state"] == "current"


def test_expired_age_filter_keeps_the_visible_page_identified_during_refresh():
    from emerit import i18n
    from emerit.app.qt import MainWindow

    moment = datetime(2026, 11, 14, 12, tzinfo=UTC)
    current = [moment]
    enabled = []
    labels = []
    widget = SimpleNamespace(setEnabled=lambda value: enabled.append(value))
    owner = SimpleNamespace(
        engine=SimpleNamespace(clock=lambda: current[0]),
        _page_query_context=None,
        _page_filter_time=None,
        _page_pending_previous=None,
        page_index=0,
        visible_rows=[{"system_address": 123}],
        candidates_table=widget,
        detail_panel=widget,
        previous_page_button=widget,
        next_page_button=widget,
        rows_label=SimpleNamespace(setText=labels.append),
    )
    spec = present.CandidateFilter(max_age_hours=12)
    MainWindow._pagination_context(owner, spec, present.DEFAULT_SORT, 25, "Synthetic", None, "epoch-1")
    owner.page_index = 1
    current[0] += timedelta(minutes=6)
    MainWindow._pagination_context(owner, spec, present.DEFAULT_SORT, 25, "Synthetic", None, "epoch-1")
    assert owner.page_index == owner._page_pending_previous == 1
    assert owner.visible_rows == [{"system_address": 123}]
    assert enabled == [False, False, False, False]
    assert labels == [i18n.interface().tr("Actualisation de la page {0} · résultat précédent affiché").format(2)]


def test_local_store_pages_cover_filtered_results_and_remain_distinct_after_rebuild(conn, tmp_path):
    from emerit import candidates, local_ranking_scope
    from emerit.app import local_ranking_store
    from emerit.storage import repo
    from tests.test_candidates import _ago, _system
    from tests.test_local_ranking_store_20261110 import _limits

    for address in range(1, 71):
        _system(conn, address, f"Synthetic {address:03d}", "Li Yong-Rui", "Exploited", x=address)
    scope = local_ranking_scope.Scope((0, 0, 0), 100)
    selection = local_ranking_scope.select(
        conn, {address: str(address) for address in range(1, 71)}, scope, max_systems=70
    )
    limits = replace(
        _limits(), rows=70, page_rows=25, total_bytes=8_000_000, database_bytes=8_388_608, page_input_bytes=2_000_000
    )
    journal = tmp_path / "journal"
    journal.mkdir(exist_ok=True)

    def build(prefix):
        rows = [
            repo.encode_candidate_values(
                address,
                candidates.Candidate(
                    address,
                    f"{prefix} {address:03d}",
                    status="recommandable",
                    controlling_power="Li Yong-Rui" if address <= 60 else "Edmund Mahon",
                ).as_row(),
            )
            for address in range(1, 71)
        ]
        return local_ranking_store.build(
            rows,
            selection,
            scope,
            temp_root=tmp_path,
            journal_dir=journal,
            generated_at=_ago(1),
            power="Arissa Lavigny-Duval",
            center_name="Synthetic",
            limits=limits,
        )

    first = build("Synthetic")
    second = None
    try:
        spec = present.CandidateFilter(power="Li Yong-Rui")
        sort = (("system", True),)
        pages = [
            first.page(spec, sort, 25, now=datetime(2026, 9, 29, 12, tzinfo=UTC), offset=offset)
            for offset in (0, 25, 50)
        ]
        addresses = [[row["system_address"] for row in page["rows"]] for page in pages]
        assert [len(page) for page in addresses] == [25, 25, 10]
        assert all(page["filtered"] == 60 and page["total"] == 70 for page in pages)
        assert sum(addresses, []) == list(range(60, 0, -1))
        assert len(set(sum(addresses, []))) == 60
        previous = first.page(spec, sort, 25, now=datetime(2026, 9, 29, 12, tzinfo=UTC), offset=25)
        assert [row["system_address"] for row in previous["rows"]] == addresses[1]
        assert len({page["local_result_id"] for page in pages}) == 1
        second = build("Changed")
        changed = second.page(spec, sort, 25, now=datetime(2026, 9, 29, 12, tzinfo=UTC), offset=0)
        assert changed["local_result_id"] != pages[0]["local_result_id"]
        assert all(row["system_name"].startswith("Changed ") for row in changed["rows"])
        restored = first.page(spec, sort, 25, now=datetime(2026, 9, 29, 12, tzinfo=UTC), offset=0)
        assert [row["system_address"] for row in restored["rows"]] == addresses[0]
        assert all(row["system_name"].startswith("Synthetic ") for row in restored["rows"])
    finally:
        first.close()
        if second is not None:
            second.close()
