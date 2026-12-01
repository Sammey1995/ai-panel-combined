"""Perplexity engine adapter: managed subprocess of the patched perplexity-web-mcp.

The server drives a VISIBLE Chromium (Cloudflare blocks headless) and keeps
its own signed-in session. Sign-in is always "Continue with Google", done by
the owner himself in that server's browser window; this adapter only detects
session state. Its `login` tool returns "Already authenticated on
Perplexity.ai." when a session exists and otherwise opens a browser window
and waits for a human — so status checks call it with a bounded timeout and
treat a timeout as "no session confirmed" (needs_signin).
"""

import os
import re
import time

from ..mcp_client import McpClient, McpError, McpTimeout
from .common import looks_like_refusal, response

ENGINE = "perplexity"
_THREAD_RE = re.compile(r"\n\nThread:\s*(\S+)\s*$")
_SOURCE_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")


class PerplexityEngine:
    def __init__(self, cfg, log):
        self.cfg = cfg
        self.log = log
        self.login_timeout = int(cfg.get("login_timeout_s", 25))
        self.client = None
        self._initialized = False

    def _expand(self, value):
        if isinstance(value, list):
            return [self._expand(v) for v in value]
        value = str(value).replace("{HOME}", os.path.expanduser("~"))
        return os.path.expandvars(os.path.expanduser(value))

    def _env(self):
        env = dict(os.environ)
        for key, value in (self.cfg.get("env") or {}).items():
            env[key] = os.path.expandvars(os.path.expanduser(str(value)))
        return env

    def _ensure_display(self):
        """The server needs a visible display (Cloudflare blocks headless).
        If the configured DISPLAY has no live X socket and Xvfb is available,
        start one — the same thing the connector's own helper does. This is a
        display server, not the browser; sign-in and browsing stay the owner's."""
        if not self.cfg.get("ensure_display", True):
            return
        display = (self.cfg.get("env") or {}).get("DISPLAY", "")
        if not display.startswith(":"):
            return
        num = display[1:].split(".")[0]
        socket_path = f"/tmp/.X11-unix/X{num}"
        if os.path.exists(socket_path):
            return
        import shutil
        import subprocess

        if not shutil.which("Xvfb"):
            self.log(f"perplexity: no X socket at {socket_path} and no Xvfb available")
            return
        self.log(f"perplexity: starting Xvfb on {display} (no live X socket found)")
        subprocess.Popen(
            ["Xvfb", display, "-screen", "0", "1440x900x24"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        time.sleep(1.5)

    def _ensure_client(self):
        if self.client is not None and self.client.alive() and self._initialized:
            return self.client
        self._ensure_display()
        if self.client is not None:
            self.client.stop()
        command = self._expand(self.cfg.get("command") or [])
        if not command:
            raise McpError("perplexity command not configured")
        self.client = McpClient(
            command,
            cwd=self._expand(self.cfg["cwd"]) if self.cfg.get("cwd") else None,
            env=self._env(),
            log=self.log,
            name="perplexity-mcp",
        )
        self.client.start()
        self.client.initialize(timeout=60)
        self._initialized = True
        return self.client

    def _drop_client(self):
        if self.client is not None:
            self.client.stop()
        self.client = None
        self._initialized = False

    def status(self):
        started = time.time()
        try:
            client = self._ensure_client()
        except Exception as exc:
            return {"engine": ENGINE, "state": "unavailable", "detail": f"server failed to start: {exc}", "elapsed_s": round(time.time() - started, 2)}
        try:
            text, result = client.call_tool("login", {}, timeout=self.login_timeout)
        except McpTimeout:
            return {
                "engine": ENGINE,
                "state": "needs_signin",
                "detail": f"login tool did not confirm a session within {self.login_timeout}s — no usable signed-in session on this machine (sign-in is the owner's manual step; the server may have opened a login window)",
                "elapsed_s": round(time.time() - started, 2),
            }
        except Exception as exc:
            self._drop_client()
            return {"engine": ENGINE, "state": "error", "detail": f"login check failed: {exc}", "elapsed_s": round(time.time() - started, 2)}
        if isinstance(result, dict) and result.get("isError"):
            return {"engine": ENGINE, "state": "error", "detail": f"login tool failed: {text[:200]}", "elapsed_s": round(time.time() - started, 2)}
        if "already authenticated" in text.lower():
            return {"engine": ENGINE, "state": "ready", "detail": "signed-in session present", "elapsed_s": round(time.time() - started, 2)}
        if "login successful" in text.lower() or "now authenticated" in text.lower():
            return {"engine": ENGINE, "state": "ready", "detail": "session authenticated during check", "elapsed_s": round(time.time() - started, 2)}
        return {"engine": ENGINE, "state": "needs_signin", "detail": f"unexpected login reply: {text[:160]}", "elapsed_s": round(time.time() - started, 2)}

    @staticmethod
    def _parse(text):
        thread = None
        match = _THREAD_RE.search(text or "")
        if match:
            thread = match.group(1)
            text = text[: match.start()]
        sources = []
        if "\n\nSources:\n" in text:
            text, _, src_block = text.partition("\n\nSources:\n")
            sources = [url for _title, url in _SOURCE_RE.findall(src_block)]
        return text.strip(), thread, sources

    def ask(self, prompt, thread=None, advanced=False, timeout_s=300):
        started = time.time()
        try:
            client = self._ensure_client()
        except Exception as exc:
            return response(ENGINE, "unavailable", error=f"server failed to start: {exc}", started=started)
        try:
            if thread:
                text, result = client.call_tool("continue_thread", {"thread_url": thread, "query": prompt}, timeout=timeout_s + 60)
            elif advanced:
                text, result = client.call_tool("search_advanced", {"query": prompt, "sources": ["web"]}, timeout=timeout_s + 60)
            else:
                text, result = client.call_tool("search", {"query": prompt}, timeout=timeout_s + 60)
        except McpTimeout:
            self._drop_client()
            return response(ENGINE, "error", error=f"Perplexity call timed out after {timeout_s}s", started=started)
        except Exception as exc:
            self._drop_client()
            low = str(exc).lower()
            if "not signed in" in low or "no follow-up composer" in low:
                return response(ENGINE, "needs_signin", error=str(exc)[:300], started=started)
            return response(ENGINE, "error", error=str(exc)[:300], started=started)
        if isinstance(result, dict) and result.get("isError"):
            low = (text or "").lower()
            if "not signed in" in low or "no follow-up composer" in low:
                return response(ENGINE, "needs_signin", error=(text or "")[:300], started=started)
            first = (text or "tool execution failed").splitlines()[0][:300]
            return response(ENGINE, "error", error=first, started=started)
        answer, out_thread, sources = self._parse(text or "")
        if not answer or answer.startswith("No answer found"):
            return response(ENGINE, "error", error="Perplexity returned no answer (its page structure may have changed, or no session)", started=started)
        status = "refused" if looks_like_refusal(answer) else "ok"
        return response(ENGINE, status, answer=answer, thread=out_thread, sources=sources, started=started)

    def close(self):
        self._drop_client()
