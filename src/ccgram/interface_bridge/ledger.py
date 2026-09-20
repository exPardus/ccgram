"""Private durable ordering and delivery state for Interface projections."""

from __future__ import annotations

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
from typing import Any, Literal, cast

from .protocol import ItemId, MessagePhase, ThreadId, TurnId


_STATE_VERSION = 2
_PRIVATE_FILE_MODE = 0o600
_MIN_HMAC_KEY_BYTES = 32
_HEX_DIGEST_LENGTH = 64

type DeliveryState = Literal["accepted", "queued", "delivered"]
type ConsumptionState = Literal["unknown", "acknowledged"]


class LedgerStateError(RuntimeError):
    """The private projection ledger is absent, unsafe, or malformed."""


class LedgerConflict(RuntimeError):  # noqa: N818 - public contract name
    """A source or delivery identity conflicts with its durable provenance."""


class LedgerTransitionError(RuntimeError):  # noqa: N818 - public contract name
    """A requested delivery or consumption transition is invalid."""


@dataclass(frozen=True, slots=True)
class SourceKey:
    """Typed app-server identity. Raw values are never persisted by this module."""

    thread_id: ThreadId
    turn_id: TurnId
    item_id: ItemId

    def __post_init__(self) -> None:
        for name, value in (
            ("thread_id", self.thread_id),
            ("turn_id", self.turn_id),
            ("item_id", self.item_id),
        ):
            if not isinstance(value, str) or not value:
                raise ValueError(f"{name} must be a nonempty string")


@dataclass(frozen=True, slots=True)
class SourceRecord:
    sequence: int
    keyed_hash: str
    phase: MessagePhase
    renderer_version: int
    completed_at_ms: int
    part_count: int
    delivery: DeliveryState
    consumption: ConsumptionState


@dataclass(frozen=True, slots=True)
class AcceptResult:
    sequence: int
    duplicate: bool


@dataclass(frozen=True, slots=True)
class _DeliveryReceipt:
    identity_token: str
    binding_token: str


@dataclass(frozen=True, slots=True)
class _Entry:
    source_token: str
    keyed_hash: str
    sequence: int
    phase: MessagePhase
    renderer_version: int
    completed_at_ms: int
    part_tokens: tuple[_DeliveryReceipt | None, ...]
    delivery: DeliveryState = "accepted"


@dataclass(frozen=True, slots=True)
class _State:
    next_sequence: int = 1
    consumption_watermark: int = 0
    entries: tuple[_Entry, ...] = ()


