# Context management — local optimization update

This update reduces repeat traffic between OpenCode (or another compatible harness) and Muse while retaining the upstream one-terminal-thread design for the default endpoint. See [project routing](project-routing.md) for opt-in separate project threads. It does not change Muse's gateway, authentication, token accounting, or the user's Windows startup configuration.

## What changes

- A successful turn records the active remote thread, a hashed local session key, a hash and length of the local request transcript, up to eight message fingerprints, the fingerprint of the assistant reply returned to the client, and the compact tool-protocol fingerprint. No conversation text, tool output, API keys or cookies are written to this record.
- An extending transcript sends only the new messages. The exact assistant reply already delivered by the bridge is omitted, including a matching assistant tool call. Unrecognized assistant messages are retained. Tool results retain the tool name and content.
- Short user-only follow-ups need no protocol, role prefix, or reset marker when the context and tool set are unchanged, even when tools are available.
- V5 tracks the tool protocol in a separate persistent record. New local conversations and lost transcript records do not invalidate a known remote catalog; changes send incremental updates, while a replacement thread requires a new prime. See [V5 protocol](v5-protocol.md). System/developer boilerplate continues to be omitted as in upstream.
- A trimmed transcript can continue from a proven overlap of at least three message fingerprints ending in the known assistant reply. For an unrecognized rewrite, summary, switched conversation or newly created thread, V3 uses the configured [history-import mode](history-import.md). Compact (default) forwards a bounded excerpt of older plain-language context, Fresh omits it, and Full preserves V2 replay. All modes retain the active request and its following tool chain. Ambiguous tool boundaries conservatively retain the transcript.
- State advances only after a complete remote response. The bridge serializes remote sends in the single shared thread; it does not start another thread for each client conversation. If a failed send reached Muse before the failure, the next retry can still duplicate that message because no delivery receipt can be guaranteed.
- Terminal ANSI formatting is stripped from tool-result text before the existing 8,000-character cap. No arbitrary source lines, file data or tool names are filtered.
- Windows stream-helper discovery checks `python.exe` beside `muse-cli.exe` when applicable. An abruptly terminated stream helper reports its process exit code. The existing `MUSE_STREAM_CMD` override still works.

## Stored state

`~/.local/state/muse-cli-bridge/context-v1.json` (on Windows, `%USERPROFILE%\.local\state\muse-cli-bridge\context-v1.json`) is a small versioned JSON record. Writes are atomic and best effort. The record is fingerprint-only, not an encrypted transcript; keep it local and private. The original `thread.json` and effort settings are untouched. A missing, corrupt or mismatched record is handled conservatively by rebuilding context on the next turn.

To reset transcript tracking, stop the server, back up and remove only `context-v1.json`, then restart. V5 preserves a valid `protocol-v1.json`. If Muse forgets its tool protocol, back up and remove both records to force re-initialization; preserve the mapped thread and credentials. This does **not** delete Muse chat history. See [V5 diagnostics and reset](v5-protocol.md). Unwritable state is logged and may cause replay later.

## Limits

- The default endpoint still uses one shared remote chat. Only its active local transcript is optimized; switching among projects can require a new history import. Explicit project routes maintain separate thread and context records. `X-Muse-Session` distinguishes local contexts when supplied by a client. If a client does not send a stable session ID, transcript fingerprints are the fallback; identical transcripts cannot be reliably distinguished. Session IDs alone do not provide independent per-project remote memory or isolation.
- A first request without compatible persisted state may require a one-time prime and configured historical import. V5 can adopt a matching V4 fingerprint on the same thread. Previously posted Muse messages cannot be removed by this update.
- Server-side Muse memory, tool execution count and real token usage remain outside the bridge's control. Usage remains reported as zero by the API, not because requests are free of token consumption.
- System/developer content is still omitted under upstream's existing policy; V4 adds optional native inline image input and emulated read-only tool batches. Arbitrary attachments, native Meta tool calling and independent parallel Muse sends remain unsupported. See [V4 features](v4-features.md).
- A client disconnect, an interrupted delivery, or external writes to the shared Muse chat can invalidate assumptions about continuity. Do not run multiple bridge servers against the same thread/state file simultaneously. Reset the context record if the agent's context appears inconsistent.

## Upgrade an existing Windows installation

Update all tracked source files together from your trusted Git repository, including the streaming helper and supervisor in V4. Preserve `.venv`, `Start-Muse.ps1`, saved cookies, the existing scheduled task, and the working default terminal host. Follow [the V4 setup guide](v4-features.md) and [V5 upgrade notes](v5-protocol.md), not the historical single-file context patch procedure. Stop the bridge before applying a manual update and verify the port is free. Run the regression suite, restart, test consecutive messages and a tool call, and test persistence after restarting again.

If you roll back to a version that ignores or changes the context record, stop the bridge first. When upgrading again, reset only the affected context fingerprint record if tracking appears inconsistent; preserve the thread mapping and authentication.

## Tests

From the source root: `python -m unittest discover -s tests -v`.
The tests use local HTTP, mock transports and a stub streaming subprocess, not a live Muse account. They cover normal and post-restart follow-ups, tool results, tool changes, context switching, trimmed and rewritten history, failed sends, deleted-thread recovery, concurrent requests, bounded history import in all three modes, active tool chains, project-switch streaming, and real SSE framing. The suite explicitly isolates all test state from the installed user profile, including Windows.

V6 verifies missing sessions before changing thread mappings and preserves the last successful context and protocol records during transient errors. See [V6 thread recovery](v6-recovery.md).
