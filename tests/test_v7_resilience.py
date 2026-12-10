"""V7 lazy protocol, diagnostics and recovery tests. No live account/network."""
import hashlib
import io
import json
import os
import shutil
import types
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stderr
from unittest.mock import patch

from test_streaming_lean import shim, mstream, ShimServerCase, SHELL_TOOL, post, reset_context
from test_project_routing import user, assistant, send
from test_v4_features import image_message
from test_thread_recovery import gateway


class TestLazyClassifier(unittest.TestCase):
    def setUp(self):
        shim._pending_tools.clear()
        self.addCleanup(shim._pending_tools.clear)
        env = patch.dict(os.environ, {"MUSE_SHIM_LAZY_TOOLS": "1"})
        env.start(); self.addCleanup(env.stop)

    def test_only_standalone_simple_requests(self):
        for text in ("Hi", "hello!", "Good evening", "What is 5 + 5?", "-5 * 4", "calculate 10 / 2"):
            with self.subTest(text=text):
                self.assertTrue(shim._simple_candidate({}, [user(text)], None))
        for text in ("Hi, fix my project", "5 + 5 in app.py", "What is the latest release?", "run 5+5", "hi\nread main.py", "open 5/5", "what is 2**8?", "use the shell", "check this"):
            with self.subTest(text=text):
                self.assertFalse(shim._simple_candidate({}, [user(text)], None))

    def test_history_and_attachments_never_defer(self):
        for messages in ([user("first"), assistant("ok"), user("Hi")],
                         [user("Hi"), {"role":"tool", "content":"result", "tool_call_id":"x"}],
                         [image_message("Hi")], [{"role":"user", "content":"Hi", "attachments":["a"]}]):
            self.assertFalse(shim._simple_candidate({}, messages, None))
        self.assertTrue(shim._simple_candidate({}, [{"role":"system", "content":"harness"}, user("Hi")], None))

    def test_required_named_tools_and_pending_chain_never_defer(self):
        for choice in ("required", {"type":"function", "function":{"name":"shell"}}, "none"):
            self.assertFalse(shim._simple_candidate({"tool_choice":choice}, [user("Hi")], None))
        shim._pending_tools.add(("A", "old"))
        self.assertFalse(shim._simple_candidate({}, [user("Hi")], "A"))
        self.assertTrue(shim._simple_candidate({}, [user("Hi")], "B"))

    def test_opt_out(self):
        with patch.dict(os.environ, {"MUSE_SHIM_LAZY_TOOLS":"0"}):
            self.assertFalse(shim._simple_candidate({}, [user("Hi")], None))


