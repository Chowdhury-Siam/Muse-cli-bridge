# History import — V3

OpenCode and other OpenAI-compatible harnesses may send their entire local transcript with every API request. The Muse agent is already stateful, so V1/V2 fingerprint tracking avoids resending recognized history. A new project route, a new local conversation, a rewritten transcript, missing tracking data, or replacement remote thread can require initialization. V2 would replay the supplied transcript, including large old tool results. V3 changes this initial/reset behavior, not the normal delta path.

## Policies

| Mode | What happens when a transcript is not recognized |
| --- | --- |
| `compact` (default) | Recent historical user and ordinary assistant text is excerpted under a single character budget. Old tool call arguments and outputs are omitted. A note identifies excerpts and asks the agent to recheck files if needed. |
| `fresh` | Omits earlier local history and includes a brief notice. Starts from the latest user request and any following tool chain. |
| `full` | Uses the previous replay behavior, with existing system/developer omission and individual tool-output caps. |

Compact prioritizes recent messages, retaining up to 480 characters per historical user message and 240 per historical assistant reply, within a default total of 1,600 characters including its heading. It does not summarize using another AI, send extra remote requests, or claim semantic relevance. Historical excerpts are selected deterministically and shown in chronological order. All historical data is omitted in Fresh except where required to preserve an ambiguous active tool dependency.

The latest user message and all messages following it are preserved through the normal renderer. This includes tool calls and tool results that form an active coding task, with the existing V2 per-result caps. If no user-message boundary is available, or a result after the boundary depends on a call before it, the bridge retains the full supplied transcript conservatively. The historical-context cap does not limit the total payload: a long active prompt, live tool results, and the necessary tool protocol are outside it.

Recognized continuations use the same V2 fingerprint-only logic, independent of policy. Matching prior assistant replies are omitted and necessary new tool results are forwarded. Changing a policy does not clear the remote thread or force re-priming. Failed remote attempts do not commit new fingerprints; a successful response records the supplied transcript as handled according to the selected policy. Omitted historical details are not available to the agent unless they already exist in the remote chat or are supplied again. If important context is missing, restate the requirement, ask the agent to re-read files, or use Full with a new local conversation (or a deliberately reset tracker).

## Configure

In the existing Windows installation, open `Start-Muse.ps1` and add settings **before the Python server launch**:

```powershell
$env:MUSE_SHIM_HISTORY_MODE = "compact"
$env:MUSE_SHIM_HISTORY_CAP = "1600"
```

Accepted modes: `fresh`, `compact`, `full` (case-insensitive). The compact cap is an integer clamped to 256–8,000 characters. Both settings are optional; omit them to use the defaults. An invalid mode or non-integer cap prevents server startup and produces a configuration error. The server prints its effective settings at startup. The cap is ignored for Fresh and Full imports.

After saving, restart the existing `Muse AI Bridge` scheduled task in administrator PowerShell when no request is running:

```powershell
Stop-ScheduledTask -TaskName "Muse AI Bridge"
Start-ScheduledTask -TaskName "Muse AI Bridge"
Get-Content "$HOME\muse-cli-bridge\bridge.log" -Tail 10
```

On POSIX, set the environment before starting the shim, for example:

```bash
MUSE_SHIM_HISTORY_MODE=fresh muse-shim
```

These are process-wide settings; they apply to the default and all explicit project routes. No OpenCode configuration changes are required for V3. Do not change the working Windows Console Host or scheduled-task action.

## Verify

1. Open a new or existing OpenCode conversation and select a new project-specific Muse provider. Send a harmless test message. If a history import was necessary, inspect the Muse thread: Compact should show a small labeled excerpt, Fresh only the active turn (plus required protocol/notice), and Full the usual replay.
2. Send a follow-up in the same conversation. Verify that only the new text is forwarded when the context matches.
3. Restart the bridge, continue the same conversation, and confirm lean forwarding persists.
4. Test a harmless file read, including a tool result after the first user prompt. The tool output should still reach Muse.
5. Check `bridge.log` for forwarded payload sizes or `/v1/stats` for aggregate local byte counters. These are not actual billed tokens and include no remote server-side history accounting.

Project routes isolate remote thread IDs and local context records, not the account's global memory. Fresh does not delete the earlier messages already on Muse.ai. A new local conversation is recommended when switching to an unrelated project, especially when prior project contents should not be copied to the destination thread. Compact may still send excerpts of another project's prior messages if the client supplies them. Do not send sensitive source code or credentials to a remote agent unless authorized.

## Regression coverage

The V3 suite exercises all three modes, character budgets including non-ASCII text, compact imports with large historical tool outputs, long current requests, tool-chain dependency preservation, normal and post-restart deltas, project switching, and retry recovery. Tests use simulated Muse transports; a live account is not accessed. Actual model behavior on abbreviated context still needs user verification.
