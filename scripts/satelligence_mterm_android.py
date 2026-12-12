"""Opt-in adapter for MTerm-CLI's owner-configured Android MCP tools.

The Android profile and workspace root are supplied by trusted host code. This
module never exposes generic MCP dispatch; control requires allow_control=True.
Returned content is untrusted device data. The installed MTerm CLI remains the
authority for Android permissions, authentication and device connectivity.
"""
from __future__ import annotations

import base64
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import threading
import time

import satelligence_mterm_readonly as bridge


_STATUS = "mterm_android_status"
_OBSERVE = "mterm_android_observe"
_ACT = "mterm_android_act"
_PROTOCOL = "2025-11-25"
_SERVER_VERSION = "0.0.1-preview.1"
_MAX_TEXT = 1_048_576
_MAX_IMAGE = 8_388_608
_ACTION_ID = re.compile(r"^[a-z][a-z0-9_-]{0,47}$", re.ASCII)
_OBSERVATION_ID = re.compile(
    r"^([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[1-8][0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}|"
    r"00000000-0000-0000-0000-000000000000|ffffffff-ffff-ffff-ffff-ffffffffffff)$", re.ASCII)
_EMPTY_SCHEMA = {"type": "object", "properties": {}, "additionalProperties": False}
_ACT_SCHEMA = {"type": "object", "properties": {
    "action": {"type": "string", "pattern": _ACTION_ID.pattern},
    "observationId": {"type": "string", "format": "uuid", "pattern": _OBSERVATION_ID.pattern}},
    "required": ["action", "observationId"], "additionalProperties": False}


class AndroidMTermUnavailable(RuntimeError):
    """Sanitized local Android bridge failure."""


def _need(condition, reason):
    if not condition:
        raise bridge.ToolDenied(reason)


def _canonical_file(value):
    _need(isinstance(value, Path) and value.is_absolute(), "absolute profile path required")
    try:
        result = value.resolve(strict=True)
        _need(result == value and result.is_file(), "canonical local profile required")
        bridge._unlinked(result, single_link=True)
        return result
    except OSError:
        raise bridge.ToolDenied("local profile unavailable") from None


def _canonical_root(value):
    try:
        return bridge._canonical_dir(Path(value))
    except (OSError, TypeError, ValueError):
        raise bridge.ToolDenied("canonical local workspace required") from None


def _environment():
    # Keep only the host PATH needed to resolve the installed CLI, plus Windows
    # system root. API keys, proxies, runtime flags and app auth are not passed.
    path = os.environ.get("PATH", "")
    _need(bool(path), "local command path unavailable")
    env = {"PATH": path}
    if os.name == "nt":
        system = os.environ.get("SystemRoot", "")
        _need(bool(system) and Path(system).is_absolute(), "Windows system root unavailable")
        env.update({"SystemRoot": system, "WINDIR": system})
    return env


