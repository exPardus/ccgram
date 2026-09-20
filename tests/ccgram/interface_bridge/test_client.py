from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

import ccgram.interface_bridge.client as client_module
from ccgram.interface_bridge.client import CodexAppServerClient
from ccgram.interface_bridge.protocol import ItemCompleted, ProtocolFault


SCHEMA_HASH = "0e8d8c9d679fee54544f595d779e37156ad413e3f253404412a9752cdec6e44a"
THREAD_ID = "0199455f-e4cb-7000-8000-000000000001"
TURN_ID = "0199455f-e4cb-7000-8000-000000000002"


FAKE_PROXY_SOURCE = r"""
import json
import os
from pathlib import Path
import sys
import threading
import time

log_path = Path(sys.argv[1])
control_path = Path(sys.argv[2])
write_lock = threading.Lock()
state_lock = threading.Lock()
state = {"last_response_id": None, "stopping": False}
held_read = None
behavior = sys.argv[3]

def emit(value):
    with write_lock:
        sys.stdout.write(json.dumps(value, separators=(",", ":")) + "\n")
        sys.stdout.flush()

def log(value):
    with log_path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(value, separators=(",", ":")) + "\n")
        stream.flush()

def respond(request_id, result):
    emit({"id": request_id, "result": result})
    with state_lock:
        state["last_response_id"] = request_id

def completed_notification():
    return {
        "method": "item/completed",
        "params": {
            "threadId": "0199455f-e4cb-7000-8000-000000000001",
            "turnId": "0199455f-e4cb-7000-8000-000000000002",
            "item": {
                "type": "agentMessage",
                "id": "0199455f-e4cb-7000-8000-000000000003",
                "text": "visible fake output",
                "phase": "commentary",
                "memoryCitation": None,
                "delivery": None,
                "questions": None,
            },
            "completedAtMs": 1758000000000,
        },
    }

def thread(thread_id):
    return {
        "id": thread_id,
        "preview": "fixture thread",
        "ephemeral": False,
        "modelProvider": "openai",
        "createdAt": 1758000000,
        "updatedAt": 1758000001,
        "status": {"type": "idle"},
        "cwd": "/tmp",
        "cliVersion": "0.155.1",
        "source": "appServer",
        "turns": [],
        "projectId": None,
        "sessionId": "fixture-session",
    }

def turn(turn_id):
    return {"id": turn_id, "items": [], "status": "inProgress"}

def watch_control():
    position = 0
    while True:
        with state_lock:
            if state["stopping"]:
                return
        try:
            with control_path.open("r", encoding="utf-8") as stream:
                stream.seek(position)
                commands = stream.readlines()
                position = stream.tell()
        except FileNotFoundError:
            commands = []
        for command in commands:
            command = command.strip()
            if command == "duplicate":
                with state_lock:
                    response_id = state["last_response_id"]
                if response_id is not None:
                    emit({"id": response_id, "result": {}})
            elif command == "notification":
                emit(completed_notification())
            elif command == "server_request":
                emit({"id": 900, "method": "item/tool/call", "params": {}})
            elif command == "malformed":
                with write_lock:
                    sys.stdout.write("not-json\n")
                    sys.stdout.flush()
            elif command == "malformed_result":
                with state_lock:
                    response_id = state["last_response_id"] + 1
                emit({"id": response_id, "result": []})
            elif command == "eof":
                os._exit(0)
        time.sleep(0.005)

threading.Thread(target=watch_control, daemon=True).start()

for raw_line in sys.stdin:
    request = json.loads(raw_line)
    log(request)
    method = request["method"]
    if "id" not in request:
        continue
    request_id = request["id"]
    params = request["params"]
    if method == "initialize":
        result = {
            "userAgent": "codex-cli 0.155.1",
            "codexHome": "/tmp/fake-codex-home",
            "platformFamily": "unix",
            "platformOs": "linux",
        }
        if behavior == "invalid_initialize":
            del result["platformOs"]
        respond(request_id, result)
    elif method == "thread/read":
        held_read = (request_id, params["threadId"])
    elif method == "thread/items/list":
        if behavior == "scalar_page_entry":
            page = {"data": [42]}
        elif behavior == "invalid_page_item":
            page = {
                "data": [{
                    "turnId": "0199455f-e4cb-7000-8000-000000000002",
                    "item": {
                        "type": "agentMessage",
                        "id": "0199455f-e4cb-7000-8000-000000000003",
                        "text": "bad",
                        "phase": {},
                    },
                }],
            }
        elif behavior == "omit_both_cursors":
            page = {"data": []}
        elif behavior == "omit_next_cursor":
            page = {"data": [], "backwardsCursor": "back"}
        elif behavior == "omit_backwards_cursor":
            page = {"data": [], "nextCursor": "next"}
        else:
            page = {
                "data": [],
                "nextCursor": "list-result",
                "backwardsCursor": None,
            }
        respond(request_id, page)
        if held_read is not None:
            read_id, thread_id = held_read
            read_result = {"thread": thread(thread_id)}
            if behavior == "invalid_read":
                read_result = {"thread": {"id": thread_id}}
            respond(read_id, read_result)
            held_read = None
    elif method == "thread/resume":
        result = {
            "thread": thread(params["threadId"]),
            "model": "gpt-5",
            "modelProvider": "openai",
            "cwd": "/tmp",
            "approvalPolicy": "never",
            "approvalsReviewer": "user",
            "sandbox": {"type": "dangerFullAccess"},
            "itemsBackwardsCursor": "resume-items",
        }
        if behavior == "invalid_resume":
            result = {"thread": thread(params["threadId"])}
        respond(request_id, result)
    elif method == "turn/start":
        result = {"turn": turn("started-turn")}
        respond(request_id, {} if behavior == "empty_start" else result)
    elif method == "turn/steer":
        result = {"turnId": params["expectedTurnId"]}
        respond(request_id, {} if behavior == "empty_steer" else result)
    else:
        respond(request_id, {})

with state_lock:
    state["stopping"] = True
"""


