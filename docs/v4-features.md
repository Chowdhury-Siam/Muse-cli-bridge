# V4 — Native images, parallel tools and GitHub auto-updates

V4 preserves the V3 history-import modes, authentication, project routes, streaming, local metrics and the existing Windows startup task. The new image transport and auto-updater are opt-in. Parallel read-only tool batches are enabled when the client permits them. The new features are implemented and regression-tested using local fixtures; live Muse and Windows behavior must still be checked.

## 1. Install V4 using your current Git checkout

When OpenCode is idle, open administrator PowerShell under the Windows account that owns the existing installation:

```powershell
cd "$HOME\muse-cli-bridge"
git status --short
git fetch origin
Stop-ScheduledTask -TaskName "Muse AI Bridge"
git pull --ff-only
if ($LASTEXITCODE -ne 0) { throw "Git update failed. Review the checkout before restarting." }
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
if ($LASTEXITCODE -ne 0) { throw "Tests failed. Restore the previous working commit before starting." }
Start-ScheduledTask -TaskName "Muse AI Bridge"
Invoke-RestMethod http://127.0.0.1:8787/v1/models
```

Never force a pull or overwrite local tracked changes. Keep the existing `.venv`, `Start-Muse.ps1`, Muse credentials, project state and OpenCode configuration. The first request may re-prime the updated tool protocol once. Test normal chat before enabling the optional features.

## 2. Native image input (experimental, opt-in)