class BridgeLedger:
    """A process-safe ledger that durably orders and deduplicates projections."""

    def __init__(self, path: Path, hmac_key: bytes) -> None:
        self._path = Path(path)
        self._lock_path = self._path.with_name(f".{self._path.name}.lock")
        self._hmac_key = _validated_key(hmac_key)
        with self._locked():
            self._load_unlocked()

    @classmethod
    def create(cls, path: Path, *, key: bytes) -> BridgeLedger:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            path.lstat()
        except FileNotFoundError:
            pass
        else:
            raise LedgerStateError("projection ledger already exists")
        ledger = cls.__new__(cls)
        ledger._path = path
        ledger._lock_path = path.with_name(f".{path.name}.lock")
        ledger._hmac_key = _validated_key(key)
        with ledger._locked():
            try:
                path.lstat()
            except FileNotFoundError:
                ledger._write_unlocked(_State())
            else:
                raise LedgerStateError("projection ledger already exists")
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
                raise LedgerStateError("projection ledger lock is not a regular file")
            if stat.S_IMODE(info.st_mode) != _PRIVATE_FILE_MODE:
                raise LedgerStateError("projection ledger lock has unsafe permissions")
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def _token(self, domain: bytes, *values: str) -> str:
        message = bytearray(domain)
        for value in values:
            encoded = value.encode("utf-8")
            message.extend(len(encoded).to_bytes(8, "big"))
            message.extend(encoded)
        return hmac.new(self._hmac_key, message, hashlib.sha256).hexdigest()

    def _source_token(self, source: SourceKey) -> str:
        return self._token(
            b"ccgram-interface-source-v1\0",
            source.thread_id,
            source.turn_id,
            source.item_id,
        )

    def accept(
        self,
        source: SourceKey,
        *,
        keyed_hash: str,
        phase: MessagePhase,
        renderer_version: int,
        completed_at_ms: int,
        part_count: int,
    ) -> AcceptResult:
        """Assign a sequence, or prove an exact retry without advancing it."""
        source = _validated_source(source)
        provenance = _validated_provenance(
            keyed_hash, phase, renderer_version, completed_at_ms, part_count
        )
        source_token = self._source_token(source)
        with self._locked():
            state = self._load_unlocked()
            existing = _find_entry(state, source_token)
            if existing is not None:
                if _entry_provenance(existing) != provenance:
                    raise LedgerConflict(
                        "source provenance conflicts with durable state"
                    )
                return AcceptResult(sequence=existing.sequence, duplicate=True)
            entry = _Entry(
                source_token=source_token,
                keyed_hash=keyed_hash,
                sequence=state.next_sequence,
                phase=phase,
                renderer_version=renderer_version,
                completed_at_ms=completed_at_ms,
                part_tokens=(None,) * part_count,
            )
            self._write_unlocked(
                replace(
                    state,
                    next_sequence=state.next_sequence + 1,
                    entries=(*state.entries, entry),
                )
            )
            return AcceptResult(sequence=entry.sequence, duplicate=False)

    def source(self, source: SourceKey) -> SourceRecord:
        token = self._source_token(_validated_source(source))
        with self._locked():
            state = self._load_unlocked()
        entry = _find_entry(state, token)
        if entry is None:
            raise KeyError("source is not present in projection ledger")
        return _public_record(entry, state.consumption_watermark)

    def records(self) -> tuple[SourceRecord, ...]:
        with self._locked():
            state = self._load_unlocked()
        return tuple(
            _public_record(entry, state.consumption_watermark)
            for entry in state.entries
        )

    def mark_queued(self, source: SourceKey) -> SourceRecord:
        token = self._source_token(_validated_source(source))
        with self._locked():
            state = self._load_unlocked()
            entry = _required_entry(state, token)
            if entry.delivery == "accepted":
                state = _replace_entry(state, replace(entry, delivery="queued"))
                self._write_unlocked(state)
            return _public_record(
                _required_entry(state, token), state.consumption_watermark
            )

    def mark_part_delivered(
        self,
        source: SourceKey,
        part_index: int,
        *,
        delivery_id: str,
    ) -> SourceRecord:
        token = self._source_token(_validated_source(source))
        if isinstance(part_index, bool) or not isinstance(part_index, int):
            raise ValueError("part index must be an integer")
        if not isinstance(delivery_id, str) or not delivery_id:
            raise ValueError("delivery id must be a nonempty string")
        identity_token = self._token(
            b"ccgram-interface-delivery-identity-v1\0", delivery_id
        )
        binding_token = self._token(
            b"ccgram-interface-delivery-binding-v1\0",
            token,
            str(part_index),
            delivery_id,
        )
        receipt = _DeliveryReceipt(identity_token, binding_token)
        with self._locked():
            state = self._load_unlocked()
            entry = _required_entry(state, token)
            if entry.delivery == "accepted":
                raise LedgerTransitionError("source has not entered the delivery queue")
            if not 0 <= part_index < len(entry.part_tokens):
                raise LedgerTransitionError("delivery part index is out of range")
            existing_location = _receipt_location(state, identity_token)
            if existing_location is not None:
                existing_source, existing_index, existing_receipt = existing_location
                if existing_source != token or existing_index != part_index:
                    raise LedgerConflict(
                        "delivery receipt is already bound to another source part"
                    )
                if not hmac.compare_digest(
                    existing_receipt.binding_token, binding_token
                ):
                    raise LedgerConflict("delivery receipt binding conflicts")
                return _public_record(entry, state.consumption_watermark)
            current = entry.part_tokens[part_index]
            if current is not None:
                raise LedgerConflict("delivery part conflicts with durable receipt")
            parts = list(entry.part_tokens)
            parts[part_index] = receipt
            part_tokens = tuple(parts)
            delivery: DeliveryState = "delivered" if all(part_tokens) else "queued"
            entry = replace(entry, part_tokens=part_tokens, delivery=delivery)
            state = _replace_entry(state, entry)
            self._write_unlocked(state)
            return _public_record(entry, state.consumption_watermark)

    def acknowledge_through(self, sequence: int) -> None:
        """Record an explicit consumption acknowledgement through one sequence."""
        if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence <= 0:
            raise ValueError("acknowledgement sequence must be positive")
        with self._locked():
            state = self._load_unlocked()
            if sequence >= state.next_sequence:
                raise LedgerTransitionError("acknowledgement sequence is unknown")
            candidates = tuple(
                entry for entry in state.entries if entry.sequence <= sequence
            )
            if any(entry.delivery != "delivered" for entry in candidates):
                raise LedgerTransitionError(
                    "consumption cannot precede complete delivery"
                )
            if sequence > state.consumption_watermark:
                self._write_unlocked(replace(state, consumption_watermark=sequence))

    def _load_unlocked(self) -> _State:
        try:
            info = self._path.lstat()
        except FileNotFoundError as exc:
            raise LedgerStateError("projection ledger is missing") from exc
        if not stat.S_ISREG(info.st_mode):
            raise LedgerStateError("projection ledger is not a regular file")
        if stat.S_IMODE(info.st_mode) != _PRIVATE_FILE_MODE:
            raise LedgerStateError("projection ledger has unsafe permissions")
        try:
            return _decode_state(json.loads(self._path.read_text(encoding="utf-8")))
        except LedgerStateError:
            raise
        except (
            OSError,
            UnicodeError,
            json.JSONDecodeError,
            TypeError,
            ValueError,
        ) as exc:
            raise LedgerStateError("projection ledger is corrupt") from exc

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


