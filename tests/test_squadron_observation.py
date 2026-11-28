# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded, attributable squadron observations use synthetic latest journals only."""

from __future__ import annotations

import json
import os
import stat
import threading
from dataclasses import FrozenInstanceError
from pathlib import Path
from types import SimpleNamespace

import pytest

from emerit.journal import identity

COMMANDER = "SYNTHETIC Commander é Ω"
NAME = "  SYNTHETIC <b>escadron</b> & Ω  "
STAMP = "2026-10-24T16:00:01Z"


def NEVER():
    return False


def anchor(*, event="LoadGame", name=COMMANDER, fid="F-SYNTHETIC"):
    return {"event": event, "Name" if event == "Commander" else "Commander": name, "FID": fid}


def squad(*, event="SquadronStartup", name=NAME, timestamp=STAMP, **fields):
    return {"event": event, "SquadronName": name, "timestamp": timestamp, **fields}


def write(folder, events=None, *, sequence=1, raw=None):
    path = folder / f"Journal.2026-10-24T160000.{sequence:02d}.log"
    if raw is None:
        raw = "".join(json.dumps(event, ensure_ascii=False) + "\n" for event in events).encode("utf-8")
    path.write_bytes(raw)
    return path


def observe(folder, *, commander=COMMANDER, stopped=NEVER):
    return identity.squadron_observation(folder, commander_name=commander, stopped=stopped)


def unknown(result):
    assert result == identity.SquadronObservation("unknown")


@pytest.mark.parametrize("event", ["Commander", "LoadGame"])
@pytest.mark.parametrize("identifier", [None, "valid", 7, {"not": "an ID"}])
def test_exact_name_is_private_frozen_and_independent_of_optional_squadron_id(tmp_path, event, identifier, caplog):
    path = write(tmp_path, [anchor(event=event, name="  SYNTHETIC\t Commander é Ω "), squad(SquadronID=identifier)])
    before = path.read_bytes()
    result = observe(tmp_path)
    assert result == identity.SquadronObservation("observed", NAME, STAMP)
    assert not hasattr(result, "__dict__")
    assert set(result.__slots__) == {"state", "name", "event_at"}
    with pytest.raises(FrozenInstanceError):
        result.name = "changed"
    assert path.read_bytes() == before and caplog.records == []


@pytest.mark.parametrize("ending", ["LeftSquadron", "KickedFromSquadron", "DisbandedSquadron"])
@pytest.mark.parametrize("rejoin", [False, True])
def test_physical_order_accepts_late_endings_and_a_later_valid_rejoin(tmp_path, ending, rejoin):
    events = [anchor(), squad(timestamp="2026-10-25T12:00:00Z"), {"event": ending, "timestamp": STAMP}]
    if rejoin:
        events.append(squad(event="JoinedSquadron", name="SYNTHETIC new", timestamp=STAMP))
    write(tmp_path, events)
    expected = (
        identity.SquadronObservation("observed", "SYNTHETIC new", STAMP)
        if rejoin
        else identity.SquadronObservation("ended", event_at=STAMP)
    )
    assert observe(tmp_path) == expected


@pytest.mark.parametrize("timestamp", [None, "", "not a date", 7, True, {}, []])
@pytest.mark.parametrize("ending", [False, True])
def test_missing_or_malformed_event_date_does_not_invent_a_read_time(tmp_path, timestamp, ending):
    event = {"event": "LeftSquadron", "timestamp": timestamp} if ending else squad(timestamp=timestamp)
    write(tmp_path, [anchor(), event])
    assert observe(tmp_path) == identity.SquadronObservation(
        "ended" if ending else "observed", None if ending else NAME
    )


def test_timezone_is_canonical_and_equal_or_backwards_dates_never_reorder_lines(tmp_path):
    write(tmp_path, [anchor(), squad(), squad(name="SYNTHETIC last", timestamp="2026-10-23T18:00:01+02:00")])
    assert observe(tmp_path) == identity.SquadronObservation("observed", "SYNTHETIC last", "2026-10-23T16:00:01Z")


@pytest.mark.parametrize("bad_name", [None, "", "  \t", 7, True, {}, [], "\ud800"])
def test_malformed_later_membership_never_resurrects_an_older_name(tmp_path, bad_name):
    raw = "".join(json.dumps(event) + "\n" for event in [anchor(), squad(), squad(name=bad_name)]).encode()
    write(tmp_path, raw=raw)
    unknown(observe(tmp_path))


@pytest.mark.parametrize(
    "tail",
    [b'{"event":', b"{}", b"[]\n", b'{"event":"Music","event":"Music"}\n', b'{"event":"Music","x":NaN}\n', b"\xff\n"],
)
def test_incomplete_invalid_or_ambiguous_json_after_a_name_invalidates_the_complete_file(tmp_path, tail):
    path = write(tmp_path, [anchor(), squad()])
    path.write_bytes(path.read_bytes() + tail)
    unknown(observe(tmp_path))