class TestV7HTTP(ShimServerCase):
    def setUp(self):
        super().setUp()
        shim._pending_tools.clear()
        shim._project_threads.clear()
        shutil.rmtree(shim.MAC_STATE / "projects", ignore_errors=True)
        shim._lifecycle_path(None).unlink(missing_ok=True)
        with shim._stats_lock:
            shim._stats.update(shim._STATS_DEFAULT)
            shim._route_stats.clear()
        self.addCleanup(shim._pending_tools.clear)
        env = patch.dict(os.environ, {"MUSE_SHIM_LAZY_TOOLS":"1"})
        env.start(); self.addCleanup(env.stop)

    def body(self, text, **kw):
        return {"messages":[user(text)], "tools":[SHELL_TOOL], "stream":True, **kw}

    def stats(self, project=None):
        path = f"/projects/{project}/v1/stats" if project else "/v1/stats"
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}") as r:
            return json.load(r)

    def test_first_greeting_is_two_bytes_then_coding_primes_once(self):
        with patch.object(shim, "cli_send_stream", return_value=("ok", {})) as transport:
            post(self.port, self.body("Hi"))
            record = json.loads(shim._protocol_path().read_text())
            self.assertFalse(record["enabled"])
            self.assertEqual(record["catalog"], {})
            post(self.port, self.body("inspect the project", messages=[user("Hi"), assistant("ok"), user("inspect the project")]))
            post(self.port, self.body("next", messages=[user("Hi"), assistant("ok"), user("inspect the project"), assistant("ok"), user("next")]))
        texts = [call.args[1] for call in transport.call_args_list]
        self.assertEqual(texts[0], "Hi")
        self.assertIn("muse-shim protocol:", texts[1])
        self.assertEqual(texts[2], "next")
        self.assertTrue(json.loads(shim._protocol_path().read_text())["enabled"])
        stats = self.stats()
        self.assertEqual(stats["deferred_attempts"], 1)
        self.assertGreater(stats["protocol_bytes"], 0)
        self.assertEqual(stats["attempts"], 3)

    def test_arithmetic_survives_restart_without_prime(self):
        with patch.object(shim, "cli_send_stream", return_value=("10", {})) as transport:
            post(self.port, self.body("What is 5 + 5?"), {"X-Muse-Session":"one"})
            shim._context, shim._context_loaded = None, False
            shim._thread_origin = "stored"
            post(self.port, self.body("What is 10 + 10?"), {"X-Muse-Session":"two"})
        for call in transport.call_args_list:
            self.assertLess(len(call.args[1].encode()), 100)
            self.assertNotIn("muse-shim protocol:", call.args[1])
        self.assertEqual(self.stats()["protocol_bytes"], 0)

    def test_existing_enabled_catalog_is_not_suspended_for_greeting(self):
        with patch.object(shim, "cli_send_stream", return_value=("ok", {})) as transport:
            post(self.port, self.body("inspect source"))
            post(self.port, self.body("Hi"))
        self.assertNotIn("Tool protocol update", transport.call_args_list[1].args[1])
        self.assertTrue(json.loads(shim._protocol_path().read_text())["enabled"])
        self.assertEqual(self.stats()["deferred_attempts"], 0)

    def test_greeting_after_confirmed_loss_recovery_stays_small(self):
        with patch.object(shim, "cli_send_stream", side_effect=[("ok", {}), shim.ThreadGoneError(gateway()), ("hi", {})]) as transport, patch.object(shim, "_verify_thread", return_value="missing"), patch.object(shim, "_recreate_thread", return_value="replacement"):
            post(self.port, self.body("inspect source"))
            post(self.port, self.body("Hi"), {"X-Muse-Session":"new"})
        self.assertEqual(transport.call_args_list[-1].args[0], "replacement")
        text = transport.call_args_list[-1].args[1]
        self.assertLess(len(text.encode()), 100)
        self.assertNotIn("muse-shim protocol:", text)
        record = json.loads(shim._protocol_path().read_text())
        self.assertEqual(record["thread"], "replacement")
        self.assertFalse(record["enabled"])
        self.assertEqual(self.stats()["thread_replacements"], 1)
        self.assertEqual(shim._read_lifecycle(None)[-1]["event"], "replace-confirmed-missing")

    def test_coding_recovery_still_primes(self):
        with patch.object(shim, "cli_send_stream", side_effect=[shim.ThreadGoneError(gateway()), ("ok", {})]) as transport, patch.object(shim, "_verify_thread", return_value="missing"), patch.object(shim, "_recreate_thread", return_value="replacement"):
            post(self.port, self.body("Read main.py and fix the lag"))
        self.assertIn("muse-shim protocol:", transport.call_args_list[-1].args[1])
        self.assertTrue(json.loads(shim._protocol_path().read_text())["enabled"])

    def test_lazy_turn_rejects_unexpected_tool_call_stream_and_nonstream(self):
        fence = '```muse-tool {"tool":"shell","args":{"command":"echo hi"}} ```'
        for stream in (True, False):
            reset_context()
            with patch.object(shim, "cli_send_stream", return_value=(fence, {})), patch.object(shim, "cli_send", return_value=fence):
                with self.assertRaises(urllib.error.HTTPError) as err:
                    post(self.port, self.body("Hi", stream=stream))
                self.assertEqual(err.exception.code, 502)
                err.exception.close()
            self.assertFalse(shim._protocol_path().exists())

    def test_nonstream_simple_and_required_tool_choice(self):
        with patch.object(shim, "cli_send", return_value="ok") as transport:
            post(self.port, self.body("Hi", stream=False))
            post(self.port, self.body("Hi", stream=False, tool_choice="required"))
        self.assertEqual(transport.call_args_list[0].args[1], "Hi")
        self.assertIn("muse-shim protocol:", transport.call_args_list[1].args[1])

    def test_project_stats_and_lifecycle_are_isolated(self):
        with patch.object(shim, "_cli_json", side_effect=[{"session_id":"a"}, {"session_id":"b"}]), patch.object(shim, "cli_send", return_value="ok"):
            send(self.port, "A", [user("Hi")])
            send(self.port, "B", [user("inspect source")])
        a, b, total = self.stats("A"), self.stats("B"), self.stats()
        self.assertEqual(a["attempts"], 1)
        self.assertEqual(a["protocol_bytes"], 0)
        self.assertGreater(b["protocol_bytes"], 0)
        self.assertEqual(total["attempts"], 2)
        self.assertEqual(a["recent_lifecycle"][0]["thread"], "a")
        self.assertEqual(b["recent_lifecycle"][0]["thread"], "b")
        self.assertIsNone(total["actual_token_usage"])
        self.assertEqual(self.stats("unused")["attempts"], 0)
        self.assertFalse(shim._project_dir("unused").exists())

    def test_failed_deferred_send_does_not_advance_state(self):
        with patch.object(shim, "cli_send_stream", side_effect=RuntimeError("network")):
            with self.assertRaises(urllib.error.HTTPError) as err:
                post(self.port, self.body("Hi"))
            err.exception.close()
        self.assertFalse(shim.CONTEXT_FILE.exists())
        self.assertFalse(shim._protocol_path().exists())


