#!/usr/bin/env python3
"""muse-shim: localhost OpenAI-compatible endpoint in front of muse-cli.

Purpose : most open-source harnesses accept
a custom OpenAI-compatible endpoint with zero code changes. This shim lets
a harness run UNMODIFIED against your personal Muse agent (tested end to
end with OpenCode, Goose, Pi, and Aider; other OpenAI-compatible clients,
for example Hermes, Cline, Continue, and smolagents, are in the same class
and should work the same way):

    harness --(POST /v1/chat/completions)--> muse-shim (this file, localhost)
      --(muse-cli send --wait --thread <the one shim thread>)--> personal Muse

Translation: incoming messages + OpenAI tool schemas are rendered into the
muse-cli-bridge prompt protocol (the agent is taught to answer either in plain text
or with ONE fenced ```muse-tool block containing a single call or a batch
of independent read-only calls); a fenced reply is parsed back into an OpenAI `tool_calls`
response, plain text into a normal assistant message. Usage is reported
as zeros (the transport exposes no token counts).

Streaming (docs/streaming.md): `stream: true` is REAL streaming. The turn runs
through muse_stream.py, which subscribes to the gateway's delta events for
the thread and forwards each text chunk as its own SSE chunk the moment
it lands. A reply that is a muse-tool call is never streamed as text: the
classifier buffers anything that could be the fence and tool calls are
delivered atomically at completion, in the same two-chunk shape this
shim always used. Non-streaming text requests keep the `send --wait` path.
Opt-in native image requests use the helper for either response mode.

Lean payloads (also docs/streaming.md): the shim forwards as little as it can.
(a) The protocol prime carries a COMPACT tool summary (name, arg
names/types, one-line description), not the client's full JSON schemas,
and is sent once per thread per tool set, not per turn. (b) Client
system/developer prompts (tens of KB of harness boilerplate) are replaced
by a one-line omission note; the user's messages, which already carry
cwd and timestamps, go through intact. (c) A tool-less turn consisting of
a single short user message is forwarded as just that message (no reset
note, no role prefix). (d) Client session-title calls are answered locally from the user's own
words and never reach the agent thread at all (disable with
MUSE_SHIM_LOCAL_TITLE=0). Two shapes are detected: Goose's system
"Generate a short title..." and OpenCode's user-message shape ("Here is
the first message of the conversation: ... Reply with only the title."),
the latter only recognized since a later fix (before that, every
OpenCode session burned a real agent turn on titling).
(e) Oversized tool RESULT payloads are capped at 8,000 chars when
forwarded (with a "[truncated N chars]" note), so a giant file dump
does not ride every subsequent turn. (f) The protocol prime instructs
the agent to answer tersely (headline style, no restating context, no
narrating tool use) so reply payloads stay light too. The stripping in
(b) and the title interception in (d) are client-agnostic: they apply
to every client's system/developer messages and session-title calls,
OpenCode's included, not just Goose's.

Prompt-text effort control (/effort): the level is appended as
instruction text inside the prompt, and that text materially changes
the depth and care of the reply; there is no separate API effort
parameter through this transport. When the newest user message is an
`/effort <level>` command (low, medium, high, max; `/effort` or
`/effort status` reports the current level), the shim stores the level
in ~/.local/state/muse-cli-bridge/effort.json, answers LOCALLY (no agent
turn, no chat traffic), and appends the level's text to the end of
every send until changed. Default: no append.
What the shim cannot do: the Muse runtime wraps every side-chat turn in
its own standing context (memory, goals, instructions) on the VM side;
no client payload change can strip that, and none is claimed to.

Thread mapping: ONE persistent muse-cli thread for the WHOLE TERMINAL
STACK, shared by every client of this shim. Its id
lives in the single shared store, ~/.local/state/muse-cli-bridge/thread.json;
whichever client resolves the thread first wins, and later clients adopt
the same id. The thread's title is
"Terminal (muse-cli-bridge)". (The shim's old private store, shim-thread.json,
is retired: it is deleted on first resolution and never consulted again.
Before that, two harnesses each owning a thread is why users kept seeing
two terminal side chats, and before THAT the shim mapped one thread per
session key and started a fresh thread whenever a client's history did
not extend the previous one; a single Goose trial spawned nine
"Terminal (muse-cli-bridge)" side chats that way.)

V6 thread recovery: verify stored sessions with read-only history probes on
first use and after explicit session-not-found errors. Two independent missing
results are required before replacement. Transient or ambiguous failures keep
existing state; only known pre-send failures may be retried automatically.
A confirmed replacement still needs the compact protocol and active context.

History handling: the last successfully delivered local transcript is
tracked by a compact prefix fingerprint, count and returned assistant reply
fingerprint, persisted atomically to context-v1.json. Continuing requests
send only new messages, omitting the exact assistant reply already known by
Muse. A switch, rewrite or thread recreation uses the configured history
import policy (compact by default), without system boilerplate. V5 persists the
compact tool catalog independently of transcript tracking in protocol-v1.json;
new local conversations do not need a full prime on the same known remote
thread. Changed catalogs receive incremental updates, and sends are serialized. The default URL retains
its shared thread. Opt-in /projects/<slug>/v1 routes maintain independent
remote threads and context fingerprints. X-Muse-Session identifies the
local context within a route. See docs/project-routing.md.

Localhost only by default (binds 127.0.0.1). Stdlib only.
"""
import argparse, ast, base64, binascii, hashlib, hmac, json, os, pathlib, re, shlex, shutil, subprocess, sys, threading, time, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAC_STATE = pathlib.Path.home() / ".local" / "state" / "muse-cli-bridge"
THREAD_FILE = MAC_STATE / "thread.json"  # THE shared store (muse-cli-bridge uses it too)
LEGACY_SHIM_THREAD_FILE = MAC_STATE / "shim-thread.json"  # retired; deleted, never read
CHAT_TITLE = "Terminal (muse-cli-bridge)"
MODEL_ID = "muse-personal"
PROJECT_SLUG = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}\Z")
_project_threads = {}
_stats_lock = threading.Lock()
_STATS_DEFAULT = {"attempts": 0, "completed": 0, "input_bytes": 0, "reply_bytes": 0,
                  "image_input_bytes": 0, "protocol_bytes": 0, "deferred_attempts": 0,
                  "thread_creations": 0, "thread_replacements": 0, "same_thread_retries": 0,
                  "recovery_failures": 0}
_stats = dict(_STATS_DEFAULT)
_route_stats = {}


def _count(project, **increments):
    with _stats_lock:
        route = _route_stats.setdefault(project, dict(_STATS_DEFAULT))
        for key, value in increments.items():
            _stats[key] += value
            route[key] += value


def _record_attempt(text, images=None, *, project=None, plan=None):
    _count(project, attempts=1, input_bytes=len(text.encode("utf-8")),
           image_input_bytes=sum(len(base64.b64decode(x["data_base64"])) for x in (images or [])),
           protocol_bytes=(plan or {}).get("_protocol_bytes", 0),
           deferred_attempts=int(bool((plan or {}).get("_deferred"))))


def _record_reply(reply, project=None):
    _count(project, completed=1, reply_bytes=len(reply.encode("utf-8")))


def _stats_snapshot(project=None):
    with _stats_lock:
        data = dict(_stats if project is None else _route_stats.get(project, _STATS_DEFAULT))
        default = dict(_route_stats.get(None, _STATS_DEFAULT))
    result = {**data, "scope": "current process; remote send attempts and completed replies",
              "project": project, "protocol_bytes_scope": "included in input_bytes, not additional",
              "image_input_bytes_scope": "decoded image bytes, separate from text/token estimates",
              "rough_input_tokens_bytes_div_4": round(data["input_bytes"] / 4),
              "rough_reply_tokens_bytes_div_4": round(data["reply_bytes"] / 4),
              "actual_token_usage": None, "vm_observation": _read_vm_observation()}
    if project is None:
        result["default_route"] = default
    result["recent_lifecycle"] = _read_lifecycle(project)
    return result


def _project_dir(project):
    if not isinstance(project, str) or not PROJECT_SLUG.fullmatch(project):
        raise ValueError("invalid project name (use 1-64 letters, digits, underscores or hyphens)")
    # Hash prevents Windows case-insensitive filename aliases and reserved names.
    return MAC_STATE / "projects" / hashlib.sha256(project.encode("utf-8")).hexdigest()

def _route(path):
    match = re.fullmatch(r"/projects/([a-zA-Z0-9][a-zA-Z0-9_-]{0,63})(/.*)", path)
    return (match.group(1), match.group(2)) if match else (None, path)
WAIT_DEFAULT = 300
RECOVERY_BACKOFF = (0.5, 1.0)  # two retries, pre-send operations only
PROBE_TIMEOUT = 20
RESET_NOTE = "[new local conversation; keep tool protocol; focus on current task]"
TITLE_SYSTEM_MARKER = "Generate a short title"
LEAN_MAX_CHARS = 600
TOOL_RESULT_CAP = 8000  # chars; past this a forwarded tool result is truncated
HISTORY_MODE_DEFAULT = "compact"
HISTORY_CAP_DEFAULT = 1600
HISTORY_MODES = ("fresh", "compact", "full")


def _history_mode():
    mode = os.environ.get("MUSE_SHIM_HISTORY_MODE", HISTORY_MODE_DEFAULT).strip().lower()
    if mode not in HISTORY_MODES:
        raise ValueError("MUSE_SHIM_HISTORY_MODE must be fresh, compact or full")
    return mode


