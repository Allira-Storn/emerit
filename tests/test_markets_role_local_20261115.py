"""Synthetic local Markets role choices never turn unknown into unrestricted."""

from dataclasses import replace
from types import SimpleNamespace

from emerit import ship_roles
from emerit.app import markets_role_context
from emerit.app.sheet_cache import ProjectionKey, SheetCache
from tests.test_markets_errors import delayed  # noqa: F401
from tests.test_markets_location import panel  # noqa: F401


def resolved(role, pad=None, origin="user"):
    fields = () if pad is None else (("pad", ship_roles.EvidenceValue(pad, origin)),)
    return ship_roles.resolve_role(ship_roles.RoleConfig(role, mode="custom", overrides=fields))


def snapshot(*roles):
    return SimpleNamespace(document=SimpleNamespace(status="valid"), roles=roles)


def bind(fixture, monkeypatch, book):
    state = {"book": book, "revision": (1,)}
    monkeypatch.setattr(fixture.main.engine, "role_snapshot", lambda: state["book"], raising=False)
    monkeypatch.setattr(fixture.main.engine, "role_context_stamp", lambda: state["revision"], raising=False)
    return state


def test_projection_never_infers_a_pad_and_keeps_sources():
    empty = resolved("laser_mining")
    manual = resolved("bulk_cargo", "M")
    previous = resolved("medium_cargo", "S", "legacy")
    book = snapshot(empty, manual, previous)
    assert markets_role_context.resolve(book, "laser_mining", (1,)).status == "unknown"
    assert markets_role_context.resolve(book, "bulk_cargo", (1,)).pad_origin == "user"
    assert markets_role_context.resolve(book, "medium_cargo", (1,)).pad_origin == "legacy"
    assert markets_role_context.resolve(None, "bulk_cargo", (1,)).status == "pending"
    bad = replace(manual, mode="pinned", reasons=("configuration_unavailable",))
    assert markets_role_context.resolve(snapshot(bad), "bulk_cargo", (2,)).status == "unavailable"


def test_unknown_role_never_uses_nearby_or_its_unrestricted_cache(delayed, monkeypatch):  # noqa: F811
    found = delayed.panel
    bind(delayed, monkeypatch, snapshot(resolved("laser_mining")))
    calls = delayed.calls
    found.pad_box.setCurrentIndex(found.pad_box.findData("role:laser_mining"))
    assert found._role_pad_unknown() and found.around is None
    calls.clear()
    found.show_system(42, "Synthetic")
    result = delayed.requests[-1][1]()
    assert [item[0] for item in calls] == ["here"]
    assert found._apply_here(result)
    before = len(delayed.requests)
    found.request_around(force=True)
    assert len(delayed.requests) == before
    assert found._selected_role().status == "unknown"
    found.pad_box.setCurrentIndex(found.pad_box.findData("all"))
    assert not found._role_pad_unknown()
    assert len(delayed.requests) > before


def test_late_reply_rejected_for_different_roles_with_same_pad(delayed, monkeypatch):  # noqa: F811
    found = delayed.panel
    state = bind(delayed, monkeypatch, snapshot(resolved("laser_mining", "M"), resolved("bulk_cargo", "M")))
    found.pad_box.setCurrentIndex(found.pad_box.findData("role:laser_mining"))
    old = delayed.requests[-1][1]()
    assert old.context.role_context.role == "laser_mining"
    found.pad_box.setCurrentIndex(found.pad_box.findData("role:bulk_cargo"))
    assert old.context.pad == found._effective_pad() == "M"
    found._apply_around(old)
    assert found.around is None
    current = delayed.requests[-1][1]()
    found._apply_around(current)
    assert found.around is current.around
    state["book"] = snapshot(resolved("laser_mining", "M"), resolved("bulk_cargo", "L"))
    state["revision"] = (2,)
    assert not found._current_market_context(current.context, around=True)
    found.role_snapshot_changed()
    assert found.around is None


def test_choice_is_local_and_navigation_resets_it(delayed, monkeypatch):  # noqa: F811
    found, main = delayed.panel, delayed.main
    bind(delayed, monkeypatch, snapshot(resolved("laser_mining", "M")))
    saved = []
    monkeypatch.setattr(main, "_persist", lambda *args: saved.append(args))
    found.pad_box.setCurrentIndex(found.pad_box.findData("role:laser_mining"))
    assert found._effective_pad() == "M" and found._global_pad() == "L"
    assert saved == []
    found.show_system(43, "Other")
    assert found._pad_choice == "global" and found._effective_pad() == "L"