@pytest.mark.parametrize(
    "events",
    [
        [squad()],
        [squad(), anchor()],
        [anchor(fid=None), squad()],
        [anchor(fid=" "), squad()],
        [anchor(fid=7), squad()],
        [anchor(fid="x" * 257), squad()],
        [anchor(name="SYNTHETIC other"), squad()],
        [anchor(), squad(), anchor(fid="F-OTHER")],
        [anchor(), squad(), anchor(name="SYNTHETIC other")],
        [anchor(), squad(), {"event": "NewCommander"}],
        [anchor(), squad(), {"event": "ClearSavedGame"}],
        [anchor(), {"event": "SquadronStartup", "SquadronID": "123"}],
    ],
)
def test_owner_must_be_proved_in_this_complete_file_without_cross_session_inference(tmp_path, events):
    write(tmp_path, events)
    unknown(observe(tmp_path))


@pytest.mark.parametrize("value", [None, "", " \t", 7, True, b"private", []])
def test_unreceived_commander_adds_no_filesystem_acquisition(tmp_path, monkeypatch, value):
    monkeypatch.setattr(identity.os, "scandir", lambda *_: pytest.fail("No commander was received"))
    unknown(observe(tmp_path, commander=value))


@pytest.mark.parametrize("kind", ["directory", "unreadable", "reparse"])
@pytest.mark.parametrize("phase", ["initial", "second_enumeration"])
def test_newest_name_is_chosen_before_qualification_without_older_fallback(tmp_path, monkeypatch, kind, phase):
    old = write(tmp_path, [anchor(), squad()], sequence=1)
    latest = tmp_path / "Journal.2026-10-24T160000.02.log"
    original_open, original_latest, original_stat = Path.open, identity._squadron_latest, Path.stat
    opened, scans = [], []

    def introduce():
        if kind == "directory":
            latest.mkdir()
        else:
            raw = "".join(json.dumps(event, ensure_ascii=False) + "\n" for event in [anchor(), squad()]).encode("utf-8")
            with original_open(latest, "wb") as stream:
                stream.write(raw)

    def opening(path, *args, **kwargs):
        opened.append(path)
        if path == latest and kind == "unreadable":
            raise PermissionError("PRIVATE synthetic denial")
        return original_open(path, *args, **kwargs)

    def scanning(folder, stopped):
        scans.append(folder)
        if phase == "second_enumeration" and len(scans) == 2:
            introduce()
        return original_latest(folder, stopped)

    def metadata(path, *args, **kwargs):
        result = original_stat(path, *args, **kwargs)
        if path == latest and kind == "reparse":
            return SimpleNamespace(
                st_mode=result.st_mode,
                st_dev=result.st_dev,
                st_ino=result.st_ino,
                st_size=result.st_size,
                st_mtime_ns=result.st_mtime_ns,
                st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT,
            )
        return result

    if phase == "initial":
        introduce()
    monkeypatch.setattr(Path, "open", opening)
    monkeypatch.setattr(Path, "stat", metadata)
    monkeypatch.setattr(identity, "_squadron_latest", scanning)
    unknown(observe(tmp_path))
    assert (old in opened) is (phase == "second_enumeration")
    assert len(opened) == (1 if phase == "second_enumeration" or kind == "unreadable" else 0)


@pytest.mark.parametrize("budget", ["directory", "bytes", "lines", "line_bytes", "name"])
@pytest.mark.parametrize("over", [False, True])
def test_each_physical_budget_admits_its_exact_boundary_and_refuses_excess(tmp_path, monkeypatch, budget, over):
    path = write(tmp_path, [anchor(), squad()])
    if budget == "directory":
        (tmp_path / "unrelated entry").mkdir()
        monkeypatch.setattr(identity, "SQUADRON_MAX_DIRECTORY_ENTRIES", 1 if over else 2)
    elif budget == "bytes":
        monkeypatch.setattr(identity, "SQUADRON_MAX_READ_BYTES", path.stat().st_size - int(over))
    elif budget == "lines":
        monkeypatch.setattr(identity, "SQUADRON_MAX_LINES", 1 if over else 2)
    elif budget == "line_bytes":
        maximum = max(map(len, path.read_bytes().splitlines(keepends=True)))
        monkeypatch.setattr(identity, "SQUADRON_MAX_LINE_BYTES", maximum - int(over))
    else:
        monkeypatch.setattr(identity, "SQUADRON_MAX_NAME_CHARS", len(NAME) - int(over))
    result = observe(tmp_path)
    if over:
        unknown(result)
    else:
        assert result == identity.SquadronObservation("observed", NAME, STAMP)


