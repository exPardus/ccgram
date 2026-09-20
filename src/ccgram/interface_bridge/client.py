"""Async owner for one newline-framed Codex app-server proxy process."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Any, cast

from .protocol import ProtocolFault, ServerNotification, decode_server_message


CODEX_APP_SERVER_0_155_1_SCHEMA_HASH = (
    "0e8d8c9d679fee54544f595d779e37156ad413e3f253404412a9752cdec6e44a"
)
_MAX_FRAME_BYTES = 8 * 1024 * 1024
_CLOSE_TIMEOUT_SECONDS = 2.0
_CLOSED = object()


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
        self._pending: dict[int, asyncio.Future[Mapping[str, Any]]] = {}
        self._seen_response_ids: set[int] = set()
        self._notifications: asyncio.Queue[
            ServerNotification | ProtocolFault | object
        ] = asyncio.Queue()
        self._write_lock = asyncio.Lock()
        self._next_request_id = 1
        self._fault: ProtocolFault | None = None
        self._initialized = False
        self._closing = False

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
        self._validate_initialize_result(result)
        await self._notify("initialized")
        self._initialized = True
        return result

    async def read_thread(self, thread_id: str) -> Mapping[str, Any]:
        """Read metadata for exactly one thread, without loading all turns."""

        thread_id = self._identifier(thread_id, "thread id")
        result = await self._request("thread/read", {"threadId": thread_id})
        self._validate_thread_result(result, thread_id)
        return result

    async def resume_thread(self, thread_id: str) -> Mapping[str, Any]:
        """Resume one thread and establish event delivery on this connection."""

        thread_id = self._identifier(thread_id, "thread id")
        result = await self._request(
            "thread/resume",
            {"threadId": thread_id, "excludeTurns": True},
        )
        self._validate_thread_result(result, thread_id)
        cursor = result.get("itemsBackwardsCursor")
        if cursor is not None and not isinstance(cursor, str):
            raise self._pause(ProtocolFault("resume cursor has an invalid shape"))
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
        self._validate_items_result(result)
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
        """Close stdin and reap the owned proxy, escalating only on timeout."""

        if self._closing:
            if self._process is not None:
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(
                        self._process.wait(), timeout=_CLOSE_TIMEOUT_SECONDS
                    )
            return
        self._closing = True
        process = self._process
        if process is None:
            self._notifications.put_nowait(_CLOSED)
            return

        if process.stdin is not None and not process.stdin.is_closing():
            process.stdin.close()
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                await process.stdin.wait_closed()
        try:
            await asyncio.wait_for(process.wait(), timeout=_CLOSE_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=_CLOSE_TIMEOUT_SECONDS)
            except asyncio.TimeoutError:
                process.kill()
                await process.wait()

        for task in (self._reader_task, self._stderr_task):
            if task is not None:
                with contextlib.suppress(asyncio.CancelledError, ProtocolFault):
                    await task
        self._fail_pending(ProtocolFault("client closed"))
        self._notifications.put_nowait(_CLOSED)

    async def _request(
        self,
        method: str,
        params: Mapping[str, Any],
        *,
        require_initialized: bool = True,
    ) -> Mapping[str, Any]:
        self._assert_usable(require_initialized=require_initialized)
        loop = asyncio.get_running_loop()
        response: asyncio.Future[Mapping[str, Any]] = loop.create_future()
        request_id = self._next_request_id
        self._next_request_id += 1
        self._pending[request_id] = response
        try:
            await self._write_frame(
                {"id": request_id, "method": method, "params": dict(params)}
            )
        except BaseException:
            self._pending.pop(request_id, None)
            if not response.done():
                response.cancel()
            raise
        return await response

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
        future = self._pending.get(response_id)
        if future is None:
            raise ProtocolFault("unsolicited response id")

        if "error" in value:
            error = value["error"]
            if not isinstance(error, Mapping):
                raise ProtocolFault("response error has an invalid shape")
            error_keys = frozenset(error)
            if not {"code", "message"} <= error_keys or not error_keys <= {
                "code",
                "message",
                "data",
            }:
                raise ProtocolFault("response error has an invalid shape")
            code = error["code"]
            message = error["message"]
            if (
                isinstance(code, bool)
                or not isinstance(code, int)
                or not isinstance(message, str)
            ):
                raise ProtocolFault("response error has an invalid shape")
            self._pending.pop(response_id)
            future.set_exception(CodexRequestError(code, data=error.get("data")))
            return

        result = value["result"]
        if not isinstance(result, Mapping):
            raise ProtocolFault("response result must be an object")
        self._pending.pop(response_id)
        future.set_result(cast("Mapping[str, Any]", result))

    def _pause(self, fault: ProtocolFault) -> ProtocolFault:
        if self._fault is None:
            self._fault = fault
            self._fail_pending(fault)
            self._notifications.put_nowait(fault)
        return self._fault

    def _fail_pending(self, fault: ProtocolFault) -> None:
        pending = tuple(self._pending.values())
        self._pending.clear()
        for future in pending:
            if not future.done():
                future.set_exception(fault)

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

    def _validate_initialize_result(self, result: Mapping[str, Any]) -> None:
        if frozenset(result) != {
            "userAgent",
            "codexHome",
            "platformFamily",
            "platformOs",
        } or any(not isinstance(result[key], str) or not result[key] for key in result):
            raise self._pause(ProtocolFault("initialize result has an invalid shape"))

    def _validate_thread_result(
        self, result: Mapping[str, Any], expected_thread_id: str
    ) -> None:
        thread = result.get("thread")
        if not isinstance(thread, Mapping) or thread.get("id") != expected_thread_id:
            raise self._pause(ProtocolFault("thread response identity mismatch"))

    def _validate_items_result(self, result: Mapping[str, Any]) -> None:
        required = {"data", "nextCursor", "backwardsCursor"}
        if not required <= frozenset(result):
            raise self._pause(ProtocolFault("item page has an invalid shape"))
        if not isinstance(result["data"], list):
            raise self._pause(ProtocolFault("item page data must be a list"))
        for cursor_key in ("nextCursor", "backwardsCursor"):
            cursor = result[cursor_key]
            if cursor is not None and not isinstance(cursor, str):
                raise self._pause(
                    ProtocolFault("item page cursor has an invalid shape")
                )