class TestDiagnostics(unittest.TestCase):
    def setUp(self):
        self.path = shim.MAC_STATE / "vm-v1.json"
        self.path.unlink(missing_ok=True)
        self.addCleanup(self.path.unlink, missing_ok=True)
        shim._lifecycle_path("diagnostics").unlink(missing_ok=True)
        self.addCleanup(shim._lifecycle_path("diagnostics").unlink, missing_ok=True)

    def test_vm_helper_hashes_identity_only(self):
        with patch.object(mstream, "emit") as emit:
            mstream.emit_vm_identity(types.SimpleNamespace(vm_id="private-id", access_token="secret-token"))
            mstream.emit_vm_identity(types.SimpleNamespace())
        emit.assert_called_once_with({"type":"vm-identity", "fingerprint":hashlib.sha256(b"private-id").hexdigest()})

    def test_persisted_vm_change_does_not_modify_thread_mapping(self):
        one, two = "a"*64, "b"*64
        with patch.object(shim, "_recreate_thread") as recreate, redirect_stderr(io.StringIO()) as log:
            shim._observe_vm(one)
            first = self.path.read_bytes()
            shim._observe_vm(one)
            self.assertEqual(first, self.path.read_bytes())
            shim._observe_vm("invalid raw VM")
            self.assertEqual(first, self.path.read_bytes())
            shim._observe_vm(two)
            recreate.assert_not_called()
        self.assertEqual(shim._read_vm_observation()["previous_fingerprint"], one)
        self.assertEqual(shim._read_vm_observation()["event"], "changed")
        self.assertIn("vm=changed", log.getvalue())
        self.assertNotIn("invalid raw VM", log.getvalue())

    def test_lifecycle_is_bounded_and_recovers_corrupt_file(self):
        path = shim._lifecycle_path("diagnostics")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("broken")
        self.assertEqual(shim._read_lifecycle("diagnostics"), [])
        with redirect_stderr(io.StringIO()):
            for n in range(70):
                shim._lifecycle("diagnostics", "created", str(n))
        rows = shim._read_lifecycle("diagnostics")
        self.assertEqual(len(rows), 64)
        self.assertEqual(rows[0]["thread"], "6")
        self.assertEqual(rows[-1]["thread"], "69")

    def test_stream_helper_vm_event_is_not_reply_text(self):
        # A real child process fixture exercises NDJSON handling, not just the observer.
        with patch.dict(os.environ, {"STUB_MODE":"vm_identity", "MUSE_STREAM_CMD":__import__('test_streaming_lean').STUB_CMD}):
            out, _ = shim.cli_send_stream("test-thread", "Hi", 2, lambda _: None)
        self.assertEqual(out, "Hello brave new world")
        self.assertEqual(shim._read_vm_observation()["fingerprint"], "a"*64)
