"""muse-ai-panel driver core: one front door to Gemini, ChatGPT, Perplexity.

Tools (project decisions, Dec 1 2026): ask_gemini, ask_chatgpt,
ask_perplexity, panel_status. There is deliberately NO panel_consult /
consensus loop — Muse carries panel rounds manually, outside this program.

Front doors on this same core:
  * CLI:    python3 panel.py status | ask <engine> "prompt" [--json]
  * MCP:    python3 panel.py serve     (stdio, newline JSON-RPC)

Debuggability: every run logs timestamped lines to stderr (with -v) and to a
log file (PANEL_LOG_FILE env, default <tempdir>/muse-ai-panel.log).
"""

import argparse
import json
import os
import sys
import tempfile
import threading
import time
from datetime import datetime

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(_HERE)
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

from driver.engines.chatgpt_engine import ChatGPTEngine  # noqa: E402
from driver.engines.gemini_engine import GeminiEngine  # noqa: E402
from driver.engines.perplexity_engine import PerplexityEngine  # noqa: E402

VERSION = "1.0.0"
ENGINES = ("gemini", "chatgpt", "perplexity")

_log_lock = threading.Lock()
_verbose = os.environ.get("PANEL_VERBOSE", "") not in ("", "0")
_log_file = os.environ.get(
    "PANEL_LOG_FILE", os.path.join(tempfile.gettempdir(), "muse-ai-panel.log")
)


