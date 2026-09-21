from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from telegram.ext import ApplicationHandlerStop

from ccgram.handlers.interface_bridge import (
    BindingCommandMessage,
    BindingRefusal,
    InterfaceBindingHandler,
    interface_bridge_text_handler,
)
from ccgram.interface_bridge.binding import BindingStore
from ccgram.interface_bridge.command import issue_binding_code
from ccgram.interface_bridge.ingress import (
    IngressLedger,
    InterfaceIngress,
    ObservedThreadStatus,
)
from ccgram.interface_bridge.ledger import BridgeLedger
from ccgram.interface_bridge.projector import (
    DurableProjection,
    SecretScanner,
    VisibleItemProjector,
)
from ccgram.interface_bridge.protocol import ThreadId, ThreadStatus
from ccgram.interface_bridge.runtime import BindingConfirmation, InterfaceBridgeRuntime
from ccgram.interface_bridge.service import BridgeHandleResult
from ccgram.thread_router import ThreadRouter


THREAD_ID = ThreadId("12345678-1234-4abc-8def-1234567890ab")
NOW = datetime(2026, 9, 21, 1, 0, tzinfo=UTC)


class NoopClient:
    async def start_turn(self, thread_id, text, client_id):
        raise AssertionError("no ingress expected")

    async def steer_turn(self, thread_id, turn_id, text, client_id):
        raise AssertionError("no ingress expected")


async def test_ptb_adapter_consumes_only_recognized_direct_topic() -> None:
    service = MagicMock()
    service.handle_text = AsyncMock(return_value=BridgeHandleResult(consumed=True))
    message = MagicMock()
    message.text = "hello"
    message.message_thread_id = 303
    message.message_id = 11
    message.forward_origin = None
    message.direct_messages_topic.topic_id = 303
    message.direct_messages_topic.user = MagicMock(full_name="Interface")
    user = MagicMock(id=101, full_name="Operator", is_bot=False)
    chat = MagicMock(id=101, type="private")
    update = MagicMock(
        effective_message=message,
        effective_user=user,
        effective_chat=chat,
        update_id=10,
        message=message,
        edited_message=None,
        channel_post=None,
    )
    with (
        patch(
            "ccgram.interface_bridge.service.get_interface_bridge",
            return_value=service,
        ),
        patch(
            "ccgram.handlers.messaging_pipeline.message_sender.safe_reply",
            new_callable=AsyncMock,
        ),
        pytest.raises(ApplicationHandlerStop),
    ):
        await interface_bridge_text_handler(update, MagicMock())

    candidate = service.handle_text.await_args.args[0]
    assert (candidate.sender_user_id, candidate.chat_id, candidate.topic_id) == (
        101,
        101,
        303,
    )
    assert (candidate.account_label, candidate.topic_label) == (
        "Operator",
        "Interface",
    )


async def test_ptb_adapter_propagates_nonbinding_private_topic_text() -> None:
    service = MagicMock()
    service.handle_text = AsyncMock(return_value=BridgeHandleResult(consumed=False))
    message = MagicMock()
    message.text = "ordinary legacy text"
    message.message_thread_id = 303
    message.message_id = 11
    message.forward_origin = None
    message.direct_messages_topic.topic_id = 303
    message.direct_messages_topic.user = MagicMock(full_name="Legacy topic")
    user = MagicMock(id=101, full_name="Operator", is_bot=False)
    chat = MagicMock(id=101, type="private")
    update = MagicMock(
        effective_message=message,
        effective_user=user,
        effective_chat=chat,
        update_id=10,
        message=message,
        edited_message=None,
        channel_post=None,
    )
    with (
        patch(
            "ccgram.interface_bridge.service.get_interface_bridge",
            return_value=service,
        ),
        patch(
            "ccgram.handlers.messaging_pipeline.message_sender.safe_reply",
            new_callable=AsyncMock,
        ) as reply,
    ):
        await interface_bridge_text_handler(update, MagicMock())

    service.handle_text.assert_awaited_once()
    reply.assert_not_awaited()