The standard Muse CLI `send` command accepts text only. V4 adds a separate image-capable path to the existing streaming helper, using the image-item format described by the upstream [Muse Gadget SDK change](https://github.com/facebookincubator/muse-gadget-sdk/pull/197). The bridge sends real base64-decoded image contents in native image items, not an OCR summary or a text-only file path. The helper uses your existing Muse CLI authentication; no additional browser login or API key is required. Its compatibility with the personal Muse gateway and the installed Muse CLI version must be verified live; the upstream SDK and the personal gateway are not identical interfaces.

In `Start-Muse.ps1`, before the Python launch line, add:

```powershell
$env:MUSE_SHIM_IMAGES = "1"
```

Then, in `$HOME\.config\opencode\opencode.json` (or your actual provider configuration), change **only** the input capabilities of each Muse provider you wish to use with images:

```json
"capabilities": {
  "tools": true,
  "input": ["text", "image"],
  "output": ["text"]
}
```

Save the JSON, restart the Muse task and restart OpenCode. In a scratch conversation, attach a small non-sensitive PNG using OpenCode's image attachment UI and ask a question whose answer requires actually seeing the image. Check that the resulting image appears in the correct Muse thread and that the answer describes its visual contents. A text mention of a local path does not upload the file; the client must send an OpenAI-style `image_url` content part containing a base64 data URI. If OpenCode sends only the path, that client integration does not provide the binary image to the bridge.

- Accepted formats: PNG, JPEG, GIF and WebP; signature and base64 validation are performed locally. Images are limited to four per forwarded turn and 2 MiB total decoded size. The helper caps the serialized native-image request at 4 MiB and splits large request bodies into 16 KiB frames.
- Remote URLs and `file://` paths are rejected; the bridge does not fetch arbitrary URLs or read arbitrary disk paths on behalf of a request. Video, PDF and other binary uploads, image generation, and image-output rendering in OpenCode are not added.
- Image content is not saved in the fingerprint state or logged as base64. New attachments are forwarded to Muse and may be retained in your remote conversation. Recognized follow-up turns do not resend previously delivered attachments. Compact and Fresh omit historical images unless an active tool dependency requires the earlier transcript. Full mode can replay historical images and hit the size limit.
- `/v1/stats` exposes `image_input_bytes` separately; text estimates do not account for visual model token consumption. No billing metrics are exposed.
- If the gateway rejects the image format or framing, the bridge returns an explicit error; it does not silently fall back to text and claim to have seen the image. Disable the feature with `MUSE_SHIM_IMAGES=0` and restore text-only capabilities if needed.

## 3. Parallel tool calling

The bridge can now translate a single `muse-tool` fenced JSON array into multiple OpenAI-style calls. Each call has a unique ID; streamed calls include indices, and returning results are labeled with their corresponding batch position even if the client reorders them. The existing single-call protocol still works.

By default, only independent `read`, `glob`, `grep`, `webfetch`, and `websearch` calls may be batched (maximum eight). Writes, edits, shell commands, unknown tools, and dependent operations remain sequential. The bridge validates the entire batch before exposing it to the client. OpenCode retains ownership of execution and permission approvals; it may execute the calls concurrently or sequentially depending on its own implementation. Remote Muse sends remain serialized, and this is prompt-mediated multi-tool support rather than a native Meta function-calling API.

To force single-call compatibility, add before the launch line:

```powershell
$env:MUSE_SHIM_PARALLEL_TOOLS = "0"
```

The bridge also respects an explicit `parallel_tool_calls: false` in the client's request. V5 sends an incremental policy update when the batching setting changes; a new remote thread still requires a full protocol. Test in a scratch project using two independent reads; verify both tools and their results in OpenCode. Do not grant unrestricted permissions just to achieve parallelism.

## 4. Automatic GitHub updates (opt-in)

**Trust boundary:** Enabling this feature authorizes future commits from the exact configured Git remote to execute local Python code under your Windows user account, including their tests. Only enable it for a repository/branch you control and review. Do not use a fork or remote you do not trust. Tests and local health checks are not security audits.

The supervisor starts the bridge as a child using the existing environment, checks the trusted `origin/main` at startup and every 30 minutes by default, refuses dirty tracked files/divergent history/changed remotes, runs tests against a detached temporary worktree, and activates only a fast-forward candidate. When busy it retries later. A private random-key-protected loopback control endpoint lets it pause admissions only when the current bridge is idle, with no recorded outstanding tool batch, and idle for at least 120 seconds. This reduces disruption but cannot detect unsent work in OpenCode or other clients. A cancelled/abandoned tool chain can defer updates until the bridge is manually restarted. An arriving request during activation receives HTTP 503 and should retry.

After applying a candidate, the supervisor launches the bridge and checks the local HTTP health endpoint with a per-launch instance ID. If activation/health fails, it attempts to restore the previous commit using `git reset --keep` **only** if HEAD is still the candidate and tracked files are unchanged. It never automatically force-resets a user's changes. A failed candidate is skipped for the current supervisor process. The health check is local, not a live paid/account response test. New supervisor code is loaded at the next scheduled-task restart; the child bridge is reloaded immediately.

### Enable on Windows

Update to V4 manually first and verify text chat. Stop ongoing OpenCode tasks. Open the existing launcher:

```powershell
notepad "$HOME\muse-cli-bridge\Start-Muse.ps1"
```

Make a backup first if needed. Replace the existing Python launch line (the one containing `harness/muse_shim.py`) with this line, using the **exact** URL returned by `git remote get-url origin` for your trusted repository:

```powershell
& $py -u harness/muse_supervisor.py --trusted-remote "https://github.com/Chowdhury-Siam/muse-cli-bridge.git" --interval 1800 --port 8787 --wait 600 *> "$PSScriptRoot\bridge.log"
```

Do not change the preceding PATH, streaming helper, image/history settings or the following `exit $LASTEXITCODE`. Leave Task Scheduler's Windows Console Host-compatible PowerShell action unchanged. Then run:

```powershell
Stop-ScheduledTask -TaskName "Muse AI Bridge"
Start-ScheduledTask -TaskName "Muse AI Bridge"
Get-ScheduledTask -TaskName "Muse AI Bridge"
Invoke-RestMethod http://127.0.0.1:8787/health
Get-Content "$HOME\muse-cli-bridge\bridge.log" -Tail 30
```

The log should contain `[muse-updater] automatic update checks enabled`. The default interval is 1,800 seconds; `--interval` accepts at least 60 seconds. Busy candidates are retried within two minutes or the configured interval if shorter. On POSIX, the supervisor may be run from a Git checkout with the same Python environment and explicit remote; the copied `install.sh` launchers do not automatically install or enable it.

### Disable or recover

When the client is idle, stop the scheduled task and restore the original Python launch line:

```powershell
& $py -u harness/muse_shim.py --host 127.0.0.1 --port 8787 --wait 600 *> "$PSScriptRoot\bridge.log"
```

Check that port 8787 is free before starting the task again. If a previous supervisor child remains after stopping the task, inspect its PID and command line and stop only the Muse processes. Revert the launcher from your backup if necessary. If the updater refuses to roll back because of changed files, resolve the tracked working tree manually; do not use `git reset --hard` indiscriminately. Authentication, local fingerprints and project mappings are not part of the Git update.

## 5. Regression testing and limitations

The V4 tests use local HTTP, stubbed Muse transports, native-image frame fixtures, and temporary local Git repositories. They cover image validation and no resend after a recognized turn, multiple calls and result correlation, idle gating, candidate test failures, rejected remotes/local changes, successful fast-forward and rollback. They do not access a live Muse account or perform actual GitHub updates. Native image uploads and the supervisor have not been live-tested on Windows; check them before relying on them for real projects. Existing V3 features remain covered by their regression tests.
