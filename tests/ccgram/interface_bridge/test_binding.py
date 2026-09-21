from __future__ import annotations

import base64
import json
import stat
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from ccgram.interface_bridge.binding import (
    BindingCandidate,
    BindingConflict,
    BindingRejected,
    BindingStateError,
    BindingStore,
    InterfaceDestination,
)
from ccgram.interface_bridge.protocol import ThreadId
from ccgram.thread_router import ThreadRouter


THREAD_ID = ThreadId("12345678-1234-4abc-8def-1234567890ab")
NOW = datetime(2026, 9, 20, 12, 0, tzinfo=UTC)
PRIVATE_TOPIC = InterfaceDestination(user_id=101, chat_id=101, topic_id=303)
VALID = BindingCandidate(
    destination=PRIVATE_TOPIC,
    sender_user_id=101,
    allowlisted_user_ids=frozenset({101}),
    chat_type="private",
    is_text=True,
    is_new_message=True,
)


def _new_store(tmp_path) -> BindingStore:
    return BindingStore.create(tmp_path / "bridge.json", key=b"k" * 32)


def _legacy_router() -> ThreadRouter:
    router = ThreadRouter(
        schedule_save=lambda: None,
        has_window_state=lambda _window_id: False,
    )
    router.bind_thread(101, 303, "@3", chat_id=101)
    router.bind_thread(202, 404, "@3", chat_id=202)
    return router


def _redeem(
    store: BindingStore,
    code: str,
    candidate: BindingCandidate = VALID,
    *,
    now: datetime = NOW,
    router: ThreadRouter | None = None,
    producers: tuple[str, ...] = (),
):
    return store.redeem_code(
        code,
        candidate,
        router=router or _legacy_router(),
        source_window_id="@3",
        reason="direct-cutover",
        producers=producers,
        now=now,
    )


def _decoded_code_bytes(code: str) -> bytes:
    padding = "=" * (-len(code) % 4)
    return base64.urlsafe_b64decode(code + padding)


def test_code_is_single_use_time_bounded_and_plaintext_is_not_persisted(
    tmp_path,
) -> None:
    store = _new_store(tmp_path)

    code = store.issue_code(THREAD_ID, now=NOW)

    assert len(_decoded_code_bytes(code)) >= 16
    raw = (tmp_path / "bridge.json").read_text()
    assert code not in raw
    bound = _redeem(store, code, now=NOW + timedelta(minutes=1))
    assert bound.thread_id == THREAD_ID
    assert bound.destination == PRIVATE_TOPIC
    with pytest.raises(BindingRejected, match="unavailable"):
        _redeem(store, code, now=NOW + timedelta(minutes=2))


@pytest.mark.parametrize(
    "elapsed",
    [timedelta(minutes=10), timedelta(minutes=10, seconds=1)],
)
def test_code_expires_at_ten_minutes_without_binding(tmp_path, elapsed) -> None:
    store = _new_store(tmp_path)
    code = store.issue_code(THREAD_ID, now=NOW)

    with pytest.raises(BindingRejected, match="expired"):
        _redeem(store, code, now=NOW + elapsed)

    assert store.active_binding() is None


@pytest.mark.parametrize(
    ("candidate", "reason"),
    [
        (replace(VALID, is_edited=True), "edited"),
        (replace(VALID, is_forwarded=True), "forwarded"),
        (replace(VALID, is_bot=True), "bot"),
        (replace(VALID, is_channel_post=True), "channel"),
        (replace(VALID, chat_type="supergroup"), "non-private"),
        (replace(VALID, sender_user_id=202), "user"),
        (
            replace(
                VALID,
                destination=InterfaceDestination(
                    user_id=101, chat_id=202, topic_id=303
                ),
            ),
            "chat",
        ),
        (replace(VALID, is_new_message=False), "replay"),
        (replace(VALID, is_text=False), "text"),
    ],
)
def test_ineligible_redemption_never_binds(candidate, reason, tmp_path) -> None:
    store = _new_store(tmp_path)
    code = store.issue_code(THREAD_ID, now=NOW)

    with pytest.raises(BindingRejected, match=reason):
        _redeem(store, code, candidate, now=NOW + timedelta(minutes=1))

    assert store.active_binding() is None


