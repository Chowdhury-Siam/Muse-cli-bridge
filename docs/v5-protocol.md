# V5 — Persistent tool protocol

V5 addresses large first messages when a new OpenCode chat uses an existing Muse thread, and unnecessary tool priming after a bridge restart. It builds on V4 without changing the image transport, parallel-call parser, updater, authentication, project endpoints or Windows launcher.

## Two independent state records

- `context-v1.json` tracks the last successful local transcript and assistant reply fingerprints, as in V4. A local conversation switch can still require a short reset marker and bounded history import.
- `protocol-v1.json` tracks the actual Muse thread ID, a protocol revision, hashed tool names and compact-definition fingerprints, the batch-policy fingerprint, and whether tools are currently enabled. It contains no tool descriptions, schemas, messages, images or credentials. State writes use atomic replacement and occur only after successful replies. Each project has its own records.

On the same Muse thread, a new local conversation or a lost transcript record does not invalidate a valid tool catalog. A reordered tool list, reordered properties or short enum values, irrelevant nested metadata and whitespace-only changes to the compact tool description do not cause another full prime. If an actual compact definition changes, V5 sends only the added or changed definitions, the complete current allowed-name list, and the applicable batching rule. Removed tools are explicitly excluded by that list; the bridge still validates all returned calls against the current request. A request without tools suspends the catalog; later requests can restore unchanged tools without replaying their definitions.

The initial protocol's common instructions are shorter, while tool argument names, types, optional markers, short enums and the existing 140-character description limit remain intact. V5 does not strip meaningful tool definitions merely to save bytes. This remains a compact representation of tool schemas, not full native function calling.

## When a full protocol is still necessary

- The first tool-enabled request on a genuinely new Muse thread.
- The mapped Muse thread has been replaced or deleted.
- A missing, corrupt or incompatible protocol record cannot safely be recovered.
- An upgrade cannot prove that the previous protocol is compatible.

A matching V4 fingerprint on the same thread can be adopted without sending a new prime. A differing V4 fingerprint needs a one-time initialization. The bridge cannot guarantee that a long-running remote Muse thread still remembers its earlier instructions. If the agent forgets the protocol, manually reset the protocol record and retry. Unrecognized conversation histories still use the selected Fresh, Compact or Full history policy; active tool dependencies are preserved. Previously posted messages in Muse are not removed.

## Upgrade on Windows

No changes to `Start-Muse.ps1`, `opencode.json`, credentials, Python environment or the Task Scheduler action are necessary. Push the complete V5 source to the configured trusted Git repository. If the V4 supervisor is enabled, it checks for a fast-forward update, runs tests in a temporary worktree, and activates the update only when its idle criteria are met. If manual installation is preferred, stop the scheduled task, confirm port 8787 is free, pull with `git pull --ff-only`, run `.\.venv\Scripts\python.exe -m unittest discover -s tests -v`, and restart the task if the tests pass. Do not run a manual Git update concurrently with the supervisor.

## Verify and diagnose

1. Send a message using the current OpenCode provider, then a follow-up.
2. Start a new OpenCode conversation using the **same provider**, and send `Hi`.
3. Restart the bridge using Task Scheduler, continue the conversation, and send another short message. Also start a new conversation on the same provider after a restart.
4. Inspect the log:

```powershell
Get-Content "$HOME\muse-cli-bridge\bridge.log" -Tail 50
```

Look for the startup banner `Protocol tracking: persistent V5 catalog, incremental updates enabled` and turn diagnostics:

```text
[muse-shim] protocol=reused protocol_bytes=0 context=reset:transcript-mismatch
[muse-shim] protocol=reused protocol_bytes=0 context=continued:prefix
```

`protocol_bytes=0` means no tool protocol text was forwarded. It does not mean the entire request is empty or uses zero tokens. `context=reset` is independent of protocol reuse. `full:missing-state`, `full:invalid-state`, `full:thread-replaced`, `full:legacy-context` and `full:first-tools` explain a full initialization. `migrated-v4` indicates a compatible prior fingerprint was reused. A `delta:` diagnostic lists the number of added, changed and removed tools plus whether the batch policy changed or tools were resumed. No prompt text, raw tool schema or credentials are printed by these diagnostics. The `payload` log still shows the entire forwarded text size. Image bytes are separate. A retry following thread deletion can log its own protocol decision.

## Reset only what is necessary

Stop the bridge before making state changes. Under `%USERPROFILE%\.local\state\muse-cli-bridge` (or `~/.local/state/muse-cli-bridge` on POSIX):

- Back up and remove `context-v1.json` to reset local transcript tracking while retaining a valid tool catalog.
- Back up and remove `protocol-v1.json` to force the next tool-enabled request to send the full catalog. Also remove `context-v1.json` if deliberately resetting both or if the installation has not yet migrated its V4 fingerprint.
- For an individual project, use its `projects/<sha256-of-slug>/` subdirectory. Preserve `thread.json`, authentication and other project state. Do not delete the entire directory.

If a record cannot be written, the bridge logs a warning and may conservatively repeat initialization later. Do not run multiple bridge instances against the same state directory. External changes to a remote thread cannot be detected reliably by a local fingerprint.

## Tests and limits

The V5 suite uses isolated local state, mocked Muse transports, local HTTP/SSE and temporary Git repositories. It exercises new conversations before and after simulated process restarts, loss/corruption of history and protocol records, schema ordering, changed/removed tools, suspension/resume, migration from V4, rollback compatibility, project isolation, failed sends and the earlier V4 features. It does not verify real account billing, live Muse protocol retention or a Windows reboot. An actual new Muse thread still requires tool instructions. Tool outputs, image contents and the current task are not eliminated by protocol optimization.
