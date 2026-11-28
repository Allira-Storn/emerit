# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""Bounded, content-addressed evidence for the system addresses in a complete local archive."""

from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
import struct
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

from emerit.storage import usage

log = logging.getLogger(__name__)
# A larger source still replays normally. Only its optional address index is omitted.
MAX_ADDRESSES = 250_000
_ADDRESS = struct.Struct(">Q")
_DOMAIN = b"emerit-archive-addresses-v1\0"


def file_digest(path: Path) -> bytes | None:
    try:
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").digest()
    except OSError:
        return None


def _stamp(stat: os.stat_result) -> tuple[int, ...]:
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def hold_verified(stack, path: Path, expected: bytes) -> tuple[int, ...] | None:
    try:
        stream = stack.enter_context(usage.open_stable_reader(path))
        named = path.stat()
        if not os.path.samestat(os.fstat(stream.fileno()), named):
            return None
        before = _stamp(named)
        if hashlib.file_digest(stream, "sha256").digest() == expected and _stamp(path.stat()) == before:
            return before
    except OSError:
        pass
    return None


def still_held(path: Path, stamp: tuple[int, ...]) -> bool:
    try:
        return _stamp(path.stat()) == stamp
    except OSError:
        return False


def _seal(source: bytes, payload: bytes) -> bytes:
    return hashlib.sha256(_DOMAIN + source + payload).digest()


class FileRead:
    """Digest the compressed bytes read by BZ2File and collect addresses before zone selection."""

    def __init__(self, stream: BinaryIO, *, index_addresses: bool = True):
        self.stream = stream
        self.digest = hashlib.sha256()
        self.addresses: set[int] | None = set() if index_addresses else None

    def read(self, size: int = -1) -> bytes:
        block = self.stream.read(size)
        self.digest.update(block)
        return block

    def seekable(self) -> bool:
        return False

    def observe(self, address: int) -> None:
        if self.addresses is None:
            return
        if address.bit_length() > 64:
            self.addresses = None
            return
        self.addresses.add(address)
        if len(self.addresses) > MAX_ADDRESSES:
            self.addresses = None


@dataclass
class FileChecks:
    """Files verified in one replay, including independently checked negative results."""

    available: dict[Path, bytes | None] = field(default_factory=dict)
    checked: dict[Path, bytes] = field(default_factory=dict)
    indexes: dict[Path, bytes] = field(default_factory=dict)
    index_addresses: bool = True

    def finish(self, path: Path, source: FileRead) -> None:
        self.checked[path] = source.digest.digest()
        if source.addresses is not None:
            packed = b"".join(_ADDRESS.pack(value) for value in sorted(source.addresses))
            self.indexes[path] = zlib.compress(packed, level=1)

    def excludes(self, conn: sqlite3.Connection, path: Path, zone: set[int]) -> bool:
        source = self.available.get(path)
        if source is None:
            return False
        bound = MAX_ADDRESSES * _ADDRESS.size
        try:
            row = conn.execute(
                "SELECT payload,seal FROM archive_file_indexes WHERE day=? AND name=? AND source=?"
                " AND length(payload)<=? AND length(seal)=32",
                (path.parent.name, path.name, source, bound + 2048),
            ).fetchone()
        except sqlite3.Error as exc:
            log.warning("archive_index unavailable file=%s reason=%s", path.name, type(exc).__name__)
            return False
        if row is None:
            return False
        payload, seal = row
        if type(payload) is not bytes or _seal(source, payload) != seal:
            return False
        decoder = zlib.decompressobj()
        try:
            packed = decoder.decompress(payload, bound + 1)
        except zlib.error:
            return False
        if not decoder.eof or decoder.unused_data or len(packed) > bound or len(packed) % _ADDRESS.size:
            return False
        if not zone.isdisjoint(value for (value,) in _ADDRESS.iter_unpack(packed)):
            return False
        self.checked[path] = source
        return True

    def save(self, conn: sqlite3.Connection, confirmed: dict[Path, bytes]) -> None:
        for path, payload in self.indexes.items():
            source = confirmed.get(path)
            if source is None:
                continue
            conn.execute(
                "INSERT INTO archive_file_indexes(day,name,source,payload,seal) VALUES (?,?,?,?,?)"
                " ON CONFLICT(day,name) DO UPDATE SET source=excluded.source,payload=excluded.payload,"
                " seal=excluded.seal",
                (path.parent.name, path.name, source, payload, _seal(source, payload)),
            )