@dataclass
class FakeProxy:
    log_path: Path
    control_path: Path
    behavior: str = "normal"

    @property
    def argv(self) -> tuple[str, ...]:
        return (
            sys.executable,
            "-u",
            "-c",
            FAKE_PROXY_SOURCE,
            str(self.log_path),
            str(self.control_path),
            self.behavior,
        )

    @property
    def received(self) -> list[dict[str, Any]]:
        if not self.log_path.exists():
            return []
        return [
            json.loads(line)
            for line in self.log_path.read_text(encoding="utf-8").splitlines()
        ]

    @property
    def received_methods(self) -> list[str]:
        return [message["method"] for message in self.received]

    async def wait_for_methods(self, count: int) -> None:
        async with asyncio.timeout(2):
            while len(self.received_methods) < count:
                await asyncio.sleep(0.005)

    def command(self, command: str) -> None:
        with self.control_path.open("a", encoding="utf-8") as stream:
            stream.write(command + "\n")
            stream.flush()

    def emit_duplicate_response_id(self) -> None:
        self.command("duplicate")

    def emit_notification(self) -> None:
        self.command("notification")

    def emit_server_request(self) -> None:
        self.command("server_request")

    def emit_malformed_json(self) -> None:
        self.command("malformed")

    def emit_malformed_result(self) -> None:
        self.command("malformed_result")

    def emit_eof(self) -> None:
        self.command("eof")


@pytest.fixture
def fake_proxy(tmp_path: Path) -> FakeProxy:
    return FakeProxy(tmp_path / "received.jsonl", tmp_path / "control.txt")


@pytest_asyncio.fixture
async def connected_client(fake_proxy: FakeProxy):
    client = CodexAppServerClient(fake_proxy.argv, expected_schema_hash=SCHEMA_HASH)
    await client.start()
    await client.initialize()
    yield client
    await client.close()


async def test_initialize_precedes_initialized_and_requests_correlate(
    fake_proxy: FakeProxy,
) -> None:
    client = CodexAppServerClient(fake_proxy.argv, expected_schema_hash=SCHEMA_HASH)
    await client.start()
    try:
        initialized = await client.initialize()
        await fake_proxy.wait_for_methods(2)

        read_result, list_result = await asyncio.gather(
            client.read_thread(THREAD_ID),
            client.list_items(THREAD_ID, cursor="opaque-cursor", limit=25),
        )

        assert initialized["userAgent"] == "codex-cli 0.155.1"
        assert fake_proxy.received_methods[:2] == ["initialize", "initialized"]
        assert read_result["thread"]["id"] == THREAD_ID
        assert list_result["nextCursor"] == "list-result"
    finally:
        await client.close()


