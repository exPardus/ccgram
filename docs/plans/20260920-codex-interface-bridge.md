# Codex Interface Bridge Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a source-only, fail-closed CCGram target that binds one attended Telegram topic to one exact Codex app-server thread, plus a disposable topology proof, without changing any production binding or service.

**Architecture:** A new `ccgram.interface_bridge` package owns the typed app-server protocol, private binding/ledger state, output projection, ingress decisions, and lifecycle runtime. Existing Telegram polling and delivery remain the sole transport owners; legacy tmux topics keep their current paths, while a direct binding is intercepted before window routing. Runtime configuration is opt-in and inert without a private binding file, and all protocol drift pauses only the direct binding.

**Tech Stack:** Python 3.14, asyncio JSON-RPC over `codex app-server proxy`, python-telegram-bot 22.6 adapters, atomic JSON files, pytest/pytest-asyncio/Hypothesis, Ruff, Pyright.

**Spec:** `/home/altai/proga/fleet/.claude/worktrees/single-thread-interface-bridge/docs/proposals/2026-09-20-single-thread-interface-bridge.md` (approved source/scratch amendment in that worktree)

## Global Constraints

- Work from CCGram `v4.10.3`; preserve every existing topic, history record, offset, and delivery behavior.
- Do not edit installed site-packages, `~/.ccgram`, systemd units, credentials, active Codex homes/threads, or production Telegram mappings.
- Never contact Telegram in tests; use `FakeTelegramClient` and fake PTB updates.
- Bind by full Codex thread UUID and raw private destination only; titles, fingerprints, tmux ids, cwd, recency, and session tree are not identity.
- Project only completed exact-thread `agentMessage` items with phase `commentary` or `final_answer`; all unknown/other events and all `userMessage` items fail closed.
- Do not project desktop user input unless a future supported schema proves a typed, authenticated, non-spoofable human origin. Codex 0.155.1 does not.
- Keep delivery distinct from consumption. Telegram send success is delivery; only the authorized acknowledgement callback advances consumption.
- Persist ids and keyed hashes, never message plaintext, secrets, binding-code plaintext, or raw ids in logs.
- Ingress start/steer uncertainty remains durable and requires an explicit operator retry; never silently turn a refused/ambiguous steer into a new turn.
- Cutover support must preserve and disable retired tmux mirror routes reversibly, with no deletion and no automatic re-enable on rollback.
- Production binding remains impossible until an attended one-time code is redeemed in the intended private topic.

## Pinned Codex 0.155.1 Protocol Facts

- The wire is newline-delimited request/response/notification objects and omits a `jsonrpc` member. Requests are `{id, method, params}`; responses are `{id, result}` or `{id, error}`.
- `initialize` requires `clientInfo.name` and `clientInfo.version`; after its response the client sends a bare `{"method":"initialized"}` notification.
- `thread/resume` with `threadId` and `excludeTurns: true` establishes this connection's thread event delivery and returns an optional `itemsBackwardsCursor`. There is no generic subscribe request, event sequence, or notification replay cursor.
- `thread/items/list` returns `data: [{turnId, item}]` and optional opaque `nextCursor`/`backwardsCursor`; the bridge owns overlap/gap detection.
- Stable generated-schema manifest SHA-256: `0e8d8c9d679fee54544f595d779e37156ad413e3f253404412a9752cdec6e44a` (312 files). Stable v2 bundle SHA-256: `f0402dc8ce8d278108f1e68e9d46ec7e59ddd9d153f5e70668d84d56f258dda3`.
- Text input is `{"type":"text","text":"...","text_elements":[]}`. No experimental protocol feature is required.

## Review Focus

- A response or notification for a sibling/child thread must never pass because its `sessionId`, cwd, or title matches.
- A crash after RPC write but before response must leave ingress indeterminate and must not send the prompt again automatically.
- A history/live overlap, repeated id with changed content, missing anchor, or pagination cycle must pause the binding rather than skip ahead.
- A direct destination must have exactly one producer; a legacy route disabled for cutover must stay dormant across reconciliation and rollback.
- Unknown app-server union variants, server requests, phases, status values, schema hashes, or duplicate response ids must pause only the direct binding and expose a content-free local fault.

