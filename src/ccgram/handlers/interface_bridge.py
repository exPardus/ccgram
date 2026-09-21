"""Framework-neutral attended redemption handler for the Interface bridge."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from ..interface_bridge.binding import BindingConflict, BindingRejected
from ..interface_bridge.ingress import ObservedThreadStatus
from ..interface_bridge.runtime import (
    BindingConfirmation,
    ConfirmationMetadata,
    InterfaceBridgeRuntime,
    RuntimeRejected,
)


@dataclass(frozen=True, slots=True)
class BindingCommandMessage:
    code: str
    sender_user_id: int
    chat_id: int
    topic_id: int
    chat_type: str
    account_label: str
    topic_label: str
    is_text: bool
    is_new_message: bool
    is_edited: bool = False
    is_forwarded: bool = False
    is_bot: bool = False
    is_channel_post: bool = False


@dataclass(frozen=True, slots=True)
class BindingRefusal:
    """Content-free refusal suitable for a generic user-visible response."""

    reason: str = "binding_refused"


class InterfaceBindingHandler:
    """Redeem only an existing administrator's eligible private-topic message."""

    def __init__(
        self, runtime: InterfaceBridgeRuntime, *, admin_user_ids: frozenset[int]
    ) -> None:
        if not isinstance(admin_user_ids, frozenset) or not admin_user_ids:
            raise ValueError("existing administrator allowlist must be nonempty")
        if any(
            isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0
            for user_id in admin_user_ids
        ):
            raise ValueError("existing administrator allowlist is invalid")
        self._runtime = runtime
        self._admin_user_ids = admin_user_ids

    def handle(
        self,
        message: BindingCommandMessage,
        observed: ObservedThreadStatus,
        *,
        now: datetime,
    ) -> BindingConfirmation | BindingRefusal:
        if not isinstance(message, BindingCommandMessage):
            return BindingRefusal()
        if message.sender_user_id not in self._admin_user_ids:
            return BindingRefusal("not_authorized")
        if not isinstance(message.code, str) or not message.code:
            return BindingRefusal()
        try:
            candidate = self._runtime.binding_candidate(
                sender_user_id=message.sender_user_id,
                chat_id=message.chat_id,
                topic_id=message.topic_id,
                admin_user_ids=self._admin_user_ids,
                chat_type=message.chat_type,
                is_text=message.is_text,
                is_new_message=message.is_new_message,
                is_edited=message.is_edited,
                is_forwarded=message.is_forwarded,
                is_bot=message.is_bot,
                is_channel_post=message.is_channel_post,
            )
            return self._runtime.redeem_binding(
                message.code,
                candidate,
                ConfirmationMetadata(message.account_label, message.topic_label),
                observed,
                now=now,
            )
        except (
            BindingConflict,
            BindingRejected,
            RuntimeRejected,
            TypeError,
            ValueError,
        ):
            return BindingRefusal()
