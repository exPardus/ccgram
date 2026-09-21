"""Opt-in lifecycle owner for one direct Codex Interface bridge."""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import hashlib
import hmac
import os
import stat
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from ..telegram_client import PTBTelegramClient, TelegramClient
from ..thread_router import ThreadRouter
from .binding import BindingStore, InterfaceDestination, is_binding_code_attempt
from .client import CODEX_APP_SERVER_0_155_1_SCHEMA_HASH, CodexAppServerClient
from .command import read_private_text
from .ingress import (
    IngressAccepted,
    IngressCandidate,
    IngressDrop,
    IngressLedger,
    InterfaceIngress,
    ObservedThreadStatus,
)
from .ledger import BridgeLedger
from .projector import (
    DurableProjection,
    ProjectedItem,
    ProjectionDrop,
    SecretScanner,
    VisibleItemProjector,
)
from .protocol import (
    ItemCompleted,
    ProtocolFault,
    ServerNotification,
    ThreadId,
    ThreadStatusChanged,
    TurnCompleted,
    TurnId,
    TurnStarted,
    decode_thread_status,
    validate_thread,
)
from .runtime import BindingConfirmation, InterfaceBridgeRuntime


_PRIVATE_FILE_MODE = 0o600
_PRIVATE_DIR_MODE = 0o700
_MASTER_KEY_BYTES = 32
_MASTER_KEY_HEX_CHARS = _MASTER_KEY_BYTES * 2

class ServiceRejected(RuntimeError):  # noqa: N818 - public contract name
    """The bridge cannot safely own or continue direct traffic."""


class ServiceClient(Protocol):
    async def start(self) -> None: ...
    async def initialize(self) -> Mapping[str, Any]: ...
    async def resume_thread(self, thread_id: str) -> Mapping[str, Any]: ...
    async def read_thread(self, thread_id: str) -> Mapping[str, Any]: ...
    async def start_turn(
        self, thread_id: str, text: str, client_id: str
    ) -> Mapping[str, Any]: ...
    async def steer_turn(
        self, thread_id: str, turn_id: str, text: str, client_id: str
    ) -> Mapping[str, Any]: ...
    def notifications(self) -> AsyncIterator[ServerNotification]: ...
    async def close(self) -> None: ...


@dataclass(frozen=True, slots=True)
class BridgeTextMessage:
    sender_user_id: int
    chat_id: int
    topic_id: int
    update_id: int
    message_id: int
    text: str
    chat_type: str
    account_label: str
    topic_label: str
    is_new_message: bool = True
    is_edited: bool = False
    is_forwarded: bool = False
    is_bot: bool = False
    is_channel_post: bool = False


@dataclass(frozen=True, slots=True)
class BridgeHandleResult:
    consumed: bool
    confirmation: BindingConfirmation | None = None
    refused: bool = False


class OwnerLease:
    """Process-exclusive writer lease held for the complete service lifetime."""

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._fd: int | None = None

    def acquire(self) -> None:
        if self._fd is not None:
            raise ServiceRejected("Interface writer lease is already held")
        flags = os.O_RDWR | os.O_CREAT | os.O_CLOEXEC
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(self._path, flags, 0o600)
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or stat.S_IMODE(info.st_mode) != _PRIVATE_FILE_MODE
            ):
                raise ServiceRejected("Interface writer lease is unsafe")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ServiceRejected("another Interface writer is active") from exc
        except BaseException:
            os.close(fd)
            raise
        self._fd = fd

    def release(self) -> None:
        fd, self._fd = self._fd, None
        if fd is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)


