<div align="center">

# Muse CLI Bridge

**Bring your personal Muse AI into OpenCode.**

**V7 — Session resilience, lazy tool initialization and diagnostics**

An unofficial, local OpenAI-compatible bridge for coding, project analysis and everyday conversation.

![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![Windows 11](https://img.shields.io/badge/Windows-11-0078D4)
![OpenCode](https://img.shields.io/badge/OpenCode-2.x-242424)
[![License MIT](https://img.shields.io/badge/License-MIT-green)](LICENSE)

[Windows setup](#windows-11--complete-setup) · [Silent startup](#silent-automatic-startup) · [Project threads](#separate-project-threads) · [History import](#history-import-modes-v3) · [V4 features](#v4-native-images-parallel-tools-and-automatic-updates) · [V5 protocol](docs/v5-protocol.md) · [V6 recovery](docs/v6-recovery.md) · [V7 resilience](docs/v7-resilience.md) · [Troubleshooting](#troubleshooting)

</div>

> [!IMPORTANT]
> This is an independent community project, not an official Meta product or API. It uses your existing personal [Muse](https://muse.ai/) account through the unofficial [muse-cli](https://github.com/nikships/muse-cli) transport. Internal service interfaces can change. Use only your own authorized account, review the applicable service terms, and never share your saved login credentials.

## Overview

Muse CLI Bridge lets an OpenAI-compatible coding client communicate with your personal Muse agent. OpenCode supplies the local file and terminal tools; Muse decides which tools to request, and the bridge translates those requests and their results.

```mermaid
flowchart LR
    F[Firefox: one-time Muse sign-in] --> A[Local Muse CLI authentication]
    O[OpenCode Desktop] <-->|Local HTTP / SSE| B[Muse CLI Bridge]
    B <-->|muse-cli| M[Personal Muse agent]
    A --> B
    O <-->|Approved tools| P[Local project files and shell]
```

### Features

- OpenAI-compatible local chat completions and model discovery.
- Live text streaming and emulated tool calling for file reads, edits and terminal commands.
- Firefox authentication on Windows without Chrome debugging or Agent Browser.
- Silent Windows startup using Task Scheduler after initial setup.
- Persistent context fingerprints to reduce repeated prompts and conversation replay after restarts.
- V3 history import modes: Fresh, Compact (default), and Full. Old tool output is excluded from compact imports; active tool chains are preserved.
- Optional separate Muse threads for individual projects.
- Configurable shell-output budget, ANSI escape removal and local usage statistics.
- V4: optional automatic Git updates with candidate tests, idle gating and guarded rollback.
- V4: experimental native inline image uploads through the existing streaming helper.
- V4: independent read-only tool batches, with client-controlled execution.
- V5: independently persisted per-thread tool catalogs, stable fingerprints, incremental catalog updates and protocol diagnostics.
- V6: confirmed missing-session recovery, bounded pre-send retries, persistent state preservation and quieter Windows logs.
- V7: lazy tool initialization for standalone greetings and arithmetic, shorter compatible protocol wording, VM fingerprints, bounded lifecycle records and route-level recovery statistics.
- Existing Muse account and existing OpenCode providers remain usable; no separate official model API key is required by this bridge.

### Compatibility

| Component | Recommended / tested configuration |
| --- | --- |
| Windows | Windows 11, PowerShell 5.1 or 7 for setup |
| Python | 3.10+; Windows workflow verified with Python 3.12.10 |
| Muse CLI on Windows | **0.3.31**, verified for Firefox login and basic bridge use in the earlier working installation |
| OpenCode | Desktop or CLI with the OpenCode **2.x** custom-provider schema; upstream tested 2.3.0 |
| macOS | Upstream tested platform; POSIX launchers and muse-cli 0.3.14 |
| Other clients | Upstream direct integrations: Goose, Pi and Aider; see [compatibility notes](docs/compatible-harnesses.md) |

V3 builds on V2 with bounded history import. The automated suite covers streaming, context management, project routing, usage diagnostics and history-import modes. V2 passed 51 tests on Windows and its model endpoints, basic chat and usage statistics were exercised. Earlier context-management and silent startup were verified on Windows. V4 extends that suite with native-image framing, multiple tool calls, local Git update and rollback checks. Live Windows/Muse verification of the new features is still required.

## Windows 11 — Complete setup

These steps are for a fresh installation. Already have a working bridge? Skip to [Updating an existing installation](#updating-an-existing-installation).

### 1. Install the prerequisites

| Software | Download |
| --- | --- |
| Python 3.10 or newer | [Python for Windows](https://www.python.org/downloads/windows/) |
| Git | [Git for Windows](https://git-scm.com/download/win) |
| Mozilla Firefox | [Download Firefox](https://www.mozilla.org/firefox/new/) |
| OpenCode Desktop | [OpenCode](https://opencode.ai/) |
| Personal Muse account | [muse.ai](https://muse.ai/) |

Enable **Add Python to PATH** during Python installation if the option is available. If OpenCode Desktop is already installed, keep it; there is no need to install a second copy or install Node.js/npm just for the Firefox authentication route.

Open PowerShell and verify:

```powershell
python --version
git --version
```

### 2. Download the bridge and install Muse CLI

Run these commands as your normal Windows user:

```powershell
cd $HOME
git clone https://github.com/Chowdhury-Siam/muse-cli-bridge.git
cd muse-cli-bridge

python -m venv .venv
.\.venv\Scripts\python.exe -m pip install muse-cli==0.3.31

$env:PATH = "$PWD\.venv\Scripts;$env:PATH"
muse-cli --version
```

Expected version: `muse-cli 0.3.31`.

The virtual environment keeps the transport and its dependencies isolated. The bridge itself is Python standard-library code. The original upstream auth helper still pins 0.3.14; do **not** use that helper for this Windows Firefox workflow.

> If you open a new PowerShell window, the temporary PATH change is lost. Run `cd "$HOME\muse-cli-bridge"` and `$env:PATH = "$PWD\.venv\Scripts;$env:PATH"` again, or call `.\.venv\Scripts\muse-cli.exe` directly from the repository root.

### 3. Authenticate Muse with Firefox

1. Open **Mozilla Firefox**.
2. Visit [https://muse.ai/](https://muse.ai/) and sign in to your own account.
3. Open the Muse chat and confirm the personal agent responds.
4. Use a normal Firefox profile and window, not a private window or container tab.
5. Return to PowerShell and run:

```powershell
cd "$HOME\muse-cli-bridge"
.\.venv\Scripts\muse-cli.exe auth export --browser firefox
```

A successful export looks like `saved ... muse.ai cookies to ... (from firefox ...)`. Firefox does not need to be closed, and this route does not require enabling remote debugging in any browser. You can continue using Helium, Chrome or another browser for everyday browsing.

> [!CAUTION]
> `%USERPROFILE%\.config\muse-cli\cookies.txt` contains sensitive session credentials. Anyone with access to them may be able to use your Muse account. Keep the file private and local, do not print it or upload it, and never commit it to GitHub. Only authenticate using software you have reviewed and trust. If you previously enabled browser remote debugging, disable it.

### 4. Verify the Muse CLI connection

```powershell
.\.venv\Scripts\muse-cli.exe status
.\.venv\Scripts\muse-cli.exe send "Reply with exactly OK" --wait 300
```

The status command should report your personal agent. The send response should contain `"text": "OK"` within its reply object.

Do not continue until this works. If authentication fails, return to Firefox, confirm your login, and repeat step 3. After successful authentication, Firefox can be closed. You only need to open it again if the saved session must be renewed.

### 5. Start the local Muse API

Run the entire block from PowerShell:

```powershell
cd "$HOME\muse-cli-bridge"
$env:PATH = "$PWD\.venv\Scripts;$env:PATH"
$env:PYTHONUTF8 = "1"

$py = (Resolve-Path ".venv\Scripts\python.exe").Path.Replace('\','/')
$helper = (Resolve-Path "harness\muse_stream.py").Path.Replace('\','/')
$env:MUSE_STREAM_CMD = "`"$py`" `"$helper`""

.\.venv\Scripts\python.exe harness\muse_shim.py --host 127.0.0.1 --port 8787 --wait 600
```

Expected output:

```text
muse-shim listening on http://127.0.0.1:8787/v1 (model muse-personal; transport muse-cli)
```

The explicit helper command uses the same Python environment that contains the Muse CLI package, with forward slashes for the shim's command parser. Keep this PowerShell window open during manual operation. To stop the manual server, press **Ctrl+C**.

> [!WARNING]
> Keep the server bound to `127.0.0.1`. The bridge does not validate API keys. Do not expose it through port forwarding, a public tunnel, or a LAN bind; local clients that can reach it can send requests to your authenticated Muse account.

### 6. Test the local API

Open a **second** PowerShell window:

```powershell
Invoke-RestMethod http://127.0.0.1:8787/v1/models | ConvertTo-Json -Depth 10
```

The model list should contain `muse-personal`. This only checks that the server is listening. Verify a real response too:

```powershell
$body = @{
    model = "muse-personal"
    messages = @(@{role = "user"; content = "Reply with exactly HELLO"})
    stream = $false
} | ConvertTo-Json -Depth 10

$result = Invoke-RestMethod `
    -Uri "http://127.0.0.1:8787/v1/chat/completions" `
    -Method Post `
    -ContentType "application/json" `
    -Body $body `
    -TimeoutSec 660 `
    -ErrorAction Stop
$result.choices[0].message.content
```

Expected: `HELLO`.

### 7. Connect Muse to OpenCode Desktop

The connection uses these values:

| Setting | Value |
| --- | --- |
| Provider ID | `muse-shim` |
| Provider name | `Muse AI` |
| Base URL | `http://127.0.0.1:8787/v1` |
| API key | `dummy` (placeholder only) |
| Model ID | `muse-personal` |
| Full model identifier | `muse-shim/muse-personal` |

Open the OpenCode configuration folder:

```powershell
New-Item -ItemType Directory -Force "$HOME\.config\opencode" | Out-Null
Get-ChildItem "$HOME\.config\opencode" -Force
explorer "$HOME\.config\opencode"
```

Locate `opencode.json` or `opencode.jsonc`. If neither exists, create a new file:

```powershell
notepad "$HOME\.config\opencode\opencode.json"
```

For **OpenCode 2.x**, use this configuration if the file is new or contains only empty `providers` and `plugins` objects/arrays:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "providers": {
    "muse-shim": {
      "name": "Muse AI",
      "env": ["MUSE_SHIM_API_KEY"],
      "package": "@opencode/ai/providers/openai-compatible",
      "settings": {
        "baseURL": "http://127.0.0.1:8787/v1"
      },
      "models": {
        "muse-personal": {
          "name": "Personal Muse",
          "capabilities": {
            "tools": true,
            "input": ["text"],
            "output": ["text"]
          },
          "limit": {
            "context": 200000,
            "output": 32000
          }
        }
      }
    }
  },
  "plugins": []
}
```

If your config already has other providers, models or plugins, **merge only the `muse-shim` provider entry** into its existing `providers` object. Back up the existing config first. Do not create competing JSON and JSONC files. This example does not change your default model. Context/output limits are client configuration values, not verified Muse service limits. If your OpenCode version uses a different schema, consult its [configuration documentation](https://opencode.ai/docs/) rather than mixing incompatible formats.

Save the file and set the placeholder key for your Windows user:

```powershell
[Environment]::SetEnvironmentVariable("MUSE_SHIM_API_KEY", "dummy", "User")
$env:MUSE_SHIM_API_KEY = "dummy"
```

Fully exit and reopen OpenCode Desktop. If its process does not pick up the environment variable, sign out of Windows and sign in again (restart the manual server afterward if needed).

1. Open a project or start a new chat.
2. Click the model selector at the bottom of the chat.
3. Search for **Muse**.
4. Select **Muse AI / Personal Muse**.
5. Send `Reply with exactly HELLO` in a new conversation.

The response should appear in OpenCode. A previous OpenAI usage-limit message belongs to the earlier provider request, not necessarily Muse.

### 8. Test local coding tools safely

Create a disposable test project:

```powershell
New-Item -ItemType Directory -Force "$HOME\MuseTest" | Out-Null
Set-Content "$HOME\MuseTest\notes.txt" "BRIDGE-TEST-1234"
```

Open that folder in OpenCode, select Personal Muse, and send these prompts separately:

```text
Find the file containing BRIDGE-TEST-1234. Read it and tell me its name and contents. Do not modify any files.
```

```text
Create hello.py in this test folder to print Hello World. Run it and verify its output.
```

Review and approve the tools OpenCode proposes. Check that the file and output are correct. Start real project work only after these tests succeed. Prefer an ordinary user account and avoid unrestricted tool access to secrets, private keys or unrelated directories.

## Silent automatic startup

Once the manual setup works, configure Task Scheduler so Muse can run without leaving an open terminal or browser.

### 1. Select Windows Console Host

On Windows 11 open **Settings → System → Advanced** (on some builds, **For developers**). Find the **Terminal** setting and choose **Windows Console Host**. Alternatively, in Windows Terminal open **Settings → Startup → Default terminal application** and select Windows Console Host, if available.

This is a user/system console-host preference, not a Muse setting. Windows Terminal can still be opened manually. The change was necessary in the tested installation because the default Windows Terminal host displayed a window despite PowerShell's hidden-window flag.

> Do not use `conhost.exe --headless` for this setup. In the tested Windows environment, that approach caused child process initialization failures (`0xC0000142`), HTTP 502 responses and streaming failures.

### 2. Create the startup script

Stop the foreground bridge with **Ctrl+C** first. In PowerShell, under the same Windows account that authenticated Muse, create the launcher:

```powershell
$root = "$HOME\muse-cli-bridge"
@'
Set-Location $PSScriptRoot
$env:PATH = "$PWD\.venv\Scripts;$env:PATH"
$env:PYTHONUTF8 = "1"
$env:MUSE_SHIM_API_KEY = "dummy"

$py = (Resolve-Path ".venv\Scripts\python.exe").Path.Replace('\','/')
$helper = (Resolve-Path "harness\muse_stream.py").Path.Replace('\','/')
$env:MUSE_STREAM_CMD = "`"$py`" `"$helper`""

& $py -u harness/muse_shim.py --host 127.0.0.1 --port 8787 --wait 600 *> "$PSScriptRoot\bridge.log"
exit $LASTEXITCODE
'@ | Set-Content "$root\Start-Muse.ps1" -Encoding UTF8
```

The launcher is local to your installation and intentionally excluded from Git. The log is overwritten on each launch; keep it private.

### 3. Register the scheduled task

Open **PowerShell as Administrator using your same Windows user account**. Do not register it as SYSTEM or a different administrator account; the saved Muse authentication belongs to your own profile.

```powershell
$root = "$HOME\muse-cli-bridge"
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name

$action = New-ScheduledTaskAction `
    -Execute "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy RemoteSigned -File `"$root\Start-Muse.ps1`"" `
    -WorkingDirectory $root

$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$principal = New-ScheduledTaskPrincipal `
    -UserId $user -LogonType Interactive -RunLevel Limited

$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName "Muse AI Bridge" `
    -Action $action -Trigger $trigger -Principal $principal `
    -Settings $settings -Description "Local Muse AI API for OpenCode" -Force

Start-ScheduledTask -TaskName "Muse AI Bridge"
```

The task starts at **user login**, runs with limited privileges, and allows up to three restart attempts after a task failure. It does not run before login or guarantee recovery from every possible network/transport failure. The execution time limit is disabled for the long-running server.

### 4. Verify background operation

```powershell
Get-ScheduledTask -TaskName "Muse AI Bridge"
Invoke-RestMethod http://127.0.0.1:8787/v1/models
```

Expected: task state `Running` and model `muse-personal`. If the server is still starting, retry the model request shortly afterward. Then repeat the actual chat-completion test from step 6 or send a fresh message in OpenCode. A model list alone does not verify authentication or child process execution.

Close all terminal windows, restart Windows, and log in. Open OpenCode, select Personal Muse, and send a new message. Confirm no unwanted console remains visible and the agent responds. This final reboot test passed with the previous optimized Windows installation.

### Daily use

**Log into Windows → Open OpenCode → Select Personal Muse → Start coding.**

Firefox and PowerShell can remain closed after the background setup is verified. No browser debugging is needed.

### Manage the background task

| Action | PowerShell command |
| --- | --- |
| Start | `Start-ScheduledTask -TaskName "Muse AI Bridge"` |
| Stop | `Stop-ScheduledTask -TaskName "Muse AI Bridge"` |
| Status | `Get-ScheduledTask -TaskName "Muse AI Bridge"` |
| Disable autostart | `Disable-ScheduledTask -TaskName "Muse AI Bridge"` |
| Enable autostart | `Enable-ScheduledTask -TaskName "Muse AI Bridge"` |
| Remove task | `Unregister-ScheduledTask -TaskName "Muse AI Bridge" -Confirm` |

Restart and read logs:

```powershell
Stop-ScheduledTask -TaskName "Muse AI Bridge"
Start-ScheduledTask -TaskName "Muse AI Bridge"
Get-Content "$HOME\muse-cli-bridge\bridge.log" -Tail 30
```

## Separate project threads

The default provider still uses one remote Muse thread. The optional project routes allow separate transcripts and persisted context for different projects.

| Project | Base URL |
| --- | --- |
| Default | `http://127.0.0.1:8787/v1` |
| Auralis | `http://127.0.0.1:8787/projects/auralis/v1` |
| Yutaka | `http://127.0.0.1:8787/projects/yutaka/v1` |
| GateStream | `http://127.0.0.1:8787/projects/gatestream/v1` |

For example, add this entry **inside** the existing `providers` object of your OpenCode config (retain the original provider):

```json
"muse-auralis": {
  "name": "Muse AI - Auralis",
  "env": ["MUSE_SHIM_API_KEY"],
  "package": "@opencode/ai/providers/openai-compatible",
  "settings": { "baseURL": "http://127.0.0.1:8787/projects/auralis/v1" },
  "models": {
    "muse-personal": {
      "name": "Personal Muse - Auralis",
      "capabilities": { "tools": true, "input": ["text"], "output": ["text"] },
      "limit": { "context": 200000, "output": 32000 }
    }
  }
}
```

This is a provider entry, not a complete JSON document. Repeat with unique IDs and project URLs for other projects. Restart OpenCode and select the corresponding model in a **new** conversation. The thread is created on the first real completion, not during model discovery.

Project slugs are case-sensitive, 1–64 characters, starting with a letter or digit and otherwise containing only letters, digits, hyphens and underscores. Routing is explicit, not automatically inferred from the opened folder. Separate transcripts do not isolate account-wide memory or tool permissions; sends remain serialized. See [project routing](docs/project-routing.md) for session headers and state details.

## Efficient context and tool handling

The bridge sends a compact tool protocol when needed. For recognized continuation requests it sends only new content and omits the exact assistant response already delivered. Fingerprint-only tracking persists across restarts; no full transcript is stored in the context record. A new conversation, missing record, unrecognized history rewrite or replacement remote thread uses the history-import policy below. V5 keeps the tool catalog independently of the local transcript: a new local chat or a restart does not by itself cause a full prime on a recognized Muse thread. Genuine tool changes use incremental updates. See [V5 protocol tracking](docs/v5-protocol.md). Failed requests do not advance the successful context record. V6 verifies missing sessions before replacement and does not automatically resend streaming requests after delivery becomes uncertain. Client-initiated retries can still duplicate messages.

Tool outputs are **not** redundant merely because they appear as blue messages on Muse.ai. They provide essential new information for the coding agent. The bridge removes ANSI formatting, limits result size and preserves the beginning and end of oversized shell outputs. The protocol requests targeted reads and small outputs.

To optionally reduce shell output, add this line to `Start-Muse.ps1` before the Python server command and restart the task:

```powershell
$env:MUSE_SHIM_SHELL_CAP = "4000"
```

The default is 8,000 characters; shell budgets are clamped to 2,000–8,000. Other tool results retain their 8,000-character cap. Smaller output may require additional tool calls. See [context management](docs/context-management.md) and [streaming](docs/streaming.md).

### History import modes (V3)

OpenCode may include its entire local conversation when you switch to a different provider or when the bridge cannot recognize the previous transcript. V3 avoids automatically copying large historical directory listings, source reads and tool traces into a new Muse thread.

| Mode | Earlier local history | Latest user message and active tool chain |
| --- | --- | --- |
| **Compact** (default) | Recent bounded excerpts of user and ordinary assistant text; no old tool calls/results | Preserved through normal message rendering |
| **Fresh** | Omitted, with a short notice | Preserved through normal message rendering |
| **Full** | V2-style transcript replay, subject to the existing tool-result caps and system/developer omission policy | Preserved through normal message rendering |

Compact is deterministic excerpting, **not** an AI-generated or relevance-ranked summary. By default the earlier-context block is limited to 1,600 characters (including labels and its notice), prioritizing recent messages. Individual user excerpts are limited to 480 characters and assistant excerpts to 240. Older details may be missing; re-read relevant files or use Full when resuming complex work. The latest user request, its following tool-call/result chain, tool protocol and any reset notice are outside this historical budget. Existing tool-output limits still apply. If no user-message boundary is present, or an active tool result refers to a tool call before the boundary, V3 conservatively retains the transcript rather than discard a dependency.

To select a mode, add these lines **before the Python server command** in your existing Windows `Start-Muse.ps1`:

```powershell
$env:MUSE_SHIM_HISTORY_MODE = "compact"  # fresh, compact or full
$env:MUSE_SHIM_HISTORY_CAP = "1600"      # compact only: 256–8000 characters
```

These are optional; V3 already defaults to Compact. Save the file and restart the existing task (administrator PowerShell, when no requests are in progress):

```powershell
Stop-ScheduledTask -TaskName "Muse AI Bridge"
Start-ScheduledTask -TaskName "Muse AI Bridge"
Get-Content "$HOME\muse-cli-bridge\bridge.log" -Tail 10
```

The startup log prints the configured mode and compact budget. On POSIX, set the same environment variables before launching the bridge (for example, `MUSE_SHIM_HISTORY_MODE=fresh muse-shim`). Settings are process-wide. Invalid mode names and non-integer budgets are rejected at startup; numeric budgets are clamped to the documented range.

A recognized continuation still sends only the new messages, regardless of the mode; changing the policy does not force replay. These modes control **local transcript import**, not Muse's remote memory or account-wide context. Fresh does not clear previously posted messages or automatically create a new remote thread. Separate project routes still provide distinct threads; start a new OpenCode conversation for a genuinely unrelated project to avoid importing any prior project text. Compact can still include short excerpts from the old project if you reuse a conversation.

See [history import details and verification](docs/history-import.md).

### Local usage statistics

```powershell
Invoke-RestMethod http://127.0.0.1:8787/v1/stats | ConvertTo-Json
```

| Field | Meaning |
| --- | --- |
| `attempts` | Remote transport attempts, including failures/retries |
| `completed` | Received complete replies |
| `input_bytes` | UTF-8 bytes forwarded to Muse |
| `reply_bytes` | UTF-8 bytes in complete replies, including tool-call text |
| `rough_input_tokens_bytes_div_4` | Approximate input token estimate |
| `rough_reply_tokens_bytes_div_4` | Approximate reply token estimate |
| `actual_token_usage` | `null`; not provided by the transport |

Statistics at `/v1/stats` are aggregated across routes and reset when the bridge restarts; V7 also exposes route-specific counters at `/projects/<slug>/v1/stats` and a `default_route` breakdown in the aggregate. Lifecycle records and the most recent VM identity observation persist separately. The byte-based estimates exclude remote system prompts, server-side history and internal reasoning; they are not billing measurements. OpenAI-compatible usage fields may report zero even though Muse consumes tokens.

## V6: Verified thread recovery

V6 preserves a known Muse thread when a gateway response is ambiguous. Only the explicit gateway `404 / not_found / session not found` response, confirmed by two consecutive independent read-only history checks, authorizes replacement of a stored session. A reachable thread reuses the existing catalog and payload. Known transient streaming-helper failures before sending can retry twice (0.5 s and 1 s delays); after sending begins, the bridge does not automatically resend. A genuinely inaccessible thread requires a new compact protocol when tools are needed. V7 can defer that initialization for a narrowly recognized standalone greeting or arithmetic question. Recovery logs contain the decision and session IDs, not raw gateway payloads or message content.

Existing V5 installations need no launcher, authentication or provider changes. The optional V4 supervisor can install the update after candidate tests and idle checks. Look for `Thread recovery: V6 confirmed missing sessions, safe pre-send retries` in the startup log. See [V6 thread recovery](docs/v6-recovery.md) for verification, failure handling and limitations.

## V7: Session resilience and lazy tools

V7 avoids priming a new or replacement remote thread for a standalone greeting or basic arithmetic when the client offers optional tools. A known active catalog is reused without suspension. Coding tasks, attachments, conversation history, tool results and explicit tool choices retain the normal protocol. The first subsequent tool-enabled request initializes the catalog. Set `MUSE_SHIM_LAZY_TOOLS=0` in the launcher to opt out. No configuration change is required by default.

V7 records a SHA-256 fingerprint of the VM identity already available to the streaming helper, plus bounded per-route session lifecycle events. VM changes are diagnostic only; V6's independent verification remains authoritative. No periodic polling or keep-alive sends are introduced. See [V7 resilience and verification](docs/v7-resilience.md).


## V5: Persistent protocol and incremental updates

V5 reduces repeated tool instructions after new OpenCode chats and restarts. The protocol and transcript are tracked separately, on the actual remote thread. A known catalog can be reused even when the previous transcript cannot be matched. Changes to the available tools are sent as an incremental update rather than a full catalog. The common protocol instructions are shorter. Compatible V4 state migrates automatically.

No launcher or OpenCode configuration changes are required when upgrading a working V4 installation. Look for `Protocol tracking: persistent V5 catalog` in the startup log and `protocol=reused protocol_bytes=0` in ordinary turns. The first tool-enabled request on a new Muse thread still needs initialization. See [the complete V5 guide](docs/v5-protocol.md) for migration, verification, reset and diagnostic details.

## V4: Native images, parallel tools and automatic updates

See [the complete V4 feature guide](docs/v4-features.md) for the exact setup steps, configuration examples, safety limits and rollback procedure. Existing installations should pull and test V4 once using the manual update steps below. The normal launcher remains compatible.

- **Native images (experimental, opt-in):** add `$env:MUSE_SHIM_IMAGES = "1"` before the launch line in `Start-Muse.ps1`, change the chosen OpenCode provider's input capability to `["text", "image"]`, and restart the bridge and OpenCode. Supports inline PNG/JPEG/GIF/WebP up to four images and 2 MiB total per forwarded turn. Real image items are sent through the streaming helper. Local paths and remote URLs are not uploaded automatically. Live Muse gateway compatibility is unverified.
- **Parallel tools:** enabled for independent read-only tool batches (up to eight) when the client permits them. Edit/write/shell calls remain sequential; OpenCode owns execution and approvals. Set `MUSE_SHIM_PARALLEL_TOOLS=0` for single-call compatibility.
- **Automatic updates (opt-in):** replace the existing launch line with the supervisor command below after reviewing the repository and confirming it is your trusted `origin`. The supervisor checks at startup and every 30 minutes, stages tests in a temporary worktree, defers activation while busy, and attempts rollback on failed local health checks. It never force-pulls a diverged branch. Enabling it grants future commits from the trusted remote local execution rights.

```powershell
& $py -u harness/muse_supervisor.py --trusted-remote "https://github.com/Chowdhury-Siam/muse-cli-bridge.git" --interval 1800 --port 8787 --wait 600 *> "$PSScriptRoot\bridge.log"
```

Keep the existing scheduled task and terminal host. The URL must exactly match `git remote get-url origin`; change it only to a repository you explicitly trust. The updater is not enabled merely by pulling V4. Read the linked guide before enabling it.

## Updating an existing installation

Do not reinstall Python, OpenCode, Firefox or the virtual environment for ordinary source updates. Keep the scheduled task, launcher and saved authentication.

If your installed checkout still points to the original upstream repository and you want this fork, first inspect `git status --short`. Back up any local modifications. If the tracked working tree is clean, stop the scheduled task and run:

```powershell
cd "$HOME\muse-cli-bridge"
Stop-ScheduledTask -TaskName "Muse AI Bridge"
git remote set-url origin https://github.com/Chowdhury-Siam/muse-cli-bridge.git
git fetch origin
git switch -c siam-main --track origin/main
```

Only perform this migration once. If `siam-main` already exists, do not recreate it; inspect your branch and tracking configuration. If Git reports conflicts, stop rather than force-resetting or deleting local files.

For routine updates on a branch tracking this repository:

```powershell
cd "$HOME\muse-cli-bridge"
git status --short
Stop-ScheduledTask -TaskName "Muse AI Bridge"
git pull --ff-only
if ($LASTEXITCODE -ne 0) { throw "Git update failed; inspect the checkout before continuing." }

.\.venv\Scripts\python.exe -m py_compile harness\muse_shim.py
if ($LASTEXITCODE -ne 0) { throw "Compilation failed; restore the previous working revision." }

.\.venv\Scripts\python.exe -m unittest discover -s tests -v
if ($LASTEXITCODE -ne 0) { throw "Tests failed; do not launch the update." }

Start-ScheduledTask -TaskName "Muse AI Bridge"
```

If using a manual server instead, stop it and relaunch it after testing rather than using the scheduled-task commands. For ZIP-based updates, extract into a separate directory, back up the current source and review/copy the changed source and tests into the existing checkout; never overwrite the virtual environment or local launcher. Keep the last working commit available for rollback. If an update is rejected, restore the working source and start it again; do not leave the task stopped unintentionally.

After updating, check `/v1/models`, send two follow-up prompts in one OpenCode conversation, restart the task, and send another prompt. Only the new message should be forwarded when the context is recognized. Test a small coding task as well. A compatible V4 catalog can migrate without a prime; a missing/incompatible protocol record or new remote thread may need one full prime.

When publishing changes to GitHub, review `git status` and stage only intended source/documentation. Never upload `.venv/`, `Start-Muse.ps1`, logs, cookies or private state. See [.gitignore](.gitignore).

## macOS and other clients

The existing POSIX setup remains available. Upstream tested macOS with muse-cli 0.3.14. Install the transport, sign into Muse using an appropriate supported browser and authenticate:

```bash
pipx install muse-cli==0.3.14
muse-cli auth export
muse-cli status
muse-cli send "Reply with exactly OK" --wait 300
```

Follow the transport's authentication prompts; for the newer Firefox workflow use a compatible version such as 0.3.31 and `muse-cli auth export --browser firefox`. Keep the cookie file private (`chmod 600 ~/.config/muse-cli/cookies.txt` on POSIX).

```bash
git clone https://github.com/Chowdhury-Siam/muse-cli-bridge.git
cd muse-cli-bridge
./install.sh
export PATH="$HOME/.local/bin:$PATH"
opencode-muse
```

The installer copies bridge code to `~/.local/share/muse-cli-bridge/` and scripts to `~/.local/bin/`. It does not install the transport or authenticate your account. The OpenCode launcher uses its own isolated XDG configuration. Alternatively, run `muse-shim` and configure your existing OpenCode client manually. On POSIX, rerun `./install.sh` after updating the checkout to refresh the installed copies.

| Client | Launcher | Guide |
| --- | --- | --- |
| OpenCode | `opencode-muse` | [OpenCode](docs/opencode.md) |
| Goose | `goose-muse` | [Goose](docs/goose.md) |
| Pi | `pi-muse` | [Pi](docs/pi.md) |
| Aider | `aider-muse` | [Aider](docs/aider.md) |
| Gemini CLI | Extra translation layer required | [Gemini CLI](docs/gemini-cli.md) |

Other clients with a compatible OpenAI-style endpoint may work, but are not guaranteed. Linux/WSL and the V4 changes have not been live-tested across all clients. See [compatible harnesses](docs/compatible-harnesses.md).

## Configuration reference

| Setting | Default | Purpose |
| --- | --- | --- |
| `--host` | `127.0.0.1` | Local bind address; keep it private |
| `--port` / `MUSE_SHIM_PORT` | `8787` | Server port |
| `--wait` | `300` | Transport reply wait, in seconds; Windows examples use 600 |
| `MUSE_STREAM_CMD` | Auto-discovery | Explicit streaming helper command |
| `MUSE_BRIDGE_HOME` | `~/.local/share/muse-cli-bridge` | Installed bridge location |
| `MUSE_SHIM_LOCAL_TITLE` | `1` | Locally answer recognized session title requests; `0` disables this |
| `MUSE_SHIM_SHELL_CAP` | `8000` | Shell result character budget |
| `MUSE_SHIM_HISTORY_MODE` | `compact` | History import on unrecognized context: `fresh`, `compact`, `full` |
| `MUSE_SHIM_HISTORY_CAP` | `1600` | Compact historical-context budget in characters (256–8,000) |
| `MUSE_SHIM_API_KEY` | `dummy` in setup | Placeholder supplied to OpenCode; not authentication |
| `X-Muse-Session` | Client-dependent | Optional request header identifying local context within a route |

### HTTP endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/health` | Local process health |
| GET | `/v1/models` | Model discovery |
| POST | `/v1/chat/completions` | Text chat and emulated tool calls, streaming or non-streaming |
| GET | `/v1/stats` | Current-process usage diagnostics |

Project routes insert `/projects/<slug>` before `/v1`. Use `muse-personal` as the model ID. This is a limited compatible API, not a full implementation of every OpenAI endpoint.

### Reasoning instructions

The bridge recognizes `/effort low`, `/effort medium`, `/effort high`, `/effort max` and `/effort status` as local chat commands. These set prompt instructions, not a native reasoning parameter or a guaranteed compute budget. The client must forward the command as message text; some clients intercept slash commands.

### Local files

| Location (relative to your home directory) | Purpose |
| --- | --- |
| `.config/muse-cli/cookies.txt` | Secret saved login |
| `.config/opencode/opencode.json` or `.jsonc` | OpenCode providers |
| `.local/state/muse-cli-bridge/thread.json` | Default remote thread mapping |
| `.local/state/muse-cli-bridge/context-v1.json` | Default context fingerprints |
| `.local/state/muse-cli-bridge/protocol-v1.json` | Default remote tool-catalog fingerprints |
| `.local/state/muse-cli-bridge/projects/` | Project thread mappings and fingerprints |
| `.local/state/muse-cli-bridge/effort.json` | Saved effort instruction |
| `muse-cli-bridge/.venv/` | Windows Python environment |
| `muse-cli-bridge/Start-Muse.ps1` | Windows local task launcher |
| `muse-cli-bridge/bridge.log` | Windows launcher log |

Do not share state or credentials. Do not run multiple servers against the same state directory at the same time.

## Troubleshooting

| Symptom | What to do |
| --- | --- |
| `muse-cli` not recognized | Restore the venv PATH in your current shell or use `.\.venv\Scripts\muse-cli.exe` from the checkout. |
| No cookies / authentication failed | Sign into Muse in a normal Firefox profile and repeat `auth export --browser firefox` with 0.3.31. |
| Chrome/Helium CDP timeout or Agent Browser `WinError 2` | Use the Firefox route; remote debugging and Agent Browser are not needed. |
| Connection refused | Verify the task/server is running and port 8787 is correct. |
| Address already in use | Stop the manual or scheduled bridge; check the listener before launching another. |
| Model not visible | Check the OpenCode 2.x JSON structure, environment variable and restart the client. |
| Model list works, chat returns HTTP 502 | Test direct Muse CLI, then test a real non-streaming API request. Inspect logs. |
| `stream helper ended without a reply` | Verify the helper uses the venv Python; stop retries; compare direct CLI, non-streaming API, and foreground bridge behavior. |
| `3221225794` / `0xC0000142` | Windows process initialization failure. Avoid `conhost --headless`, select Windows Console Host, and remove stale bridge processes before restarting. |
| Black console at login | Check the default terminal host and the scheduled task's hidden PowerShell action. |
| `NativeCommandError` in `bridge.log` | V6 sends ordinary shim diagnostics to stdout on Windows to avoid PowerShell 5.1 wrapping them as errors. Other subprocess errors may still appear. Check the HTTP status and actual error. |
| `full:thread-replaced` or `session not found` | Inspect `recovery` diagnostics and the saved thread ID. A confirmed missing session must be initialized again; do not delete state to troubleshoot. See [V6 recovery](docs/v6-recovery.md). |
| Repeated context/protocol | The first turn may need tool definitions. V3 bounds historical imports by default. Choose Fresh to avoid prior local history or Full for detailed recovery. Check consecutive turns and restart persistence. |
| Image/file attachment rejected | Enable experimental native image input as documented in [V4 features](docs/v4-features.md). A path or URL is not an uploaded image; unsupported formats and other binary files are rejected. |

### Recover from a failed background launch

Stop active OpenCode requests. In administrator PowerShell:

```powershell
Stop-ScheduledTask -TaskName "Muse AI Bridge"
Get-NetTCPConnection -LocalPort 8787 -State Listen -ErrorAction SilentlyContinue
```

If a listener remains, identify its owning process before stopping it:

```powershell
Get-NetTCPConnection -LocalPort 8787 -State Listen -ErrorAction SilentlyContinue |
    ForEach-Object { Get-CimInstance Win32_Process -Filter "ProcessId=$($_.OwningProcess)" } |
    Select-Object ProcessId, Name, CommandLine
```

Only stop a process after confirming it is your stale `muse_shim.py` server. Never kill every Python process. Verify that port 8787 is free, then use the manual launch in [step 5](#5-start-the-local-muse-api). If manual operation succeeds, restore the tested scheduled task settings from [Silent automatic startup](#silent-automatic-startup). Re-test a real request, not just `/v1/models`.

### Reset only the context tracker

If history is inconsistent, stop the bridge, back up and remove only the affected `context-v1.json`. If Muse forgets the tool protocol, also back up and remove the affected `protocol-v1.json` (remove both for a complete local context reset). Keep `thread.json` and the login file intact. Restarting after a reset does not erase messages on Muse.ai. See [V5 reset and diagnostics](docs/v5-protocol.md) and [project state layout](docs/project-routing.md).

### Renew authentication

Stop ongoing requests and, if using the task, stop it. Log in through Firefox again, then run:

```powershell
cd "$HOME\muse-cli-bridge"
.\.venv\Scripts\muse-cli.exe auth export --browser firefox
.\.venv\Scripts\muse-cli.exe status
.\.venv\Scripts\muse-cli.exe send "Reply with exactly OK" --wait 300
```

Start the same bridge again after confirming the reply. Do not post cookies or raw credential-bearing logs in issues.

## Development and testing

```powershell
cd "$HOME\muse-cli-bridge"
.\.venv\Scripts\python.exe -m py_compile harness\muse_shim.py harness\muse_stream.py
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

On POSIX use `python3 -m unittest discover -s tests -v`. The V7 regression suite contains 138 tests and uses mocked transports, isolated state, local HTTP, a stub streaming helper, image frame fixtures and temporary local Git repositories. It does not authenticate to Muse or spend account tokens. Passing the suite does not prove full live-service compatibility.

| Source | Responsibility |
| --- | --- |
| `harness/muse_shim.py` | HTTP API, tool conversion, routing, context and metrics |
| `harness/muse_stream.py` | Streaming transport helper and experimental native images |
| `harness/muse_supervisor.py` | Optional trusted Git update supervisor |
| `harness/muse_auth.py` | Original upstream POSIX-oriented auth helper |
| `harness/*-muse.sh` | POSIX client launchers |
| `tests/` | Regression tests |
| `docs/` | Detailed integration and architecture notes |

## Limitations and FAQ

- **Is it free?** The bridge is MIT-licensed and needs no separate official API key. Muse account access, quotas, promotions and charges are governed by Muse; unlimited usage or applicability of promotional tokens is not guaranteed.
- **Does it support images?** V4 adds opt-in experimental native inline image input, using the existing Muse CLI authentication and streaming helper. Other attachments remain unsupported; see the [V4 guide](docs/v4-features.md).
- **Why does the first message still contain instructions?** The first tool-enabled request for a genuinely new Muse thread needs a compact tool protocol. V5 retains this catalog across local conversations and restarts; changes use incremental updates. V3 still limits imported history, not the current task.
- **Why do tool calls appear on Muse.ai?** The bridge emulates tools through chat messages and converts the agent's tool requests into OpenCode tool calls. New results must be forwarded so Muse can reason over them.
- **Can it run tools in parallel?** V4 permits batches of independent read-only tools when the client allows them. The client controls actual execution and approval; remote Muse sends remain serialized.
- **Will it update automatically?** V4 includes an opt-in trusted Git update supervisor. Manual updates remain the default; review the [V4 guide](docs/v4-features.md) before enabling unattended code execution.
- **Is this an official model API?** No. The personal agent and internal transport can change without notice. The bridge cannot guarantee stable model limits, latency, accounting or continued access.
- **Can it see every local file?** Muse receives text provided by the client. OpenCode controls local file and shell access; respect tool approvals and avoid exposing sensitive material. The bridge does not provide a new sandbox or permission boundary.

## Documentation

- [V4 native images, parallel tools and automatic updates](docs/v4-features.md)
- [V5 persistent protocol and diagnostics](docs/v5-protocol.md)
- [V6 verified thread recovery](docs/v6-recovery.md)
- [V7 session resilience and lazy tools](docs/v7-resilience.md)
- [How it works](docs/how-it-works.md)
- [OpenCode integration](docs/opencode.md)
- [Streaming implementation](docs/streaming.md)
- [Persistent context management](docs/context-management.md)
- [Project routing and usage diagnostics](docs/project-routing.md)
- [Supported clients](docs/compatible-harnesses.md)

## Credits and license

- Original bridge: [RyanShook/muse-cli-bridge](https://github.com/RyanShook/muse-cli-bridge).
- This fork: [Chowdhury-Siam/muse-cli-bridge](https://github.com/Chowdhury-Siam/muse-cli-bridge).
- Muse transport: [nikships/muse-cli](https://github.com/nikships/muse-cli).
- Coding client: [OpenCode](https://github.com/anomalyco/opencode), and the independent projects listed in [CREDITS.md](CREDITS.md).

Distributed under the [MIT License](LICENSE). Original copyright, [NOTICE](NOTICE), and [third-party license](third_party/LICENSE-muse-cli.txt) are preserved. Muse is a product of Meta; the bridge and fork are independent and are not endorsed or supported by Meta.