def log(msg):
    line = f"{datetime.now().isoformat(timespec='seconds')} {msg}"
    with _log_lock:
        if _verbose:
            print(line, file=sys.stderr, flush=True)
        try:
            with open(_log_file, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except Exception:
            pass


def _expand(value):
    if isinstance(value, str):
        value = value.replace("{HOME}", os.path.expanduser("~"))
        return os.path.expandvars(os.path.expanduser(value))
    if isinstance(value, dict):
        return {k: _expand(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand(v) for v in value]
    return value


DEFAULT_CONFIG = {
    "gemini": {
        "enabled": True,
        "script": "{HOME}/custom-connectors/custom.gemini/bin/gemini.py",
        "model": None,
    },
    "chatgpt": {
        "enabled": True,
        "command": ["{HOME}/chatgpt-automation-mcp/.venv/bin/chatgpt-mcp"],
        "cwd": "{HOME}/chatgpt-automation-mcp",
        "cdp_url": "http://127.0.0.1:9222",
        "env": {},
    },
    "perplexity": {
        "enabled": True,
        "command": [
            "node",
            "{HOME}/perplexity-web-mcp/node_modules/perplexity-web-mcp/dist/index.js",
            "--timeout=120",
        ],
        "cwd": "{HOME}/perplexity-web-mcp",
        "env": {"DISPLAY": ":99"},
        "login_timeout_s": 25,
    },
}


def load_config():
    candidates = [
        os.environ.get("PANEL_CONFIG"),
        os.path.join(_HERE, "config.json"),
        os.path.join(os.path.expanduser("~/.config/muse-ai-panel"), "config.json"),
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            try:
                with open(path, encoding="utf-8") as fh:
                    cfg = json.load(fh)
                merged = json.loads(json.dumps(DEFAULT_CONFIG))
                for key, value in cfg.items():
                    if isinstance(value, dict) and isinstance(merged.get(key), dict):
                        merged[key].update(value)
                    else:
                        merged[key] = value
                log(f"config loaded from {path}")
                return _expand(merged)
            except Exception as exc:
                log(f"config at {path} unreadable ({exc}); trying next")
    log("no config file found; using built-in defaults")
    return _expand(json.loads(json.dumps(DEFAULT_CONFIG)))


class Panel:
    def __init__(self, config=None):
        self.config = config or load_config()
        self._engines = {}

    def _engine(self, name):
        if name not in self._engines:
            cfg = self.config.get(name, {})
            cls = {"gemini": GeminiEngine, "chatgpt": ChatGPTEngine, "perplexity": PerplexityEngine}[name]
            self._engines[name] = cls(cfg, log)
        return self._engines[name]

    def _disabled(self, name):
        return not self.config.get(name, {}).get("enabled", True)

    # -- tools -------------------------------------------------------------
    def panel_status(self):
        out = {}
        for name in ENGINES:
            if self._disabled(name):
                out[name] = {"engine": name, "state": "unavailable", "detail": "disabled in config", "elapsed_s": 0.0}
                continue
            try:
                out[name] = self._engine(name).status()
            except Exception as exc:
                out[name] = {"engine": name, "state": "error", "detail": f"status check raised: {exc}", "elapsed_s": 0.0}
            log(f"status {name}: {out[name]['state']} — {out[name]['detail']}")
        return out

    def ask_gemini(self, prompt, model=None, timeout_s=300):
        if self._disabled("gemini"):
            return {"engine": "gemini", "status": "unavailable", "answer": None, "error": "disabled in config", "elapsed_s": 0.0}
        res = self._engine("gemini").ask(prompt, model=model, timeout_s=timeout_s)
        log(f"ask gemini -> {res['status']} ({res['elapsed_s']}s)")
        return res

    def ask_chatgpt(self, prompt, new_chat=False, timeout_s=300):
        if self._disabled("chatgpt"):
            return {"engine": "chatgpt", "status": "unavailable", "answer": None, "error": "disabled in config", "elapsed_s": 0.0}
        res = self._engine("chatgpt").ask(prompt, new_chat=new_chat, timeout_s=timeout_s)
        log(f"ask chatgpt -> {res['status']} ({res['elapsed_s']}s)")
        return res

    def ask_perplexity(self, prompt, thread=None, advanced=False, timeout_s=300):
        if self._disabled("perplexity"):
            return {"engine": "perplexity", "status": "unavailable", "answer": None, "error": "disabled in config", "elapsed_s": 0.0}
        res = self._engine("perplexity").ask(prompt, thread=thread, advanced=advanced, timeout_s=timeout_s)
        log(f"ask perplexity -> {res['status']} ({res['elapsed_s']}s)")
        return res

    def close(self):
        for engine in self._engines.values():
            close = getattr(engine, "close", None)
            if close:
                try:
                    close()
                except Exception:
                    pass


# --------------------------------------------------------------------------
# MCP front door (stdio, newline-delimited JSON-RPC — same dialect the
# engine servers speak, so no third-party MCP package is needed anywhere).
# --------------------------------------------------------------------------

TOOLS = [
    {
        "name": "ask_gemini",
        "description": "Ask Google Gemini a question via the Gemini API connector. Returns the common response object {engine, status, answer, error, elapsed_s}; status is one of ok|error|refused|needs_signin|unavailable.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "The question or instruction"},
                "model": {"type": "string", "description": "Optional Gemini model name"},
                "timeout_s": {"type": "integer", "default": 300},
            },
            "required": ["prompt"],
        },
    },
    {
        "name": "ask_chatgpt",
        "description": "Ask ChatGPT via the owner's signed-in Chrome (chatgpt-automation-mcp). Requires the Chrome/CDP session to be up; reports unavailable or needs_signin honestly when it is not.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string"},
                "new_chat": {"type": "boolean", "default": False},
                "timeout_s": {"type": "integer", "default": 300},
            },
            "required": ["prompt"],
        },
    },
    {
        "name": "ask_perplexity",
        "description": "Ask Perplexity via the patched perplexity-web-mcp (signed-in web session). Pass thread (a Perplexity thread URL) to continue an existing thread. Answer includes sources and the thread URL when present.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string"},
                "thread": {"type": "string", "description": "Optional Perplexity thread URL to continue"},
                "advanced": {"type": "boolean", "default": False},
                "timeout_s": {"type": "integer", "default": 300},
            },
            "required": ["prompt"],
        },
    },
    {
        "name": "panel_status",
        "description": "Report each engine's state (ready|needs_signin|unavailable|error) with a one-line reason. Makes no AI calls except Perplexity's session check.",
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
]


def _dispatch(panel, name, args):
    if name == "ask_gemini":
        return panel.ask_gemini(args.get("prompt", ""), model=args.get("model"), timeout_s=int(args.get("timeout_s", 300)))
    if name == "ask_chatgpt":
        return panel.ask_chatgpt(args.get("prompt", ""), new_chat=bool(args.get("new_chat", False)), timeout_s=int(args.get("timeout_s", 300)))
    if name == "ask_perplexity":
        return panel.ask_perplexity(args.get("prompt", ""), thread=args.get("thread"), advanced=bool(args.get("advanced", False)), timeout_s=int(args.get("timeout_s", 300)))
    if name == "panel_status":
        return panel.panel_status()
    raise KeyError(f"unknown tool: {name}")