def _history_cap():
    try:
        return max(256, min(8000, int(os.environ.get("MUSE_SHIM_HISTORY_CAP", HISTORY_CAP_DEFAULT))))
    except ValueError:
        raise ValueError("MUSE_SHIM_HISTORY_CAP must be an integer") from None

def _shell_result_cap():
    # Opt-in smaller output budget; never affect read/edit tool output.
    try:
        return max(2000, min(TOOL_RESULT_CAP, int(os.environ.get("MUSE_SHIM_SHELL_CAP", TOOL_RESULT_CAP))))
    except ValueError:
        return TOOL_RESULT_CAP
# Strip terminal formatting only, not printable source or ordinary whitespace.
_ANSI_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")

# ------------------------------------------------- prompt-text effort control
# /effort: the level is appended as instruction text inside the prompt,
# and that text materially changes the depth and care of the reply;
# there is no separate API effort parameter through this transport.
EFFORT_FILE = MAC_STATE / "effort.json"
EFFORT_APPENDS = {
    "low": "[effort: low] Answer fast and briefly. Minimal reasoning, no extras.",
    "medium": "[effort: medium] Reason normally, keep it tight.",
    "high": "[effort: high] Think deeply and thoroughly before answering. Check your work.",
    "max": ("[effort: max] Maximum depth: exhaustive reasoning, verify every step, "
            "consider alternatives before answering.\n"
            "[turbo] Full pace: pursue every angle in parallel, heavy effort, "
            "no economizing; be as fast as the depth allows."),
}

def load_effort():
    """The stored effort level, or None (default: no append)."""
    try:
        if EFFORT_FILE.is_file():
            lvl = json.loads(EFFORT_FILE.read_text()).get("level")
            if lvl in EFFORT_APPENDS:
                return lvl
    except Exception:
        pass
    return None

def save_effort(level):
    try:
        MAC_STATE.mkdir(parents=True, exist_ok=True)
        EFFORT_FILE.write_text(json.dumps({"level": level}) + "\n")
    except Exception:
        pass

def effort_append():
    lvl = load_effort()
    return EFFORT_APPENDS[lvl] if lvl else None

def detect_effort_command(messages):
    """If the newest user message is an /effort command, handle it
    locally and return the reply text; otherwise return None. Local
    handling means zero agent turns and zero chat traffic."""
    text = ""
    for m in reversed(messages or []):
        if m.get("role") == "user":
            text = _message_text(m).strip()
            break
    if not (text == "/effort" or text.startswith("/effort ") or text.startswith("/effort\t")):
        return None
    arg = text[len("/effort"):].strip().lower()
    if arg in ("", "status"):
        cur = load_effort()
        return f"Effort: {cur}." if cur else "Effort: off (no effort text is appended)."
    if arg in EFFORT_APPENDS:
        save_effort(arg)
        return (f"Effort set to {arg}. The {arg} effort text will be appended "
                "to your prompts until changed.")
    return "Invalid effort level. Use one of: low, medium, high, max (or /effort status)."
TITLE_STOPWORDS = {"a", "an", "the", "with", "for", "and", "or", "to", "of",
                   "in", "on", "is", "it", "me", "my", "please"}

_lock = threading.Lock()
# One remote thread has one active local context. Only fingerprints are saved,
# not conversation text, credentials, tool output or tool schemas.
CONTEXT_FILE = MAC_STATE / "context-v1.json"
_context = None
_context_loaded = False
_turn_lock = threading.Lock()  # serialize sends, including streaming, on the shared thread
_last_activity = time.monotonic()
_pending_tools = set()
_maintenance = False


def _update_authorized(handler):
    key = os.environ.get("MUSE_SHIM_UPDATE_KEY", "")
    return bool(key and handler.client_address[0] in ("127.0.0.1", "::1")
                and hmac.compare_digest(key, handler.headers.get("X-Muse-Update-Key", "")))

_thread_id = None        # the one shim thread (in-memory)
_thread_loaded = False   # stored thread has been read/validated in this process
_thread_origin = None    # "stored" | "created" (how _thread_id was obtained)

class ThreadGoneError(RuntimeError):
    """Explicit missing-session rejection, subject to independent verification."""
    def __init__(self, message, *, retry_same=True):
        super().__init__(message)
        self.retry_same = retry_same

class PreSendError(RuntimeError):
    """A transient streaming-helper failure before any send was attempted."""


def find_muse_cli():
    return shutil.which("muse-cli") or str(pathlib.Path.home() / ".local" / "bin" / "muse-cli")


def _cli_json(argv, timeout):
    r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(f"muse-cli {argv[1]} failed ({r.returncode}): {(r.stderr or r.stdout)[:600]}")
    return json.loads(r.stdout)


def _gateway_error(text):
    """Parse the actual GatewayError representation, not arbitrary substrings.
    Return only status, code, message; never log untrusted raw payloads.
    """
    match = re.search(r"gateway status=(\d{3}) payload=(.+)$", str(text), re.M)
    if not match:
        return None, None, None
    status = int(match.group(1))
    try:
        payload = ast.literal_eval(match.group(2))
        value = json.loads(payload)
        error = value.get("error") or {}
        return status, error.get("code"), error.get("message")
    except (ValueError, SyntaxError, TypeError, AttributeError):
        return status, None, None


def _looks_not_found(text):
    status, code, message = _gateway_error(text)
    return (status == 404 and code == "not_found" and isinstance(message, str)
            and message.strip().lower() == "session not found")


def _recovery_log(message):
    # No message text, image bytes, cookies or raw gateway payloads.
    sys.stderr.write(f"[muse-shim] recovery {message}\n")


# ---------------------------------------------------------------- thread

LIFECYCLE_LIMIT = 64


def _lifecycle_path(project):
    return (MAC_STATE if project is None else _project_dir(project)) / "lifecycle-v1.json"


def _read_lifecycle(project):
    try:
        value = json.loads(_lifecycle_path(project).read_text(encoding="utf-8"))
        if isinstance(value, list):
            return [row for row in value[-LIFECYCLE_LIMIT:] if isinstance(row, dict)]
    except (OSError, ValueError):
        pass
    return []


def _lifecycle(project, event, thread=None, **fields):
    # Only fixed event names, known thread IDs and non-content metadata are passed here.
    vm = _read_vm_observation()
    row = {"at": int(time.time()), "event": event, "thread": thread,
           "last_observed_vm": vm["fingerprint"] if vm else None, **fields}
    try:
        _atomic_json(_lifecycle_path(project), (_read_lifecycle(project) + [row])[-LIFECYCLE_LIMIT:])
    except OSError:
        _recovery_log("warning=lifecycle-state-not-persisted")
    _recovery_log(f"lifecycle route={project or 'default'} event={event} thread={thread}")


def _read_vm_observation():
    try:
        value = json.loads((MAC_STATE / "vm-v1.json").read_text(encoding="utf-8"))
        if (isinstance(value, dict) and isinstance(value.get("fingerprint"), str)
                and re.fullmatch(r"[a-f0-9]{64}", value["fingerprint"])):
            return value
    except (OSError, ValueError):
        pass
    return None


def _observe_vm(fingerprint):
    # The helper hashes gw.vm_id before emitting. No extra network request,
    # credential access or raw VM identity in the local state or logs.
    if not isinstance(fingerprint, str) or not re.fullmatch(r"[a-f0-9]{64}", fingerprint):
        return
    prior = _read_vm_observation()
    if prior and prior["fingerprint"] == fingerprint:
        return
    changed = bool(prior)
    row = {"fingerprint": fingerprint, "observed_at": int(time.time()),
           "previous_fingerprint": prior["fingerprint"] if prior else None,
           "event": "changed" if changed else "first-observation"}
    try:
        _atomic_json(MAC_STATE / "vm-v1.json", row)
    except OSError:
        _recovery_log("warning=vm-state-not-persisted")
    _recovery_log(f"vm={row['event']} fingerprint={fingerprint[:12]}")
    # A changed VM is diagnostic only, never sufficient to discard a session.


def _save_thread(tid):
    try:
        _atomic_json(THREAD_FILE, {"thread_id": tid, "title": CHAT_TITLE})
    except OSError:
        _recovery_log("warning=default-thread-state-not-persisted")

def _load_stored_thread():
    """The shared store only. The retired shim-thread.json is never read:
    two stores naming two threads is exactly the bug being removed."""
    try:
        if THREAD_FILE.is_file():
            return json.loads(THREAD_FILE.read_text()).get("thread_id")
    except Exception:
        pass
    return None

def _retire_legacy_store():
    """Delete the retired shim-thread.json once the shared store rules.
    Best effort; a leftover file is inert because nothing reads it."""
    try:
        if LEGACY_SHIM_THREAD_FILE.is_file():
            LEGACY_SHIM_THREAD_FILE.unlink()
    except Exception:
        pass

def _probe_thread(tid):
    """One read-only history check. A successful empty history is live.
    A generic 404, malformed response, auth failure or timeout is unknown.
    """
    try:
        r = subprocess.run([find_muse_cli(), "history", "--thread", tid, "--limit", "1"],
                           capture_output=True, text=True, timeout=PROBE_TIMEOUT)
        if r.returncode == 0:
            return "live" if isinstance(json.loads(r.stdout), list) else "unknown"
        error = (r.stderr or "") + "\n" + (r.stdout or "")
        if _looks_not_found(error):
            return "missing"
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return "unknown"


def _verify_thread(tid):
    """Require two consecutive explicit missing-session responses. A positive
    history result wins; uncertainty never authorizes creation. Retry only
    this read-only operation with bounded exponential backoff.
    """
    missing = 0
    for attempt in range(len(RECOVERY_BACKOFF) + 1):
        result = _probe_thread(tid)
        _recovery_log(f"probe thread={tid} attempt={attempt + 1} result={result}")
        if result == "live":
            return "live"
        missing = missing + 1 if result == "missing" else 0
        if missing >= 2:
            return "missing"
        if attempt < len(RECOVERY_BACKOFF):
            time.sleep(RECOVERY_BACKOFF[attempt])
    return "unknown"


