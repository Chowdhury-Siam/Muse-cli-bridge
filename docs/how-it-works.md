# How muse-cli-bridge works

> Unofficial community project. Not affiliated with, endorsed by, or supported by Meta. Not an official Muse API or CLI; built on the unofficial, reverse-engineered muse-cli transport, whose unversioned internal interfaces may break.

## The point: an agent, not a pipe

A model API is a pipe to a model: stateless, no memory of you, no tools unless you build them. This stack is built the other way around. The thinking end is your personal Muse agent, the same agent you talk to at muse.ai, replying in a real Muse thread with the memory and personal context it brings to your Muse chats. The working end is a harness on your own computer, which lends that agent its local tools (shell, files, search, processes) and runs them locally, under your permission gates. The bridge in the middle only translates between the two; what you end up with is your Muse assistant, with its context, doing real work on your machine from your CLI.

## The stack

1. **Harness** (OpenCode, Goose, Pi, or Aider) runs locally and owns the tools: shell, files, editors, executed on your computer under the harness's permission gates. It thinks it is talking to an OpenAI-compatible model endpoint.
2. **muse-shim** (`harness/muse_shim.py`) is a standard-library Python HTTP server on `127.0.0.1:8787` exposing `GET /v1/models` and `POST /v1/chat/completions` for the single model `muse-personal`.
3. **muse-cli** is the transport: the shim runs `muse-cli send --wait --thread <id>` for non-streaming turns, and `harness/muse_stream.py` (which imports the muse_cli package) for streaming turns and optional native image input.
4. **Your personal Muse agent** receives the turn as a message in one persistent side chat on muse.ai and replies in that chat.

## Default thread and optional project routes

All clients of the default route share a single Muse side chat. Explicit project routes use independent side chats; see [project routing](project-routing.md). Its id lives in `~/.local/state/muse-cli-bridge/thread.json`. Rules:

- On first use of a stored thread, V6 checks its history directly (an empty or archived history can still be accessible).
- Two consecutive explicit missing-session history results are required before replacing a stored thread. Uncertain verification preserves the mapping. Recovery after a missing-session send rejection follows the same verification; a known pre-send transient failure can retry with bounded backoff. Streaming failures after send begins are not automatically resent. A genuine replacement requires a fresh protocol and the configured history import. See [V6 recovery](v6-recovery.md).
- Clients resend local history on requests. Successful-turn fingerprints persist across restarts, so an extending transcript sends only new messages and skips a matching assistant reply. A verified trimmed-history overlap can also continue leanly. Unrecognized rewrites or switches use the configured [history-import mode](history-import.md), defaulting to a bounded Compact excerpt and retaining the active task and tool chain. See [context management](context-management.md).

## Prompt-mediated tool calls

There is no native function-calling channel through muse-cli, so the shim renders the harness's tool schemas into a compact prime (tool name, argument names and types, one-line description) and instructs the agent to answer either in plain text or with one fenced `muse-tool` block. The shim parses that block with a real JSON decoder and returns it as an OpenAI `tool_calls` response; the harness executes the tool; the result is rendered back, capped at 8,000 characters. V4 also accepts a single fenced JSON array of independent read-only calls, with result correlation by call position. See [V4 features](v4-features.md).

## Lean payload levers

- V5 compact tool prime, persisted independently per remote thread; incremental updates for changed tool catalogs instead of replaying unchanged definitions. See [V5 protocol](v5-protocol.md).
- Client system/developer prompts (tens of KB of harness boilerplate) are replaced by a one-line omission note; new user messages go through intact; earlier user messages on a context reset follow the selected import policy.
- A single short user message is forwarded as just that message when the context and tool protocol are already established.
- Session-title calls from the harness are answered locally from the user's own first message, at zero agent turns.
- `/effort low|medium|high|max` appends effort instruction text to prompts; the command itself is intercepted and answered locally.

## Limits that are part of the design

- **Single lane.** This shim serializes remote sends across all routes; separate project threads do not isolate account-wide memory. External clients writing to the same remote thread can still interfere.
- **Chat-paced latency.** Every turn is a real chat turn with the agent's full server-side context, which no client payload change can strip.
- **Zero usage numbers.** The transport exposes no token counts, so completions report usage as zeros. Local byte counters are available at `/v1/stats`, separate from billing.
- **Unofficial transport.** muse-cli speaks reverse-engineered, unversioned muse.ai gateway interfaces (HTTPS auth with your browser cookie, then an encrypted Noise-XX WebSocket). They can change without notice.
