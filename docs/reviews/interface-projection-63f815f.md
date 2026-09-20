# RED — Interface projection review

**Head:** `63f815f7e32e06e776b534731173a4cdd20b8879` atop `1a4aaf8aa25d0c1408bcb5aa6bed4b3bbe93563a`.

**Verdict:** RED. Exact-thread completed assistant commentary/final filtering, exclusion of user/started/wrong/null/unknown/tool/worker items and secrets, binding read-only behavior, dormant retired routes, atomic 0600 state, source dedupe/conflict, ordering, and explicit consumption acknowledgement are otherwise supported.

**Blockers:**
1. `_split_text` can hard-split between Markdown escape `\` and its reserved character. A focused probe split `xxxxxxx\*tail` into `('xxxxxxx\\', '*tail')`; the parts are not independently safe Telegram Markdown.
2. The ledger accepts one delivery receipt for multiple part ordinals (and sources). A two-part probe reused `same-telegram-message` twice and classified the item `delivered`, so per-part delivery is not independently evidenced.

**Checks:** Focused projector/ledger plus binding/router suites: `143 passed`; Ruff and `git diff --check` passed. No network or messages.

**Next:** Split only at Markdown-safe boundaries and bind each delivery receipt uniquely to one source/part, with conflict tests.
