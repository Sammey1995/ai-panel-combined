#!/usr/bin/env python3
"""Offline tests for the muse-ai-panel driver (fake engines, no network).

Run:  python3 -m unittest discover -s driver/tests -v
or:   python3 driver/tests/test_offline.py
"""

import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, REPO)

from driver.panel import Panel  # noqa: E402

FAKE_SERVER = os.path.join(HERE, "fake_mcp_server.py")
FAKE_GEMINI = os.path.join(HERE, "fake_gemini.py")


def fake_config():
    return {
        "gemini": {"enabled": True, "script": FAKE_GEMINI, "model": None},
        "chatgpt": {
            "enabled": True,
            "command": [sys.executable, FAKE_SERVER],
            "cwd": HERE,
            "cdp_url": "http://127.0.0.1:9",  # nothing there; status must say unavailable
            "env": {},
        },
        "perplexity": {
            "enabled": True,
            "command": [sys.executable, FAKE_SERVER],
            "cwd": HERE,
            "env": {},
            "login_timeout_s": 10,
        },
    }


class PanelOfflineTests(unittest.TestCase):
    def setUp(self):
        self.panel = Panel(config=fake_config())

    def tearDown(self):
        self.panel.close()

    def test_gemini_ok(self):
        res = self.panel.ask_gemini("Reply with exactly one word: banana")
        self.assertEqual(res["status"], "ok")
        self.assertIn("banana", res["answer"])
        self.assertEqual(res["engine"], "gemini")

    def test_gemini_refused(self):
        res = self.panel.ask_gemini("BLOCKME please")
        self.assertEqual(res["status"], "refused")

    def test_gemini_quota_is_unavailable(self):
        res = self.panel.ask_gemini("RATEME please")
        self.assertEqual(res["status"], "unavailable")

    def test_gemini_missing_script(self):
        self.panel.config["gemini"]["script"] = "/nonexistent/gemini.py"
        self.panel._engines.pop("gemini", None)
        res = self.panel.ask_gemini("hi")
        self.assertEqual(res["status"], "unavailable")

    def test_perplexity_ok_parse(self):
        res = self.panel.ask_perplexity("what is a banana?")
        self.assertEqual(res["status"], "ok")
        self.assertIn("FAKE PPLX ANSWER", res["answer"])
        self.assertEqual(res["thread"], "https://www.perplexity.ai/search/fake-thread")
        self.assertEqual(len(res["sources"]), 2)

    def test_perplexity_status_ready(self):
        st = self.panel._engine("perplexity").status()
        self.assertEqual(st["state"], "ready")

    def test_chatgpt_status_unavailable_without_cdp(self):
        st = self.panel._engine("chatgpt").status()
        self.assertEqual(st["state"], "unavailable")

    def test_chatgpt_ask_unavailable_without_cdp(self):
        res = self.panel.ask_chatgpt("hi")
        self.assertEqual(res["status"], "unavailable")

    def test_panel_status_shape(self):
        st = self.panel.panel_status()
        self.assertEqual(set(st.keys()), {"gemini", "chatgpt", "perplexity"})
        self.assertEqual(st["gemini"]["state"], "ready")
        self.assertEqual(st["chatgpt"]["state"], "unavailable")
        self.assertEqual(st["perplexity"]["state"], "ready")


class PerplexityLaunchDeathTests(unittest.TestCase):
    """The non-root-user failsafe keys on one specific failure signature:
    the server's browser dying at launch. These strings are the real error
    shapes (the first is verbatim from the Galaxy S10, Dec 1 2026)."""

    def test_real_s10_signature_matches(self):
        from driver.engines.perplexity_engine import browser_launch_died
        text = "Tool 'search' execution failed: browserType.launchPersistentContext: Target page, context or browser has been closed"
        self.assertTrue(browser_launch_died(text))

    def test_sigtrap_and_exit133_match(self):
        from driver.engines.perplexity_engine import browser_launch_died
        self.assertTrue(browser_launch_died("<process did exit: exitCode=null, signal=SIGTRAP>"))
        self.assertTrue(browser_launch_died("chrome exited with exitcode=133"))

    def test_generic_failures_do_not_match(self):
        from driver.engines.perplexity_engine import browser_launch_died
        self.assertFalse(browser_launch_died("not signed in"))
        self.assertFalse(browser_launch_died("No answer found"))
        self.assertFalse(browser_launch_died("network unreachable"))
        self.assertFalse(browser_launch_died("Target page, context or browser has been closed"))  # mid-session close, not a launch death
        self.assertFalse(browser_launch_died(""))
        self.assertFalse(browser_launch_died(None))


class McpServeTests(unittest.TestCase):
    def test_serve_handshake_and_tools(self):
        env = dict(os.environ)
        env["PANEL_CONFIG"] = self._write_config()
        proc = subprocess.Popen(
            [sys.executable, os.path.join(REPO, "panel.py"), "serve"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env,
        )
        try:
            def rpc(obj):
                proc.stdin.write(json.dumps(obj) + "\n")
                proc.stdin.flush()
                return json.loads(proc.stdout.readline())

            init = rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}})
            self.assertEqual(init["result"]["serverInfo"]["name"], "muse-ai-panel")
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
            proc.stdin.flush()
            tools = rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
            names = [t["name"] for t in tools["result"]["tools"]]
            self.assertEqual(names, ["ask_gemini", "ask_chatgpt", "ask_perplexity", "panel_status"])
            self.assertNotIn("panel_consult", names)  # project decision: no consensus loop
            call = rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                        "params": {"name": "ask_gemini", "arguments": {"prompt": "banana?"}}})
            payload = json.loads(call["result"]["content"][0]["text"])
            self.assertEqual(payload["status"], "ok")
        finally:
            proc.stdin.close()
            proc.wait(timeout=10)

    def _write_config(self):
        import tempfile
        cfg = fake_config()
        fd, path = tempfile.mkstemp(suffix=".json")
        with os.fdopen(fd, "w") as fh:
            json.dump(cfg, fh)
        return path


if __name__ == "__main__":
    unittest.main(verbosity=2)
