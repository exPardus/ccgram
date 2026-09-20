# GREEN — Offline Interface topology proof

**Source head:** `1dfe8e672f0323734db25f6018daf46dc19b3aa6`.

**Verdict:** GREEN. A disposable test root binds one synthetic authenticated private destination to one synthetic Interface thread. Both supported ingress decisions are exercised independently: an idle observation produces exactly one `turn/start` request and an exact active-turn observation produces exactly one `turn/steer` request. Replayed Telegram provenance produces no second request.

Only completed assistant `commentary` and `final_answer` items from the exact thread become delivery payloads. Started, desktop user, tool, wrong-thread, and retired-writer items drop. Commentary and final retain sequence 1 then 2; per-part delivery receipts and explicit consumption acknowledgements survive reconstruction of every private store. Ingress observation and dedupe also survive reconstruction.

The accepted binding rejects a reported second producer. Its persisted disabled-route overlay keeps the retired `@3` route dormant before and after restart. No runtime route, provider process, Telegram client, socket, network, installed Codex home, credential, or production state is used.

**Command:** `uv run pytest -q tests/integration/test_codex_interface_offline_topology.py`

**Checks:** offline proof `2 passed`; combined Interface bridge, topology, and router regression `286 passed`; Ruff, Pyright, and diff checks passed.

**Scope:** This proves the reviewed source state machine over an in-process fake provider. It deliberately makes no claim about live app-server rehosting, a real Telegram delivery, or production cutover.
