# Project routing and usage diagnostics

This follow-up to the context-management update keeps the existing default URL, scheduled launcher and authentication unchanged. All additions are local to `harness/muse_shim.py`. No additional package is required.

## Separate Muse threads (opt-in)

The default endpoint remains `http://127.0.0.1:8787/v1`. It continues to use the existing terminal thread and context record. To isolate the chat transcript for a project, use a different base URL:

| Project | Base URL |
| --- | --- |
| Existing default | `http://127.0.0.1:8787/v1` |
| Auralis | `http://127.0.0.1:8787/projects/auralis/v1` |
| Yutaka | `http://127.0.0.1:8787/projects/yutaka/v1` |
| GateStream | `http://127.0.0.1:8787/projects/gatestream/v1` |

Slugs are case-sensitive, 1–64 characters, letters/digits/hyphen/underscore, starting with a letter or digit. The model remains `muse-personal`. Each project gets its own persistent remote thread (`Terminal (Muse: auralis)`, etc.) and context fingerprint record. Only a real chat completion creates a thread; model discovery and health checks do not. Stored threads are replaced only after confirmed missing-session history probes (see [V6 recovery](v6-recovery.md)). The default thread is never used as a fallback for a project.

The bridge does not infer the current project directory from chat contents or system prompts. Select the matching provider or explicitly set the corresponding base URL in your project configuration. For example, add the following entry inside the existing `providers` object in OpenCode 2.x (keep your original `muse-shim` and other providers):

```json
"muse-auralis": {
  "name": "Muse AI — Auralis",
  "env": ["MUSE_SHIM_API_KEY"],
  "package": "@opencode/ai/providers/openai-compatible",
  "settings": {
    "baseURL": "http://127.0.0.1:8787/projects/auralis/v1"
  },
  "models": {
    "muse-personal": {
      "name": "Personal Muse — Auralis",
      "capabilities": {"tools": true, "input": ["text"], "output": ["text"]},
      "limit": {"context": 200000, "output": 32000}
    }
  }
}
```

The snippet is a provider entry, not a complete JSON file. Copy it for other projects using unique provider IDs and corresponding URLs. Start a new OpenCode conversation when switching projects, so you do not import unrelated history into a new thread. V3 bounds that import by default; see [history import](history-import.md) for Fresh, Compact and Full modes. The first request primes the tool protocol; later recognized follow-ups omit the already delivered history. V5 retains the protocol independently of local conversation switches and sends incremental catalog changes. A genuinely new remote thread still needs a full prime. See [V5 protocol](v5-protocol.md).

Project state is under `~/.local/state/muse-cli-bridge/projects/<sha256-of-slug>/`, with a `thread.json` mapping and fingerprint-only `context-v1.json` and `protocol-v1.json` records. On Windows, `~` is the user profile directory. Do not commit or share these files. If you need to reset the context for a project, stop the bridge and delete only that project's `context-v1.json`; keep `protocol-v1.json` to preserve the known tool catalog and `thread.json` to preserve the mapped thread. If the tool protocol itself needs resetting, back up and remove both fingerprint files. A corrupted mapping should be recovered from backup rather than blindly discarded. Do not run multiple bridge processes sharing the same state directory.

Separate threads isolate forwarded conversation transcripts, not Muse's account-wide memory, permissions, local files, or server-side context. All sends still use the original serialized request lane. V4 supports independent read-only tool batches at the client, not simultaneous remote Muse sends.

## Smaller, more useful tool output

The bridge still forwards genuinely new tool results. ANSI escapes are stripped as before. Oversized shell results keep the first 75% and last 25% of their configured character budget, with an explicit omitted-character marker. This retains error and exit information frequently found at the end of logs. Other tool results retain their original 8,000-character cap. Output within the budget is not rewritten or deduplicated.

By default, shell output uses the same 8,000-character budget as before. To use a lower shell-specific limit, set `MUSE_SHIM_SHELL_CAP` (2,000–8,000 characters, clamped). In the existing Windows `Start-Muse.ps1`, optionally add:

```powershell
$env:MUSE_SHIM_SHELL_CAP = "4000"
```

Restart the scheduled task after editing the launcher. Smaller caps can require follow-up reads and are not always more efficient. The updated tool protocol also asks the model to use targeted reads and request missing parts of truncated results. Never remove all tool output: it is required for accurate code work.

## Usage diagnostics

```powershell
Invoke-RestMethod http://127.0.0.1:8787/v1/stats | ConvertTo-Json
```

Counters cover the current bridge process and are aggregated across projects. They reset when it restarts. `attempts` counts transport attempts (including failures/retries), `completed` counts received complete replies, `input_bytes` measures UTF-8 text submitted to the transport, and `reply_bytes` measures received full replies, including tool-call text. Local title and effort calls are not counted. These measurements do not include remote system prompts, server-side history, network framing, or internal reasoning. The optional bytes/4 fields are crude estimates, especially inaccurate for non-English text and code. `actual_token_usage` is null; the transport does not expose billing data. OpenAI-compatible response usage remains unchanged.

## Attachments and other limits

V4 provides optional native inline images via the streaming helper, client-controlled read-only multi-tool batches, and a trusted Git update supervisor. See [V4 features](v4-features.md) for setup and limitations. Local file paths and arbitrary binary attachments are not uploaded automatically. Usage statistics distinguish decoded image bytes from text bytes; neither is actual billing data.

## Upgrade and verify

The existing Windows virtual environment, `Start-Muse.ps1`, scheduled task, default terminal host, cookies and OpenCode settings should remain in place. Copy the source changes into your fork, commit reviewed source files and push to your branch. Pull on the installed `siam-main` branch with `git pull --ff-only` while the task is stopped. Run `python -m unittest discover -s tests -v` using the existing venv; restart the task. Check `/v1/models`, make a real default chat request, then verify opt-in project routing and restart persistence with small test messages. The tests simulate the Muse transport; live Windows behavior still needs verification. Do not reconfigure authentication. The optional V4 supervisor and images require the explicit settings documented in the V4 guide.