def test_wrong_code_does_not_consume_the_pending_code(tmp_path) -> None:
    store = _new_store(tmp_path)
    code = store.issue_code(THREAD_ID, now=NOW)

    with pytest.raises(BindingRejected, match="code"):
        _redeem(store, "synthetic-wrong-code", now=NOW)

    assert _redeem(store, code, now=NOW).destination == PRIVATE_TOPIC


def test_concurrent_redemption_has_exactly_one_winner(tmp_path) -> None:
    path = tmp_path / "bridge.json"
    first = BindingStore.create(path, key=b"k" * 32)
    code = first.issue_code(THREAD_ID, now=NOW)
    second = BindingStore(path, hmac_key=b"k" * 32)

    def redeem(store: BindingStore) -> bool:
        try:
            _redeem(store, code, now=NOW + timedelta(minutes=1))
        except BindingRejected:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(redeem, (first, second)))

    assert outcomes.count(True) == 1
    assert outcomes.count(False) == 1


@pytest.mark.parametrize(
    "thread_id",
    [
        ThreadId("not-a-uuid"),
        ThreadId("1234567812344abc8def1234567890ab"),
        ThreadId("12345678-1234-4ABC-8def-1234567890ab"),
    ],
)
def test_issue_code_requires_a_canonical_uuid(thread_id, tmp_path) -> None:
    store = _new_store(tmp_path)

    with pytest.raises(ValueError, match="UUID"):
        store.issue_code(thread_id, now=NOW)


def test_state_is_versioned_private_and_audit_is_content_free(tmp_path, caplog) -> None:
    path = tmp_path / "bridge.json"
    store = BindingStore.create(path, key=b"k" * 32)
    code = store.issue_code(THREAD_ID, now=NOW)
    _redeem(store, code, now=NOW + timedelta(minutes=1))

    state = json.loads(path.read_text())
    audit_text = json.dumps(state["audit"])
    mode = stat.S_IMODE(path.stat().st_mode)
    assert state["version"] == 2
    assert state["direct_runtime_enabled"] is True
    assert mode == 0o600
    assert code not in audit_text
    assert str(PRIVATE_TOPIC.chat_id) not in audit_text
    assert str(PRIVATE_TOPIC.topic_id) not in audit_text
    assert code not in caplog.text
    assert str(PRIVATE_TOPIC.chat_id) not in caplog.text
    assert str(PRIVATE_TOPIC.topic_id) not in caplog.text


def test_corrupt_state_fails_closed(tmp_path) -> None:
    path = tmp_path / "bridge.json"
    path.write_text("{not-json")
    path.chmod(0o600)

    with pytest.raises(BindingStateError, match="corrupt"):
        BindingStore(path, hmac_key=b"k" * 32)


def test_version_one_state_loads_with_direct_runtime_enabled(tmp_path) -> None:
    path = tmp_path / "bridge.json"
    BindingStore.create(path, key=b"k" * 32)
    state = json.loads(path.read_text())
    state["version"] = 1
    state.pop("direct_runtime_enabled")
    path.write_text(json.dumps(state))
    path.chmod(0o600)

    restored = BindingStore(path, hmac_key=b"k" * 32)

    assert restored.direct_runtime_enabled()


def test_permissive_state_fails_closed(tmp_path) -> None:
    path = tmp_path / "bridge.json"
    path.write_text('{"version": 1}')
    path.chmod(0o644)

    with pytest.raises(BindingStateError, match="permissions"):
        BindingStore(path, hmac_key=b"k" * 32)


def test_semantically_inconsistent_state_fails_closed(tmp_path) -> None:
    path = tmp_path / "bridge.json"
    store = BindingStore.create(path, key=b"k" * 32)
    code = store.issue_code(THREAD_ID, now=NOW)
    _redeem(store, code, now=NOW)
    state = json.loads(path.read_text())
    state["active_binding"]["thread_id"] = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    path.write_text(json.dumps(state))
    path.chmod(0o600)

    with pytest.raises(BindingStateError, match="corrupt"):
        BindingStore(path, hmac_key=b"k" * 32)


def test_boolean_state_version_fails_closed(tmp_path) -> None:
    path = tmp_path / "bridge.json"
    BindingStore.create(path, key=b"k" * 32)
    state = json.loads(path.read_text())
    state["version"] = True
    path.write_text(json.dumps(state))
    path.chmod(0o600)

    with pytest.raises(BindingStateError, match="version"):
        BindingStore(path, hmac_key=b"k" * 32)


