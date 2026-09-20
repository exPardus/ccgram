from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from ccgram.interface_bridge.protocol import (
    AgentMessageItem,
    ExcludedThreadItem,
    ItemCompleted,
    ProtocolFault,
    ThreadStatusChanged,
    TurnStarted,
    UserMessageItem,
    decode_server_message,
)


FIXTURE_DIR = Path(__file__).parents[2] / "fixtures" / "codex_app_server_0_155_1"
CONTRACT = json.loads((FIXTURE_DIR / "contract.json").read_text())


def item_completed_fixture(*, phase: str = "commentary") -> dict[str, Any]:
    return {
        "method": "item/completed",
        "params": {
            "threadId": "0199455f-e4cb-7000-8000-000000000001",
            "turnId": "0199455f-e4cb-7000-8000-000000000002",
            "item": {
                "type": "agentMessage",
                "id": "0199455f-e4cb-7000-8000-000000000003",
                "text": "visible fixture",
                "phase": phase,
                "memoryCitation": None,
                "delivery": None,
                "questions": None,
            },
            "completedAtMs": 1_758_000_000_000,
        },
    }


def user_item_completed_fixture() -> dict[str, Any]:
    return {
        "method": "item/completed",
        "params": {
            "threadId": "0199455f-e4cb-7000-8000-000000000001",
            "turnId": "0199455f-e4cb-7000-8000-000000000002",
            "item": {
                "type": "userMessage",
                "id": "0199455f-e4cb-7000-8000-000000000004",
                "clientId": "opaque-client-id",
                "content": [
                    {
                        "type": "text",
                        "text": "input fixture",
                        "text_elements": [],
                    }
                ],
            },
            "completedAtMs": 1_758_000_000_001,
        },
    }


def excluded_item_fixture(item_type: str) -> dict[str, Any]:
    common = {
        "type": item_type,
        "id": "0199455f-e4cb-7000-8000-000000000005",
    }
    fields: dict[str, dict[str, Any]] = {
        "hookPrompt": {"fragments": []},
        "functionCallOutput": {"name": "tool", "output": ""},
        "plan": {"text": ""},
        "reasoning": {},
        "commandExecution": {
            "command": "true",
            "cwd": "/tmp",
            "status": "completed",
            "commandActions": [],
        },
        "fileChange": {"changes": [], "status": "completed"},
        "mcpToolCall": {
            "server": "fixture",
            "tool": "fixture",
            "status": "completed",
            "arguments": {},
        },
        "dynamicToolCall": {
            "tool": "fixture",
            "arguments": {},
            "status": "completed",
        },
        "collabAgentToolCall": {
            "tool": "spawnAgent",
            "status": "completed",
            "senderThreadId": "sender",
            "receiverThreadIds": [],
            "agentsStates": {},
        },
        "subAgentActivity": {
            "kind": "completed",
            "agentThreadId": "agent",
            "agentPath": "agent-path",
        },
        "webSearch": {"query": "fixture"},
        "imageView": {"path": "/tmp/image.png"},
        "sleep": {"durationMs": 1},
        "imageGeneration": {"status": "completed", "result": "fixture"},
        "enteredReviewMode": {"review": "fixture"},
        "exitedReviewMode": {"review": "fixture"},
        "contextCompaction": {},
    }
    return {**common, **fields[item_type]}


def mutated_fixture(mutation: str) -> dict[str, Any]:
    value = item_completed_fixture()
    if mutation == "unknown_item":
        value["params"]["item"]["type"] = "futureItem"
    elif mutation == "unknown_phase":
        value["params"]["item"]["phase"] = "analysis"
    elif mutation == "server_request":
        value["id"] = 41
    else:  # pragma: no cover - protects the test helper itself
        raise AssertionError(f"unknown fixture mutation: {mutation}")
    return value


@pytest.mark.parametrize("phase", ["commentary", "final_answer"])
def test_decodes_completed_agent_message_for_exact_schema(phase: str) -> None:
    decoded = decode_server_message(item_completed_fixture(phase=phase))

    assert isinstance(decoded, ItemCompleted)
    assert isinstance(decoded.item, AgentMessageItem)
    assert decoded.item.type == "agentMessage"
    assert decoded.item.phase == phase
    assert decoded.thread_id == "0199455f-e4cb-7000-8000-000000000001"
    assert decoded.turn_id == "0199455f-e4cb-7000-8000-000000000002"


