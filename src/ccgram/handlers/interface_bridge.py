"""Framework-neutral attended redemption handler for the Interface bridge."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from telegram import Update
from telegram.ext import ApplicationHandlerStop, ContextTypes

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


async def interface_bridge_text_handler(
    update: Update, _context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Intercept only a recognized direct-topic binding or bound destination."""
    from ..interface_bridge.service import BridgeTextMessage, get_interface_bridge
    from .messaging_pipeline.message_sender import safe_reply

    service = get_interface_bridge()
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if (
        service is None
        or message is None
        or user is None
        or chat is None
        or message.text is None
        or message.message_thread_id is None
        or message.direct_messages_topic is None
        or message.direct_messages_topic.user is None
        or message.direct_messages_topic.topic_id != message.message_thread_id
    ):
        return
    topic_user = message.direct_messages_topic.user
    result = await service.handle_text(
        BridgeTextMessage(
            sender_user_id=user.id,
            chat_id=chat.id,
            topic_id=message.message_thread_id,
            update_id=update.update_id,
            message_id=message.message_id,
            text=message.text,
            chat_type=chat.type,
            account_label=user.full_name,
            topic_label=topic_user.full_name,
            is_new_message=update.message is message,
            is_edited=update.edited_message is message,
            is_forwarded=message.forward_origin is not None,
            is_bot=user.is_bot,
            is_channel_post=update.channel_post is message,
        )
    )
    if not result.consumed:
        return
    if result.confirmation is not None:
        await safe_reply(message, result.confirmation.summary)
    elif result.refused:
        await safe_reply(message, "Interface request refused.")
    raise ApplicationHandlerStop
