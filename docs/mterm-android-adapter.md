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
model calls. MTerm-CLI owns the Android session. On Windows the adapter closes
the input pipe before forcing launcher cleanup so the Node host behind a
command wrapper can exit. After an uncertain action, inspect the device before
opening another session.

On 2026-12-12 a local Windows test used the compiled CLI and a private
1080 × 1920 portrait profile on the Google Play Games Developer Emulator.
The Python adapter observed Home, opened Settings, verified Settings,
closed it and verified Home. Status reported zero remaining actions and
control off. A separate invalid action test confirmed that the failed
session did not reopen and the child host exited. The checks covered the
adapter and emulator only. Live chat integration, physical devices and
other app layouts still require qualification.