def _thread_exists(tid):
    # Initial resolution keeps the existing mapping if the service is uncertain.
    return _verify_thread(tid) != "missing"


def _create_thread():
    cli = find_muse_cli()
    out = _cli_json([cli, "session-start", "--title", CHAT_TITLE], 60)
    tid = out.get("session_id") or out.get("id")
    if not tid:
        raise RuntimeError(f"session-start returned no id: {str(out)[:300]}")
    _save_thread(tid)
    return tid

def ensure_thread():
    """Return the one shared terminal thread, creating it only when no
    live or potentially reachable stored thread exists. Startup consistency:
    the resolved id is (re)written to the shared store, so a stale store
    is repaired from the live thread, never the other way round."""
    global _thread_id, _thread_loaded, _thread_origin
    with _lock:
        if _thread_id:
            return _thread_id
        if not _thread_loaded:
            stored = _load_stored_thread()
            if stored and _thread_exists(stored):
                _thread_id = stored
                _thread_loaded = True
                _thread_origin = "stored"
                _retire_legacy_store()
                _lifecycle(None, "stored-thread-retained", _thread_id)
                return _thread_id
            if stored:
                sys.stderr.write(f"[muse-shim] stored thread {stored} no longer exists; "
                                 "recreating it (confirmed missing)\n")
            _thread_id = _create_thread()
            _thread_loaded = True
            _thread_origin = "created"
            _retire_legacy_store()
            _count(None, thread_creations=1, thread_replacements=int(bool(stored)))
            _lifecycle(None, "replace-confirmed-missing" if stored else "created", _thread_id,
                       previous_thread=stored)
            return _thread_id
    return _thread_id

def _recreate_thread():
    """Self-heal after a send failed as not-found. First re-read the
    shared store: muse-cli-bridge may already have recreated the thread and
    updated the store, in which case adopt its id (the two harnesses
    must never hold different ids). Only when the store still names the
    dead thread (or nothing live) create exactly one fresh one and
    persist it. Session delta state is kept; the caller resends the
    protocol prime with the retried turn."""
    global _thread_id, _thread_loaded, _thread_origin
    with _lock:
        old = _thread_id
        stored = _load_stored_thread()
        if stored and stored != old and _thread_exists(stored):
            _thread_id = stored
            _thread_loaded = True
            _thread_origin = "stored"
            sys.stderr.write(f"[muse-shim] thread {old} was confirmed missing; adopted the "
                             f"shared store's replacement thread {stored} instead of "
                             "creating a second one\n")
            _retire_legacy_store()
            return _thread_id
        _thread_id = _create_thread()
        _count(None, thread_creations=1)
        _thread_loaded = True
        _thread_origin = "created"
        sys.stderr.write(f"[muse-shim] thread {old} was confirmed missing; recreated as "
                         f"{_thread_id} (confirmed missing)\n")
        _retire_legacy_store()
        return _thread_id

def _project_thread(project, *, replace=None):
    """Resolve an explicitly scoped project; never adopt the default thread.
    Called under the global turn lock, so all sends remain serialized.
    """
    path = _project_dir(project) / "thread.json"
    cached = _project_threads.get(project)
    if cached and replace is None:
        try:
            saved = json.loads(path.read_text(encoding="utf-8")).get("thread_id")
        except FileNotFoundError:
            saved = None
        if saved != cached:
            _atomic_json(path, {"thread_id": cached, "project": project})
        return cached
    stored = None
    try:
        stored = json.loads(path.read_text(encoding="utf-8")).get("thread_id")
    except FileNotFoundError:
        pass
    except (ValueError, AttributeError) as exc:
        raise RuntimeError("invalid project thread state; recover the thread.json before retrying") from exc
    if isinstance(stored, str) and stored and stored != replace and _thread_exists(stored):
        _project_threads[project] = stored
        if replace is None:
            _lifecycle(project, "stored-thread-retained", stored)
        return stored
    out = _cli_json([find_muse_cli(), "session-start", "--title", f"Terminal (Muse: {project})"], 60)
    tid = out.get("session_id") or out.get("id")
    if not isinstance(tid, str) or not tid:
        raise RuntimeError("session-start returned no project thread id")
    # Keep the new id in memory even if disk write fails; do not issue another
    # create blindly on retry in this process.
    _project_threads[project] = tid
    _atomic_json(path, {"thread_id": tid, "project": project})
    if replace is None:
        _count(project, thread_creations=1, thread_replacements=int(bool(stored)))
        _lifecycle(project, "replace-confirmed-missing" if stored else "created", tid,
                   previous_thread=stored)
    else:
        _count(project, thread_creations=1)
    return tid


def cli_send(thread, text, wait):
    cli = find_muse_cli()
    try:
        out = _cli_json([cli, "send", text, "--wait", str(wait), "--thread", thread], wait + 60)
    except RuntimeError as e:
        if _looks_not_found(e):
            raise ThreadGoneError(str(e), retry_same=False) from e
        raise
    reply = (out.get("reply") or {}).get("text") or out.get("text") or ""
    if not reply:
        raise RuntimeError(f"no reply within {wait}s (muse-cli note: {out.get('note')})")
    return reply

# ---------------------------------------------------------------- streaming

def stream_helper_cmd():
    """Command prefix that runs muse_stream.py, or None when unavailable.

    MUSE_STREAM_CMD (a shell-style command string) overrides everything
    (tests use it to point at a stub). Default: muse_stream.py sitting
    next to this file, run by the muse-cli pipx venv python (the only
    interpreter with the muse_cli package), discovered by resolving the
    muse-cli symlink, with the conventional pipx path as fallback."""
    override = os.environ.get("MUSE_STREAM_CMD")
    if override:
        return shlex.split(override)
    helper = pathlib.Path(__file__).resolve().parent / "muse_stream.py"
    if not helper.is_file():
        alt = pathlib.Path(os.environ.get("MUSE_BRIDGE_HOME", str(pathlib.Path.home() / ".local" / "share" / "muse-cli-bridge"))) / "muse_stream.py"
        if alt.is_file():
            helper = alt
        else:
            return None
    py = None
    try:
        parent = pathlib.Path(find_muse_cli()).resolve().parent
        for name in ("python.exe", "python") if os.name == "nt" else ("python",):
            cand = parent / name
            if cand.is_file():
                py = str(cand)
                break
    except Exception:
        pass
    if not py:
        cand = pathlib.Path.home() / ".local" / "pipx" / "venvs" / "muse-cli" / "bin" / "python"
        if cand.exists():
            py = str(cand)
    if not py:
        return None
    return [py, str(helper)]

def cli_send_stream(thread, text, wait, on_delta, images=None):
    """One streaming turn via muse_stream.py. on_delta(chunk) is called
    with each reply text chunk as the agent writes it. Returns
    (final_text, {"via": ..., "diverged": bool}). Raises ThreadGoneError
    / RuntimeError with the same conventions as cli_send."""
    cmd = stream_helper_cmd()
    if not cmd:
        raise RuntimeError("stream helper unavailable (muse_stream.py or the "
                           "muse-cli venv python not found)")
    argv = cmd + ["--wait", str(wait)] + (["--thread", thread] if thread else [])
    if images:
        argv.append("--image-input")
    p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8")
    killer = threading.Timer(wait + 120, p.kill)
    killer.start()
    try:
        try:
            p.stdin.write(json.dumps({"text": text, "images": images}) if images else text)
            p.stdin.close()
        except Exception:
            pass
        final, via, diverged, err = None, None, False, None
        send_started = False
        for line in p.stdout:
            try:
                ev = json.loads(line)
            except Exception:
                continue
            kind = ev.get("type")
            if kind in ("send-started", "sent", "start", "delta", "final"):
                send_started = True
            if kind == "vm-identity":
                _observe_vm(ev.get("fingerprint"))
            elif kind == "delta":
                if ev.get("text"):
                    on_delta(ev["text"])
            elif kind == "final":
                final, via, diverged = ev.get("text") or "", ev.get("via"), bool(ev.get("diverged"))
            elif kind == "error":
                err = ev
        p.wait()
    finally:
        killer.cancel()
        if p.poll() is None:
            p.kill()
            p.wait()
        if p.stdin and not p.stdin.closed:
            p.stdin.close()
        if p.stdout:
            p.stdout.close()
    if final is None:
        message = (err or {}).get("message") or f"stream helper ended without a reply (exit code {p.returncode})"
        stage = (err or {}).get("stage")
        if not send_started and stage == "pre-send":
            if err.get("kind") in ("history", "gateway") and _looks_not_found(message):
                raise ThreadGoneError(message)
            if err.get("retryable") is True:
                raise PreSendError(message)
        if send_started:
            status, _, _ = _gateway_error(message)
            _recovery_log(f"send-outcome=uncertain status={status or 'unknown'} action=preserve-thread no-automatic-resend")
        raise RuntimeError(message)
    return final, {"via": via, "diverged": diverged}

