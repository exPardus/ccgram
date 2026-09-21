from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest

from ccgram.interface_bridge.binding import BindingStore
from ccgram.interface_bridge.ingress import IngressLedger, InterfaceIngress
from ccgram.interface_bridge.ledger import BridgeLedger
from ccgram.interface_bridge.projector import (
    DurableProjection,
    ProjectedItem,
    SecretScanner,
    VisibleItemProjector,
)
from ccgram.interface_bridge.protocol import (
    AgentMessageItem,
    ItemCompleted,
    ItemId,
    ServerNotification,
    ThreadId,
    TurnId,
    UserMessageItem,
)
from ccgram.interface_bridge.runtime import InterfaceBridgeRuntime
from ccgram.interface_bridge.service import (
    BridgeTextMessage,
    InterfaceBridgeService,
    OwnerLease,
    ServiceRejected,
    build_service,
)
from ccgram.telegram_client import FakeTelegramClient
from ccgram.thread_router import ThreadRouter


THREAD_ID = ThreadId("11111111-1111-4111-8111-111111111111")
TURN_ID = TurnId("22222222-2222-4222-8222-222222222222")


def _turn(turn_id: str, status: str = "inProgress") -> dict:
    return {"id": turn_id, "items": [], "status": status}


def _thread(status: str = "idle", *, active_turn: bool = False) -> dict:
    status_value = (
        {"type": "active", "activeFlags": []}
        if status == "active"
        else {"type": status}
    )
    return {
        "id": THREAD_ID,
        "preview": "offline fixture",
        "ephemeral": False,
        "modelProvider": "openai",
        "createdAt": 1,
        "updatedAt": 2,
        "status": status_value,
        "cwd": "/tmp",
        "cliVersion": "0.155.1",
        "source": "appServer",
        "turns": [_turn(TURN_ID)] if active_turn else [],
        "projectId": None,
        "sessionId": "offline",
    }


class FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.current_thread = _thread()
        self.events: asyncio.Queue[ServerNotification | None] = asyncio.Queue()
        self.closed = False

    async def start(self) -> None:
        self.calls.append(("start",))

    async def initialize(self):
        self.calls.append(("initialize",))
        return {}

    async def resume_thread(self, thread_id):
        self.calls.append(("resume", thread_id))
        return {"thread": self.current_thread}

    async def read_thread(self, thread_id):
        self.calls.append(("read", thread_id))
        return {"thread": self.current_thread}

    async def start_turn(self, thread_id, text, client_id):
        self.calls.append(("turn/start", thread_id, text, client_id))
        self.current_thread = _thread("active", active_turn=True)
        return {"turn": _turn(TURN_ID)}

    async def steer_turn(self, thread_id, turn_id, text, client_id):
        self.calls.append(("turn/steer", thread_id, turn_id, text, client_id))
        return {"turnId": turn_id}

    async def notifications(self) -> AsyncIterator[ServerNotification]:
        while True:
            event = await self.events.get()
            if event is None:
                return
            yield event

    async def close(self) -> None:
        self.closed = True


def _message(text: str, *, topic_id: int = 303, message_id: int = 10):
    return BridgeTextMessage(
        sender_user_id=101,
        chat_id=101,
        topic_id=topic_id,
        update_id=message_id,
        message_id=message_id,
        text=text,
        chat_type="private",
        account_label="Operator",
        topic_label="Interface",
    )


def _service(tmp_path):
    binding = BindingStore.create(tmp_path / "binding.json", key=b"b" * 32)
    router = ThreadRouter(
        schedule_save=lambda: None,
        has_window_state=lambda _window_id: False,
    )
    router.bind_thread(101, 303, "@3")
    client = FakeClient()
    ingress_ledger = IngressLedger.create(tmp_path / "ingress.json", key=b"i" * 32)
    projection_ledger = BridgeLedger.create(
        tmp_path / "projection.json", key=b"d" * 32
    )
    ingress = InterfaceIngress(
        binding=binding,
        ledger=ingress_ledger,
        client=client,
        hmac_key=b"a" * 32,
    )
    projection = DurableProjection(
        VisibleItemProjector(
            binding_store=binding,
            scanner=SecretScanner(key=b"s" * 32),
            hash_key=b"p" * 32,
        ),
        projection_ledger,
    )
    runtime = InterfaceBridgeRuntime(
        expected_thread_id=THREAD_ID,
        binding=binding,
        router=router,
        ingress=ingress,
        projection=projection,
        active_producers=lambda: (),
        confirmation_key=b"c" * 32,
        retired_window_id="@3",
    )
    delivered: list[ProjectedItem] = []

    async def deliver(_destination, item):
        delivered.append(item)

    service = InterfaceBridgeService(
        expected_thread_id=THREAD_ID,
        binding=binding,
        ingress_ledger=ingress_ledger,
        projection_ledger=projection_ledger,
        runtime=runtime,
        client=client,
        admin_user_ids=frozenset({101}),
        deliver=deliver,
    )
    return service, binding, router, client, delivered


