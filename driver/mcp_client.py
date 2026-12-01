"""Minimal MCP stdio client (newline-delimited JSON-RPC 2.0).

Used by the muse-ai-panel driver to talk to the ChatGPT and Perplexity MCP
servers, which it starts as managed subprocesses. No third-party packages:
this must run anywhere Python 3 runs (Linux, Windows, Termux/proot).
"""

import json
import subprocess
import sys
import threading
import time


class McpError(Exception):
    pass


class McpTimeout(McpError):
    pass


class McpClient:
    def __init__(self, command, cwd=None, env=None, log=None, name="mcp"):
        self.command = command
        self.cwd = cwd
        self.env = env
        self.log = log or (lambda msg: None)
        self.name = name
        self.proc = None
        self._next_id = 1
        self._pending = {}
        self._lock = threading.Lock()
        self._reader = None
        self._stderr_thread = None

    # -- lifecycle ---------------------------------------------------------
    def start(self):
        if self.proc and self.proc.poll() is None:
            return
        self.log(f"[{self.name}] starting: {' '.join(self.command)}")
        self.proc = subprocess.Popen(
            self.command,
            cwd=self.cwd,
            env=self.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()
        self._stderr_thread = threading.Thread(target=self._stderr_loop, daemon=True)
        self._stderr_thread.start()

    def stop(self):
        proc, self.proc = self.proc, None
        if not proc:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
        except Exception:
            pass
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            try:
                if stream:
                    stream.close()
            except Exception:
                pass
        with self._lock:
            pending, self._pending = self._pending, {}
        for entry in pending.values():
            entry["error"] = McpError("server stopped")
            entry["event"].set()

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    # -- plumbing ----------------------------------------------------------
    def _stderr_loop(self):
        try:
            for line in self.proc.stderr:
                self.log(f"[{self.name} stderr] {line.rstrip()}")
        except Exception:
            pass

    def _read_loop(self):
        try:
            for line in self.proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    self.log(f"[{self.name}] non-JSON stdout line ignored: {line[:120]}")
                    continue
                mid = msg.get("id")
                if mid is None:
                    continue
                with self._lock:
                    entry = self._pending.pop(mid, None)
                if entry is None:
                    continue
                if "error" in msg:
                    entry["error"] = McpError(json.dumps(msg["error"])[:500])
                else:
                    entry["result"] = msg.get("result")
                entry["event"].set()
        except Exception:
            pass
        # stdout closed: fail everything still pending
        with self._lock:
            pending, self._pending = self._pending, {}
        for entry in pending.values():
            entry["error"] = McpError("server closed stdout")
            entry["event"].set()

    def _send(self, obj):
        if not self.alive():
            raise McpError(f"{self.name} server is not running")
        self.proc.stdin.write(json.dumps(obj) + "\n")
        self.proc.stdin.flush()

    def request(self, method, params=None, timeout=120):
        self.start()
        with self._lock:
            rid = self._next_id
            self._next_id += 1
            entry = {"event": threading.Event(), "result": None, "error": None}
            self._pending[rid] = entry
        try:
            self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})
        except Exception as exc:
            with self._lock:
                self._pending.pop(rid, None)
            raise McpError(f"send failed: {exc}") from exc
        if not entry["event"].wait(timeout):
            with self._lock:
                self._pending.pop(rid, None)
            raise McpTimeout(f"timeout after {timeout}s waiting for {method}")
        if entry["error"] is not None:
            raise entry["error"]
        return entry["result"]

    def notify(self, method, params=None):
        try:
            self._send({"jsonrpc": "2.0", "method": method, "params": params or {}})
        except Exception:
            pass

    def initialize(self, timeout=60):
        result = self.request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "muse-ai-panel", "version": "1.0.0"},
            },
            timeout=timeout,
        )
        self.notify("notifications/initialized")
        return result

    def call_tool(self, tool, arguments, timeout=300):
        result = self.request(
            "tools/call", {"name": tool, "arguments": arguments}, timeout=timeout
        )
        return tool_text(result), result


def tool_text(result):
    """Extract the concatenated text content from an MCP tools/call result."""
    if not isinstance(result, dict):
        return "" if result is None else str(result)
    content = result.get("content")
    if not isinstance(content, list):
        return json.dumps(result)
    parts = []
    for item in content:
        if isinstance(item, dict) and item.get("type") == "text":
            parts.append(item.get("text", ""))
    return "\n".join(parts)


def wait_until(predicate, timeout_s, interval=0.25):
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()
