import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import satelligence_mterm_android as android


class FakeRpc:
    catalog = None
    response = None
    calls = []
    def __init__(self, command, **kwargs):
        self.command = command
        FakeRpc.calls.append(("start", command))
    def call(self, method, params):
        FakeRpc.calls.append((method, params))
        if method == "initialize":
            return {"protocolVersion": android._PROTOCOL,
                    "serverInfo": {"name": "mterm-cli", "version": "0.0.1-preview.1"},
                    "capabilities": {"tools": {}}}
        if method == "tools/list":
            return {"tools": FakeRpc.catalog}
        if method == "tools/call":
            return FakeRpc.response
        raise AssertionError(method)
    def send(self, value): FakeRpc.calls.append(("send", value))
    def finish(self): FakeRpc.calls.append(("finish", None))
    def close(self): FakeRpc.calls.append(("close", None))


def tool(name, args, readonly):
    return {"name": name, "inputSchema": args, "annotations": {
        "readOnlyHint": readonly, "destructiveHint": not readonly,
        "openWorldHint": not readonly}}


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
        FakeRpc.response = {"isError": False,
                            "content": [{"type": "text", "text": '{"ok":true}'}],
                            "structuredContent": {"ok": True}}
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
        self.assertEqual(self.adapter().status(), expected)
        self.assertEqual(self.adapter().observe(), expected)
        commands = [x[1] for x in FakeRpc.calls if x[0] == "start"]
        self.assertTrue(all("--allow-android-control" not in c for c in commands))
        self.assertEqual([x for x in FakeRpc.calls if x[0] == "tools/call"][-1][1]["arguments"], {})

    def test_act_requires_explicit_opt_in_and_uuid(self):
        with self.assertRaises(android.AndroidMTermUnavailable):
            self.adapter().act("tap", "0b6c7be1-6e0a-4c3b-a4c1-74c55b3a56c6")
        result = self.adapter(True).act("tap", "0b6c7be1-6e0a-4c3b-a4c1-74c55b3a56c6")
        self.assertEqual(result["structuredContent"], {"ok": True})
        command = [x[1] for x in FakeRpc.calls if x[0] == "start"][-1]
        self.assertIn("--allow-android-control", command)
        args = [x[1]["arguments"] for x in FakeRpc.calls if x[0] == "tools/call"][-1]
        self.assertEqual(args, {"action": "tap", "observationId": "0b6c7be1-6e0a-4c3b-a4c1-74c55b3a56c6"})
        for bad in ("", "tap\x00", "x" * 1025):
            with self.assertRaises(android.AndroidMTermUnavailable):
                self.adapter(True).act(bad, "0b6c7be1-6e0a-4c3b-a4c1-74c55b3a56c6")
        with self.assertRaises(android.AndroidMTermUnavailable):
            self.adapter(True).act("tap", "not-an-observation-id")

    def test_rejects_mismatched_text_and_structured_content(self):
        FakeRpc.response = {"isError": False,
                            "content": [{"type": "text", "text": '{"ok":false}'}],
                            "structuredContent": {"ok": True}}
        with self.assertRaises(android.AndroidMTermUnavailable):
            self.adapter().status()

    def test_observe_preserves_optional_image(self):
        FakeRpc.response = {"isError": False, "content": [
            {"type": "text", "text": '{"ok":true}'},
            {"type": "image", "mimeType": "image/png", "data": "aGVsbG8="}],
            "structuredContent": {"ok": True}}
        result = self.adapter().observe()
        self.assertEqual(result["structuredContent"], {"ok": True})
        self.assertEqual(result["images"][0]["mimeType"], "image/png")


if __name__ == "__main__":
    unittest.main(verbosity=2)