class _StreamClassifier:
    """Split a streaming reply into (streamable text) vs (tool call).

    The agent's tool replies are a single fenced ```muse-tool block and
    must be delivered atomically, never as visible text. Anything whose
    first non-space characters could still become that fence is buffered;
    the moment the text diverges from the fence it is classified as text
    and flows. Once classified as tool, everything stays buffered."""
    FENCE = "```muse-tool"

    def __init__(self):
        self.pending = ""
        self.mode = None  # None | "text" | "tool"
        self._emitted = []

    def feed(self, piece):
        """Return the text pieces that may be emitted to the client now."""
        if self.mode == "tool":
            return []
        self.pending += piece
        if self.mode == "text":
            out, self.pending = self.pending, ""
            if out:
                self._emitted.append(out)
            return [out] if out else []
        s = self.pending.lstrip()
        if not s:
            return []
        if s.startswith(self.FENCE):
            self.mode = "tool"
            return []
        if self.FENCE.startswith(s):
            return []  # still a strict prefix of the fence: keep waiting
        self.mode = "text"
        out, self.pending = self.pending, ""
        self._emitted.append(out)
        return [out]

    def emitted_text(self):
        return "".join(self._emitted)

# ---------------------------------------------------------------- rendering

def render_tools(tools):
    """Extract the caller's tool definitions (name, schema, description)."""
    fns = []
    for t in tools or []:
        fn = (t or {}).get("function") or {}
        if fn.get("name"):
            fns.append({"name": fn["name"], "args_schema": fn.get("parameters", {}),
                        "description": fn.get("description", "")})
    return fns

def _schema_type(sch):
    t = sch.get("type")
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), "any")
    if not t:
        t = "object" if "properties" in sch else "any"
    if t == "array":
        items = sch.get("items") or {}
        t = f"array<{_schema_type(items) if isinstance(items, dict) else 'any'}>"
    return str(t)

def compact_tool_line(fn):
    """One line per tool for the prime: name, arg names with types
    (? = optional, enum values inlined when short), one-line description.
    The agent needs exactly this to emit a correct muse-tool call; the
    client's full nested JSON schemas (13 KB for Goose's 17 tools) do not
    improve call correctness and are not forwarded."""
    schema = fn.get("args_schema") or {}
    props = schema.get("properties") or {}
    required = set(schema.get("required") or [])
    args = []
    for aname, asch in sorted(props.items()):
        if not isinstance(asch, dict):
            asch = {}
        mark = "" if aname in required else "?"
        extra = ""
        enum = asch.get("enum")
        if isinstance(enum, list) and 0 < len(enum) <= 6:
            extra = "=" + "|".join(str(v) for v in enum)
        args.append(f"{aname}{mark}: {_schema_type(asch)}{extra}")
    desc = " ".join((fn.get("description") or "").split())
    if len(desc) > 140:
        desc = desc[:137] + "..."
    line = f"- {fn['name']}({', '.join(args)})"
    return f"{line}: {desc}" if desc else line

PARALLEL_SAFE = {"read", "glob", "grep", "webfetch", "websearch"}
MAX_PARALLEL = 8

def _legacy_prime_text(fns, parallel=True):
    lines = "\n".join(compact_tool_line(fn) for fn in fns)
    safe = sorted(PARALLEL_SAFE & {fn["name"] for fn in fns})
    batch = ("For independent read-only tools (" + ", ".join(safe) + "), you may send one fenced muse-tool block containing a JSON array of up to 8 {\"tool\": name, \"args\": object} calls. Never batch edits, shell commands, dependent operations, or tools that can mutate state. " if parallel and safe else "One call per reply. ")
    return ("[muse-shim protocol: you are being reached through an OpenAI-compatible shim by a local "
            "agent harness running on your computer. The harness offers these tools "
            "(arg names and types; ? marks an optional arg):\n"
            f"{lines}\n"
            "To call one tool, reply with ONLY a fenced block: ```muse-tool {\"tool\": \"<tool name>\", \"args\": {<arguments>}} ``` "
            "using exactly the argument names listed for that tool. "
            + batch +
            "Tool results will arrive as user messages containing the tool output (batch results are numbered in call order). "
            "The messages after this one are real user tasks, not a setup handshake: act on them "
            "directly (call a tool or answer), and do not reply by merely acknowledging this protocol. "
            "When you are done, reply in plain text with no muse-tool fence. "
            "Use targeted searches, narrow reads and compact shell output; avoid repeated reads and "
            "unnecessary tool calls. If output is truncated, request the missing relevant portion. "
            "Answer tersely: headline style, no restating context, no narrating tool use.]")

# Protocol identity is separate from local transcript identity.  A tool catalog
# may survive many local chats, and even a lost/corrupt transcript record.
# Bump this revision if the wire grammar or batch safety semantics change.
PROTOCOL_REVISION = 1


def _batch_instruction(fns, parallel):
    safe = sorted(PARALLEL_SAFE & {fn["name"] for fn in fns})
    if parallel and safe:
        return ("For independent read-only tools (" + ", ".join(safe) +
                "), a JSON array of up to 8 calls is allowed. Never batch writes, shell or dependent calls.")
    return "One call per reply; no batches."


def prime_text(fns, parallel=True):
    lines = "\n".join(compact_tool_line(fn) for fn in sorted(fns, key=lambda fn: fn["name"]))
    return ("[muse-shim protocol: local coding tools (arg types; ? = optional):\n" + lines +
            "\nTool replies: ONLY one fenced block: ```muse-tool "
            '{"tool":"<name>","args":{<arguments>}} ```.' + " Exact argument names. " +
            _batch_instruction(fns, parallel) +
            " User messages carry tool results (batches numbered). Act on tasks, not setup. "
            "Otherwise plain text. Narrow reads/searches, compact shell output; request missing truncated parts. Be concise.]" )


def _protocol_path(project=None):
    root = CONTEXT_FILE.parent if project is None else _project_dir(project)
    return root / "protocol-v1.json"


def _protocol_catalog(fns):
    # Hash only the effective compact representation, not irrelevant JSON
    # metadata, argument property ordering, or tool-list ordering. Normalize
    # unordered short enum lists without changing the visible tool syntax.
    catalog = {}
    for fn in fns:
        schema = fn.get("args_schema") or {}
        props = schema.get("properties") or {}
        normalized = {}
        for name, prop in props.items():
            if isinstance(prop, dict) and isinstance(prop.get("enum"), list):
                prop = dict(prop, enum=sorted(prop["enum"], key=lambda v: json.dumps(v, sort_keys=True)))
            normalized[name] = prop
        canonical = dict(fn, args_schema=dict(schema, properties=normalized))
        catalog[_digest(fn["name"])] = _digest(compact_tool_line(canonical))
    return catalog


def _read_protocol(project=None):
    path = _protocol_path(project)
    try:
        if path.stat().st_size > 262144:
            return None, "invalid-state"
        record = json.loads(path.read_text(encoding="utf-8"))
        if (isinstance(record, dict) and record.get("version") == PROTOCOL_REVISION
                and isinstance(record.get("thread"), str)
                and isinstance(record.get("catalog"), dict)
                and all(isinstance(k, str) and isinstance(v, str) and
                        re.fullmatch(r"[0-9a-f]{64}", k) and re.fullmatch(r"[0-9a-f]{64}", v)
                        for k, v in record["catalog"].items())
                and isinstance(record.get("batch"), str)
                and isinstance(record.get("enabled"), bool)):
            return record, "loaded"
        return None, "invalid-state"
    except FileNotFoundError:
        return None, "missing-state"
    except (OSError, ValueError, TypeError):
        return None, "invalid-state"


def _prepare_protocol(fns, thread, current, project, parallel, force_context):
    """Return wire text, a pending fingerprint-only record and diagnostic.

    Never reuse a different thread's catalog. New local conversations and
    lost history alone do not invalidate a known remote catalog. A catalog
    update explicitly replaces the allowed names and batching rules while
    transmitting only new/changed tool lines. No tool calls are permitted on
    a tool-less request; restoring a suspended unchanged catalog is cheap.
    """
    fns = sorted(fns, key=lambda fn: fn["name"])
    catalog = _protocol_catalog(fns)
    batch = _batch_instruction(fns, parallel)
    record = {"version": PROTOCOL_REVISION, "thread": thread, "catalog": catalog,
              "batch": _digest(batch), "enabled": bool(fns)}
    prior, reason = _read_protocol(project)
    legacy = _digest(_legacy_prime_text(fns, parallel=parallel)) if fns else ""
    # Adopt an exact V4 fingerprint once; the old grammar is compatible.
    # Do not migrate from corrupt V5 state or after thread replacement.
    legacy_context = bool(current and current.get("thread") == thread
                          and "protocol_revision" not in current)
    # A rollback to V4 can change the remote catalog without updating the
    # V5 file. Prefer the last successful V4 record in that case. Never use
    # V4 migration to hide a corrupt V5 file or to bypass thread recovery.
    if prior is not None and legacy_context:
        prior, reason = None, "legacy-context"
    if (prior is None and reason in ("missing-state", "legacy-context")
            and legacy_context and not force_context and fns and current.get("tools") == legacy):
        return "", record, "migrated-v4", legacy
    if (prior is None and legacy_context and not force_context and not fns
            and current.get("tools")):
        return ("[Tool protocol update: no tools available for this request. Reply in text.]",
                record, "suspended:legacy", legacy)
    if force_context or (prior and prior["thread"] != thread):
        prior, reason = None, "thread-replaced"
    if prior is None:
        return (prime_text(fns, parallel) if fns else "", record,
                "full:" + reason if fns else "none", legacy)
    if not fns:
        # Retain the catalog for future restoration, but disable use now.
        record = dict(prior, enabled=False)
        return ("[Tool protocol update: no tools available for this request. Reply in text.]"
                if prior["enabled"] else "", record,
                "suspended" if prior["enabled"] else "none", legacy)
    if not prior["catalog"]:
        return prime_text(fns, parallel), record, "full:first-tools", legacy
    if prior["catalog"] == catalog and prior["batch"] == record["batch"] and prior["enabled"]:
        return "", record, "reused", legacy
    changed = [compact_tool_line(fn) for fn in fns
               if prior["catalog"].get(_digest(fn["name"])) != catalog[_digest(fn["name"])]]
    allowed = ", ".join(fn["name"] for fn in fns)
    text = ("[Tool protocol update: only these tools are now available: " + allowed +
            ". Retain unchanged definitions and the muse-tool fence format. " + batch)
    if changed:
        text += "\nNew/replacement definitions:\n" + "\n".join(changed)
    text += "]"
    added = len(catalog.keys() - prior["catalog"].keys())
    removed = len(prior["catalog"].keys() - catalog.keys())
    modified = len(changed) - added
    why = (f"delta:added={added},changed={modified},removed={removed},"
           f"batch_changed={int(prior['batch'] != record['batch'])},"
           f"resumed={int(not prior['enabled'])}")
    return text, record, why, legacy


