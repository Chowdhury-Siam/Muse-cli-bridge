#!/usr/bin/env python3
"""muse-stream: one streaming turn against the muse.ai gateway, via the
muse-cli package used as a library (pinned muse-cli==0.3.14, unforked).

Why this exists: `muse-cli send --wait` deliberately polls chat.history
and returns only the completed reply, so muse-shim / muse-cli-bridge could only
answer in one lump after the full wait. The gateway itself streams: a
`chat.subscribe` subscription scoped to a side chat delivers
`delta.message_start` / `delta.text_append` / `delta.message_done`
events while the agent writes (verified live 2026-11-13 on both terminal
threads, assembled appends byte-identical to the history final; this
contradicts muse-cli 0.3.14's own PROTOCOL.md, which claims threaded
replies never arrive as live events — see docs/streaming.md).

Protocol: the message text comes in on stdin (or --text-file). NDJSON on
stdout, one object per line:
  {"type": "baseline", "seq": N}        history seq before the send
  {"type": "sent"}                      the send frame was opened
  {"type": "start", "message_id": ...}  the reply message started
  {"type": "delta", "text": "..."}      one delta.text_append chunk
  {"type": "final", "text": "...", "via": "delta"|"history",
   "diverged": bool}                    the completed reply (exactly once)
  {"type": "error", "kind": ..., "message": ...}   terminal failure

Flow: baseline history read, subscribe FIRST (so no delta is missed),
then open the chat.stream send on the same Gateway connection (the
subscription's reader thread is the only frame consumer; the send
stream's own frames are discarded by stream-id, exactly as in probe
testing), adopt the first genuine reply message (empty
reply_to_message_id; a user-message anchor is used when visible), stream
its appends, finish from message_done's transcript (canonical full
text). If the delta stream stalls or dies, fall back to polling
chat.history on a second connection with muse-cli's own is_reply rules,
like `send --wait` does. Exit codes: 0 final, 2 auth/import,
3 gateway, 4 timeout.

Must run under the muse-cli pipx venv python (the only interpreter with
the muse_cli package + its deps); its consumer (muse_shim.py)
discovers it by resolving the muse-cli symlink. Stdlib +
muse_cli only. Never reads or prints cookie values: auth is entirely
inside muse_cli's connect(), as with the CLI itself.
"""
import argparse, hashlib, json, os, sys, threading, time, uuid

_emit_lock = threading.Lock()

def emit(obj):
    with _emit_lock:
        print(json.dumps(obj, ensure_ascii=False), flush=True)

def emit_vm_identity(gateway):
    vm_id = getattr(gateway, "vm_id", None)
    if isinstance(vm_id, str) and vm_id:
        emit({"type": "vm-identity", "fingerprint": hashlib.sha256(vm_id.encode("utf-8")).hexdigest()})


def transcript_text(payload):
    """Canonical full text from a delta.message_done payload: the last
    transcript message's text content items, joined."""
    tr = payload.get("transcript") or {}
    msgs = tr.get("messages") or []
    if not msgs:
        return ""
    items = (msgs[-1] or {}).get("content") or []
    return "".join(it.get("text") or "" for it in items if isinstance(it, dict))