def test_decodes_user_message_without_treating_it_as_agent_output() -> None:
    decoded = decode_server_message(user_item_completed_fixture())

    assert isinstance(decoded, ItemCompleted)
    assert isinstance(decoded.item, UserMessageItem)
    assert decoded.item.type == "userMessage"
    assert decoded.item.client_id == "opaque-client-id"


def test_schema_optional_message_fields_default_to_none() -> None:
    value = item_completed_fixture()
    value["params"]["item"] = {
        "type": "agentMessage",
        "id": "0199455f-e4cb-7000-8000-000000000003",
        "text": "visible fixture",
    }

    decoded = decode_server_message(value)

    assert isinstance(decoded, ItemCompleted)
    assert isinstance(decoded.item, AgentMessageItem)
    assert decoded.item.phase is None
    assert decoded.item.memory_citation is None


def test_schema_optional_user_fields_default_to_none() -> None:
    value = user_item_completed_fixture()
    item = value["params"]["item"]
    del item["clientId"]
    del item["content"][0]["text_elements"]

    decoded = decode_server_message(value)

    assert isinstance(decoded, ItemCompleted)
    assert isinstance(decoded.item, UserMessageItem)
    assert decoded.item.client_id is None


def test_schema_empty_user_strings_decode_before_projector_policy() -> None:
    value = user_item_completed_fixture()
    value["params"]["item"]["clientId"] = ""
    value["params"]["item"]["content"][0]["text"] = ""

    decoded = decode_server_message(value)

    assert isinstance(decoded, ItemCompleted)
    assert isinstance(decoded.item, UserMessageItem)
    assert decoded.item.client_id == ""
    assert decoded.item.content[0]["text"] == ""


def test_minimal_turn_defaults_optional_fields_from_stable_schema() -> None:
    decoded = decode_server_message(
        {
            "method": "turn/started",
            "params": {
                "threadId": "0199455f-e4cb-7000-8000-000000000001",
                "turn": {
                    "id": "0199455f-e4cb-7000-8000-000000000002",
                    "items": [],
                    "status": "inProgress",
                },
            },
            "emittedAtMs": 1_758_000_000_002,
        }
    )

    assert isinstance(decoded, TurnStarted)
    assert decoded.turn.items_view == "full"
    assert decoded.turn.error is None
    assert decoded.turn.started_at is None
    assert decoded.turn.completed_at is None
    assert decoded.turn.duration_ms is None


@pytest.mark.parametrize(
    "item_type",
    [
        item
        for item in CONTRACT["thread_item_types"]
        if item not in {"agentMessage", "userMessage"}
    ],
)
def test_decodes_every_pinned_nonprojected_item_as_excluded(item_type: str) -> None:
    value = item_completed_fixture()
    value["params"]["item"] = excluded_item_fixture(item_type)

    decoded = decode_server_message(value)

    assert isinstance(decoded, ItemCompleted)
    assert isinstance(decoded.item, ExcludedThreadItem)
    assert decoded.item.type == item_type


@pytest.mark.parametrize(
    "item_type",
    [
        item
        for item in CONTRACT["thread_item_types"]
        if item not in {"agentMessage", "userMessage"}
    ],
)
def test_pinned_nonprojected_items_still_require_exact_shapes(item_type: str) -> None:
    value = item_completed_fixture()
    item = excluded_item_fixture(item_type)
    removable = next((key for key in item if key not in {"type", "id"}), None)
    if removable is None:
        item["futureField"] = True
    else:
        del item[removable]
    value["params"]["item"] = item

    with pytest.raises(ProtocolFault):
        decode_server_message(value)


@pytest.mark.parametrize(
    ("status", "active_flags"),
    [
        ("notLoaded", ()),
        ("idle", ()),
        ("systemError", ()),
        ("active", ("waitingOnApproval", "waitingOnUserInput")),
    ],
)
def test_decodes_only_pinned_thread_statuses(
    status: str, active_flags: tuple[str, ...]
) -> None:
    raw_status: dict[str, Any] = {"type": status}
    if status == "active":
        raw_status["activeFlags"] = list(active_flags)
    decoded = decode_server_message(
        {
            "method": "thread/status/changed",
            "params": {
                "threadId": "0199455f-e4cb-7000-8000-000000000001",
                "status": raw_status,
            },
        }
    )

    assert isinstance(decoded, ThreadStatusChanged)
    assert decoded.status.type == status
    assert decoded.status.active_flags == active_flags


