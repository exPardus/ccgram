# GREEN — Interface ingress review

**Head:** `ee7970c2b70a01d6379ec5f7bab4748c70ef1359` atop `2b4b56236bb2272e5c6e3e212ef2539429cb7dd4`.

**Verdict:** GREEN. Admission requires the exact active private destination, bound user plus supplied allowlist, and a new plain-text message; wrong, edited, forwarded, bot, channel, desktop, tool, and retired-route inputs drop without state or RPC. The 0600 atomic locked ledger persists only HMAC provenance/content/turn tokens, enforces global order, replay idempotence, conflict refusal, and one dispatch claim.

Idle starts once; active steers once with the observed exact `expectedTurnId`. Busy, ambiguous, unavailable, and request-error paths refuse without fallback. Cancellation, protocol loss, and orphaned restart claims become nonretryable indeterminate. Only refused entries obtain a new next-turn client ID. Observation requires the matching bound thread, HMAC-derived client ID, and acknowledged turn.

**Checks:** focused ingress suite `28 passed`; Ruff, Pyright, py_compile, and diff check passed offline under fail-fast provider stubs. Independent cancellation/restart and start/steer request-error probes passed with one RPC and no fallback.

**Blockers:** None. No network, messages, cutover, or provider process.
