# RED — Interface production-readiness guide

**Head:** `6dae5b13be39b5fa8affe218fe42ff7a9e76f203`

**Verdict:** RED; implementation checks pass, but this documentation-only head contains two reproducibility/input-contract blockers.

1. The guide requires exactly 64 **lowercase** hexadecimal key characters. `issue_binding_code` checks length then calls `bytes.fromhex`, so an uppercase 64-character key is accepted. Enforce lowercase or state the actual case-insensitive contract.
2. The advertised `uv run pytest ...` command fails in a fresh exact-head worktree before collection: `pytest_asyncio` is in optional extra `dev`, not the default dependency group. The same focused paths pass with `uv run --extra dev pytest ...`; document that command or a prerequisite sync.

Verified otherwise: private regular-file/mode checks; exact idle/admin/private-topic routing; non-consuming wrong-admin/type/code refusal; single-use/replay protection; label-plus-keyed-fingerprint confirmation; locked sole-producer cutover; direct-I/O-first rollback; durable binding/ingress/projection restart state; visible commentary/final filtering; and dormant serialized legacy routes. The guide truthfully keeps production NO-GO and names missing wiring/recovery.

Tests: corrected focused suite 330 passed; exact diff-check passed. No network, Telegram contact, provider, live binding, message, or cutover action occurred.
