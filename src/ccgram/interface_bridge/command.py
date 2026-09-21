"""Local-only operator commands for the Interface bridge."""

from __future__ import annotations

import stat
from datetime import UTC, datetime
from pathlib import Path

from .binding import BindingStore
from .protocol import ThreadId


_HEX_KEY_CHARS = 64
_LOWERCASE_HEX = frozenset("0123456789abcdef")
_PRIVATE_FILE_MODE = 0o600


class BindingCommandError(RuntimeError):
    """A local binding-code input is absent, unsafe, or malformed."""


def issue_binding_code(
    *,
    binding_state: Path,
    hmac_key_file: Path,
    thread_id_file: Path,
    now: datetime | None = None,
) -> str:
    """Issue one code using only private files; never log their contents."""
    key_text = _read_private_text(hmac_key_file, "HMAC key")
    if len(key_text) != _HEX_KEY_CHARS or not set(key_text) <= _LOWERCASE_HEX:
        raise BindingCommandError("HMAC key file must contain 64 lowercase hex characters")
    try:
        key = bytes.fromhex(key_text)
    except ValueError as exc:
        raise BindingCommandError(
            "HMAC key file must contain 64 lowercase hex characters"
        ) from exc
    thread_id = _read_private_text(thread_id_file, "thread id")
    try:
        store = BindingStore(Path(binding_state), hmac_key=key)
        return store.issue_code(
            ThreadId(thread_id), now=now if now is not None else datetime.now(UTC)
        )
    except BindingCommandError:
        raise
    except (OSError, RuntimeError, ValueError) as exc:
        raise BindingCommandError("binding code could not be issued") from exc


def _read_private_text(path: Path, name: str) -> str:
    path = Path(path)
    try:
        info = path.lstat()
    except OSError as exc:
        raise BindingCommandError(f"{name} file is unavailable") from exc
    if not stat.S_ISREG(info.st_mode):
        raise BindingCommandError(f"{name} file must be a regular file")
    if stat.S_IMODE(info.st_mode) != _PRIVATE_FILE_MODE:
        raise BindingCommandError(f"{name} file must have private permissions")
    try:
        value = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError) as exc:
        raise BindingCommandError(f"{name} file is unreadable") from exc
    if not value:
        raise BindingCommandError(f"{name} file is empty")
    return value
