"""Consistent SQLite backup and SHA-256 verified restore operations."""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile

from agentos_server.database import enable_sqlite_wal, verify_sqlite_version
from agentos_server.profile import LocalProfile, LocalProfileError


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            digest.update(chunk)
    return digest.hexdigest()


def backup_profile_database(profile: LocalProfile, output: Path) -> tuple[Path, str, int]:
    """Create a consistent online SQLite backup of the local profile database."""
    verify_sqlite_version()
    profile.check_database_files(required=True)
    target = output.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=target.parent, delete=False, suffix=".sqlite3.tmp") as tmp:
        tmp_path = Path(tmp.name)
    try:
        with (
            closing(sqlite3.connect(profile.database, timeout=5)) as src,
            closing(sqlite3.connect(tmp_path, timeout=5)) as dst,
        ):
            src.backup(dst)
            check = dst.execute("PRAGMA quick_check").fetchone()
            if not check or check[0] != "ok":
                raise LocalProfileError("Backup integrity check failed.")
        tmp_path.replace(target)
    finally:
        tmp_path.unlink(missing_ok=True)
    digest = sha256_file(target)
    return target, digest, target.stat().st_size


def restore_profile_database(profile: LocalProfile, source: Path, expected_sha256: str) -> str:
    """Verify SHA-256 and SQLite integrity before replacing the profile database."""
    verify_sqlite_version()
    if not source.is_file():
        raise LocalProfileError("Backup file does not exist.")
    actual_sha256 = sha256_file(source)
    if actual_sha256 != expected_sha256.lower():
        raise LocalProfileError("Backup SHA-256 digest mismatch. Restore aborted.")
    with closing(sqlite3.connect(source, timeout=5)) as candidate:
        check = candidate.execute("PRAGMA quick_check").fetchone()
        if not check or check[0] != "ok":
            raise LocalProfileError("Backup file failed SQLite integrity verification.")
    profile.ensure_directory(create=False)
    # Remove stale WAL/SHM sidecar files before replacing the main DB under profile lock.
    for sidecar in (
        profile.database.with_suffix(".sqlite3-wal"),
        profile.database.with_suffix(".sqlite3-shm"),
        profile.database.with_suffix(".sqlite3-journal"),
    ):
        sidecar.unlink(missing_ok=True)
    with NamedTemporaryFile(dir=profile.directory, delete=False, suffix=".restore") as tmp:
        tmp_path = Path(tmp.name)
    try:
        shutil.copyfile(source, tmp_path)
        tmp_path.replace(profile.database)
    finally:
        tmp_path.unlink(missing_ok=True)
    enable_sqlite_wal(profile.database)
    profile.check_database_files(required=True)
    return actual_sha256
