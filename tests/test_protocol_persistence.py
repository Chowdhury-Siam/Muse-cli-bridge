"""V5 persistent catalog regressions: isolated local state, no live Muse."""
import copy
import io
import json
import shutil
import unittest
import urllib.error
from contextlib import redirect_stderr
from unittest.mock import patch

from test_streaming_lean import shim, reset_context, ShimServerCase, SHELL_TOOL, post
from test_context_management import user, assistant
from test_project_routing import send


def tool(name, description="Inspect source", **props):
    return {"name": name, "description": description,
            "args_schema": {"type": "object", "properties": props or {"path": {"type": "string"}},
                            "required": ["path"]}}


class TestProtocolPersistence(unittest.TestCase):
    def setUp(self):
        reset_context()
        self.addCleanup(reset_context)
        shutil.rmtree(shim.MAC_STATE / "projects", ignore_errors=True)
        self.fns = [tool("read"), tool("grep", "Search code"), tool("glob", "Find paths")]

    def turn(self, messages, fns=None, key="default", thread="remote-1", **kwargs):
        text, plan = shim.prepare_turn(key, messages, self.fns if fns is None else fns, thread, **kwargs)
        shim.commit_turn(plan, "ok", None, kwargs.get("project"))
        return text

    def test_new_chat_same_thread_does_not_reprime(self):
        first = self.turn([user("old task")])
        text = self.turn([{"role":"system", "content":"new harness system"}, user("Hi")], key="new-chat")
        self.assertIn("muse-shim protocol:", first)
        self.assertIn(shim.RESET_NOTE, text)
        self.assertNotIn("muse-shim protocol:", text)
        self.assertNotIn("old task", text)
        self.assertNotIn("- read(", text)
        self.assertNotIn("omitted by muse-shim", text)
        self.assertLess(len(text), 160)

    def test_new_chat_after_restart_does_not_reprime(self):
        self.turn([user("old task")])
        shim._context, shim._context_loaded = None, False
        shim._thread_origin = "stored"
        text = self.turn([user("new task")], key="new")
        self.assertNotIn("muse-shim protocol:", text)
        self.assertIn("new task", text)
        self.assertNotIn("old task", text)

    def test_new_chat_without_session_header_after_restart(self):
        self.turn([user("old task")])
        shim._context, shim._context_loaded = None, False
        shim._thread_origin = "stored"
        with redirect_stderr(io.StringIO()) as log:
            text = self.turn([user("new task")])
        self.assertNotIn("muse-shim protocol:", text)
        self.assertIn(shim.RESET_NOTE, text)
        self.assertIn("context=reset:transcript-mismatch", log.getvalue())

    def test_lost_transcript_does_not_lose_protocol(self):
        self.turn([user("first")])
        shim.CONTEXT_FILE.write_text("broken", encoding="utf-8")
        shim._context, shim._context_loaded = None, False
        with redirect_stderr(io.StringIO()) as log:
            text = self.turn([user("Hi")])
        self.assertIn("protocol=reused protocol_bytes=0", log.getvalue())
        self.assertNotIn("muse-shim protocol:", text)

    def test_tool_order_whitespace_and_schema_metadata_do_not_reprime(self):
        tools = [tool("read", "Inspect source code", path={"type":"string", "enum":["a", "b"]}, limit={"type":"integer"}), tool("grep")]
        self.turn([user("one")], tools)
        reordered = copy.deepcopy(tools[::-1])
        reordered[1]["description"] = " Inspect   source\ncode "
        schema = reordered[1]["args_schema"]
        schema["properties"] = dict(reversed(list(schema["properties"].items())))
        schema["properties"]["path"]["enum"] = ["b", "a"]
        schema["properties"]["path"]["description"] = "ignored nested metadata"
        self.assertEqual(self.turn([user("one"), assistant("ok"), user("two")], reordered), "two")

    def test_changed_definition_sends_only_changed_line(self):
        self.turn([user("one")])
        changed = [tool("read", "New purpose"), self.fns[1], self.fns[2]]
        text = self.turn([user("one"), assistant("ok"), user("two")], changed)
        self.assertIn("Tool protocol update", text)
        self.assertIn("New purpose", text)
        self.assertNotIn("- grep(", text)
        self.assertNotIn("- glob(", text)
        self.assertNotIn("muse-shim protocol:", text)
        self.assertEqual(self.turn([user("one"), assistant("ok"), user("two"), assistant("ok"), user("three")], changed), "three")

    def test_removed_tool_is_excluded_from_allowed_catalog_and_readd_is_sent(self):
        self.turn([user("first")])
        text = self.turn([user("second")], self.fns[:2], key="other")
        self.assertIn("only these tools are now available: grep, read.", text)
        self.assertNotIn("glob", text)
        text = self.turn([user("third")], key="third")
        self.assertIn("- glob(", text)
        self.assertNotIn("- read(", text)

    def test_parallel_policy_change_is_small_but_explicit(self):
        self.turn([user("one")])
        text = self.turn([user("two")], parallel=False, key="new")
        self.assertIn("no batches", text)
        self.assertNotIn("- read(", text)
        text = self.turn([user("three")], key="newer")
        self.assertIn("JSON array", text)
        self.assertNotIn("- read(", text)

    def test_suspend_then_resume_tools_without_reprime(self):
        self.turn([user("one")])
        text = self.turn([user("two")], [], key="no-tools")
        self.assertIn("no tools available", text)
        text = self.turn([user("three")], key="tools-again")
        self.assertIn("only these tools", text)
        self.assertNotIn("- read(", text)
        self.assertNotIn("muse-shim protocol:", text)

    def test_replaced_thread_reprime_even_with_identical_catalog(self):
        self.turn([user("one")])
        text = self.turn([user("two")], thread="remote-2")
        self.assertIn("muse-shim protocol:", text)
        self.assertIn("- read(", text)
        self.assertEqual(json.loads(shim._protocol_path().read_text())["thread"], "remote-2")

    def test_corrupt_protocol_does_not_reuse_or_migrate(self):
        self.turn([user("one")])
        shim._protocol_path().write_text("broken", encoding="utf-8")
        text = self.turn([user("one"), assistant("ok"), user("two")])
        self.assertIn("muse-shim protocol:", text)
        self.assertNotIn("[user] one", text)

    def test_exact_v4_migration_reuses_existing_grammar(self):
        initial = [user("first")]
        # Construct the real legacy record shape without V5 protocol state.
        hashes = [shim._message_fingerprint(initial[0])]
        shim._write_context({"version":1,"thread":"remote-1","key":shim._digest("default"),
            "count":1,"prefix":shim._digest(hashes),"tail":hashes,
            "reply":shim._message_fingerprint(assistant("ok")),
            "tools":shim._digest(shim._legacy_prime_text(sorted(self.fns,key=lambda fn:fn["name"])))})
        with redirect_stderr(io.StringIO()) as log:
            text = self.turn(initial + [assistant("ok"), user("next")])
        self.assertEqual(text, "next")
        self.assertIn("protocol=migrated-v4", log.getvalue())
        self.assertTrue(shim._protocol_path().exists())

    def test_rollback_then_upgrade_does_not_use_stale_v5_catalog(self):
        self.turn([user("first")])
        changed = [tool("read", "changed after rollback")]
        current = dict(shim._load_context())
        current.pop("protocol_revision")
        current["tools"] = shim._digest(shim._legacy_prime_text(changed))
        shim._write_context(current)
        text = self.turn([user("new")], self.fns, key="new")
        self.assertIn("muse-shim protocol:", text)

    def test_failed_protocol_change_not_committed(self):
        self.turn([user("one")])
        before = shim._protocol_path().read_bytes()
        changed = [tool("read", "changed")]
        text, _ = shim.prepare_turn("default", [user("two")], changed, "remote-1")
        self.assertEqual(shim._protocol_path().read_bytes(), before)
        self.assertEqual(shim.prepare_turn("default", [user("two")], changed, "remote-1")[0], text)

    def test_project_catalogs_isolated_and_private(self):
        a = self.turn([user("private text A")], project="A")
        b = self.turn([user("private text B")], project="B")
        self.assertIn("muse-shim protocol:", a)
        self.assertIn("muse-shim protocol:", b)
        self.assertNotEqual(shim._protocol_path("A"), shim._protocol_path("B"))
        self.assertNotIn("Inspect source", shim._protocol_path("A").read_text())
        self.assertNotIn("private text", shim._protocol_path("A").read_text())
        self.assertNotIn("muse-shim protocol:", self.turn([user("new")], project="A", key="new"))

    def test_project_lost_transcript_resets_task_but_not_catalog(self):
        self.turn([user("old")], project="A")
        (shim._project_dir("A") / "context-v1.json").unlink()
        text = self.turn([user("new")], project="A")
        self.assertIn(shim.RESET_NOTE, text)
        self.assertNotIn("muse-shim protocol:", text)
        self.assertNotIn("- read(", text)

    def test_first_protocol_smaller_without_losing_tool_arguments(self):
        old = shim._legacy_prime_text(self.fns)
        new = shim.prime_text(self.fns)
        self.assertLess(len(new), len(old))
        self.assertIn("muse-tool", new)
        for fn in self.fns:
            self.assertIn(shim.compact_tool_line(fn), new)


class TestProtocolHTTP(ShimServerCase):
    def test_streaming_restart_and_new_chat_no_reprime(self):
        sent = []
        def stream(thread, text, wait, on_delta):
            sent.append(text)
            on_delta("ok")
            return "ok", {}
        with patch.object(shim, "cli_send_stream", side_effect=stream):
            post(self.port, {"messages":[user("first")], "tools":[SHELL_TOOL], "stream":True})
            shim._context, shim._context_loaded = None, False
            post(self.port, {"messages":[user("new chat")], "tools":[SHELL_TOOL], "stream":True}, {"X-Muse-Session":"new"})
        self.assertIn("muse-shim protocol:", sent[0])
        self.assertNotIn("muse-shim protocol:", sent[1])
        self.assertIn("new chat", sent[1])

    def test_failed_initial_prime_leaves_no_protocol_file(self):
        with patch.object(shim, "cli_send", side_effect=RuntimeError("test failure")):
            with self.assertRaises(urllib.error.HTTPError) as err:
                post(self.port, {"messages":[user("hello")], "tools":[SHELL_TOOL]})
            err.exception.close()
        self.assertFalse(shim._protocol_path().exists())