class _Rpc(bridge._Rpc):
    """Bounded direct stdio child, reusing the local bridge framing guards."""
    def __init__(self, command, *, timeout=20):
        self.timeout = timeout
        self.deadline = time.monotonic() + timeout
        self.cancelled = threading.Event()
        self._queue = queue.Queue(maxsize=4)
        self._overflow = threading.Event()
        self._next = 0
        try:
            self.p = subprocess.Popen(
                command, shell=False, cwd=command[command.index("--root") + 1],
                env=_environment(), stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError:
            raise bridge.ToolDenied("local MTerm CLI could not start") from None
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def call(self, method, params):
        # A session can remain open across observations. Give each RPC its own
        # bounded deadline rather than letting the initial handshake expire it.
        self.deadline = time.monotonic() + self.timeout
        return super().call(method, params)

    def finish(self):
        self.deadline = time.monotonic() + self.timeout
        return super().finish()

    def close(self):
        # On Windows a .cmd launcher can exit before its Node child. Signal EOF
        # to the actual MCP host before falling back to forced launcher cleanup.
        try:
            if self.p.poll() is None and not self.p.stdin.closed:
                self.p.stdin.close()
                self.p.wait(timeout=1)
        except (OSError, subprocess.TimeoutExpired):
            pass
        finally:
            super().close()


def _validate_catalog(rpc, allow_control):
    init = rpc.call("initialize", {"protocolVersion": _PROTOCOL, "capabilities": {},
                                  "clientInfo": {"name": "satelligence-android", "version": "0.1"}})
    _need(init.get("protocolVersion") == _PROTOCOL and
          init.get("serverInfo") == {"name": "mterm-cli", "version": _SERVER_VERSION} and
          type(init.get("capabilities")) is dict and "tools" in init["capabilities"],
          "unexpected MTerm MCP identity")
    rpc.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    listing = rpc.call("tools/list", {})
    tools = listing.get("tools")
    _need(type(tools) is list and len(tools) <= 256 and not listing.get("nextCursor"),
          "invalid Android MCP catalog")
    catalog = {}
    for item in tools:
        _need(type(item) is dict and type(item.get("name")) is str and item["name"] not in catalog,
              "invalid Android MCP tool")
        catalog[item["name"]] = item
    expected = ((_STATUS, _EMPTY_SCHEMA, True), (_OBSERVE, _EMPTY_SCHEMA, True))
    if allow_control:
        expected += ((_ACT, _ACT_SCHEMA, False),)
    for name, schema, readonly in expected:
        item = catalog.get(name)
        _need(type(item) is dict and _schema_matches(name, item.get("inputSchema"), schema),
              "Android MCP schema drift")
        hints = item.get("annotations")
        _need(type(hints) is dict and hints.get("readOnlyHint") is readonly and
              hints.get("destructiveHint") is (not readonly) and
              hints.get("openWorldHint") is True, "Android MCP annotation mismatch")
    _need(not allow_control or _ACT in catalog, "Android control tool unavailable")


def _schema_matches(name, actual, _expected):
    """Check the stable input contract while accepting Zod draft-7 details."""
    if type(actual) is not dict or actual.get("type") != "object" or actual.get("additionalProperties") is not False:
        return False
    properties = actual.get("properties")
    required = actual.get("required", [])
    if type(properties) is not dict or type(required) is not list:
        return False
    if name in (_STATUS, _OBSERVE):
        return not properties and not required
    if set(properties) != {"action", "observationId"} or set(required) != {"action", "observationId"}:
        return False
    action, observation = properties["action"], properties["observationId"]
    return (type(action) is dict and action.get("type") == "string" and
            action.get("pattern") == _ACTION_ID.pattern and
            type(observation) is dict and observation.get("type") == "string" and
            observation.get("format") == "uuid" and
            observation.get("pattern") == _OBSERVATION_ID.pattern)


def _result(native, tool):
    _need(type(native) is dict and native.get("isError") is False and
          type(native.get("structuredContent")) is dict and
          type(native.get("content")) is list and 1 <= len(native["content"]) <= 2,
          "invalid Android tool result")
    texts, images = [], []
    for block in native["content"]:
        _need(type(block) is dict, "invalid Android content block")
        if block.get("type") == "text":
            _need(set(block) == {"type", "text"} and type(block["text"]) is str and
                  len(block["text"].encode("utf-8")) <= _MAX_TEXT and not texts,
                  "invalid Android JSON text")
            texts.append(block["text"])
        elif block.get("type") == "image" and tool in (_OBSERVE, _ACT):
            _need(set(block) == {"type", "mimeType", "data"} and
                  block.get("mimeType") in ("image/png", "image/jpeg", "image/webp") and
                  type(block.get("data")) is str and len(block["data"]) <= _MAX_IMAGE * 2,
                  "invalid Android image")
            try:
                raw = base64.b64decode(block["data"], validate=True)
            except (ValueError, TypeError):
                raise bridge.ToolDenied("invalid Android image encoding") from None
            _need(len(raw) <= _MAX_IMAGE, "Android image exceeds bound")
            images.append({"mimeType": block["mimeType"], "data": block["data"]})
        else:
            raise bridge.ToolDenied("unexpected Android content block")
    _need(len(texts) == 1, "Android tool did not return JSON text")
    try:
        parsed = bridge._decode(texts[0].encode("utf-8"))
    except bridge.ToolDenied:
        raise
    _need(type(parsed) is dict and parsed == native["structuredContent"],
          "Android JSON text and structured result differ")
    return {"text": texts[0], "structuredContent": dict(parsed), "images": images}


class AndroidMTermAdapter:
    """Owner-invoked status/observation adapter with explicit control opt-in."""
    def __init__(self, root, profile, *, allow_control=False, timeout_seconds=20,
                 session_timeout_seconds=1800, max_calls=32):
        _need(type(allow_control) is bool and type(timeout_seconds) in (int, float) and
              1 <= timeout_seconds <= 30 and type(session_timeout_seconds) is int and
              1 <= session_timeout_seconds <= 1800 and type(max_calls) is int and
              1 <= max_calls <= 128, "invalid Android adapter settings")
        self.root = _canonical_root(root)
        self.profile = _canonical_file(Path(profile))
        self.allow_control = allow_control
        self.timeout = timeout_seconds
        self.session_timeout = session_timeout_seconds
        self.max_calls = max_calls
        self._rpc = None
        self._opened_at = None
        self._calls = 0
        self._lock = threading.Lock()
        self._closed = False

    def _open(self):
        cli = shutil.which("mterm-cli")
        _need(bool(cli), "mterm-cli is unavailable")
        command = [str(Path(cli).resolve()), "mcp", "--stdio", "--root", str(self.root),
                   "--android-profile", str(self.profile)]
        if self.allow_control:
            command.append("--allow-android-control")
        rpc = _Rpc(command, timeout=self.timeout)
        try:
            _validate_catalog(rpc, self.allow_control)
        except BaseException:
            rpc.close()
            raise
        self._rpc = rpc
        self._opened_at = time.monotonic()
        self._calls = 0

    def close(self):
        """Close the child once; a closed adapter cannot silently restart."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            rpc, self._rpc = self._rpc, None
            if rpc is not None:
                try:
                    rpc.finish()
                finally:
                    rpc.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()
        return False

    def _call(self, tool, args):
        with self._lock:
            try:
                _need(not self._closed, "Android adapter session is closed")
                if tool == _ACT:
                    _need(self.allow_control, "Android control is not enabled")
                if self._rpc is None:
                    self._open()
                _need(self._opened_at is not None and time.monotonic() - self._opened_at < self.session_timeout,
                      "Android adapter session expired")
                _need(self._calls < self.max_calls, "Android adapter call limit reached")
                # Never retry after dispatch. Any ambiguous MCP failure tears down
                # this client so an action cannot be replayed on a fresh session.
                self._calls += 1
                native = self._rpc.call("tools/call", {"name": tool, "arguments": args})
                return _result(native, tool)
            except (bridge.ToolDenied, OSError, ValueError, TypeError, KeyError,
                    OverflowError, RecursionError):
                rpc, self._rpc = self._rpc, None
                self._closed = True
                if rpc is not None:
                    try:
                        rpc.close()
                    except (bridge.ToolDenied, OSError, ValueError, subprocess.TimeoutExpired):
                        raise AndroidMTermUnavailable(
                            "MTerm Android operation failed, cleanup unconfirmed. "
                            "Inspect the device before trying again.") from None
                raise AndroidMTermUnavailable("MTerm Android operation failed.") from None

    def status(self):
        return self._call(_STATUS, {})

    def observe(self):
        return self._call(_OBSERVE, {})

    def act(self, action, observation_id):
        try:
            _need(self.allow_control, "Android control is not enabled")
            _need(type(action) is str and _ACTION_ID.fullmatch(action) is not None,
                  "invalid Android action")
            _need(type(observation_id) is str and _OBSERVATION_ID.fullmatch(observation_id) is not None,
                  "valid observationId UUID required")
        except (bridge.ToolDenied, ValueError, TypeError):
            raise AndroidMTermUnavailable("MTerm Android operation failed.") from None
        return self._call(_ACT, {"action": action, "observationId": observation_id})
