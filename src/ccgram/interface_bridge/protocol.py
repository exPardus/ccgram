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
_UINT16_MAX = 65_535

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


def _nonnegative_integer(value: object, *, name: str) -> int:
    result = _integer(value, name=name)
    if result < 0:
        raise _fault(f"{name} must be nonnegative")
    return result


def _enum(value: object, allowed: frozenset[str], *, name: str) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise _fault(f"unknown {name}")
    return value


def _boolean(value: object, *, name: str) -> bool:
    if not isinstance(value, bool):
        raise _fault(f"{name} must be a boolean")
    return value


def _string_list(value: object, *, name: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise _fault(f"{name} must be a list of strings")
    return cast("list[str]", value)


def _validate_image_detail(value: object, *, name: str) -> None:
    if value is not None:
        _enum(value, frozenset({"auto", "low", "high", "original"}), name=name)


def _validate_text_element(value: object) -> None:
    element = _object(value, name="text element")
    _exact_keys(
        element,
        required=frozenset({"byteRange"}),
        optional=frozenset({"placeholder"}),
        name="text element",
    )
    byte_range = _object(element["byteRange"], name="text element byteRange")
    _exact_keys(
        byte_range,
        required=frozenset({"start", "end"}),
        name="text element byteRange",
    )
    _nonnegative_integer(byte_range["start"], name="text element byteRange start")
    _nonnegative_integer(byte_range["end"], name="text element byteRange end")
    if "placeholder" in element:
        _nullable_schema_string(element["placeholder"], name="text element placeholder")


def _validate_memory_citation(value: object) -> Mapping[str, Any]:
    citation = _object(value, name="memory citation")
    _exact_keys(
        citation,
        required=frozenset({"entries", "threadIds"}),
        name="memory citation",
    )
    entries = citation["entries"]
    if not isinstance(entries, list):
        raise _fault("memory citation entries must be a list")
    for raw_entry in entries:
        entry = _object(raw_entry, name="memory citation entry")
        _exact_keys(
            entry,
            required=frozenset({"path", "lineStart", "lineEnd", "note"}),
            name="memory citation entry",
        )
        _schema_string(entry["path"], name="memory citation entry path")
        _nonnegative_integer(entry["lineStart"], name="memory citation entry lineStart")
        _nonnegative_integer(entry["lineEnd"], name="memory citation entry lineEnd")
        _schema_string(entry["note"], name="memory citation entry note")
    _string_list(citation["threadIds"], name="memory citation threadIds")
    return citation


def _validate_async_question(value: object) -> Mapping[str, Any]:
    question = _object(value, name="agent message question")
    _exact_keys(
        question,
        required=frozenset({"title"}),
        optional=frozenset({"options"}),
        name="agent message question",
    )
    _schema_string(question["title"], name="agent message question title")
    if question.get("options") is not None:
        _string_list(question["options"], name="agent message question options")
    return question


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
        for element in elements:
            _validate_text_element(element)
    if input_type in {"image", "localImage"} and "detail" in item:
        _validate_image_detail(item["detail"], name="image detail")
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
    if phase is not None:
        phase = _enum(phase, _PHASES, name="agent message phase")
    memory_citation = item.get("memoryCitation")
    if memory_citation is not None:
        memory_citation = _validate_memory_citation(memory_citation)
    delivery = item.get("delivery")
    if delivery is not None:
        delivery = _enum(delivery, frozenset({"async"}), name="agent message delivery")
    raw_questions = item.get("questions")
    questions: tuple[Mapping[str, Any], ...] | None = None
    if raw_questions is not None:
        if not isinstance(raw_questions, list):
            raise _fault("agent message questions must be a list or null")
        questions = tuple(
            _validate_async_question(question) for question in raw_questions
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


def _validate_function_output_content(value: object) -> None:
    content = _object(value, name="function call output content")
    content_type = _schema_string(
        content.get("type"), name="function call output content type"
    )
    shapes = {
        "input_text": (frozenset({"type", "text"}), frozenset()),
        "input_image": (
            frozenset({"type", "image_url"}),
            frozenset({"detail"}),
        ),
        "input_audio": (frozenset({"type", "audio_url"}), frozenset()),
        "encrypted_content": (
            frozenset({"type", "encrypted_content"}),
            frozenset(),
        ),
    }
    shape = shapes.get(content_type)
    if shape is None:
        raise _fault("unknown function call output content type")
    _exact_keys(content, required=shape[0], optional=shape[1], name=content_type)
    string_key = {
        "input_text": "text",
        "input_image": "image_url",
        "input_audio": "audio_url",
        "encrypted_content": "encrypted_content",
    }[content_type]
    _schema_string(content[string_key], name=f"{content_type} {string_key}")
    if "detail" in content:
        _validate_image_detail(content["detail"], name="function output image detail")


def _validate_command_action(value: object) -> None:
    action = _object(value, name="command action")
    action_type = _schema_string(action.get("type"), name="command action type")
    shapes = {
        "read": (
            frozenset({"type", "command", "name", "path"}),
            frozenset(),
        ),
        "listFiles": (
            frozenset({"type", "command"}),
            frozenset({"path"}),
        ),
        "search": (
            frozenset({"type", "command"}),
            frozenset({"path", "query"}),
        ),
        "unknown": (frozenset({"type", "command"}), frozenset()),
    }
    shape = shapes.get(action_type)
    if shape is None:
        raise _fault("unknown command action type")
    _exact_keys(action, required=shape[0], optional=shape[1], name="command action")
    _schema_string(action["command"], name="command action command")
    if action_type == "read":
        _schema_string(action["name"], name="command action name")
        _schema_string(action["path"], name="command action path")
    for key in ("path", "query"):
        if key in action and action_type != "read":
            _nullable_schema_string(action[key], name=f"command action {key}")


def _validate_file_change(value: object) -> None:
    change = _object(value, name="file update change")
    _exact_keys(
        change,
        required=frozenset({"path", "kind", "diff"}),
        name="file update change",
    )
    _schema_string(change["path"], name="file update path")
    _schema_string(change["diff"], name="file update diff")
    kind = _object(change["kind"], name="file update kind")
    kind_type = _enum(
        kind.get("type"), frozenset({"add", "delete", "update"}), name="patch kind"
    )
    optional = frozenset({"move_path"}) if kind_type == "update" else frozenset()
    _exact_keys(
        kind,
        required=frozenset({"type"}),
        optional=optional,
        name="file update kind",
    )
    if "move_path" in kind:
        _nullable_schema_string(kind["move_path"], name="file update move_path")


def _validate_mcp_app_context(value: object) -> None:
    context = _object(value, name="MCP app context")
    _exact_keys(
        context,
        required=frozenset({"connectorId"}),
        optional=frozenset({"appName", "actionName", "resourceUri", "linkId"}),
        name="MCP app context",
    )
    _schema_string(context["connectorId"], name="MCP connectorId")
    for key in ("appName", "actionName", "resourceUri", "linkId"):
        if key in context:
            _nullable_schema_string(context[key], name=f"MCP app context {key}")


def _validate_mcp_result(value: object) -> None:
    result = _object(value, name="MCP tool result")
    _exact_keys(
        result,
        required=frozenset({"content"}),
        optional=frozenset({"_meta", "structuredContent"}),
        name="MCP tool result",
    )
    if not isinstance(result["content"], list):
        raise _fault("MCP tool result content must be a list")


def _validate_mcp_error(value: object) -> None:
    error = _object(value, name="MCP tool error")
    _exact_keys(error, required=frozenset({"message"}), name="MCP tool error")
    _schema_string(error["message"], name="MCP tool error message")


def _validate_dynamic_content(value: object) -> None:
    content = _object(value, name="dynamic tool content")
    content_type = _schema_string(content.get("type"), name="dynamic content type")
    value_key = {
        "inputText": "text",
        "inputImage": "imageUrl",
        "inputAudio": "audioUrl",
    }.get(content_type)
    if value_key is None:
        raise _fault("unknown dynamic content type")
    _exact_keys(
        content,
        required=frozenset({"type", value_key}),
        name="dynamic tool content",
    )
    _schema_string(content[value_key], name=f"dynamic content {value_key}")


def _validate_collab_states(value: object) -> None:
    states = _object(value, name="collaboration agent states")
    allowed = frozenset(
        {
            "pendingInit",
            "running",
            "interrupted",
            "completed",
            "errored",
            "shutdown",
            "notFound",
        }
    )
    for thread_id, raw_state in states.items():
        _schema_string(thread_id, name="collaboration agent id")
        state = _object(raw_state, name="collaboration agent state")
        _exact_keys(
            state,
            required=frozenset({"status"}),
            optional=frozenset({"message"}),
            name="collaboration agent state",
        )
        _enum(state["status"], allowed, name="collaboration agent status")
        if "message" in state:
            _nullable_schema_string(
                state["message"], name="collaboration agent message"
            )


def _validate_web_search_action(value: object) -> None:
    action = _object(value, name="web search action")
    action_type = _schema_string(action.get("type"), name="web search action type")
    optionals = {
        "search": frozenset({"query", "queries"}),
        "openPage": frozenset({"url"}),
        "findInPage": frozenset({"url", "pattern"}),
        "other": frozenset(),
    }
    optional = optionals.get(action_type)
    if optional is None:
        raise _fault("unknown web search action type")
    _exact_keys(
        action,
        required=frozenset({"type"}),
        optional=optional,
        name="web search action",
    )
    for key in ("query", "url", "pattern"):
        if key in action:
            _nullable_schema_string(action[key], name=f"web search action {key}")
    if action.get("queries") is not None:
        _string_list(action["queries"], name="web search action queries")


def _validate_image_failure(value: object) -> None:
    failure = _object(value, name="image generation failure")
    _exact_keys(
        failure,
        required=frozenset({"type", "limitId"}),
        optional=frozenset({"resetsAt"}),
        name="image generation failure",
    )
    _enum(
        failure["type"],
        frozenset({"usageLimitExceeded"}),
        name="image generation failure type",
    )
    _schema_string(failure["limitId"], name="image generation limitId")
    if "resetsAt" in failure:
        _nullable_integer(failure["resetsAt"], name="image generation resetsAt")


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
    _validate_excluded_nested(item, item_type)


def _validate_special_excluded_field(
    item_type: ExcludedItemType, key: str, value: object
) -> bool:
    if key == "output":
        if isinstance(value, list):
            for content in value:
                _validate_function_output_content(content)
        elif not isinstance(value, str):
            raise _fault("functionCallOutput output has an invalid shape")
        return True
    if key == "agentsStates":
        _validate_collab_states(value)
        return True
    if key != "result":
        return False
    if item_type == "imageGeneration":
        _schema_string(value, name="imageGeneration result")
    elif value is not None:
        _validate_mcp_result(value)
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
    if item_type in {"commandExecution", "fileChange"}:
        _enum(status, _COMMAND_STATUSES, name=f"{item_type} status")
    if item_type in {"mcpToolCall", "dynamicToolCall"}:
        _enum(status, _TOOL_STATUSES, name=f"{item_type} status")
    if item_type == "collabAgentToolCall":
        _enum(status, _COLLAB_STATUSES, name="collaboration status")
        _enum(item.get("tool"), _COLLAB_TOOLS, name="collaboration tool")
    if item_type == "subAgentActivity":
        _enum(item.get("kind"), _SUBAGENT_KINDS, name="subagent activity kind")
    source = item.get("source")
    if item_type == "commandExecution" and source is not None:
        _enum(source, _COMMAND_SOURCES, name="command execution source")
    if item_type == "sleep":
        _integer(item["durationMs"], name="sleep durationMs")


def _validate_excluded_nested(
    item: Mapping[str, Any], item_type: ExcludedItemType
) -> None:
    if item_type in {
        "hookPrompt",
        "reasoning",
        "commandExecution",
        "fileChange",
    }:
        _validate_excluded_nested_files(item, item_type)
    else:
        _validate_excluded_nested_tools(item, item_type)


def _validate_excluded_nested_files(
    item: Mapping[str, Any], item_type: ExcludedItemType
) -> None:
    if item_type == "hookPrompt":
        for raw_fragment in cast("list[object]", item["fragments"]):
            fragment = _object(raw_fragment, name="hook prompt fragment")
            _exact_keys(
                fragment,
                required=frozenset({"text", "hookRunId"}),
                name="hook prompt fragment",
            )
            _schema_string(fragment["text"], name="hook prompt fragment text")
            _schema_string(fragment["hookRunId"], name="hook prompt fragment hookRunId")
    elif item_type == "reasoning":
        for key in ("summary", "content"):
            if key in item:
                _string_list(item[key], name=f"reasoning {key}")
    elif item_type == "commandExecution":
        for action in cast("list[object]", item["commandActions"]):
            _validate_command_action(action)
    elif item_type == "fileChange":
        for change in cast("list[object]", item["changes"]):
            _validate_file_change(change)


def _validate_excluded_nested_tools(
    item: Mapping[str, Any], item_type: ExcludedItemType
) -> None:
    if item_type == "mcpToolCall":
        if item.get("appContext") is not None:
            _validate_mcp_app_context(item["appContext"])
        if item.get("error") is not None:
            _validate_mcp_error(item["error"])
    elif item_type == "dynamicToolCall" and item.get("contentItems") is not None:
        for content in cast("list[object]", item["contentItems"]):
            _validate_dynamic_content(content)
    elif item_type == "collabAgentToolCall":
        _string_list(item["receiverThreadIds"], name="receiver thread ids")
    elif item_type == "webSearch" and item.get("action") is not None:
        _validate_web_search_action(item["action"])
    elif item_type == "imageGeneration" and item.get("failure") is not None:
        _validate_image_failure(item["failure"])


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
    if not isinstance(raw_flags, list):
        raise _fault("active thread flags must be a list")
    for flag in raw_flags:
        _enum(flag, _ACTIVE_FLAGS, name="active thread flag")
    return ThreadStatus(
        type="active",
        active_flags=tuple(cast("list[ThreadActiveFlag]", raw_flags)),
    )


def decode_thread_status(value: object) -> ThreadStatus:
    """Decode the public status subobject from a validated thread snapshot."""
    return _decode_thread_status(value)


def _validate_codex_error_info(value: object) -> None:
    scalar_values = frozenset(
        {
            "contextWindowExceeded",
            "sessionBudgetExceeded",
            "usageLimitExceeded",
            "rateLimitExceeded",
            "serverOverloaded",
            "cyberPolicy",
            "misalignmentPolicyViolation",
            "internalServerError",
            "unauthorized",
            "badRequest",
            "threadRollbackFailed",
            "sandboxError",
            "other",
        }
    )
    if isinstance(value, str):
        _enum(value, scalar_values, name="Codex error info")
        return
    info = _object(value, name="Codex error info")
    _exact_keys(
        info,
        required=frozenset(info),
        name="Codex error info",
    )
    if len(info) != 1:
        raise _fault("Codex error info has an invalid shape")
    variant, raw_details = next(iter(info.items()))
    connection_variants = frozenset(
        {
            "httpConnectionFailed",
            "responseStreamConnectionFailed",
            "responseStreamDisconnected",
            "responseTooManyFailedAttempts",
        }
    )
    details = _object(raw_details, name="Codex error details")
    if variant in connection_variants:
        _exact_keys(
            details,
            required=frozenset(),
            optional=frozenset({"httpStatusCode"}),
            name="Codex connection error details",
        )
        status = details.get("httpStatusCode")
        if (
            status is not None
            and _nonnegative_integer(status, name="HTTP status code") > _UINT16_MAX
        ):
            raise _fault("HTTP status code is out of range")
        return
    if variant == "activeTurnNotSteerable":
        _exact_keys(
            details,
            required=frozenset({"turnKind"}),
            name="non-steerable turn details",
        )
        _enum(
            details["turnKind"],
            frozenset({"review", "compact"}),
            name="non-steerable turn kind",
        )
        return
    raise _fault("unknown Codex error info variant")


def _validate_turn_error(value: object) -> Mapping[str, Any]:
    error = _object(value, name="turn error")
    _exact_keys(
        error,
        required=frozenset({"message"}),
        optional=frozenset({"additionalDetails", "codexErrorInfo", "misalignment"}),
        name="turn error",
    )
    _schema_string(error["message"], name="turn error message")
    if "additionalDetails" in error:
        _nullable_schema_string(
            error["additionalDetails"], name="turn error additionalDetails"
        )
    if error.get("codexErrorInfo") is not None:
        _validate_codex_error_info(error["codexErrorInfo"])
    if error.get("misalignment") is not None:
        details = _object(error["misalignment"], name="misalignment details")
        _exact_keys(
            details,
            required=frozenset(),
            optional=frozenset({"detailedExplanation", "errorType", "steer"}),
            name="misalignment details",
        )
        for key in ("detailedExplanation", "errorType"):
            if key in details:
                _nullable_schema_string(details[key], name=f"misalignment {key}")
        if details.get("steer") is not None:
            steer = _object(details["steer"], name="misalignment steer")
            _exact_keys(
                steer,
                required=frozenset({"message"}),
                name="misalignment steer",
            )
            _schema_string(steer["message"], name="misalignment steer message")
    return error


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
    status = _enum(turn["status"], _TURN_STATUSES, name="turn status")
    raw_items = turn["items"]
    if not isinstance(raw_items, list):
        raise _fault("turn items must be a list")
    items_view = _enum(
        turn.get("itemsView", "full"), _TURN_ITEM_VIEWS, name="turn items view"
    )
    error = turn.get("error")
    if error is not None:
        error = _validate_turn_error(error)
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


def decode_thread_item(value: object) -> ThreadItem:
    """Decode a pinned ThreadItem from a response or notification."""

    return _decode_thread_item(value)


def decode_turn(value: object) -> Turn:
    """Decode a pinned Turn from a response or notification."""

    return _decode_turn(value)


def _validate_session_source(value: object) -> None:
    if isinstance(value, str):
        _enum(
            value,
            frozenset({"cli", "vscode", "exec", "appServer", "unknown"}),
            name="session source",
        )
        return
    source = _object(value, name="session source")
    if frozenset(source) == {"custom"}:
        _schema_string(source["custom"], name="custom session source")
        return
    if frozenset(source) != {"subAgent"}:
        raise _fault("session source has an invalid shape")
    subagent = source["subAgent"]
    if isinstance(subagent, str):
        _enum(
            subagent,
            frozenset({"review", "compact", "memory_consolidation"}),
            name="subagent source",
        )
        return
    subagent_source = _object(subagent, name="subagent source")
    if frozenset(subagent_source) == {"other"}:
        _schema_string(subagent_source["other"], name="other subagent source")
        return
    if frozenset(subagent_source) != {"thread_spawn"}:
        raise _fault("subagent source has an invalid shape")
    spawn = _object(subagent_source["thread_spawn"], name="thread spawn source")
    _exact_keys(
        spawn,
        required=frozenset({"depth", "parent_thread_id"}),
        optional=frozenset({"agent_nickname", "agent_path", "agent_role"}),
        name="thread spawn source",
    )
    _integer(spawn["depth"], name="thread spawn depth")
    _schema_string(spawn["parent_thread_id"], name="parent thread id")
    for key in ("agent_nickname", "agent_path", "agent_role"):
        if key in spawn:
            _nullable_schema_string(spawn[key], name=f"thread spawn {key}")


def validate_thread(value: object, *, expected_id: str) -> Mapping[str, Any]:
    """Validate the complete stable Thread response shape."""

    thread = _object(value, name="thread")
    required = frozenset(
        {
            "cliVersion",
            "createdAt",
            "cwd",
            "ephemeral",
            "id",
            "modelProvider",
            "preview",
            "projectId",
            "sessionId",
            "source",
            "status",
            "turns",
            "updatedAt",
        }
    )
    optional = frozenset(
        {
            "agentNickname",
            "agentRole",
            "forkedFromId",
            "gitInfo",
            "historyMode",
            "model",
            "name",
            "originator",
            "parentThreadId",
            "path",
            "reasoningEffort",
            "recencyAt",
            "section",
            "sectionEnteredAt",
            "threadSource",
        }
    )
    _exact_keys(thread, required=required, optional=optional, name="thread")
    if _schema_string(thread["id"], name="thread id") != expected_id:
        raise _fault("thread response identity mismatch")
    for key in ("cliVersion", "cwd", "modelProvider", "preview", "sessionId"):
        _schema_string(thread[key], name=f"thread {key}")
    for key in ("createdAt", "updatedAt"):
        _integer(thread[key], name=f"thread {key}")
    _boolean(thread["ephemeral"], name="thread ephemeral")
    _nullable_schema_string(thread["projectId"], name="thread projectId")
    _validate_session_source(thread["source"])
    _decode_thread_status(thread["status"])
    turns = thread["turns"]
    if not isinstance(turns, list):
        raise _fault("thread turns must be a list")
    for turn in turns:
        _decode_turn(turn)
    _validate_thread_optional_fields(thread)
    return thread


def _validate_thread_optional_fields(thread: Mapping[str, Any]) -> None:
    for key in (
        "agentNickname",
        "agentRole",
        "forkedFromId",
        "model",
        "name",
        "originator",
        "parentThreadId",
        "path",
        "threadSource",
    ):
        if key in thread:
            _nullable_schema_string(thread[key], name=f"thread {key}")
    for key in ("recencyAt", "sectionEnteredAt"):
        if key in thread:
            _nullable_integer(thread[key], name=f"thread {key}")
    if "reasoningEffort" in thread and thread["reasoningEffort"] is not None:
        _string(thread["reasoningEffort"], name="thread reasoningEffort")
    if "historyMode" in thread:
        _enum(
            thread["historyMode"],
            frozenset({"legacy", "paginated"}),
            name="thread history mode",
        )
    if thread.get("gitInfo") is not None:
        git = _object(thread["gitInfo"], name="thread gitInfo")
        _exact_keys(
            git,
            required=frozenset(),
            optional=frozenset({"sha", "branch", "originUrl"}),
            name="thread gitInfo",
        )
        for key in git:
            _nullable_schema_string(git[key], name=f"thread gitInfo {key}")
    if thread.get("section") is not None:
        _validate_thread_section(thread["section"])


def _validate_thread_section(value: object) -> None:
    section = _object(value, name="thread section")
    _exact_keys(
        section,
        required=frozenset({"id", "name"}),
        optional=frozenset({"appearance"}),
        name="thread section",
    )
    _schema_string(section["id"], name="thread section id")
    _schema_string(section["name"], name="thread section name")
    if section.get("appearance") is None:
        return
    appearance = _object(section["appearance"], name="section appearance")
    _exact_keys(
        appearance,
        required=frozenset(),
        optional=frozenset({"color", "icon"}),
        name="section appearance",
    )
    for key in appearance:
        _nullable_schema_string(appearance[key], name=f"section appearance {key}")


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