---

### Task 1: Typed Codex app-server protocol client

**Files:**
- Create: `src/ccgram/interface_bridge/__init__.py`
- Create: `src/ccgram/interface_bridge/protocol.py`
- Create: `src/ccgram/interface_bridge/client.py`
- Create: `tests/ccgram/interface_bridge/test_protocol.py`
- Create: `tests/ccgram/interface_bridge/test_client.py`
- Create: `tests/fixtures/codex_app_server_0_155_1/README.md`
- Create: `tests/fixtures/codex_app_server_0_155_1/contract.json`

**Interfaces:**
- Produces: `ThreadId`, `TurnId`, `ItemId`, `AgentMessageItem`, `UserMessageItem`, `ThreadStatus`, `ProtocolFault`, `decode_server_message(value)`, and `CodexAppServerClient(proxy_argv, expected_schema_hash)`.
- Produces async client methods `start()`, `initialize()`, `read_thread(thread_id)`, `resume_thread(thread_id)`, `list_items(thread_id, cursor, limit)`, `start_turn(thread_id, text, client_id)`, `steer_turn(thread_id, turn_id, text, client_id)`, `notifications()`, and `close()`.

- [ ] **Step 1: Write failing protocol decoder tests**

```python
@pytest.mark.parametrize("phase", ["commentary", "final_answer"])
def test_decodes_completed_agent_message_for_exact_schema(phase: str) -> None:
    decoded = decode_server_message(item_completed_fixture(phase=phase))
    assert decoded.item.type == "agentMessage"
    assert decoded.item.phase == phase

@pytest.mark.parametrize("mutation", ["unknown_item", "unknown_phase", "server_request"])
def test_unknown_protocol_input_is_a_fault(mutation: str) -> None:
    with pytest.raises(ProtocolFault):
        decode_server_message(mutated_fixture(mutation))
```

- [ ] **Step 2: Run tests and verify they fail because the package does not exist**

Run: `uv run pytest -q tests/ccgram/interface_bridge/test_protocol.py`

- [ ] **Step 3: Implement closed dataclasses/unions and strict decoder from the pinned 0.155.1 generated schema**

- [ ] **Step 4: Run decoder tests to green**

Run: `uv run pytest -q tests/ccgram/interface_bridge/test_protocol.py`

- [ ] **Step 5: Write failing framed-client tests against a real fake proxy subprocess**

```python
async def test_initialize_precedes_initialized_and_requests_correlate(fake_proxy) -> None:
    client = CodexAppServerClient(fake_proxy.argv, expected_schema_hash=SCHEMA_HASH)
    await client.start()
    await client.initialize()
    assert fake_proxy.received_methods[:2] == ["initialize", "initialized"]

async def test_duplicate_response_id_and_eof_pause_client(fake_proxy) -> None:
    client = await connected_client(fake_proxy)
    fake_proxy.emit_duplicate_response_id()
    with pytest.raises(ProtocolFault):
        await client.read_thread(THREAD_ID)
```

- [ ] **Step 6: Run the client tests and verify the expected missing-client failures**

Run: `uv run pytest -q tests/ccgram/interface_bridge/test_client.py`

- [ ] **Step 7: Implement subprocess ownership, newline JSON-RPC framing, request correlation, strict method payloads, notification buffering, EOF handling, and graceful termination**

- [ ] **Step 8: Run Task 1 tests, Ruff, and Pyright**

Run: `uv run pytest -q tests/ccgram/interface_bridge/test_protocol.py tests/ccgram/interface_bridge/test_client.py && uv run ruff check src/ccgram/interface_bridge tests/ccgram/interface_bridge && uv run pyright src/ccgram/interface_bridge`

- [ ] **Step 9: Commit**

```bash
git add src/ccgram/interface_bridge tests/ccgram/interface_bridge tests/fixtures/codex_app_server_0_155_1
git commit -m "feat: add typed Codex app-server client"
```

### Task 2: Private binding state, attended code, and dormant legacy routes

**Files:**
- Create: `src/ccgram/interface_bridge/binding.py`
- Create: `tests/ccgram/interface_bridge/test_binding.py`
- Modify: `src/ccgram/thread_router.py`
- Modify: `tests/ccgram/test_thread_router.py`

