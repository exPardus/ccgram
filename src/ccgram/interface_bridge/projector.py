"""Fail-closed projection of visible Codex Interface message items."""

from __future__ import annotations

import hashlib
import hmac
import math
import re
import unicodedata
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Final, Literal, cast

from .binding import BindingStore
from .ledger import BridgeLedger, SourceKey
from .protocol import AgentMessageItem, ItemCompleted, MessagePhase


_MIN_KEY_BYTES = 32
_MAX_INPUT_CHARS = 1_000_000
_AUDIT_LIMIT = 256
_MARKDOWN_SPECIALS = re.compile(r"([_\*\[\]\(\)~`>#+\-=|{}.!\\])")
_BEARER = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{16,}")
_PEM_PRIVATE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
_KNOWN_TOKEN = re.compile(r"\b(?:sk|gh[opsu]|xox[baprs])-[-A-Za-z0-9_]{20,}\b")
_ENTROPY_CANDIDATE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z0-9+/=_-]{32,}(?![A-Za-z0-9])")
_MAX_SEQUENCE_DIGITS = 20
_MAX_PART_DIGITS = 10
_SURROGATE_MIN = 0xD800
_SURROGATE_MAX = 0xDFFF
_CONTROL_LIMIT = 0x20
_ENTROPY_CLASS_COUNT = 3
_ENTROPY_THRESHOLD = 4.0
_LOWERCASE = re.compile(r"[a-z]")
_UPPERCASE = re.compile(r"[A-Z]")
_DIGIT = re.compile(r"[0-9]")


class ProjectionError(RuntimeError):
    """A visible item could not be rendered within the closed contract."""


class _ProjectionDrop:
    __slots__ = ()

    def __repr__(self) -> str:
        return "ProjectionDrop"


ProjectionDrop: Final = _ProjectionDrop()


@dataclass(frozen=True, slots=True)
class ProjectionDraft:
    source: SourceKey
    phase: MessagePhase
    content_hash: str
    completed_at_ms: int
    body_parts: tuple[str, ...]
    renderer_version: int


@dataclass(frozen=True, slots=True)
class ProjectedItem:
    """A delivery-ready projection with raw provenance held only in memory."""

    source: SourceKey
    phase: MessagePhase
    sequence: int
    content_hash: str
    completed_at_ms: int
    renderer_version: int
    parts: tuple[str, ...]


class SecretScanner:
    """High-confidence secret checks without retaining candidate content."""

    def __init__(self, *, key: bytes, configured_values: Iterable[str] = ()) -> None:
        self._key = _validated_key(key, "secret scanner")
        values: list[str] = []
        for value in configured_values:
            if not isinstance(value, str):
                raise TypeError("configured secret values must be strings")
            if value:
                values.append(value)
        self._configured_values = tuple(values)

    def scan(self, text: str) -> str | None:
        if any(value in text for value in self._configured_values):
            return "configured_value"
        if _BEARER.search(text):
            return "bearer_credential"
        if _PEM_PRIVATE.search(text):
            return "private_key"
        if _KNOWN_TOKEN.search(text):
            return "known_token"
        if any(
            _looks_high_entropy(match.group())
            for match in _ENTROPY_CANDIDATE.finditer(text)
        ):
            return "high_entropy_token"
        return None

    def fingerprint(self, text: str) -> str:
        return hmac.new(self._key, text.encode(), hashlib.sha256).hexdigest()