def serve(panel):
    log("MCP serve starting (stdio)")
    out_lock = threading.Lock()

    def send(obj):
        with out_lock:
            sys.stdout.write(json.dumps(obj) + "\n")
            sys.stdout.flush()

    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except ValueError:
            continue
        method = msg.get("method")
        mid = msg.get("id")
        if method == "initialize":
            send({"jsonrpc": "2.0", "id": mid, "result": {
                "protocolVersion": (msg.get("params") or {}).get("protocolVersion", "2024-11-05"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "muse-ai-panel", "version": VERSION},
            }})
        elif method in ("notifications/initialized", "notifications/cancelled"):
            continue
        elif method == "ping":
            send({"jsonrpc": "2.0", "id": mid, "result": {}})
        elif method == "tools/list":
            send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            params = msg.get("params") or {}
            name = params.get("name")
            args = params.get("arguments") or {}

            def run(mid=mid, name=name, args=args):
                try:
                    result = _dispatch(panel, name, args)
                    is_error = isinstance(result, dict) and result.get("status") not in (None, "ok")
                    send({"jsonrpc": "2.0", "id": mid, "result": {
                        "content": [{"type": "text", "text": json.dumps(result, indent=1)}],
                        "isError": bool(is_error),
                    }})
                except KeyError as exc:
                    send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": str(exc)}})
                except Exception as exc:
                    send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": f"{type(exc).__name__}: {exc}"}})

            threading.Thread(target=run, daemon=True).start()
        elif mid is not None:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}})
    panel.close()
    log("MCP serve exiting (stdin closed)")


# --------------------------------------------------------------------------
# CLI front door
# --------------------------------------------------------------------------

def _print_result(res, as_json):
    if as_json:
        print(json.dumps(res, indent=1))
        return
    if "state" in res:  # a status entry
        print(f"{res['engine']}: {res['state']} — {res['detail']}")
        return
    print(f"[{res['engine']}] status={res['status']} elapsed={res['elapsed_s']}s")
    if res.get("answer"):
        print(res["answer"])
    if res.get("sources"):
        print("\nSources:")
        for url in res["sources"]:
            print(f"  {url}")
    if res.get("thread"):
        print(f"\nThread: {res['thread']}")
    if res.get("error"):
        print(f"error: {res['error']}", file=sys.stderr)


def main(argv=None):
    global _verbose
    parser = argparse.ArgumentParser(prog="panel", description="muse-ai-panel: one front door to Gemini, ChatGPT, and Perplexity")
    parser.add_argument("-v", "--verbose", action="store_true", help="log to stderr as well as the log file")
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("status", help="per-engine status").add_argument("--json", action="store_true")
    ask_p = sub.add_parser("ask", help="ask one engine")
    ask_p.add_argument("engine", choices=ENGINES)
    ask_p.add_argument("prompt")
    ask_p.add_argument("--model")
    ask_p.add_argument("--thread")
    ask_p.add_argument("--advanced", action="store_true")
    ask_p.add_argument("--new-chat", action="store_true")
    ask_p.add_argument("--timeout", type=int, default=300)
    ask_p.add_argument("--json", action="store_true")
    sub.add_parser("serve", help="run the MCP server on stdio")
    sub.add_parser("version", help="print version")
    args = parser.parse_args(argv)
    if args.verbose:
        _verbose = True
    if args.cmd == "version":
        print(f"muse-ai-panel {VERSION}")
        return 0
    if not args.cmd:
        parser.print_help()
        return 2
    panel = Panel()
    try:
        if args.cmd == "serve":
            serve(panel)
            return 0
        if args.cmd == "status":
            result = panel.panel_status()
            if args.json:
                print(json.dumps(result, indent=1))
            else:
                for name in ENGINES:
                    _print_result(result[name], False)
            return 0 if all(v["state"] == "ready" for v in result.values()) else 1
        if args.cmd == "ask":
            if args.engine == "gemini":
                res = panel.ask_gemini(args.prompt, model=args.model, timeout_s=args.timeout)
            elif args.engine == "chatgpt":
                res = panel.ask_chatgpt(args.prompt, new_chat=args.new_chat, timeout_s=args.timeout)
            else:
                res = panel.ask_perplexity(args.prompt, thread=args.thread, advanced=args.advanced, timeout_s=args.timeout)
            _print_result(res, args.json)
            return 0 if res["status"] == "ok" else 1
    finally:
        panel.close()
    return 2


if __name__ == "__main__":
    sys.exit(main())