def test_malformed_disabled_route_reason_fails_closed(tmp_path) -> None:
    path = tmp_path / "bridge.json"
    BindingStore.create(path, key=b"k" * 32)
    state = json.loads(path.read_text())
    state["disabled_routes"] = [
        {
            "user_id": 101,
            "chat_id": None,
            "topic_id": 303,
            "window_id": "@3",
            "reason": "secret content",
            "disabled_at": NOW.isoformat(),
        }
    ]
    path.write_text(json.dumps(state))
    path.chmod(0o600)

    with pytest.raises(BindingStateError, match="corrupt"):
        BindingStore(path, hmac_key=b"k" * 32)


@pytest.mark.parametrize(
    "candidate",
    [
        replace(VALID, is_bot=0),  # type: ignore[arg-type]
        replace(VALID, is_text="yes"),  # type: ignore[arg-type]
        replace(VALID, allowlisted_user_ids={101}),  # type: ignore[arg-type]
    ],
)
def test_malformed_candidate_fails_closed(candidate, tmp_path) -> None:
    store = _new_store(tmp_path)
    code = store.issue_code(THREAD_ID, now=NOW)

    with pytest.raises(BindingRejected, match="invalid"):
        _redeem(store, code, candidate, now=NOW)


def test_single_producer_assertion_is_scoped_to_the_active_destination(
    tmp_path,
) -> None:
    store = _new_store(tmp_path)
    code = store.issue_code(THREAD_ID, now=NOW)
    _redeem(store, code, now=NOW)

    assert store.assert_single_producer(PRIVATE_TOPIC, producers=[]) is None
    assert (
        store.assert_single_producer(PRIVATE_TOPIC, producers=[THREAD_ID]) == THREAD_ID
    )

    with pytest.raises(BindingConflict, match="destination"):
        store.assert_single_producer(
            InterfaceDestination(user_id=202, chat_id=202, topic_id=404),
            producers=[THREAD_ID],
        )


def test_two_active_producers_for_destination_fail_closed(tmp_path) -> None:
    store = _new_store(tmp_path)
    code = store.issue_code(THREAD_ID, now=NOW)
    _redeem(store, code, now=NOW)

    with pytest.raises(BindingConflict, match="multiple"):
        store.assert_single_producer(PRIVATE_TOPIC, producers=["@3", THREAD_ID])


def test_issue_after_bind_refuses_without_mutating_readable_state(tmp_path) -> None:
    path = tmp_path / "bridge.json"
    store = BindingStore.create(path, key=b"k" * 32)
    code = store.issue_code(THREAD_ID, now=NOW)
    binding = _redeem(store, code, now=NOW + timedelta(minutes=1))
    before = path.read_bytes()

    with pytest.raises(BindingRejected, match="active"):
        store.issue_code(THREAD_ID, now=NOW + timedelta(minutes=2))

    assert path.read_bytes() == before
    assert BindingStore(path, hmac_key=b"k" * 32).active_binding() == binding
    assert json.loads(before)["pending_code"] is None


def test_redemption_before_issuance_refuses_without_mutation(tmp_path) -> None:
    path = tmp_path / "bridge.json"
    store = BindingStore.create(path, key=b"k" * 32)
    code = store.issue_code(THREAD_ID, now=NOW)
    before = path.read_bytes()

    with pytest.raises(BindingRejected, match="not yet valid"):
        _redeem(store, code, now=NOW - timedelta(microseconds=1))

    assert path.read_bytes() == before
    assert _redeem(store, code, now=NOW).destination == PRIVATE_TOPIC


def test_redemption_atomically_binds_retires_and_proves_sole_producer(
    tmp_path,
) -> None:
    path = tmp_path / "bridge.json"
    store = BindingStore.create(path, key=b"k" * 32)
    router = _legacy_router()
    router_before = router.to_dict()
    code = store.issue_code(THREAD_ID, now=NOW)

    binding = _redeem(
        store,
        code,
        now=NOW + timedelta(minutes=1),
        router=router,
    )

    state = json.loads(path.read_text())
    assert binding.destination == PRIVATE_TOPIC
    assert state["pending_code"] is None
    assert state["active_binding"]["thread_id"] == THREAD_ID
    assert len(state["disabled_routes"]) == 2
    assert router.to_dict() == router_before
    assert router.get_window_for_thread(101, 303, 101) is None
    assert router.get_window_for_thread(202, 404, 202) is None
    assert (
        store.assert_single_producer(PRIVATE_TOPIC, producers=[THREAD_ID]) == THREAD_ID
    )


