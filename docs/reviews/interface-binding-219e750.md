# GREEN — Interface binding Task 2 final rereview

**Head:** `219e7504906a2ce6c9b5c178d967e7fac43383cf`

**Verdict:** GREEN for Task 2 source scope. Effective private destinations now canonicalize a legacy `chat_id=None` to `user_id` for both retired-route ownership and remaining-producer checks. A sole implicit `@3` route binds and retires in the same locked transaction, preserves serialized router bytes, and remains dormant after store/router reconstruction and predicate reinstall. A scoped `@3` plus implicit `@4` at the same effective chat/topic refuses; store bytes and router serialization remain identical.

The prior RED gates remain closed: issue-after-bind and pre-issued redemption refuse without mutation; pending/active/redeemed state is exclusive; wrong producer and alternate route conflicts roll back; exact thread/user/chat/topic identity, single-use code behavior, route preimages, restart reconciliation, offsets/display/history preservation, and dormant legacy routing pass. No runtime producer or cutover is introduced.

**Checks:** focused binding/router/session suite: `254 passed`; independent implicit-bind/restart, duplicate-conflict byte rollback, and pre-issued-refusal probes passed; Ruff passed; Pyright: 0 errors; diff check passed. No network, messages, cutover, secrets, or runtime actions.
