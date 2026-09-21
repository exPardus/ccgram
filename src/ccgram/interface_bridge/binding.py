"""Private attended binding state for one Codex Interface thread."""

from __future__ import annotations

import fcntl
import hashlib
import hmac
import json
import os
import secrets
import stat
import tempfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast
from uuid import UUID

from .protocol import ThreadId

if TYPE_CHECKING:
    from ..thread_router import ThreadRouter


_STATE_VERSION = 2
_CODE_LIFETIME = timedelta(minutes=10)
_AUDIT_LIMIT = 256
_MIN_HMAC_KEY_BYTES = 32
_PRIVATE_FILE_MODE = 0o600
_MAX_REASON_LENGTH = 64
_REASON_CHARACTERS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_-")
_BINDING_CODE_LENGTH = 43
_BINDING_CODE_CHARACTERS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-"
)


class BindingStateError(RuntimeError):
    """Private binding state is absent, unsafe, or malformed."""


class BindingRejected(RuntimeError):  # noqa: N818 - public contract name
    """An attended binding attempt failed closed."""


class BindingConflict(RuntimeError):  # noqa: N818 - public contract name
    """More than one producer would own a destination."""


@dataclass(frozen=True, slots=True)
class InterfaceDestination:
    """Raw Telegram identity kept only in the private bridge store."""

    user_id: int
    chat_id: int
    topic_id: int

    def __post_init__(self) -> None:
        for name, value in (
            ("user_id", self.user_id),
            ("chat_id", self.chat_id),
            ("topic_id", self.topic_id),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name} must be a positive integer")


@dataclass(frozen=True, slots=True)
class BindingCandidate:
    """Content-free facts about one candidate binding command message."""

    destination: InterfaceDestination
    sender_user_id: int
    allowlisted_user_ids: frozenset[int]
    chat_type: str
    is_text: bool
    is_new_message: bool
    is_edited: bool = False
    is_forwarded: bool = False
    is_bot: bool = False
    is_channel_post: bool = False


@dataclass(frozen=True, slots=True)
class InterfaceBinding:
    thread_id: ThreadId
    destination: InterfaceDestination
    bound_at: datetime


@dataclass(frozen=True, slots=True)
class PendingBindingCode:
    thread_id: ThreadId
    digest: str
    issued_at: datetime
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class _RedeemedBindingCode:
    thread_id: ThreadId
    digest: str
    issued_at: datetime
    expires_at: datetime
    redeemed_at: datetime


@dataclass(frozen=True, slots=True)
class DisabledLegacyRoute:
    user_id: int
    chat_id: int | None
    topic_id: int
    window_id: str
    reason: str
    disabled_at: datetime


@dataclass(frozen=True, slots=True)
class _AuditRecord:
    event: Literal[
        "code_issued",
        "code_redeemed",
        "legacy_routes_disabled",
        "direct_runtime_disabled",
    ]
    at: datetime


@dataclass(frozen=True, slots=True)
class _State:
    pending_code: PendingBindingCode | None = None
    active_binding: InterfaceBinding | None = None
    redeemed_code: _RedeemedBindingCode | None = None
    disabled_routes: tuple[DisabledLegacyRoute, ...] = ()
    direct_runtime_enabled: bool = True
    audit: tuple[_AuditRecord, ...] = ()


