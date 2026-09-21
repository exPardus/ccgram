from __future__ import annotations

from datetime import UTC, datetime

import pytest

from ccgram.interface_bridge.binding import BindingConflict, BindingStore
from ccgram.interface_bridge.ingress import (
    IngressAccepted,
    IngressCandidate,
    IngressLedger,
    InterfaceIngress,
    ObservedThreadStatus,
)
from ccgram.interface_bridge.ledger import BridgeLedger
from ccgram.interface_bridge.projector import (
    DurableProjection,
    ProjectedItem,
    ProjectionDrop,
    SecretScanner,
    VisibleItemProjector,
)
from ccgram.interface_bridge.protocol import (
    AgentMessageItem,
    ItemCompleted,
    ItemId,
    ThreadId,
    ThreadStatus,
    TurnId,
)
from ccgram.interface_bridge.runtime import (
    ConfirmationMetadata,
    InterfaceBridgeRuntime,
    RuntimeRejected,
)
from ccgram.thread_router import ThreadRouter


THREAD_ID = ThreadId("12345678-1234-4abc-8def-1234567890ab")
TURN_ID = TurnId("22345678-1234-4abc-8def-1234567890ab")
NOW = datetime(2026, 9, 21, 1, 0, tzinfo=UTC)


class FakeClient:
    def __init__(self) -> None:
        self.calls = []

    async def start_turn(self, thread_id, text, client_id):
        self.calls.append(("start", thread_id, text, client_id))
        return {"turn": {"id": TURN_ID, "items": [], "status": "inProgress"}}

    async def steer_turn(self, thread_id, turn_id, text, client_id):
        self.calls.append(("steer", thread_id, turn_id, text, client_id))
        return {"turnId": turn_id}


def make_runtime(tmp_path, *, producers=()):
    binding = BindingStore.create(tmp_path / "binding.json", key=b"b" * 32)
    router = ThreadRouter(
        schedule_save=lambda: None,
        has_window_state=lambda _window_id: False,
    )
    router.bind_thread(101, 303, "@3")
    client = FakeClient()
    ingress = InterfaceIngress(
        binding=binding,
        ledger=IngressLedger.create(tmp_path / "ingress.json", key=b"i" * 32),
        client=client,
        hmac_key=b"a" * 32,
    )
    projector = DurableProjection(
        VisibleItemProjector(
            binding_store=binding,
            scanner=SecretScanner(key=b"s" * 32),
            hash_key=b"p" * 32,
        ),
        BridgeLedger.create(tmp_path / "delivery.json", key=b"d" * 32),
    )
    runtime = InterfaceBridgeRuntime(
        expected_thread_id=THREAD_ID,
        binding=binding,
        router=router,
        ingress=ingress,
        projection=projector,
        active_producers=lambda: producers,
        confirmation_key=b"c" * 32,
        retired_window_id="@3",
    )
    return runtime, binding, router, client


def test_cutover_requires_exact_idle_pending_thread(tmp_path) -> None:
    runtime, binding, _router, _client = make_runtime(tmp_path)
    code = binding.issue_code(THREAD_ID, now=NOW)
    candidate = runtime.binding_candidate(
        sender_user_id=101,
        chat_id=101,
        topic_id=303,
        admin_user_ids=frozenset({101}),
    )

    with pytest.raises(RuntimeRejected, match="idle"):
        runtime.redeem_binding(
            code,
            candidate,
            ConfirmationMetadata("Operator", "Interface"),
            ObservedThreadStatus(THREAD_ID, ThreadStatus("active"), TURN_ID),
            now=NOW,
        )
    assert binding.active_binding() is None

    confirmation = runtime.redeem_binding(
        code,
        candidate,
        ConfirmationMetadata("Operator", "Interface"),
        ObservedThreadStatus(THREAD_ID, ThreadStatus("idle")),
        now=NOW,
    )
    assert confirmation.account_label == "Operator"
    assert confirmation.topic_label == "Interface"
    assert len(confirmation.destination_fingerprint) == 12
    assert "101" not in confirmation.summary


