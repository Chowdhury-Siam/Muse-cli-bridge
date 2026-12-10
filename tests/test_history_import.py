"""V3 bounded history import, including project-switch and live tool chains."""
import json
import os
import shutil
import unittest
import urllib.error
from unittest.mock import patch

from test_streaming_lean import shim, reset_context, ShimServerCase, SHELL_TOOL, parse_sse
from test_project_routing import send
from test_context_management import user, assistant


def call(cid, command):
    return {"role": "assistant", "content": None, "tool_calls": [
        {"id": cid, "type": "function", "function": {
            "name": "shell", "arguments": json.dumps({"command": command})}}]}


def result(cid, content):
    return {"role": "tool", "tool_call_id": cid, "content": content}


def old_history():
    return [user("Earlier project objective"), call("old", "OLD_COMMAND"),
            result("old", "HISTORICAL_TOOL_OUTPUT\n" + "z" * 15000),
            assistant("Earlier decision: use Flutter. " + "a" * 9000)]


class TestHistoryImport(unittest.TestCase):
    def setUp(self):
        reset_context()
        self.addCleanup(reset_context)
        self.fns = shim.render_tools([SHELL_TOOL])
        env = patch.dict(os.environ, {"MUSE_SHIM_HISTORY_MODE": "compact",
                                      "MUSE_SHIM_HISTORY_CAP": "1600"})
        env.start()
        self.addCleanup(env.stop)

    def prepare(self, messages, thread="remote-1", **kw):
        return shim.prepare_turn("default", messages, self.fns, thread, **kw)

    def test_default_compact_is_bounded_and_omits_old_tool_payload(self):
        with patch.dict(os.environ):
            os.environ.pop("MUSE_SHIM_HISTORY_MODE", None)
            os.environ.pop("MUSE_SHIM_HISTORY_CAP", None)
            self.assertEqual(shim._history_mode(), "compact")
            self.assertEqual(shim._history_cap(), 1600)
            text, _ = self.prepare(old_history() + [user("LATEST_REQUEST")])
        self.assertIn("Earlier project objective", text)
        self.assertIn("Earlier decision: use Flutter.", text)
        self.assertIn("LATEST_REQUEST", text)
        self.assertNotIn("HISTORICAL_TOOL_OUTPUT", text)
        self.assertNotIn("OLD_COMMAND", text)
        self.assertLess(len(text), 3000)
        self.assertEqual(text.count("muse-shim protocol:"), 1)

    def test_fresh_omits_prior_messages_but_not_active_user(self):
        latest = "LATEST_REQUEST " + "n" * 4000
        with patch.dict(os.environ, {"MUSE_SHIM_HISTORY_MODE": "fresh"}):
            text, _ = self.prepare(old_history() + [user(latest)])
        self.assertIn(latest, text)
        self.assertIn("Earlier local history not imported", text)
        self.assertNotIn("Earlier project objective", text)
        self.assertNotIn("HISTORICAL_TOOL_OUTPUT", text)
        self.assertNotIn("Earlier decision", text)
        self.assertNotIn("OLD_COMMAND", text)

    def test_full_preserves_legacy_replay(self):
        with patch.dict(os.environ, {"MUSE_SHIM_HISTORY_MODE": "full"}):
            text, _ = self.prepare(old_history() + [user("LATEST_REQUEST")])
        for marker in ("Earlier project objective", "OLD_COMMAND", "HISTORICAL_TOOL_OUTPUT", "Earlier decision", "LATEST_REQUEST"):
            self.assertIn(marker, text)
        self.assertNotIn("Compact earlier local context", text)

    def test_compact_exact_budget_and_recency(self):
        messages = [user("old " + "x" * 1000), assistant("old answer " + "x" * 1000),
                    user("RECENT IMPORTANT " + "界" * 300), user("ACTIVE")]
        for cap in (256, 512, 1600):
            with self.subTest(cap=cap):
                note, active = shim._history_import(messages, "compact", cap)
                self.assertLessEqual(len(note), cap)
                self.assertIn("RECENT IMPORTANT", note)
                self.assertEqual(active, [user("ACTIVE")])

    def test_active_tool_chain_kept_in_both_reduced_modes(self):
        active = [user("ACTIVE_TASK"), call("new", "LIVE_COMMAND"), result("new", "LIVE_OUTPUT")]
        for mode in ("fresh", "compact"):
            with self.subTest(mode=mode), patch.dict(os.environ, {"MUSE_SHIM_HISTORY_MODE": mode}):
                text, _ = self.prepare(old_history() + active)
                self.assertIn("ACTIVE_TASK", text)
                self.assertIn("LIVE_COMMAND", text)
                self.assertIn("[tool result for shell]\nLIVE_OUTPUT", text)
                self.assertNotIn("HISTORICAL_TOOL_OUTPUT", text)

    def test_cross_boundary_tool_dependency_uses_conservative_fallback(self):
        messages = [user("task"), call("pending", "PENDING_COMMAND"), user("update"), result("pending", "PENDING_RESULT")]
        for mode in ("fresh", "compact"):
            with self.subTest(mode=mode):
                note, active = shim._history_import(messages, mode, 256)
                self.assertEqual(note, "")
                self.assertEqual(active, messages)

    def test_no_user_boundary_preserves_tool_chain(self):
        messages = [call("pending", "command"), result("pending", "output")]
        self.assertEqual(shim._history_import(messages, "fresh", 256), ("", messages))

    def test_no_history_no_extra_note(self):
        messages = [user("hello")]
        self.assertEqual(shim._history_import(messages, "compact", 256), ("", messages))
        self.assertEqual(shim._history_import(messages, "fresh", 256), ("", messages))

    def test_recognized_followup_and_restart_stay_lean_after_compact_import(self):
        initial = old_history() + [user("new task")]
        text, plan = self.prepare(initial)
        self.assertNotIn("HISTORICAL_TOOL_OUTPUT", text)
        shim.commit_turn(plan, "confirmed", None)
        shim._context, shim._context_loaded = None, False
        text, _ = self.prepare(initial + [assistant("confirmed"), user("next")])
        self.assertEqual(text, "next")
        self.assertNotIn("HISTORICAL_TOOL_OUTPUT", shim.CONTEXT_FILE.read_text())

    def test_mode_change_does_not_replay_matching_context(self):
        initial = [user("start")]
        _, plan = self.prepare(initial)
        shim.commit_turn(plan, "ok", None)
        with patch.dict(os.environ, {"MUSE_SHIM_HISTORY_MODE": "full"}):
            text, _ = self.prepare(initial + [assistant("ok"), user("next")])
        self.assertEqual(text, "next")

    def test_config_validation_and_cap_clamping(self):
        with patch.dict(os.environ, {"MUSE_SHIM_HISTORY_MODE": " FRESH ", "MUSE_SHIM_HISTORY_CAP": "1"}):
            self.assertEqual(shim._history_mode(), "fresh")
            self.assertEqual(shim._history_cap(), 256)
        with patch.dict(os.environ, {"MUSE_SHIM_HISTORY_CAP": "90000"}):
            self.assertEqual(shim._history_cap(), 8000)
        with patch.dict(os.environ, {"MUSE_SHIM_HISTORY_MODE": "wrong", "MUSE_SHIM_HISTORY_CAP": "wrong"}):
            with self.assertRaises(ValueError):
                shim._history_mode()
            with self.assertRaises(ValueError):
                shim._history_cap()