**Interfaces:**
- Produces: `InterfaceDestination`, `InterfaceBinding`, `PendingBindingCode`, `BindingStore(path, hmac_key)`, `BindingStore.issue_code(thread_id, now)`, `BindingStore.redeem_code(code, candidate, now)`, `BindingStore.disable_legacy_routes(router, source_window_id, reason)`, and `BindingStore.active_binding()`.
- `ThreadRouter` consumes a disabled-route predicate and excludes dormant bindings from lookup/reconciliation without deleting serialized legacy entries.

- [ ] **Step 1: Write failing binding-code tests**

```python
def test_code_is_single_use_time_bounded_and_plaintext_is_not_persisted(tmp_path) -> None:
    store = BindingStore.create(tmp_path / "bridge.json", key=b"k" * 32)
    code = store.issue_code(THREAD_ID, now=NOW)
    raw = (tmp_path / "bridge.json").read_text()
    assert code not in raw
    bound = store.redeem_code(code, PRIVATE_TOPIC, now=NOW + timedelta(minutes=1))
    assert bound.destination == PRIVATE_TOPIC
    with pytest.raises(BindingRejected):
        store.redeem_code(code, PRIVATE_TOPIC, now=NOW + timedelta(minutes=2))

@pytest.mark.parametrize("candidate", [EDITED, FORWARDED, BOT, CHANNEL, NON_PRIVATE])
def test_ineligible_redemption_never_binds(candidate, tmp_path) -> None:
    store = BindingStore.create(tmp_path / "bridge.json", key=b"k" * 32)
    code = store.issue_code(THREAD_ID, now=NOW)
    with pytest.raises(BindingRejected):
        store.redeem_code(code, candidate, now=NOW + timedelta(minutes=1))
    assert store.active_binding() is None
```

- [ ] **Step 2: Run tests and verify RED**

Run: `uv run pytest -q tests/ccgram/interface_bridge/test_binding.py`

- [ ] **Step 3: Implement validated UUID/destination types, 128-bit single-use codes, keyed digest storage, ten-minute expiry, 0600 atomic persistence, and content-free audit records**

- [ ] **Step 4: Run binding tests to green**

Run: `uv run pytest -q tests/ccgram/interface_bridge/test_binding.py`

- [ ] **Step 5: Write failing dormant-route and one-producer tests**

```python
def test_disabling_retired_mirror_preserves_serialized_route_but_removes_routing() -> None:
    router = router_with_legacy_route(window_id="@3")
    before = router.to_dict()
    store.disable_legacy_routes(router, source_window_id="@3", reason="direct-cutover")
    assert router.get_window_for_thread(USER, TOPIC, CHAT) is None
    assert router.to_dict() == before
    assert store.legacy_route_is_disabled(USER, TOPIC, CHAT, "@3")

def test_two_active_producers_for_destination_fail_closed() -> None:
    with pytest.raises(BindingConflict):
        store.assert_single_producer(PRIVATE_TOPIC, producers=["@3", THREAD_ID])
```

- [ ] **Step 6: Run the route tests and verify RED, then add the private-store dormant overlay and route predicate without changing any `ThreadRouter` serialized key or value**

Run: `uv run pytest -q tests/ccgram/test_thread_router.py tests/ccgram/interface_bridge/test_binding.py`

- [ ] **Step 7: Run Task 2 tests and commit**

```bash
uv run pytest -q tests/ccgram/test_thread_router.py tests/ccgram/interface_bridge/test_binding.py
git add src/ccgram/interface_bridge/binding.py src/ccgram/thread_router.py tests/ccgram/interface_bridge/test_binding.py tests/ccgram/test_thread_router.py
git commit -m "feat: add attended Interface binding state"
```

### Task 3: Fail-closed visible item projector

**Files:**
- Create: `src/ccgram/interface_bridge/projector.py`
- Create: `tests/ccgram/interface_bridge/test_projector.py`

**Interfaces:**
- Produces: `VisibleItemProjector(thread_id, scanner, max_chars, renderer_version)`, `ProjectedItem`, `ProjectionDrop`, and `SecretScanner(configured_values)`.
- `ProjectedItem` contains source ids, keyed content hash, phase, sequence chrome, and deterministic parts; it never stores raw input text after projection/queue handoff.

