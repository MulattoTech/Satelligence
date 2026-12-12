# MTerm Android adapter

`scripts/satelligence_mterm_android.py` is an opt-in local adapter for the
MTerm-CLI Android MCP tools. Host code creates `AndroidMTermAdapter` with a
canonical workspace root and an absolute local Android profile JSON path, then
calls `status()` or `observe()`. These methods only call
`mterm_android_status {}` and `mterm_android_observe {}`. Results retain the
MCP JSON text, `structuredContent`, and any observation image blocks; device
data must be treated as untrusted.

Control is disabled unless host code explicitly sets `allow_control=True`.
Only then does the child command include `--allow-android-control`, and
`act(action, observation_id)` accepts a bounded action string plus a UUID
observation ID. Calls use the narrow MTerm command shape:

```text
mterm-cli mcp --stdio --root PATH --android-profile ABSOLUTE_JSON [--allow-android-control]
```

The adapter does not implement Android authentication, permission prompts,
network access, device discovery, or live model calls. MTerm-CLI owns those
behaviors. The local fake-backed unit tests validate the adapter contract only;
they do not establish physical Android connectivity or action success.
