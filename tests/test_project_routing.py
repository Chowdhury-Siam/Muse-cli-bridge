"""Tests for explicit project routing, bounded output and diagnostics."""
import json
import os
import shutil
import urllib.error
import urllib.request
from unittest.mock import patch

from test_streaming_lean import shim, ShimServerCase, SHELL_TOOL, parse_sse


def send(port, project, messages, stream=False):
    path = f"/projects/{project}/v1/chat/completions" if project else "/v1/chat/completions"
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}",
        data=json.dumps({"messages": messages, "tools": [SHELL_TOOL], "stream": stream}).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode()


def user(text):
    return {"role": "user", "content": text}


def assistant(text):
    return {"role": "assistant", "content": text}


class TestProjectRouting(ShimServerCase):
    def setUp(self):
        super().setUp()
        shim._project_threads.clear()
        shutil.rmtree(shim.MAC_STATE / "projects", ignore_errors=True)
        with shim._stats_lock:
            for key in shim._stats:
                shim._stats[key] = 0

    def create(self, argv, timeout):
        self.created.append(argv[-1])
        return {"session_id": "thread-" + str(len(self.created))}

    def test_projects_isolate_history_and_survive_restart(self):
        self.created = []
        sent = []
        def reply(thread, text, wait):
            sent.append((thread, text))
            return "ok"
        with patch.object(shim, "_cli_json", side_effect=self.create), patch.object(shim, "_thread_exists", return_value=True), patch.object(shim, "cli_send", side_effect=reply):
            send(self.port, "Auralis", [user("A first")])
            send(self.port, "Yutaka", [user("B first")])
            send(self.port, None, [user("default first")])
            shim._project_threads.clear()  # simulate restart, disk is retained
            send(self.port, "Auralis", [user("A first"), assistant("ok"), user("A second")])
            send(self.port, "Yutaka", [user("B first"), assistant("ok"), user("B second")])
        self.assertEqual(len(self.created), 2)
        self.assertEqual(sent[3], ("thread-1", "A second"))
        self.assertEqual(sent[4], ("thread-2", "B second"))
        self.assertEqual(sent[2][0], "test-thread")
        self.assertNotIn("A first", sent[1][1])
        self.assertNotIn("B first", sent[0][1])

    def test_deleted_project_thread_recreates_only_that_project(self):
        self.created = []
        sent = []
        def reply(thread, text, wait):
            sent.append((thread, text))
            if len(sent) == 3:
                raise shim.ThreadGoneError("session not found")
            return "ok"
        with patch.object(shim, "_cli_json", side_effect=self.create), patch.object(shim, "_thread_exists", return_value=True), patch.object(shim, "_verify_thread", return_value="missing"), patch.object(shim, "cli_send", side_effect=reply):
            send(self.port, "A", [user("first")])
            send(self.port, "B", [user("other")])
            send(self.port, "A", [user("first"), assistant("ok"), user("second")])
            send(self.port, "B", [user("other"), assistant("ok"), user("next")])
        self.assertEqual(len(self.created), 3)
        self.assertEqual(sent[3][0], "thread-3")
        self.assertIn("first", sent[3][1])
        self.assertEqual(sent[4], ("thread-2", "next"))

    def test_streaming_project_keeps_context(self):
        self.created = []
        sent = []
        def stream(thread, text, wait, on_delta):
            sent.append((thread, text))
            on_delta("ok")
            return "ok", {}
        with patch.object(shim, "_cli_json", side_effect=self.create), patch.object(shim, "cli_send_stream", side_effect=stream):
            raw = send(self.port, "A", [user("first")], stream=True)
            self.assertEqual(parse_sse(raw)[-1], "[DONE]")
            send(self.port, "A", [user("first"), assistant("ok"), user("next")], stream=True)
        self.assertEqual(sent[1], ("thread-1", "next"))

    def test_model_listing_does_not_create_a_project(self):
        with patch.object(shim, "_cli_json", side_effect=AssertionError("unexpected remote request")):
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/projects/new/v1/models") as r:
                self.assertEqual(json.load(r)["data"][0]["id"], "muse-personal")
        self.assertFalse(shim._project_dir("new").exists())

    def test_project_path_validation(self):
        for slug in ("..", "a/b", "", "a" * 65, "a b"):
            with self.assertRaises(ValueError):
                shim._project_dir(slug)
        self.assertNotEqual(shim._project_dir("A"), shim._project_dir("a"))
        with self.assertRaises(urllib.error.HTTPError) as err:
            send(self.port, "bad%2Fname", [user("hello")])
        self.assertEqual(err.exception.code, 404)
        err.exception.close()

    def test_shell_output_keeps_tail_and_respects_configurable_cap(self):
        text = "A" * 5000 + "B" * 5000 + "\nExit code: 1"
        with patch.dict(os.environ, {"MUSE_SHIM_SHELL_CAP": "2000"}):
            rendered = shim.render_message({"role": "tool", "name": "shell", "content": text})
            self.assertLess(len(rendered), 2200)
            self.assertIn("Exit code: 1", rendered)
            self.assertIn("omitted", rendered)
            self.assertIn("A" * 1500, rendered)
            self.assertIn("[truncated", shim.render_message({"role": "tool", "name": "read", "content": text}))
        content = "\n  x\n\n  y\n"
        self.assertTrue(shim.render_message({"role": "tool", "name": "shell", "content": content}).endswith(content))

    def test_stats_count_attempts_and_replies_without_fake_billing(self):
        sent = []
        def reply(thread, text, wait):
            sent.append(text)
            if len(sent) == 1:
                raise RuntimeError("temporary failure")
            return "ok"
        with patch.object(shim, "cli_send", side_effect=reply):
            with self.assertRaises(urllib.error.HTTPError) as err:
                send(self.port, None, [user("hi")])
            err.exception.close()
            send(self.port, None, [user("hi")])
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/v1/stats") as r:
            stats = json.load(r)
        self.assertEqual(stats["attempts"], 2)
        self.assertEqual(stats["completed"], 1)
        self.assertEqual(stats["input_bytes"], sum(len(x.encode()) for x in sent))
        self.assertEqual(stats["reply_bytes"], 2)
        self.assertIsNone(stats["actual_token_usage"])

    def test_image_blocks_are_rejected_before_remote_send(self):
        with patch.object(shim, "cli_send", side_effect=AssertionError("must not send")):
            with self.assertRaises(urllib.error.HTTPError) as err:
                send(self.port, None, [{"role": "user", "content": [{"type": "text", "text": "see image"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}]}])
            self.assertEqual(err.exception.code, 400)
            self.assertIn("text input only", err.exception.read().decode())
            err.exception.close()