- [ ] **Step 1: Write the exhaustive failing allowlist table**

```python
@pytest.mark.parametrize("item_type", ALL_PINNED_ITEM_TYPES - {"agentMessage"})
def test_every_non_agent_item_drops_without_canary(item_type: str) -> None:
    event = completed_item(item_type=item_type, text=CANARY)
    assert projector.project(event) is ProjectionDrop
    assert CANARY not in caplog.text
    assert CANARY not in json.dumps(projector.audit_snapshot())

@pytest.mark.parametrize("phase", [None, "unknown", "analysis"])
def test_null_or_unknown_phase_drops(phase) -> None:
    assert projector.project(agent_message(phase=phase)) is ProjectionDrop

def test_exact_thread_commentary_and_final_render_deterministically() -> None:
    commentary = projector.project(agent_message(phase="commentary", text="hello"))
    final = projector.project(agent_message(phase="final_answer", text="done"))
    assert commentary.parts == ("Interface · commentary · #1\n\nhello",)
    assert final.parts == ("Interface · final · #2\n\ndone",)
```

- [ ] **Step 2: Run projector tests and verify RED**

Run: `uv run pytest -q tests/ccgram/interface_bridge/test_projector.py`

- [ ] **Step 3: Implement exact-thread/event/type/phase checks, Unicode/size validation, Markdown escaping, deterministic splitting, and Interface phase/sequence chrome**

- [ ] **Step 4: Add failing secret scanner tests for configured values, bearer headers, PEM blocks, known token forms, high-confidence entropy, and fixed redaction output**

- [ ] **Step 5: Implement the scanner after escaping and before result creation; store only rule id and keyed hash on rejection**

- [ ] **Step 6: Run Task 3 tests and commit**

```bash
uv run pytest -q tests/ccgram/interface_bridge/test_projector.py
git add src/ccgram/interface_bridge/projector.py tests/ccgram/interface_bridge/test_projector.py
git commit -m "feat: project only visible Interface items"
```

### Task 4: Durable ordering, dedupe, delivery, and consumption ledger

**Files:**
- Create: `src/ccgram/interface_bridge/ledger.py`
- Create: `src/ccgram/interface_bridge/recovery.py`
- Create: `tests/ccgram/interface_bridge/test_ledger.py`
- Create: `tests/ccgram/interface_bridge/test_recovery.py`

**Interfaces:**
- Produces: `BridgeLedger(path, hmac_key)`, `SourceKey`, `IngressKey`, `DeliveryState`, `ConsumptionState`, and `HistoryReconciler`.
- State transitions: source `accepted -> queued -> delivered`; consumption stays `unknown` until `acknowledge_through(sequence)`; ingress `accepted -> submitted -> observed` or `indeterminate/refused`.

- [ ] **Step 1: Write failing atomic transition and plaintext-absence tests**

```python
def test_delivery_does_not_imply_consumption(tmp_path) -> None:
    ledger = BridgeLedger.create(tmp_path / "ledger.json", key=KEY)
    ledger.accept(SOURCE, keyed_hash=HASH, part_count=2)
    ledger.mark_queued(SOURCE)
    ledger.mark_part_delivered(SOURCE, 0, telegram_message_id=11)
    ledger.mark_part_delivered(SOURCE, 1, telegram_message_id=12)
    assert ledger.source(SOURCE).delivery == "delivered"
    assert ledger.source(SOURCE).consumption == "unknown"

def test_plaintext_never_enters_state_or_log(tmp_path, caplog) -> None:
    ledger = BridgeLedger.create(tmp_path / "ledger.json", key=KEY)
    ledger.accept(SOURCE, keyed_hash=HASH, part_count=1)
    assert SECRET_CANARY not in (tmp_path / "ledger.json").read_text()
    assert SECRET_CANARY not in caplog.text
```

- [ ] **Step 2: Run ledger tests and verify RED**

Run: `uv run pytest -q tests/ccgram/interface_bridge/test_ledger.py`

