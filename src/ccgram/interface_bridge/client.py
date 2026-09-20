"""Async owner for one newline-framed Codex app-server proxy process."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

from .protocol import (
    ProtocolFault,
    ServerNotification,
    decode_server_message,
    decode_thread_item,
    decode_turn,
    validate_thread,
)


CODEX_APP_SERVER_0_155_1_SCHEMA_HASH = (
    "0e8d8c9d679fee54544f595d779e37156ad413e3f253404412a9752cdec6e44a"
)
_MAX_FRAME_BYTES = 8 * 1024 * 1024
_CLOSE_TIMEOUT_SECONDS = 2.0
_CLOSED = object()


@dataclass(slots=True)
class _PendingRequest:
    method: str
    future: asyncio.Future[Mapping[str, Any]]
    expected_id: str | None = None
    cancelled: bool = False


class CodexRequestError(RuntimeError):
    """A correlated app-server request returned a JSON-RPC error object."""

    def __init__(self, code: int, *, data: object = None) -> None:
        super().__init__(f"app-server request failed with code {code}")
        self.code = code
        self.data = data


class CodexAppServerClient:
    """Own a proxy subprocess and correlate its stable 0.155.1 messages."""

    def __init__(self, proxy_argv: Sequence[str], expected_schema_hash: str) -> None:
        self._proxy_argv = tuple(proxy_argv)
        self._expected_schema_hash = expected_schema_hash
        self._process: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._pending: dict[int, _PendingRequest] = {}
        self._seen_response_ids: set[int] = set()
        self._notifications: asyncio.Queue[
            ServerNotification | ProtocolFault | object
        ] = asyncio.Queue()
        self._write_lock = asyncio.Lock()
        self._next_request_id = 1
        self._fault: ProtocolFault | None = None
        self._initialized = False
        self._closing = False
        self._close_task: asyncio.Task[None] | None = None

    @property
    def returncode(self) -> int | None:
        """The proxy exit code, when it has exited."""

        return None if self._process is None else self._process.returncode

    async def start(self) -> None:
        """Start the owned proxy after verifying the reviewed schema pin."""

        if self._expected_schema_hash != CODEX_APP_SERVER_0_155_1_SCHEMA_HASH:
            raise ProtocolFault("unexpected Codex app-server schema hash")
        if not self._proxy_argv or any(
            not isinstance(part, str) or not part for part in self._proxy_argv
        ):
            raise ProtocolFault("proxy argv is invalid")
        if self._process is not None:
            raise ProtocolFault("client is already started")
        try:
            self._process = await asyncio.create_subprocess_exec(
                *self._proxy_argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=_MAX_FRAME_BYTES,
            )
        except (OSError, ValueError) as exc:
            raise ProtocolFault("proxy failed to start") from exc
        self._reader_task = asyncio.create_task(
            self._read_stdout(), name="codex-app-server-reader"
        )
        self._stderr_task = asyncio.create_task(
            self._drain_stderr(), name="codex-app-server-stderr"
        )

    async def initialize(self) -> Mapping[str, Any]:
        """Perform the required initialize/initialized handshake in order."""

        if self._initialized:
            raise ProtocolFault("client is already initialized")
        result = await self._request(
            "initialize",
            {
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
            require_initialized=False,
        )
        await self._notify("initialized")
        self._initialized = True
        return result

    async def read_thread(self, thread_id: str) -> Mapping[str, Any]:
        """Read metadata for exactly one thread, without loading all turns."""

        thread_id = self._identifier(thread_id, "thread id")
        return await self._request(
            "thread/read", {"threadId": thread_id}, expected_id=thread_id
        )

    async def resume_thread(self, thread_id: str) -> Mapping[str, Any]:
        """Resume one thread and establish event delivery on this connection."""

        thread_id = self._identifier(thread_id, "thread id")
        result = await self._request(
            "thread/resume",
            {"threadId": thread_id, "excludeTurns": True},
            expected_id=thread_id,
        )
        return result

    async def list_items(
        self, thread_id: str, cursor: str | None, limit: int
    ) -> Mapping[str, Any]:
        """Fetch one backwards page of persisted items for a thread."""

        thread_id = self._identifier(thread_id, "thread id")
        if cursor is not None:
            cursor = self._identifier(cursor, "item cursor")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise ValueError("limit must be a positive integer")
        result = await self._request(
            "thread/items/list",
            {
                "threadId": thread_id,
                "cursor": cursor,
                "limit": limit,
                "sortDirection": "desc",
            },
        )
        return result

    async def start_turn(
        self, thread_id: str, text: str, client_id: str
    ) -> Mapping[str, Any]:
        """Start a turn without overriding thread runtime settings."""

        return await self._request(
            "turn/start",
            {
                "threadId": self._identifier(thread_id, "thread id"),
                "clientUserMessageId": self._identifier(client_id, "client id"),
                "input": [self._text_input(text)],
            },
        )

    async def steer_turn(
        self,
        thread_id: str,
        turn_id: str,
        text: str,
        client_id: str,
    ) -> Mapping[str, Any]:
        """Steer only the observed active turn using its exact id precondition."""

        return await self._request(
            "turn/steer",
            {
                "threadId": self._identifier(thread_id, "thread id"),
                "expectedTurnId": self._identifier(turn_id, "turn id"),
                "clientUserMessageId": self._identifier(client_id, "client id"),
                "input": [self._text_input(text)],
            },
            expected_id=turn_id,
        )

    async def notifications(self) -> AsyncIterator[ServerNotification]:
        """Yield decoded notifications until close or a protocol fault."""

        if self._fault is not None and self._notifications.empty():
            raise self._fault
        while True:
            value = await self._notifications.get()
            if value is _CLOSED:
                return
            if isinstance(value, ProtocolFault):
                raise value
            yield cast("ServerNotification", value)

    async def close(self) -> None:
        """Close stdin and reap the owned proxy within a fixed bound."""

        if self._close_task is None:
            self._closing = True
            self._close_task = asyncio.create_task(
                self._close_impl(), name="codex-app-server-close"
            )
        try:
            await asyncio.shield(self._close_task)
        except asyncio.CancelledError:
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.shield(self._close_task)
            raise

    async def _close_impl(self) -> None:
        process = self._process
        if process is None:
            self._notifications.put_nowait(_CLOSED)
            return
        try:
            await asyncio.wait_for(
                self._shutdown_process(process), timeout=_CLOSE_TIMEOUT_SECONDS * 4
            )
        except asyncio.TimeoutError:
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(process.wait(), timeout=_CLOSE_TIMEOUT_SECONDS)
        finally:
            await self._finish_tasks()
            self._fail_pending(ProtocolFault("client closed"))
            self._notifications.put_nowait(_CLOSED)

    async def _shutdown_process(self, process: asyncio.subprocess.Process) -> None:
        if process.stdin is not None and not process.stdin.is_closing():
            process.stdin.close()
            with contextlib.suppress(
                asyncio.CancelledError,
                asyncio.TimeoutError,
                BrokenPipeError,
                ConnectionResetError,
            ):
                await asyncio.wait_for(
                    process.stdin.wait_closed(), timeout=_CLOSE_TIMEOUT_SECONDS
                )
        try:
            await asyncio.wait_for(process.wait(), timeout=_CLOSE_TIMEOUT_SECONDS)
            return
        except asyncio.TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                process.terminate()
        try:
            await asyncio.wait_for(process.wait(), timeout=_CLOSE_TIMEOUT_SECONDS)
            return
        except asyncio.TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
        await asyncio.wait_for(process.wait(), timeout=_CLOSE_TIMEOUT_SECONDS)

    async def _finish_tasks(self) -> None:
        tasks = tuple(
            task for task in (self._reader_task, self._stderr_task) if task is not None
        )
        if not tasks:
            return
        try:
            async with asyncio.timeout(_CLOSE_TIMEOUT_SECONDS):
                await asyncio.gather(*tasks, return_exceptions=True)
        except asyncio.TimeoutError:
            for task in tasks:
                task.cancel()
            with contextlib.suppress(asyncio.TimeoutError):
                async with asyncio.timeout(_CLOSE_TIMEOUT_SECONDS):
                    await asyncio.gather(*tasks, return_exceptions=True)

    async def _request(
        self,
        method: str,
        params: Mapping[str, Any],
        *,
        require_initialized: bool = True,
        expected_id: str | None = None,
    ) -> Mapping[str, Any]:
        self._assert_usable(require_initialized=require_initialized)
        loop = asyncio.get_running_loop()
        response: asyncio.Future[Mapping[str, Any]] = loop.create_future()
        request_id = self._next_request_id
        self._next_request_id += 1
        pending = _PendingRequest(method, response, expected_id)
        self._pending[request_id] = pending
        try:
            await self._write_frame(
                {"id": request_id, "method": method, "params": dict(params)}
            )
        except asyncio.CancelledError:
            pending.cancelled = True
            raise
        except BaseException:
            self._pending.pop(request_id, None)
            if not response.done():
                response.cancel()
            raise
        try:
            return await asyncio.shield(response)
        except asyncio.CancelledError:
            pending.cancelled = True
            raise

    async def _notify(self, method: str) -> None:
        self._assert_usable(require_initialized=False)
        await self._write_frame({"method": method})

    async def _write_frame(self, value: Mapping[str, Any]) -> None:
        process = self._process
        if process is None or process.stdin is None:
            raise ProtocolFault("client is not started")
        try:
            encoded = (
                json.dumps(
                    value, ensure_ascii=False, separators=(",", ":"), allow_nan=False
                ).encode("utf-8")
                + b"\n"
            )
            async with self._write_lock:
                process.stdin.write(encoded)
                await process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError, UnicodeEncodeError) as exc:
            fault = self._pause(ProtocolFault("proxy transport write failed"))
            raise fault from exc

    async def _read_stdout(self) -> None:
        process = self._process
        if process is None or process.stdout is None:
            return
        try:
            while line := await process.stdout.readline():
                try:
                    value = json.loads(line)
                except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                    raise ProtocolFault("proxy emitted malformed JSON") from exc
                self._dispatch_server_value(value)
        except (ProtocolFault, ValueError) as exc:
            fault = (
                exc
                if isinstance(exc, ProtocolFault)
                else ProtocolFault("proxy frame exceeded the size limit")
            )
            self._pause(fault)
        finally:
            if not self._closing and self._fault is None:
                self._pause(ProtocolFault("proxy output closed unexpectedly"))

    async def _drain_stderr(self) -> None:
        process = self._process
        if process is None or process.stderr is None:
            return
        while await process.stderr.read(65536):
            pass

    def _dispatch_server_value(self, value: object) -> None:
        if not isinstance(value, dict) or not all(
            isinstance(key, str) for key in value
        ):
            raise ProtocolFault("server message must be an object")
        if "jsonrpc" in value:
            raise ProtocolFault("jsonrpc is not part of the pinned wire")
        if "id" in value and "method" not in value:
            self._dispatch_response(value)
            return
        notification = decode_server_message(value)
        self._notifications.put_nowait(notification)

    def _dispatch_response(self, value: Mapping[str, Any]) -> None:
        keys = frozenset(value)
        if keys not in (
            frozenset({"id", "result"}),
            frozenset({"id", "error"}),
        ):
            raise ProtocolFault("response envelope has an invalid shape")
        response_id = value["id"]
        if isinstance(response_id, bool) or not isinstance(response_id, int):
            raise ProtocolFault("response id has an invalid type")
        if response_id in self._seen_response_ids:
            raise ProtocolFault("duplicate response id")
        self._seen_response_ids.add(response_id)
        pending = self._pending.get(response_id)
        if pending is None:
            raise ProtocolFault("unsolicited response id")

        if "error" in value:
            self._settle_error_response(response_id, pending, value["error"])
            return

        result = value["result"]
        if not isinstance(result, Mapping):
            raise ProtocolFault("response result must be an object")
        typed_result = cast("Mapping[str, Any]", result)
        self._validate_result(pending, typed_result)
        self._pending.pop(response_id)
        if not pending.cancelled:
            pending.future.set_result(typed_result)

    def _settle_error_response(
        self, response_id: int, pending: _PendingRequest, value: object
    ) -> None:
        if not isinstance(value, Mapping):
            raise ProtocolFault("response error has an invalid shape")
        error_keys = frozenset(value)
        if not {"code", "message"} <= error_keys or not error_keys <= {
            "code",
            "message",
            "data",
        }:
            raise ProtocolFault("response error has an invalid shape")
        code = value["code"]
        message = value["message"]
        if (
            isinstance(code, bool)
            or not isinstance(code, int)
            or not isinstance(message, str)
        ):
            raise ProtocolFault("response error has an invalid shape")
        self._pending.pop(response_id)
        if not pending.cancelled:
            pending.future.set_exception(
                CodexRequestError(code, data=value.get("data"))
            )

    def _pause(self, fault: ProtocolFault) -> ProtocolFault:
        if self._fault is None:
            self._fault = fault
            self._fail_pending(fault)
            self._notifications.put_nowait(fault)
        return self._fault

    def _fail_pending(self, fault: ProtocolFault) -> None:
        pending = tuple(self._pending.values())
        self._pending.clear()
        for request in pending:
            if not request.cancelled and not request.future.done():
                request.future.set_exception(fault)

    def _assert_usable(self, *, require_initialized: bool) -> None:
        if self._fault is not None:
            raise self._fault
        if self._closing:
            raise ProtocolFault("client is closed")
        if self._process is None:
            raise ProtocolFault("client is not started")
        if self._process.returncode is not None:
            raise self._pause(ProtocolFault("proxy exited unexpectedly"))
        if require_initialized and not self._initialized:
            raise ProtocolFault("client is not initialized")

    @staticmethod
    def _identifier(value: object, name: str) -> str:
        if not isinstance(value, str) or not value:
            raise ValueError(f"{name} must be a non-empty string")
        return value

    @staticmethod
    def _text_input(text: str) -> Mapping[str, Any]:
        if not isinstance(text, str) or not text:
            raise ValueError("text must be a non-empty string")
        return {"type": "text", "text": text, "text_elements": []}

    def _validate_result(
        self, pending: _PendingRequest, result: Mapping[str, Any]
    ) -> None:
        if pending.method == "initialize":
            self._validate_initialize_result(result)
        elif pending.method == "thread/read":
            self._validate_thread_read_result(result, pending.expected_id)
        elif pending.method == "thread/resume":
            self._validate_thread_resume_result(result, pending.expected_id)
        elif pending.method == "thread/items/list":
            self._validate_items_result(result)
        elif pending.method == "turn/start":
            self._validate_turn_start_result(result)
        elif pending.method == "turn/steer":
            self._validate_turn_steer_result(result, pending.expected_id)
        else:  # pragma: no cover - all requests originate in this closed client
            raise ProtocolFault("response method is not pinned")

    @staticmethod
    def _exact_result_keys(
        result: Mapping[str, Any],
        *,
        required: frozenset[str],
        optional: frozenset[str] = frozenset(),
        name: str,
    ) -> None:
        keys = frozenset(result)
        if not required <= keys or not keys <= required | optional:
            raise ProtocolFault(f"{name} has an invalid shape")

    @staticmethod
    def _schema_string(value: object, *, name: str) -> str:
        if not isinstance(value, str):
            raise ProtocolFault(f"{name} must be a string")
        return value

    @classmethod
    def _nullable_string(cls, value: object, *, name: str) -> str | None:
        if value is None:
            return None
        return cls._schema_string(value, name=name)

    @classmethod
    def _validate_initialize_result(cls, result: Mapping[str, Any]) -> None:
        required = frozenset({"userAgent", "codexHome", "platformFamily", "platformOs"})
        cls._exact_result_keys(result, required=required, name="initialize result")
        for key in required:
            cls._schema_string(result[key], name=f"initialize {key}")

    @classmethod
    def _validate_thread_read_result(
        cls, result: Mapping[str, Any], expected_thread_id: str | None
    ) -> None:
        cls._exact_result_keys(
            result, required=frozenset({"thread"}), name="thread/read result"
        )
        if expected_thread_id is None:
            raise ProtocolFault("thread/read lost its identity precondition")
        validate_thread(result["thread"], expected_id=expected_thread_id)

    @classmethod
    def _validate_thread_resume_result(
        cls, result: Mapping[str, Any], expected_thread_id: str | None
    ) -> None:
        required = frozenset(
            {
                "approvalPolicy",
                "approvalsReviewer",
                "cwd",
                "model",
                "modelProvider",
                "sandbox",
                "thread",
            }
        )
        optional = frozenset(
            {
                "instructionSources",
                "itemsBackwardsCursor",
                "reasoningEffort",
                "serviceTier",
                "turnsBackwardsCursor",
            }
        )
        cls._exact_result_keys(
            result,
            required=required,
            optional=optional,
            name="thread/resume result",
        )
        if expected_thread_id is None:
            raise ProtocolFault("thread/resume lost its identity precondition")
        validate_thread(result["thread"], expected_id=expected_thread_id)
        for key in ("cwd", "model", "modelProvider"):
            cls._schema_string(result[key], name=f"thread/resume {key}")
        cls._validate_approval_policy(result["approvalPolicy"])
        reviewer = result["approvalsReviewer"]
        if not isinstance(reviewer, str) or reviewer not in {
            "user",
            "auto_review",
            "guardian_subagent",
        }:
            raise ProtocolFault("thread/resume approvalsReviewer is invalid")
        cls._validate_sandbox(result["sandbox"])
        if "instructionSources" in result:
            sources = result["instructionSources"]
            if not isinstance(sources, list) or not all(
                isinstance(source, str) for source in sources
            ):
                raise ProtocolFault("thread/resume instructionSources is invalid")
        for key in ("itemsBackwardsCursor", "turnsBackwardsCursor", "serviceTier"):
            if key in result:
                cls._nullable_string(result[key], name=f"thread/resume {key}")
        effort = result.get("reasoningEffort")
        if effort is not None and (not isinstance(effort, str) or not effort):
            raise ProtocolFault("thread/resume reasoningEffort is invalid")

    @classmethod
    def _validate_approval_policy(cls, value: object) -> None:
        if isinstance(value, str):
            if value not in {"untrusted", "on-request", "never"}:
                raise ProtocolFault("thread/resume approvalPolicy is invalid")
            return
        if not isinstance(value, Mapping) or frozenset(value) != {"granular"}:
            raise ProtocolFault("thread/resume approvalPolicy is invalid")
        granular = value["granular"]
        if not isinstance(granular, Mapping):
            raise ProtocolFault("thread/resume granular policy is invalid")
        required = frozenset({"mcp_elicitations", "rules", "sandbox_approval"})
        optional = frozenset({"request_permissions", "skill_approval"})
        cls._exact_result_keys(
            granular,
            required=required,
            optional=optional,
            name="thread/resume granular policy",
        )
        if any(not isinstance(granular[key], bool) for key in granular):
            raise ProtocolFault("thread/resume granular policy is invalid")

    @classmethod
    def _validate_sandbox(cls, value: object) -> None:
        if not isinstance(value, Mapping):
            raise ProtocolFault("thread/resume sandbox is invalid")
        sandbox_type = value.get("type")
        shapes = {
            "dangerFullAccess": frozenset(),
            "readOnly": frozenset({"networkAccess"}),
            "externalSandbox": frozenset({"networkAccess"}),
            "workspaceWrite": frozenset(
                {
                    "excludeSlashTmp",
                    "excludeTmpdirEnvVar",
                    "networkAccess",
                    "writableRoots",
                }
            ),
        }
        if not isinstance(sandbox_type, str) or sandbox_type not in shapes:
            raise ProtocolFault("thread/resume sandbox is invalid")
        cls._exact_result_keys(
            value,
            required=frozenset({"type"}),
            optional=shapes[sandbox_type],
            name="thread/resume sandbox",
        )
        if sandbox_type == "externalSandbox":
            access = value.get("networkAccess", "restricted")
            if not isinstance(access, str) or access not in {"restricted", "enabled"}:
                raise ProtocolFault("thread/resume sandbox network access is invalid")
        else:
            for key in ("excludeSlashTmp", "excludeTmpdirEnvVar", "networkAccess"):
                if key in value and not isinstance(value[key], bool):
                    raise ProtocolFault(f"thread/resume sandbox {key} is invalid")
        if "writableRoots" in value:
            roots = value["writableRoots"]
            if not isinstance(roots, list) or not all(
                isinstance(root, str) for root in roots
            ):
                raise ProtocolFault("thread/resume writableRoots is invalid")

    @classmethod
    def _validate_items_result(cls, result: Mapping[str, Any]) -> None:
        cls._exact_result_keys(
            result,
            required=frozenset({"data"}),
            optional=frozenset({"nextCursor", "backwardsCursor"}),
            name="item page",
        )
        data = result["data"]
        if not isinstance(data, list):
            raise ProtocolFault("item page data must be a list")
        for raw_entry in data:
            if not isinstance(raw_entry, Mapping):
                raise ProtocolFault("item page entry must be an object")
            cls._exact_result_keys(
                raw_entry,
                required=frozenset({"turnId", "item"}),
                name="item page entry",
            )
            cls._schema_string(raw_entry["turnId"], name="item page turnId")
            decode_thread_item(raw_entry["item"])
        for cursor_key in ("nextCursor", "backwardsCursor"):
            if cursor_key in result:
                cls._nullable_string(result[cursor_key], name=f"item page {cursor_key}")

    @classmethod
    def _validate_turn_start_result(cls, result: Mapping[str, Any]) -> None:
        cls._exact_result_keys(
            result, required=frozenset({"turn"}), name="turn/start result"
        )
        decode_turn(result["turn"])

    @classmethod
    def _validate_turn_steer_result(
        cls, result: Mapping[str, Any], expected_turn_id: str | None
    ) -> None:
        cls._exact_result_keys(
            result, required=frozenset({"turnId"}), name="turn/steer result"
        )
        turn_id = cls._schema_string(result["turnId"], name="turn/steer turnId")
        if expected_turn_id is None or turn_id != expected_turn_id:
            raise ProtocolFault("turn/steer response identity mismatch")
