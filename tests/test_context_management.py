"""Regression tests using the real HTTP shim and stubbed Muse transport."""
import json
import threading
import time
import urllib.error
import unittest
from unittest.mock import patch
from test_streaming_lean import shim, reset_context, post, parse_sse, ShimServerCase, SHELL_TOOL


def user(text):
    return {"role": "user", "content": text}


def assistant(text):
    return {"role": "assistant", "content": text}


class TestContextManagement(unittest.TestCase):
    def setUp(self):
        reset_context()
        env = patch.dict("os.environ", {"MUSE_SHIM_HISTORY_MODE": "compact", "MUSE_SHIM_HISTORY_CAP": "1600"})
        env.start()
        self.addCleanup(env.stop)
        self.fns = shim.render_tools([SHELL_TOOL])

    def turn(self, messages, reply="reply", calls=None, key="default", thread="remote-1", fns=None):
        text, plan = shim.prepare_turn(key, messages, self.fns if fns is None else fns, thread)
        shim.commit_turn(plan, reply, calls)
        return text

    def test_normal_followup_has_only_new_user_input(self):
        initial = [{"role": "system", "content": "LARGE SYSTEM"}, user("hello")]
        self.assertIn("muse-shim protocol", self.turn(initial, reply="previous assistant answer"))
        following = [{"role": "system", "content": "UPDATED SYSTEM"}, user("hello"),
                     assistant("previous assistant answer"), user("hi again")]
        self.assertEqual(self.turn(following), "hi again")

    def test_restart_loads_fingerprints_and_does_not_reprime(self):
        initial = [user("private prompt, do not store")]
        self.turn(initial, reply="private response, do not store")
        data = shim.CONTEXT_FILE.read_text()
        self.assertNotIn("private", data)
        self.assertNotIn("shell", data)
        self.assertLess(len(data), 1024)
        # Simulate fresh process without deleting on-disk state.
        shim._context, shim._context_loaded = None, False
        shim._thread_origin = "stored"
        following = initial + [assistant("private response, do not store"), user("next")]
        self.assertEqual(self.turn(following), "next")

    def test_failed_request_does_not_advance_prime_or_history(self):
        initial = [user("first")]
        first, plan = shim.prepare_turn("default", initial, self.fns, "remote-1")
        self.assertFalse(shim.CONTEXT_FILE.exists())
        second, plan2 = shim.prepare_turn("default", initial, self.fns, "remote-1")
        self.assertEqual(first, second)
        shim.commit_turn(plan2, "answer", None)
        follow = initial + [assistant("answer"), user("second")]
        before = shim.CONTEXT_FILE.read_bytes()
        text, _ = shim.prepare_turn("default", follow, self.fns, "remote-1")
        self.assertEqual(text, "second")
        self.assertEqual(shim.CONTEXT_FILE.read_bytes(), before)
        self.assertEqual(shim.prepare_turn("default", follow, self.fns, "remote-1")[0], "second")

    def test_unknown_assistant_response_is_not_discarded(self):
        initial = [user("first")]
        self.turn(initial, reply="original")
        text = self.turn(initial + [assistant("edited or foreign answer"), user("continue")])
        self.assertIn("edited or foreign answer", text)
        self.assertIn("continue", text)

    def test_recovery_replays_relevant_context_on_thread_replacement(self):
        initial = [user("first")]
        self.turn(initial, reply="original")
        following = initial + [assistant("original"), user("continue")]
        text = self.turn(following, thread="remote-2")
        self.assertEqual(text.count("muse-shim protocol:"), 1)
        for marker in ("first", "original", "continue", shim.RESET_NOTE):
            self.assertIn(marker, text)

    def test_trimmed_history_with_proven_overlap_stays_lean(self):
        initial = [user("old prompt"), assistant("old reply"), user("recent prompt")]
        self.turn(initial, reply="recent answer")
        trimmed = initial[1:] + [assistant("recent answer"), user("new prompt")]
        self.assertEqual(self.turn(trimmed), "new prompt")

    def test_compaction_summary_is_not_silently_dropped(self):
        initial = [user("old prompt"), assistant("old reply"), user("recent prompt")]
        self.turn(initial, reply="recent answer")
        rewritten = [user("new summary")] + initial[1:] + [assistant("recent answer"), user("new prompt")]
        text = self.turn(rewritten)
        self.assertIn("new summary", text)
        self.assertIn(shim.RESET_NOTE, text)

    def test_switch_session_replays_context_but_not_same_protocol(self):
        self.turn([user("first project")], key="project-a")
        text = self.turn([user("second project"), assistant("foreign reply"), user("continue")], key="project-b")
        self.assertIn(shim.RESET_NOTE, text)
        self.assertIn("foreign reply", text)
        self.assertNotIn("first project", text)
        self.assertNotIn("muse-shim protocol:", text)

    def test_changed_tool_set_reprimes_once(self):
        initial = [user("first")]
        self.turn(initial, reply="answer")
        changed = [dict(self.fns[0], description="Different tool purpose")]
        following = initial + [assistant("answer"), user("second")]
        text = self.turn(following, reply="second answer", fns=changed)
        self.assertIn("Different tool purpose", text)
        self.assertNotIn("[assistant] answer", text)
        self.assertEqual(self.turn(following + [assistant("second answer"), user("third")], fns=changed), "third")

    def test_tool_result_preserves_tool_name_and_output_without_replaying_call(self):
        initial = [user("run the tool")]
        calls = [{"id": "generated-id", "function": {"name": "shell", "arguments": '{"command":"echo hi"}'}}]
        self.turn(initial, reply=None, calls=calls)
        # The client may normalize arguments and IDs.
        echoed_calls = [{"id": "client-id", "function": {"name": "shell", "arguments": '{ "command": "echo hi" }'}}]
        following = initial + [{"role": "assistant", "content": "", "tool_calls": echoed_calls},
                               {"role": "tool", "tool_call_id": "client-id", "content": "\x1b[32mhi\x1b[0m\n"}]
        text = self.turn(following)
        self.assertEqual(text, "[tool result for shell]\nhi\n")
        self.assertNotIn("echo hi", text)

    def test_different_untruncated_tool_outputs_do_not_collide(self):
        base = [user("first"), {"role": "tool", "content": "x" * 8000 + "a"}]
        self.turn(base, reply="answer")
        edited = [user("first"), {"role": "tool", "content": "x" * 8000 + "b"}, assistant("answer"), user("next")]
        with patch.dict("os.environ", {"MUSE_SHIM_HISTORY_MODE": "full"}):
            text = self.turn(edited)
        self.assertIn(shim.RESET_NOTE, text)
        self.assertIn("[truncated 1 chars]", text)

    def test_corrupt_state_recovers_conservatively(self):
        shim.CONTEXT_FILE.parent.mkdir(parents=True, exist_ok=True)
        shim.CONTEXT_FILE.write_text("not JSON")
        text = self.turn([user("first"), assistant("earlier reply"), user("next")])
        self.assertIn("earlier reply", text)
        self.assertIn("muse-shim protocol:", text)
        self.assertEqual(json.loads(shim.CONTEXT_FILE.read_text())["version"], 1)

    def test_identical_request_never_sends_empty_message(self):
        initial = [user("same request")]
        self.turn(initial)
        text = self.turn(initial)
        self.assertEqual(text, "same request")


