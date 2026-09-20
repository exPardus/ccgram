# GREEN — Interface projection rereview

**Head:** `625502b4dbaaa433c103d7cdcbbfc4943f08c62c` atop `63f815f7e32e06e776b534731173a4cdd20b8879`.

**Verdict:** GREEN. Markdown splitting now backs up before an odd trailing backslash run, so each emitted part retains complete escape pairs; an adversarial matrix across capacities and reserved characters passed. Delivery receipts use a global identity HMAC plus a binding HMAC over the exact source token (itself thread/turn/item-bound), part ordinal, and receipt ID. Same-part/same-ID retry is byte-idempotent. Cross-part and cross-source reuse refuse with byte-identical state. State decoding rejects duplicate identity or binding tokens.

The exact-thread completed commentary/final filter, user/started/wrong/null/unknown/tool/worker/secret exclusions, explicit acknowledgement-only consumption, read-only binding access, and dormant retired routes remain intact.

**Checks:** Focused projector, ledger, binding, and router suites: `146 passed`; Ruff and `git diff --check` passed. Independent boundary, reuse, unchanged-state, and corrupt-decoder probes passed. No network, messages, cutover, or secrets.

**Blockers:** None.
