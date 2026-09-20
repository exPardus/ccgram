"""Offline topology proof for the source-only Codex Interface bridge."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from ccgram.interface_bridge.binding import (
    BindingCandidate,
    BindingConflict,
    BindingStore,
    InterfaceDestination,
)
from ccgram.interface_bridge.ingress import (
    IngressAccepted,
    IngressCandidate,
    IngressDrop,
    IngressLedger,
    InterfaceIngress,
    ObservedThreadStatus,
)
from ccgram.interface_bridge.ledger import BridgeLedger
from ccgram.interface_bridge.projector import (
    DurableProjection,
    ProjectionDrop,
    ProjectedItem,
    SecretScanner,
    VisibleItemProjector,
)
from ccgram.interface_bridge.protocol import (
    AgentMessageItem,
    ExcludedThreadItem,
    ItemCompleted,
    ItemId,
    ItemStarted,
    ThreadId,
    ThreadStatus,
    TurnId,
    UserMessageItem,
)
from ccgram.thread_router import ThreadRouter


pytestmark = pytest.mark.integration

THREAD_ID = ThreadId("11111111-1111-4111-8111-111111111111")
OTHER_THREAD_ID = ThreadId("99999999-9999-4999-8999-999999999999")
ACTIVE_TURN_ID = TurnId("22222222-2222-4222-8222-222222222222")
STARTED_TURN_ID = TurnId("33333333-3333-4333-8333-333333333333")
COMMENTARY_ID = ItemId("44444444-4444-4444-8444-444444444444")
FINAL_ID = ItemId("55555555-5555-4555-8555-555555555555")
DESTINATION = InterfaceDestination(user_id=7001, chat_id=7001, topic_id=7011)
USER_TEXT = "offline authenticated scratch input"


class OfflineFakeProvider:
    """No subprocess, socket, network, Telegram API, or provider credentials."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    async def start_turn(self, thread_id: str, text: str, client_id: str):
        self.calls.append(("turn/start", thread_id, text, client_id))
        return {"turn": {"id": STARTED_TURN_ID, "items": [], "status": "inProgress"}}

    async def steer_turn(self, thread_id: str, turn_id: str, text: str, client_id: str):
        self.calls.append(("turn/steer", thread_id, turn_id, text, client_id))
        return {"turnId": turn_id}


def _router_with_retired_route() -> ThreadRouter:
    router = ThreadRouter(
        schedule_save=lambda: None,
        has_window_state=lambda _window_id: False,
    )
    router.bind_thread(DESTINATION.user_id, DESTINATION.topic_id, "@3")
    return router


def _bind(scratch_root) -> tuple[BindingStore, ThreadRouter]:
    binding = BindingStore.create(scratch_root / "binding.json", key=b"b" * 32)
    router = _router_with_retired_route()
    issued = datetime(2026, 9, 21, 0, 0, tzinfo=UTC)
    code = binding.issue_code(THREAD_ID, now=issued)
    binding.redeem_code(
        code,
        BindingCandidate(
            destination=DESTINATION,
            sender_user_id=DESTINATION.user_id,
            allowlisted_user_ids=frozenset({DESTINATION.user_id}),
            chat_type="private",
            is_text=True,
            is_new_message=True,
        ),
        router=router,
        source_window_id="@3",
        reason="offline_scratch",
        producers=(),
        now=datetime(2026, 9, 21, 0, 1, tzinfo=UTC),
    )
    return binding, router


def _projector(binding: BindingStore, ledger: BridgeLedger) -> DurableProjection:
    return DurableProjection(
        VisibleItemProjector(
            binding_store=binding,
            scanner=SecretScanner(key=b"s" * 32),
            hash_key=b"p" * 32,
        ),
        ledger,
    )


def _candidate() -> IngressCandidate:
    return IngressCandidate(
        sender_user_id=DESTINATION.user_id,
        chat_id=DESTINATION.chat_id,
        topic_id=DESTINATION.topic_id,
        update_id=8001,
        message_id=8002,
        text=USER_TEXT,
        allowlisted_user_ids=frozenset({DESTINATION.user_id}),
        chat_type="private",
        is_text=True,
        is_new_message=True,
    )


def _completed(item, *, thread_id=THREAD_ID, turn_id=ACTIVE_TURN_ID, at=10):
    return ItemCompleted(thread_id, turn_id, item, at)


def _assert_nonvisible_items_drop(
    projection: DurableProjection, turn_id: TurnId
) -> None:
    hidden_items = (
        ItemStarted(
            THREAD_ID,
            turn_id,
            AgentMessageItem(
                ItemId("77777777-7777-4777-8777-777777777777"),
                "partial hidden text",
                "commentary",
            ),
            19,
        ),
        _completed(
            UserMessageItem(
                id=ItemId("88888888-8888-4888-8888-888888888888"),
                client_id="desktop-origin",
                content=({"type": "text", "text": "desktop hidden"},),
            ),
            turn_id=turn_id,
        ),
        _completed(
            ExcludedThreadItem(
                type="commandExecution",
                id=ItemId("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"),
            ),
            turn_id=turn_id,
        ),
        _completed(
            AgentMessageItem(
                ItemId("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"),
                "retired writer output",
                "commentary",
            ),
            thread_id=OTHER_THREAD_ID,
            turn_id=turn_id,
        ),
    )
    assert all(projection.project(item) is ProjectionDrop for item in hidden_items)


