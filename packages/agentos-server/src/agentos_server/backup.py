"""Consistent SQLite backup and SHA-256 verified restore operations."""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile

from agentos_server.database import enable_sqlite_wal, metadata, schema_head, verify_sqlite_version
from agentos_server.profile import LOCAL_WORKSPACE, LocalProfile, LocalProfileError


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
    if output.is_symlink() or output.exists():
        raise LocalProfileError("Choose a new backup path. Existing files are never overwritten.")
    target = output.resolve()
    if target.parent == profile.directory and target.name.lower().startswith("agentos.sqlite3"):
        raise LocalProfileError("Choose a backup path outside active database files.")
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
        # Atomically publish without clobbering a file created after the initial check.
        os.link(tmp_path, target)
    finally:
        tmp_path.unlink(missing_ok=True)
    digest = sha256_file(target)
    return target, digest, target.stat().st_size


def _validate_snapshot(path: Path) -> None:
    """Validate the actual staged bytes, never the source or its sibling WAL."""
    with closing(sqlite3.connect(path, timeout=5)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise LocalProfileError("Backup failed SQLite integrity verification.")
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not set(metadata.tables).union({"alembic_version"}).issubset(tables):
            raise LocalProfileError("Backup is not a complete AgentOS database.")
        if db.execute("SELECT version_num FROM alembic_version").fetchall() != [(schema_head(),)]:
            raise LocalProfileError("Backup schema does not match this AgentOS version.")
        for table in metadata.tables.values():
            actual = {row[1] for row in db.execute(f'PRAGMA table_info("{table.name}")')}
            if not set(table.columns.keys()).issubset(actual):
                raise LocalProfileError("Backup is missing required AgentOS columns.")
        if not db.execute("SELECT 1 FROM workspaces WHERE id=?", (LOCAL_WORKSPACE,)).fetchone():
            raise LocalProfileError("Backup lacks the local workspace.")
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise LocalProfileError("Backup contains broken references.")
    enable_sqlite_wal(path)


def restore_profile_database(profile: LocalProfile, source: Path, expected_sha256: str) -> str:
    """Caller holds the exclusive profile lock. No live files change before validation."""
    verify_sqlite_version()
    profile.ensure_directory(create=False)
    profile.read_token()
    exists = profile.check_database_files(required=False)
    if not source.is_file() or source.resolve() == profile.database:
        raise LocalProfileError("Choose a separate backup file.")
    with NamedTemporaryFile(dir=profile.directory, delete=False, suffix=".restore") as tmp:
        staged = Path(tmp.name)
    try:
        shutil.copyfile(source, staged)
        actual = sha256_file(staged)
        if actual != expected_sha256.lower():
            raise LocalProfileError("Backup SHA-256 digest mismatch. Restore aborted.")
        _validate_snapshot(staged)
        if exists:
            # Keep committed WAL pages even if the subsequent atomic rename fails.
            with closing(sqlite3.connect(profile.database, timeout=5)) as current:
                if current.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                    raise LocalProfileError("Database is busy. Stop all readers before restoring.")
        if any(
            Path(str(profile.database) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")
        ):
            raise LocalProfileError("Unresolved database sidecars. Stop all readers and retry.")
        staged.replace(profile.database)
    finally:
        staged.unlink(missing_ok=True)
    return actual
