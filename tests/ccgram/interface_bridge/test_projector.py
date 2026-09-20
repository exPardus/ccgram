from __future__ import annotations

import json
from typing import cast

import pytest

from ccgram.interface_bridge.binding import (
    BindingCandidate,
    BindingStore,
    InterfaceDestination,
)
from ccgram.interface_bridge.ledger import BridgeLedger
from ccgram.interface_bridge.projector import (
    DurableProjection,
    ProjectionDrop,
    SecretScanner,
    VisibleItemProjector,
)
from ccgram.interface_bridge.protocol import (
    AgentMessageItem,
    ExcludedItemType,
    ExcludedThreadItem,
    ItemCompleted,
    ItemId,
    ItemStarted,
    ThreadId,
    TurnId,
    UserMessageItem,
)
from ccgram.thread_router import ThreadRouter


THREAD_ID = ThreadId("12345678-1234-4abc-8def-1234567890ab")
OTHER_THREAD = ThreadId("92345678-1234-4abc-8def-1234567890ab")
TURN_ID = TurnId("22345678-1234-4abc-8def-1234567890ab")
DESTINATION = InterfaceDestination(user_id=101, chat_id=101, topic_id=303)
ALL_EXCLUDED: tuple[ExcludedItemType, ...] = (
    "hookPrompt",
    "functionCallOutput",
    "plan",
    "reasoning",
    "commandExecution",
    "fileChange",
    "mcpToolCall",
    "dynamicToolCall",
    "collabAgentToolCall",
    "subAgentActivity",
    "webSearch",
    "imageView",
    "sleep",
    "imageGeneration",
    "enteredReviewMode",
    "exitedReviewMode",
    "contextCompaction",
)
CANARY = "HIDDEN-CANARY-CONTENT"


def _binding_store(tmp_path) -> tuple[BindingStore, ThreadRouter]:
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


def _time(minute: int):
    from datetime import UTC, datetime

    return datetime(2026, 9, 21, 0, minute, tzinfo=UTC)


def _completed(
    item,
    *,
    thread_id: ThreadId = THREAD_ID,
    item_id: str = "32345678-1234-4abc-8def-1234567890ab",
    completed_at_ms: int = 100,
) -> ItemCompleted:
    if isinstance(item, AgentMessageItem):
        item = AgentMessageItem(
            id=ItemId(item_id),
            text=item.text,
            phase=item.phase,
            memory_citation=item.memory_citation,
            delivery=item.delivery,
            questions=item.questions,
        )
    return ItemCompleted(
        thread_id=thread_id,
        turn_id=TURN_ID,
        item=item,
        completed_at_ms=completed_at_ms,
    )


def _agent(text: str, phase="commentary") -> AgentMessageItem:
    return AgentMessageItem(
        id=ItemId("32345678-1234-4abc-8def-1234567890ab"),
        text=text,
        phase=phase,
    )


def _pipeline(tmp_path, *, max_chars: int = 4096):
    binding, router = _binding_store(tmp_path)
    projector = VisibleItemProjector(
        binding_store=binding,
        scanner=SecretScanner(key=b"s" * 32, configured_values=("configured-secret",)),
        hash_key=b"p" * 32,
        max_chars=max_chars,
        renderer_version=1,
    )
    ledger = BridgeLedger.create(tmp_path / "ledger.json", key=b"l" * 32)
    return DurableProjection(projector, ledger), ledger, router, projector


@pytest.mark.parametrize("item_type", ALL_EXCLUDED)
def test_every_hidden_tool_and_worker_item_drops_without_canary(
    item_type, tmp_path, caplog
) -> None:
    pipeline, _ledger, _router, projector = _pipeline(tmp_path)
    event = _completed(
        ExcludedThreadItem(type=item_type, id=ItemId(CANARY)),
    )

    assert pipeline.project(event) is ProjectionDrop
    assert CANARY not in caplog.text
    assert CANARY not in json.dumps(projector.audit_snapshot())


def test_user_message_always_drops_without_desktop_origin_inference(
    tmp_path, caplog
) -> None:
    pipeline, ledger, _router, projector = _pipeline(tmp_path)
    event = _completed(
        UserMessageItem(
            id=ItemId("desktop-looking-item"),
            client_id="desktop-spoof",
            content=({"type": "text", "text": CANARY},),
        )
    )

    assert pipeline.project(event) is ProjectionDrop
    assert ledger.records() == ()
    assert CANARY not in caplog.text
    assert CANARY not in json.dumps(projector.audit_snapshot())