- [ ] **Step 3: Implement versioned 0600 atomic state, transition validation, recent keyed-hash ledger, per-part receipts, cumulative consumption watermark, and corrupt-state fail-closed loading**

- [ ] **Step 4: Write failing recovery tests for duplicate overlap, same-id/different-hash, missing anchor, pagination loop, live buffering, and reconnect between commentary/final**

- [ ] **Step 5: Implement subscribe/resume-first backfill, backward pagination to the anchor, ordered suffix replay, buffered-live merge, and protocol pause outcomes**

- [ ] **Step 6: Run Task 4 tests and commit**

```bash
uv run pytest -q tests/ccgram/interface_bridge/test_ledger.py tests/ccgram/interface_bridge/test_recovery.py
git add src/ccgram/interface_bridge/ledger.py src/ccgram/interface_bridge/recovery.py tests/ccgram/interface_bridge/test_ledger.py tests/ccgram/interface_bridge/test_recovery.py
git commit -m "feat: persist Interface bridge delivery state"
```

### Task 5: Authorized ingress and start/steer ambiguity

**Files:**
- Create: `src/ccgram/interface_bridge/ingress.py`
- Create: `tests/ccgram/interface_bridge/test_ingress.py`

**Interfaces:**
- Produces: `IngressCandidate`, `InterfaceIngress(binding, ledger, client, hmac_key)`, `accept(candidate)`, `submit(key, observed_thread_status)`, and `retry_as_next_turn(key)`.

- [ ] **Step 1: Write failing authorization and HMAC dedupe tests**

```python
@pytest.mark.parametrize("candidate", [WRONG_CHAT, WRONG_TOPIC, WRONG_USER, EDITED, FORWARDED, CHANNEL, BOT, MEDIA])
async def test_ineligible_ingress_causes_no_rpc_and_no_reply(candidate, fake_client) -> None:
    assert await ingress.accept(candidate) is IngressDrop
    assert fake_client.requests == []

async def test_duplicate_update_maps_to_one_client_id_and_one_submission() -> None:
    first = await ingress.accept(VALID)
    second = await ingress.accept(VALID)
    assert first.key == second.key
    await ingress.submit(first.key, IDLE)
    await ingress.submit(second.key, IDLE)
    assert methods(fake_client) == ["turn/start"]
```

- [ ] **Step 2: Run ingress tests and verify RED**

Run: `uv run pytest -q tests/ccgram/interface_bridge/test_ingress.py`

- [ ] **Step 3: Implement strict candidate validation and stable HMAC client ids over chat/topic/update/message ids without putting raw ids into Codex input**

- [ ] **Step 4: Write failing idle/start, active/steer, stale-turn, transport-loss, observed-user-item, and explicit-retry tests**

- [ ] **Step 5: Implement the state machine with no runtime overrides and no automatic conversion from ambiguous/refused steer to start**

- [ ] **Step 6: Run Task 5 tests and commit**

```bash
uv run pytest -q tests/ccgram/interface_bridge/test_ingress.py
git add src/ccgram/interface_bridge/ingress.py tests/ccgram/interface_bridge/test_ingress.py
git commit -m "feat: add durable Interface ingress state machine"
```

### Task 6: CCGram runtime, CLI/config schema, and Telegram integration

**Files:**
- Create: `src/ccgram/interface_bridge/runtime.py`
- Create: `src/ccgram/handlers/interface_bridge.py`
- Create: `tests/ccgram/interface_bridge/test_runtime.py`
- Create: `tests/ccgram/handlers/test_interface_bridge.py`
- Modify: `src/ccgram/config.py`
- Modify: `src/ccgram/cli.py`
- Modify: `src/ccgram/bootstrap.py`
- Modify: `src/ccgram/handlers/registry.py`
- Modify: `src/ccgram/handlers/callback_registry.py`
- Modify: `src/ccgram/handlers/callback_data.py`
- Modify: `src/ccgram/handlers/text/text_handler.py`
- Modify: `src/ccgram/handlers/messaging_pipeline/message_task.py`
- Modify: `src/ccgram/handlers/messaging_pipeline/message_queue.py`
- Modify: `src/ccgram/handlers/topics/topic_lifecycle.py`
- Modify: `tests/ccgram/test_config.py`
- Modify: `tests/ccgram/test_cli.py`
- Modify: `tests/ccgram/test_bootstrap.py`
- Modify: `tests/ccgram/handlers/test_registry.py`
- Modify: `tests/ccgram/handlers/messaging_pipeline/test_message_queue.py`

