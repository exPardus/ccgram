"""Source-only runtime composition for one direct Codex Interface binding."""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime

from ..thread_router import ThreadRouter
from .binding import (
    BindingCandidate,
    BindingStore,
    InterfaceBinding,
    InterfaceDestination,
)
from .ingress import (
    IngressAccepted,
    IngressCandidate,
    IngressKey,
    IngressRecord,
    InterfaceIngress,
    ObservedThreadStatus,
)
from .projector import DurableProjection, ProjectedItem
from .protocol import ThreadId, ThreadStatus


_MIN_KEY_BYTES = 32
_MAX_ACCOUNT_LABEL = 80
_MAX_TOPIC_LABEL = 120
_CONTROL_LIMIT = 0x20
_SURROGATE_MIN = 0xD800
_SURROGATE_MAX = 0xDFFF


class RuntimeRejected(RuntimeError):  # noqa: N818 - public contract name
    """A runtime action failed a binding or lifecycle precondition."""


@dataclass(frozen=True, slots=True)
class ConfirmationMetadata:
    account_label: str
    topic_label: str


@dataclass(frozen=True, slots=True)
class BindingConfirmation:
    account_label: str
    topic_label: str
    destination_fingerprint: str
    bound_at: datetime

    @property
    def summary(self) -> str:
        return (
            f"Private account {self.account_label} · topic {self.topic_label} · "
            f"destination {self.destination_fingerprint}"
        )


class InterfaceBridgeRuntime:
    """Compose reviewed binding, ingress, and projection components."""

    def __init__(
        self,
        *,
        expected_thread_id: ThreadId,
        binding: BindingStore,
        router: ThreadRouter,
        ingress: InterfaceIngress,
        projection: DurableProjection,
        active_producers: Callable[[], Iterable[str]],
        confirmation_key: bytes,
        retired_window_id: str,
    ) -> None:
        if not isinstance(expected_thread_id, str) or not expected_thread_id:
            raise ValueError("expected Interface thread id is invalid")
        if not callable(active_producers):
            raise TypeError("active producer query must be callable")
        if (
            not isinstance(confirmation_key, bytes)
            or len(confirmation_key) < _MIN_KEY_BYTES
        ):
            raise ValueError("confirmation key must contain at least 32 bytes")
        if not isinstance(retired_window_id, str) or not retired_window_id:
            raise ValueError("retired window id must be nonempty")
        self._expected_thread_id = expected_thread_id
        self._binding = binding
        self._router = router
        self._ingress = ingress
        self._projection = projection
        self._active_producers = active_producers
        self._confirmation_key = confirmation_key
        self._retired_window_id = retired_window_id
        self._quiesced = False
        binding.install_route_predicate(router)

    @staticmethod
    def binding_candidate(
        *,
        sender_user_id: int,
        chat_id: int,
        topic_id: int,
        admin_user_ids: frozenset[int],
        chat_type: str = "private",
        is_text: bool = True,
        is_new_message: bool = True,
        is_edited: bool = False,
        is_forwarded: bool = False,
        is_bot: bool = False,
        is_channel_post: bool = False,
    ) -> BindingCandidate:
        return BindingCandidate(
            destination=InterfaceDestination(sender_user_id, chat_id, topic_id),
            sender_user_id=sender_user_id,
            allowlisted_user_ids=admin_user_ids,
            chat_type=chat_type,
            is_text=is_text,
            is_new_message=is_new_message,
            is_edited=is_edited,
            is_forwarded=is_forwarded,
            is_bot=is_bot,
            is_channel_post=is_channel_post,
        )

    def redeem_binding(
        self,
        code: str,
        candidate: BindingCandidate,
        metadata: ConfirmationMetadata,
        observed: ObservedThreadStatus,
        *,
        now: datetime,
    ) -> BindingConfirmation:
        self._assert_running()
        pending_thread = self._binding.pending_thread_id()
        if pending_thread is None or pending_thread != self._expected_thread_id:
            raise RuntimeRejected("binding code does not target the configured thread")
        self._require_idle(observed, self._expected_thread_id)
        if not isinstance(metadata, ConfirmationMetadata):
            raise RuntimeRejected("binding confirmation metadata is invalid")
        account_label = _validated_label(
            metadata.account_label, "account", _MAX_ACCOUNT_LABEL
        )
        topic_label = _validated_label(metadata.topic_label, "topic", _MAX_TOPIC_LABEL)
        bound = self._binding.redeem_code(
            code,
            candidate,
            router=self._router,
            source_window_id=self._retired_window_id,
            reason="direct_interface_cutover",
            producers=self._active_producers(),
            now=now,
        )
        if bound.thread_id != self._expected_thread_id:
            raise RuntimeRejected("bound thread identity changed")
        return BindingConfirmation(
            account_label=account_label,
            topic_label=topic_label,
            destination_fingerprint=self._destination_fingerprint(bound),
            bound_at=bound.bound_at,
        )

    async def accept_ingress(
        self, candidate: IngressCandidate
    ) -> IngressAccepted | object:
        self._assert_running()
        return await self._ingress.accept(candidate)

    async def submit_ingress(
        self, key: IngressKey, observed: ObservedThreadStatus
    ) -> IngressRecord:
        self._assert_running()
        return await self._ingress.submit(key, observed)

    def observe_ingress(self, event: object) -> IngressRecord | object:
        self._assert_running()
        return self._ingress.observe(event)

    def project(self, event: object) -> ProjectedItem | object:
        self._assert_running()
        return self._projection.project(event)

    def rollback_to_retired_route(self, observed: ObservedThreadStatus) -> None:
        """Quiesce direct I/O, then unmute preserved legacy route history."""
        self._assert_running()
        active = self._binding.active_binding()
        if active is None:
            raise RuntimeRejected("no active Interface binding exists")
        self._require_idle(observed, active.thread_id)
        self._quiesced = True
        self._router.set_disabled_route_predicate(
            lambda _user_id, _chat_id, _topic_id, _window_id: False
        )

    def _destination_fingerprint(self, binding: InterfaceBinding) -> str:
        destination = binding.destination
        payload = (
            f"{destination.user_id}\0{destination.chat_id}\0{destination.topic_id}"
        ).encode()
        return hmac.new(self._confirmation_key, payload, hashlib.sha256).hexdigest()[
            :12
        ]

    def _assert_running(self) -> None:
        if self._quiesced:
            raise RuntimeRejected("direct Interface runtime is quiesced")

    @staticmethod
    def _require_idle(
        observed: ObservedThreadStatus, expected_thread_id: ThreadId
    ) -> None:
        if (
            not isinstance(observed, ObservedThreadStatus)
            or observed.thread_id != expected_thread_id
            or not isinstance(observed.status, ThreadStatus)
            or observed.status.type != "idle"
            or observed.status.active_flags
            or observed.active_turn_id is not None
        ):
            raise RuntimeRejected("exact Interface thread must be idle")


def _validated_label(value: object, name: str, maximum: int) -> str:
    if not isinstance(value, str):
        raise RuntimeRejected(f"{name} confirmation label is invalid")
    label = value.strip()
    if (
        not label
        or len(label) > maximum
        or any(
            ord(character) < _CONTROL_LIMIT
            or _SURROGATE_MIN <= ord(character) <= _SURROGATE_MAX
            for character in label
        )
    ):
        raise RuntimeRejected(f"{name} confirmation label is invalid")
    return label