class InterfaceBridgeService:
    """Serialize ingress and project exact-thread notifications through one owner."""

    def __init__(
        self,
        *,
        expected_thread_id: ThreadId,
        binding: BindingStore,
        ingress_ledger: IngressLedger,
        projection_ledger: BridgeLedger,
        runtime: InterfaceBridgeRuntime,
        client: ServiceClient,
        admin_user_ids: frozenset[int],
        deliver: Callable[[InterfaceDestination, ProjectedItem], Awaitable[None]],
        lease: OwnerLease | None = None,
    ) -> None:
        self._expected_thread_id = expected_thread_id
        self._binding = binding
        self._ingress_ledger = ingress_ledger
        self._projection_ledger = projection_ledger
        self._runtime = runtime
        self._client = client
        self._admin_user_ids = admin_user_ids
        self._deliver = deliver
        self._lease = lease
        self._observed: ObservedThreadStatus | None = None
        self._notification_task: asyncio.Task[None] | None = None
        self._ingress_lock = asyncio.Lock()
        self._started = False
        self._faulted = False

    async def start(self) -> None:
        if self._started:
            raise ServiceRejected("Interface service is already started")
        if not self._binding.direct_runtime_enabled():
            raise ServiceRejected("direct Interface runtime is durably disabled")
        if self._binding.active_binding() is not None:
            raise ServiceRejected(
                "active binding restart requires unavailable reviewed backfill"
            )
        if any(
            record.delivery != "delivered"
            for record in self._projection_ledger.records()
        ):
            raise ServiceRejected("incomplete projection recovery requires review")
        self._ingress_ledger.recover_inflight()
        if self._lease is not None:
            self._lease.acquire()
        try:
            await self._client.start()
            await self._client.initialize()
            resumed = await self._client.resume_thread(self._expected_thread_id)
            self._observed = _observed_from_result(
                resumed, expected_thread_id=self._expected_thread_id
            )
        except BaseException:
            if self._lease is not None:
                self._lease.release()
            await self._client.close()
            raise
        self._started = True
        self._notification_task = asyncio.create_task(
            self._consume_notifications(), name="interface-bridge-notifications"
        )

    async def stop(self) -> None:
        self._started = False
        task, self._notification_task = self._notification_task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await self._client.close()
        if self._lease is not None:
            self._lease.release()

    async def handle_text(self, message: BridgeTextMessage) -> BridgeHandleResult:
        if not self._binding.direct_runtime_enabled():
            return BridgeHandleResult(consumed=False)
        if not self._started or self._faulted or self._observed is None:
            return BridgeHandleResult(consumed=self._is_bound_destination(message), refused=True)
        if message.sender_user_id not in self._admin_user_ids:
            return BridgeHandleResult(consumed=False)

        binding = self._binding.active_binding()
        if binding is None:
            if (
                self._binding.pending_thread_id() != self._expected_thread_id
                or not is_binding_code_attempt(message.text)
            ):
                return BridgeHandleResult(consumed=False)
            return self._handle_binding(message)

        if not self._is_bound_destination(message):
            return BridgeHandleResult(consumed=False)
        return await self._handle_ingress(message)

    def _handle_binding(self, message: BridgeTextMessage) -> BridgeHandleResult:
        from ..handlers.interface_bridge import (
            BindingCommandMessage,
            BindingRefusal,
            InterfaceBindingHandler,
        )

        assert self._observed is not None
        result = InterfaceBindingHandler(
            self._runtime, admin_user_ids=self._admin_user_ids
        ).handle(
            BindingCommandMessage(
                code=message.text,
                sender_user_id=message.sender_user_id,
                chat_id=message.chat_id,
                topic_id=message.topic_id,
                chat_type=message.chat_type,
                account_label=message.account_label,
                topic_label=message.topic_label,
                is_text=True,
                is_new_message=message.is_new_message,
                is_edited=message.is_edited,
                is_forwarded=message.is_forwarded,
                is_bot=message.is_bot,
                is_channel_post=message.is_channel_post,
            ),
            self._observed,
            now=datetime.now(UTC),
        )
        if isinstance(result, BindingRefusal):
            return BridgeHandleResult(consumed=True, refused=True)
        return BridgeHandleResult(consumed=True, confirmation=result)

    async def _handle_ingress(
        self, message: BridgeTextMessage
    ) -> BridgeHandleResult:
        candidate = IngressCandidate(
            sender_user_id=message.sender_user_id,
            chat_id=message.chat_id,
            topic_id=message.topic_id,
            update_id=message.update_id,
            message_id=message.message_id,
            text=message.text,
            allowlisted_user_ids=self._admin_user_ids,
            chat_type=message.chat_type,
            is_text=True,
            is_new_message=message.is_new_message,
            is_edited=message.is_edited,
            is_forwarded=message.is_forwarded,
            is_bot=message.is_bot,
            is_channel_post=message.is_channel_post,
        )
        async with self._ingress_lock:
            assert self._observed is not None
            accepted = await self._runtime.accept_ingress(candidate)
            if accepted is IngressDrop:
                return BridgeHandleResult(consumed=True, refused=True)
            assert isinstance(accepted, IngressAccepted)
            submitted = await self._runtime.submit_ingress(accepted.key, self._observed)
            if submitted.state in ("submitted", "observed"):
                await self._refresh_status()
                return BridgeHandleResult(consumed=True)
            return BridgeHandleResult(consumed=True, refused=True)

    async def rollback_to_retired_route(self) -> None:
        """Quiesce ingress and durably restore the preserved legacy producer."""
        async with self._ingress_lock:
            if not self._started or self._faulted or self._observed is None:
                raise ServiceRejected("Interface service is unavailable")
            if any(
                record.delivery != "delivered"
                for record in self._projection_ledger.records()
            ):
                raise ServiceRejected("pending Interface delivery prevents rollback")
            self._runtime.rollback_to_retired_route(self._observed)
            self._faulted = True

    async def _refresh_status(self) -> None:
        result = await self._client.read_thread(self._expected_thread_id)
        self._observed = _observed_from_result(
            result, expected_thread_id=self._expected_thread_id
        )

    def _is_bound_destination(self, message: BridgeTextMessage) -> bool:
        binding = self._binding.active_binding()
        return binding is not None and binding.destination == InterfaceDestination(
            message.sender_user_id, message.chat_id, message.topic_id
        )

    async def _consume_notifications(self) -> None:
        try:
            async for event in self._client.notifications():
                await self._handle_notification(event)
        except asyncio.CancelledError:
            raise
        except (ProtocolFault, ServiceRejected, OSError, RuntimeError, ValueError):
            self._faulted = True

    async def _handle_notification(self, event: ServerNotification) -> None:
        if isinstance(event, ThreadStatusChanged):
            if event.thread_id == self._expected_thread_id:
                self._observed = ObservedThreadStatus(event.thread_id, event.status)
            return
        if isinstance(event, TurnStarted):
            if event.thread_id == self._expected_thread_id:
                self._observed = ObservedThreadStatus(
                    event.thread_id,
                    decode_thread_status({"type": "active", "activeFlags": []}),
                    event.turn.id,
                )
            return
        if isinstance(event, TurnCompleted):
            if event.thread_id == self._expected_thread_id:
                self._observed = ObservedThreadStatus(
                    event.thread_id, decode_thread_status({"type": "idle"})
                )
            return
        if isinstance(event, ItemCompleted):
            self._runtime.observe_ingress(event)
        projected = self._runtime.project(event)
        if projected is ProjectionDrop:
            return
        assert isinstance(projected, ProjectedItem)
        binding = self._binding.active_binding()
        if binding is None:
            raise ServiceRejected("projection lost its active binding")
        await self._deliver(binding.destination, projected)