def _deliver_and_acknowledge(
    projection: DurableProjection, ledger: BridgeLedger, commentary, final
) -> None:
    for item, receipt in ((commentary, "fake-1"), (final, "fake-2")):
        projection.mark_queued(item)
        projection.mark_part_delivered(item, 0, delivery_id=receipt)
    ledger.acknowledge_through(2)


@pytest.mark.parametrize("dispatch_mode", ["start", "steer"])
async def test_offline_single_thread_topology_survives_restart(
    tmp_path, dispatch_mode
) -> None:
    scratch_root = tmp_path / dispatch_mode
    scratch_root.mkdir()
    binding, router = _bind(scratch_root)

    assert (
        binding.assert_single_producer(DESTINATION, producers=(THREAD_ID,)) == THREAD_ID
    )
    with pytest.raises(BindingConflict):
        binding.assert_single_producer(DESTINATION, producers=(THREAD_ID, "retired:@3"))
    assert (
        router.get_window_for_chat_thread(DESTINATION.user_id, DESTINATION.topic_id)
        is None
    )

    ingress_path = scratch_root / "ingress.json"
    ingress_ledger = IngressLedger.create(ingress_path, key=b"i" * 32)
    provider = OfflineFakeProvider()
    ingress = InterfaceIngress(
        binding=binding,
        ledger=ingress_ledger,
        client=provider,
        hmac_key=b"a" * 32,
    )
    accepted = await ingress.accept(_candidate())
    assert isinstance(accepted, IngressAccepted)
    if dispatch_mode == "start":
        observed = ObservedThreadStatus(THREAD_ID, ThreadStatus("idle"))
        acknowledged_turn = STARTED_TURN_ID
    else:
        observed = ObservedThreadStatus(
            THREAD_ID, ThreadStatus("active"), ACTIVE_TURN_ID
        )
        acknowledged_turn = ACTIVE_TURN_ID
    submitted = await ingress.submit(accepted.key, observed)
    assert submitted.state == "submitted"
    assert [call[0] for call in provider.calls] == [f"turn/{dispatch_mode}"]

    observed_ingress = ingress.observe(
        _completed(
            UserMessageItem(
                id=ItemId("66666666-6666-4666-8666-666666666666"),
                client_id=accepted.client_id,
                content=({"type": "text", "text": "provider echo"},),
            ),
            turn_id=acknowledged_turn,
        )
    )
    assert observed_ingress is not IngressDrop
    assert ingress_ledger.record(accepted.key).state == "observed"

    delivery_path = scratch_root / "delivery.json"
    delivery_ledger = BridgeLedger.create(delivery_path, key=b"d" * 32)
    projection = _projector(binding, delivery_ledger)
    commentary_event = _completed(
        AgentMessageItem(COMMENTARY_ID, "visible commentary", "commentary"),
        turn_id=acknowledged_turn,
        at=20,
    )
    final_event = _completed(
        AgentMessageItem(FINAL_ID, "visible final", "final_answer"),
        turn_id=acknowledged_turn,
        at=21,
    )

    _assert_nonvisible_items_drop(projection, acknowledged_turn)

    commentary = projection.project(commentary_event)
    final = projection.project(final_event)
    assert isinstance(commentary, ProjectedItem)
    assert isinstance(final, ProjectedItem)
    assert [commentary.sequence, final.sequence] == [1, 2]
    assert commentary.parts == ("Interface · commentary · #1\n\nvisible commentary",)
    assert final.parts == ("Interface · final · #2\n\nvisible final",)
    _deliver_and_acknowledge(projection, delivery_ledger, commentary, final)

    restored_binding = BindingStore(scratch_root / "binding.json", hmac_key=b"b" * 32)
    restored_router = _router_with_retired_route()
    restored_binding.install_route_predicate(restored_router)
    assert (
        restored_router.get_window_for_chat_thread(
            DESTINATION.user_id, DESTINATION.topic_id
        )
        is None
    )

    restored_ingress_ledger = IngressLedger(ingress_path, hmac_key=b"i" * 32)
    restarted_provider = OfflineFakeProvider()
    restarted_ingress = InterfaceIngress(
        binding=restored_binding,
        ledger=restored_ingress_ledger,
        client=restarted_provider,
        hmac_key=b"a" * 32,
    )
    duplicate = await restarted_ingress.accept(_candidate())
    assert isinstance(duplicate, IngressAccepted) and duplicate == accepted
    assert (await restarted_ingress.submit(duplicate.key, observed)).state == "observed"
    assert restarted_provider.calls == []

    restored_delivery = BridgeLedger(delivery_path, hmac_key=b"d" * 32)
    restored_projection = _projector(restored_binding, restored_delivery)
    assert restored_projection.project(commentary_event) is ProjectionDrop
    assert restored_projection.project(final_event) is ProjectionDrop
    records = restored_delivery.records()
    assert [record.sequence for record in records] == [1, 2]
    assert [record.delivery for record in records] == ["delivered", "delivered"]
    assert [record.consumption for record in records] == [
        "acknowledged",
        "acknowledged",
    ]
    assert USER_TEXT not in ingress_path.read_text()
    assert str(THREAD_ID) not in ingress_path.read_text()