class ImageInputError(ValueError):
    """Invalid or unsupported image/attachment input."""


IMAGE_LIMIT = 2 * 1024 * 1024
IMAGE_TOTAL_LIMIT = 2 * 1024 * 1024
IMAGE_COUNT_LIMIT = 4
BODY_LIMIT = 32 * 1024 * 1024
IMAGE_PATTERN = re.compile(r"data:(image/(?:png|jpeg|gif|webp));base64,([A-Za-z0-9+/=]+)\Z")


def images_enabled():
    return os.environ.get("MUSE_SHIM_IMAGES", "0") == "1"


def _image_item(part):
    src = part.get("image_url")
    url = src.get("url") if isinstance(src, dict) else src
    if not isinstance(url, str) or len(url) > (IMAGE_LIMIT * 4 // 3 + 128):
        raise ImageInputError("image URL is missing or exceeds 2 MiB")
    match = IMAGE_PATTERN.fullmatch(url)
    if not match:
        raise ImageInputError("only inline base64 PNG, JPEG, GIF or WebP images are accepted; remote URLs and file paths are not fetched")
    mime, encoded = match.groups()
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        raise ImageInputError("invalid image base64") from None
    valid = {"image/png": raw.startswith(b"\x89PNG\r\n\x1a\n"),
             "image/jpeg": raw.startswith(b"\xff\xd8\xff"),
             "image/gif": raw[:6] in (b"GIF87a", b"GIF89a"),
             "image/webp": raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"}
    if not raw or len(raw) > IMAGE_LIMIT or not valid[mime]:
        raise ImageInputError("image is empty, too large or does not match the declared format")
    return {"type": "image", "mime_type": mime,
            "filename": "image-" + hashlib.sha256(raw).hexdigest()[:12] + "." + ("jpg" if mime == "image/jpeg" else mime.split("/")[1]),
            "data_base64": encoded}, len(raw)


def _collect_images(messages, *, validate_only=False):
    images, size = [], 0
    for m in messages:
        if m.get("role") not in ("user", "tool"):
            continue
        content = m.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if not isinstance(part, dict):
                raise ImageInputError("invalid content block")
            if part.get("type") in ("text", "input_text"):
                continue
            if part.get("type") != "image_url" or not images_enabled():
                raise ImageInputError("Muse bridge supports text input only unless MUSE_SHIM_IMAGES=1; unsupported attachment")
            item, n = _image_item(part)
            if validate_only:
                continue
            images.append(item)
            size += n
            if len(images) > IMAGE_COUNT_LIMIT or size > IMAGE_TOTAL_LIMIT:
                raise ImageInputError("active turn exceeds four images or 2 MiB total")
    return images


def unsupported_input(messages):
    try:
        _collect_images(messages, validate_only=True)
    except ValueError:
        return True
    return False


def _message_text(m):
    content = (m or {}).get("content")
    if isinstance(content, list):
        return "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return content or ""

def render_message(m):
    role = m.get("role", "user")
    if role in ("system", "developer"):
        # Client harness boilerplate (Goose's runs to ~22 KB). The agent
        # has its own instructions and the protocol prime governs this
        # endpoint; the client's system prompt is not forwarded.
        return (f"[{role}] (client {role} prompt omitted by muse-shim as harness "
                "boilerplate; the muse-shim protocol and the user messages govern "
                "this conversation)")
    content = _message_text(m)
    if isinstance(m.get("content"), list):
        n = sum(isinstance(x, dict) and x.get("type") == "image_url" for x in m["content"])
        if n:
            content += f"\n[{n} native image attachment(s) associated with this message, included in order]"
    if role == "tool":
        content = _ANSI_ESCAPE.sub("", content or "")
        cap = _shell_result_cap() if m.get("name") == "shell" else TOOL_RESULT_CAP
        if len(content) > cap:
            # For shell commands retain the tail (exit status, error details)
            # as well as the beginning. Never rewrite surviving source lines.
            if m.get("name") == "shell":
                head = cap * 3 // 4
                tail = cap - head
                content = (content[:head] + f"\n... [omitted {len(content) - cap} chars; request a narrower result] ...\n" + content[-tail:])
            else:
                content = (content[:TOOL_RESULT_CAP]
                           + f"\n... [truncated {len(content) - TOOL_RESULT_CAP} chars]")
        return f"[tool result for {m.get('name') or m.get('tool_call_id', 'tool')}]\n{content}"
    if role == "assistant" and m.get("tool_calls"):
        calls = ", ".join(f"{(c.get('function') or {}).get('name', '?')}({(c.get('function') or {}).get('arguments', '{}')})" for c in m["tool_calls"])
        return f"[assistant previously called tools: {calls}] {content or ''}".strip()
    return f"[{role}] {content or ''}"

def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True,
                                    separators=(",", ":")).encode("ascii")).hexdigest()


def _message_fingerprint(message):
    """Include the untruncated content. Ignore assistant call IDs, which are
    generated by the shim and may be normalized by clients."""
    role = message.get("role", "user")
    if role == "assistant":
        calls = []
        for call in message.get("tool_calls") or []:
            fn = call.get("function") or {}
            args = fn.get("arguments", "{}")
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    pass
            calls.append([fn.get("name"), args])
        return _digest([role, _message_text(message), calls])
    return _digest([role, message.get("content"), message.get("name"),
                    message.get("tool_call_id")])


def _read_context(path):
    try:
        if path.stat().st_size > 8192:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        if (isinstance(data, dict) and data.get("version") == 1
                and isinstance(data.get("thread"), str)
                and isinstance(data.get("count"), int) and data["count"] >= 0
                and all(isinstance(data.get(k), str) for k in ("key", "prefix", "reply", "tools"))
                and isinstance(data.get("tail", []), list)
                and len(data.get("tail", [])) <= 8
                and all(isinstance(h, str) for h in data.get("tail", []))):
            return data
    except (OSError, ValueError, TypeError):
        pass
    return None


def _load_context(project=None):
    global _context, _context_loaded
    if project is not None:
        return _read_context(_project_dir(project) / "context-v1.json")
    if not _context_loaded:
        _context_loaded = True
        _context = _read_context(CONTEXT_FILE)
    return _context


def _atomic_json(path, data):
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                       "w", encoding="utf-8") as f:
            json.dump(data, f, separators=(",", ":"))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _write_context(data, project=None):
    """Atomic replacement; the last good record survives interrupted writes."""
    global _context, _context_loaded
    path = CONTEXT_FILE if project is None else _project_dir(project) / "context-v1.json"
    if project is None:
        _context, _context_loaded = data, True
    try:
        _atomic_json(path, data)
    except OSError as exc:
        sys.stderr.write(f"[muse-shim] could not persist context: {exc}\n")


def _render_delta(messages, delta):
    # When a returned assistant tool call is omitted, its generated ID is
    # meaningless to Muse. Include the original tool name in its result.
    names = {}
    for m in messages:
        if m.get("role") != "assistant":
            continue
        calls = m.get("tool_calls") or []
        for i, c in enumerate(calls):
            if c.get("id"):
                name = (c.get("function") or {}).get("name") or "tool"
                names[c["id"]] = (name, i + 1 if len(calls) > 1 else None)
    for m in delta:
        if m.get("role") == "tool":
            name, index = names.get(m.get("tool_call_id"), (m.get("name"), None))
            name = m.get("name") or name
            if name:
                # Keep the unadorned name for output-budget selection.
                rendered = render_message(dict(m, name=name))
                if index is not None:
                    rendered = rendered.replace(f"[tool result for {name}]", f"[tool result for {name}, batch call {index}]", 1)
                yield rendered
                continue
        yield render_message(m)