def _observed_from_result(
    result: Mapping[str, Any], *, expected_thread_id: ThreadId
) -> ObservedThreadStatus:
    raw_thread = result.get("thread")
    thread = validate_thread(raw_thread, expected_id=expected_thread_id)
    status = decode_thread_status(thread["status"])
    active_turns = [
        turn
        for turn in thread["turns"]
        if isinstance(turn, Mapping) and turn.get("status") == "inProgress"
    ]
    active_turn_id: TurnId | None = None
    if status.type == "active" and len(active_turns) == 1:
        raw_id = active_turns[0].get("id")
        if isinstance(raw_id, str) and raw_id:
            active_turn_id = TurnId(raw_id)
    return ObservedThreadStatus(expected_thread_id, status, active_turn_id)


def derive_key(master: bytes, purpose: str) -> bytes:
    if len(master) != _MASTER_KEY_BYTES or not purpose:
        raise ValueError("Interface key derivation input is invalid")
    return hmac.new(
        master, b"ccgram-interface-v1\0" + purpose.encode(), hashlib.sha256
    ).digest()


def load_master_key(path: Path) -> bytes:
    text = read_private_text(path, "HMAC key")
    if len(text) != _MASTER_KEY_HEX_CHARS or any(
        char not in "0123456789abcdef" for char in text
    ):
        raise ServiceRejected("Interface HMAC key format is invalid")
    return bytes.fromhex(text)


