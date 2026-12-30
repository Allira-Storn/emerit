# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""Connection leases and conservative native database replacement.

The stable lease file is never removed. Windows replacement additionally
excludes ordinary SQLite clients which do not participate in those leases.
"""

from __future__ import annotations

import ctypes
import os
import time
from pathlib import Path
from typing import Any, BinaryIO


class UsageError(RuntimeError):
    """A database cannot be replaced safely right now."""


class LeaseBusy(UsageError):
    """Another holder currently has an incompatible operating-system lease."""


class DatabaseChanged(UsageError):
    """The database changed during an opening handoff."""


def database_identity(path: Path) -> tuple[int, int] | None:
    try:
        info = canonical(path).stat(follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not info.st_ino:
        raise UsageError("The database identity is unavailable")
    return info.st_dev, info.st_ino


def canonical(path: Path) -> Path:
    absolute = Path(os.path.abspath(path))
    for part in (absolute, *absolute.parents):
        if part.exists() and (part.is_symlink() or part.is_junction()):
            raise UsageError("Linked database locations are not supported")
    resolved = absolute.resolve()
    if os.path.normcase(str(absolute)) != os.path.normcase(str(resolved)):
        raise UsageError("The database location changed")
    if resolved.exists() and (not resolved.is_file() or resolved.stat().st_nlink != 1):
        raise UsageError("The database must be a single regular file")
    return Path(os.path.normcase(str(resolved)))


if os.name == "nt":
    from ctypes import wintypes

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    _kernel.CreateFileW.restype = wintypes.HANDLE
    _kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel.CloseHandle.restype = wintypes.BOOL

    class _Overlapped(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_size_t),
            ("InternalHigh", ctypes.c_size_t),
            ("Offset", wintypes.DWORD),
            ("OffsetHigh", wintypes.DWORD),
            ("hEvent", wintypes.HANDLE),
        ]

    _kernel.LockFileEx.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_Overlapped),
    ]
    _kernel.LockFileEx.restype = wintypes.BOOL
    _kernel.UnlockFileEx.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_Overlapped),
    ]
    _kernel.UnlockFileEx.restype = wintypes.BOOL
    _kernel.SetFileInformationByHandle.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    _kernel.SetFileInformationByHandle.restype = wintypes.BOOL

    class _FileInfo(ctypes.Structure):
        _fields_ = [
            ("attributes", wintypes.DWORD),
            ("created", wintypes.FILETIME),
            ("accessed", wintypes.FILETIME),
            ("written", wintypes.FILETIME),
            ("volume", wintypes.DWORD),
            ("size_high", wintypes.DWORD),
            ("size_low", wintypes.DWORD),
            ("links", wintypes.DWORD),
            ("index_high", wintypes.DWORD),
            ("index_low", wintypes.DWORD),
        ]

    _kernel.GetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.POINTER(_FileInfo)]
    _kernel.GetFileInformationByHandle.restype = wintypes.BOOL
    _INVALID = ctypes.c_void_p(-1).value


def _handle_identity(handle: Any, path: Path) -> tuple[int, int]:
    info = _FileInfo()
    if not _kernel.GetFileInformationByHandle(handle, ctypes.byref(info)):
        raise UsageError("The database identity is unavailable")
    index = (info.index_high << 32) | info.index_low
    if info.links != 1 or info.attributes & 0x400 or canonical(path).stat().st_ino != index:
        raise UsageError("The database identity changed")
    return info.volume, index


class Lease:
    """One system-held lease, bound to one canonical database name."""

    def __init__(self, path: Path, *, exclusive: bool = False, timeout: float = 2.0) -> None:
        self.path = canonical(path)
        self.exclusive = exclusive
        self.closed = False
        self.handle: Any = None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock = self.path.with_name(self.path.name + ".usage.lock")
        canonical(lock)
        deadline = time.monotonic() + max(0.0, timeout)
        if os.name == "nt":
            self.handle = _kernel.CreateFileW(str(lock), 0xC0000000, 3, None, 4, 0x80, None)
            if self.handle == _INVALID:
                self.handle = None
                raise UsageError("The database usage guard is unavailable")
            self._overlapped = _Overlapped()
            try:
                _handle_identity(self.handle, lock)
            except BaseException:
                _kernel.CloseHandle(self.handle)
                self.handle = None
                self.closed = True
                raise
            flags = 1 | (2 if exclusive else 0)
            while not _kernel.LockFileEx(self.handle, flags, 0, 1, 0, ctypes.byref(self._overlapped)):
                code = ctypes.get_last_error()
                if code not in (32, 33) or time.monotonic() >= deadline:
                    _kernel.CloseHandle(self.handle)
                    self.handle = None
                    self.closed = True
                    if code in (32, 33):
                        raise LeaseBusy("The database is in use")
                    raise UsageError("The database is in use")
                time.sleep(min(0.05, max(0, deadline - time.monotonic())))
        else:
            import fcntl

            self.handle = lock.open("a+b")
            while True:
                try:
                    fcntl.flock(self.handle, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        self.handle.close()
                        self.closed = True
                        raise LeaseBusy("The database is in use") from None
                    time.sleep(min(0.05, max(0, deadline - time.monotonic())))

    def permits(self, path: Path) -> bool:
        return self.exclusive and not self.closed and self.handle is not None and canonical(path) == self.path

    def close(self) -> None:
        if self.closed:
            return
        if self.handle is not None:
            if os.name == "nt":
                if not _kernel.UnlockFileEx(self.handle, 0, 1, 0, ctypes.byref(self._overlapped)):
                    raise UsageError("The database usage guard could not be released")
                if not _kernel.CloseHandle(self.handle):
                    raise UsageError("The database usage guard could not be closed")
            else:
                self.handle.close()
        self.handle = None
        self.closed = True

    def __enter__(self) -> Lease:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()


class NativeGuard:
    """Deny write access; the second phase also excludes ordinary SQLite readers."""

    def __init__(self, path: Path, *, delete: bool = False) -> None:
        if os.name != "nt":
            raise UsageError("Replacing an existing database is only supported on Windows")
        self.path = canonical(path)
        self.stamp = self.path.stat().st_ino
        self.handle = _kernel.CreateFileW(
            str(self.path), 0x80000000 | (0x10000 if delete else 0), 5, None, 3, 0x80, None
        )
        if self.handle == _INVALID:
            self.handle = None
            if ctypes.get_last_error() in (32, 33):
                raise LeaseBusy("The database is in use")
            raise UsageError("The database is in use")
        try:
            self.identity = _handle_identity(self.handle, self.path)
            self.verify()
        except BaseException:
            self.close()
            raise

    def verify(self) -> None:
        if (
            self.handle is None
            or canonical(self.path).stat().st_ino != self.stamp
            or _handle_identity(self.handle, self.path) != self.identity
        ):
            raise UsageError("The database identity changed")

    def close(self) -> None:
        if self.handle is not None:
            if not _kernel.CloseHandle(self.handle):
                raise UsageError("The database guard could not be closed")
            self.handle = None

    def __enter__(self) -> NativeGuard:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()


def open_stable_reader(path: Path) -> BinaryIO:
    """Read an existing file, denying concurrent writes and replacement on Windows until close."""
    if os.name != "nt":
        return path.open("rb")
    import msvcrt

    handle = _kernel.CreateFileW(str(path), 0x80000000, 1, None, 3, 0x80, None)
    if handle == _INVALID:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        _kernel.CloseHandle(handle)
        raise
    return os.fdopen(descriptor, "rb")


def _rename(source: NativeGuard, destination: Path, *, replace: bool) -> None:
    name = str(canonical(destination))

    class RenameInfo(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("RootDirectory", wintypes.HANDLE),
            ("FileNameLength", wintypes.DWORD),
            ("FileName", wintypes.WCHAR * (len(name) + 1)),
        ]

    info = RenameInfo(3 if replace else 0, None, len(name.encode("utf-16-le")), name)
    if not _kernel.SetFileInformationByHandle(source.handle, 22, ctypes.byref(info), ctypes.sizeof(info)):
        raise UsageError("The database could not be installed safely")


def install(stage: Path, destination: Path, *, frozen: NativeGuard | None, received: Any) -> None:
    """Exchange once, publishing the irreversible receipt before releasing guards."""
    if os.name != "nt":
        if frozen is not None or destination.exists():
            raise UsageError("Replacing an existing database is only supported on Windows")
        # Linking, unlike replace(), does not overwrite a concurrently created target.
        os.link(stage, destination)
        received()
        try:
            stage.unlink()
        except OSError:
            pass
        return
    secondary = None
    source = None
    installed = False
    try:
        if frozen is not None:
            frozen.verify()
            secondary = NativeGuard(destination, delete=True)
            frozen.verify()
        source = NativeGuard(stage, delete=True)
        _rename(source, destination, replace=frozen is not None)
        installed = True
        received()
    finally:
        for guard in (source, secondary):
            if guard is not None:
                try:
                    guard.close()
                except UsageError:
                    if not installed:
                        raise
