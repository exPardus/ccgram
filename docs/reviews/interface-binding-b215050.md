# RED — Interface binding Task 2

**Head:** `b215050bc522023c57ab460cd4640372694f3cbe`

**Verdict:** RED. Exact private user/chat/topic binding, single-use HMAC code redemption, concurrent-winner behavior, and serialized legacy-route/history preservation are sound. The route overlay remains dormant across reload and reconciliation; no runtime producer, Telegram cutover, or old-mirror deletion is introduced.

**Blockers:** `issue_code()` after a successful bind preserves `active_binding` while replacing its spent pending code with an unspent code. It returns success and writes state that every subsequent read rejects as corrupt. `redeem_code()` also accepts `now < issued_at`, writes `spent_at` before issuance, returns an active binding, then makes the store unreadable. Both writes violate the decoder's own state invariants instead of rejecting before mutation. Add invariant-preserving guards and regression tests. The proposal's one-locked-transaction cutover remains unimplemented: redemption and legacy-route disabling commit separately, while the zero/one-producer check is advisory.

**Checks:** focused binding/router/session tests: `246 passed`; Ruff passed; Pyright: 0 errors; diff check passed. Two local invariant probes reproduced both corrupt-state paths. Ordering/dedupe/ack, output projection, Telegram ingress, and desktop-origin filtering remain later-task surfaces and are not wired at this head.