async def test_client_sends_only_stable_non_experimental_payloads(
    connected_client: CodexAppServerClient, fake_proxy: FakeProxy
) -> None:
    read_task = asyncio.create_task(connected_client.read_thread(THREAD_ID))
    await asyncio.sleep(0)
    await connected_client.list_items(THREAD_ID, cursor=None, limit=50)
    await read_task
    await connected_client.resume_thread(THREAD_ID)
    await connected_client.start_turn(THREAD_ID, "hello", "client-start")
    await connected_client.steer_turn(THREAD_ID, TURN_ID, "more", "client-steer")
    await fake_proxy.wait_for_methods(7)

    requests = {message["method"]: message for message in fake_proxy.received}
    assert requests["initialize"] == {
        "id": 1,
        "method": "initialize",
        "params": {
            "clientInfo": {
                "name": "ccgram-interface-bridge",
                "title": "CCGram Interface bridge",
                "version": "1",
            },
            "capabilities": {
                "experimentalApi": False,
                "requestAttestation": False,
            },
        },
    }
    assert requests["initialized"] == {"method": "initialized"}
    assert requests["thread/read"]["params"] == {"threadId": THREAD_ID}
    assert requests["thread/resume"]["params"] == {
        "threadId": THREAD_ID,
        "excludeTurns": True,
    }
    assert requests["thread/items/list"]["params"] == {
        "threadId": THREAD_ID,
        "cursor": None,
        "limit": 50,
        "sortDirection": "desc",
    }
    assert requests["turn/start"]["params"] == {
        "threadId": THREAD_ID,
        "clientUserMessageId": "client-start",
        "input": [{"type": "text", "text": "hello", "text_elements": []}],
    }
    assert requests["turn/steer"]["params"] == {
        "threadId": THREAD_ID,
        "expectedTurnId": TURN_ID,
        "clientUserMessageId": "client-steer",
        "input": [{"type": "text", "text": "more", "text_elements": []}],
    }


async def test_notifications_yields_decoded_buffered_events(
    connected_client: CodexAppServerClient, fake_proxy: FakeProxy
) -> None:
    fake_proxy.emit_notification()

    event = await anext(connected_client.notifications())

    assert isinstance(event, ItemCompleted)
    assert event.thread_id == THREAD_ID
    assert event.turn_id == TURN_ID


@pytest.mark.parametrize("control", ["duplicate", "server_request", "malformed"])
async def test_protocol_fault_pauses_future_requests(
    connected_client: CodexAppServerClient,
    fake_proxy: FakeProxy,
    control: str,
) -> None:
    fake_proxy.command(control)

    with pytest.raises(ProtocolFault):
        await connected_client.read_thread(THREAD_ID)
    with pytest.raises(ProtocolFault):
        await connected_client.resume_thread(THREAD_ID)


async def test_eof_pauses_client(
    connected_client: CodexAppServerClient, fake_proxy: FakeProxy
) -> None:
    fake_proxy.emit_eof()

    with pytest.raises(ProtocolFault):
        await connected_client.read_thread(THREAD_ID)


async def test_malformed_correlated_response_fails_its_waiter(
    connected_client: CodexAppServerClient, fake_proxy: FakeProxy
) -> None:
    request = asyncio.create_task(connected_client.read_thread(THREAD_ID))
    await asyncio.sleep(0)
    fake_proxy.emit_malformed_result()

    async with asyncio.timeout(1):
        with pytest.raises(ProtocolFault):
            await request


async def test_schema_hash_mismatch_refuses_to_start(fake_proxy: FakeProxy) -> None:
    client = CodexAppServerClient(fake_proxy.argv, expected_schema_hash="wrong")

    with pytest.raises(ProtocolFault):
        await client.start()

    assert not fake_proxy.log_path.exists()


async def test_close_gracefully_reaps_proxy(fake_proxy: FakeProxy) -> None:
    client = CodexAppServerClient(fake_proxy.argv, expected_schema_hash=SCHEMA_HASH)
    await client.start()
    await client.initialize()

    await client.close()
    await client.close()

    assert client.returncode == 0


