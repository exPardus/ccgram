# RED — Interface runtime wiring review

**Head:** `5f8bb2f1ce1be309c39c623ab3a7e934cc51196c`.

**Verdict:** RED. Default-off opt-in, exact active destination, one leased client before protocol bootstrap, direct queue isolation, visible-only projection, delivery-versus-consumption receipts, durable v1/v2 rollback, and active restart/reconnect/backfill refusal are otherwise supported.

**Blocker:** Before a binding exists, `InterfaceBridgeService.handle_text()` sends every allowlisted-admin private-topic text to `_handle_binding()`. Every binding refusal is returned as `consumed=True`; the group `-2` PTB handler then raises `ApplicationHandlerStop`. A fake no-pending probe with ordinary text returned `{'consumed': True, 'refused': True}`. Thus unrelated legacy admin traffic is suppressed before a recognized binding or cutover, contrary to the handler's stated precedence boundary. Consume only an exact active destination or a recognized pending binding attempt; ordinary text must fall through.

**Checks:** Focused offline bridge/config/bootstrap/queue/router/integration suite: `543 passed`; Ruff and diff check passed. The independent fake probe reproduced the blocker. No network, contact, bind, cutover, provider, or secret action occurred.