def make_handler(tmp_path):
    store = BindingStore.create(tmp_path / "binding.json", key=b"b" * 32)
    router = ThreadRouter(
        schedule_save=lambda: None,
        has_window_state=lambda _window_id: False,
    )
    router.bind_thread(101, 303, "@3")
    ingress = InterfaceIngress(
        binding=store,
        ledger=IngressLedger.create(tmp_path / "ingress.json", key=b"i" * 32),
        client=NoopClient(),
        hmac_key=b"a" * 32,
    )
    projection = DurableProjection(
        VisibleItemProjector(
            binding_store=store,
            scanner=SecretScanner(key=b"s" * 32),
            hash_key=b"p" * 32,
        ),
        BridgeLedger.create(tmp_path / "delivery.json", key=b"d" * 32),
    )
    runtime = InterfaceBridgeRuntime(
        expected_thread_id=THREAD_ID,
        binding=store,
        router=router,
        ingress=ingress,
        projection=projection,
        active_producers=lambda: (),
        confirmation_key=b"c" * 32,
        retired_window_id="@3",
    )
    return InterfaceBindingHandler(runtime, admin_user_ids=frozenset({101})), store


def message(code: str) -> BindingCommandMessage:
    return BindingCommandMessage(
        code=code,
        sender_user_id=101,
        chat_id=101,
        topic_id=303,
        chat_type="private",
        account_label="Operator Account",
        topic_label="Interface Control",
        is_text=True,
        is_new_message=True,
    )


@pytest.mark.parametrize(
    "change",
    [
        {"sender_user_id": 202, "chat_id": 202},
        {"chat_type": "supergroup"},
        {"is_text": False},
        {"is_new_message": False},
        {"is_edited": True},
        {"is_forwarded": True},
        {"is_bot": True},
        {"is_channel_post": True},
        {"account_label": ""},
        {"topic_label": ""},
    ],
)
def test_wrong_admin_origin_type_or_metadata_refuses_without_consuming_code(
    change, tmp_path
) -> None:
    handler, store = make_handler(tmp_path)
    code = store.issue_code(THREAD_ID, now=NOW)

    result = handler.handle(
        replace(message(code), **change),
        ObservedThreadStatus(THREAD_ID, ThreadStatus("idle")),
        now=NOW,
    )

    assert isinstance(result, BindingRefusal)
    assert store.active_binding() is None
    confirmation = handler.handle(
        message(code),
        ObservedThreadStatus(THREAD_ID, ThreadStatus("idle")),
        now=NOW,
    )
    assert isinstance(confirmation, BindingConfirmation)


def test_expired_and_replayed_codes_refuse(tmp_path) -> None:
    handler, store = make_handler(tmp_path)
    code = store.issue_code(THREAD_ID, now=NOW)

    expired = handler.handle(
        message(code),
        ObservedThreadStatus(THREAD_ID, ThreadStatus("idle")),
        now=NOW + timedelta(minutes=10),
    )
    assert isinstance(expired, BindingRefusal)
    assert store.active_binding() is None

    fresh = store.issue_code(THREAD_ID, now=NOW + timedelta(minutes=11))
    confirmed = handler.handle(
        message(fresh),
        ObservedThreadStatus(THREAD_ID, ThreadStatus("idle")),
        now=NOW + timedelta(minutes=12),
    )
    replay = handler.handle(
        message(fresh),
        ObservedThreadStatus(THREAD_ID, ThreadStatus("idle")),
        now=NOW + timedelta(minutes=13),
    )
    assert isinstance(confirmed, BindingConfirmation)
    assert isinstance(replay, BindingRefusal)
    assert "Operator Account" in confirmed.summary
    assert "Interface Control" in confirmed.summary
    assert "101" not in confirmed.summary


def test_local_operator_code_is_redeemed_by_admin_private_topic(tmp_path) -> None:
    handler, store = make_handler(tmp_path)
    key_file = tmp_path / "binding.key"
    thread_file = tmp_path / "thread.id"
    key_file.write_text((b"b" * 32).hex())
    thread_file.write_text(str(THREAD_ID))
    key_file.chmod(0o600)
    thread_file.chmod(0o600)
    code = issue_binding_code(
        binding_state=tmp_path / "binding.json",
        hmac_key_file=key_file,
        thread_id_file=thread_file,
        now=NOW,
    )

    result = handler.handle(
        message(code),
        ObservedThreadStatus(THREAD_ID, ThreadStatus("idle")),
        now=NOW + timedelta(minutes=1),
    )

    assert isinstance(result, BindingConfirmation)
    assert store.active_binding() is not None