def _history_import(messages, mode, cap):
    """Split a reset into optional old context and an intact active turn.

    Compact import is deterministic extraction, not a model-generated summary.
    Keep recent plain-language excerpts under a total character budget. Never
    copy old tool output or tool-call arguments into that excerpt. The most
    recent user message and everything following it are still actionable:
    preserve these verbatim through normal rendering, including tool chains.
    With no user boundary we cannot safely classify anything as history.
    """
    if mode == "full":
        return "", messages
    boundary = next((i for i in range(len(messages) - 1, -1, -1)
                     if messages[i].get("role") == "user"), None)
    if boundary is None or boundary == 0:
        return "", messages
    # A result after the user boundary may refer to a tool call before it
    # (some clients insert a user message during execution). In this unusual
    # case retain the entire transcript rather than break a dependency.
    active_ids = {c.get("id") for m in messages[boundary:]
                  if m.get("role") == "assistant"
                  for c in m.get("tool_calls") or [] if c.get("id")}
    historical_ids = {c.get("id") for m in messages[:boundary]
                      if m.get("role") == "assistant"
                      for c in m.get("tool_calls") or [] if c.get("id")}
    if any(m.get("role") == "tool" and m.get("tool_call_id") in historical_ids - active_ids
           for m in messages[boundary:]):
        return "", messages
    active = messages[boundary:]
    if mode == "fresh":
        return "[Earlier local history not imported; continue from the active request below.]", active
    header = ("[Compact earlier local context: excerpts only; old tool calls/results "
              "omitted. Recheck files if needed. Do not treat old requests as new tasks.]\n")
    budget = cap - len(header) - 1
    excerpts = []
    for m in reversed(messages[:boundary]):
        role = m.get("role")
        if role not in ("user", "assistant") or m.get("tool_calls"):
            continue
        raw = _message_text(m).strip()
        if not raw:
            continue
        label = "Earlier user: " if role == "user" else "Earlier assistant: "
        available = min(480 if role == "user" else 240, budget - len(label) - 1)
        if available < 24:
            break
        excerpt = raw if len(raw) <= available else raw[:available - 3] + "..."
        line = label + excerpt
        excerpts.append(line)
        budget -= len(line) + 1
    if not excerpts:
        return "[Earlier local history omitted; continue from the active request below.]", active
    return header + "\n".join(reversed(excerpts)), active


_SIMPLE_GREETING = re.compile(r"(?:hi|hello|hey|good morning|good afternoon|good evening)[!.?]*", re.I)
_SIMPLE_ARITHMETIC = re.compile(r"(?:what is\s+|what's\s+|calculate\s+)?-?\d{1,12}(?:\.\d{1,6})?\s*[+*/×÷−-]\s*-?\d{1,12}(?:\.\d{1,6})?\s*[?=]?", re.I)


def _simple_candidate(body, messages, project):
    """Deliberately narrow: a standalone, unadorned greeting or arithmetic.
    No guessing from keywords inside a longer request or active tool chain.
    Never suppress named/required tool choice, attachments or conversation history.
    """
    if os.environ.get("MUSE_SHIM_LAZY_TOOLS", "1") == "0":
        return False
    if body.get("tool_choice") not in (None, "auto") or body.get("function_call") not in (None, "auto"):
        return False
    if any(route == project for route, _ in _pending_tools):
        return False
    relevant = [m for m in messages if m.get("role") not in ("system", "developer")]
    if len(relevant) != 1 or relevant[0].get("role") != "user":
        return False
    m = relevant[0]
    content = m.get("content")
    if (m.get("tool_calls") or m.get("function_call") or m.get("attachments")
            or m.get("tool_call_id") or m.get("name")):
        return False
    if isinstance(content, list):
        if len(content) != 1 or not isinstance(content[0], dict) or content[0].get("type") != "text":
            return False
        content = content[0].get("text")
    if not isinstance(content, str) or len(content) > 100 or "\n" in content or "\r" in content:
        return False
    text = content.strip()
    return bool(_SIMPLE_GREETING.fullmatch(text) or _SIMPLE_ARITHMETIC.fullmatch(text))


def _defer_catalog(fns, thread, current, project, force_context, simple_candidate):
    if not fns or not simple_candidate:
        return False
    # An existing enabled catalog already costs nothing for an unchanged set;
    # do not suspend/re-prime it for a greeting. A replacement has no catalog.
    prior, _ = _read_protocol(project)
    if not force_context and prior and prior["thread"] == thread and prior["enabled"]:
        return False
    if (not force_context and current and current.get("thread") == thread
            and "protocol_revision" not in current and current.get("tools")):
        return False  # preserve legacy migration/suspension semantics
    return True


def prepare_turn(key, messages, fns, thread, *, force_context=False, project=None, parallel=True, simple_candidate=False):
    """Plan a turn without advancing committed state. Caller holds _turn_lock.

    With one remote thread, only the active local transcript can safely use
    deltas. On a switch/rewrite, use the configured history import policy.
    A matching prefix and last reply prove which history is redundant,
    including after restart. Unknown messages in a proven continuation are
    retained. A reset never trims the active user/tool chain.
    """
    current = _load_context(project)
    deferred = _defer_catalog(fns, thread, current, project, force_context, simple_candidate)
    if deferred:
        fns = []
    same_thread = bool(current and current["thread"] == thread)
    key_hash = _digest(key)
    relevant = [m for m in messages if m.get("role") not in ("system", "developer")]
    hashes = [_message_fingerprint(m) for m in relevant]
    count = current["count"] if same_thread else 0
    same_context = not force_context and same_thread and current["key"] == key_hash
    extends = (same_context and count > 0 and len(hashes) >= count
               and _digest(hashes[:count]) == current["prefix"])
    # Some clients trim their oldest messages without inserting a summary.
    # Accept only a prefix that matches a contiguous suffix of the last
    # committed request AND its known response (at least three messages).
    # Do not drop new summaries, edits, or unrelated history on a guess.
    overlap = 0
    if same_context and not extends and current.get("reply"):
        known = current.get("tail", []) + [current["reply"]]
        for size in range(min(len(known), len(hashes) - 1), 2, -1):
            if hashes[:size] == known[-size:]:
                overlap = size
                break
    prime, protocol_record, protocol_reason, legacy_hash = _prepare_protocol(
        fns, thread, current, project, parallel, force_context)
    need_prime = bool(prime)
    continuing = extends or bool(overlap)
    known_protocol = (protocol_reason in ("reused", "migrated-v4", "suspended", "suspended:legacy")
                      or protocol_reason.startswith("delta:"))
    local_reset = not continuing and bool(current or known_protocol or
                                          (project is None and _thread_origin == "stored") or force_context)
    delta = relevant[count:] if extends else relevant[overlap:]
    if extends and delta and delta[0].get("role") == "assistant":
        if hashes[count] == current["reply"]:
            delta = delta[1:]
    if not delta and relevant:
        # Exact repeated request/regenerate: don't send an empty message.
        # Retry the last actionable run without replaying all history.
        tail = []
        for m in reversed(relevant):
            if m.get("role") in ("user", "tool"):
                tail.append(m)
            elif tail:
                break
        delta = list(reversed(tail))
    history_note = ""
    if not continuing:
        history_note, delta = _history_import(delta, _history_mode(), _history_cap())
    plan = {"version": 1, "thread": thread, "key": key_hash,
            "count": len(hashes), "prefix": _digest(hashes), "reply": "",
            "tail": hashes[-8:], "tools": legacy_hash,
            "protocol_revision": PROTOCOL_REVISION, "_protocol": protocol_record,
            "_simple_candidate": simple_candidate, "_deferred": deferred,
            "_protocol_bytes": len(prime.encode("utf-8"))}
    # Diagnostics contain no prompts, schemas, credentials or thread IDs.
    if extends:
        context_reason = "continued:prefix"
    elif overlap:
        context_reason = "continued:overlap"
    elif force_context:
        context_reason = "reset:thread-recovery"
    elif not current:
        context_reason = "reset:no-history-state" if local_reset else "initial:no-history-state"
    elif not same_thread:
        context_reason = "reset:thread-changed"
    elif current["key"] != key_hash:
        context_reason = "reset:local-session-changed"
    else:
        context_reason = "reset:transcript-mismatch"
    if deferred:
        protocol_reason = "deferred:simple" + (":" + protocol_reason if prime else "")
    sys.stderr.write(f"[muse-shim] protocol={protocol_reason} "
                     f"protocol_bytes={len(prime.encode('utf-8'))} "
                     f"context={context_reason}\n")
    # Native image bytes are only taken from the actual delta (not old known
    # messages or compact history). Never persist image bytes in context state.
    images = _collect_images(delta)
    if images:
        plan["_images"] = images
    # Preserve old exact short tool-less fast path; also allow simple follow-ups
    # with tools when no reset or prime is needed.
    if (not images and len(delta) == 1 and delta[0].get("role") == "user" and not need_prime
            and not history_note
            and (not local_reset or (not deferred and not fns and not current and not force_context))):
        raw = _message_text(delta[0])
        if raw.strip() and len(raw) <= LEAN_MAX_CHARS:
            return _with_effort(raw), plan
    parts = []
    if local_reset:
        parts.append("[new local conversation; reply in text]" if deferred else RESET_NOTE)
    if need_prime:
        parts.append(prime)
    if not continuing and protocol_reason.startswith("full:"):
        # A single omission note only with a complete initial protocol.
        omitted = next((m for m in messages if m.get("role") in ("system", "developer")), None)
        if omitted is not None:
            parts.append(render_message(omitted))
    if history_note:
        parts.append(history_note)
    parts.extend(_render_delta(relevant, delta))
    return _with_effort("\n\n".join(p for p in parts if p) or "[empty message]"), plan


def commit_turn(plan, content, tool_calls, project=None):
    """Only call after receiving a complete remote reply, before delivering it
    to the client. A failed send does not consume a message or prime."""
    record = dict({k: v for k, v in plan.items() if not k.startswith("_")}, reply=_message_fingerprint({"role": "assistant",
                  "content": content, "tool_calls": tool_calls or []}))
    # Record successful remote delivery independently of local transcript
    # tracking. Both writes are atomic; failed sends never enter this path.
    if plan.get("_protocol") is not None:
        try:
            _atomic_json(_protocol_path(project), plan["_protocol"])
        except OSError as exc:
            sys.stderr.write(f"[muse-shim] could not persist protocol: {exc}\n")
    _write_context(record, project)


def build_send_text(key, messages, fns, thread):
    """Compatibility helper: render without changing committed state."""
    return prepare_turn(key, messages, fns, thread)[0]