class VisibleItemProjector:
    """Allow only exact-thread completed commentary and final assistant items."""

    def __init__(
        self,
        *,
        binding_store: BindingStore,
        scanner: SecretScanner,
        hash_key: bytes,
        max_chars: int = 4096,
        renderer_version: int = 1,
    ) -> None:
        self._binding_store = binding_store
        self._scanner = scanner
        self._hash_key = _validated_key(hash_key, "projection hash")
        if isinstance(max_chars, bool) or not isinstance(max_chars, int):
            raise TypeError("projection size must be an integer")
        if max_chars <= self._reserved_header_length():
            raise ValueError("projection size is too small for provenance chrome")
        if (
            isinstance(renderer_version, bool)
            or not isinstance(renderer_version, int)
            or renderer_version <= 0
        ):
            raise ValueError("renderer version must be positive")
        self._max_chars = max_chars
        self._renderer_version = renderer_version
        self._audit: deque[dict[str, str]] = deque(maxlen=_AUDIT_LIMIT)

    def prepare(self, event: object) -> ProjectionDraft | _ProjectionDrop:
        if not isinstance(event, ItemCompleted):
            return self._drop("not_item_completed")
        binding = self._binding_store.active_binding()
        if binding is None:
            return self._drop("binding_absent")
        if event.thread_id != binding.thread_id:
            return self._drop("thread_mismatch")
        item = event.item
        if not isinstance(item, AgentMessageItem):
            return self._drop("item_not_visible_assistant")
        if item.phase not in ("commentary", "final_answer"):
            return self._drop("phase_not_visible")
        phase = cast(MessagePhase, item.phase)
        try:
            normalized = _normalized_text(item.text)
        except ProjectionError:
            return self._drop("invalid_text")
        rule = self._scanner.scan(normalized)
        if rule is not None:
            self._audit.append(
                {
                    "reason": "secret",
                    "rule_id": rule,
                    "content_hash": self._scanner.fingerprint(normalized),
                }
            )
            return ProjectionDrop
        escaped = _escape_markdown(normalized)
        body_parts = _split_text(
            escaped, self._max_chars - self._reserved_header_length()
        )
        content_hash = _keyed_content_hash(
            self._hash_key, phase, escaped, self._renderer_version
        )
        return ProjectionDraft(
            source=SourceKey(event.thread_id, event.turn_id, item.id),
            phase=phase,
            content_hash=content_hash,
            completed_at_ms=event.completed_at_ms,
            body_parts=body_parts,
            renderer_version=self._renderer_version,
        )

    def finalize(self, draft: ProjectionDraft, sequence: int) -> ProjectedItem:
        if (
            isinstance(sequence, bool)
            or not isinstance(sequence, int)
            or sequence <= 0
            or len(str(sequence)) > _MAX_SEQUENCE_DIGITS
        ):
            raise ProjectionError("projection sequence cannot be rendered")
        count = len(draft.body_parts)
        label = "commentary" if draft.phase == "commentary" else "final"
        parts = tuple(
            _render_part(label, sequence, index, count, body)
            for index, body in enumerate(draft.body_parts, start=1)
        )
        if any(len(part) > self._max_chars for part in parts):
            raise ProjectionError("projection exceeds the configured message size")
        return ProjectedItem(
            source=draft.source,
            phase=draft.phase,
            sequence=sequence,
            content_hash=draft.content_hash,
            completed_at_ms=draft.completed_at_ms,
            renderer_version=draft.renderer_version,
            parts=parts,
        )

    def audit_snapshot(self) -> tuple[Mapping[str, str], ...]:
        return tuple(dict(record) for record in self._audit)

    def _drop(self, reason: str) -> _ProjectionDrop:
        self._audit.append({"reason": reason})
        return ProjectionDrop

    @staticmethod
    def _reserved_header_length() -> int:
        return len(
            "Interface · commentary · #"
            + "9" * _MAX_SEQUENCE_DIGITS
            + " · "
            + "9" * _MAX_PART_DIGITS
            + "/"
            + "9" * _MAX_PART_DIGITS
            + "\n\n"
        )


