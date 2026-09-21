# Codex Interface bridge: production-binding readiness

## Reviewed source

- Binding, protocol, projection, ingress, and offline topology base: `9c39734b`.
- Offline operator/runtime surface: `a7f15bc610b9057a02819a15fda2eef844cc5d0e`.
- The topology proof is fake-provider only. It does not authorize or prove a live Telegram or app-server cutover.

Production status is **NO-GO** while any blocker in [Remaining blockers](#remaining-blockers) is open. Do not issue a code as a rehearsal against production: issuing changes the private binding store by creating a pending code.

## Private inputs

Provision three local files outside the repository and shell history:

1. An existing binding-state file created by `BindingStore.create`, mode `0600`.
2. A mode-`0600` HMAC key file containing exactly 32 bytes as 64 lowercase hexadecimal characters.
3. A mode-`0600` thread file containing the exact canonical Interface thread UUID.

Do not put a raw thread ID, key, binding code, user ID, chat ID, or topic ID in Git, a command argument, a service unit, or logs. The command refuses symlinks, non-regular input files, permissive input modes, an unsafe/corrupt state file, and malformed key or thread data.

## One attended code command

After the remaining blockers are closed and the exact source head has been verified, the local operator command is:

```bash
ccgram interface-bind-code \
  --binding-state "$CCGRAM_INTERFACE_BINDING_STATE" \
  --hmac-key-file "$CCGRAM_INTERFACE_BINDING_HMAC_KEY_FILE" \
  --thread-id-file "$CCGRAM_INTERFACE_THREAD_ID_FILE"
```

Run it once in the attended operator terminal. The plaintext code is printed once and is never persisted or logged by CCGram. Its digest is stored atomically in the private state. The code expires exactly ten minutes after issue, is single-use, and becomes unavailable after a successful redemption. Issuing another code replaces the prior pending code.

## Attended redemption and confirmation

Redemption must come from a new, unedited, unforwarded plain-text message sent by an existing configured administrator in the intended private chat and exact topic. Bot messages, channel posts, non-private chats, wrong users, wrong chats/topics, media, replays, expired codes, and altered codes fail without binding. A rejected origin or a busy Interface does not consume an otherwise valid code.

Before redemption, the runtime requires the configured pending thread and the independently observed Interface thread to match exactly and report `idle`, with no active turn or active flags. It then performs one locked transaction that:

1. redeems the code;
2. binds the exact thread and destination;
3. checks that the direct thread will be the only post-cutover producer;
4. records every matching retired route;
5. installs the dormant-route overlay without deleting or rewriting the serialized route.

The success response contains recognizable, human-supplied Telegram metadata in this form:

```text
Private account <account label> · topic <topic label> · destination <12-character fingerprint>
```

The operator must compare both labels with the open Telegram destination before accepting the result. The response and normal logs contain no raw destination or thread IDs.

## Runtime boundaries

- Authenticated Telegram text is HMAC-deduplicated and ordered. An idle thread receives one `turn/start`; an exact active turn receives one `turn/steer` with `expectedTurnId`. Busy or ambiguous state fails closed without fallback.
- Egress accepts only exact-thread completed assistant `commentary` and `final_answer` items. Started, system, developer, reasoning, tool, worker, user, and wrong-thread items do not project.
- Delivery acknowledgement and consumption acknowledgement remain separate durable transitions.
- Codex 0.155.1 has no typed, authenticated desktop-human origin. Desktop-origin user messages are never mirrored. V1 therefore provides Telegram user ingress plus assistant commentary/final egress, not a complete mirror of desktop conversation turns.

## Retired route and rollback

Cutover never deletes the retired route or its history. Its serialized `@3` mapping remains intact under a private disabled-route overlay.

Rollback order is strict:

1. Stop accepting new direct-topic ingress.
2. Independently observe the exact Interface thread as idle.
3. Call `rollback_to_retired_route`; it first quiesces all direct runtime methods, durably disables direct startup in the private binding state, then removes the dormant overlay.
4. Verify the preserved retired route resolves again and the direct runtime rejects ingress and projection.
5. Preserve the binding state and ledgers for investigation; delete nothing. A restart reads the durable disabled state, restores the preserved legacy route, and does not start a direct writer.

The binding and retired-route history remain present after rollback. Reactivation requires a separately reviewed attended state transition; changing the environment switch alone cannot silently re-enable the direct writer.

## Remaining blockers

1. Historical reconnect/backfill is not supported. An active-binding cold restart or incomplete projection ledger refuses startup instead of guessing, replaying, or creating a second writer.
2. Telegram delivery acknowledgements are durable and remain distinct from consumption acknowledgements. No authenticated Telegram consumption signal is wired, so consumption remains `unknown`.
3. Private-file provisioning and service-unit ownership have not been added to the owning deployment repository.
4. Validation is offline with fake transports. No live Codex root, Telegram destination, or production service has been exercised.

Until all four are closed and re-reviewed, do not run the code command against production, redeem a code, enable the direct runtime, mute a live route, or stop the retired mirror.

## Reproducible evidence

```bash
uv run --extra dev pytest -q \
  tests/ccgram/test_cli.py \
  tests/ccgram/interface_bridge \
  tests/ccgram/handlers/test_interface_bridge.py \
  tests/ccgram/handlers/test_interface_delivery.py \
  tests/ccgram/handlers/test_registry.py \
  tests/ccgram/test_bootstrap.py \
  tests/ccgram/test_config.py \
  tests/ccgram/handlers/messaging_pipeline/test_message_queue.py \
  tests/ccgram/test_thread_router.py \
  tests/integration/test_codex_interface_offline_topology.py

uv run ruff check \
  src/ccgram/interface_bridge \
  src/ccgram/handlers/interface_bridge.py \
  src/ccgram/handlers/interface_delivery.py \
  tests/ccgram/interface_bridge \
  tests/ccgram/handlers/test_interface_bridge.py \
  tests/integration/test_codex_interface_offline_topology.py

uv run pyright \
  src/ccgram/interface_bridge \
  src/ccgram/handlers/interface_bridge.py
```