@pytest.mark.parametrize("phase", [None, cast(object, "analysis")])
def test_null_or_unknown_phase_drops(phase, tmp_path) -> None:
    pipeline, ledger, _router, _projector = _pipeline(tmp_path)
    assert pipeline.project(_completed(_agent("not visible", phase))) is ProjectionDrop
    assert ledger.records() == ()


def test_only_completed_exact_thread_agent_items_project(tmp_path) -> None:
    pipeline, ledger, _router, _projector = _pipeline(tmp_path)
    started = ItemStarted(
        thread_id=THREAD_ID,
        turn_id=TURN_ID,
        item=_agent("started"),
        started_at_ms=99,
    )
    assert pipeline.project(started) is ProjectionDrop
    assert (
        pipeline.project(_completed(_agent("wrong"), thread_id=OTHER_THREAD))
        is ProjectionDrop
    )
    assert ledger.records() == ()


def test_commentary_and_final_are_ordered_deduped_and_provenanced(tmp_path) -> None:
    pipeline, ledger, router, _projector = _pipeline(tmp_path)
    commentary_event = _completed(_agent("hello", "commentary"))
    final_event = _completed(
        _agent("done", "final_answer"),
        item_id="42345678-1234-4abc-8def-1234567890ab",
        completed_at_ms=101,
    )

    commentary = pipeline.project(commentary_event)
    duplicate = pipeline.project(commentary_event)
    final = pipeline.project(final_event)

    assert commentary is not ProjectionDrop
    assert commentary.sequence == 1
    assert commentary.phase == "commentary"
    assert commentary.parts == ("Interface · commentary · #1\n\nhello",)
    assert duplicate is ProjectionDrop
    assert final is not ProjectionDrop
    assert final.sequence == 2
    assert final.phase == "final_answer"
    assert final.parts == ("Interface · final · #2\n\ndone",)
    assert commentary.source.thread_id == THREAD_ID
    assert commentary.source.turn_id == TURN_ID
    assert len(commentary.content_hash) == 64
    assert [record.sequence for record in ledger.records()] == [1, 2]
    assert router.get_window_for_chat_thread(101, 303) is None


@pytest.mark.parametrize(
    "secret",
    [
        "configured-secret",
        "Bearer abcdefghijklmnopqrstuvwxyz012345",
        "-----BEGIN PRIVATE KEY-----",
        "sk-abcdefghijklmnopqrstuvwxyz012345",
        "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8S9t0",
    ],
)
def test_secret_scanner_drops_content_and_records_only_keyed_audit(
    secret, tmp_path, caplog
) -> None:
    pipeline, ledger, _router, projector = _pipeline(tmp_path)

    assert (
        pipeline.project(_completed(_agent(f"prefix {secret} suffix")))
        is ProjectionDrop
    )
    snapshot = json.dumps(projector.audit_snapshot())
    assert ledger.records() == ()
    assert secret not in snapshot
    assert secret not in caplog.text
    assert "secret" in snapshot


def test_markdown_is_escaped_and_long_text_splits_deterministically(tmp_path) -> None:
    pipeline, _ledger, _router, _projector = _pipeline(tmp_path, max_chars=80)
    projected = pipeline.project(_completed(_agent("*bold* " + "x" * 120)))

    assert projected is not ProjectionDrop
    assert len(projected.parts) > 1
    assert all(len(part) <= 80 for part in projected.parts)
    assert "\\*bold\\*" in "".join(projected.parts)


@pytest.mark.parametrize(
    ("text", "expected_bodies"),
    [
        ("xxxxxxx*tail", ("xxxxxxx", "\\*tail")),
        ("xxxxxxx\\tail", ("xxxxxxx", "\\\\tail")),
    ],
)
def test_markdown_escape_pair_is_never_split_between_parts(
    text, expected_bodies, tmp_path
) -> None:
    pipeline, _ledger, _router, _projector = _pipeline(tmp_path, max_chars=80)
    projected = pipeline.project(_completed(_agent(text)))

    assert projected is not ProjectionDrop
    bodies = tuple(part.split("\n\n", 1)[1] for part in projected.parts)
    assert bodies == expected_bodies
    assert all(not body.endswith("\\") for body in bodies)


def test_delivery_ack_uses_ledger_and_never_marks_consumption(tmp_path) -> None:
    pipeline, ledger, _router, _projector = _pipeline(tmp_path)
    projected = pipeline.project(_completed(_agent("hello")))
    assert projected is not ProjectionDrop

    pipeline.mark_queued(projected)
    pipeline.mark_part_delivered(projected, 0, delivery_id="delivery-1")

    record = ledger.source(projected.source)
    assert record.delivery == "delivered"
    assert record.consumption == "unknown"
