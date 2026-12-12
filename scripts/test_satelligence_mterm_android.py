import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import satelligence_mterm_android as android


class FakeRpc:
    catalog = None
    responses = {}
    calls = []
    fail_tool = False
    def __init__(self, command, **kwargs):
        self.command = command
        FakeRpc.calls.append(("start", command))
    def call(self, method, params):
        FakeRpc.calls.append((method, params))
        if method == "tools/call" and FakeRpc.fail_tool:
            raise android.bridge.ToolDenied("synthetic ambiguous dispatch")
        if method == "initialize":
            return {"protocolVersion": android._PROTOCOL,
                    "serverInfo": {"name": "mterm-cli", "version": android._SERVER_VERSION},
                    "capabilities": {"tools": {}}}
        if method == "tools/list":
            return {"tools": FakeRpc.catalog}
        if method == "tools/call":
            return FakeRpc.responses[params["name"]]
        raise AssertionError(method)
    def send(self, value): FakeRpc.calls.append(("send", value))
    def finish(self): FakeRpc.calls.append(("finish", None))
    def close(self): FakeRpc.calls.append(("close", None))


def tool(name, args, readonly):
    return {"name": name, "inputSchema": args, "annotations": {
        "readOnlyHint": readonly, "destructiveHint": not readonly,
        "openWorldHint": True}}


class AndroidMTermTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.profile = self.root / "android.json"
        self.profile.write_text("{}", encoding="utf-8")
        FakeRpc.calls = []
        FakeRpc.catalog = [tool(android._STATUS, android._EMPTY_SCHEMA, True),
                           tool(android._OBSERVE, android._EMPTY_SCHEMA, True),
                           tool(android._ACT, android._ACT_SCHEMA, False)]
        FakeRpc.responses = {_name: {"isError": False,
                            "content": [{"type": "text", "text": '{"ok":true}'}],
                            "structuredContent": {"ok": True}}
                            for _name in (android._STATUS, android._OBSERVE, android._ACT)}
        FakeRpc.fail_tool = False
        self.patch = patch.object(android, "_Rpc", FakeRpc)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.which = patch.object(android.shutil, "which", return_value="C:/fake/mterm-cli")
        self.which.start()
        self.addCleanup(self.which.stop)

    def adapter(self, allow=False):
        return android.AndroidMTermAdapter(self.root, self.profile, allow_control=allow)

    def test_read_only_calls_never_add_control_flag_and_validate_json(self):
        expected = {"text": '{"ok":true}', "structuredContent": {"ok": True}, "images": []}
        adapter = self.adapter()
        self.assertEqual(adapter.status(), expected)
        self.assertEqual(adapter.observe(), expected)
        commands = [x[1] for x in FakeRpc.calls if x[0] == "start"]
        self.assertTrue(all("--allow-android-control" not in c for c in commands))
        self.assertEqual([x for x in FakeRpc.calls if x[0] == "tools/call"][-1][1]["arguments"], {})
        self.assertEqual(len(commands), 1)
        adapter.close()

    def test_act_requires_explicit_opt_in_and_uuid(self):
        with self.assertRaises(android.AndroidMTermUnavailable):
            self.adapter().act("tap", "0b6c7be1-6e0a-4c3b-a4c1-74c55b3a56c6")
        result = self.adapter(True).act("tap", "0b6c7be1-6e0a-4c3b-a4c1-74c55b3a56c6")
        self.assertEqual(result["structuredContent"], {"ok": True})
        command = [x[1] for x in FakeRpc.calls if x[0] == "start"][-1]
        self.assertIn("--allow-android-control", command)
        args = [x[1]["arguments"] for x in FakeRpc.calls if x[0] == "tools/call"][-1]
        self.assertEqual(args, {"action": "tap", "observationId": "0b6c7be1-6e0a-4c3b-a4c1-74c55b3a56c6"})
        self.assertEqual(len([x for x in FakeRpc.calls if x[0] == "start"]), 1)
        for bad in ("", "tap\x00", "x" * 1025):
            with self.assertRaises(android.AndroidMTermUnavailable):
                self.adapter(True).act(bad, "0b6c7be1-6e0a-4c3b-a4c1-74c55b3a56c6")
        with self.assertRaises(android.AndroidMTermUnavailable):
            self.adapter(True).act("tap", "not-an-observation-id")

    def test_rejects_mismatched_text_and_structured_content(self):
        FakeRpc.responses[android._STATUS] = {"isError": False,
                            "content": [{"type": "text", "text": '{"ok":false}'}],
                            "structuredContent": {"ok": True}}
        with self.assertRaises(android.AndroidMTermUnavailable):
            self.adapter().status()

    def test_observe_preserves_optional_image(self):
        FakeRpc.responses[android._OBSERVE] = {"isError": False, "content": [
            {"type": "text", "text": '{"ok":true}'},
            {"type": "image", "mimeType": "image/png", "data": "aGVsbG8="}],
            "structuredContent": {"ok": True}}
        result = self.adapter().observe()
        self.assertEqual(result["structuredContent"], {"ok": True})
        self.assertEqual(result["images"][0]["mimeType"], "image/png")

    def test_observation_id_is_carried_to_action_and_action_image_is_preserved(self):
        observation_id = "0b6c7be1-6e0a-4c3b-a4c1-74c55b3a56c6"
        observed_data = {"screen": "menu", "observationId": observation_id, "available": ["tap"]}
        FakeRpc.responses[android._OBSERVE] = {"isError": False,
            "content": [{"type": "text", "text": json.dumps(observed_data)}],
            "structuredContent": observed_data}
        action_data = {"screen": "game", "verified": True}
        FakeRpc.responses[android._ACT] = {"isError": False, "content": [
            {"type": "text", "text": json.dumps(action_data)},
            {"type": "image", "mimeType": "image/png", "data": "aGVsbG8="}],
            "structuredContent": action_data}
        adapter = self.adapter(True)
        observed = adapter.observe()["structuredContent"]
        result = adapter.act("tap", observed["observationId"])
        self.assertEqual(result["structuredContent"], action_data)
        self.assertEqual(result["images"][0]["mimeType"], "image/png")
        calls = [value for name, value in FakeRpc.calls if name == "tools/call"]
        self.assertEqual(calls[-1]["arguments"], {"action": "tap", "observationId": observation_id})
        self.assertEqual(len([x for x in FakeRpc.calls if x[0] == "start"]), 1)
        adapter.close()

    def test_missing_invalid_observation_id_and_closed_session_fail(self):
        adapter = self.adapter(True)
        with self.assertRaises(android.AndroidMTermUnavailable):
            adapter.act("tap", None)
        with self.assertRaises(android.AndroidMTermUnavailable):
            adapter.act("tap", "invalid")
        self.assertEqual(len([x for x in FakeRpc.calls if x[0] == "tools/call"]), 0)
        adapter.close()
        with self.assertRaises(android.AndroidMTermUnavailable):
            adapter.status()

    def test_ambiguous_failure_is_not_replayed_on_a_new_child(self):
        adapter = self.adapter()
        FakeRpc.fail_tool = True
        with self.assertRaises(android.AndroidMTermUnavailable):
            adapter.observe()
        FakeRpc.fail_tool = False
        with self.assertRaises(android.AndroidMTermUnavailable):
            adapter.observe()
        self.assertEqual(len([x for x in FakeRpc.calls if x[0] == "start"]), 1)
        self.assertEqual(len([x for x in FakeRpc.calls if x[0] == "tools/call"]), 1)

    def test_cleanup_failure_after_uncertain_action_is_bounded_and_not_replayed(self):
        adapter = self.adapter(True)
        FakeRpc.fail_tool = True
        with patch.object(FakeRpc, "close", side_effect=android.bridge.ToolDenied("private diagnostic")):
            with self.assertRaisesRegex(android.AndroidMTermUnavailable, "cleanup unconfirmed") as raised:
                adapter.act("tap", "0b6c7be1-6e0a-4c3b-a4c1-74c55b3a56c6")
        self.assertNotIn("private", str(raised.exception))
        with self.assertRaises(android.AndroidMTermUnavailable):
            adapter.status()
        self.assertEqual(sum(name == "tools/call" for name, _ in FakeRpc.calls), 1)

    def test_rpc_signals_eof_before_forcing_cleanup(self):
        self.patch.stop()
        from unittest.mock import Mock
        rpc = android._Rpc.__new__(android._Rpc)
        rpc.p = Mock()
        rpc.p.stdin.closed = False
        rpc.p.poll.return_value = None
        with patch.object(android.bridge._Rpc, "close") as cleanup:
            rpc.close()
        rpc.p.stdin.close.assert_called_once_with()
        rpc.p.wait.assert_called_once_with(timeout=1)
        cleanup.assert_called_once_with()

    def test_context_manager_closes_the_shared_session(self):
        with self.adapter() as adapter:
            adapter.status()
        self.assertEqual(len([x for x in FakeRpc.calls if x[0] == "finish"]), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