class BindingStore:
    """Versioned private state with process-safe atomic transactions."""

    def __init__(self, path: Path, hmac_key: bytes) -> None:
        self._path = Path(path)
        self._lock_path = self._path.with_name(f".{self._path.name}.lock")
        self._hmac_key = self._validate_key(hmac_key)
        with self._locked():
            self._load_unlocked()

    @classmethod
    def create(cls, path: Path, *, key: bytes) -> BindingStore:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            path.lstat()
        except FileNotFoundError:
            pass
        else:
            raise BindingStateError("binding state already exists")

        store = cls.__new__(cls)
        store._path = path
        store._lock_path = path.with_name(f".{path.name}.lock")
        store._hmac_key = store._validate_key(key)
        with store._locked():
            try:
                path.lstat()
            except FileNotFoundError:
                store._write_unlocked(_State())
            else:
                raise BindingStateError("binding state already exists")
        return store

    @staticmethod
    def _validate_key(key: bytes) -> bytes:
        if not isinstance(key, bytes) or len(key) < _MIN_HMAC_KEY_BYTES:
            raise ValueError("binding HMAC key must contain at least 32 bytes")
        return key

    @contextmanager
    def _locked(self) -> Iterator[None]:
        flags = os.O_RDWR | os.O_CREAT | os.O_CLOEXEC
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(self._lock_path, flags, 0o600)
        try:
            lock_info = os.fstat(fd)
            if not stat.S_ISREG(lock_info.st_mode):
                raise BindingStateError("binding lock is not a regular file")
            lock_mode = stat.S_IMODE(lock_info.st_mode)
            if lock_mode != _PRIVATE_FILE_MODE:
                raise BindingStateError("binding lock has unsafe permissions")
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def _digest(self, plaintext: str) -> str:
        return hmac.new(
            self._hmac_key, plaintext.encode("utf-8"), hashlib.sha256
        ).hexdigest()

    def issue_code(self, thread_id: ThreadId, now: datetime) -> str:
        issued_at = _validated_time(now)
        validated_thread_id = _validated_thread_id(thread_id)
        with self._locked():
            state = self._load_unlocked()
            if state.active_binding is not None:
                raise BindingRejected("an active binding already exists")
            code = secrets.token_urlsafe(32)
            pending = PendingBindingCode(
                thread_id=validated_thread_id,
                digest=self._digest(code),
                issued_at=issued_at,
                expires_at=issued_at + _CODE_LIFETIME,
            )
            state = replace(
                state,
                pending_code=pending,
                audit=_append_audit(state.audit, "code_issued", issued_at),
            )
            self._write_unlocked(state)
        return code

    def redeem_code(
        self,
        code: str,
        candidate: BindingCandidate,
        *,
        router: ThreadRouter,
        source_window_id: str,
        reason: str,
        producers: Iterable[str],
        now: datetime,
    ) -> InterfaceBinding:
        """Bind and quiesce the retired mirror in one locked state transaction."""
        redeemed_at = _validated_time(now)
        _validate_candidate(candidate)
        if not isinstance(code, str) or not code:
            raise BindingRejected("binding code is invalid")
        if not isinstance(source_window_id, str) or not source_window_id:
            raise ValueError("source window id must be nonempty")
        validated_reason = _validated_reason(reason)
        supplied_producers = _validated_producers(producers)
        supplied_digest = self._digest(code)
        wanted_window = source_window_id.casefold()
        with self._locked():
            state = self._load_unlocked()
            if state.active_binding is not None:
                raise BindingRejected("binding code is unavailable")
            pending = state.pending_code
            if pending is None:
                raise BindingRejected("binding code is unavailable")
            matches = hmac.compare_digest(supplied_digest, pending.digest)
            if not matches:
                raise BindingRejected("binding code is invalid")
            if redeemed_at < pending.issued_at:
                raise BindingRejected("binding code is not yet valid")
            if redeemed_at >= pending.expires_at:
                raise BindingRejected("binding code is expired")

            binding = InterfaceBinding(
                thread_id=pending.thread_id,
                destination=candidate.destination,
                bound_at=redeemed_at,
            )
            additions = _plan_atomic_cutover(
                router=router,
                destination=candidate.destination,
                source_window_id=wanted_window,
                direct_thread_id=pending.thread_id,
                additional_producers=supplied_producers,
                known_routes=state.disabled_routes,
                reason=validated_reason,
                disabled_at=redeemed_at,
            )
            audit = _append_audit(state.audit, "code_redeemed", redeemed_at)
            if additions:
                audit = _append_audit(audit, "legacy_routes_disabled", redeemed_at)
            new_state = replace(
                state,
                pending_code=None,
                active_binding=binding,
                redeemed_code=_RedeemedBindingCode(
                    thread_id=pending.thread_id,
                    digest=pending.digest,
                    issued_at=pending.issued_at,
                    expires_at=pending.expires_at,
                    redeemed_at=redeemed_at,
                ),
                disabled_routes=(*state.disabled_routes, *additions),
                direct_runtime_enabled=True,
                audit=audit,
            )
            self._write_unlocked(new_state)
            self._install_route_predicate_unlocked(router, new_state)
            return binding

    def active_binding(self) -> InterfaceBinding | None:
        with self._locked():
            return self._load_unlocked().active_binding
    def pending_thread_id(self) -> ThreadId | None:
        """Return only the typed target needed for an idle precondition check."""
        with self._locked():
            pending = self._load_unlocked().pending_code
        return None if pending is None else pending.thread_id

    def assert_single_producer(
        self,
        destination: InterfaceDestination,
        *,
        producers: Iterable[str],
    ) -> str | None:
        """Require zero producers or the bound Codex thread as the sole producer."""
        with self._locked():
            binding = self._load_unlocked().active_binding
        if binding is None or binding.destination != destination:
            raise BindingConflict("destination is not the active binding")
        active = frozenset(producers)
        if any(not isinstance(producer, str) or not producer for producer in active):
            raise BindingConflict("producer identity is invalid")
        if len(active) > 1:
            raise BindingConflict("multiple active producers for destination")
        if not active:
            return None
        producer = next(iter(active))
        if producer != binding.thread_id:
            raise BindingConflict("destination has an unexpected active producer")
        return producer

    def disable_legacy_routes(
        self,
        router: ThreadRouter,
        source_window_id: str,
        reason: str,
        *,
        now: datetime | None = None,
    ) -> int:
        """Persist and install dormant overlays for every matching legacy route."""
        if not isinstance(source_window_id, str) or not source_window_id:
            raise ValueError("source window id must be nonempty")
        disabled_at = _validated_time(now if now is not None else datetime.now(UTC))
        validated_reason = _validated_reason(reason)
        wanted_window = source_window_id.casefold()
        candidates = tuple(
            (user_id, chat_id, topic_id, window_id)
            for user_id, chat_id, topic_id, window_id in (
                router.iter_route_preimages_with_chat()
            )
            if window_id.casefold() == wanted_window
        )
        with self._locked():
            state = self._load_unlocked()
            known = {_route_key(route) for route in state.disabled_routes}
            additions = tuple(
                DisabledLegacyRoute(
                    user_id=user_id,
                    chat_id=chat_id,
                    topic_id=topic_id,
                    window_id=window_id,
                    reason=validated_reason,
                    disabled_at=disabled_at,
                )
                for user_id, chat_id, topic_id, window_id in candidates
                if (user_id, chat_id, topic_id, window_id.casefold()) not in known
            )
            if additions:
                state = replace(
                    state,
                    disabled_routes=(*state.disabled_routes, *additions),
                    audit=_append_audit(
                        state.audit, "legacy_routes_disabled", disabled_at
                    ),
                )
                self._write_unlocked(state)
        self.install_route_predicate(router)
        return len(additions)

    def install_route_predicate(self, router: ThreadRouter) -> None:
        """Feed a private overlay snapshot into the router's narrow seam."""
        with self._locked():
            self._install_route_predicate_unlocked(router, self._load_unlocked())

    @staticmethod
    def _install_route_predicate_unlocked(router: ThreadRouter, state: _State) -> None:
        disabled = (
            frozenset(_route_key(route) for route in state.disabled_routes)
            if state.direct_runtime_enabled
            else frozenset()
        )

        def route_is_disabled(
            user_id: int,
            chat_id: int | None,
            topic_id: int,
            window_id: str,
        ) -> bool:
            return (user_id, chat_id, topic_id, window_id.casefold()) in disabled

        router.set_disabled_route_predicate(route_is_disabled)

    def legacy_route_is_disabled(
        self,
        user_id: int,
        topic_id: int,
        chat_id: int | None,
        window_id: str,
    ) -> bool:
        with self._locked():
            state = self._load_unlocked()
            disabled = (
                {_route_key(route) for route in state.disabled_routes}
                if state.direct_runtime_enabled
                else set()
            )
        return (user_id, chat_id, topic_id, window_id.casefold()) in disabled

    def direct_runtime_enabled(self) -> bool:
        """Return the durable startup switch for the direct writer."""
        with self._locked():
            return self._load_unlocked().direct_runtime_enabled

    def disable_direct_runtime(
        self, router: ThreadRouter, *, now: datetime | None = None
    ) -> None:
        """Persist rollback before restoring preserved legacy route overlays."""
        disabled_at = _validated_time(now if now is not None else datetime.now(UTC))
        with self._locked():
            state = self._load_unlocked()
            if state.active_binding is None:
                raise BindingRejected("an active binding is required for rollback")
            if state.direct_runtime_enabled:
                state = replace(
                    state,
                    direct_runtime_enabled=False,
                    audit=_append_audit(
                        state.audit, "direct_runtime_disabled", disabled_at
                    ),
                )
                self._write_unlocked(state)
            self._install_route_predicate_unlocked(router, state)

    def _load_unlocked(self) -> _State:
        try:
            info = self._path.lstat()
        except FileNotFoundError as exc:
            raise BindingStateError("binding state is missing") from exc
        if not stat.S_ISREG(info.st_mode):
            raise BindingStateError("binding state is not a regular file")
        if stat.S_IMODE(info.st_mode) != _PRIVATE_FILE_MODE:
            raise BindingStateError("binding state has unsafe permissions")
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            return _decode_state(raw)
        except BindingStateError:
            raise
        except (
            OSError,
            UnicodeError,
            json.JSONDecodeError,
            TypeError,
            ValueError,
        ) as exc:
            raise BindingStateError("binding state is corrupt") from exc

    def _write_unlocked(self, state: _State) -> None:
        payload = json.dumps(
            _encode_state(state), sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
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


def _validated_time(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("binding time must be timezone-aware")
    return value.astimezone(UTC)


def _validated_thread_id(value: ThreadId) -> ThreadId:
    if not isinstance(value, str):
        raise ValueError("thread id must be a canonical UUID")
    try:
        parsed = UUID(value)
    except ValueError as exc:
        raise ValueError("thread id must be a canonical UUID") from exc
    if str(parsed) != value:
        raise ValueError("thread id must be a canonical UUID")
    return ThreadId(value)


def _validated_reason(value: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > _MAX_REASON_LENGTH
        or value[0] not in _REASON_CHARACTERS - {"_", "-"}
        or any(character not in _REASON_CHARACTERS for character in value)
    ):
        raise ValueError("disabled-route reason must be a short identifier")
    return value


def _validated_producers(values: Iterable[str]) -> set[str]:
    if isinstance(values, (str, bytes)):
        raise BindingConflict("producer identities are invalid")
    try:
        producers = set(values)
    except TypeError as exc:
        raise BindingConflict("producer identities are invalid") from exc
    if any(not isinstance(value, str) or not value for value in producers):
        raise BindingConflict("producer identities are invalid")
    return producers


def _route_key(
    route: DisabledLegacyRoute,
) -> tuple[int, int | None, int, str]:
    return (
        route.user_id,
        route.chat_id,
        route.topic_id,
        route.window_id.casefold(),
    )


def _plan_atomic_cutover(
    *,
    router: ThreadRouter,
    destination: InterfaceDestination,
    source_window_id: str,
    direct_thread_id: ThreadId,
    additional_producers: set[str],
    known_routes: tuple[DisabledLegacyRoute, ...],
    reason: str,
    disabled_at: datetime,
) -> tuple[DisabledLegacyRoute, ...]:
    preimages = tuple(router.iter_route_preimages_with_chat())
    retiring = tuple(
        route for route in preimages if route[3].casefold() == source_window_id
    )
    destination_key = (destination.chat_id, destination.topic_id)
    if not retiring or not any(
        _effective_route_destination(route) == destination_key for route in retiring
    ):
        raise BindingConflict("destination is not owned by the retired source producer")

    remaining_destination_producers = {
        window_id
        for user_id, chat_id, topic_id, window_id in (
            router.iter_thread_bindings_with_chat()
        )
        if ((user_id if chat_id is None else chat_id), topic_id) == destination_key
        and window_id.casefold() != source_window_id
    }
    post_cutover_producers = (
        remaining_destination_producers | additional_producers | {str(direct_thread_id)}
    )
    if post_cutover_producers != {str(direct_thread_id)}:
        raise BindingConflict("destination would have more than one active producer")

    known = {_route_key(route) for route in known_routes}
    return tuple(
        DisabledLegacyRoute(
            user_id=user_id,
            chat_id=chat_id,
            topic_id=topic_id,
            window_id=window_id,
            reason=reason,
            disabled_at=disabled_at,
        )
        for user_id, chat_id, topic_id, window_id in retiring
        if (user_id, chat_id, topic_id, window_id.casefold()) not in known
    )


def _effective_route_destination(
    route: tuple[int, int | None, int, str],
) -> tuple[int, int]:
    user_id, chat_id, topic_id, _window_id = route
    return (user_id if chat_id is None else chat_id, topic_id)


def _validate_candidate(candidate: BindingCandidate) -> None:
    if not _candidate_shape_is_valid(candidate):
        raise BindingRejected("binding candidate is invalid")
    failures = (
        (candidate.is_edited, "edited binding messages are ineligible"),
        (candidate.is_forwarded, "forwarded binding messages are ineligible"),
        (candidate.is_bot, "bot binding messages are ineligible"),
        (candidate.is_channel_post, "channel binding messages are ineligible"),
        (
            candidate.chat_type != "private",
            "non-private binding messages are ineligible",
        ),
        (
            candidate.sender_user_id not in candidate.allowlisted_user_ids,
            "binding user is not allowlisted",
        ),
        (
            candidate.destination.user_id != candidate.sender_user_id,
            "binding user does not own the destination",
        ),
        (
            candidate.destination.chat_id != candidate.sender_user_id,
            "binding chat is not the sender's private chat",
        ),
        (not candidate.is_new_message, "replayed binding messages are ineligible"),
        (not candidate.is_text, "binding message must be text"),
    )
    for rejected, message in failures:
        if rejected:
            raise BindingRejected(message)


def _candidate_shape_is_valid(candidate: object) -> bool:
    if not isinstance(candidate, BindingCandidate):
        return False
    if (
        isinstance(candidate.sender_user_id, bool)
        or not isinstance(candidate.sender_user_id, int)
        or candidate.sender_user_id <= 0
        or not isinstance(candidate.allowlisted_user_ids, frozenset)
        or not isinstance(candidate.chat_type, str)
    ):
        return False
    if any(
        isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0
        for user_id in candidate.allowlisted_user_ids
    ):
        return False
    return all(
        isinstance(value, bool)
        for value in (
            candidate.is_text,
            candidate.is_new_message,
            candidate.is_edited,
            candidate.is_forwarded,
            candidate.is_bot,
            candidate.is_channel_post,
        )
    )


def _append_audit(
    audit: tuple[_AuditRecord, ...],
    event: Literal[
        "code_issued",
        "code_redeemed",
        "legacy_routes_disabled",
        "direct_runtime_disabled",
    ],
    at: datetime,
) -> tuple[_AuditRecord, ...]:
    return (*audit, _AuditRecord(event=event, at=at))[-_AUDIT_LIMIT:]


def _iso(value: datetime) -> str:
    return _validated_time(value).isoformat()


def _parse_time(value: Any) -> datetime:
    if not isinstance(value, str):
        raise BindingStateError("binding state is corrupt")
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise BindingStateError("binding state is corrupt")
    return parsed.astimezone(UTC)


def _encode_destination(destination: InterfaceDestination) -> dict[str, int]:
    return {
        "user_id": destination.user_id,
        "chat_id": destination.chat_id,
        "topic_id": destination.topic_id,
    }


def _decode_destination(raw: Any) -> InterfaceDestination:
    if not isinstance(raw, dict) or set(raw) != {"user_id", "chat_id", "topic_id"}:
        raise BindingStateError("binding state is corrupt")
    return InterfaceDestination(
        user_id=raw["user_id"], chat_id=raw["chat_id"], topic_id=raw["topic_id"]
    )


def _encode_state(state: _State) -> dict[str, Any]:
    pending = state.pending_code
    binding = state.active_binding
    redeemed = state.redeemed_code
    return {
        "version": _STATE_VERSION,
        "pending_code": None
        if pending is None
        else {
            "thread_id": pending.thread_id,
            "digest": pending.digest,
            "issued_at": _iso(pending.issued_at),
            "expires_at": _iso(pending.expires_at),
        },
        "active_binding": None
        if binding is None
        else {
            "thread_id": binding.thread_id,
            "destination": _encode_destination(binding.destination),
            "bound_at": _iso(binding.bound_at),
        },
        "redeemed_code": None
        if redeemed is None
        else {
            "thread_id": redeemed.thread_id,
            "digest": redeemed.digest,
            "issued_at": _iso(redeemed.issued_at),
            "expires_at": _iso(redeemed.expires_at),
            "redeemed_at": _iso(redeemed.redeemed_at),
        },
        "disabled_routes": [
            {
                "user_id": route.user_id,
                "chat_id": route.chat_id,
                "topic_id": route.topic_id,
                "window_id": route.window_id,
                "reason": route.reason,
                "disabled_at": _iso(route.disabled_at),
            }
            for route in state.disabled_routes
        ],
        "direct_runtime_enabled": state.direct_runtime_enabled,
        "audit": [
            {"event": record.event, "at": _iso(record.at)} for record in state.audit
        ],
    }


def _decode_state(raw: Any) -> _State:
    version_one_keys = {
        "version",
        "pending_code",
        "active_binding",
        "redeemed_code",
        "disabled_routes",
        "audit",
    }
    version_two_keys = version_one_keys | {"direct_runtime_enabled"}
    if not isinstance(raw, dict) or set(raw) not in (
        version_one_keys,
        version_two_keys,
    ):
        raise BindingStateError("binding state is corrupt")
    if type(raw["version"]) is not int or raw["version"] not in (1, _STATE_VERSION):
        raise BindingStateError("binding state version is unsupported")
    if raw["version"] == 1 and set(raw) != version_one_keys:
        raise BindingStateError("binding state is corrupt")
    if raw["version"] == _STATE_VERSION and set(raw) != version_two_keys:
        raise BindingStateError("binding state is corrupt")
    pending = _decode_pending_code(raw["pending_code"])
    binding = _decode_active_binding(raw["active_binding"])
    redeemed = _decode_redeemed_code(raw["redeemed_code"])
    disabled_routes = _decode_disabled_routes(raw["disabled_routes"])
    audit = _decode_audit_records(raw["audit"])
    direct_runtime_enabled = raw.get("direct_runtime_enabled", True)
    if not isinstance(direct_runtime_enabled, bool):
        raise BindingStateError("binding state is corrupt")
    if not direct_runtime_enabled and binding is None:
        raise BindingStateError("binding state is corrupt")
    _validate_state_relationships(pending, binding, redeemed, disabled_routes)
    return _State(
        pending_code=pending,
        active_binding=binding,
        redeemed_code=redeemed,
        disabled_routes=disabled_routes,
        direct_runtime_enabled=direct_runtime_enabled,
        audit=audit,
    )


def _decode_pending_code(raw: Any) -> PendingBindingCode | None:
    if raw is None:
        return None
    if not isinstance(raw, dict) or set(raw) != {
        "thread_id",
        "digest",
        "issued_at",
        "expires_at",
    }:
        raise BindingStateError("binding state is corrupt")
    digest = raw["digest"]
    if not isinstance(digest, str) or len(digest) != hashlib.sha256().digest_size * 2:
        raise BindingStateError("binding state is corrupt")
    try:
        bytes.fromhex(digest)
    except ValueError as exc:
        raise BindingStateError("binding state is corrupt") from exc
    pending = PendingBindingCode(
        thread_id=_validated_thread_id(raw["thread_id"]),
        digest=digest,
        issued_at=_parse_time(raw["issued_at"]),
        expires_at=_parse_time(raw["expires_at"]),
    )
    if pending.expires_at != pending.issued_at + _CODE_LIFETIME:
        raise BindingStateError("binding state is corrupt")
    return pending


def _decode_redeemed_code(raw: Any) -> _RedeemedBindingCode | None:
    if raw is None:
        return None
    if not isinstance(raw, dict) or set(raw) != {
        "thread_id",
        "digest",
        "issued_at",
        "expires_at",
        "redeemed_at",
    }:
        raise BindingStateError("binding state is corrupt")
    digest = raw["digest"]
    if not isinstance(digest, str) or len(digest) != hashlib.sha256().digest_size * 2:
        raise BindingStateError("binding state is corrupt")
    try:
        bytes.fromhex(digest)
    except ValueError as exc:
        raise BindingStateError("binding state is corrupt") from exc
    redeemed = _RedeemedBindingCode(
        thread_id=_validated_thread_id(raw["thread_id"]),
        digest=digest,
        issued_at=_parse_time(raw["issued_at"]),
        expires_at=_parse_time(raw["expires_at"]),
        redeemed_at=_parse_time(raw["redeemed_at"]),
    )
    if (
        redeemed.expires_at != redeemed.issued_at + _CODE_LIFETIME
        or not redeemed.issued_at <= redeemed.redeemed_at < redeemed.expires_at
    ):
        raise BindingStateError("binding state is corrupt")
    return redeemed


def _decode_active_binding(raw: Any) -> InterfaceBinding | None:
    if raw is None:
        return None
    if not isinstance(raw, dict) or set(raw) != {
        "thread_id",
        "destination",
        "bound_at",
    }:
        raise BindingStateError("binding state is corrupt")
    return InterfaceBinding(
        thread_id=_validated_thread_id(raw["thread_id"]),
        destination=_decode_destination(raw["destination"]),
        bound_at=_parse_time(raw["bound_at"]),
    )


def _decode_disabled_routes(raw: Any) -> tuple[DisabledLegacyRoute, ...]:
    if not isinstance(raw, list):
        raise BindingStateError("binding state is corrupt")
    return tuple(_decode_disabled_route(item) for item in raw)


def _decode_audit_records(raw: Any) -> tuple[_AuditRecord, ...]:
    if not isinstance(raw, list) or len(raw) > _AUDIT_LIMIT:
        raise BindingStateError("binding state is corrupt")
    return tuple(_decode_audit(item) for item in raw)


def _validate_state_relationships(
    pending: PendingBindingCode | None,
    binding: InterfaceBinding | None,
    redeemed: _RedeemedBindingCode | None,
    disabled_routes: tuple[DisabledLegacyRoute, ...],
) -> None:
    if pending is not None and (binding is not None or redeemed is not None):
        raise BindingStateError("binding state is corrupt")
    if (binding is None) != (redeemed is None):
        raise BindingStateError("binding state is corrupt")
    if (
        binding is not None
        and redeemed is not None
        and (
            binding.thread_id != redeemed.thread_id
            or binding.bound_at != redeemed.redeemed_at
        )
    ):
        raise BindingStateError("binding state is corrupt")
    route_keys = [_route_key(route) for route in disabled_routes]
    if len(route_keys) != len(set(route_keys)):
        raise BindingStateError("binding state is corrupt")


def _decode_disabled_route(raw: Any) -> DisabledLegacyRoute:
    if not isinstance(raw, dict) or set(raw) != {
        "user_id",
        "chat_id",
        "topic_id",
        "window_id",
        "reason",
        "disabled_at",
    }:
        raise BindingStateError("binding state is corrupt")
    user_id = raw["user_id"]
    chat_id = raw["chat_id"]
    topic_id = raw["topic_id"]
    window_id = raw["window_id"]
    reason = raw["reason"]
    if (
        isinstance(user_id, bool)
        or not isinstance(user_id, int)
        or user_id <= 0
        or isinstance(chat_id, bool)
        or (chat_id is not None and not isinstance(chat_id, int))
        or chat_id == 0
        or isinstance(topic_id, bool)
        or not isinstance(topic_id, int)
        or topic_id <= 0
        or not isinstance(window_id, str)
        or not window_id
        or not isinstance(reason, str)
        or not reason
    ):
        raise BindingStateError("binding state is corrupt")
    return DisabledLegacyRoute(
        user_id=user_id,
        chat_id=cast(int | None, chat_id),
        topic_id=topic_id,
        window_id=window_id,
        reason=_validated_reason(reason),
        disabled_at=_parse_time(raw["disabled_at"]),
    )


def _decode_audit(raw: Any) -> _AuditRecord:
    if not isinstance(raw, dict) or set(raw) != {"event", "at"}:
        raise BindingStateError("binding state is corrupt")
    event = raw["event"]
    if event not in {
        "code_issued",
        "code_redeemed",
        "legacy_routes_disabled",
        "direct_runtime_disabled",
    }:
        raise BindingStateError("binding state is corrupt")
    return _AuditRecord(
        event=cast(
            Literal[
                "code_issued",
                "code_redeemed",
                "legacy_routes_disabled",
                "direct_runtime_disabled",
            ],
            event,
        ),
        at=_parse_time(raw["at"]),
    )


def is_binding_code_attempt(value: object) -> bool:
    """Recognize the exact URL-safe shape emitted for a 32-byte binding code."""
    return (
        isinstance(value, str)
        and len(value) == _BINDING_CODE_LENGTH
        and set(value) <= _BINDING_CODE_CHARACTERS
    )


__all__ = [
    "BindingCandidate",
    "BindingConflict",
    "BindingRejected",
    "BindingStateError",
    "BindingStore",
    "DisabledLegacyRoute",
    "InterfaceBinding",
    "InterfaceDestination",
    "PendingBindingCode",
    "is_binding_code_attempt",
]