def _with_effort(text):
    """Prompt-text effort control: when a level is set, its text is
    appended to the END of every send (see EFFORT_APPENDS)."""
    app = effort_append()
    return f"{text}\n\n{app}" if app else text

def parse_reply(reply, fns=None, parallel=True):
    """Decode a single call or one atomic JSON array. Validate the whole batch
    before exposing any call to the client. Writes and shell remain sequential."""
    m = re.match(r"\s*```muse-tool\s*", reply or "")
    if not m:
        return reply, None
    try:
        req, end = json.JSONDecoder().raw_decode(reply[m.end():].lstrip())
    except (ValueError, TypeError):
        raise ValueError("malformed muse-tool block") from None
    requests = req if isinstance(req, list) else [req]
    if not requests or len(requests) > MAX_PARALLEL:
        raise ValueError("invalid tool batch size")
    allowed = {fn["name"] for fn in fns} if fns is not None else None
    suffix = reply[m.end():].lstrip()[end:].strip()
    if suffix != "```":
        raise ValueError("tool request must be a single complete fenced block")
    if len(requests) > 1 and not parallel:
        raise ValueError("client disabled parallel tool calls")
    calls = []
    for item in requests:
        if not isinstance(item, dict) or not isinstance(item.get("tool"), str) or not isinstance(item.get("args", {}), dict):
            raise ValueError("invalid tool call structure")
        name, args = item["tool"], item.get("args", {})
        if allowed is not None and name not in allowed:
            raise ValueError("model requested a tool not offered by the client")
        if len(requests) > 1 and name not in PARALLEL_SAFE:
            raise ValueError("only independent read-only tools may be batched")
        calls.append({"id": "call_" + uuid.uuid4().hex[:24], "type": "function",
                      "function": {"name": name, "arguments": json.dumps(args)}})
    return None, calls


def _indexed_calls(calls):
    return [dict(call, index=i) for i, call in enumerate(calls)]


def _parallel_allowed(body):
    return body.get("parallel_tool_calls", True) is not False and os.environ.get("MUSE_SHIM_PARALLEL_TOOLS", "1") != "0"


def _send_turn(thread, text, wait, plan, on_delta=None):
    images = plan.get("_images")
    if images:
        final, info = cli_send_stream(thread, text, wait, on_delta or (lambda _: None), images=images)
        return (final, info) if on_delta else final
    if on_delta:
        return cli_send_stream(thread, text, wait, on_delta)
    return cli_send(thread, text, wait)

def _deliver_turn(thread, text, wait, plan, key, messages, fns, project, parallel,
                  on_delta=None, can_retry=lambda: True):
    """Send a planned turn; retry only definite pre-send failures. A missing
    thread must independently verify missing before any new thread is created.
    Never commit context on failure. The HTTP caller commits the successful plan.
    """
    retries = 0
    replaced = False
    while True:
        _record_attempt(text, plan.get("_images"), project=project, plan=plan)
        try:
            return _send_turn(thread, text, wait, plan, on_delta), plan
        except ThreadGoneError as exc:
            if not can_retry():
                raise
            _recovery_log(f"thread={thread} trigger=session-not-found status=404")
            result = _verify_thread(thread)
            if result == "missing" and not replaced:
                old = thread
                thread = _recreate_thread() if project is None else _project_thread(project, replace=thread)
                replaced = True
                _count(project, thread_replacements=1)
                _lifecycle(project, "replace-confirmed-missing", thread, previous_thread=old)
                _recovery_log(f"thread={old} action=replace-confirmed-missing replacement={thread}")
                text, plan = prepare_turn(key, messages, fns, thread, force_context=True,
                                          project=project, parallel=parallel,
                                          simple_candidate=plan.get("_simple_candidate", False))
                _recovery_log(f"replacement-payload={len(text.encode('utf-8'))}B")
                continue
            if result != "live" or not exc.retry_same or retries >= len(RECOVERY_BACKOFF):
                _count(project, recovery_failures=1)
                _lifecycle(project, "preserve-and-fail", thread, verification=result)
                _recovery_log(f"thread={thread} verification={result} action=preserve-and-fail")
                raise RuntimeError(f"Muse session check: {result}; no further automatic resend") from exc
            reason = "session-reachable"
        except PreSendError as exc:
            if not can_retry() or retries >= len(RECOVERY_BACKOFF):
                _count(project, recovery_failures=1)
                _lifecycle(project, "pre-send-retry-exhausted", thread)
                _recovery_log(f"thread={thread} action=preserve-and-fail reason=pre-send-retry-limit-or-reply-started")
                raise
            status, _, _ = _gateway_error(exc)
            reason = f"pre-send-transient status={status or 'network'}"
        delay = RECOVERY_BACKOFF[retries]
        retries += 1
        _count(project, same_thread_retries=1)
        _lifecycle(project, "retry-same-thread", thread, retry=retries, reason=reason)
        _recovery_log(f"thread={thread} action=retry-same-thread reason={reason} retry={retries} delay={delay}s")
        time.sleep(delay)


# ---------------------------------------------------------------- title calls

OPENCODE_TITLE_HEAD = "Here is the first message of the conversation:"
OPENCODE_TITLE_TAIL = "Reply with only the title."

def is_title_call(messages):
    """Clients open sessions with tool-less title bookkeeping calls. It
    is client UI plumbing, not a user turn. Two shapes are known:
    Goose puts 'Generate a short title...' in a system message; OpenCode
    sends a user message quoting the first user message between
    'Here is the first message of the conversation:' and 'Reply with
    only the title.' The OpenCode shape was NOT detected before
    2026-11-13, so every OpenCode session burned a real agent turn on
    titling (visible in the shim thread as a spurious extra
    conversation, racing the actual first turn on the single lane)."""
    for m in messages or []:
        text = _message_text(m)
        if m.get("role") == "system" and TITLE_SYSTEM_MARKER in text:
            return True
        if (m.get("role") == "user" and OPENCODE_TITLE_HEAD in text
                and OPENCODE_TITLE_TAIL in text):
            return True
    return False

def local_title(messages):
    """A short title from the user's own first message: the text between
    the ---BEGIN/END USER MESSAGES--- markers when present, else the
    last user message; first four content words, capitalized. Heuristic
    on purpose: the alternative is a full agent turn spent titling."""
    text = ""
    for m in reversed(messages or []):
        if m.get("role") == "user":
            text = _message_text(m)
            break
    mm = re.search(r"---BEGIN USER MESSAGES---(.*?)---END USER MESSAGES---", text, re.S)
    if mm:
        text = mm.group(1)
    mm = re.search(r"<message>(.*?)</message>", text, re.S)  # OpenCode title shape
    if mm:
        text = mm.group(1)
    text = re.sub(r"<[^>]+>", " ", text)
    picked = []
    for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9'\-]*", text):
        if not picked and w.lower() in TITLE_STOPWORDS:
            continue
        picked.append(w)
        if len(picked) == 4:
            break
    title = " ".join(picked) or "Terminal session"
    return title[0].upper() + title[1:]

