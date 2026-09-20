# Task 1 report: Typed Codex app-server protocol client

## Status

Complete on `feat/codex-interface-bridge`.

Commits:

- `515032a feat: add typed Codex app-server client`
- `a2ca994 fix: harden Codex protocol validation`

## Delivered

- Added `ccgram.interface_bridge.protocol` with opaque `ThreadId`, `TurnId`,
  and `ItemId` types; frozen protocol dataclasses; and a closed decoder for the
  stable Codex app-server 0.155.1 notification envelope.
- Decodes completed/started items, thread status changes, and turn lifecycle
  notifications. It accepts every pinned stable `ThreadItem` tag, preserves
  `agentMessage` and `userMessage` as distinct typed items, and reduces all
  nonprojectable item variants to `ExcludedThreadItem` after validating their
  exact top-level schema shape and closed enum values.
- Handles generated-schema optional fields correctly: nullable/omitted agent
  message fields, optional `clientId`, optional text `text_elements`, optional
  Turn fields with `itemsView="full"` default, and optional integer envelope
  `emittedAtMs`.
- Rejects `jsonrpc`, server requests, unknown notification methods, unknown
  item/status/phase/input variants, unexpected fields, malformed scalar types,
  and invalid required fields with content-free `ProtocolFault` messages.
- Added `CodexAppServerClient`, which owns a real proxy subprocess; performs
  ordered `initialize` then bare `initialized`; emits only stable,
  nonexperimental read/resume/list/start/steer payloads; correlates concurrent
  numeric request IDs; buffers typed notifications; drains stderr; pauses on
  malformed frames, duplicate/unsolicited response IDs, server requests, and
  EOF; and gracefully closes/terminates/reaps its child.
- Validates every method-specific response before settling its request future:
  full initialize, read, resume, item-page, turn-start, and turn-steer shapes;
  full stable Thread/Turn contents; and item-page entries decoded through the
  same closed `ThreadItem` decoder as notifications. Empty mappings cannot
  acknowledge start or steer.
- Treats list cursors as independently optional and nullable. It requires only
  `data`, defaults omitted cursors to `None` through normal mapping access, and
  rejects non-object entries or invalid nested items.
- Keeps cancelled request IDs as explicit tombstones until their exact late
  response arrives. The reader consumes and validates that response without
  settling a cancelled future, while duplicate and unsolicited IDs remain
  protocol faults.
- Bounds stdin closure, graceful wait, terminate, kill, reap, and stream-task
  cleanup. Cancellation of a caller waiting for `close()` no longer abandons
  the owned cleanup task.
- Validates pinned nested message and excluded-item schemas, including image
  detail, text elements and byte ranges, memory citations, async questions,
  function outputs, command actions, file changes, MCP results, dynamic
  content, collaboration states, web actions, and image-generation failures.
  Only schema-declared unconstrained JSON fields remain opaque.
- Pins the reviewed 0.155.1 generated-schema manifest hash
  `0e8d8c9d679fee54544f595d779e37156ad413e3f253404412a9752cdec6e44a`.
  A different expected hash refuses before process spawn.
- Added content-free fixture provenance and contract metadata for tag
  `rust-v0.155.1` / peeled commit
  `be2951ea34f0d295ed0becf97079f92fa5f6950e`.

## TDD evidence

The production package did not exist when the first protocol tests ran:

```text
uv run pytest -q tests/ccgram/interface_bridge/test_protocol.py
ERROR tests/ccgram/interface_bridge/test_protocol.py
ModuleNotFoundError: No module named 'ccgram.interface_bridge'
1 error in 0.53s
```

After the protocol implementation, the first decoder cycle passed 15 tests.

The client tests were then added before `client.py`:

```text
uv run pytest -q tests/ccgram/interface_bridge/test_client.py
ERROR tests/ccgram/interface_bridge/test_client.py
ModuleNotFoundError: No module named 'ccgram.interface_bridge.client'
1 error in 0.55s
```

