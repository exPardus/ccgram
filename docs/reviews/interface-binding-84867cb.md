# RED — Interface binding Task 2 rereview

**Head:** `84867cbc21b6e13c28fc7f9080d90ebb26ec16e8`

**Verdict:** RED. The two `6fd1802` corruption paths are fixed: issue-after-bind and pre-issued redemption refuse without changing bytes; pending/active/redeemed exclusivity is validated. Scoped-route redemption now commits the binding, retired-route preimages, producer check, and predicate under one store lock. Conflict rollback, serialized router history, and scoped restart behavior pass.

**Blocker:** the atomic planner compares raw `(chat_id, topic_id)`. `ThreadRouter` gives legacy private routes stored as `(user_id, chat_id=None, topic_id)` an effective chat of `user_id`. Therefore a sole implicit legacy `@3` route is incorrectly rejected as not owning the destination. Worse, with scoped `@3` plus implicit legacy `@4` for the same effective private chat/topic, redemption succeeds, disables `@3`, and leaves `@4` routable beside the direct producer. The local probe returned `@4` after cutover. Normalize legacy effective chat identity in both ownership and remaining-producer checks, then add both regressions.

**Checks:** focused binding/router/session suite: `252 passed`; Ruff passed; Pyright: 0 errors; diff check passed. No messages, network, cutover, secrets, or runtime actions.