async def test_bound_runtime_ingress_and_visible_egress_use_exact_thread(
    tmp_path,
) -> None:
    runtime, binding, router, client = make_runtime(tmp_path)
    code = binding.issue_code(THREAD_ID, now=NOW)
    candidate = runtime.binding_candidate(
        sender_user_id=101,
        chat_id=101,
        topic_id=303,
        admin_user_ids=frozenset({101}),
    )
    runtime.redeem_binding(
        code,
        candidate,
        ConfirmationMetadata("Operator", "Interface"),
        ObservedThreadStatus(THREAD_ID, ThreadStatus("idle")),
        now=NOW,
    )

    accepted = await runtime.accept_ingress(
        IngressCandidate(
            sender_user_id=101,
            chat_id=101,
            topic_id=303,
            update_id=10,
            message_id=11,
            text="hello",
            allowlisted_user_ids=frozenset({101}),
            chat_type="private",
            is_text=True,
            is_new_message=True,
        )
    )
    assert isinstance(accepted, IngressAccepted)
    submitted = await runtime.submit_ingress(
        accepted.key, ObservedThreadStatus(THREAD_ID, ThreadStatus("idle"))
    )
    assert submitted.state == "submitted"
    assert [call[0] for call in client.calls] == ["start"]

    hidden = ItemCompleted(
        THREAD_ID,
        TURN_ID,
        AgentMessageItem(ItemId("hidden"), "hidden", None),
        1,
    )
    visible = ItemCompleted(
        THREAD_ID,
        TURN_ID,
        AgentMessageItem(ItemId("visible"), "done", "final_answer"),
        2,
    )
    assert runtime.project(hidden) is ProjectionDrop
    projected = runtime.project(visible)
    assert isinstance(projected, ProjectedItem)
    assert projected.parts == ("Interface · final · #1\n\ndone",)
    assert router.get_window_for_chat_thread(101, 303) is None


def test_idle_rollback_quiesces_direct_runtime_and_restores_route_overlay(
    tmp_path,
) -> None:
    runtime, binding, router, _client = make_runtime(tmp_path)
    code = binding.issue_code(THREAD_ID, now=NOW)
    runtime.redeem_binding(
        code,
        runtime.binding_candidate(
            sender_user_id=101,
            chat_id=101,
            topic_id=303,
            admin_user_ids=frozenset({101}),
        ),
        ConfirmationMetadata("Operator", "Interface"),
        ObservedThreadStatus(THREAD_ID, ThreadStatus("idle")),
        now=NOW,
    )
    assert router.get_window_for_chat_thread(101, 303) is None

    runtime.rollback_to_retired_route(
        ObservedThreadStatus(THREAD_ID, ThreadStatus("idle"))
    )

    assert router.get_window_for_chat_thread(101, 303) == "@3"
    assert not binding.legacy_route_is_disabled(101, 303, None, "@3")
    assert not binding.direct_runtime_enabled()
    restored = BindingStore(tmp_path / "binding.json", hmac_key=b"b" * 32)
    restored.install_route_predicate(router)
    assert router.get_window_for_chat_thread(101, 303) == "@3"
    with pytest.raises(RuntimeRejected, match="quiesced"):
        runtime.project(object())
    assert binding.active_binding() is not None


def test_second_producer_refuses_without_consuming_binding_code(tmp_path) -> None:
    runtime, binding, _router, _client = make_runtime(
        tmp_path, producers=("unexpected-writer",)
    )
    code = binding.issue_code(THREAD_ID, now=NOW)

    with pytest.raises(BindingConflict, match="producer"):
        runtime.redeem_binding(
            code,
            runtime.binding_candidate(
                sender_user_id=101,
                chat_id=101,
                topic_id=303,
                admin_user_ids=frozenset({101}),
            ),
            ConfirmationMetadata("Operator", "Interface"),
            ObservedThreadStatus(THREAD_ID, ThreadStatus("idle")),
            now=NOW,
        )
    assert binding.active_binding() is None