@pytest.mark.parametrize(
    ("behavior", "operation"),
    [
        ("invalid_initialize", "initialize"),
        ("invalid_read", "read"),
        ("invalid_resume", "resume"),
        ("empty_start", "start"),
        ("empty_steer", "steer"),
    ],
)
async def test_method_specific_result_shapes_are_required(
    tmp_path: Path, behavior: str, operation: str
) -> None:
    proxy = FakeProxy(tmp_path / "received.jsonl", tmp_path / "control.txt", behavior)
    client = CodexAppServerClient(proxy.argv, expected_schema_hash=SCHEMA_HASH)
    await client.start()
    try:
        if operation == "initialize":
            with pytest.raises(ProtocolFault):
                await client.initialize()
        else:
            await client.initialize()
        if operation == "initialize":
            pass
        elif operation == "read":
            pending = asyncio.create_task(client.read_thread(THREAD_ID))
            await asyncio.sleep(0)
            with pytest.raises(ProtocolFault):
                await asyncio.gather(
                    pending,
                    client.list_items(THREAD_ID, cursor=None, limit=1),
                )
        elif operation == "resume":
            with pytest.raises(ProtocolFault):
                await client.resume_thread(THREAD_ID)
        elif operation == "start":
            with pytest.raises(ProtocolFault):
                await client.start_turn(THREAD_ID, "hello", "client-start")
        else:
            with pytest.raises(ProtocolFault):
                await client.steer_turn(THREAD_ID, TURN_ID, "hello", "client-steer")
    finally:
        await client.close()


@pytest.mark.parametrize(
    ("behavior", "expected"),
    [
        ("omit_both_cursors", {"data": []}),
        ("omit_next_cursor", {"data": [], "backwardsCursor": "back"}),
        ("omit_backwards_cursor", {"data": [], "nextCursor": "next"}),
    ],
)
async def test_item_page_accepts_independently_omitted_cursors(
    tmp_path: Path, behavior: str, expected: dict[str, Any]
) -> None:
    proxy = FakeProxy(tmp_path / "received.jsonl", tmp_path / "control.txt", behavior)
    client = CodexAppServerClient(proxy.argv, expected_schema_hash=SCHEMA_HASH)
    await client.start()
    try:
        await client.initialize()

        result = await client.list_items(THREAD_ID, cursor=None, limit=1)

        assert result == expected
        for omitted in {"nextCursor", "backwardsCursor"} - expected.keys():
            assert result.get(omitted) is None
    finally:
        await client.close()


async def test_item_page_rejects_non_entry_data(tmp_path: Path) -> None:
    proxy = FakeProxy(
        tmp_path / "received.jsonl", tmp_path / "control.txt", "scalar_page_entry"
    )
    client = CodexAppServerClient(proxy.argv, expected_schema_hash=SCHEMA_HASH)
    await client.start()
    try:
        await client.initialize()

        with pytest.raises(ProtocolFault):
            await client.list_items(THREAD_ID, cursor=None, limit=1)
    finally:
        await client.close()


async def test_item_page_uses_strict_thread_item_decoder(tmp_path: Path) -> None:
    proxy = FakeProxy(
        tmp_path / "received.jsonl", tmp_path / "control.txt", "invalid_page_item"
    )
    client = CodexAppServerClient(proxy.argv, expected_schema_hash=SCHEMA_HASH)
    await client.start()
    try:
        await client.initialize()

        with pytest.raises(ProtocolFault):
            await client.list_items(THREAD_ID, cursor=None, limit=1)
    finally:
        await client.close()


async def test_cancelled_request_consumes_exact_late_response(
    connected_client: CodexAppServerClient, fake_proxy: FakeProxy
) -> None:
    request = asyncio.create_task(connected_client.read_thread(THREAD_ID))
    await fake_proxy.wait_for_methods(3)
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request

    await connected_client.list_items(THREAD_ID, cursor=None, limit=1)
    await asyncio.sleep(0.05)

    resumed = await connected_client.resume_thread(THREAD_ID)
    assert resumed["thread"]["id"] == THREAD_ID


async def test_close_bounds_stuck_stdin_and_reaps_real_proxy(
    fake_proxy: FakeProxy, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = CodexAppServerClient(fake_proxy.argv, expected_schema_hash=SCHEMA_HASH)
    await client.start()
    await client.initialize()
    assert client._process is not None  # noqa: SLF001 - lifecycle white-box check
    assert client._process.stdin is not None  # noqa: SLF001

    async def never_closed() -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(client._process.stdin, "wait_closed", never_closed)
    monkeypatch.setattr(client_module, "_CLOSE_TIMEOUT_SECONDS", 0.05)

    async with asyncio.timeout(0.5):
        await client.close()

    assert client.returncode is not None