@pytest.mark.parametrize(
    "mutation", ["unknown_item", "unknown_phase", "server_request"]
)
def test_unknown_protocol_input_is_a_fault(mutation: str) -> None:
    with pytest.raises(ProtocolFault):
        decode_server_message(mutated_fixture(mutation))


@pytest.mark.parametrize("phase", [{}, []])
def test_non_scalar_agent_phase_is_a_protocol_fault(phase: object) -> None:
    value = item_completed_fixture()
    value["params"]["item"]["phase"] = phase

    with pytest.raises(ProtocolFault):
        decode_server_message(value)


@pytest.mark.parametrize("detail", ["medium", {}, []])
def test_invalid_image_detail_is_a_protocol_fault(detail: object) -> None:
    value = user_item_completed_fixture()
    value["params"]["item"]["content"] = [
        {"type": "image", "url": "data:image/png;base64,AA==", "detail": detail}
    ]

    with pytest.raises(ProtocolFault):
        decode_server_message(value)


@pytest.mark.parametrize(
    "questions",
    [
        [{}],
        [{"title": "Choose", "options": [1]}],
        [{"title": "Choose", "future": True}],
    ],
)
def test_invalid_async_questions_are_protocol_faults(questions: object) -> None:
    value = item_completed_fixture()
    value["params"]["item"]["questions"] = questions

    with pytest.raises(ProtocolFault):
        decode_server_message(value)


@pytest.mark.parametrize(
    ("field", "invalid"),
    [
        (
            "memoryCitation",
            {"entries": [{"path": "x", "lineStart": 1}], "threadIds": []},
        ),
        ("memoryCitation", {"entries": [], "threadIds": [1]}),
    ],
)
def test_invalid_memory_citations_are_protocol_faults(
    field: str, invalid: object
) -> None:
    value = item_completed_fixture()
    value["params"]["item"][field] = invalid

    with pytest.raises(ProtocolFault):
        decode_server_message(value)


@pytest.mark.parametrize(
    "element",
    [
        {},
        {"byteRange": {"start": -1, "end": 1}},
        {"byteRange": {"start": 0, "end": 1}, "placeholder": 1},
    ],
)
def test_invalid_text_elements_are_protocol_faults(element: object) -> None:
    value = user_item_completed_fixture()
    value["params"]["item"]["content"][0]["text_elements"] = [element]

    with pytest.raises(ProtocolFault):
        decode_server_message(value)


def test_decodes_valid_nested_message_shapes() -> None:
    agent = item_completed_fixture()
    agent["params"]["item"]["memoryCitation"] = {
        "entries": [
            {"path": "memory.md", "lineStart": 1, "lineEnd": 2, "note": "used"}
        ],
        "threadIds": ["source-thread"],
    }
    agent["params"]["item"]["questions"] = [
        {"title": "Choose", "options": ["one", "two"]}
    ]
    user = user_item_completed_fixture()
    user["params"]["item"]["content"] = [
        {
            "type": "text",
            "text": "@file",
            "text_elements": [
                {
                    "byteRange": {"start": 0, "end": 5},
                    "placeholder": "file",
                }
            ],
        },
        {"type": "image", "url": "data:image/png;base64,AA==", "detail": "high"},
    ]

    assert isinstance(decode_server_message(agent), ItemCompleted)
    assert isinstance(decode_server_message(user), ItemCompleted)


