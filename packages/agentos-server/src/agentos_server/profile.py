"""Local installation, path validation, and credential bootstrap."""

from __future__ import annotations

import os
import re
import secrets
import stat
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

import portalocker

if sys.platform == "win32":
    from agentos_server import windows_permissions

LOCAL_WORKSPACE = "local"
LOCAL_BIND = "127.0.0.1"
TOKEN_FORMAT = re.compile(rb"[A-Za-z0-9_-]{43}\n")
TOKEN_LIMIT = 44


class LocalProfileError(Exception):
    """An actionable diagnostic which omits credentials and raw underlying errors."""


def _linked(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _check_owned(path: Path, *, directory: bool = False) -> None:
    info = path.lstat()
    regular = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    if _linked(info) or not regular or (not directory and info.st_nlink != 1):
        raise LocalProfileError("Use a profile with regular files and no links or reparse points.")
    try:
        if sys.platform == "win32":
            private = windows_permissions.is_owner_only(path, directory=directory)
        else:
            private = info.st_uid == os.getuid() and not info.st_mode & 0o077
    except (OSError, RuntimeError):
        raise LocalProfileError("Could not verify the local profile permissions.") from None
    if not private:
        raise LocalProfileError("Choose a new profile directory or restore owner-only permissions.")


def _private_file(path: str, flags: int) -> int:
    return os.open(path, flags | getattr(os, "O_NOFOLLOW", 0), 0o600)


@dataclass(frozen=True)
class LocalProfile:
    directory: Path

    @classmethod
    def resolve(cls, directory: Path | None) -> LocalProfile:
        path = (Path.home() / ".agentos" if directory is None else directory).absolute()
        if path == path.parent or ".." in path.parts:
            raise LocalProfileError("Choose a local profile directory with a canonical path.")
        if sys.platform == "win32":
            if str(path).startswith("\\\\") or any(":" in part for part in path.parts[1:]):
                raise LocalProfileError("Choose a profile on a fixed local drive with ACL support.")
            if not windows_permissions.is_private_filesystem(path):
                raise LocalProfileError("Choose a profile on a fixed local drive with ACL support.")
        for part in (*reversed(path.parents), path):
            if part == path or part.exists() or part.is_symlink():
                try:
                    if _linked(part.lstat()):
                        raise LocalProfileError("A profile path cannot traverse filesystem links.")
                except FileNotFoundError:
                    continue
        if not path.parent.is_dir():
            raise LocalProfileError("The parent of the selected profile directory must exist.")
        return cls(path)

    @property
    def database(self) -> Path:
        return self.directory / "agentos.sqlite3"

    @property
    def token_file(self) -> Path:
        return self.directory / "local.token"

    def ensure_directory(self, *, create: bool = False) -> None:
        if not self.directory.exists():
            if not create:
                raise LocalProfileError("Run agentos init to create the selected local profile.")
            if sys.platform == "win32":
                try:
                    windows_permissions.make_private_directory(self.directory)
                except OSError:
                    if not self.directory.is_dir():
                        raise
            else:
                self.directory.mkdir(mode=0o700, exist_ok=True)
        _check_owned(self.directory, directory=True)

    def check_database_files(self, *, required: bool = True) -> bool:
        found = False
        for path in (
            self.database,
            self.database.with_suffix(".sqlite3-wal"),
            self.database.with_suffix(".sqlite3-shm"),
            self.database.with_suffix(".sqlite3-journal"),
        ):
            try:
                _check_owned(path)
            except FileNotFoundError:
                if required and path == self.database:
                    raise LocalProfileError(
                        "Run agentos db migrate to create the database."
                    ) from None
            else:
                found |= path == self.database
        return found

    def create_database_file(self) -> None:
        if not self.check_database_files(required=False):
            with open(self.database, "xb", opener=_private_file):
                pass

    def provision_token(self) -> None:
        try:
            self.read_token()
        except FileNotFoundError:
            with NamedTemporaryFile(dir=self.directory, delete=False) as file:
                path = Path(file.name)
                try:
                    file.write(secrets.token_urlsafe(32).encode("ascii") + b"\n")
                    file.flush()
                    os.fsync(file.fileno())
                    file.close()
                    path.replace(self.token_file)
                finally:
                    file.close()
                    path.unlink(missing_ok=True)

    def read_token(self) -> bytes:
        _check_owned(self.token_file)
        with open(self.token_file, "rb", opener=_private_file) as file:
            value = file.read(TOKEN_LIMIT + 1)
        if TOKEN_FORMAT.fullmatch(value) is None:
            raise LocalProfileError("Restore the invalid local credential or use a new profile.")
        return value.rstrip(b"\n")

    @contextmanager
    def exclusive(self) -> Iterator[None]:
        path = self.directory / "profile.lock"
        try:
            with open(path, "xb", opener=_private_file):
                pass
        except FileExistsError:
            pass
        _check_owned(path)
        with open(path, "r+b", opener=_private_file) as file:
            try:
                portalocker.lock(file, portalocker.LOCK_EX | portalocker.LOCK_NB)
            except portalocker.exceptions.AlreadyLocked:
                raise LocalProfileError("Stop the AgentOS process using this profile.") from None
            try:
                yield
            finally:
                portalocker.unlock(file)
