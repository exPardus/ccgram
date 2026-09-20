from __future__ import annotations

import asyncio
import json
import stat
from dataclasses import replace
from typing import Any

import pytest

from ccgram.interface_bridge.binding import (
    BindingCandidate,
    BindingStore,
    InterfaceDestination,
)
from ccgram.interface_bridge.client import CodexRequestError
from ccgram.interface_bridge.ingress import (
    IngressAccepted,
    IngressCandidate,
    IngressConflict,
    IngressDrop,
    IngressLedger,
    InterfaceIngress,
    ObservedThreadStatus,
)
from ccgram.interface_bridge.protocol import (
    ExcludedThreadItem,
    ItemCompleted,
    ItemId,
    ProtocolFault,
    ThreadId,
    ThreadStatus,
    TurnId,
    UserMessageItem,
)
from ccgram.thread_router import ThreadRouter


THREAD_ID = ThreadId("12345678-1234-4abc-8def-1234567890ab")
TURN_ID = TurnId("22345678-1234-4abc-8def-1234567890ab")
STARTED_TURN_ID = "32345678-1234-4abc-8def-1234567890ab"
DESTINATION = InterfaceDestination(user_id=101, chat_id=101, topic_id=303)
TEXT = "authenticated Telegram text"


class FakeIngressClient:
    def __init__(self) -> None:
        self.requests: list[tuple[Any, ...]] = []
        self.failure: BaseException | None = None
        self.pause = False
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def start_turn(self, thread_id: str, text: str, client_id: str):
        self.requests.append(("turn/start", thread_id, text, client_id))
        await self._wait_or_fail()
        return {"turn": {"id": STARTED_TURN_ID, "items": [], "status": "inProgress"}}

    async def steer_turn(self, thread_id: str, turn_id: str, text: str, client_id: str):
        self.requests.append(("turn/steer", thread_id, turn_id, text, client_id))
        await self._wait_or_fail()
        return {"turnId": turn_id}

    async def _wait_or_fail(self) -> None:
        self.entered.set()
        if self.pause:
            await self.release.wait()
        if self.failure is not None:
            raise self.failure


def _time(minute: int):
    from datetime import UTC, datetime

    return datetime(2026, 9, 21, 0, minute, tzinfo=UTC)


def _binding(tmp_path) -> tuple[BindingStore, ThreadRouter]:
    store = BindingStore.create(tmp_path / "binding.json", key=b"b" * 32)
    router = ThreadRouter(
        schedule_save=lambda: None,
        has_window_state=lambda _window_id: False,
    )
    router.bind_thread(101, 303, "@3")
    code = store.issue_code(THREAD_ID, now=_time(0))
    store.redeem_code(
        code,
        BindingCandidate(
            destination=DESTINATION,
            sender_user_id=101,
            allowlisted_user_ids=frozenset({101}),
            chat_type="private",
            is_text=True,
            is_new_message=True,
        ),
        router=router,
        source_window_id="@3",
        reason="direct-cutover",
        producers=(),
        now=_time(1),
    )
    return store, router


def _candidate(**changes) -> IngressCandidate:
    candidate = IngressCandidate(
        sender_user_id=101,
        chat_id=101,
        topic_id=303,
        update_id=404,
        message_id=505,
        text=TEXT,
        allowlisted_user_ids=frozenset({101}),
        chat_type="private",
        is_text=True,
        is_new_message=True,
    )
    return replace(candidate, **changes)


def _idle() -> ObservedThreadStatus:
    return ObservedThreadStatus(THREAD_ID, ThreadStatus("idle"))


def _active(turn_id: TurnId | None = TURN_ID, *, flags=()) -> ObservedThreadStatus:
    return ObservedThreadStatus(
        THREAD_ID,
        ThreadStatus("active", active_flags=flags),
        active_turn_id=turn_id,
    )


def _ingress(tmp_path):
    binding, router = _binding(tmp_path)
    ledger = IngressLedger.create(tmp_path / "ingress.json", key=b"l" * 32)
    client = FakeIngressClient()
    ingress = InterfaceIngress(
        binding=binding,
        ledger=ledger,
        client=client,
        hmac_key=b"i" * 32,
    )
    return ingress, ledger, client, router


@pytest.mark.parametrize(
    "candidate",
    [
        _candidate(chat_id=999),
        _candidate(topic_id=999),
        _candidate(sender_user_id=999),
        _candidate(allowlisted_user_ids=frozenset()),
        _candidate(chat_type="supergroup"),
        _candidate(is_text=False),
        _candidate(is_new_message=False),
        _candidate(is_edited=True),
        _candidate(is_forwarded=True),
        _candidate(is_bot=True),
        _candidate(is_channel_post=True),
    ],
)
async def test_ineligible_origin_causes_no_state_or_rpc(candidate, tmp_path) -> None:
    ingress, ledger, client, _router = _ingress(tmp_path)

    assert await ingress.accept(candidate) is IngressDrop
    assert ledger.records() == ()
    assert client.requests == []


