#!/usr/bin/env python3
"""Stub for muse_stream.py used by tests/test_streaming_lean.py.
Emits canned NDJSON depending on STUB_MODE:
  text             deltas spelling TEXT_FINAL, then final (via delta)
  tool             deltas of a fenced muse-tool reply, then final
  notfound_then_ok first run (per STUB_COUNTER file): gateway 404 error;
                   later runs behave like text
  error            a timeout error
Ignores its argv; consumes stdin like the real helper."""
import json, os, sys

TEXT_FINAL = "Hello brave new world"
TOOL_FINAL = '```muse-tool {"tool": "shell", "args": {"command": "echo hi"}} ```'

def emit(obj):
    print(json.dumps(obj), flush=True)

def main():
    sys.stdin.read()
    mode = os.environ.get("STUB_MODE", "text")
    if mode == "notfound_then_ok":
        counter = os.environ.get("STUB_COUNTER", "/tmp/stub_counter")
        try:
            n = int(open(counter).read().strip())
        except Exception:
            n = 0
        with open(counter, "w") as f:
            f.write(str(n + 1))
        if n == 0:
            emit({"type": "error", "kind": "gateway",
                  "stage": "pre-send", "status": 404,
                  "message": "gateway status=404 payload=" + repr(json.dumps({"ok": False, "error": {"code": "not_found", "message": "session not found"}}))})
            return 3
        mode = "text"
    if mode in ("preflight_transient", "postsend_missing", "unclassified_missing", "partial_missing"):
        message = "gateway status=404 payload=" + repr(json.dumps({"ok": False, "error": {"code": "not_found", "message": "session not found"}}))
        if mode == "preflight_transient":
            emit({"type": "error", "kind": "history", "stage": "pre-send", "retryable": True,
                  "status": 503, "message": "gateway status=503 payload='unavailable'"})
        elif mode == "unclassified_missing":
            emit({"type": "error", "kind": "gateway", "message": message})
        else:
            emit({"type": "send-started"})
            if mode == "partial_missing":
                emit({"type": "delta", "text": "partial"})
            emit({"type": "error", "kind": "gateway", "stage": "send", "message": message})
        return 3
    if mode == "error":
        emit({"type": "error", "kind": "timeout", "message": "no reply within 5s"})
        return 4
    if mode == "vm_identity":
        emit({"type": "vm-identity", "fingerprint": "a" * 64})
    emit({"type": "baseline", "seq": 1})
    emit({"type": "sent"})
    emit({"type": "start", "message_id": "m1", "message_seq": 2})
    if mode == "tool":
        pieces = ['```muse-tool {"tool": "shell", ', '"args": {"command": "echo hi"}} ```']
        for piece in pieces:
            emit({"type": "delta", "text": piece})
        emit({"type": "final", "text": TOOL_FINAL, "via": "delta"})
    else:
        for piece in ["Hello ", "brave ", "new ", "world"]:
            emit({"type": "delta", "text": piece})
        emit({"type": "final", "text": TEXT_FINAL, "via": "delta"})
    return 0

if __name__ == "__main__":
    sys.exit(main())