async def test_service_binds_intercepts_ingress_and_projects_visible_only(tmp_path):
    service, binding, router, client, delivered = _service(tmp_path)
    await service.start()
    assert not (await service.handle_text(_message("ordinary legacy text"))).consumed
    code = binding.issue_code(THREAD_ID, now=datetime.now(UTC))

    assert not (await service.handle_text(_message("still ordinary"))).consumed
    wrong_code = ("A" if code[0] != "A" else "B") + code[1:]
    wrong = await service.handle_text(_message(wrong_code))
    assert wrong.consumed and wrong.refused
    assert binding.active_binding() is None

    confirmed = await service.handle_text(_message(code))
    assert confirmed.consumed and confirmed.confirmation is not None
    assert confirmed.confirmation.account_label == "Operator"
    assert router.get_window_for_chat_thread(101, 303) is None
    assert not (await service.handle_text(_message("other", topic_id=304))).consumed

    submitted = await service.handle_text(_message("hello", message_id=11))
    assert submitted.consumed and not submitted.refused
    assert [call[0] for call in client.calls].count("turn/start") == 1

    await client.events.put(
        ItemCompleted(
            THREAD_ID,
            TURN_ID,
            UserMessageItem(
                ItemId("33333333-3333-4333-8333-333333333333"),
                "desktop-origin",
                ({"type": "text", "text": "hidden"},),
            ),
            3,
        )
    )
    await client.events.put(
        ItemCompleted(
            THREAD_ID,
            TURN_ID,
            AgentMessageItem(
                ItemId("44444444-4444-4444-8444-444444444444"),
                "visible",
                "commentary",
            ),
            4,
        )
    )
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    assert [item.parts for item in delivered] == [
        ("Interface · commentary · #1\n\nvisible",)
    ]
    await service.stop()
    assert client.closed


async def test_active_binding_cold_restart_refuses_without_backfill(tmp_path):
    service, binding, _router, _client, _delivered = _service(tmp_path)
    await service.start()
    code = binding.issue_code(THREAD_ID, now=datetime.now(UTC))
    await service.handle_text(_message(code))
    await service.stop()

    restarted, _binding, _router, restarted_client, _delivered = _service_restart(
        tmp_path
    )
    with pytest.raises(ServiceRejected, match="backfill"):
        await restarted.start()
    assert restarted_client.calls == []


async def test_rollback_persists_disabled_startup_and_restores_legacy(tmp_path):
    service, binding, router, _client, _delivered = _service(tmp_path)
    await service.start()
    code = binding.issue_code(THREAD_ID, now=datetime.now(UTC))
    await service.handle_text(_message(code))

    await service.rollback_to_retired_route()

    assert not binding.direct_runtime_enabled()
    assert router.get_window_for_chat_thread(101, 303) == "@3"
    assert not (await service.handle_text(_message("legacy"))).consumed
    await service.stop()

    key_file = tmp_path / "binding.key"
    thread_file = tmp_path / "thread.id"
    key_file.write_text((b"b" * 32).hex())
    thread_file.write_text(str(THREAD_ID))
    key_file.chmod(0o600)
    thread_file.chmod(0o600)
    tmp_path.chmod(0o700)

    assert (
        build_service(
            state_dir=tmp_path,
            proxy_argv=("never-started",),
            retired_window_id="@3",
            admin_user_ids=frozenset({101}),
            router=router,
            telegram_client=FakeTelegramClient(),
        )
        is None
    )
    assert router.get_window_for_chat_thread(101, 303) == "@3"


def _service_restart(tmp_path):
    binding = BindingStore(tmp_path / "binding.json", hmac_key=b"b" * 32)
    router = ThreadRouter(
        schedule_save=lambda: None,
        has_window_state=lambda _window_id: False,
    )
    router.bind_thread(101, 303, "@3")
    ingress_ledger = IngressLedger(tmp_path / "ingress.json", hmac_key=b"i" * 32)
    projection_ledger = BridgeLedger(
        tmp_path / "projection.json", hmac_key=b"d" * 32
    )
    client = FakeClient()
    ingress = InterfaceIngress(
        binding=binding,
        ledger=ingress_ledger,
        client=client,
        hmac_key=b"a" * 32,
    )
    projection = DurableProjection(
        VisibleItemProjector(
            binding_store=binding,
            scanner=SecretScanner(key=b"s" * 32),
            hash_key=b"p" * 32,
        ),
        projection_ledger,
    )
    runtime = InterfaceBridgeRuntime(
        expected_thread_id=THREAD_ID,
        binding=binding,
        router=router,
        ingress=ingress,
        projection=projection,
        active_producers=lambda: (),
        confirmation_key=b"c" * 32,
        retired_window_id="@3",
    )
    service = InterfaceBridgeService(
        expected_thread_id=THREAD_ID,
        binding=binding,
        ingress_ledger=ingress_ledger,
        projection_ledger=projection_ledger,
        runtime=runtime,
        client=client,
        admin_user_ids=frozenset({101}),
        deliver=lambda _destination, _item: _async_none(),
    )
    return service, binding, router, client, []


async def _async_none() -> None:
    return None


def test_owner_lease_refuses_second_writer(tmp_path) -> None:
    first = OwnerLease(tmp_path / "owner.lock")
    second = OwnerLease(tmp_path / "owner.lock")
    first.acquire()
    try:
        with pytest.raises(ServiceRejected, match="another Interface writer"):
            second.acquire()
    finally:
        first.release()