def _validated_key(key: bytes) -> bytes:
    if not isinstance(key, bytes) or len(key) < _MIN_HMAC_KEY_BYTES:
        raise ValueError("projection ledger HMAC key must contain at least 32 bytes")
    return key


def _validated_source(source: SourceKey) -> SourceKey:
    if not isinstance(source, SourceKey):
        raise TypeError("source must be a SourceKey")
    return source


def _valid_digest(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == _HEX_DIGEST_LENGTH
        and all(character in "0123456789abcdef" for character in value)
    )


def _validated_provenance(
    keyed_hash: str,
    phase: MessagePhase,
    renderer_version: int,
    completed_at_ms: int,
    part_count: int,
) -> tuple[str, MessagePhase, int, int, int]:
    if not _valid_digest(keyed_hash):
        raise ValueError("keyed content hash must be a lowercase SHA-256 hex digest")
    if phase not in ("commentary", "final_answer"):
        raise ValueError("phase is not user-visible")
    if (
        isinstance(renderer_version, bool)
        or not isinstance(renderer_version, int)
        or renderer_version <= 0
    ):
        raise ValueError("renderer version must be positive")
    if (
        isinstance(completed_at_ms, bool)
        or not isinstance(completed_at_ms, int)
        or completed_at_ms < 0
    ):
        raise ValueError("completion time must be a nonnegative integer")
    if (
        isinstance(part_count, bool)
        or not isinstance(part_count, int)
        or part_count <= 0
    ):
        raise ValueError("part count must be positive")
    return keyed_hash, phase, renderer_version, completed_at_ms, part_count


def _entry_provenance(entry: _Entry) -> tuple[str, MessagePhase, int, int, int]:
    return (
        entry.keyed_hash,
        entry.phase,
        entry.renderer_version,
        entry.completed_at_ms,
        len(entry.part_tokens),
    )


def _find_entry(state: _State, source_token: str) -> _Entry | None:
    return next(
        (
            entry
            for entry in state.entries
            if hmac.compare_digest(entry.source_token, source_token)
        ),
        None,
    )


def _required_entry(state: _State, source_token: str) -> _Entry:
    entry = _find_entry(state, source_token)
    if entry is None:
        raise LedgerTransitionError("source is not present in projection ledger")
    return entry


def _replace_entry(state: _State, replacement: _Entry) -> _State:
    return replace(
        state,
        entries=tuple(
            replacement if entry.source_token == replacement.source_token else entry
            for entry in state.entries
        ),
    )


def _receipt_location(
    state: _State, identity_token: str
) -> tuple[str, int, _DeliveryReceipt] | None:
    for entry in state.entries:
        for index, receipt in enumerate(entry.part_tokens):
            if receipt is not None and hmac.compare_digest(
                receipt.identity_token, identity_token
            ):
                return entry.source_token, index, receipt
    return None


def _public_record(entry: _Entry, watermark: int) -> SourceRecord:
    return SourceRecord(
        sequence=entry.sequence,
        keyed_hash=entry.keyed_hash,
        phase=entry.phase,
        renderer_version=entry.renderer_version,
        completed_at_ms=entry.completed_at_ms,
        part_count=len(entry.part_tokens),
        delivery=entry.delivery,
        consumption=("acknowledged" if entry.sequence <= watermark else "unknown"),
    )


def _encode_state(state: _State) -> dict[str, Any]:
    return {
        "version": _STATE_VERSION,
        "next_sequence": state.next_sequence,
        "consumption_watermark": state.consumption_watermark,
        "sources": [
            {
                "source_token": entry.source_token,
                "keyed_hash": entry.keyed_hash,
                "sequence": entry.sequence,
                "phase": entry.phase,
                "renderer_version": entry.renderer_version,
                "completed_at_ms": entry.completed_at_ms,
                "part_tokens": [
                    None
                    if receipt is None
                    else {
                        "identity_token": receipt.identity_token,
                        "binding_token": receipt.binding_token,
                    }
                    for receipt in entry.part_tokens
                ],
                "delivery": entry.delivery,
            }
            for entry in state.entries
        ],
    }


