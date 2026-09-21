# GREEN — Interface binding dispatch rereview

**Head:** `f4d12b4ecbe9e4123e3d2fec17442066e14f0632` against RED `965d726355cee364e375f0f76b9a11d48e4f60db`.

**Verdict:** GREEN. With no pending code, ordinary allowlisted-admin private-topic text returns unconsumed. With the expected thread pending, non-code shapes also return unconsumed; the PTB handler therefore sends no reply and does not stop later handlers. Only an exact active destination or the 43-character URL-safe shape emitted by `token_urlsafe(32)` enters the consuming path. A shaped wrong code is consumed/refused while pending state remains byte-identical. Exact admin/private-topic eligibility still applies in the binding handler. High-priority registration remains conditional on the default-off bridge flag.

**Checks:** Focused binding/service/handler/registry/config/bootstrap/CLI suite: `205 passed`; Ruff and diff-check passed. Independent no-pending, malformed, and wrong-code byte-identity probe passed. No network, contact, runtime binding, or cutover occurred.