The first framed-client implementation passed 9 real-subprocess tests. A
schema audit then added omitted-field and excluded-item mutation tests. The RED
run failed 18 cases for exactly the missing optional/default handling and
under-validated known item shapes; those tests passed after the decoder was
tightened. A final lifecycle review added a malformed correlated-response
test. Its RED run timed out because the pending waiter was removed too early;
the response validator now retains the waiter until validation succeeds, so a
protocol pause fails it deterministically.

Review round 1 added all reported regressions before changing production code.
The focused RED run used the real proxy subprocess and produced:

```text
29 failed, 65 passed, 1 error in 5.05s
```

The failures reproduced incomplete per-method response checks, both cursor
omissions, scalar page entries, `phase: {}` escaping as `TypeError`, invalid
nested image/question/message/excluded variants, cancellation followed by a
late response, and an unbounded `stdin.wait_closed`. Production changes were
then made until this exact set was green.

## Verification

Fresh review-round completion gate:

```text
uv run pytest -q tests/ccgram/interface_bridge/test_protocol.py tests/ccgram/interface_bridge/test_client.py
110 passed in 2.78s

uv run ruff check src/ccgram/interface_bridge tests/ccgram/interface_bridge
All checks passed!

uv run pyright src/ccgram/interface_bridge
0 errors, 0 warnings, 0 informations

uv run ruff format --check src/ccgram/interface_bridge tests/ccgram/interface_bridge
5 files already formatted

git diff --check
exit 0
```

A repository-wide `uv run pytest -q` was already running when the supervisor
reported the shared disk at 95% and directed focused Task 1 validation only.
It was interrupted at 94%: `7108 passed, 30 skipped, 6 failed` in 207.25s.
The six observed failures were the three documented environment-coupled
Herdr/tmux tests in `tests/ccgram/test_hook_provider_events.py` and three
documented external Claude lifecycle timeouts. No Interface bridge test failed.
The remaining predeclared external-agent tail was not run to completion after
the supervisor's resource directive.

## Self-review

- Confirmed every outbound object omits `jsonrpc`; `initialized` is a bare
  notification; `thread/resume` sends only `threadId` plus
  `excludeTurns: true`; `turn/start` and `turn/steer` use the pinned text input
  shape and no runtime overrides.
- Confirmed response validation occurs before removing a pending waiter, so
  every protocol fault settles all in-flight requests.
- Confirmed a caller-cancelled request retains only its correlation tombstone;
  its late result is validated and consumed without `InvalidStateError`, and a
  subsequent resume request succeeds on the same reader.
- Confirmed duplicate response IDs remain detectable after a request has
  completed, and EOF/malformed input makes later requests fail immediately.
- Confirmed tests use a real Python subprocess over newline-delimited stdio;
  mocks do not replace framing, buffering, or lifecycle behavior.
- Confirmed a real subprocess is reaped within the configured bound when its
  `StreamWriter.wait_closed()` is replaced by a coroutine that never returns.
- Confirmed the committed fixture contains no conversation content, local
  thread IDs, credentials, or production mappings.
- Removed the disposable downloaded Codex 0.155.1 source checkout used for the
  schema comparison.

## Concerns and limits

- The stable protocol has no runtime schema-hash negotiation. The client can
  compare only the configured expected hash with its reviewed built-in pin;
  deployment must refresh that configured hash and this contract together on
  a Codex upgrade.
- The reviewed Task 1 surface is fully validated by handwritten decoders, but
  the generated 0.155.1 schema is substantially larger. Expanding the bridge
  to additional methods should generate validators from the pinned schema (or
  add a generated-code strategy) instead of duplicating more nested variants
  by hand; otherwise future schema refreshes carry a material drift risk.
- The full repository suite remains red by its documented environment baseline
  and the resource-directed run was intentionally interrupted. Per the review
  instruction and 95% disk/Tap-gate constraint, round 1 ran only the focused
  Task 1 tests, Ruff, Pyright, formatting, and whitespace checks. Those gates
  are fully green.