**Interfaces:**
- Produces optional config fields `interface_bridge_enabled`, `interface_bridge_socket`, `interface_bridge_state_path`, `interface_bridge_schema_hash`, and `interface_bridge_proxy_argv`.
- Produces CLI `ccgram interface-bind-code --thread <UUID>` which refuses unless the opt-in config and private store exist; plaintext is returned once to the local caller and never logged.
- Runtime exposes `start_interface_bridge(client)`, `stop_interface_bridge()`, and `get_interface_bridge()`.

- [ ] **Step 1: Write failing config/CLI tests for disabled-by-default behavior, absolute Unix socket validation, private state mode, and one-time code output with clean logs**

- [ ] **Step 2: Run config/CLI tests and verify RED**

Run: `uv run pytest -q tests/ccgram/test_config.py tests/ccgram/test_cli.py`

- [ ] **Step 3: Implement additive config and CLI without reading or mutating legacy state when disabled**

- [ ] **Step 4: Write failing lifecycle tests that start after existing callback wiring, stop producers before queue drain, and isolate protocol failure to the direct binding**

- [ ] **Step 5: Implement runtime lifecycle and reset hooks; no daemon ownership or production cutover behavior belongs in CCGram startup**

- [ ] **Step 6: Write failing handler tests for `/bind-interface`, direct-topic text interception before window routing, acknowledgement callbacks, and legacy-topic non-regression**

- [ ] **Step 7: Write failing queue and topic-lifecycle tests for a typed direct target that bypasses window ghost/stale checks, never merges with a window task, and never reaches multiplexer cleanup or router metadata**

- [ ] **Step 8: Implement handler registration and interception using existing auth and `TelegramClient`; add a closed `target_kind` discriminator to content tasks, gate every window-only queue check on it, and settle ledger receipts from real send outcomes**

Direct callbacks must be registered before legacy callback routing can attach router metadata. The direct target may use a stable opaque queue key only when `target_kind` prevents that key from reaching the multiplexer, window store, liveness, screenshot, polling, toolbar, or recovery code.

- [ ] **Step 9: Run Task 6 tests and commit**

```bash
uv run pytest -q tests/ccgram/test_config.py tests/ccgram/test_cli.py tests/ccgram/test_bootstrap.py tests/ccgram/handlers/test_registry.py tests/ccgram/handlers/test_interface_bridge.py tests/ccgram/handlers/messaging_pipeline/test_message_queue.py tests/ccgram/interface_bridge/test_runtime.py
git add src/ccgram tests/ccgram
git commit -m "feat: wire the opt-in Interface bridge runtime"
```

### Task 7: Disposable same-thread topology proof and operator docs

**Files:**
- Create: `scripts/probe_codex_interface_topology.py`
- Create: `tests/integration/test_codex_interface_topology.py`
- Create: `docs/guides/codex-interface-bridge.md`
- Modify: `docs/providers.md`
- Modify: `.env.example`

**Interfaces:**
- Script accepts only explicit `--codex-bin`, `--scratch-root`, and `--timeout`; it creates a disposable `CODEX_HOME`, socket, fake model endpoint if needed, thread, and evidence directory under scratch.
- It refuses the real Codex home, a nonempty scratch root, a production-like socket path, or any Telegram token/config.

- [ ] **Step 1: Write failing safety-guard tests**

```python
def test_probe_refuses_real_codex_home(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("CODEX_HOME", str(Path.home() / ".codex"))
    result = runner.invoke(main, ["--scratch-root", str(tmp_path)])
    assert result.exit_code != 0

def test_probe_requires_empty_disposable_root(tmp_path) -> None:
    (tmp_path / "sentinel").write_text("keep")
    result = runner.invoke(main, ["--scratch-root", str(tmp_path)])
    assert result.exit_code != 0
```

- [ ] **Step 2: Run integration guard tests and verify RED**

