"""Authenticated, durable Telegram ingress for one bound Interface thread."""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import hmac
import json
import os
import stat
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal, Protocol, cast

from .binding import BindingStore, InterfaceBinding
from .client import CodexRequestError
from .protocol import (
    ItemCompleted,
    ProtocolFault,
    ThreadId,
    ThreadStatus,
    TurnId,
    UserMessageItem,
)


_STATE_VERSION = 1
_PRIVATE_FILE_MODE = 0o600
_MIN_KEY_BYTES = 32
_DIGEST_LENGTH = 64
_MAX_TEXT_CHARS = 1_000_000
_MAX_REASON_CHARS = 64
_SURROGATE_MIN = 0xD800
_SURROGATE_MAX = 0xDFFF
_CONTROL_LIMIT = 0x20

type IngressState = Literal[
    "accepted", "dispatching", "submitted", "observed", "refused", "indeterminate"
]
type DispatchMode = Literal["start", "steer"]


class IngressStateError(RuntimeError):
    """The private ingress state is absent, unsafe, or malformed."""


class IngressConflict(RuntimeError):  # noqa: N818 - public contract name
    """An ingress identity conflicts with durable provenance or state."""


class IngressTransitionError(RuntimeError):  # noqa: N818 - public contract name
    """An ingress transition is invalid."""


class _IngressDrop:
    __slots__ = ()

    def __repr__(self) -> str:
        return "IngressDrop"


IngressDrop = _IngressDrop()


@dataclass(frozen=True, slots=True)
class IngressCandidate:
    """Content and typed authentication facts for one Telegram message."""

    sender_user_id: int
    chat_id: int
    topic_id: int
    update_id: int
    message_id: int
    text: str
    allowlisted_user_ids: frozenset[int]
    chat_type: str
    is_text: bool
    is_new_message: bool
    is_edited: bool = False
    is_forwarded: bool = False
    is_bot: bool = False
    is_channel_post: bool = False


@dataclass(frozen=True, slots=True)
class IngressKey:
    token: str

    def __post_init__(self) -> None:
        if not _is_digest(self.token):
            raise ValueError("ingress key must be a lowercase SHA-256 digest")


@dataclass(frozen=True, slots=True)
class IngressAccepted:
    key: IngressKey
    sequence: int
    client_id: str


@dataclass(frozen=True, slots=True)
class IngressRecord:
    key: IngressKey
    sequence: int
    state: IngressState
    attempt: int
    client_id: str
    mode: DispatchMode | None
    reason: str | None
    next_turn_only: bool


@dataclass(frozen=True, slots=True)
class ObservedThreadStatus:
    thread_id: ThreadId
    status: ThreadStatus
    active_turn_id: TurnId | None = None


class IngressClient(Protocol):
    async def start_turn(
        self, thread_id: str, text: str, client_id: str
    ) -> Mapping[str, Any]: ...

    async def steer_turn(
        self, thread_id: str, turn_id: str, text: str, client_id: str
    ) -> Mapping[str, Any]: ...


@dataclass(frozen=True, slots=True)
class _Entry:
    source_token: str
    content_hash: str
    sequence: int
    state: IngressState
    attempt: int
    client_id: str
    mode: DispatchMode | None = None
    turn_token: str | None = None
    reason: str | None = None
    next_turn_only: bool = False


@dataclass(frozen=True, slots=True)
class _State:
    next_sequence: int = 1
    entries: tuple[_Entry, ...] = ()