def _decode_state(raw: object) -> _State:
    if not isinstance(raw, Mapping) or set(raw) != {
        "version",
        "next_sequence",
        "consumption_watermark",
        "sources",
    }:
        raise LedgerStateError("projection ledger schema is invalid")
    if raw["version"] != _STATE_VERSION:
        raise LedgerStateError("projection ledger version is unsupported")
    next_sequence = _state_integer(raw["next_sequence"], minimum=1)
    watermark = _state_integer(raw["consumption_watermark"], minimum=0)
    sources = raw["sources"]
    if not isinstance(sources, list):
        raise LedgerStateError("projection ledger sources are invalid")
    entries = tuple(_decode_entry(value) for value in sources)
    _validate_state(entries, next_sequence, watermark)
    return _State(next_sequence, watermark, entries)


def _decode_entry(raw: object) -> _Entry:
    if not isinstance(raw, Mapping) or set(raw) != {
        "source_token",
        "keyed_hash",
        "sequence",
        "phase",
        "renderer_version",
        "completed_at_ms",
        "part_tokens",
        "delivery",
    }:
        raise LedgerStateError("projection ledger source schema is invalid")
    if not _valid_digest(raw["source_token"]) or not _valid_digest(raw["keyed_hash"]):
        raise LedgerStateError("projection ledger digest is invalid")
    phase = raw["phase"]
    delivery = raw["delivery"]
    if phase not in ("commentary", "final_answer"):
        raise LedgerStateError("projection ledger phase is invalid")
    if delivery not in ("accepted", "queued", "delivered"):
        raise LedgerStateError("projection ledger delivery state is invalid")
    parts = raw["part_tokens"]
    if not isinstance(parts, list) or not parts:
        raise LedgerStateError("projection ledger parts are invalid")
    receipts = tuple(_decode_receipt(value) for value in parts)
    entry = _Entry(
        source_token=cast(str, raw["source_token"]),
        keyed_hash=cast(str, raw["keyed_hash"]),
        sequence=_state_integer(raw["sequence"], minimum=1),
        phase=cast(MessagePhase, phase),
        renderer_version=_state_integer(raw["renderer_version"], minimum=1),
        completed_at_ms=_state_integer(raw["completed_at_ms"], minimum=0),
        part_tokens=receipts,
        delivery=cast(DeliveryState, delivery),
    )
    expected = "delivered" if all(entry.part_tokens) else entry.delivery
    if (
        (entry.delivery == "accepted" and any(entry.part_tokens))
        or (expected == "delivered" and entry.delivery != "delivered")
        or (entry.delivery == "delivered" and not all(entry.part_tokens))
    ):
        raise LedgerStateError("projection ledger delivery relationship is invalid")
    return entry


def _decode_receipt(raw: object) -> _DeliveryReceipt | None:
    if raw is None:
        return None
    if not isinstance(raw, Mapping) or set(raw) != {
        "identity_token",
        "binding_token",
    }:
        raise LedgerStateError("projection ledger delivery receipt is invalid")
    identity_token = raw["identity_token"]
    binding_token = raw["binding_token"]
    if not _valid_digest(identity_token) or not _valid_digest(binding_token):
        raise LedgerStateError("projection ledger delivery receipt is invalid")
    return _DeliveryReceipt(cast(str, identity_token), cast(str, binding_token))


def _state_integer(raw: object, *, minimum: int) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < minimum:
        raise LedgerStateError("projection ledger integer is invalid")
    return raw


def _validate_state(
    entries: tuple[_Entry, ...], next_sequence: int, watermark: int
) -> None:
    sequences = tuple(entry.sequence for entry in entries)
    if sequences != tuple(range(1, len(entries) + 1)):
        raise LedgerStateError("projection ledger sequence is invalid")
    if next_sequence != len(entries) + 1:
        raise LedgerStateError("projection ledger next sequence is invalid")
    if len({entry.source_token for entry in entries}) != len(entries):
        raise LedgerStateError("projection ledger contains duplicate sources")
    receipts = tuple(
        receipt
        for entry in entries
        for receipt in entry.part_tokens
        if receipt is not None
    )
    if len({receipt.identity_token for receipt in receipts}) != len(receipts):
        raise LedgerStateError("projection ledger contains reused delivery receipts")
    if len({receipt.binding_token for receipt in receipts}) != len(receipts):
        raise LedgerStateError("projection ledger contains duplicate receipt bindings")
    if watermark >= next_sequence:
        raise LedgerStateError("projection ledger consumption watermark is invalid")
    if any(
        entry.sequence <= watermark and entry.delivery != "delivered"
        for entry in entries
    ):
        raise LedgerStateError("consumption precedes complete delivery")
