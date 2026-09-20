"""Closed decoder for the stable Codex app-server 0.155.1 wire contract."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, NewType, TypeAlias, cast


ThreadId = NewType("ThreadId", str)
TurnId = NewType("TurnId", str)
ItemId = NewType("ItemId", str)

MessagePhase: TypeAlias = Literal["commentary", "final_answer"]
ThreadStatusType: TypeAlias = Literal["notLoaded", "idle", "systemError", "active"]
ThreadActiveFlag: TypeAlias = Literal["waitingOnApproval", "waitingOnUserInput"]
TurnStatus: TypeAlias = Literal["completed", "interrupted", "failed", "inProgress"]
TurnItemsView: TypeAlias = Literal["notLoaded", "summary", "full"]
ExcludedItemType: TypeAlias = Literal[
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
]


class ProtocolFault(RuntimeError):  # noqa: N818 - protocol contract name
    """The peer departed from the pinned protocol contract."""


@dataclass(frozen=True, slots=True)
class AgentMessageItem:
    """A stable v2 assistant message item."""

    id: ItemId
    text: str
    phase: MessagePhase | None
    memory_citation: Mapping[str, Any] | None = None
    delivery: Literal["async"] | None = None
    questions: tuple[Mapping[str, Any], ...] | None = None
    type: Literal["agentMessage"] = field(default="agentMessage", init=False)


@dataclass(frozen=True, slots=True)
class UserMessageItem:
    """A stable v2 user message item; origin is deliberately not inferred."""

    id: ItemId
    client_id: str | None
    content: tuple[Mapping[str, Any], ...]
    type: Literal["userMessage"] = field(default="userMessage", init=False)


@dataclass(frozen=True, slots=True)
class ExcludedThreadItem:
    """A known 0.155.1 item that is never eligible for bridge projection."""

    type: ExcludedItemType
    id: ItemId


ThreadItem: TypeAlias = AgentMessageItem | UserMessageItem | ExcludedThreadItem


@dataclass(frozen=True, slots=True)
class ThreadStatus:
    type: ThreadStatusType
    active_flags: tuple[ThreadActiveFlag, ...] = ()


@dataclass(frozen=True, slots=True)
class Turn:
    id: TurnId
    status: TurnStatus
    items: tuple[ThreadItem, ...]
    items_view: TurnItemsView
    error: Mapping[str, Any] | None
    started_at: int | None
    completed_at: int | None
    duration_ms: int | None


@dataclass(frozen=True, slots=True)
class ItemStarted:
    thread_id: ThreadId
    turn_id: TurnId
    item: ThreadItem
    started_at_ms: int
    method: Literal["item/started"] = field(default="item/started", init=False)


@dataclass(frozen=True, slots=True)
class ItemCompleted:
    thread_id: ThreadId
    turn_id: TurnId
    item: ThreadItem
    completed_at_ms: int
    method: Literal["item/completed"] = field(default="item/completed", init=False)


@dataclass(frozen=True, slots=True)
class ThreadStatusChanged:
    thread_id: ThreadId
    status: ThreadStatus
    method: Literal["thread/status/changed"] = field(
        default="thread/status/changed", init=False
    )


@dataclass(frozen=True, slots=True)
class TurnStarted:
    thread_id: ThreadId
    turn: Turn
    method: Literal["turn/started"] = field(default="turn/started", init=False)


@dataclass(frozen=True, slots=True)
class TurnCompleted:
    thread_id: ThreadId
    turn: Turn
    method: Literal["turn/completed"] = field(default="turn/completed", init=False)


@dataclass(frozen=True, slots=True)
class IgnoredNotification:
    """A pinned notification that the bridge buffers but never projects."""

    method: str
    params: Mapping[str, Any]


ServerNotification: TypeAlias = (
    ItemStarted
    | ItemCompleted
    | ThreadStatusChanged
    | TurnStarted
    | TurnCompleted
    | IgnoredNotification
)


_PHASES = frozenset({"commentary", "final_answer"})
_THREAD_STATUS_TYPES = frozenset({"notLoaded", "idle", "systemError", "active"})
_ACTIVE_FLAGS = frozenset({"waitingOnApproval", "waitingOnUserInput"})
_TURN_STATUSES = frozenset({"completed", "interrupted", "failed", "inProgress"})
_TURN_ITEM_VIEWS = frozenset({"notLoaded", "summary", "full"})
_EXCLUDED_ITEM_TYPES = frozenset(
    {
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
    }
)
_EXCLUDED_ITEM_SHAPES: Mapping[str, tuple[frozenset[str], frozenset[str]]] = {
    "hookPrompt": (frozenset({"type", "id", "fragments"}), frozenset()),
    "functionCallOutput": (
        frozenset({"type", "id", "name", "output"}),
        frozenset({"namespace"}),
    ),
    "plan": (frozenset({"type", "id", "text"}), frozenset()),
    "reasoning": (
        frozenset({"type", "id"}),
        frozenset({"summary", "content"}),
    ),
    "commandExecution": (
        frozenset({"type", "id", "command", "cwd", "status", "commandActions"}),
        frozenset(
            {
                "pluginId",
                "scriptPath",
                "processId",
                "source",
                "aggregatedOutput",
                "exitCode",
                "durationMs",
            }
        ),
    ),
    "fileChange": (
        frozenset({"type", "id", "changes", "status"}),
        frozenset(),
    ),
    "mcpToolCall": (
        frozenset({"type", "id", "server", "tool", "status", "arguments"}),
        frozenset(
            {
                "appContext",
                "mcpAppResourceUri",
                "pluginId",
                "readOnlyHint",
                "result",
                "error",
                "durationMs",
            }
        ),
    ),
    "dynamicToolCall": (
        frozenset({"type", "id", "tool", "arguments", "status"}),
        frozenset({"namespace", "contentItems", "success", "durationMs"}),
    ),
    "collabAgentToolCall": (
        frozenset(
            {
                "type",
                "id",
                "tool",
                "status",
                "senderThreadId",
                "receiverThreadIds",
                "agentsStates",
            }
        ),
        frozenset({"prompt", "model", "reasoningEffort"}),
    ),
    "subAgentActivity": (
        frozenset({"type", "id", "kind", "agentThreadId", "agentPath"}),
        frozenset(),
    ),
    "webSearch": (
        frozenset({"type", "id", "query"}),
        frozenset({"action", "results"}),
    ),
    "imageView": (frozenset({"type", "id", "path"}), frozenset()),
    "sleep": (frozenset({"type", "id", "durationMs"}), frozenset()),
    "imageGeneration": (
        frozenset({"type", "id", "status", "result"}),
        frozenset(
            {
                "revisedPrompt",
                "transparentBackground",
                "failure",
                "savedPath",
            }
        ),
    ),
    "enteredReviewMode": (
        frozenset({"type", "id", "review"}),
        frozenset(),
    ),
    "exitedReviewMode": (
        frozenset({"type", "id", "review"}),
        frozenset(),
    ),
    "contextCompaction": (frozenset({"type", "id"}), frozenset()),
}
_STRING_FIELDS = frozenset(
    {
        "name",
        "text",
        "command",
        "cwd",
        "server",
        "tool",
        "status",
        "senderThreadId",
        "kind",
        "agentThreadId",
        "agentPath",
        "query",
        "path",
        "result",
        "review",
    }
)
_NULLABLE_STRING_FIELDS = frozenset(
    {
        "namespace",
        "pluginId",
        "scriptPath",
        "processId",
        "source",
        "aggregatedOutput",
        "mcpAppResourceUri",
        "prompt",
        "model",
        "reasoningEffort",
        "revisedPrompt",
        "savedPath",
    }
)
_LIST_FIELDS = frozenset(
    {
        "fragments",
        "summary",
        "content",
        "commandActions",
        "changes",
        "receiverThreadIds",
    }
)
_NULLABLE_LIST_FIELDS = frozenset({"contentItems", "results"})
_NULLABLE_OBJECT_FIELDS = frozenset(
    {"appContext", "result", "error", "failure", "action"}
)
_NULLABLE_BOOL_FIELDS = frozenset({"readOnlyHint", "success", "transparentBackground"})
_NULLABLE_INTEGER_FIELDS = frozenset({"exitCode", "durationMs"})
_COMMAND_STATUSES = frozenset({"inProgress", "completed", "failed", "declined"})
_TOOL_STATUSES = frozenset({"inProgress", "completed", "failed"})
_COLLAB_STATUSES = frozenset({"inProgress", "completed", "failed", "interrupted"})
_COLLAB_TOOLS = frozenset(
    {
        "spawnAgent",
        "sendInput",
        "resumeAgent",
        "wait",
        "closeAgent",
        "sendMessage",
        "followupTask",
        "interruptAgent",
        "listAgents",
    }
)
_SUBAGENT_KINDS = frozenset({"started", "interacted", "interrupted", "completed"})
_COMMAND_SOURCES = frozenset(
    {"agent", "userShell", "unifiedExecStartup", "unifiedExecInteraction"}
)

# Stable 0.155.1 notifications that are not bridge delivery sources. Keeping an
# explicit set makes a newly introduced method a protocol fault until reviewed.
_IGNORED_NOTIFICATION_METHODS = frozenset(
    {
        "error",
        "thread/started",
        "thread/archived",
        "thread/deleted",
        "thread/unarchived",
        "thread/closed",
        "thread/reverted",
        "skills/changed",
        "thread/name/updated",
        "thread/attachment/updated",
        "thread/goal/updated",
        "thread/goal/cleared",
        "thread/tokenUsage/updated",
        "hook/started",
        "hook/completed",
        "turn/diff/updated",
        "turn/plan/updated",
        "item/autoApprovalReview/started",
        "item/autoApprovalReview/completed",
        "rawResponseItem/completed",
        "rawResponse/completed",
        "item/agentMessage/delta",
        "item/plan/delta",
        "command/exec/outputDelta",
        "item/commandExecution/outputDelta",
        "item/commandExecution/terminalInteraction",
        "item/fileChange/outputDelta",
        "item/fileChange/patchUpdated",
        "serverRequest/resolved",
        "item/mcpToolCall/progress",
        "mcpServer/oauthLogin/completed",
        "mcpServer/startupStatus/updated",
        "account/updated",
        "account/rateLimits/updated",
        "app/list/updated",
        "remoteControl/status/changed",
        "externalAgentConfig/import/progress",
        "externalAgentConfig/import/completed",
        "fs/changed",
        "item/reasoning/summaryTextDelta",
        "item/reasoning/textDelta",
        "item/reasoning/summaryPartAdded",
        "account/login/completed",
        "deprecationNotice",
        "configWarning",
        "model/rerouted",
    }
)


def _fault(reason: str) -> ProtocolFault:
    return ProtocolFault(reason)


def _object(value: object, *, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or not all(isinstance(key, str) for key in value):
        raise _fault(f"{name} must be an object")
    return cast("Mapping[str, Any]", value)


def _exact_keys(
    value: Mapping[str, Any],
    *,
    required: frozenset[str],
    optional: frozenset[str] = frozenset(),
    name: str,
) -> None:
    keys = frozenset(value)
    if not required <= keys or not keys <= required | optional:
        raise _fault(f"{name} has an invalid shape")


def _string(value: object, *, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise _fault(f"{name} must be a non-empty string")
    return value


def _schema_string(value: object, *, name: str) -> str:
    if not isinstance(value, str):
        raise _fault(f"{name} must be a string")
    return value


def _nullable_schema_string(value: object, *, name: str) -> str | None:
    if value is None:
        return None
    return _schema_string(value, name=name)


def _integer(value: object, *, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _fault(f"{name} must be an integer")
    return value


def _nullable_integer(value: object, *, name: str) -> int | None:
    if value is None:
        return None
    return _integer(value, name=name)


def _decode_user_input(value: object) -> Mapping[str, Any]:
    item = _object(value, name="user input")
    input_type = _string(item.get("type"), name="user input type")
    required_by_type = {
        "text": frozenset({"type", "text"}),
        "image": frozenset({"type", "url"}),
        "localImage": frozenset({"type", "path"}),
        "audio": frozenset({"type", "url"}),
        "localAudio": frozenset({"type", "path"}),
        "skill": frozenset({"type", "name", "path"}),
        "mention": frozenset({"type", "name", "path"}),
    }
    required = required_by_type.get(input_type)
    if required is None:
        raise _fault("unknown user input type")
    optional = {
        "text": frozenset({"text_elements"}),
        "image": frozenset({"detail"}),
        "localImage": frozenset({"detail"}),
    }.get(input_type, frozenset())
    _exact_keys(item, required=required, optional=optional, name="user input")
    for key in required - {"type", "text_elements"}:
        _schema_string(item[key], name=f"user input {key}")
    if input_type == "text" and "text_elements" in item:
        elements = item["text_elements"]
        if not isinstance(elements, list):
            raise _fault("text_elements must be a list")
    return item


def _decode_agent_message_item(
    item: Mapping[str, Any], item_id: ItemId
) -> AgentMessageItem:
    _exact_keys(
        item,
        required=frozenset({"type", "id", "text"}),
        optional=frozenset({"phase", "memoryCitation", "delivery", "questions"}),
        name="agent message item",
    )
    text = item["text"]
    if not isinstance(text, str):
        raise _fault("agent message text must be a string")
    phase = item.get("phase")
    if phase is not None and phase not in _PHASES:
        raise _fault("unknown agent message phase")
    memory_citation = item.get("memoryCitation")
    if memory_citation is not None:
        memory_citation = _object(memory_citation, name="memory citation")
    delivery = item.get("delivery")
    if delivery not in {None, "async"}:
        raise _fault("unknown agent message delivery")
    raw_questions = item.get("questions")
    questions: tuple[Mapping[str, Any], ...] | None = None
    if raw_questions is not None:
        if not isinstance(raw_questions, list):
            raise _fault("agent message questions must be a list or null")
        questions = tuple(
            _object(question, name="agent message question")
            for question in raw_questions
        )
    return AgentMessageItem(
        id=item_id,
        text=text,
        phase=cast("MessagePhase | None", phase),
        memory_citation=memory_citation,
        delivery=cast("Literal['async'] | None", delivery),
        questions=questions,
    )


def _decode_user_message_item(
    item: Mapping[str, Any], item_id: ItemId
) -> UserMessageItem:
    _exact_keys(
        item,
        required=frozenset({"type", "id", "content"}),
        optional=frozenset({"clientId"}),
        name="user message item",
    )
    client_id = _nullable_schema_string(
        item.get("clientId"), name="user message client id"
    )
    raw_content = item["content"]
    if not isinstance(raw_content, list):
        raise _fault("user message content must be a list")
    return UserMessageItem(
        id=item_id,
        client_id=client_id,
        content=tuple(_decode_user_input(part) for part in raw_content),
    )


def _validate_excluded_item(
    item: Mapping[str, Any], item_type: ExcludedItemType
) -> None:
    required, optional = _EXCLUDED_ITEM_SHAPES[item_type]
    _exact_keys(item, required=required, optional=optional, name=item_type)
    for key, value in item.items():
        if key in {"type", "id", "arguments"}:
            continue
        if _validate_special_excluded_field(item_type, key, value):
            continue
        _validate_common_excluded_field(item_type, key, value)
    _validate_excluded_enums(item, item_type)


def _validate_special_excluded_field(
    item_type: ExcludedItemType, key: str, value: object
) -> bool:
    if key == "output":
        if not isinstance(value, (str, list)):
            raise _fault("functionCallOutput output has an invalid shape")
        return True
    if key == "agentsStates":
        if not isinstance(value, Mapping):
            raise _fault("collabAgentToolCall agentsStates must be an object")
        return True
    if key != "result":
        return False
    if item_type == "imageGeneration":
        _schema_string(value, name="imageGeneration result")
    elif value is not None and not isinstance(value, Mapping):
        raise _fault("mcpToolCall result must be an object or null")
    return True


def _validate_common_excluded_field(
    item_type: ExcludedItemType, key: str, value: object
) -> None:
    if key in _STRING_FIELDS:
        _schema_string(value, name=f"{item_type} {key}")
    elif key in _NULLABLE_STRING_FIELDS:
        _nullable_schema_string(value, name=f"{item_type} {key}")
    elif key in _LIST_FIELDS and not isinstance(value, list):
        raise _fault(f"{item_type} {key} must be a list")
    elif (
        key in _NULLABLE_LIST_FIELDS
        and value is not None
        and not isinstance(value, list)
    ):
        raise _fault(f"{item_type} {key} must be a list or null")
    elif (
        key in _NULLABLE_OBJECT_FIELDS
        and value is not None
        and not isinstance(value, Mapping)
    ):
        raise _fault(f"{item_type} {key} must be an object or null")
    elif (
        key in _NULLABLE_BOOL_FIELDS
        and value is not None
        and not isinstance(value, bool)
    ):
        raise _fault(f"{item_type} {key} must be a boolean or null")
    elif key in _NULLABLE_INTEGER_FIELDS and value is not None:
        _integer(value, name=f"{item_type} {key}")


def _validate_excluded_enums(
    item: Mapping[str, Any], item_type: ExcludedItemType
) -> None:
    status = item.get("status")
    if (
        item_type in {"commandExecution", "fileChange"}
        and status not in _COMMAND_STATUSES
    ):
        raise _fault(f"unknown {item_type} status")
    if item_type in {"mcpToolCall", "dynamicToolCall"} and status not in _TOOL_STATUSES:
        raise _fault(f"unknown {item_type} status")
    if item_type == "collabAgentToolCall" and (
        status not in _COLLAB_STATUSES or item.get("tool") not in _COLLAB_TOOLS
    ):
        raise _fault("unknown collaboration item variant")
    if item_type == "subAgentActivity" and item.get("kind") not in _SUBAGENT_KINDS:
        raise _fault("unknown subagent activity kind")
    source = item.get("source")
    if (
        item_type == "commandExecution"
        and source is not None
        and source not in _COMMAND_SOURCES
    ):
        raise _fault("unknown command execution source")
    if item_type == "sleep":
        _integer(item["durationMs"], name="sleep durationMs")


def _decode_thread_item(value: object) -> ThreadItem:
    item = _object(value, name="thread item")
    item_type = _string(item.get("type"), name="thread item type")
    item_id = ItemId(_string(item.get("id"), name="thread item id"))

    if item_type == "agentMessage":
        return _decode_agent_message_item(item, item_id)
    if item_type == "userMessage":
        return _decode_user_message_item(item, item_id)

    if item_type in _EXCLUDED_ITEM_TYPES:
        excluded_type = cast("ExcludedItemType", item_type)
        _validate_excluded_item(item, excluded_type)
        return ExcludedThreadItem(type=excluded_type, id=item_id)
    raise _fault("unknown thread item type")


def _decode_thread_status(value: object) -> ThreadStatus:
    status = _object(value, name="thread status")
    status_type = _string(status.get("type"), name="thread status type")
    if status_type not in _THREAD_STATUS_TYPES:
        raise _fault("unknown thread status type")
    if status_type != "active":
        _exact_keys(
            status,
            required=frozenset({"type"}),
            name="thread status",
        )
        return ThreadStatus(type=cast("ThreadStatusType", status_type))

    _exact_keys(
        status,
        required=frozenset({"type", "activeFlags"}),
        name="active thread status",
    )
    raw_flags = status["activeFlags"]
    if not isinstance(raw_flags, list) or any(
        flag not in _ACTIVE_FLAGS for flag in raw_flags
    ):
        raise _fault("unknown active thread flag")
    return ThreadStatus(
        type="active",
        active_flags=tuple(cast("list[ThreadActiveFlag]", raw_flags)),
    )


def _decode_turn(value: object) -> Turn:
    turn = _object(value, name="turn")
    _exact_keys(
        turn,
        required=frozenset({"id", "items", "status"}),
        optional=frozenset(
            {"itemsView", "error", "startedAt", "completedAt", "durationMs"}
        ),
        name="turn",
    )
    status = turn["status"]
    if status not in _TURN_STATUSES:
        raise _fault("unknown turn status")
    raw_items = turn["items"]
    if not isinstance(raw_items, list):
        raise _fault("turn items must be a list")
    items_view = turn.get("itemsView", "full")
    if items_view not in _TURN_ITEM_VIEWS:
        raise _fault("unknown turn items view")
    error = turn.get("error")
    if error is not None:
        error = _object(error, name="turn error")
    return Turn(
        id=TurnId(_string(turn["id"], name="turn id")),
        status=cast("TurnStatus", status),
        items=tuple(_decode_thread_item(item) for item in raw_items),
        items_view=cast("TurnItemsView", items_view),
        error=error,
        started_at=_nullable_integer(turn.get("startedAt"), name="turn startedAt"),
        completed_at=_nullable_integer(
            turn.get("completedAt"), name="turn completedAt"
        ),
        duration_ms=_nullable_integer(turn.get("durationMs"), name="turn durationMs"),
    )


def _decode_item_notification(
    method: Literal["item/started", "item/completed"], params: Mapping[str, Any]
) -> ItemStarted | ItemCompleted:
    timestamp_key = "startedAtMs" if method == "item/started" else "completedAtMs"
    _exact_keys(
        params,
        required=frozenset({"threadId", "turnId", "item", timestamp_key}),
        name=method,
    )
    thread_id = ThreadId(_string(params["threadId"], name="thread id"))
    turn_id = TurnId(_string(params["turnId"], name="turn id"))
    item = _decode_thread_item(params["item"])
    timestamp = _integer(params[timestamp_key], name=timestamp_key)
    if method == "item/started":
        return ItemStarted(thread_id, turn_id, item, timestamp)
    return ItemCompleted(thread_id, turn_id, item, timestamp)


def decode_server_message(value: object) -> ServerNotification:
    """Decode one pinned, newline-delimited server notification.

    Responses are correlated by :class:`CodexAppServerClient`; this decoder is
    intentionally limited to notifications and rejects server requests.
    """

    envelope = _object(value, name="server message")
    if "jsonrpc" in envelope:
        raise _fault("jsonrpc is not part of the pinned wire")
    if "id" in envelope:
        raise _fault("server requests are unsupported")
    _exact_keys(
        envelope,
        required=frozenset({"method", "params"}),
        optional=frozenset({"emittedAtMs"}),
        name="notification envelope",
    )
    if "emittedAtMs" in envelope:
        _integer(envelope["emittedAtMs"], name="notification emittedAtMs")
    method = _string(envelope["method"], name="notification method")
    params = _object(envelope["params"], name="notification params")

    if method in {"item/started", "item/completed"}:
        return _decode_item_notification(
            cast("Literal['item/started', 'item/completed']", method), params
        )
    if method == "thread/status/changed":
        _exact_keys(
            params,
            required=frozenset({"threadId", "status"}),
            name=method,
        )
        return ThreadStatusChanged(
            thread_id=ThreadId(_string(params["threadId"], name="thread id")),
            status=_decode_thread_status(params["status"]),
        )
    if method in {"turn/started", "turn/completed"}:
        _exact_keys(
            params,
            required=frozenset({"threadId", "turn"}),
            name=method,
        )
        thread_id = ThreadId(_string(params["threadId"], name="thread id"))
        turn = _decode_turn(params["turn"])
        if method == "turn/started":
            return TurnStarted(thread_id=thread_id, turn=turn)
        return TurnCompleted(thread_id=thread_id, turn=turn)
    if method in _IGNORED_NOTIFICATION_METHODS:
        return IgnoredNotification(method=method, params=params)
    raise _fault("unknown notification method")
