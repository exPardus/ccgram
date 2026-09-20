from __future__ import annotations

import json
import stat

import pytest

from ccgram.interface_bridge.ledger import (
    BridgeLedger,
    LedgerConflict,
    LedgerTransitionError,
    SourceKey,
)
from ccgram.interface_bridge.protocol import ItemId, ThreadId, TurnId


KEY = b"l" * 32
SOURCE_1 = SourceKey(
    thread_id=ThreadId("12345678-1234-4abc-8def-1234567890ab"),
    turn_id=TurnId("22345678-1234-4abc-8def-1234567890ab"),
    item_id=ItemId("32345678-1234-4abc-8def-1234567890ab"),
)
SOURCE_2 = SourceKey(
    thread_id=SOURCE_1.thread_id,
    turn_id=SOURCE_1.turn_id,
    item_id=ItemId("42345678-1234-4abc-8def-1234567890ab"),
)


def _ledger(tmp_path) -> BridgeLedger:
    return BridgeLedger.create(tmp_path / "projection-ledger.json", key=KEY)


def test_accept_orders_and_dedupes_without_advancing_duplicate(tmp_path) -> None:
    ledger = _ledger(tmp_path)

    first = ledger.accept(
        SOURCE_1,
        keyed_hash="a" * 64,
        phase="commentary",
        renderer_version=1,
        completed_at_ms=10,
        part_count=2,
    )
    duplicate = ledger.accept(
        SOURCE_1,
        keyed_hash="a" * 64,
        phase="commentary",
        renderer_version=1,
        completed_at_ms=10,
        part_count=2,
    )
    second = ledger.accept(
        SOURCE_2,
        keyed_hash="b" * 64,
        phase="final_answer",
        renderer_version=1,
        completed_at_ms=11,
        part_count=1,
    )

    assert (first.sequence, first.duplicate) == (1, False)
    assert (duplicate.sequence, duplicate.duplicate) == (1, True)
    assert (second.sequence, second.duplicate) == (2, False)


def test_same_source_with_different_provenance_fails_closed(tmp_path) -> None:
    ledger = _ledger(tmp_path)
    ledger.accept(
        SOURCE_1,
        keyed_hash="a" * 64,
        phase="commentary",
        renderer_version=1,
        completed_at_ms=10,
        part_count=1,
    )

    with pytest.raises(LedgerConflict):
        ledger.accept(
            SOURCE_1,
            keyed_hash="b" * 64,
            phase="commentary",
            renderer_version=1,
            completed_at_ms=10,
            part_count=1,
        )


def test_delivery_ack_is_per_part_and_does_not_imply_consumption(tmp_path) -> None:
    ledger = _ledger(tmp_path)
    ledger.accept(
        SOURCE_1,
        keyed_hash="a" * 64,
        phase="commentary",
        renderer_version=1,
        completed_at_ms=10,
        part_count=2,
    )
    ledger.mark_queued(SOURCE_1)
    ledger.mark_part_delivered(SOURCE_1, 1, delivery_id="telegram-message-12")
    assert ledger.source(SOURCE_1).delivery == "queued"
    ledger.mark_part_delivered(SOURCE_1, 0, delivery_id="telegram-message-11")

    delivered = ledger.source(SOURCE_1)
    assert delivered.delivery == "delivered"
    assert delivered.consumption == "unknown"
    ledger.acknowledge_through(delivered.sequence)
    assert ledger.source(SOURCE_1).consumption == "acknowledged"


def test_delivery_receipt_is_unique_and_bound_to_one_source_part(tmp_path) -> None:
    ledger = _ledger(tmp_path)
    for source, count in ((SOURCE_1, 2), (SOURCE_2, 1)):
        ledger.accept(
            source,
            keyed_hash=("a" if source == SOURCE_1 else "b") * 64,
            phase="commentary",
            renderer_version=1,
            completed_at_ms=10,
            part_count=count,
        )
        ledger.mark_queued(source)

    ledger.mark_part_delivered(SOURCE_1, 0, delivery_id="same-receipt")
    ledger.mark_part_delivered(SOURCE_1, 0, delivery_id="same-receipt")

    with pytest.raises(LedgerConflict):
        ledger.mark_part_delivered(SOURCE_1, 1, delivery_id="same-receipt")
    with pytest.raises(LedgerConflict):
        ledger.mark_part_delivered(SOURCE_2, 0, delivery_id="same-receipt")

    assert ledger.source(SOURCE_1).delivery == "queued"
    assert ledger.source(SOURCE_2).delivery == "queued"


def test_invalid_delivery_transition_fails_closed(tmp_path) -> None:
    ledger = _ledger(tmp_path)
    ledger.accept(
        SOURCE_1,
        keyed_hash="a" * 64,
        phase="commentary",
        renderer_version=1,
        completed_at_ms=10,
        part_count=1,
    )

    with pytest.raises(LedgerTransitionError):
        ledger.mark_part_delivered(SOURCE_1, 0, delivery_id="too-early")


def test_private_state_contains_no_raw_source_or_delivery_ids(tmp_path) -> None:
    path = tmp_path / "projection-ledger.json"
    ledger = BridgeLedger.create(path, key=KEY)
    ledger.accept(
        SOURCE_1,
        keyed_hash="a" * 64,
        phase="commentary",
        renderer_version=1,
        completed_at_ms=10,
        part_count=1,
    )
    ledger.mark_queued(SOURCE_1)
    ledger.mark_part_delivered(SOURCE_1, 0, delivery_id="telegram-message-11")
    raw = path.read_text()

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert str(SOURCE_1.thread_id) not in raw
    assert str(SOURCE_1.turn_id) not in raw
    assert str(SOURCE_1.item_id) not in raw
    assert "telegram-message-11" not in raw
    assert json.loads(raw)["next_sequence"] == 2


def test_reload_preserves_sequence_and_delivery_state(tmp_path) -> None:
    path = tmp_path / "projection-ledger.json"
    ledger = BridgeLedger.create(path, key=KEY)
    ledger.accept(
        SOURCE_1,
        keyed_hash="a" * 64,
        phase="commentary",
        renderer_version=1,
        completed_at_ms=10,
        part_count=1,
    )
    ledger.mark_queued(SOURCE_1)

    restored = BridgeLedger(path, hmac_key=KEY)
    assert restored.source(SOURCE_1).sequence == 1
    assert restored.source(SOURCE_1).delivery == "queued"
    assert (
        restored.accept(
            SOURCE_2,
            keyed_hash="b" * 64,
            phase="final_answer",
            renderer_version=1,
            completed_at_ms=11,
            part_count=1,
        ).sequence
        == 2
    )