Run: `uv run pytest -q tests/integration/test_codex_interface_topology.py -k 'refuses or requires'`

- [ ] **Step 3: Implement the guarded harness, public-protocol observations, content-free evidence summary, exact thread-id assertions, history hash checks, process cleanup, and no Telegram imports**

- [ ] **Step 4: Run the full scratch proof against installed Codex 0.155.1**

Run: `uv run pytest -q -m codex_topology tests/integration/test_codex_interface_topology.py`

Expected: either PASS with one UUID/one writer/multi-client/reconnect/history evidence, or an explicit UNSUPPORTED result that blocks production and names the public-protocol fact. Do not weaken or skip an unsupported assertion.

- [ ] **Step 5: Document source-only setup, schema pin refresh, attended binding, consumption semantics, retired-mirror disable plan, rollback order, and the prohibition on production binding before code redemption**

- [ ] **Step 6: Run source checks and commit**

```bash
uv run pytest -q tests/ccgram/interface_bridge tests/integration/test_codex_interface_topology.py
uv run ruff check src/ccgram/interface_bridge scripts/probe_codex_interface_topology.py tests/ccgram/interface_bridge tests/integration/test_codex_interface_topology.py
uv run pyright src/ccgram/interface_bridge scripts/probe_codex_interface_topology.py
git add scripts/probe_codex_interface_topology.py tests/integration/test_codex_interface_topology.py docs/guides/codex-interface-bridge.md docs/providers.md .env.example
git commit -m "test: prove disposable Codex Interface topology"
```

### Task 8: Owning Ansible package/config source

**Files (in isolated `china-infra` worktree):**
- Modify: `roles/telegram_bridge/defaults/main.yml`
- Modify: `roles/telegram_bridge/templates/ccgram.env.j2`
- Modify: `roles/telegram_bridge/templates/ccgram.service.j2`
- Modify: `roles/telegram_bridge/tasks/install.yml`
- Modify: `roles/telegram_bridge/README.md`
- Modify: role render/assertion tests discovered in `roles/telegram_bridge/tests/`

**Interfaces:**
- Adds an explicit source package/ref variable for a reviewed CCGram bridge commit, but defaults remain the current PyPI `ccgram==4.10.3` until a reviewable commit exists.
- Adds disabled-by-default bridge env/schema paths and managed daemon socket paths with no thread/chat/topic ids or secrets in git.
- Adds a cutover switch that removes CCGram's dependency on `tmux-work.service` only when direct binding is enabled; rollback restores the dependency and keeps legacy routes muted pending attended review.

- [ ] **Step 1: Create an isolated china-infra worktree from its clean `main` commit, preserving unrelated dirty files in the primary checkout**

- [ ] **Step 2: Write failing render tests for the default unchanged unit/env and the opt-in direct bridge variant**

- [ ] **Step 3: Run the role tests and verify RED**

Run: `make check` or the role's documented targeted render test if `make check` is broader than the role.

- [ ] **Step 4: Implement only source/config schema and documentation; do not bump the production version/ref, render credentials, run a playbook, or restart a unit**

- [ ] **Step 5: Run role checks and commit on the isolated branch**

```bash
git add roles/telegram_bridge
git commit -m "phase-9: prepare direct Codex Interface bridge config"
```

### Task 9: Full verification and review

**Files:** no new production files unless a failing check exposes a defect.

- [ ] **Step 1: Run the complete CCGram gate**

Run: `make check`

- [ ] **Step 2: Re-run the disposable topology proof after the full gate**

Run: `uv run pytest -q -m codex_topology tests/integration/test_codex_interface_topology.py`

- [ ] **Step 3: Inspect git for secrets/raw ids and production mutations**

Run: `git diff --check && git status --short && git log --oneline v4.10.3..HEAD`

- [ ] **Step 4: Run china-infra verification from its isolated worktree**

Run: `make check && git diff --check && git status --short`

- [ ] **Step 5: Obtain an independent whole-branch review against the approved design and fix all load-bearing findings**

- [ ] **Step 6: Report exact commits, test counts, topology verdict, protocol limitations, and the unchanged production state; do not merge, push, publish, deploy, bind, or send Telegram messages**
