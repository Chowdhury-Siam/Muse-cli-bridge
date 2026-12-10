"""V4 HTTP, native attachment, parallel calls and update regression tests.
No live Muse or GitHub traffic. Git tests use temporary local repositories.
"""
import base64
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch
from test_streaming_lean import shim, mstream, ShimServerCase, post, parse_sse, reset_context, SHELL_TOOL

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/bWQAAAAASUVORK5CYII=")

def image_message(prompt="what is this?"):
    return {"role": "user", "content": [{"type": "text", "text": prompt}, {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(PNG).decode()}}]}


def tool(name):
    return {"type": "function", "function": {"name": name, "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}}

BATCH = '```muse-tool [{"tool":"read","args":{"path":"a.txt"}},{"tool":"read","args":{"path":"b.txt"}}] ```'

class TestV4HTTP(ShimServerCase):
    def setUp(self):
        super().setUp()
        shim._pending_tools.clear()
        shim._maintenance = False
        self.addCleanup(shim._pending_tools.clear)
        self.addCleanup(setattr, shim, "_maintenance", False)

    def test_native_image_nonstream_and_followup_no_resend(self):
        sent = []
        def image_send(thread, text, wait, callback, images=None):
            sent.append((text, images))
            return "a picture", {}
        with patch.dict(os.environ, {"MUSE_SHIM_IMAGES": "1"}), patch.object(shim, "cli_send_stream", side_effect=image_send), patch.object(shim, "cli_send", return_value="fine") as text_send:
            m = image_message()
            code, raw = post(self.port, {"messages": [m], "stream": False})
            self.assertEqual(json.loads(raw)["choices"][0]["message"]["content"], "a picture")
            self.assertEqual(code, 200)
            self.assertEqual(base64.b64decode(sent[0][1][0]["data_base64"]), PNG)
            self.assertNotIn("base64", sent[0][0])
            self.assertNotIn("data_base64", shim.CONTEXT_FILE.read_text())
            post(self.port, {"messages": [m, {"role": "assistant", "content": "a picture"}, {"role": "user", "content": "thanks"}]})
            text_send.assert_called_once_with("test-thread", "thanks", shim.Handler.wait)
            self.assertEqual(len(sent), 1)

    def test_native_image_streaming(self):
        def fake(thread, text, wait, callback, images=None):
            self.assertEqual(images[0]["type"], "image")
            callback("visible")
            return "visible", {}
        with patch.dict(os.environ, {"MUSE_SHIM_IMAGES": "1"}), patch.object(shim, "cli_send_stream", side_effect=fake):
            _, raw = post(self.port, {"messages": [image_message()], "stream": True})
            self.assertIn("visible", raw)
            self.assertEqual(parse_sse(raw)[-1], "[DONE]")

    def test_reject_remote_url_and_wrong_signature(self):
        with patch.dict(os.environ, {"MUSE_SHIM_IMAGES": "1"}), patch.object(shim, "cli_send_stream", side_effect=AssertionError("unexpected remote send")):
            for url in ("http://127.0.0.1/private", "file:///secret.png", "data:image/png;base64,AA=="):
                with self.assertRaises(urllib.error.HTTPError) as e:
                    post(self.port, {"messages": [{"role":"user", "content":[{"type":"image_url", "image_url":{"url":url}}]}]})
                self.assertEqual(e.exception.code, 400)
                e.exception.close()

    def test_image_compact_does_not_replay_old_attachment(self):
        with patch.dict(os.environ, {"MUSE_SHIM_IMAGES": "1", "MUSE_SHIM_HISTORY_MODE": "compact"}):
            text, plan = shim.prepare_turn("a", [image_message(), {"role":"assistant", "content":"old"}, {"role":"user", "content":"new"}], [], "t")
        self.assertNotIn("_images", plan)
        self.assertNotIn("base64", text)
        self.assertIn("new", text)

    def test_multiple_tools_nonstream_results_correlate(self):
        with patch.object(shim, "cli_send", return_value=BATCH):
            _, raw = post(self.port, {"messages":[{"role":"user", "content":"read both"}], "tools":[tool("read")]})
        message = json.loads(raw)["choices"][0]["message"]
        calls = message["tool_calls"]
        self.assertEqual(len(calls), 2)
        self.assertNotEqual(calls[0]["id"], calls[1]["id"])
        self.assertNotIn("index", calls[0])
        messages = [{"role":"user", "content":"read both"}, message] + [{"role":"tool", "tool_call_id": calls[i]["id"], "content": f"result {i}"} for i in (1,0)]
        with patch.object(shim, "cli_send", return_value="done") as sender:
            post(self.port, {"messages":messages, "tools":[tool("read")]})
            text = sender.call_args.args[1]
        self.assertIn("[tool result for read, batch call 2]\nresult 1", text)
        self.assertIn("[tool result for read, batch call 1]\nresult 0", text)
        self.assertNotIn("previously called", text)
        self.assertFalse(shim._pending_tools)

    def test_multiple_tools_streamed_with_indices(self):
        def fake(thread, text, wait, callback):
            for part in (BATCH[:6], BATCH[6:20], BATCH[20:]):
                callback(part)
            return BATCH, {}
        with patch.object(shim, "cli_send_stream", side_effect=fake):
            _, raw = post(self.port, {"messages":[{"role":"user", "content":"read both"}], "tools":[tool("read")], "stream":True})
        chunks = [json.loads(e) for e in parse_sse(raw) if e != "[DONE]"]
        calls = chunks[0]["choices"][0]["delta"]["tool_calls"]
        self.assertEqual([c["index"] for c in calls], [0,1])
        self.assertEqual(chunks[-1]["choices"][0]["finish_reason"], "tool_calls")

    def test_disallow_unsafe_and_disabled_batches(self):
        fns = shim.render_tools([tool("read"), SHELL_TOOL])
        for reply, parallel in ((BATCH, False), (BATCH.replace('"read"','"shell"'), True), (BATCH.replace('"read"','"no_such_tool"'), True)):
            with self.assertRaises(ValueError):
                shim.parse_reply(reply, fns, parallel)
        with patch.object(shim, "cli_send", return_value=BATCH):
            with self.assertRaises(urllib.error.HTTPError) as e:
                post(self.port, {"messages":[{"role":"user", "content":"read both"}], "tools":[tool("read")], "parallel_tool_calls": False})
            self.assertEqual(e.exception.code, 502)
            e.exception.close()

    def test_updater_pause_requires_key_and_idle(self):
        def control(path, key):
            req = urllib.request.Request(f"http://127.0.0.1:{self.port}/internal/update-{path}", data=b"", headers={"X-Muse-Update-Key":key})
            with urllib.request.urlopen(req, timeout=5) as response:
                return json.load(response)
        with patch.dict(os.environ, {"MUSE_SHIM_UPDATE_KEY":"test-secret", "MUSE_SHIM_UPDATE_IDLE":"30"}):
            with self.assertRaises(urllib.error.HTTPError) as e:
                control("pause", "bad-key")
            self.assertEqual(e.exception.code, 404)
            e.exception.close()
            shim._last_activity = time.monotonic() - 60
            shim._pending_tools.add((None, "default"))
            self.assertFalse(control("pause", "test-secret")["ready"])
            shim._pending_tools.clear()
            self.assertTrue(control("pause", "test-secret")["ready"])
            with self.assertRaises(urllib.error.HTTPError) as e:
                post(self.port, {"messages":[{"role":"user", "content":"hello"}]})
            self.assertEqual(e.exception.code, 503)
            e.exception.close()
            control("resume", "test-secret")
            self.assertFalse(shim._maintenance)

class TestImageFraming(unittest.TestCase):
    def test_small_image_reuses_existing_open(self):
        fake = types.SimpleNamespace(_open=lambda method, body: (method, body))
        params = {"items":[{"type":"text", "text":"look"}, {"type":"image", "data_base64":"abc"}]}
        method, raw = mstream.open_chat(fake, params)
        self.assertEqual(method, "chat.stream")
        self.assertEqual(json.loads(raw), params)

    def test_large_image_is_chunked_losslessly(self):
        class Headers(list):
            def add(self):
                value = types.SimpleNamespace(key=None, value=None)
                self.append(value)
                return value
        class Request:
            def __init__(self, **kw):
                self.__dict__.update(kw)
                self.headers = Headers()
            def CopyFrom(self, other):
                self.__dict__.update(other.__dict__)
        class Frame:
            def __init__(self, stream_id):
                self.stream_id = stream_id
                self.request = Request()
                self.body_chunk = types.SimpleNamespace(data=b"", end_body=False)
            def SerializeToString(self):
                return self
        module = types.ModuleType("muse_cli.gateway")
        module.ApplicationRequest, module.ServiceFrame = Request, Frame
        module.ROUTES, module.SERVICE_IDS = {"chat.stream":{"http":"POST", "path":"/chat/stream"}}, {"daemon":0}
        frames = []
        gw = types.SimpleNamespace(stream=7, _send_envelope=lambda service, frame: frames.append(frame))
        params = {"items":[{"type":"text", "text":"look"}, {"type":"image", "data_base64":"x"*100000}]}
        with patch.dict(sys.modules, {"muse_cli.gateway":module}):
            self.assertEqual(mstream.open_chat(gw, params), 7)
        self.assertEqual(gw.stream, 8)
        self.assertFalse(frames[0].request.end_body)
        self.assertEqual(json.loads(b"".join(f.body_chunk.data for f in frames[1:])), params)
        self.assertTrue(all(len(f.body_chunk.data) <= 16384 for f in frames[1:]))
        self.assertTrue(frames[-1].body_chunk.end_body)
        self.assertTrue(all(not f.body_chunk.end_body for f in frames[1:-1]))

spec = importlib.util.spec_from_file_location("muse_supervisor", Path(__file__).resolve().parents[1] / "harness/muse_supervisor.py")
updater = importlib.util.module_from_spec(spec)
spec.loader.exec_module(updater)

@unittest.skipUnless(shutil.which("git"), "git is required for updater integration tests")
class TestUpdater(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.source = Path(self.tmp.name)/"source"
        self.root = Path(self.tmp.name)/"checkout"
        self.source.mkdir()
        updater.git(self.source, "init", "-b", "main")
        updater.git(self.source, "config", "user.name", "test")
        updater.git(self.source, "config", "user.email", "test@example.invalid")
        (self.source/"tests").mkdir()
        self.test = self.source/"tests/test_demo.py"
        self.test.write_text("import unittest\nclass T(unittest.TestCase):\n def test_pass(self): self.assertTrue(True)\n")
        updater.git(self.source, "add", ".")
        updater.git(self.source, "commit", "-m", "initial")
        updater.git(self.source, "clone", str(self.source), str(self.root))
        self.old = updater.git(self.root, "rev-parse", "HEAD")

    def advance(self, good=True):
        self.test.write_text("import unittest\nclass T(unittest.TestCase):\n def test_pass(self): self.assertTrue("+str(good)+")\n# update\n")
        updater.git(self.source, "add", ".")
        updater.git(self.source, "commit", "-m", "update")
        return updater.git(self.source, "rev-parse", "HEAD")

    def test_candidate_tests_without_touching_live_files(self):
        new = self.advance()
        self.assertEqual(updater.candidate(self.root, str(self.source))[:2], (self.old,new))
        updater.test_candidate(self.root, new)
        self.assertEqual(updater.git(self.root, "rev-parse", "HEAD"), self.old)

    def test_failed_candidate_is_not_activated(self):
        new = self.advance(False)
        with self.assertRaises(RuntimeError):
            updater.test_candidate(self.root, new)
        self.assertEqual(updater.git(self.root, "rev-parse", "HEAD"), self.old)

    def test_reject_dirty_or_untrusted_origin(self):
        self.advance()
        with self.assertRaises(RuntimeError):
            updater.candidate(self.root, "other")
        (self.root/"tests/test_demo.py").write_text("# local changes")
        with self.assertRaises(RuntimeError):
            updater.candidate(self.root, str(self.source))

    def test_activation_defers_if_busy(self):
        self.advance()
        s = updater.Supervisor(self.root, 1, 1, str(self.source))
        with patch.object(s, "pause", return_value=False), patch.object(s, "stop_paused", side_effect=AssertionError("must not stop")):
            s.update()
        self.assertEqual(updater.git(self.root, "rev-parse", "HEAD"), self.old)

    def test_activation_rolls_back_on_failed_health(self):
        self.advance()
        s = updater.Supervisor(self.root, 1, 1, str(self.source))
        with patch.object(s, "pause", return_value=True), patch.object(s, "stop_paused"), patch.object(s, "start", side_effect=[RuntimeError("failed health"), None]) as start:
            with self.assertRaises(RuntimeError):
                s.update()
        self.assertEqual(updater.git(self.root, "rev-parse", "HEAD"), self.old)
        self.assertEqual(start.call_count, 2)

    def test_successful_fast_forward(self):
        new = self.advance()
        s = updater.Supervisor(self.root, 1, 1, str(self.source))
        with patch.object(s, "pause", return_value=True), patch.object(s, "stop_paused"), patch.object(s, "start"):
            s.update()
        self.assertEqual(updater.git(self.root, "rev-parse", "HEAD"), new)