@pytest.mark.parametrize("change", ["extend", "replace", "remove"])
def test_file_changes_after_open_are_unknown_without_a_retry(tmp_path, monkeypatch, change):
    path = write(tmp_path, [anchor(), squad()])
    original_fstat, original_stat = identity.os.fstat, Path.stat
    calls, path_calls, mutations = [], [], []

    def fstat(fd):
        calls.append(fd)
        if len(calls) == 2 and change == "extend":
            with path.open("ab") as stream:
                stream.write(b'{"event":"Music"}\n')
            mutations.append(change)
        return original_fstat(fd)

    def metadata(received, *args, **kwargs):
        if received == path:
            path_calls.append(received)
            if len(path_calls) == 2 and change != "extend":
                path.unlink()
                if change == "replace":
                    write(tmp_path, [anchor(), squad(name="SYNTHETIC replacement")])
                mutations.append(change)
        return original_stat(received, *args, **kwargs)

    monkeypatch.setattr(identity.os, "fstat", fstat)
    monkeypatch.setattr(Path, "stat", metadata)
    unknown(observe(tmp_path))
    assert len(calls) == 2 and mutations == [change]


def test_a_handle_different_from_the_qualified_path_is_not_read(tmp_path, monkeypatch):
    path = write(tmp_path, [anchor(), squad()])
    other = write(tmp_path, [anchor(), squad(name="SYNTHETIC external")], sequence=0)
    original = Path.open
    reads = []

    class Handle:
        def __enter__(self):
            self.stream = original(other, "rb")
            return self

        def __exit__(self, *args):
            self.stream.close()

        def fileno(self):
            return self.stream.fileno()

        def readline(self, _limit):
            reads.append(True)
            pytest.fail("The mismatched handle must not be read")

    monkeypatch.setattr(
        Path, "open", lambda received, *a, **k: Handle() if received == path else original(received, *a, **k)
    )
    unknown(observe(tmp_path))
    assert reads == []


@pytest.mark.parametrize("phase", ["first_scan", "first_stat", "first_fstat", "last_fstat", "second_scan"])
@pytest.mark.parametrize("raises", [False, True])
def test_cooperative_stop_is_received_after_access_including_its_exception(tmp_path, monkeypatch, phase, raises):
    write(tmp_path, [anchor(), squad()])
    stopped, counts = threading.Event(), {"scan": 0, "stat": 0, "fstat": 0}

    def changed(key, original):
        def call(*args, **kwargs):
            counts[key] += 1
            targeted = (key, counts[key]) == {
                "first_scan": ("scan", 1),
                "first_stat": ("stat", 1),
                "first_fstat": ("fstat", 1),
                "last_fstat": ("fstat", 2),
                "second_scan": ("scan", 2),
            }[phase]
            result = original(*args, **kwargs)
            if targeted:
                stopped.set()
                if raises:
                    raise OSError("PRIVATE stopped access")
            return result

        return call

    monkeypatch.setattr(identity, "_squadron_latest", changed("scan", identity._squadron_latest))
    monkeypatch.setattr(Path, "stat", changed("stat", Path.stat))
    monkeypatch.setattr(os, "fstat", changed("fstat", os.fstat))
    unknown(observe(tmp_path, stopped=stopped.is_set))
    assert stopped.is_set()


def test_absent_or_continuation_only_latest_file_is_unknown_without_historical_owner(tmp_path):
    unknown(observe(tmp_path))
    write(tmp_path, [anchor(), squad()])
    write(tmp_path, [squad()], sequence=2)
    unknown(observe(tmp_path))


@pytest.mark.parametrize("change", ["extend", "replace"])
def test_same_latest_name_changed_during_second_enumeration_is_requalified(tmp_path, monkeypatch, change):
    path = write(tmp_path, [anchor(), squad()])
    original_latest = identity._squadron_latest
    scans, mutations = [], []

    def scanning(folder, stopped):
        scans.append(folder)
        if len(scans) == 2:
            if change == "extend":
                with path.open("ab") as stream:
                    stream.write(b'{"event":"Music"}\n')
            else:
                path.unlink()
                write(tmp_path, [anchor(), squad(name="SYNTHETIC replacement")])
            mutations.append(change)
        return original_latest(folder, stopped)

    monkeypatch.setattr(identity, "_squadron_latest", scanning)
    unknown(observe(tmp_path))
    assert len(scans) == 2 and mutations == [change]


@pytest.mark.parametrize("tail", [{}, *({"event": value} for value in (None, "", " \t", 7, True, [], {}))])
def test_a_complete_object_without_a_valid_event_key_invalidates_an_earlier_name(tmp_path, tail):
    path = write(tmp_path, [anchor(), squad()])
    with path.open("ab") as handle:
        handle.write((json.dumps(tail) + "\n").encode("utf-8"))
    unknown(observe(tmp_path))


@pytest.mark.parametrize("number,finite", [(b"1e999", False), (b"-1e999", False), (b"1e308", True), (b"-2.5", True)])
def test_json_float_overflow_is_refused_while_finite_unrelated_values_remain_valid(tmp_path, number, finite):
    path = write(tmp_path, [anchor(), squad()])
    with path.open("ab") as handle:
        handle.write(b'{"event":"Music","value":' + number + b"}\n")
    result = observe(tmp_path)
    if finite:
        assert result == identity.SquadronObservation("observed", NAME, STAMP)
    else:
        unknown(result)