@pytest.mark.parametrize(
    ("item_type", "nested"),
    [
        ("hookPrompt", {"fragments": [{"text": "hook", "hookRunId": "run"}]}),
        (
            "functionCallOutput",
            {
                "output": [
                    {
                        "type": "input_image",
                        "image_url": "data:image/png;base64,AA==",
                        "detail": "original",
                    }
                ]
            },
        ),
        (
            "commandExecution",
            {
                "commandActions": [
                    {"type": "read", "command": "cat x", "name": "x", "path": "x"}
                ]
            },
        ),
        (
            "fileChange",
            {
                "changes": [
                    {
                        "path": "x",
                        "diff": "",
                        "kind": {"type": "update", "move_path": None},
                    }
                ]
            },
        ),
        (
            "mcpToolCall",
            {
                "appContext": {"connectorId": "connector", "appName": None},
                "result": {"content": [], "structuredContent": {"opaque": True}},
                "error": {"message": "none"},
            },
        ),
        (
            "dynamicToolCall",
            {"contentItems": [{"type": "inputImage", "imageUrl": "data:x"}]},
        ),
        (
            "collabAgentToolCall",
            {"agentsStates": {"agent": {"status": "running", "message": None}}},
        ),
        (
            "webSearch",
            {"action": {"type": "search", "queries": ["one"], "query": None}},
        ),
        (
            "imageGeneration",
            {
                "failure": {
                    "type": "usageLimitExceeded",
                    "limitId": "images",
                    "resetsAt": None,
                }
            },
        ),
    ],
)
def test_decodes_valid_known_excluded_nested_variants(
    item_type: str, nested: dict[str, Any]
) -> None:
    value = item_completed_fixture()
    item = excluded_item_fixture(item_type)
    item.update(nested)
    value["params"]["item"] = item

    decoded = decode_server_message(value)

    assert isinstance(decoded, ItemCompleted)
    assert isinstance(decoded.item, ExcludedThreadItem)


@pytest.mark.parametrize("invalid_status", [{}, []])
def test_non_scalar_turn_status_is_a_protocol_fault(invalid_status: object) -> None:
    value = {
        "method": "turn/started",
        "params": {
            "threadId": "thread",
            "turn": {"id": "turn", "items": [], "status": invalid_status},
        },
    }

    with pytest.raises(ProtocolFault):
        decode_server_message(value)


@pytest.mark.parametrize(
    ("item_type", "field", "invalid"),
    [
        ("hookPrompt", "fragments", [{}]),
        (
            "functionCallOutput",
            "output",
            [{"type": "input_image", "image_url": "x", "detail": "medium"}],
        ),
        ("commandExecution", "commandActions", [{"type": "read"}]),
        (
            "fileChange",
            "changes",
            [{"path": "x", "diff": "", "kind": {"type": "future"}}],
        ),
        ("mcpToolCall", "result", {"content": "bad"}),
        ("dynamicToolCall", "contentItems", [{"type": "inputImage"}]),
        ("collabAgentToolCall", "agentsStates", {"agent": {"status": "future"}}),
        ("webSearch", "action", {"type": "openPage", "url": 1}),
        ("imageGeneration", "failure", {"type": "usageLimitExceeded"}),
    ],
)
def test_known_excluded_items_validate_nested_variants(
    item_type: str, field: str, invalid: object
) -> None:
    value = item_completed_fixture()
    item = excluded_item_fixture(item_type)
    item[field] = invalid
    value["params"]["item"] = item

    with pytest.raises(ProtocolFault):
        decode_server_message(value)


@pytest.mark.parametrize(
    "value",
    [
        {"jsonrpc": "2.0", **item_completed_fixture()},
        {"method": "future/notification", "params": {}},
        {"method": "item/completed", "params": {}},
        {**item_completed_fixture(), "emittedAtMs": "later"},
        ["item/completed"],
    ],
)
def test_malformed_or_drifted_envelopes_are_faults(value: object) -> None:
    with pytest.raises(ProtocolFault):
        decode_server_message(value)


def test_contract_fixture_is_the_reviewed_stable_schema() -> None:
    assert CONTRACT == {
        "codex_version": "0.155.1",
        "generated_schema_manifest_sha256": (
            "0e8d8c9d679fee54544f595d779e37156ad413e3f253404412a9752cdec6e44a"
        ),
        "v2_bundle_sha256": (
            "f0402dc8ce8d278108f1e68e9d46ec7e59ddd9d153f5e70668d84d56f258dda3"
        ),
        "wire_has_jsonrpc_member": False,
        "message_phases": ["commentary", "final_answer"],
        "thread_status_types": ["notLoaded", "idle", "systemError", "active"],
        "thread_item_types": [
            "userMessage",
            "hookPrompt",
            "agentMessage",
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
        ],
        "request_methods": [
            "initialize",
            "thread/read",
            "thread/resume",
            "thread/items/list",
            "turn/start",
            "turn/steer",
        ],
    }