def test_producer_conflict_rolls_back_binding_and_route_retirement(tmp_path) -> None:
    path = tmp_path / "bridge.json"
    store = BindingStore.create(path, key=b"k" * 32)
    router = _legacy_router()
    code = store.issue_code(THREAD_ID, now=NOW)
    before = path.read_bytes()

    with pytest.raises(BindingConflict, match="producer"):
        _redeem(
            store,
            code,
            router=router,
            producers=("another-direct-producer",),
            now=NOW + timedelta(minutes=1),
        )

    assert path.read_bytes() == before
    assert store.active_binding() is None
    assert router.get_window_for_thread(101, 303, 101) == "@3"
    assert not store.legacy_route_is_disabled(101, 303, 101, "@3")


def test_router_producer_in_same_chat_topic_aborts_atomic_redemption(tmp_path) -> None:
    path = tmp_path / "bridge.json"
    store = BindingStore.create(path, key=b"k" * 32)
    router = _legacy_router()
    router.bind_thread(202, 303, "@4", chat_id=101)
    code = store.issue_code(THREAD_ID, now=NOW)
    before = path.read_bytes()

    with pytest.raises(BindingConflict, match="producer"):
        _redeem(
            store,
            code,
            router=router,
            now=NOW + timedelta(minutes=1),
        )

    assert path.read_bytes() == before
    assert router.get_window_for_thread(101, 303, 101) == "@3"
    assert router.get_window_for_thread(202, 303, 101) == "@4"


def test_sole_implicit_private_route_redeems_and_retires_atomically(tmp_path) -> None:
    path = tmp_path / "bridge.json"
    store = BindingStore.create(path, key=b"k" * 32)
    router = ThreadRouter(
        schedule_save=lambda: None,
        has_window_state=lambda _window_id: False,
    )
    router.bind_thread(101, 303, "@3")
    router_before = router.to_dict()
    code = store.issue_code(THREAD_ID, now=NOW)

    binding = _redeem(
        store,
        code,
        router=router,
        now=NOW + timedelta(minutes=1),
    )

    assert binding.destination == PRIVATE_TOPIC
    assert router.to_dict() == router_before
    assert router.get_window_for_chat_thread(101, 303) is None
    assert store.legacy_route_is_disabled(101, 303, None, "@3")


def test_scoped_source_and_implicit_duplicate_refuse_without_mutation(tmp_path) -> None:
    path = tmp_path / "bridge.json"
    store = BindingStore.create(path, key=b"k" * 32)
    router = ThreadRouter(
        schedule_save=lambda: None,
        has_window_state=lambda _window_id: False,
    )
    router.bind_thread(101, 303, "@4")
    router.bind_thread(101, 303, "@3", chat_id=101)
    router_before = router.to_dict()
    code = store.issue_code(THREAD_ID, now=NOW)
    state_before = path.read_bytes()

    with pytest.raises(BindingConflict, match="producer"):
        _redeem(
            store,
            code,
            router=router,
            now=NOW + timedelta(minutes=1),
        )

    assert path.read_bytes() == state_before
    assert router.to_dict() == router_before
    assert set(router.iter_route_preimages_with_chat()) == {
        (101, None, 303, "@4"),
        (101, 101, 303, "@3"),
    }


def test_decoder_rejects_pending_and_active_state_together(tmp_path) -> None:
    path = tmp_path / "bridge.json"
    pending_store = BindingStore.create(path, key=b"k" * 32)
    pending_store.issue_code(THREAD_ID, now=NOW)
    pending = json.loads(path.read_text())["pending_code"]
    state = json.loads(path.read_text())
    state["active_binding"] = {
        "thread_id": THREAD_ID,
        "destination": {
            "user_id": PRIVATE_TOPIC.user_id,
            "chat_id": PRIVATE_TOPIC.chat_id,
            "topic_id": PRIVATE_TOPIC.topic_id,
        },
        "bound_at": NOW.isoformat(),
    }
    state["pending_code"] = pending
    path.write_text(json.dumps(state))
    path.chmod(0o600)

    with pytest.raises(BindingStateError, match="corrupt"):
        BindingStore(path, hmac_key=b"k" * 32)