async def test_duplicate_update_has_one_ordered_start_and_stable_client_id(
    tmp_path,
) -> None:
    ingress, ledger, client, router = _ingress(tmp_path)
    first = await ingress.accept(_candidate())
    second = await ingress.accept(_candidate())

    assert isinstance(first, IngressAccepted)
    assert isinstance(second, IngressAccepted)
    assert first == second
    assert first.sequence == 1
    await ingress.submit(first.key, _idle())
    await ingress.submit(second.key, _idle())

    assert [request[0] for request in client.requests] == ["turn/start"]
    assert client.requests[0][1:3] == (THREAD_ID, TEXT)
    assert client.requests[0][3] == first.client_id
    assert ledger.record(first.key).state == "submitted"
    assert router.get_window_for_chat_thread(101, 303) is None


async def test_same_source_with_changed_content_fails_closed(tmp_path) -> None:
    ingress, ledger, client, _router = _ingress(tmp_path)
    await ingress.accept(_candidate())

    with pytest.raises(IngressConflict):
        await ingress.accept(_candidate(text="mutated replay"))

    assert len(ledger.records()) == 1
    assert client.requests == []


async def test_later_update_waits_for_earlier_dispatch(tmp_path) -> None:
    ingress, ledger, client, _router = _ingress(tmp_path)
    first = await ingress.accept(_candidate())
    second = await ingress.accept(_candidate(update_id=405, message_id=506))
    assert isinstance(first, IngressAccepted)
    assert isinstance(second, IngressAccepted)

    await ingress.submit(second.key, _idle())
    assert client.requests == []
    assert ledger.record(second.key).state == "accepted"

    await ingress.submit(first.key, _idle())
    await ingress.submit(second.key, _active(TurnId(STARTED_TURN_ID)))
    assert [request[0] for request in client.requests] == [
        "turn/start",
        "turn/steer",
    ]


async def test_active_exact_turn_is_steered_with_precondition(tmp_path) -> None:
    ingress, ledger, client, _router = _ingress(tmp_path)
    accepted = await ingress.accept(_candidate())
    assert isinstance(accepted, IngressAccepted)

    await ingress.submit(accepted.key, _active())

    assert client.requests == [
        ("turn/steer", THREAD_ID, TURN_ID, TEXT, accepted.client_id)
    ]
    record = ledger.record(accepted.key)
    assert (record.state, record.mode) == ("submitted", "steer")


@pytest.mark.parametrize(
    ("observed", "reason"),
    [
        (
            _active(flags=("waitingOnApproval",)),
            "busy",
        ),
        (_active(None), "ambiguous_active_turn"),
        (
            ObservedThreadStatus(THREAD_ID, ThreadStatus("idle"), TURN_ID),
            "ambiguous_idle_turn",
        ),
        (
            ObservedThreadStatus(
                ThreadId("92345678-1234-4abc-8def-1234567890ab"),
                ThreadStatus("idle"),
            ),
            "thread_mismatch",
        ),
        (
            ObservedThreadStatus(THREAD_ID, ThreadStatus("notLoaded")),
            "thread_unavailable",
        ),
        (
            ObservedThreadStatus(THREAD_ID, ThreadStatus("systemError")),
            "thread_unavailable",
        ),
    ],
)
async def test_busy_or_ambiguous_status_refuses_without_rpc(
    observed, reason, tmp_path
) -> None:
    ingress, ledger, client, _router = _ingress(tmp_path)
    accepted = await ingress.accept(_candidate())
    assert isinstance(accepted, IngressAccepted)

    await ingress.submit(accepted.key, observed)

    record = ledger.record(accepted.key)
    assert (record.state, record.reason) == ("refused", reason)
    assert client.requests == []


async def test_known_steer_refusal_never_falls_back_to_start(tmp_path) -> None:
    ingress, ledger, client, _router = _ingress(tmp_path)
    accepted = await ingress.accept(_candidate())
    assert isinstance(accepted, IngressAccepted)
    client.failure = CodexRequestError(-32602)

    await ingress.submit(accepted.key, _active())

    assert [request[0] for request in client.requests] == ["turn/steer"]
    assert ledger.record(accepted.key).state == "refused"


async def test_transport_loss_is_indeterminate_and_never_auto_retried(tmp_path) -> None:
    ingress, ledger, client, _router = _ingress(tmp_path)
    accepted = await ingress.accept(_candidate())
    assert isinstance(accepted, IngressAccepted)
    client.failure = ProtocolFault("transport lost")

    await ingress.submit(accepted.key, _idle())
    client.failure = None
    await ingress.submit(accepted.key, _idle())

    assert [request[0] for request in client.requests] == ["turn/start"]
    assert ledger.record(accepted.key).state == "indeterminate"