class DurableProjection:
    """Join fail-closed visibility filtering to durable order and delivery state."""

    def __init__(self, projector: VisibleItemProjector, ledger: BridgeLedger) -> None:
        self._projector = projector
        self._ledger = ledger

    def project(self, event: object) -> ProjectedItem | _ProjectionDrop:
        draft = self._projector.prepare(event)
        if not isinstance(draft, ProjectionDraft):
            return ProjectionDrop
        accepted = self._ledger.accept(
            draft.source,
            keyed_hash=draft.content_hash,
            phase=draft.phase,
            renderer_version=draft.renderer_version,
            completed_at_ms=draft.completed_at_ms,
            part_count=len(draft.body_parts),
        )
        if accepted.duplicate:
            return ProjectionDrop
        return self._projector.finalize(draft, accepted.sequence)

    def mark_queued(self, item: ProjectedItem) -> None:
        self._ledger.mark_queued(item.source)

    def mark_part_delivered(
        self, item: ProjectedItem, part_index: int, *, delivery_id: str
    ) -> None:
        self._ledger.mark_part_delivered(
            item.source, part_index, delivery_id=delivery_id
        )


def _validated_key(key: bytes, purpose: str) -> bytes:
    if not isinstance(key, bytes) or len(key) < _MIN_KEY_BYTES:
        raise ValueError(f"{purpose} key must contain at least 32 bytes")
    return key


def _normalized_text(text: str) -> str:
    if not isinstance(text, str):
        raise ProjectionError("projected text is not a string")
    if not text or len(text) > _MAX_INPUT_CHARS:
        raise ProjectionError("projected text size is invalid")
    normalized = unicodedata.normalize(
        "NFC", text.replace("\r\n", "\n").replace("\r", "\n")
    )
    if any(
        ord(character) == 0
        or _SURROGATE_MIN <= ord(character) <= _SURROGATE_MAX
        or (ord(character) < _CONTROL_LIMIT and character not in "\n\t")
        for character in normalized
    ):
        raise ProjectionError("projected text contains unsafe Unicode")
    return normalized


def _escape_markdown(text: str) -> str:
    return _MARKDOWN_SPECIALS.sub(r"\\\1", text)


def _keyed_content_hash(
    key: bytes, phase: MessagePhase, escaped: str, renderer_version: int
) -> str:
    payload = (
        f"ccgram-interface-render-v{renderer_version}\0{phase}\0{escaped}"
    ).encode()
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


def _split_text(text: str, capacity: int) -> tuple[str, ...]:
    parts: list[str] = []
    remaining = text
    while len(remaining) > capacity:
        boundary = max(
            remaining.rfind("\n", 0, capacity + 1),
            remaining.rfind(" ", 0, capacity + 1),
        )
        if boundary <= 0:
            boundary = capacity
        while boundary > 0 and _has_odd_backslash_run(text=remaining, end=boundary):
            boundary -= 1
        if boundary == 0:
            raise ProjectionError("projection cannot split a Markdown escape safely")
        parts.append(remaining[:boundary])
        remaining = remaining[boundary:]
        if remaining.startswith(" "):
            remaining = remaining[1:]
    parts.append(remaining)
    if len(parts) >= 10**_MAX_PART_DIGITS:
        raise ProjectionError("projection has too many parts")
    return tuple(parts)


def _has_odd_backslash_run(*, text: str, end: int) -> bool:
    start = end
    while start > 0 and text[start - 1] == "\\":
        start -= 1
    return (end - start) % 2 == 1


def _render_part(
    label: Literal["commentary", "final"],
    sequence: int,
    index: int,
    count: int,
    body: str,
) -> str:
    header = f"Interface · {label} · #{sequence}"
    if count > 1:
        header += f" · {index}/{count}"
    return f"{header}\n\n{body}"


def _looks_high_entropy(value: str) -> bool:
    classes = sum(
        bool(pattern.search(value)) for pattern in (_LOWERCASE, _UPPERCASE, _DIGIT)
    )
    if classes < _ENTROPY_CLASS_COUNT:
        return False
    frequencies = {character: value.count(character) for character in set(value)}
    entropy = -sum(
        (count / len(value)) * math.log2(count / len(value))
        for count in frequencies.values()
    )
    return entropy >= _ENTROPY_THRESHOLD