class TestContextHTTP(ShimServerCase):
    def test_nonstream_success_then_followup(self):
        sent = []
        def send(thread, text, wait):
            sent.append(text)
            return "confirmed"
        initial = [user("first")]
        with patch.object(shim, "cli_send", side_effect=send):
            post(self.port, {"messages": initial, "tools": [SHELL_TOOL]})
            post(self.port, {"messages": initial + [assistant("confirmed"), user("next")], "tools": [SHELL_TOOL]})
        self.assertIn("muse-shim protocol:", sent[0])
        self.assertEqual(sent[1], "next")

    def test_stream_success_persists_and_next_request_is_lean(self):
        sent = []
        def stream(thread, text, wait, on_delta):
            sent.append(text)
            on_delta("streamed ")
            on_delta("reply")
            return "streamed reply", {}
        initial = [user("first")]
        with patch.object(shim, "cli_send_stream", side_effect=stream):
            _, raw = post(self.port, {"messages": initial, "tools": [SHELL_TOOL], "stream": True})
            self.assertEqual(parse_sse(raw)[-1], "[DONE]")
            shim._context, shim._context_loaded = None, False
            post(self.port, {"messages": initial + [assistant("streamed reply"), user("next")], "tools": [SHELL_TOOL], "stream": True})
        self.assertEqual(sent[1], "next")

    def test_http_failed_send_retries_complete_payload(self):
        sent = []
        def send(thread, text, wait):
            sent.append(text)
            if len(sent) == 1:
                raise RuntimeError("temporary failure")
            return "ok"
        body = {"messages": [user("task")], "tools": [SHELL_TOOL]}
        with patch.object(shim, "cli_send", side_effect=send):
            with self.assertRaises(urllib.error.HTTPError) as err:
                post(self.port, body)
            self.assertEqual(err.exception.code, 502)
            err.exception.close()
            self.assertFalse(shim.CONTEXT_FILE.exists())
            post(self.port, body)
        self.assertEqual(sent[0], sent[1])

    def test_stream_failure_does_not_consume_context(self):
        sent = []
        def stream(thread, text, wait, on_delta):
            sent.append(text)
            if len(sent) == 1:
                raise RuntimeError("temporary failure")
            return "ok", {}
        body = {"messages": [user("task")], "tools": [SHELL_TOOL], "stream": True}
        with patch.object(shim, "cli_send_stream", side_effect=stream):
            with self.assertRaises(urllib.error.HTTPError) as err:
                post(self.port, body)
            err.exception.close()
            self.assertFalse(shim.CONTEXT_FILE.exists())
            post(self.port, body)
        self.assertEqual(sent[0], sent[1])

    def test_deleted_thread_retry_rebuilds_protocol_only_once(self):
        sent = []
        def send(thread, text, wait):
            sent.append((thread, text))
            if len(sent) == 2:
                raise shim.ThreadGoneError("session not found")
            return "ok"
        initial = [user("first")]
        follow = initial + [assistant("ok"), user("next")]
        with patch.object(shim, "cli_send", side_effect=send), patch.object(shim, "_recreate_thread", return_value="replacement"), patch.object(shim, "_verify_thread", return_value="missing"):
            post(self.port, {"messages": initial, "tools": [SHELL_TOOL]})
            post(self.port, {"messages": follow, "tools": [SHELL_TOOL]})
        self.assertEqual(sent[1][1], "next")
        self.assertEqual(sent[2][0], "replacement")
        self.assertEqual(sent[2][1].count("muse-shim protocol:"), 1)
        self.assertIn("first", sent[2][1])
        self.assertEqual(json.loads(shim.CONTEXT_FILE.read_text())["thread"], "replacement")

    def test_shared_thread_serializes_concurrent_requests(self):
        active = 0
        max_active = 0
        guard = threading.Lock()
        barrier = threading.Barrier(2)
        errors = []
        def send(thread, text, wait):
            nonlocal active, max_active
            with guard:
                active += 1
                max_active = max(max_active, active)
            time.sleep(.05)
            with guard:
                active -= 1
            return "ok"
        def request(n):
            try:
                barrier.wait(timeout=3)
                post(self.port, {"messages": [user(str(n))]}, {"X-Muse-Session": str(n)})
            except Exception as exc:
                errors.append(exc)
        with patch.object(shim, "cli_send", side_effect=send):
            threads = [threading.Thread(target=request, args=(n,)) for n in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=5)
        self.assertFalse(errors)
        self.assertTrue(all(not t.is_alive() for t in threads))
        self.assertEqual(max_active, 1)