def test_pending_snapshot_retires_nearby_without_changing_the_role(delayed, monkeypatch):  # noqa: F811
    found = delayed.panel
    state = bind(delayed, monkeypatch, snapshot(resolved("laser_mining", "M")))
    found.pad_box.setCurrentIndex(found.pad_box.findData("role:laser_mining"))
    old = delayed.requests[-1][1]()
    found._apply_around(old)
    assert found.around is not None
    state["book"] = None
    state["revision"] = (2,)
    assert found.role_snapshot_changed()
    assert found._pad_choice == "role:laser_mining" and found.around is None
    assert found._selected_role().status == "pending"
    found._apply_around(old)
    assert found.around is None
    before = len(delayed.requests)
    assert not found.role_snapshot_changed()
    assert len(delayed.requests) == before


def test_same_role_same_pad_with_new_provenance_rejects_old_reply(delayed, monkeypatch):  # noqa: F811
    found = delayed.panel
    state = bind(delayed, monkeypatch, snapshot(resolved("laser_mining", "M")))
    found.pad_box.setCurrentIndex(found.pad_box.findData("role:laser_mining"))
    old = delayed.requests[-1][1]()
    state["book"] = snapshot(resolved("laser_mining", "M", "legacy"))
    state["revision"] = (2,)
    assert old.context.pad == found._effective_pad() == "M"
    found._apply_around(old)
    assert found.around is None
    assert found.role_snapshot_changed()
    assert found._selected_role().pad_origin == "legacy"


def test_all_five_roles_are_explicit_and_end_keeps_all_pads(delayed):  # noqa: F811
    found = delayed.panel
    values = [found.pad_box.itemData(index) for index in range(found.pad_box.count())]
    assert all("role:" + role in values for role in ship_roles.ROLE_KEYS)
    assert values[-1] == "all"


def test_unknown_role_does_not_restore_nearby_cache(delayed, monkeypatch):  # noqa: F811
    found = delayed.panel
    bind(delayed, monkeypatch, snapshot(resolved("laser_mining")))
    cache = SheetCache()
    key = ProjectionKey(42, "synthetic")
    found.set_cache(cache, lambda: key)
    found._cache_key = key
    found._here_source_revision = cache.source_revision(42, "markets:here")
    found._around_source_revision = cache.source_revision(42, found._around_section(50))
    found._retain_here()
    found._retain_around()
    found.pad_box.setCurrentIndex(found.pad_box.findData("role:laser_mining"))
    sections = []
    get = cache.get

    def capture(cache_key, section, **kwargs):
        sections.append(section)
        return get(cache_key, section, **kwargs)

    monkeypatch.setattr(cache, "get", capture)
    found._restore_cached(key)
    assert "markets:here" in sections
    assert not any(section.startswith("markets:around") for section in sections)
    assert found.around is None


def test_native_name_comes_from_the_exact_received_ship(conn, settings):
    from emerit import ship_role_reader
    from emerit.rules import load_rules
    from tests.test_fleet import add, base, read
    from tests.test_ship_role_reader import MOMENT, _roles, _store

    add(conn, base() + [("SetUserShipName", {"ShipID": 1, "UserShipName": "Synthetic ship", "UserShipId": "TEST-1"})])
    key = read(conn)["selected"]["selection_key"]
    config = ship_roles.RoleConfig(
        "laser_mining", "follow_latest", key, overrides=(("pad", ship_roles.EvidenceValue("M", "user")),)
    )
    _store(conn, _roles(ship_roles.convert_legacy(), laser_mining=config))
    book = ship_role_reader.load(conn, settings, load_rules(), MOMENT)
    role = markets_role_context.resolve(book, "laser_mining", (1,))
    assert role.status == "known" and role.pad == "M"
    assert role.ship_key == key and role.ship_name == "Synthetic ship" and role.ship_ident == "TEST-1"
    assert role.reference_at == read(conn)["selected"]["loadout_ref"]["timestamp"]


def test_role_input_changes_between_snapshot_and_stamp_never_requests_nearby(delayed, monkeypatch):  # noqa: F811
    found, engine = delayed.panel, delayed.main.engine
    book = snapshot(resolved("laser_mining", "M"))
    state = {"generation": (0, 1, 1), "once": True}

    def read_snapshot():
        if state["once"]:
            state["once"] = False
            state["generation"] = (0, 2, 1)
            return book
        return None

    monkeypatch.setattr(engine, "role_snapshot", read_snapshot, raising=False)
    monkeypatch.setattr(engine, "role_editor_generation", lambda: state["generation"], raising=False)
    monkeypatch.setattr(engine, "role_context_stamp", lambda: ("pending", 0, 2), raising=False)
    found.pad_box.setCurrentIndex(found.pad_box.findData("role:laser_mining"))
    assert found._selected_role().status == "pending" and found.around is None
    delayed.calls.clear()
    found.show_system(42, "Synthetic")
    result = delayed.requests[-1][1]()
    assert [call[0] for call in delayed.calls] == ["here"]
    assert found._apply_here(result)
    before = len(delayed.requests)
    found.request_around(force=True)
    assert len(delayed.requests) == before and found.around is None


