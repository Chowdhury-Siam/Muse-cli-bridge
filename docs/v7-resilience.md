# V7 — Session resilience and payload optimization

## Baseline and purpose

V7 extends V6. In live Windows tests, V6 reused the protocol for 2–90-byte messages and recovered from confirmed 404s, but newly created remote sessions sometimes became inaccessible. Pinning a session did not prevent its loss in the test. Four project terminal threads were also observed coexisting. Neither the cause nor a server-side lifetime policy is established. V7 does not pin, delete, archive, or artificially keep remote sessions alive.

## Lazy tool initialization

The bridge defers a **new tool catalog** only when all of these are true:

- The request contains one standalone user message, with no previous conversation, tool results/calls or attachments. System/developer harness boilerplate is treated as in V6.
- The text is a narrowly recognized greeting or a basic two-number arithmetic question. Longer requests, coding instructions, and ambiguous contextual follow-ups use normal tools.
- Tools are offered but no explicit required/named/other non-auto tool choice is present, and no outstanding local tool chain is known for this route.
- The current remote thread does not have an enabled persisted tool catalog. Existing enabled catalogs are handled normally, with no unnecessary suspension.

The model still answers through Muse. This is not a local canned response. Deferred turns commit an empty/disabled catalog only after successful completion; the first later tool-enabled turn initializes the necessary definitions. The bridge rejects unsolicited local `muse-tool` fences on deferred turns rather than executing them or automatically repeating the send. Active coding tasks, tool outputs, native images, parallel rules, effort control and history import remain unchanged. This is deliberately not a general intent classifier. Set `MUSE_SHIM_LAZY_TOOLS=0` before launching to retain V6's eager initialization behavior. No other launcher change is required.

The compact initial coding prime also uses shorter equivalent prose while retaining tool names, types, descriptions, argument names, fence syntax and batching rules. The wire grammar and catalog fingerprint semantics remain compatible with V5/V6; the protocol revision stays unchanged. Existing enabled catalogs are not invalidated merely by upgrading.

### Measured local regression fixtures

- Fresh greeting `Hi`: 2 UTF-8 text bytes, zero protocol bytes.
- Same greeting on a confirmed replacement: 50 bytes, including a reset marker, zero protocol bytes.
- First coding request after a greeting: full compact tool catalog, followed by ordinary delta-only sends.
- An arithmetic greeting on a fresh or reused uninitialized thread stays under 100 bytes in the tested fixtures.

For comparison, the user's V6 live greeting recovery payload was 3,196 bytes. The V7 fixtures are simulated, not live-service measurements or token-accounting figures. Effort suffixes and imported context may increase payloads. A genuine coding request still needs its definitions when a remote thread is lost.

## VM identity and session lifecycle

The streaming helper already connects to the Muse gateway using `muse-cli`. V7 uses `Gateway.vm_id` when available (confirmed in the supplied muse-cli source), hashes the identifier with SHA-256, and reports only the fingerprint in a diagnostic NDJSON event. The shim records first observation and identity changes in `vm-v1.json` in the existing bridge state directory. A fallback history connection is also observed. No extra API requests, cookies, raw VM IDs, access tokens or message contents are recorded. The fingerprint is a pseudonymous diagnostic, not proof of a server restart or account identity. If the installed transport does not expose `vm_id`, diagnostics remain unavailable; ordinary operation is unchanged. The opaque nonstreaming CLI path cannot report its VM identity. `observed_at` denotes the first observation of the current fingerprint, not continuous uptime or the last connection time.

`lifecycle-v1.json` in each route's state directory retains at most 64 discrete session events, with UTC Unix timestamps, session IDs, replacement IDs, retry decisions, and the last observed VM fingerprint if any. These events do not contain transcript text, tool results or credentials. They survive process restarts. A VM change alone never authorizes replacing a thread. V6's two independent confirmed-missing checks and safe pre-send retry limits remain unchanged. The streaming helper checks history before each normal streaming send as before; first stored-thread use and explicit missing-session recovery use the V6 verifier. V7 intentionally does not run periodic network probes or keep-alive messages, which would add traffic and cannot guarantee session retention.

## Statistics

```powershell
Invoke-RestMethod http://127.0.0.1:8787/v1/stats | ConvertTo-Json -Depth 8
Invoke-RestMethod http://127.0.0.1:8787/projects/auralis/v1/stats | ConvertTo-Json -Depth 8
```

Aggregate counters include all routes; the `default_route` object gives Personal Muse only. Project endpoints return counters for that route only. Counters reset at process restart. `recent_lifecycle` is the persistent history for the requested route (default only on the aggregate endpoint); `vm_observation` is the most recent shared streaming VM observation. Reading stats creates no sessions and makes no network calls. Keep the server bound to localhost; diagnostic endpoints expose local session identifiers.

| Field | Meaning |
| --- | --- |
| `protocol_bytes` | Protocol text bytes included in `input_bytes` across attempted sends |
| `deferred_attempts` | Attempts with a deferred catalog (not necessarily successful requests) |
| `thread_creations` | Remote thread creation operations completed during the process |
| `thread_replacements` | Confirmed missing-session replacements/adoptions |
| `same_thread_retries` | Bounded V6 retry attempts |
| `recovery_failures` | Explicit preserve-and-fail / exhausted pre-send recovery decisions |

Existing byte and reply counters remain. They are not actual tokens, billing or server-side context usage. No full transcripts are stored; active context recovery still uses the current OpenCode request and existing history-import mode, not reconstructed lost remote history.

## Install and verify

Push the full V7 source to your trusted GitHub repository. Use the existing automatic updater, or stop the scheduled task, fast-forward pull, run the regression suite, and restart it as in the V6 guide. Retain the existing `Start-Muse.ps1`, `opencode.json`, authentication and state files.

```powershell
Get-Content "$HOME\muse-cli-bridge\bridge.log" -Tail 100 |
    Select-String "V7 session resilience|protocol=|payload|recovery|vm="
```

Expected startup banner:

```text
V7 session resilience: lazy tools enabled; VM fingerprints and route diagnostics enabled
```

A simple request on a new or replacement remote thread should show `protocol=deferred:simple protocol_bytes=0`, and normal payload logging shows `active_tools=0`. On an existing enabled catalog, `protocol=reused protocol_bytes=0` is the normal successful result. The first real coding task after a deferred turn should show `full:first-tools` or another full-initialization reason. Recovery retains the V6 `replace-confirmed-missing`, `retry-same-thread` and `preserve-and-fail` diagnostics. A `vm=changed` event is an observation, not a causal diagnosis.

The 138-test regression suite includes all 121 V6 tests and 17 new V7 cases, with mocked transports, local HTTP and an NDJSON subprocess fixture. Live Windows/Muse testing is still needed. V7 cannot guarantee session retention, actual token usage, or exactly-once execution of client-initiated retries.
