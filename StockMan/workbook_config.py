# -*- coding: utf-8 -*-
# StockMan/workbook_config.py

"""
Central StockMan Workbook Locations & Coordinated Legacy Migration.

This module defines the canonical Central Excel Workbook paths and coordinates
thread-safe, cross-process migration from the legacy `StockMan_Portfolio.xlsx`
file to `FinanceManager_Data.xlsx` with SHA-256 and openpyxl verification.

Key Functions:
    • `migrate_legacy_workbook(...)`: Atomically copies and verifies the legacy workbook.
"""

import hashlib
import contextlib
import errno
import os
import shutil
import tempfile
import threading
import time
import zipfile

import openpyxl

try:  # Windows production path; fcntl keeps isolated tests portable.
    import msvcrt
except ImportError:  # pragma: no cover - non-Windows fallback
    msvcrt = None
    import fcntl

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(PROJECT_ROOT, "data")
PORTFOLIO_WORKBOOK_PATH = os.path.join(DATA_DIR, "FinanceManager_Data.xlsx")
LEGACY_PORTFOLIO_WORKBOOK_PATH = os.path.join(DATA_DIR, "StockMan_Portfolio.xlsx")

MIGRATION_WAIT_SECONDS = 8.0
MIGRATION_POLL_SECONDS = 0.05
_COPY_CHUNK_SIZE = 1024 * 1024
_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS = {}


def _sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        for chunk in iter(lambda: source.read(_COPY_CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.digest()


def _verify_workbook(path):
    """Validate ZIP integrity and that openpyxl can read at least one sheet."""
    with zipfile.ZipFile(path, "r") as archive:
        bad_member = archive.testzip()
        if bad_member is not None:
            raise ValueError(f"Corrupt XLSX archive member: {bad_member}")
    workbook = openpyxl.load_workbook(path, read_only=True, data_only=False)
    try:
        if not workbook.sheetnames:
            raise ValueError("Workbook contains no worksheets")
    finally:
        workbook.close()


def _thread_lock_for(target_path):
    key = os.path.normcase(os.path.abspath(target_path))
    with _THREAD_LOCKS_GUARD:
        return _THREAD_LOCKS.setdefault(key, threading.Lock())


def _try_os_lock(fd):
    os.lseek(fd, 0, os.SEEK_SET)
    if msvcrt is not None:
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EDEADLK) or getattr(exc, "winerror", None) in (33, 36):
                return False
            raise
    try:  # pragma: no cover - non-Windows fallback
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def _unlock_os_file(fd):
    os.lseek(fd, 0, os.SEEK_SET)
    if msvcrt is not None:
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:  # pragma: no cover - non-Windows fallback
        fcntl.flock(fd, fcntl.LOCK_UN)


@contextlib.contextmanager
def _migration_file_lock(lock_path, timeout, poll_interval):
    """Hold a persistent lock-file byte lock released automatically on process exit."""
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o666)
    locked = False
    try:
        if os.fstat(fd).st_size == 0:
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, b"\0")
            os.fsync(fd)
        deadline = time.monotonic() + max(0.0, float(timeout))
        while not locked:
            locked = _try_os_lock(fd)
            if locked:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Timed out waiting for workbook migration lock '{lock_path}'")
            time.sleep(min(max(0.001, poll_interval), remaining))
        yield
    finally:
        if locked:
            try:
                _unlock_os_file(fd)
            except OSError:
                pass
        os.close(fd)


def _acquire_migration_lock(fd, target_path, deadline, poll_interval):
    """Wait for the OS file lock, ending early if another process publishes target."""
    while True:
        if os.path.exists(target_path):
            return False
        if _try_os_lock(fd):
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Timed out waiting for workbook migration lock")
        time.sleep(min(max(0.001, poll_interval), remaining))


def migrate_legacy_workbook(
    target_path=None,
    legacy_path=None,
    *,
    wait_seconds=MIGRATION_WAIT_SECONDS,
    poll_interval=MIGRATION_POLL_SECONDS,
):
    """Atomically publish a verified copy of the legacy workbook if needed.

    A persistent destination-local lock file coordinates processes; the OS byte
    lock is released if its owner exits unexpectedly. A local thread lock also
    coordinates callers in this process. Copying and verification happen in a
    unique sibling temporary file; `os.link` publishes it atomically without
    replacing an existing destination.
    """
    target = os.path.abspath(os.fspath(target_path or PORTFOLIO_WORKBOOK_PATH))
    legacy = os.path.abspath(os.fspath(legacy_path or LEGACY_PORTFOLIO_WORKBOOK_PATH))
    if os.path.exists(target):
        return target
    if not os.path.isfile(legacy):
        return target

    target_dir = os.path.dirname(target)
    os.makedirs(target_dir, exist_ok=True)
    # Use a distinct suffix so an abandoned legacy mkdir lock directory cannot
    # block opening the new OS-managed persistent lock file.
    lock_path = target + ".migration.oslock"
    deadline = time.monotonic() + max(0.0, float(wait_seconds))
    thread_lock = _thread_lock_for(target)
    remaining = max(0.0, deadline - time.monotonic())
    if not thread_lock.acquire(timeout=remaining):
        raise TimeoutError("Timed out waiting for workbook migration thread lock")
    temp_path = None
    lock_fd = None
    locked = False
    try:
        if os.path.exists(target):
            return target
        lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o666)
        if os.fstat(lock_fd).st_size == 0:
            os.lseek(lock_fd, 0, os.SEEK_SET)
            os.write(lock_fd, b"\0")
            os.fsync(lock_fd)
        locked = _acquire_migration_lock(lock_fd, target, deadline, poll_interval)
        if not locked:
            return target
        if os.path.exists(target):
            return target
        source_digest = _sha256_file(legacy)
        temp_fd, temp_path = tempfile.mkstemp(
            prefix=f".{os.path.basename(target)}.migration-",
            suffix=".tmp.xlsx",
            dir=target_dir,
        )
        with os.fdopen(temp_fd, "wb") as destination:
            with open(legacy, "rb") as source:
                shutil.copyfileobj(source, destination, length=_COPY_CHUNK_SIZE)
            destination.flush()
            os.fsync(destination.fileno())
        if _sha256_file(temp_path) != source_digest:
            raise IOError("Legacy workbook copy failed SHA-256 verification")
        _verify_workbook(temp_path)
        try:
            os.link(temp_path, target)
        except FileExistsError:
            return target
        return target
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass
        if lock_fd is not None:
            if locked:
                try:
                    _unlock_os_file(lock_fd)
                except OSError:
                    pass
            os.close(lock_fd)
        thread_lock.release()