def test_already_queued_nearby_never_runs_when_role_becomes_pending(delayed, monkeypatch):  # noqa: F811
    found = delayed.panel
    state = bind(delayed, monkeypatch, snapshot(resolved("laser_mining", "M")))
    found.pad_box.setCurrentIndex(found.pad_box.findData("role:laser_mining"))
    compute = delayed.requests[-1][1]
    state["book"] = None
    state["revision"] = (2,)
    delayed.calls.clear()
    old = compute()
    assert not delayed.calls and old.around is None
    found._apply_around(old)
    assert found.around is None


def test_unknown_ship_pad_preserves_local_quotes_without_confirming_access():
    from emerit import markets
    from emerit.app import markets_view
    from emerit.i18n import tr
    from tests.test_markets_location import NOW, STAMP

    station = markets.Market(1, "Synthetic", "Coriolis", "L", seen_at=STAMP)
    listings = [markets.Listing(1, "platinum", 100, demand=20, seen_at=STAMP)]
    assert station.pad_fits(None) is True
    assert station.pad_fits(markets.UNKNOWN_SHIP_PAD) is None
    lines = markets.board([station], listings, now=NOW, max_age_hours=720, required_pad=markets.UNKNOWN_SHIP_PAD)
    assert len(lines) == 1 and lines[0].sell.price == 100
    groups = markets_view.chips([station], NOW, max_age_hours=720, required_pad=markets.UNKNOWN_SHIP_PAD)
    chip = groups["fresh"][0]
    assert tr(markets_view.SHIP_PAD_UNKNOWN_WORDS) in chip["text"]
    assert tr(markets_view.SHIP_PAD_UNKNOWN_WORDS) in chip["tip"]
    shown = markets_view.table(
        lines,
        None,
        side="sell",
        ores=False,
        means={},
        now=NOW,
        max_age_hours=720,
        required_pad=markets.UNKNOWN_SHIP_PAD,
    )
    row = shown["rows"][0]["cells"]
    for column in (markets_view.SELL, markets_view.BUYER, markets_view.SELL_LOCATION):
        assert tr(markets_view.SHIP_PAD_UNKNOWN_WORDS) in row[shown["columns"].index(column)][2]


def test_received_equipment_name_and_date_are_visible_in_role_note(delayed, monkeypatch):  # noqa: F811
    from emerit import i18n
    from emerit.combat_present import _stamp

    timestamp = "2026-11-04T21:25:31Z"
    role = replace(
        resolved("laser_mining", "M"),
        mode="pinned",
        ship_key=("x", "y", 7, "z"),
        reference=SimpleNamespace(timestamp=timestamp),
    )
    book = snapshot(role)
    book.ship_labels = (("laser_mining", "Synthetic ship", "TEST-1"),)
    bind(delayed, monkeypatch, book)
    found = delayed.panel
    found.pad_box.setCurrentIndex(found.pad_box.findData("role:laser_mining"))
    assert "Synthetic ship" in found.pad_note.text() and "TEST-1" in found.pad_note.text()
    prefix = "Équipement du " if i18n.current() == "fr" else "Loadout from "
    assert prefix + _stamp(timestamp) in found.pad_note.text()


def test_local_pad_uses_one_role_snapshot_across_known_to_pending(delayed, monkeypatch):  # noqa: F811
    from emerit import markets

    found = delayed.panel
    known = markets_role_context.resolve(snapshot(resolved("laser_mining", "M")), "laser_mining", (1,))
    pending = markets_role_context.resolve(None, "laser_mining", (2,))
    found._pad_choice = "role:laser_mining"
    calls = []

    def changing(_choice=None):
        calls.append(True)
        return known if len(calls) == 1 else pending

    monkeypatch.setattr(found, "_selected_role", changing)
    assert found._local_pad() == "M" and len(calls) == 1
    calls.clear()

    def changed(_choice=None):
        calls.append(True)
        return pending if len(calls) == 1 else known

    monkeypatch.setattr(found, "_selected_role", changed)
    assert found._local_pad() == markets.UNKNOWN_SHIP_PAD and len(calls) == 1


def test_request_context_uses_one_role_receipt_for_pad_and_identity(delayed, monkeypatch):  # noqa: F811
    found = delayed.panel
    known = markets_role_context.resolve(snapshot(resolved("laser_mining", "M")), "laser_mining", (1,))
    pending = markets_role_context.resolve(None, "laser_mining", (2,))
    found._pad_choice = "role:laser_mining"
    calls = []

    def changing(_choice=None):
        calls.append(True)
        return known if len(calls) == 1 else pending

    monkeypatch.setattr(found, "_selected_role", changing)
    context = found._market_context(around=True)
    assert context.role_context == known and context.pad == "M" and len(calls) == 1