class TestHistoryImportHTTP(ShimServerCase):
    def setUp(self):
        super().setUp()
        shim._project_threads.clear()
        shutil.rmtree(shim.MAC_STATE / "projects", ignore_errors=True)
        env = patch.dict(os.environ, {"MUSE_SHIM_HISTORY_MODE": "compact", "MUSE_SHIM_HISTORY_CAP": "1600"})
        env.start()
        self.addCleanup(env.stop)

    def test_project_switch_streaming_and_restart(self):
        sent = []
        created = []
        def create(argv, timeout):
            created.append(argv[-1])
            return {"session_id": "project-" + str(len(created))}
        def stream(thread, text, wait, on_delta):
            sent.append((thread, text))
            on_delta("ok")
            return "ok", {}
        initial = old_history() + [user("AURALIS")]
        with patch.object(shim, "_cli_json", side_effect=create), patch.object(shim, "_thread_exists", return_value=True), patch.object(shim, "cli_send_stream", side_effect=stream):
            raw = send(self.port, "auralis", initial, stream=True)
            self.assertEqual(parse_sse(raw)[-1], "[DONE]")
            shim._project_threads.clear()
            send(self.port, "auralis", initial + [assistant("ok"), user("next")], stream=True)
            send(self.port, "yutaka", [user("YUTAKA")], stream=True)
        self.assertNotIn("HISTORICAL_TOOL_OUTPUT", sent[0][1])
        self.assertIn("AURALIS", sent[0][1])
        self.assertEqual(sent[1], ("project-1", "next"))
        self.assertEqual(sent[2][0], "project-2")
        self.assertNotIn("AURALIS", sent[2][1])

    def test_failed_compact_import_retries_same_text(self):
        sent = []
        def reply(thread, text, wait):
            sent.append(text)
            if len(sent) == 1:
                raise RuntimeError("temporary failure")
            return "ok"
        messages = old_history() + [user("latest")]
        with patch.object(shim, "cli_send", side_effect=reply):
            with self.assertRaises(urllib.error.HTTPError) as err:
                send(self.port, None, messages)
            err.exception.close()
            self.assertFalse(shim.CONTEXT_FILE.exists())
            send(self.port, None, messages)
        self.assertEqual(sent[0], sent[1])
        self.assertNotIn("HISTORICAL_TOOL_OUTPUT", sent[0])

    def test_fresh_thread_recovery_keeps_active_result(self):
        sent = []
        def reply(thread, text, wait):
            sent.append((thread, text))
            if len(sent) == 1:
                raise shim.ThreadGoneError("session not found")
            return "ok"
        messages = old_history() + [user("latest"), call("live", "LIVE"), result("live", "RESULT")]
        with patch.dict(os.environ, {"MUSE_SHIM_HISTORY_MODE": "fresh"}), patch.object(shim, "cli_send", side_effect=reply), patch.object(shim, "_recreate_thread", return_value="replacement"), patch.object(shim, "_verify_thread", return_value="missing"):
            send(self.port, None, messages)
        self.assertEqual(sent[1][0], "replacement")
        self.assertIn("[tool result for shell]\nRESULT", sent[1][1])
        self.assertNotIn("HISTORICAL_TOOL_OUTPUT", sent[1][1])
        self.assertEqual(sent[1][1].count("muse-shim protocol:"), 1)