def build_service(
    *,
    state_dir: Path,
    proxy_argv: Sequence[str],
    retired_window_id: str,
    admin_user_ids: frozenset[int],
    router: ThreadRouter,
    telegram_client: TelegramClient,
) -> InterfaceBridgeService | None:
    """Build the production owner from pre-provisioned private source state."""
    try:
        state_info = state_dir.stat()
    except OSError as exc:
        raise ServiceRejected("Interface state directory is unavailable") from exc
    if not state_dir.is_absolute() or not stat.S_ISDIR(state_info.st_mode):
        raise ServiceRejected("Interface state directory is invalid")
    if stat.S_IMODE(state_info.st_mode) != _PRIVATE_DIR_MODE:
        raise ServiceRejected("Interface state directory is not private")
    master = load_master_key(state_dir / "binding.key")
    expected_thread_id = ThreadId(
        read_private_text(state_dir / "thread.id", "thread id")
    )
    binding = BindingStore(state_dir / "binding.json", hmac_key=master)
    binding.install_route_predicate(router)
    if not binding.direct_runtime_enabled():
        return None
    if binding.active_binding() is not None:
        raise ServiceRejected(
            "active binding restart requires unavailable reviewed backfill"
        )
    ingress_key = derive_key(master, "ingress-ledger")
    projection_key = derive_key(master, "projection-ledger")
    ingress_path = state_dir / "ingress.json"
    projection_path = state_dir / "projection.json"
    ingress_ledger = (
        IngressLedger(ingress_path, hmac_key=ingress_key)
        if ingress_path.exists()
        else IngressLedger.create(ingress_path, key=ingress_key)
    )
    projection_ledger = (
        BridgeLedger(projection_path, hmac_key=projection_key)
        if projection_path.exists()
        else BridgeLedger.create(projection_path, key=projection_key)
    )
    client = CodexAppServerClient(
        proxy_argv, CODEX_APP_SERVER_0_155_1_SCHEMA_HASH
    )
    ingress = InterfaceIngress(
        binding=binding,
        ledger=ingress_ledger,
        client=client,
        hmac_key=derive_key(master, "ingress-content"),
    )
    projection = DurableProjection(
        VisibleItemProjector(
            binding_store=binding,
            scanner=SecretScanner(key=derive_key(master, "secret-scan")),
            hash_key=derive_key(master, "projection-content"),
        ),
        projection_ledger,
    )
    runtime = InterfaceBridgeRuntime(
        expected_thread_id=expected_thread_id,
        binding=binding,
        router=router,
        ingress=ingress,
        projection=projection,
        active_producers=lambda: (),
        confirmation_key=derive_key(master, "confirmation"),
        retired_window_id=retired_window_id,
    )

    async def deliver(destination: InterfaceDestination, item: ProjectedItem) -> None:
        from ..handlers.interface_delivery import enqueue_projected_item

        await enqueue_projected_item(
            telegram_client, projection, destination, item
        )

    return InterfaceBridgeService(
        expected_thread_id=expected_thread_id,
        binding=binding,
        ingress_ledger=ingress_ledger,
        projection_ledger=projection_ledger,
        runtime=runtime,
        client=client,
        admin_user_ids=admin_user_ids,
        deliver=deliver,
        lease=OwnerLease(state_dir / "owner.lock"),
    )


_active_service: InterfaceBridgeService | None = None


async def start_interface_bridge(application: Any) -> InterfaceBridgeService | None:
    """Start the configured singleton after PTB transport initialization."""
    global _active_service
    from ..config import config
    from ..thread_router import thread_router

    if not config.interface_bridge_enabled:
        return None
    if _active_service is not None:
        raise ServiceRejected("Interface service ownership is already installed")
    state_dir = config.interface_bridge_state_dir
    if state_dir is None:
        raise ServiceRejected("Interface state directory is unavailable")
    service = build_service(
        state_dir=state_dir,
        proxy_argv=config.interface_bridge_proxy_argv,
        retired_window_id=config.interface_bridge_retired_window,
        admin_user_ids=frozenset(config.allowed_users),
        router=thread_router,
        telegram_client=PTBTelegramClient(application.bot),
    )
    if service is None:
        return None
    await service.start()
    _active_service = service
    return service


async def stop_interface_bridge() -> None:
    """Stop the direct producer before the shared Telegram queue drains."""
    global _active_service
    service, _active_service = _active_service, None
    if service is not None:
        await service.stop()


def get_interface_bridge() -> InterfaceBridgeService | None:
    return _active_service


def reset_for_testing() -> None:
    global _active_service
    _active_service = None
