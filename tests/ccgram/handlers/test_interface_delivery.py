import asyncio
from unittest.mock import MagicMock

from ccgram.delivery_contract import DeliveryOutcome, DeliveryReceipt
from ccgram.handlers import interface_delivery
from ccgram.handlers.messaging_pipeline import message_queue
from ccgram.handlers.messaging_pipeline.message_task import ContentTask
from ccgram.interface_bridge.binding import InterfaceDestination
from ccgram.interface_bridge.ledger import BridgeLedger, SourceKey
from ccgram.interface_bridge.projector import DurableProjection, ProjectedItem
from ccgram.interface_bridge.protocol import ItemId, ThreadId, TurnId
from ccgram.telegram_client import FakeTelegramClient


def _item() -> ProjectedItem:
    return ProjectedItem(
        source=SourceKey(
            ThreadId("11111111-1111-4111-8111-111111111111"),
            TurnId("22222222-2222-4222-8222-222222222222"),
            ItemId("33333333-3333-4333-8333-333333333333"),
        ),
        phase="commentary",
        sequence=1,
        content_hash="a" * 64,
        completed_at_ms=1,
        renderer_version=1,
        parts=("one", "two"),
    )


async def test_projection_delivery_keeps_part_receipts_distinct(monkeypatch) -> None:
    projection = MagicMock()
    calls: list[tuple[str, DeliveryReceipt]] = []

    async def enqueue(_client, **kwargs):
        receipt = kwargs["delivery_receipt"]
        calls.append((kwargs["text"], receipt))
        receipt.track()
        receipt.settle(DeliveryOutcome.DELIVERED)

    monkeypatch.setattr(interface_delivery, "enqueue_interface_message", enqueue)
    item = _item()
    await interface_delivery.enqueue_projected_item(
        MagicMock(),
        projection,
        InterfaceDestination(7, 7, 9),
        item,
    )

    projection.mark_queued.assert_called_once_with(item)
    assert [text for text, _receipt in calls] == ["one", "two"]
    assert calls[0][1] is not calls[1][1]
    assert [call.args[1] for call in projection.mark_part_delivered.call_args_list] == [
        0,
        1,
    ]


async def test_direct_queue_target_bypasses_all_window_paths(monkeypatch) -> None:
    queue = asyncio.Queue()
    receipt = DeliveryReceipt()
    monkeypatch.setattr(message_queue, "get_or_create_queue", lambda *_args: queue)
    monkeypatch.setattr(
        message_queue,
        "is_window_live",
        lambda _window: (_ for _ in ()).throw(AssertionError("window liveness used")),
    )

    await message_queue.enqueue_interface_message(
        FakeTelegramClient(),
        user_id=7,
        chat_id=7,
        topic_id=9,
        text="visible",
        delivery_receipt=receipt,
    )

    task = queue.get_nowait()
    assert isinstance(task, ContentTask)
    assert task.target_kind == "interface"
    assert task.window_id == ""
    assert not message_queue._is_stale_task(7, task)
    assert not message_queue._can_merge_tasks(task, task)


async def test_direct_dispatch_uses_exact_destination_without_router(monkeypatch) -> None:
    sent = MagicMock(message_id=42)
    send = MagicMock()

    async def fake_send(*args, **kwargs):
        send(*args, **kwargs)
        return sent

    monkeypatch.setattr(message_queue, "rate_limit_send_message", fake_send)
    monkeypatch.setattr(
        message_queue.thread_router,
        "resolve_chat_id",
        lambda *_args: (_ for _ in ()).throw(AssertionError("router used")),
    )
    task = ContentTask(
        window_id="",
        parts=("visible",),
        target_kind="interface",
        chat_id=7,
        thread_id=9,
    )

    monkeypatch.setattr(
        message_queue,
        "flush_if_active",
        lambda *_args: (_ for _ in ()).throw(AssertionError("tool batch used")),
    )
    result = await message_queue._handle_content_task(
        FakeTelegramClient(), 7, task, asyncio.Queue(), asyncio.Lock()
    )

    assert result.outcome is DeliveryOutcome.DELIVERED
    assert send.call_args.args[1:3] == (7, "visible")
    assert send.call_args.kwargs == {"message_thread_id": 9}


async def test_queue_delivery_does_not_claim_consumption(tmp_path, monkeypatch) -> None:
    await message_queue.shutdown_workers()
    ledger = BridgeLedger.create(tmp_path / "projection.json", key=b"d" * 32)
    item = _item()
    ledger.accept(
        item.source,
        keyed_hash=item.content_hash,
        phase=item.phase,
        renderer_version=item.renderer_version,
        completed_at_ms=item.completed_at_ms,
        part_count=len(item.parts),
    )
    projection = DurableProjection(MagicMock(), ledger)

    async def fake_send(*_args, **_kwargs):
        return MagicMock(message_id=42)

    monkeypatch.setattr(message_queue, "rate_limit_send_message", fake_send)
    await interface_delivery.enqueue_projected_item(
        FakeTelegramClient(),
        projection,
        InterfaceDestination(7007, 7007, 7009),
        item,
    )
    queue = message_queue.get_message_queue(7007)
    assert queue is not None
    await asyncio.wait_for(queue.join(), timeout=1)

    [record] = ledger.records()
    assert record.delivery == "delivered"
    assert record.consumption == "unknown"
    ledger.acknowledge_through(record.sequence)
    assert ledger.records()[0].consumption == "acknowledged"
    await message_queue.shutdown_workers()
