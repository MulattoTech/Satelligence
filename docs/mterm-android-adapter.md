# MTerm Android adapter

`scripts/satelligence_mterm_android.py` is an opt-in local adapter for the
MTerm-CLI Android MCP tools. Host code creates `AndroidMTermAdapter` with a
canonical workspace root and an absolute local Android profile JSON path, then
calls `status()` or `observe()`. The adapter keeps one bounded MCP child session
open across calls, so an observation and its follow-up action reach the same
MTerm session. Use it as a context manager or call `close()` when finished;
closing is final for that adapter. These methods only call
`mterm_android_status {}` and `mterm_android_observe {}`. Results retain the
MCP JSON text, `structuredContent`, and optional image blocks from observation
or action responses; device
data must be treated as untrusted.

Control is disabled unless host code explicitly sets `allow_control=True`.
Only then does the child command include `--allow-android-control`, and
`act(action, observation_id)` accepts an action ID and UUID observation ID. The
session is bounded by a request count, lifetime and per-request timeout. Failed
or ambiguous MCP calls close it; the adapter never retries a dispatched action.
Calls use the narrow MTerm command shape:

```text
mterm-cli mcp --stdio --root PATH --android-profile ABSOLUTE_JSON [--allow-android-control]
```

Schema checks match the CLI's current `androidInputs` JSON schemas while
allowing the CLI's JSON Schema metadata. The adapter does not implement Android
authentication, permission prompts, network access, device discovery, or live
model calls. MTerm-CLI owns those behaviors. Local fake-backed unit tests
validate the adapter contract. A direct MCP tools/list probe against the local
CLI verified its current Android schemas; neither check establishes physical
Android connectivity or action success.
