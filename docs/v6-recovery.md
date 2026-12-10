# V6 — Verified thread recovery

## Why this update exists

A real OpenCode session may log `protocol=reused protocol_bytes=0` and `payload 2B`, followed by `full:thread-replaced`. The first send was already lean; the recovery path caused the full protocol to be posted to a replacement remote chat. Direct `muse-cli history` requests can also return `gateway status=404` with `not_found` and `session not found`. That establishes current inaccessibility, not the underlying cause or permanent deletion. V6 cannot prevent the upstream Muse service from removing or invalidating a session.

## Recovery rules

| Condition | Behavior |
| --- | --- |
| History returns a valid JSON list, even empty | Retain the live session. |
| Two consecutive explicit `404 / not_found / session not found` history errors | Confirm missing; create a replacement if necessary. |
| Generic 404, unrelated not-found error, malformed response, auth error or network failure | Inconclusive; retain existing mapping and do not create based on that error. |
| Known transient streaming-helper error before sending | Retry the identical payload on the same thread, at most twice, with 0.5 s then 1 s backoff. |
| Explicit missing-session streaming rejection before sending, but history is reachable | Retry the same thread without rebuilding protocol, within the same bounded retry budget. |
| Streaming send started, reply partial, or delivery status unknown | Do not automatically resend or replace; preserve last successful tracking. |
| Nonstreaming CLI reports explicit missing session | Verify independently; replace only if confirmed missing. If reachable, do not repeat the opaque CLI send automatically. |
| Confirmed replacement fails | No second replacement in the same request. |

The independent verifier uses at most three read-only `history --limit 1` subprocess calls, with a 20-second timeout per call and bounded delays. Only two consecutive explicit missing results authorize recreation. A successful probe wins; ambiguous responses reset the missing counter. Thread-list omission alone is not evidence of deletion. These checks occur on first resolution of stored IDs and missing-session recovery, not on every normal turn. The streaming helper marks the boundary immediately before submitting a chat request. Rate limiting and authentication errors are not automatically retried by the helper's transient classifier. The bridge does not retry ambiguous session-creation failures within a single turn.

The retry payload is identical to the prepared turn on a reachable thread, including any required images. The last successful transcript and catalog records remain untouched on failed attempts. On a genuine replacement, the existing V3 Fresh/Compact/Full policy limits historical import and preserves the current task and active tool chain; the V5 compact tool prime is still needed because a new remote chat has no old catalog. This update does not change the selected history budget or disable tools.

## Install on an existing Windows setup

Push the complete V6 source to your trusted GitHub repository. The V4 supervisor can check, test and install it automatically when idle. No changes are required to `Start-Muse.ps1`, `opencode.json`, Task Scheduler, Firefox login or the state directory. Keep the existing Windows Console Host setting. To install manually instead, stop the scheduled task (and confirm port 8787 has no remaining listener), pull the fast-forward update, run the tests, then restart. Do not run a manual update concurrently with the supervisor.

```powershell
cd "$HOME\muse-cli-bridge"
Stop-ScheduledTask -TaskName "Muse AI Bridge"
git pull --ff-only
if ($LASTEXITCODE -ne 0) { throw "Git update failed" }
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
if ($LASTEXITCODE -ne 0) { throw "Tests failed" }
Start-ScheduledTask -TaskName "Muse AI Bridge"
```

## Verify and diagnose

```powershell
Get-Content "$HOME\muse-cli-bridge\bridge.log" -Tail 100 |
    Select-String "Thread recovery:|recovery |protocol=|payload|muse-updater"
```

Expected startup banner:

```text
Thread recovery: V6 confirmed missing sessions, safe pre-send retries
```

Illustrative recovery log for a false missing-session response (session ID shortened here):

```text
[muse-shim] protocol=reused protocol_bytes=0 context=continued:prefix
[muse-shim] payload 2B stream=True tools=12
[muse-shim] recovery thread=<id> trigger=session-not-found status=404
[muse-shim] recovery probe thread=<id> attempt=1 result=live
[muse-shim] recovery thread=<id> action=retry-same-thread reason=session-reachable retry=1 delay=0.5s
```

A confirmed missing session produces `action=replace-confirmed-missing` and a replacement ID, followed by a fresh context plan and `replacement-payload=...B`. `action=preserve-and-fail` or `send-outcome=uncertain` means the bridge declined to resend blindly. Check the existing remote chat before manually retrying. The client may itself automatically retry failed HTTP requests; V6 does not control that policy or offer exactly-once delivery. If a partial SSE response has already begun, the existing client-compatible stream termination behavior remains in place, but successful context is not committed.

Do not remove the state files or delete Muse threads to test normal restart persistence. Send a few short messages in the same provider, start a new OpenCode conversation, restart the bridge when idle, then test again. Check that the thread ID remains unchanged while reachable and that `protocol_bytes=0` is logged. If a stored thread is missing, compare `muse-cli history --thread <id> --limit 1` with the verification results. Never share cookie files or private conversation contents. Logs contain classified recovery reasons rather than raw gateway error bodies, which may contain sensitive data.

On Windows, the shim's ordinary stderr diagnostics are directed to stdout in its main entry point. This avoids the routine HTTP logging being wrapped as a `NativeCommandError` by Windows PowerShell 5.1. Other subprocess or genuine failures can still produce errors. No change to the launcher is necessary.

## Verification scope

121 automated tests include the previous 100 and 21 new recovery cases. These cover exact error classification, independent history verification, empty history, temporary and inconsistent 404s, same-thread reuse, bounded retries, state preservation, one replacement per request, helper stage handling and partial delivery. They use simulated gateway responses, local HTTP and a subprocess stub. Live Windows startup, live Muse gateway behavior and upstream session retention still require verification. No automatic recovery can guarantee that a remote session remains available or that a retry initiated outside the bridge will never duplicate a message.