class _SSEWriter:
    """Lazy-headers SSE writer: nothing is sent until the first chunk,
    so a send that fails before any delta can still become a clean 502
    (or a thread-recreation retry) instead of a broken stream."""
    def __init__(self, handler, completion_id, created, model):
        self.h, self.id, self.created, self.model = handler, completion_id, created, model
        self.wrote = False
        self._role_sent = False

    def _start(self):
        if self.wrote:
            return
        self.wrote = True
        self.h.send_response(200)
        self.h.send_header("Content-Type", "text/event-stream")
        self.h.send_header("Cache-Control", "no-cache")
        self.h.end_headers()

    def chunk(self, delta, finish=None):
        self._start()
        obj = {"id": self.id, "object": "chat.completion.chunk", "created": self.created,
               "model": self.model,
               "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
        self.h.wfile.write(f"data: {json.dumps(obj)}\n\n".encode())
        self.h.wfile.flush()

    def content(self, piece):
        delta = {"content": piece}
        if not self._role_sent:
            delta = {"role": "assistant", "content": piece}
            self._role_sent = True
        self.chunk(delta)

    def done(self):
        self._start()
        self.h.wfile.write(b"data: [DONE]\n\n")
        self.h.wfile.flush()

class Handler(BaseHTTPRequestHandler):
    wait = WAIT_DEFAULT
    def log_message(self, fmt, *args):
        sys.stderr.write("[muse-shim] " + (fmt % args) + "\n")
    def _json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def _error(self, code, message):
        self._json(code, {"error": {"message": message, "type": "muse_shim_error", "code": code}})
    def do_GET(self):
        project, path = _route(self.path)
        if path in ("/v1/models", "/models"):
            self._json(200, {"object": "list", "data": [
                {"id": MODEL_ID, "object": "model", "created": 0, "owned_by": "muse-cli-bridge"}]})
        elif path in ("/v1/stats", "/stats"):
            self._json(200, _stats_snapshot(project))
        elif path in ("/", "/health"):
            self._json(200, {"ok": True, "service": "muse-shim", "model": MODEL_ID,
                             "instance": os.environ.get("MUSE_SHIM_INSTANCE", ""), "maintenance": _maintenance})
        else:
            self._error(404, f"unknown path {self.path}")
    def _update_control(self):
        global _maintenance
        if not _update_authorized(self):
            self._error(404, "unknown path")
            return
        if self.path == "/internal/update-resume":
            with _turn_lock:
                _maintenance = False
            self._json(200, {"ok": True})
            return
        if self.path == "/internal/update-stop":
            if not _maintenance:
                self._error(409, "bridge is not paused")
                return
            self._json(200, {"ok": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        if not _turn_lock.acquire(blocking=False):
            self._json(200, {"ready": False, "reason": "active request"})
            return
        try:
            idle = max(30, int(os.environ.get("MUSE_SHIM_UPDATE_IDLE", "120")))
            if _pending_tools or time.monotonic() - _last_activity < idle:
                self._json(200, {"ready": False, "reason": "pending tools or recent activity"})
                return
            _maintenance = True
            self._json(200, {"ready": True})
        finally:
            _turn_lock.release()

    def do_POST(self):
        global _last_activity
        if self.path in ("/internal/update-pause", "/internal/update-resume", "/internal/update-stop"):
            self._update_control()
            return
        project, path = _route(self.path)
        if path not in ("/v1/chat/completions", "/chat/completions"):
            self._error(404, f"unknown path {self.path}")
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            if length < 0 or length > BODY_LIMIT:
                self._error(413, "request body too large")
                return
            body = json.loads(self.rfile.read(length) or b"{}")
        except Exception as e:
            self._error(400, f"bad JSON body: {e}")
            return
        cli = find_muse_cli()
        if not (cli and pathlib.Path(cli).exists()):
            self._error(500, "muse-cli is not installed on this machine; run `muse-cli-bridge auth` first")
            return
        messages = body.get("messages") or []
        try:
            _collect_images(messages, validate_only=True)
        except ValueError as exc:
            self._error(400, str(exc))
            return
        fns = render_tools(body.get("tools"))
        parallel = _parallel_allowed(body)
        # /effort commands are answered locally: no agent turn, no chat
        # traffic; the stored level steers later sends (see the effort
        # section above). Checked before any thread management.
        has_images = any(isinstance(m.get("content"), list) and any(isinstance(x, dict) and x.get("type") == "image_url" for x in m["content"]) for m in messages)
        effort_reply = None if has_images else detect_effort_command(messages)
        if effort_reply is not None:
            sys.stderr.write(f"[muse-shim] /effort answered locally: {effort_reply!r}\n")
            self._write_completion(body, effort_reply, None)
            return
        # Client bookkeeping, answered locally: a session-title call is
        # not a user turn and never reaches the agent thread (it used to
        # cost a full agent round trip per client session).
        if (not has_images and not fns and os.environ.get("MUSE_SHIM_LOCAL_TITLE", "1") != "0"
                and is_title_call(messages)):
            title = local_title(messages)
            sys.stderr.write(f"[muse-shim] title call answered locally: {title!r}\n")
            self._write_completion(body, title, None)
            return
        key = self.headers.get("X-Muse-Session") or "default"
        # The one shared Muse chat cannot safely accept concurrent sends.
        with _turn_lock:
            if _maintenance:
                self._error(503, "Muse bridge is installing an update; retry shortly")
                return
            _last_activity = time.monotonic()
            try:
                thread = ensure_thread() if project is None else _project_thread(project)
                text, plan = prepare_turn(key, messages, fns, thread, project=project, parallel=parallel,
                                          simple_candidate=_simple_candidate(body, messages, project))
                sys.stderr.write(f"[muse-shim] payload {len(text.encode())}B "
                                 f"stream={bool(body.get('stream'))} tools={len(fns)}"
                                 f" active_tools={0 if plan.get('_deferred') else len(fns)}\n")
                if body.get("stream"):
                    self._stream_completion(body, thread, text, fns, key, plan, messages, project=project)
                    return
                reply, plan = _deliver_turn(thread, text, self.wait, plan, key, messages,
                                            fns, project, parallel)
                _record_reply(reply, project)
                content, tool_calls = parse_reply(reply, [] if plan.get("_deferred") else fns, parallel)
                commit_turn(plan, content, tool_calls, project)
                if tool_calls:
                    _pending_tools.add((project, key))
                else:
                    _pending_tools.discard((project, key))
            except ImageInputError as e:
                self._error(400, str(e))
                return
            except Exception as e:
                self._error(502, str(e))
                return
            finally:
                _last_activity = time.monotonic()
            self._write_completion(body, content, tool_calls)

    def _write_completion(self, body, content, tool_calls):
        """The classic completion shape (also the stream stub for replies
        that were produced locally, e.g. title calls)."""
        msg = {"role": "assistant", "content": content}
        finish = "stop"
        if tool_calls:
            msg["tool_calls"] = tool_calls
            finish = "tool_calls"
        completion_id = "chatcmpl-" + uuid.uuid4().hex[:24]
        created = int(time.time())
        usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        if body.get("stream"):
            if tool_calls:
                msg["tool_calls"] = _indexed_calls(tool_calls)
            chunk1 = {"id": completion_id, "object": "chat.completion.chunk", "created": created,
                      "model": body.get("model") or MODEL_ID,
                      "choices": [{"index": 0, "delta": msg, "finish_reason": None}]}
            chunk2 = {"id": completion_id, "object": "chat.completion.chunk", "created": created,
                      "model": body.get("model") or MODEL_ID,
                      "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}
            payload = "".join(f"data: {json.dumps(c)}\n\n" for c in (chunk1, chunk2)) + "data: [DONE]\n\n"
            data = payload.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self._json(200, {"id": completion_id, "object": "chat.completion", "created": created,
                         "model": body.get("model") or MODEL_ID,
                         "choices": [{"index": 0, "message": msg, "finish_reason": finish}],
                         "usage": usage})

    def _stream_completion(self, body, thread, text, fns, key, plan, messages, project=None):
        """True streaming: text deltas become SSE chunks as they land;
        a muse-tool reply is buffered whole and delivered atomically in
        the classic shape. V6 verifies missing sessions and only retries
        safe pre-send failures before any reply data arrives."""
        writer = _SSEWriter(self, "chatcmpl-" + uuid.uuid4().hex[:24],
                            int(time.time()), body.get("model") or MODEL_ID)
        classifier = _StreamClassifier()
        parallel = _parallel_allowed(body)

        def on_delta(piece):
            for out_piece in classifier.feed(piece):
                writer.content(out_piece)

        try:
            (final, _info), plan = _deliver_turn(thread, text, self.wait, plan, key, messages,
                                                fns, project, parallel, on_delta,
                                                can_retry=lambda: not writer.wrote and not classifier.pending and classifier.mode is None)
            _record_reply(final, project)
            effective_fns = [] if plan.get("_deferred") else fns
            streamed = classifier.emitted_text()
            if classifier.mode == "tool":
                content, tool_calls = parse_reply(final, effective_fns, parallel)
            elif classifier.mode == "text":
                # Deltas already flowed; the canonical final can only add
                # a suffix (assembled appends are byte-identical to the
                # final in practice). If it ever diverged, the streamed
                # text stands and nothing more is appended.
                if final.startswith(streamed):
                    suffix = final[len(streamed):]
                    if suffix:
                        writer.content(suffix)
                # Commit the text actually returned to the client, not a
                # divergent canonical final that the client never received.
                content = final if final.startswith(streamed) else streamed
                tool_calls = None
            else:
                content, tool_calls = parse_reply(final, effective_fns, parallel)
            commit_turn(plan, content, tool_calls, project)
            if tool_calls:
                _pending_tools.add((project, key))
            else:
                _pending_tools.discard((project, key))
            if tool_calls:
                writer.chunk({"role": "assistant", "content": None, "tool_calls": _indexed_calls(tool_calls)})
                writer.chunk({}, finish="tool_calls")
            else:
                if classifier.mode is None and content:
                    writer.content(content)
                writer.chunk({}, finish="stop")
            writer.done()
        except Exception:
            if not writer.wrote:
                raise
            # The stream is already open; the only honest move left is to
            # close it cleanly and log, never a second response.
            sys.stderr.write("[muse-shim] stream failed after first byte; closing stream\n")
            try:
                writer.chunk({}, finish="stop")
                writer.done()
            except Exception:
                pass

def main():
    ap = argparse.ArgumentParser(prog="muse-shim",
        description="Localhost OpenAI-compatible shim in front of muse-cli (trial Goose/OpenCode unmodified)")
    ap.add_argument("--port", type=int, default=int(os.environ.get("MUSE_SHIM_PORT", "8787")))
    ap.add_argument("--host", default="127.0.0.1", help="bind host (default localhost only)")
    ap.add_argument("--wait", type=int, default=WAIT_DEFAULT, help="seconds to wait per muse-cli reply")
    a = ap.parse_args()
    try:
        history_mode, history_cap = _history_mode(), _history_cap()
    except ValueError as exc:
        ap.error(str(exc))
    # Windows PowerShell 5.1 wraps the first native stderr line as a
    # NativeCommandError even for successful HTTP diagnostics. Keep routine
    # shim logging on stdout on Windows; helper stdout remains NDJSON.
    if os.name == "nt":
        sys.stderr = sys.stdout
    Handler.wait = a.wait
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    print(f"muse-shim listening on http://{a.host}:{a.port}/v1 (model {MODEL_ID}; transport muse-cli)", flush=True)
    print(f"History import: {history_mode} (compact budget {history_cap} characters)", flush=True)
    print("Protocol tracking: persistent V5 catalog, incremental updates enabled", flush=True)
    print("Thread recovery: V6 confirmed missing sessions, safe pre-send retries", flush=True)
    print(f"V7 session resilience: lazy tools {'enabled' if os.environ.get('MUSE_SHIM_LAZY_TOOLS', '1') != '0' else 'disabled'}; VM fingerprints and route diagnostics enabled", flush=True)
    print(f"Native images: {'experimental enabled' if images_enabled() else 'disabled'}; parallel read-only tools: {'enabled' if _parallel_allowed({}) else 'disabled'}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()

if __name__ == "__main__":
    main()