async def test_restart_makes_orphaned_dispatch_claim_indeterminate(tmp_path) -> None:
    ingress, ledger, _client, _router = _ingress(tmp_path)
    accepted = await ingress.accept(_candidate())
    assert isinstance(accepted, IngressAccepted)
    assert ledger.claim(accepted.key, "start") is not None

    restored = IngressLedger(tmp_path / "ingress.json", hmac_key=b"l" * 32)
    assert restored.recover_inflight() == 1
    assert restored.record(accepted.key).state == "indeterminate"
    assert restored.recover_inflight() == 0


async def test_concurrent_duplicate_claim_causes_one_rpc(tmp_path) -> None:
    ingress, ledger, client, _router = _ingress(tmp_path)
    accepted = await ingress.accept(_candidate())
    assert isinstance(accepted, IngressAccepted)
    client.pause = True

    first = asyncio.create_task(ingress.submit(accepted.key, _idle()))
    await client.entered.wait()
    second = asyncio.create_task(ingress.submit(accepted.key, _idle()))
    await second
    client.release.set()
    await first

    assert [request[0] for request in client.requests] == ["turn/start"]
    assert ledger.record(accepted.key).state == "submitted"


async def test_explicit_retry_as_next_turn_requires_idle_and_new_client_id(
    tmp_path,
) -> None:
    ingress, ledger, client, _router = _ingress(tmp_path)
    accepted = await ingress.accept(_candidate())
    assert isinstance(accepted, IngressAccepted)
    client.failure = CodexRequestError(-32602)
    await ingress.submit(accepted.key, _active())
    client.failure = None

    retried = ingress.retry_as_next_turn(accepted.key)
    assert retried.client_id != accepted.client_id
    await ingress.submit(retried.key, _active())
    assert [request[0] for request in client.requests] == ["turn/steer"]
    assert ledger.record(accepted.key).reason == "next_turn_busy"

    retried = ingress.retry_as_next_turn(accepted.key)
    await ingress.submit(retried.key, _idle())
    assert [request[0] for request in client.requests] == [
        "turn/steer",
        "turn/start",
    ]


async def test_only_echo_of_our_user_item_acknowledges_submission(tmp_path) -> None:
    ingress, ledger, _client, _router = _ingress(tmp_path)
    accepted = await ingress.accept(_candidate())
    assert isinstance(accepted, IngressAccepted)
    await ingress.submit(accepted.key, _active())

    desktop = ItemCompleted(
        THREAD_ID,
        TURN_ID,
        UserMessageItem(
            id=ItemId("desktop-item"),
            client_id="desktop-origin",
            content=({"type": "text", "text": "DESKTOP-CANARY"},),
        ),
        10,
    )
    hidden = ItemCompleted(
        THREAD_ID,
        TURN_ID,
        ExcludedThreadItem(type="commandExecution", id=ItemId("tool-item")),
        11,
    )
    wrong_turn = ItemCompleted(
        THREAD_ID,
        TurnId("92345678-1234-4abc-8def-1234567890ab"),
        UserMessageItem(
            id=ItemId("wrong-turn-item"),
            client_id=accepted.client_id,
            content=({"type": "text", "text": "WRONG-TURN-CANARY"},),
        ),
        12,
    )
    ours = ItemCompleted(
        THREAD_ID,
        TURN_ID,
        UserMessageItem(
            id=ItemId("our-item"),
            client_id=accepted.client_id,
            content=({"type": "text", "text": "UNTRUSTED-ECHO"},),
        ),
        13,
    )

    assert ingress.observe(desktop) is IngressDrop
    assert ingress.observe(hidden) is IngressDrop
    assert ingress.observe(wrong_turn) is IngressDrop
    assert ledger.record(accepted.key).state == "submitted"
    assert ingress.observe(ours) is not IngressDrop
    assert ledger.record(accepted.key).state == "observed"


async def test_private_ingress_state_contains_no_raw_ids_or_text(tmp_path) -> None:
    ingress, ledger, _client, _router = _ingress(tmp_path)
    accepted = await ingress.accept(_candidate())
    assert isinstance(accepted, IngressAccepted)
    await ingress.submit(accepted.key, _active())
    raw = (tmp_path / "ingress.json").read_text()

    assert stat.S_IMODE((tmp_path / "ingress.json").stat().st_mode) == 0o600
    payload = json.loads(raw)
    persisted_values = _all_values(payload)
    for secret in (TEXT, str(THREAD_ID), str(TURN_ID), 101, 303, 404, 505):
        assert secret not in persisted_values
    assert payload["next_sequence"] == 2
    assert len(ledger.records()) == 1

    restored = IngressLedger(tmp_path / "ingress.json", hmac_key=b"l" * 32)
    restored_record = restored.record(accepted.key)
    assert (restored_record.sequence, restored_record.state) == (1, "submitted")


def _all_values(value) -> set[object]:
    if isinstance(value, dict):
        return set().union(*(_all_values(item) for item in value.values()))
    if isinstance(value, list):
        return set().union(*(_all_values(item) for item in value))
    return {value}