def open_chat(gw, params):
    """Keep the original text-only transport. For native images, split large
    application bodies into 16 KiB frames (Noise messages have a 64 KiB limit).
    Uses the public upstream gadget SDK image item shape and the installed
    muse-cli protobuf classes; no browser credentials are extracted here.
    """
    if not any(item.get("type") == "image" for item in params.get("items", [])):
        return gw._open("chat.stream", body=params)
    raw = json.dumps(params, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError("native image request exceeds 4 MiB serialized size")
    if len(raw) <= 48 * 1024:
        return gw._open("chat.stream", body=raw)
    from muse_cli.gateway import ApplicationRequest, ServiceFrame, ROUTES, SERVICE_IDS
    route = ROUTES["chat.stream"]
    service = SERVICE_IDS.get(route.get("service", "daemon"), 0)
    # The subscribe thread has already opened its stream; only this thread
    # sends frames here. The gateway serializes encrypted sends internally.
    sid = gw.stream
    gw.stream += 1
    req = ApplicationRequest(verb=route["http"], path=route["path"], body=b"", end_body=False)
    for key, value in (("x-request-id", str(uuid.uuid4())), ("content-type", "application/json")):
        h = req.headers.add()
        h.key, h.value = key, value
    frame = ServiceFrame(stream_id=sid)
    frame.request.CopyFrom(req)
    gw._send_envelope(service, frame.SerializeToString())
    chunk_size = 16 * 1024
    for offset in range(0, len(raw), chunk_size):
        frame = ServiceFrame(stream_id=sid)
        frame.body_chunk.data = raw[offset:offset + chunk_size]
        frame.body_chunk.end_body = offset + chunk_size >= len(raw)
        gw._send_envelope(service, frame.SerializeToString())
    return sid


def emit_pre_send_error(exc, kind):
    status = getattr(exc, "status", None)
    retryable = status in (408, 425, 500, 502, 503, 504) or (
        status is None and isinstance(exc, (TimeoutError, ConnectionError, OSError)))
    emit({"type": "error", "kind": kind, "stage": "pre-send", "status": status,
          "retryable": retryable, "message": str(exc)})


def main():
    ap = argparse.ArgumentParser(prog="muse-stream",
        description="One streaming turn via muse-cli's gateway (NDJSON on stdout)")
    ap.add_argument("--thread", default=None, help="side chat id (default: main chat)")
    ap.add_argument("--wait", type=int, default=300, help="seconds to wait for the reply")
    ap.add_argument("--text-file", default=None, help="read message text from this file (default: stdin)")
    ap.add_argument("--image-input", action="store_true", help="read JSON text/images envelope from stdin")
    a = ap.parse_args()
    text = open(a.text_file, encoding="utf-8").read() if a.text_file else sys.stdin.read()
    images = []
    if a.image_input:
        try:
            value = json.loads(text)
            text, images = value["text"], value["images"]
            if not isinstance(text, str) or not isinstance(images, list) or not all(isinstance(x, dict) and x.get("type") == "image" for x in images):
                raise ValueError("invalid image envelope")
        except (ValueError, TypeError, KeyError):
            emit({"type": "error", "kind": "input", "message": "invalid image envelope"})
            return 2
    os.environ.setdefault("MUSE_NO_UPDATE_CHECK", "1")
    try:
        from muse_cli.cli import load_config, connect, is_reply, fmt_event
        from muse_cli.gateway import AuthError
    except Exception as e:
        emit({"type": "error", "kind": "import", "message": f"muse_cli import failed: {e}"})
        return 2
    try:
        cfg = load_config()
        gw = connect(cfg)
        emit_vm_identity(gw)
    except AuthError as e:
        emit({"type": "error", "kind": "auth", "message": str(e)})
        return 2
    except Exception as e:
        emit_pre_send_error(e, "connect")
        return 3
    scope = {"session_id": a.thread} if a.thread else {}
    try:
        h = gw.call_json("chat.history", body={"limit": 1, **scope})
    except AuthError as e:
        emit({"type": "error", "kind": "auth", "stage": "pre-send", "message": str(e)})
        return 2
    except Exception as e:
        emit_pre_send_error(e, "history")
        return 3
    baseline = max((e.get("seq") or 0 for e in h.get("chat_events", [])), default=0)
    emit({"type": "baseline", "seq": baseline})

    state = {"anchor_seq": None, "msg_id": None, "msg_seq": None,
             "appends": [], "final": None, "sub_error": None}
    done = threading.Event()

    def on_record(line):
        try:
            rec = json.loads(line)
        except Exception:
            return
        name = rec.get("event") or rec.get("event_name") or ""
        p = rec.get("payload") or {}
        if name == "message.user":
            # Anchor: our own just-sent user message, when the stream shows
            # it, so a foreign message_start racing us is not adopted.
            if state["anchor_seq"] is None and p.get("display_text") == text:
                state["anchor_seq"] = p.get("message_seq") or p.get("seq")
            return
        if name == "delta.message_start":
            if state["msg_id"] is not None:
                return
            if p.get("reply_to_message_id"):
                return  # proactive push, not a reply
            if a.thread and p.get("session_id") not in (None, a.thread):
                return
            anchor = state["anchor_seq"]
            if anchor is not None and (p.get("message_seq") or 0) <= anchor:
                return  # a reply to an earlier message, not ours
            state["msg_id"] = p.get("message_id")
            state["msg_seq"] = p.get("message_seq")
            emit({"type": "start", "message_id": state["msg_id"],
                  "message_seq": state["msg_seq"]})
            return
        if state["msg_id"] is None or p.get("message_id") != state["msg_id"]:
            return
        if name == "delta.text_append":
            chunk = p.get("text") or ""
            if chunk:
                state["appends"].append(chunk)
                emit({"type": "delta", "text": chunk})
        elif name == "delta.message_done":
            full = transcript_text(p) or "".join(state["appends"])
            state["final"] = full
            done.set()

    def run_subscribe():
        try:
            gw.subscribe_raw("chat.subscribe",
                             body={"capabilities": ["chat_cancel", "delta_stream"], **scope},
                             max_records=8000, idle_timeout=max(30, a.wait),
                             overall_timeout=a.wait + 90, on_record=on_record)
        except Exception as e:  # noqa: BLE001 - reported to the main flow
            state["sub_error"] = str(e)

    sub = threading.Thread(target=run_subscribe, daemon=True)
    sub.start()
    time.sleep(1.0)  # let the subscription register before the send
    params = {"items": [{"type": "text", "text": text}] + images,
              "node_id": cfg["node_id"], "capabilities": {}, **scope}
    emit({"type": "send-started"})  # delivery may be ambiguous from here onward
    try:
        open_chat(gw, params)
    except Exception as e:
        emit({"type": "error", "kind": "gateway", "stage": "send", "status": getattr(e, "status", None),
              "message": str(e)})
        return 3
    emit({"type": "sent"})
    t_send = time.time()

    while not done.is_set() and time.time() - t_send < a.wait:
        if not sub.is_alive() and time.time() - t_send > 5 and state["msg_id"] is None:
            break  # subscription died before any reply started: fall back
        done.wait(timeout=0.25)
    if done.is_set():
        emit({"type": "final", "text": state["final"] or "", "via": "delta"})
        sys.stdout.flush()
        os._exit(0)  # kill the still-open subscription promptly

    # Fallback: poll history on a second connection (the first one's frame
    # consumer belongs to the subscription), muse-cli's own reply rules.
    assembled = "".join(state["appends"])
    deadline = time.time() + 25
    try:
        gw2 = connect(cfg)
        emit_vm_identity(gw2)
    except Exception:
        gw2 = None
    while gw2 is not None and time.time() < deadline:
        try:
            h2 = gw2.call_json("chat.history", body={"limit": 10, **scope})
        except Exception:
            time.sleep(1)
            continue
        found = None
        for ev in sorted(h2.get("chat_events", []), key=lambda e: e.get("seq") or 0):
            if is_reply(ev, baseline):
                found = fmt_event(ev)["text"]
                break
        if found is not None:
            if assembled and found.startswith(assembled):
                suffix = found[len(assembled):]
                if suffix:
                    emit({"type": "delta", "text": suffix})
                emit({"type": "final", "text": found, "via": "history"})
            elif not assembled:
                emit({"type": "final", "text": found, "via": "history"})
            else:
                emit({"type": "final", "text": found, "via": "history", "diverged": True})
            sys.stdout.flush()
            os._exit(0)
        time.sleep(1)
    if gw2 is not None:
        try:
            gw2.close()
        except Exception:
            pass
    detail = f"no reply within {a.wait}s"
    if state["sub_error"]:
        detail += f" (subscription error: {state['sub_error'][:200]})"
    emit({"type": "error", "kind": "timeout", "message": detail})
    return 4

if __name__ == "__main__":
    sys.exit(main())
