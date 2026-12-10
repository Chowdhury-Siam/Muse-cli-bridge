"""V6 recovery regressions. All gateways are mocked; no account or network."""
import io
import json
import os
import subprocess
import unittest
import urllib.error
from contextlib import redirect_stderr
from unittest.mock import patch

from test_streaming_lean import shim, mstream, ShimServerCase, SHELL_TOOL, post, parse_sse
from test_project_routing import user, assistant


def gateway(status=404, code="not_found", message="session not found"):
    return f"gateway status={status} payload=" + repr(json.dumps({"ok": False, "error": {"code": code, "message": message}}))


class TestRecoveryProbe(unittest.TestCase):
    def test_explicit_gateway_session_error(self):
        self.assertTrue(shim._looks_not_found(gateway()))
        self.assertTrue(shim._looks_not_found("muse-cli history failed (1): " + gateway()))

    def test_broad_markers_and_other_errors_are_not_missing(self):
        for message in ("not_found", "session not found", "status=404", gateway(404, "not_found", "file not found"),
                        gateway(500), gateway(403), gateway(404, "other"), "gateway status=404 payload='not_found'",
                        "gateway status=404 payload='[]'"):
            with self.subTest(message=message):
                self.assertFalse(shim._looks_not_found(message))

    def test_empty_history_is_live_even_without_listing(self):
        result = subprocess.CompletedProcess([], 0, stdout="[]", stderr="")
        with patch.object(shim.subprocess, "run", return_value=result) as run:
            self.assertEqual(shim._probe_thread("archive"), "live")
            self.assertIn("history", run.call_args.args[0])
            self.assertNotIn("threads", run.call_args.args[0])

    def test_probe_requires_valid_history_and_explicit_error(self):
        for rc, stdout, stderr, expected in ((0, "{}", "", "unknown"), (0, "invalid", "", "unknown"),
                                              (1, "", gateway(), "missing"), (1, "", gateway(503), "unknown"),
                                              (1, "", "status=404", "unknown")):
            with self.subTest(rc=rc, stderr=stderr), patch.object(shim.subprocess, "run", return_value=subprocess.CompletedProcess([],rc,stdout,stderr)):
                self.assertEqual(shim._probe_thread("x"), expected)

    def test_probe_timeout_is_unknown(self):
        with patch.object(shim.subprocess, "run", side_effect=subprocess.TimeoutExpired("history", 20)):
            self.assertEqual(shim._probe_thread("x"), "unknown")

    def verify(self, results):
        with patch.object(shim, "_probe_thread", side_effect=results) as probe, patch.object(shim.time, "sleep") as sleep:
            return shim._verify_thread("x"), probe.call_count, [x.args[0] for x in sleep.call_args_list]

    def test_confirmed_missing_requires_two_probes(self):
        self.assertEqual(self.verify(["missing", "missing"]), ("missing", 2, [0.5]))

    def test_temporary_false_404_preserves_thread(self):
        self.assertEqual(self.verify(["missing", "live"]), ("live", 2, [0.5]))

    def test_inconsistent_probes_do_not_authorize_replacement(self):
        self.assertEqual(self.verify(["missing", "unknown", "missing"]), ("unknown", 3, [0.5, 1.0]))

    def test_unknown_startup_keeps_mapping(self):
        with patch.object(shim, "_verify_thread", return_value="unknown"):
            self.assertTrue(shim._thread_exists("existing"))

    def test_preflight_classification_is_explicit(self):
        with patch.object(mstream, "emit") as emit:
            mstream.emit_pre_send_error(TimeoutError("timeout"), "history")
            self.assertEqual(emit.call_args.args[0]["stage"], "pre-send")
            self.assertTrue(emit.call_args.args[0]["retryable"])
            class Gateway(Exception):
                status = 429
            mstream.emit_pre_send_error(Gateway("rate limit"), "history")
            self.assertFalse(emit.call_args.args[0]["retryable"])


