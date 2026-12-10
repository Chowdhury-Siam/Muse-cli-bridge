# Context management — local optimization update

This update reduces repeat traffic between OpenCode (or another compatible harness) and Muse while retaining the upstream one-terminal-thread design for the default endpoint. See [project routing](project-routing.md) for opt-in separate project threads. It does not change Muse's gateway, authentication, token accounting, or the user's Windows startup configuration.

## What changes

- A successful turn records the active remote thread, a hashed local session key, a hash and length of the local request transcript, up to eight message fingerprints, the fingerprint of the assistant reply returned to the client, and the compact tool-protocol fingerprint. No conversation text, tool output, API keys or cookies are written to this record.
- An extending transcript sends only the new messages. The exact assistant reply already delivered by the bridge is omitted, including a matching assistant tool call. Unrecognized assistant messages are retained. Tool results retain the tool name and content.
- Short user-only follow-ups need no protocol, role prefix, or reset marker when the context and tool set are unchanged, even when tools are available.
- Tool protocol priming is reused on the same remote thread across process restarts. A changed compact protocol or replacement thread requires another prime. System/developer boilerplate continues to be omitted as in upstream.
- A trimmed transcript can continue from a proven overlap of at least three message fingerprints ending in the known assistant reply. For an unrecognized rewrite, summary, switched conversation or newly created thread, V3 uses the configured [history-import mode](history-import.md). Compact (default) forwards a bounded excerpt of older plain-language context, Fresh omits it, and Full preserves V2 replay. All modes retain the active request and its following tool chain. Ambiguous tool boundaries conservatively retain the transcript.
- State advances only after a complete remote response. The bridge serializes remote sends in the single shared thread; it does not start another thread for each client conversation. If a failed send reached Muse before the failure, the next retry can still duplicate that message because no delivery receipt can be guaranteed.
- Terminal ANSI formatting is stripped from tool-result text before the existing 8,000-character cap. No arbitrary source lines, file data or tool names are filtered.
- Windows stream-helper discovery checks `python.exe` beside `muse-cli.exe` when applicable. An abruptly terminated stream helper reports its process exit code. The existing `MUSE_STREAM_CMD` override still works.

## Stored state

`~/.local/state/muse-cli-bridge/context-v1.json` (on Windows, `%USERPROFILE%\.local\state\muse-cli-bridge\context-v1.json`) is a small versioned JSON record. Writes are atomic and best effort. The record is fingerprint-only, not an encrypted transcript; keep it local and private. The original `thread.json` and effort settings are untouched. A missing, corrupt or mismatched record is handled conservatively by rebuilding context on the next turn.

To deliberately reset the bridge's context, stop its server, remove only `context-v1.json`, and restart it. The next request will re-prime and import the client transcript according to the configured history mode. This does **not** delete Muse chat history, change credentials, or create another thread. It can also be used if Muse no longer remembers the tool protocol. If the record cannot be written, the in-process optimization still works, but may be lost after restart.

## Limits

- The default endpoint still uses one shared remote chat. Only its active local transcript is optimized; switching among projects can require a new history import. Explicit project routes maintain separate thread and context records. `X-Muse-Session` distinguishes local contexts when supplied by a client. If a client does not send a stable session ID, transcript fingerprints are the fallback; identical transcripts cannot be reliably distinguished. Session IDs alone do not provide independent per-project remote memory or isolation.
- On the first request after installing the update, there is no persisted fingerprint for historical turns from the original bridge. A one-time tool-protocol prime and configured historical import may be expected. Previously posted Muse messages cannot be removed by this update.
- Server-side Muse memory, tool execution count and real token usage remain outside the bridge's control. Usage remains reported as zero by the API, not because requests are free of token consumption.
- System/developer content is still omitted under upstream's existing policy; this update does not add support for images, arbitrary rich attachments, native tool calling, or independent parallel Muse conversations.
- A client disconnect, an interrupted delivery, or external writes to the shared Muse chat can invalidate assumptions about continuity. Do not run multiple bridge servers against the same thread/state file simultaneously. Reset the context record if the agent's context appears inconsistent.

## Upgrade an existing Windows installation

The updated ZIP is a source distribution, not a new installer. If you already have a working Muse CLI venv, OpenCode configuration and scheduled task, replace **only** `harness/muse_shim.py` in the installed project. Preserve `.venv`, `Start-Muse.ps1`, saved cookies, existing scheduled task, and the default terminal host that is working on your machine.

1. Stop ongoing OpenCode requests. Stop the `Muse AI Bridge` scheduled task, and make sure no manual shim is listening on port 8787.
2. Back up the currently installed `harness/muse_shim.py` under a new filename (e.g. `muse_shim.py.before-context-fix`). Copy the new `harness/muse_shim.py` into the installed `harness` directory.
3. Run `.\.venv\Scripts\python.exe -m py_compile harness\muse_shim.py` from the installed root. Restore the backup if compilation fails.
4. Restart the same scheduled task. Check `/v1/models`, then send two distinct messages in the same OpenCode conversation. The first may contain the protocol; the follow-up should contain only the new text, assuming matching history. Restart the task and send a third message in that conversation to check persistent state. Also test a small file-read request before relying on the update for real work.

If rollback is needed, stop the task, restore the backed-up Python file, and start the task. The original version ignores the new context record. Before upgrading again after using the old bridge, delete only the new context record while the bridge is stopped, so stale tracking is not reused.

## Tests

From the source root: `python -m unittest discover -s tests -v`.
The tests use local HTTP, mock transports and a stub streaming subprocess, not a live Muse account. They cover normal and post-restart follow-ups, tool results, tool changes, context switching, trimmed and rewritten history, failed sends, deleted-thread recovery, concurrent requests, bounded history import in all three modes, active tool chains, project-switch streaming, and real SSE framing. The suite explicitly isolates all test state from the installed user profile, including Windows.