class IngressLedger:
    """Private atomic ingress order, dedupe, and acknowledgement state."""

    def __init__(self, path: Path, hmac_key: bytes) -> None:
        self._path = Path(path)
        self._lock_path = self._path.with_name(f".{self._path.name}.lock")
        self._hmac_key = _validated_key(hmac_key, "ingress ledger")
        with self._locked():
            self._load_unlocked()

    @classmethod
    def create(cls, path: Path, *, key: bytes) -> IngressLedger:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() or path.is_symlink():
            raise IngressStateError("ingress state already exists")
        ledger = cls.__new__(cls)
        ledger._path = path
        ledger._lock_path = path.with_name(f".{path.name}.lock")
        ledger._hmac_key = _validated_key(key, "ingress ledger")
        with ledger._locked():
            if path.exists() or path.is_symlink():
                raise IngressStateError("ingress state already exists")
            ledger._write_unlocked(_State())
        return ledger

    @contextmanager
    def _locked(self) -> Iterator[None]:
        flags = os.O_RDWR | os.O_CREAT | os.O_CLOEXEC
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(self._lock_path, flags, _PRIVATE_FILE_MODE)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise IngressStateError("ingress lock is not a regular file")
            if stat.S_IMODE(info.st_mode) != _PRIVATE_FILE_MODE:
                raise IngressStateError("ingress lock has unsafe permissions")
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def accept(
        self, key: IngressKey, *, content_hash: str, client_id: str
    ) -> IngressAccepted:
        _validate_digest(content_hash, "ingress content hash")
        _validate_client_id(client_id)
        with self._locked():
            state = self._load_unlocked()
            existing = _find_entry(state, key)
            if existing is not None:
                if not hmac.compare_digest(existing.content_hash, content_hash):
                    raise IngressConflict("ingress source content changed")
                return _accepted(existing)
            if any(entry.client_id == client_id for entry in state.entries):
                raise IngressConflict("ingress client id is not unique")
            entry = _Entry(
                source_token=key.token,
                content_hash=content_hash,
                sequence=state.next_sequence,
                state="accepted",
                attempt=0,
                client_id=client_id,
            )
            self._write_unlocked(
                replace(
                    state,
                    next_sequence=state.next_sequence + 1,
                    entries=(*state.entries, entry),
                )
            )
            return _accepted(entry)

    def record(self, key: IngressKey) -> IngressRecord:
        with self._locked():
            entry = _required_entry(self._load_unlocked(), key)
        return _public_record(entry)

    def records(self) -> tuple[IngressRecord, ...]:
        with self._locked():
            state = self._load_unlocked()
        return tuple(_public_record(entry) for entry in state.entries)

    def recover_inflight(self) -> int:
        """Make pre-crash dispatch claims durably ambiguous and non-retryable."""
        with self._locked():
            state = self._load_unlocked()
            recovered = tuple(
                replace(
                    entry,
                    state="indeterminate",
                    reason="process_restart_ambiguous",
                )
                if entry.state == "dispatching"
                else entry
                for entry in state.entries
            )
            count = sum(entry.state == "dispatching" for entry in state.entries)
            if count:
                self._write_unlocked(replace(state, entries=recovered))
            return count

    def claim(self, key: IngressKey, mode: DispatchMode) -> IngressRecord | None:
        if mode not in ("start", "steer"):
            raise ValueError("ingress dispatch mode is invalid")
        with self._locked():
            state = self._load_unlocked()
            entry = _required_entry(state, key)
            if entry.state != "accepted":
                return None
            if any(
                earlier.sequence < entry.sequence
                and earlier.state in ("accepted", "dispatching", "indeterminate")
                for earlier in state.entries
            ):
                return None
            entry = replace(
                entry,
                state="dispatching",
                mode=mode,
                reason=None,
                turn_token=None,
            )
            self._write_unlocked(_replace_entry(state, entry))
            return _public_record(entry)

    def refuse(self, key: IngressKey, reason: str) -> IngressRecord:
        reason = _validated_reason(reason)
        with self._locked():
            state = self._load_unlocked()
            entry = _required_entry(state, key)
            if entry.state not in ("accepted", "dispatching"):
                return _public_record(entry)
            entry = replace(entry, state="refused", reason=reason)
            self._write_unlocked(_replace_entry(state, entry))
            return _public_record(entry)

    def mark_indeterminate(self, key: IngressKey) -> IngressRecord:
        with self._locked():
            state = self._load_unlocked()
            entry = _required_entry(state, key)
            if entry.state != "dispatching":
                raise IngressTransitionError("only a dispatch can become indeterminate")
            entry = replace(entry, state="indeterminate", reason="transport_ambiguous")
            self._write_unlocked(_replace_entry(state, entry))
            return _public_record(entry)

    def mark_submitted(self, key: IngressKey, turn_id: str) -> IngressRecord:
        turn_token = self.turn_token(turn_id)
        with self._locked():
            state = self._load_unlocked()
            entry = _required_entry(state, key)
            if entry.state != "dispatching":
                raise IngressTransitionError("only a dispatch can be acknowledged")
            entry = replace(
                entry, state="submitted", turn_token=turn_token, reason=None
            )
            self._write_unlocked(_replace_entry(state, entry))
            return _public_record(entry)

    def retry_as_next_turn(self, key: IngressKey, *, client_id: str) -> IngressAccepted:
        _validate_client_id(client_id)
        with self._locked():
            state = self._load_unlocked()
            entry = _required_entry(state, key)
            if entry.state != "refused":
                raise IngressTransitionError("only a refused ingress may be retried")
            if any(
                other.source_token != entry.source_token
                and other.client_id == client_id
                for other in state.entries
            ):
                raise IngressConflict("ingress retry client id is not unique")
            entry = replace(
                entry,
                state="accepted",
                attempt=entry.attempt + 1,
                client_id=client_id,
                mode=None,
                turn_token=None,
                reason=None,
                next_turn_only=True,
            )
            self._write_unlocked(_replace_entry(state, entry))
            return _accepted(entry)

    def observe(self, client_id: str, turn_id: str) -> IngressRecord | None:
        if not isinstance(client_id, str) or not client_id:
            return None
        turn_token = self.turn_token(turn_id)
        with self._locked():
            state = self._load_unlocked()
            entry = next(
                (
                    candidate
                    for candidate in state.entries
                    if candidate.client_id == client_id
                ),
                None,
            )
            if (
                entry is None
                or entry.state not in ("submitted", "observed")
                or entry.turn_token is None
                or not hmac.compare_digest(entry.turn_token, turn_token)
            ):
                return None
            if entry.state == "submitted":
                entry = replace(entry, state="observed")
                self._write_unlocked(_replace_entry(state, entry))
            return _public_record(entry)

    def turn_token(self, turn_id: str) -> str:
        if not isinstance(turn_id, str) or not turn_id:
            raise ValueError("turn id must be a nonempty string")
        return hmac.new(
            self._hmac_key,
            b"ccgram-interface-ingress-turn-v1\0" + turn_id.encode(),
            hashlib.sha256,
        ).hexdigest()

    def _load_unlocked(self) -> _State:
        try:
            info = self._path.lstat()
        except FileNotFoundError as exc:
            raise IngressStateError("ingress state is missing") from exc
        if not stat.S_ISREG(info.st_mode):
            raise IngressStateError("ingress state is not a regular file")
        if stat.S_IMODE(info.st_mode) != _PRIVATE_FILE_MODE:
            raise IngressStateError("ingress state has unsafe permissions")
        try:
            return _decode_state(json.loads(self._path.read_text(encoding="utf-8")))
        except IngressStateError:
            raise
        except (
            OSError,
            UnicodeError,
            json.JSONDecodeError,
            TypeError,
            ValueError,
        ) as exc:
            raise IngressStateError("ingress state is corrupt") from exc

    def _write_unlocked(self, state: _State) -> None:
        payload = json.dumps(
            _encode_state(state), sort_keys=True, separators=(",", ":")
        ).encode()
        fd, temporary_name = tempfile.mkstemp(
            prefix=f".{self._path.name}.", dir=self._path.parent
        )
        temporary_path = Path(temporary_name)
        try:
            os.fchmod(fd, _PRIVATE_FILE_MODE)
            with os.fdopen(fd, "wb", closefd=True) as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary_path, self._path)
            os.chmod(self._path, _PRIVATE_FILE_MODE, follow_symlinks=False)
            directory_fd = os.open(self._path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except BaseException:
            with suppress(OSError):
                os.close(fd)
            temporary_path.unlink(missing_ok=True)
            raise


class InterfaceIngress:
    """Authorize Telegram text and submit it exactly once to the bound thread."""

    def __init__(
        self,
        *,
        binding: BindingStore,
        ledger: IngressLedger,
        client: IngressClient,
        hmac_key: bytes,
    ) -> None:
        self._binding = binding
        self._ledger = ledger
        self._client = client
        self._hmac_key = _validated_key(hmac_key, "ingress provenance")
        self._texts: dict[str, str] = {}
        self._ledger.recover_inflight()

    async def accept(
        self, candidate: IngressCandidate
    ) -> IngressAccepted | _IngressDrop:
        binding = self._binding.active_binding()
        if binding is None or not _eligible(candidate, binding):
            return IngressDrop
        source_token = self._digest(
            "source",
            binding.thread_id,
            str(candidate.sender_user_id),
            str(candidate.chat_id),
            str(candidate.topic_id),
            str(candidate.update_id),
            str(candidate.message_id),
        )
        content_hash = self._digest("content", candidate.text)
        key = IngressKey(source_token)
        client_id = self._client_id(source_token, 0)
        accepted = self._ledger.accept(
            key, content_hash=content_hash, client_id=client_id
        )
        self._texts[source_token] = candidate.text
        return accepted

    async def submit(
        self, key: IngressKey, observed: ObservedThreadStatus
    ) -> IngressRecord:
        record = self._ledger.record(key)
        if record.state != "accepted":
            return record
        binding = self._binding.active_binding()
        reason, mode, turn_id = _dispatch_decision(binding, observed, record)
        if reason is not None:
            return self._ledger.refuse(key, reason)
        text = self._texts.get(key.token)
        if text is None:
            return self._ledger.refuse(key, "text_unavailable")
        if mode is None:
            return self._ledger.refuse(key, "dispatch_ambiguous")
        claimed = self._ledger.claim(key, mode)
        if claimed is None:
            return self._ledger.record(key)
        try:
            acknowledged_turn = await self._dispatch(
                cast(InterfaceBinding, binding), claimed, text, mode, turn_id
            )
        except CodexRequestError:
            return self._ledger.refuse(key, "rpc_refused")
        except asyncio.CancelledError:
            self._ledger.mark_indeterminate(key)
            raise
        except ProtocolFault:
            return self._ledger.mark_indeterminate(key)
        return self._ledger.mark_submitted(key, acknowledged_turn)

    async def _dispatch(
        self,
        binding: InterfaceBinding,
        claimed: IngressRecord,
        text: str,
        mode: DispatchMode,
        turn_id: str | None,
    ) -> str:
        if mode == "start":
            result = await self._client.start_turn(
                binding.thread_id, text, claimed.client_id
            )
            return _started_turn_id(result)
        if turn_id is None:
            raise ProtocolFault("steer turn identity is absent")
        result = await self._client.steer_turn(
            binding.thread_id, turn_id, text, claimed.client_id
        )
        return _steered_turn_id(result, turn_id)

    def retry_as_next_turn(self, key: IngressKey) -> IngressAccepted:
        current = self._ledger.record(key)
        client_id = self._client_id(key.token, current.attempt + 1)
        return self._ledger.retry_as_next_turn(key, client_id=client_id)

    def observe(self, event: object) -> IngressRecord | _IngressDrop:
        if not isinstance(event, ItemCompleted):
            return IngressDrop
        binding = self._binding.active_binding()
        if binding is None or event.thread_id != binding.thread_id:
            return IngressDrop
        if not isinstance(event.item, UserMessageItem) or event.item.client_id is None:
            return IngressDrop
        observed = self._ledger.observe(event.item.client_id, event.turn_id)
        return IngressDrop if observed is None else observed

    def _client_id(self, source_token: str, attempt: int) -> str:
        return f"ccgram-{self._digest('client', source_token, str(attempt))}"

    def _digest(self, domain: str, *values: str) -> str:
        message = bytearray(f"ccgram-interface-ingress-{domain}-v1\0".encode())
        for value in values:
            encoded = value.encode()
            message.extend(len(encoded).to_bytes(8, "big"))
            message.extend(encoded)
        return hmac.new(self._hmac_key, message, hashlib.sha256).hexdigest()


def _eligible(candidate: object, binding: InterfaceBinding) -> bool:
    if not isinstance(candidate, IngressCandidate):
        return False
    integer_values = (
        candidate.sender_user_id,
        candidate.chat_id,
        candidate.topic_id,
        candidate.update_id,
        candidate.message_id,
    )
    if any(
        isinstance(value, bool) or not isinstance(value, int) or value <= 0
        for value in integer_values
    ):
        return False
    if not isinstance(candidate.allowlisted_user_ids, frozenset) or any(
        isinstance(value, bool) or not isinstance(value, int) or value <= 0
        for value in candidate.allowlisted_user_ids
    ):
        return False
    flags = (
        candidate.is_text,
        candidate.is_new_message,
        candidate.is_edited,
        candidate.is_forwarded,
        candidate.is_bot,
        candidate.is_channel_post,
    )
    if not all(isinstance(value, bool) for value in flags):
        return False
    if (
        not isinstance(candidate.text, str)
        or not candidate.text
        or len(candidate.text) > _MAX_TEXT_CHARS
        or not _safe_text(candidate.text)
    ):
        return False
    destination = binding.destination
    return all(
        (
            candidate.sender_user_id == destination.user_id,
            candidate.sender_user_id in candidate.allowlisted_user_ids,
            candidate.chat_id == destination.chat_id,
            candidate.topic_id == destination.topic_id,
            candidate.chat_type == "private",
            candidate.is_text,
            candidate.is_new_message,
            not candidate.is_edited,
            not candidate.is_forwarded,
            not candidate.is_bot,
            not candidate.is_channel_post,
        )
    )


def _safe_text(text: str) -> bool:
    return not any(
        ord(character) == 0
        or _SURROGATE_MIN <= ord(character) <= _SURROGATE_MAX
        or (ord(character) < _CONTROL_LIMIT and character not in "\n\t\r")
        for character in text
    )


def _dispatch_decision(
    binding: InterfaceBinding | None,
    observed: object,
    record: IngressRecord,
) -> tuple[str | None, DispatchMode | None, str | None]:
    if binding is None:
        return "binding_absent", None, None
    if not isinstance(observed, ObservedThreadStatus):
        return "status_invalid", None, None
    if observed.thread_id != binding.thread_id:
        return "thread_mismatch", None, None
    status = observed.status
    if not isinstance(status, ThreadStatus):
        return "status_invalid", None, None
    if status.type in ("notLoaded", "systemError"):
        return "thread_unavailable", None, None
    if status.type == "idle":
        return _idle_dispatch_decision(observed)
    if status.type == "active":
        return _active_dispatch_decision(observed, record)
    return "status_invalid", None, None


def _idle_dispatch_decision(
    observed: ObservedThreadStatus,
) -> tuple[str | None, DispatchMode | None, str | None]:
    if observed.active_turn_id is not None:
        return "ambiguous_idle_turn", None, None
    return None, "start", None


def _active_dispatch_decision(
    observed: ObservedThreadStatus, record: IngressRecord
) -> tuple[str | None, DispatchMode | None, str | None]:
    if record.next_turn_only:
        return "next_turn_busy", None, None
    if observed.status.active_flags:
        return "busy", None, None
    if observed.active_turn_id is None:
        return "ambiguous_active_turn", None, None
    if not isinstance(observed.active_turn_id, str) or not observed.active_turn_id:
        return "ambiguous_active_turn", None, None
    return None, "steer", observed.active_turn_id


def _started_turn_id(result: object) -> str:
    if not isinstance(result, Mapping):
        raise ProtocolFault("turn/start acknowledgement is invalid")
    turn = result.get("turn")
    if not isinstance(turn, Mapping):
        raise ProtocolFault("turn/start acknowledgement is invalid")
    turn_id = turn.get("id")
    if not isinstance(turn_id, str) or not turn_id:
        raise ProtocolFault("turn/start acknowledgement identity is invalid")
    return turn_id


def _steered_turn_id(result: object, expected_turn_id: str) -> str:
    if not isinstance(result, Mapping) or result.get("turnId") != expected_turn_id:
        raise ProtocolFault("turn/steer acknowledgement identity is invalid")
    return expected_turn_id


def _validated_key(key: bytes, purpose: str) -> bytes:
    if not isinstance(key, bytes) or len(key) < _MIN_KEY_BYTES:
        raise ValueError(f"{purpose} key must contain at least 32 bytes")
    return key


def _is_digest(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == _DIGEST_LENGTH
        and all(character in "0123456789abcdef" for character in value)
    )


def _validate_digest(value: object, name: str) -> str:
    if not _is_digest(value):
        raise ValueError(f"{name} must be a lowercase SHA-256 digest")
    return cast(str, value)


def _validate_client_id(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value.startswith("ccgram-")
        or not _is_digest(value.removeprefix("ccgram-"))
    ):
        raise ValueError("ingress client id is invalid")
    return value


def _validated_reason(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > _MAX_REASON_CHARS
        or any(character not in "abcdefghijklmnopqrstuvwxyz_" for character in value)
    ):
        raise ValueError("ingress refusal reason is invalid")
    return value


def _find_entry(state: _State, key: IngressKey) -> _Entry | None:
    return next(
        (
            entry
            for entry in state.entries
            if hmac.compare_digest(entry.source_token, key.token)
        ),
        None,
    )


def _required_entry(state: _State, key: IngressKey) -> _Entry:
    if not isinstance(key, IngressKey):
        raise TypeError("ingress key is invalid")
    entry = _find_entry(state, key)
    if entry is None:
        raise IngressTransitionError("ingress source is unknown")
    return entry


def _replace_entry(state: _State, replacement: _Entry) -> _State:
    return replace(
        state,
        entries=tuple(
            replacement if entry.source_token == replacement.source_token else entry
            for entry in state.entries
        ),
    )


def _accepted(entry: _Entry) -> IngressAccepted:
    return IngressAccepted(
        IngressKey(entry.source_token), entry.sequence, entry.client_id
    )


def _public_record(entry: _Entry) -> IngressRecord:
    return IngressRecord(
        key=IngressKey(entry.source_token),
        sequence=entry.sequence,
        state=entry.state,
        attempt=entry.attempt,
        client_id=entry.client_id,
        mode=entry.mode,
        reason=entry.reason,
        next_turn_only=entry.next_turn_only,
    )


def _encode_state(state: _State) -> dict[str, Any]:
    return {
        "version": _STATE_VERSION,
        "next_sequence": state.next_sequence,
        "entries": [
            {
                "source_token": entry.source_token,
                "content_hash": entry.content_hash,
                "sequence": entry.sequence,
                "state": entry.state,
                "attempt": entry.attempt,
                "client_id": entry.client_id,
                "mode": entry.mode,
                "turn_token": entry.turn_token,
                "reason": entry.reason,
                "next_turn_only": entry.next_turn_only,
            }
            for entry in state.entries
        ],
    }


def _decode_state(raw: object) -> _State:
    if not isinstance(raw, Mapping) or set(raw) != {
        "version",
        "next_sequence",
        "entries",
    }:
        raise IngressStateError("ingress state schema is invalid")
    if raw["version"] != _STATE_VERSION:
        raise IngressStateError("ingress state version is unsupported")
    next_sequence = _state_integer(raw["next_sequence"], minimum=1)
    values = raw["entries"]
    if not isinstance(values, list):
        raise IngressStateError("ingress state entries are invalid")
    entries = tuple(_decode_entry(value) for value in values)
    _validate_state(entries, next_sequence)
    return _State(next_sequence, entries)


def _decode_entry(raw: object) -> _Entry:
    if not isinstance(raw, Mapping) or set(raw) != {
        "source_token",
        "content_hash",
        "sequence",
        "state",
        "attempt",
        "client_id",
        "mode",
        "turn_token",
        "reason",
        "next_turn_only",
    }:
        raise IngressStateError("ingress entry schema is invalid")
    source_token = _state_digest(raw["source_token"])
    content_hash = _state_digest(raw["content_hash"])
    state = raw["state"]
    mode = raw["mode"]
    reason = raw["reason"]
    turn_token = raw["turn_token"]
    if state not in (
        "accepted",
        "dispatching",
        "submitted",
        "observed",
        "refused",
        "indeterminate",
    ):
        raise IngressStateError("ingress entry state is invalid")
    if mode not in (None, "start", "steer"):
        raise IngressStateError("ingress entry mode is invalid")
    if reason is not None:
        try:
            reason = _validated_reason(reason)
        except ValueError as exc:
            raise IngressStateError("ingress entry reason is invalid") from exc
    if turn_token is not None:
        turn_token = _state_digest(turn_token)
    try:
        client_id = _validate_client_id(raw["client_id"])
    except ValueError as exc:
        raise IngressStateError("ingress entry client id is invalid") from exc
    next_turn_only = raw["next_turn_only"]
    if not isinstance(next_turn_only, bool):
        raise IngressStateError("ingress next-turn flag is invalid")
    entry = _Entry(
        source_token=source_token,
        content_hash=content_hash,
        sequence=_state_integer(raw["sequence"], minimum=1),
        state=cast(IngressState, state),
        attempt=_state_integer(raw["attempt"], minimum=0),
        client_id=client_id,
        mode=cast(DispatchMode | None, mode),
        turn_token=turn_token,
        reason=cast(str | None, reason),
        next_turn_only=next_turn_only,
    )
    _validate_entry_relationship(entry)
    return entry


def _state_digest(value: object) -> str:
    if not _is_digest(value):
        raise IngressStateError("ingress digest is invalid")
    return cast(str, value)


def _state_integer(value: object, *, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise IngressStateError("ingress integer is invalid")
    return value


def _validate_entry_relationship(entry: _Entry) -> None:
    if entry.state == "accepted" and (
        entry.mode is not None
        or entry.turn_token is not None
        or entry.reason is not None
    ):
        raise IngressStateError("accepted ingress has transition residue")
    if entry.state == "dispatching" and (
        entry.mode is None or entry.turn_token is not None or entry.reason is not None
    ):
        raise IngressStateError("dispatching ingress relationship is invalid")
    if entry.state in ("submitted", "observed") and (
        entry.mode is None or entry.turn_token is None or entry.reason is not None
    ):
        raise IngressStateError("acknowledged ingress relationship is invalid")
    if entry.state in ("refused", "indeterminate") and entry.reason is None:
        raise IngressStateError("terminal ingress reason is absent")
    if entry.state in ("refused", "indeterminate") and entry.turn_token is not None:
        raise IngressStateError("terminal ingress has an unexpected acknowledgement")
    if entry.state == "indeterminate" and entry.mode is None:
        raise IngressStateError("indeterminate ingress has no dispatch mode")
    if (entry.attempt == 0) == entry.next_turn_only:
        raise IngressStateError("ingress retry relationship is invalid")


def _validate_state(entries: tuple[_Entry, ...], next_sequence: int) -> None:
    if tuple(entry.sequence for entry in entries) != tuple(range(1, len(entries) + 1)):
        raise IngressStateError("ingress ordering is invalid")
    if next_sequence != len(entries) + 1:
        raise IngressStateError("ingress next sequence is invalid")
    if len({entry.source_token for entry in entries}) != len(entries):
        raise IngressStateError("ingress sources are duplicated")
    if len({entry.client_id for entry in entries}) != len(entries):
        raise IngressStateError("ingress client ids are duplicated")