class TestRecoveryHTTP(ShimServerCase):
    def body(self, messages=None):
        return {"messages": messages or [user("hi")], "tools": [SHELL_TOOL], "stream": True}

    def test_false_404_retries_lean_without_reprime(self):
        sent = []
        def stream(thread, text, wait, on_delta):
            sent.append((thread, text))
            if len(sent) == 2:
                raise shim.ThreadGoneError(gateway())
            return "ok", {}
        first = [user("first")]
        with patch.object(shim, "cli_send_stream", side_effect=stream), patch.object(shim, "_verify_thread", return_value="live"), patch.object(shim, "_recreate_thread") as create, patch.object(shim.time, "sleep"):
            post(self.port, self.body(first))
            post(self.port, self.body(first + [assistant("ok"), user("Hi")]))
            create.assert_not_called()
        self.assertEqual(sent[1:], [("test-thread", "Hi"), ("test-thread", "Hi")])
        self.assertEqual(json.loads(shim.CONTEXT_FILE.read_text())["thread"], "test-thread")

    def test_unknown_verification_preserves_saved_state(self):
        with patch.object(shim, "cli_send_stream", return_value=("ok", {})):
            post(self.port, self.body([user("first")]))
        prior = shim.CONTEXT_FILE.read_bytes(), shim._protocol_path().read_bytes()
        with patch.object(shim, "cli_send_stream", side_effect=shim.ThreadGoneError(gateway())) as send, patch.object(shim, "_verify_thread", return_value="unknown"), patch.object(shim, "_recreate_thread") as create:
            with self.assertRaises(urllib.error.HTTPError) as error:
                post(self.port, self.body([user("first"), assistant("ok"), user("next")]))
            self.assertEqual(error.exception.code, 502)
            error.exception.close()
            self.assertEqual(send.call_count, 1)
            create.assert_not_called()
        self.assertEqual((shim.CONTEXT_FILE.read_bytes(), shim._protocol_path().read_bytes()), prior)

    def test_transient_before_send_retries_with_same_payload(self):
        with patch.object(shim, "cli_send_stream", side_effect=[shim.PreSendError("temporary"), ("ok", {})]) as send, patch.object(shim.time, "sleep") as sleep, patch.object(shim, "_verify_thread") as verify:
            post(self.port, self.body())
            verify.assert_not_called()
        self.assertEqual(send.call_count, 2)
        self.assertEqual(send.call_args_list[0].args[:3], send.call_args_list[1].args[:3])
        sleep.assert_called_once_with(0.5)

    def test_retry_exhaustion_has_no_context_commit(self):
        with patch.object(shim, "cli_send_stream", side_effect=shim.PreSendError("temporary")) as send, patch.object(shim.time, "sleep") as sleep:
            with self.assertRaises(urllib.error.HTTPError) as error:
                post(self.port, self.body())
            error.exception.close()
            self.assertEqual(send.call_count, 3)
            self.assertEqual([x.args[0] for x in sleep.call_args_list], [0.5, 1.0])
        self.assertFalse(shim.CONTEXT_FILE.exists())
        self.assertFalse(shim._protocol_path().exists())

    def test_no_second_replacement_when_replacement_also_missing(self):
        with patch.object(shim, "cli_send_stream", side_effect=shim.ThreadGoneError(gateway())), patch.object(shim, "_verify_thread", return_value="missing"), patch.object(shim, "_recreate_thread", return_value="new") as create:
            with self.assertRaises(urllib.error.HTTPError) as error:
                post(self.port, self.body())
            error.exception.close()
            create.assert_called_once()

    def test_nonstream_reachable_does_not_retry_opaque_cli(self):
        body = self.body(); body["stream"] = False
        with patch.object(shim, "cli_send", side_effect=shim.ThreadGoneError(gateway(), retry_same=False)) as send, patch.object(shim, "_verify_thread", return_value="live"), patch.object(shim, "_recreate_thread") as create:
            with self.assertRaises(urllib.error.HTTPError) as error:
                post(self.port, body)
            error.exception.close()
            send.assert_called_once()
            create.assert_not_called()

    def test_stream_helper_marks_transient_preflight(self):
        os.environ["STUB_MODE"] = "preflight_transient"
        with self.assertRaises(shim.PreSendError):
            shim.cli_send_stream("test-thread", "hi", 2, lambda _: None)

    def test_stream_helper_unclassified_missing_is_not_retryable(self):
        os.environ["STUB_MODE"] = "unclassified_missing"
        with self.assertRaises(RuntimeError) as error:
            shim.cli_send_stream("test-thread", "hi", 2, lambda _: None)
        self.assertNotIsInstance(error.exception, shim.ThreadGoneError)

    def test_postsend_missing_does_not_probe_or_recreate(self):
        os.environ["STUB_MODE"] = "postsend_missing"
        with patch.object(shim, "_verify_thread") as verify, patch.object(shim, "_recreate_thread") as create:
            with self.assertRaises(urllib.error.HTTPError) as error:
                post(self.port, self.body())
            error.exception.close()
            verify.assert_not_called()
            create.assert_not_called()
        self.assertFalse(shim.CONTEXT_FILE.exists())

    def test_partial_stream_never_recreates_or_commits_context(self):
        os.environ["STUB_MODE"] = "partial_missing"
        with patch.object(shim, "_verify_thread") as verify, patch.object(shim, "_recreate_thread") as create:
            _, raw = post(self.port, self.body())
            self.assertIn("partial", raw)
            verify.assert_not_called()
            create.assert_not_called()
        self.assertFalse(shim.CONTEXT_FILE.exists())

    def test_recovery_logs_do_not_include_payload_content(self):
        log = io.StringIO()
        error = shim.ThreadGoneError(gateway() + " private-token-example")
        with redirect_stderr(log), patch.object(shim, "cli_send_stream", side_effect=error), patch.object(shim, "_verify_thread", return_value="unknown"):
            with self.assertRaises(urllib.error.HTTPError) as response:
                post(self.port, self.body())
            response.exception.close()
        self.assertIn("trigger=session-not-found status=404", log.getvalue())
        self.assertNotIn("private-token-example", log.getvalue())
