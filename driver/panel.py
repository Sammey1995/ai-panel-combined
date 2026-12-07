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

from driver.credentials import CredentialsError, load_credentials  # noqa: E402
from driver.engines.chatgpt_engine import ChatGPTEngine  # noqa: E402
from driver.engines.gemini_browser_engine import GeminiBrowserEngine  # noqa: E402
from driver.engines.gemini_engine import GeminiEngine, is_auth_failure  # noqa: E402
from driver.engines.perplexity_engine import PerplexityEngine  # noqa: E402

VERSION = "1.1.0"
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
            # Logging is diagnostic only: a log file that cannot be
            # written (read-only tempdir, odd permissions on a locked-
            # down install) must never take down the panel call it was
            # merely describing.
            pass


def _expand(value):
    # Config files are shared verbatim across machines and users, so
    # paths are written with the portable "{HOME}" token (expanded
    # first, below) instead of a literal home directory; expanduser /
    # expandvars then handle any "~" or $VAR forms written by hand.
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
        # Browser-route settings (used when credentials.conf's GeminiUseAPI
        # is false, or as the automatic fallback when the API fails to
        # authenticate). The route switch itself lives in credentials.conf,
        # NOT here — see driver/credentials.py.
        "browser": {
            "profile_dir": "{HOME}/.config/muse-ai-panel/gemini-profile",
            "headless": False,
            "env": {"DISPLAY": ":99"},
            "login_timeout_s": 120,
        },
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
                # JSON round-trip = a deep copy: merging a user config
                # must never mutate the module-level DEFAULT_CONFIG,
                # or one Panel's config would leak into every later
                # Panel in the same process (the MCP server is long-
                # lived and builds Panels repeatedly).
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
        self._credentials = None
        self._credentials_error = None

    def _engine(self, name):
        # Engines are built lazily, on first use: constructing one can
        # spawn subprocesses or a browser, so asking about one engine
        # must never pay the startup cost — or the failure modes — of
        # the others.
        if name not in self._engines:
            cfg = self.config.get(name, {})
            cls = {
                "gemini": GeminiEngine,
                "gemini_browser": GeminiBrowserEngine,
                "chatgpt": ChatGPTEngine,
                "perplexity": PerplexityEngine,
            }[name]
            if name == "gemini_browser":
                cfg = self.config.get("gemini", {})
            self._engines[name] = cls(cfg, log)
        return self._engines[name]

    def _disabled(self, name):
        return not self.config.get(name, {}).get("enabled", True)

    # -- Gemini routing (GeminiUseAPI + GeminiRoute, in credentials.conf) ----
    def _load_panel_credentials(self):
        if self._credentials is None and self._credentials_error is None:
            try:
                self._credentials = load_credentials(log)
            except CredentialsError as exc:
                self._credentials_error = str(exc)
                log(f"credentials: {exc} — Gemini routing defaults to the API route")
        return self._credentials

    def _gemini_use_api(self):
        """Sammey1995's GeminiUseAPI rule: true (the default, including when no
        credentials file exists) = the API route serves ask_gemini, with an
        automatic browser fallback on authentication failure only; false =
        the browser route serves it directly."""
        creds = self._load_panel_credentials()
        if creds is None:
            return True
        return creds["gemini"].gemini_use_api

    def _gemini_route(self):
        """Sammey1995's GeminiRoute rule (Dec 2, 2026): 'api-first' (the
        default, including when the line is absent or no credentials file
        exists) | 'browser-first' | 'both'. Consulted only when
        GeminiUseAPI is true — GeminiUseAPI=false always serves the
        browser route directly, exactly as before this setting existed."""
        creds = self._load_panel_credentials()
        if creds is None:
            return "api-first"
        return creds["gemini"].gemini_route

    def _gemini_api_key(self):
        """credentials.conf's GeminiAPIKey ('' when unset or unreadable).
        The value itself is never logged — only handed to the API engine
        as its first-precedence key source."""
        creds = self._load_panel_credentials()
        if creds is None:
            return ""
        return creds["gemini"].gemini_api_key

    def _api_engine(self):
        """The Gemini API engine with the current GeminiAPIKey override
        applied (refreshed per call so a hand edit takes effect without
        a restart)."""
        engine = self._engine("gemini")
        engine.api_key_override = self._gemini_api_key()
        return engine

    def _ask_gemini_browser(self, prompt, model=None, timeout_s=300):
        res = self._engine("gemini_browser").ask(prompt, model=model, timeout_s=timeout_s)
        res.setdefault("route", "browser")
        return res

    @staticmethod
    def _route_served(res):
        """A route 'served' an ask when it produced a substantive outcome:
        an answer (ok) or the model's own refusal. Anything else — no
        answer, sign-in failure, engine error, route unavailable — is a
        route failure."""
        return res.get("status") in ("ok", "refused")

    @staticmethod
    def _one_line(text, limit=200):
        """First line of an error, capped — a browser engine error can be
        a whole multi-line launch log (seen live on the S10), which would
        bury the message it rides in. Full errors stay in the per-route
        breakdown and the engines' own logs."""
        text = (text or "").strip()
        return text.splitlines()[0][:limit] if text else ""

    def _ask_gemini_browser_first(self, prompt, model=None, timeout_s=300):
        """GeminiRoute=browser-first: the browser route (the web UI —
        a requested picker selection applied and verified, otherwise
        the profile's selected model) serves first; on any route failure
        the same ask falls back to the API route. The fallback result
        carries 'browser_error', mirroring 'api_error' on the api-first
        fallback."""
        res = self._ask_gemini_browser(prompt, model=model, timeout_s=timeout_s)
        if self._route_served(res):
            log(f"ask gemini -> {res['status']} via browser route (GeminiRoute=browser-first) ({res['elapsed_s']}s)")
            return res
        log(f"ask gemini: browser route failed ({res.get('status')}: {res.get('error')}); falling back to the API route (GeminiRoute=browser-first)")
        api = self._api_engine().ask(prompt, model=model, timeout_s=timeout_s)
        api.setdefault("route", "api")
        api["browser_error"] = res.get("error") or res.get("status")
        log(f"ask gemini -> {api['status']} via api fallback (GeminiRoute=browser-first) ({api['elapsed_s']}s)")
        return api

    def _ask_gemini_both(self, prompt, model=None, timeout_s=300):
        """GeminiRoute=both: the same question goes to BOTH routes and
        both answers come back, labeled by route, in 'answer'; the
        per-route results ride along in 'answers_by_route'. If one route
        fails, the other's answer is returned with a plain note that the
        failed route produced none — the missing answer is never
        fabricated. If both fail, the result is an honest error."""
        started = time.time()
        api = self._api_engine().ask(prompt, model=model, timeout_s=timeout_s)
        api.setdefault("route", "api")
        web = self._ask_gemini_browser(prompt, model=model, timeout_s=timeout_s)
        by_route = {
            label: {k: res.get(k) for k in ("status", "answer", "error", "elapsed_s")}
            for label, res in (("api", api), ("browser", web))
        }
        api_ok, web_ok = self._route_served(api), self._route_served(web)

        def section(label, res):
            if res.get("answer"):
                return f"[Gemini — {label} route]\n{res['answer']}"
            return f"[Gemini — {label} route]\n(Gemini declined to answer: {res.get('error') or 'refused'})"

        if api_ok and web_ok:
            status = "ok" if "ok" in (api["status"], web["status"]) else "refused"
            answer = section("API", api) + "\n\n" + section("browser", web)
            error = None
        elif api_ok or web_ok:
            good, bad, good_label, bad_label = (
                (api, web, "API", "browser") if api_ok else (web, api, "browser", "API")
            )
            status = good["status"]
            # The note stays one plain line (see _one_line); the failed
            # route's full error still rides along in answers_by_route.
            detail = self._one_line(bad.get("error") or bad.get("status")) or "no answer"
            answer = (good.get("answer") or "") + (
                f"\n\n[Note: the {bad_label} route failed ({detail}); "
                f"only the {good_label} route's answer is shown.]"
            )
            error = None
            log(f"ask gemini (both): {bad_label} route failed ({bad.get('status')}: {detail}); returning the {good_label} answer only")
        else:
            status = "error"
            answer = None
            error = (
                f"both Gemini routes failed — api: {self._one_line(api.get('error') or api.get('status'))}; "
                f"browser: {self._one_line(web.get('error') or web.get('status'))}"
            )
            log(f"ask gemini (both): both routes failed — {error}")
        return {
            "engine": "gemini",
            "status": status,
            "answer": answer,
            "error": error,
            "elapsed_s": round(time.time() - started, 2),
            "route": "both",
            "answers_by_route": by_route,
        }

    def _gemini_status(self):
        if not self._gemini_use_api():
            st = self._engine("gemini_browser").status()
            st.setdefault("route", "browser")
            return st
        st = self._api_engine().status()
        if is_auth_failure(st):
            log(f"gemini status: API failed to authenticate ({st.get('detail')}); reporting the browser route instead (GeminiUseAPI fallback)")
            fb = self._engine("gemini_browser").status()
            fb.setdefault("route", "browser")
            fb["detail"] = f"API route failed to authenticate ({st.get('detail')}); browser route: {fb['detail']}"
            return fb
        st.setdefault("route", "api")
        return st

    # -- tools -------------------------------------------------------------
    def panel_status(self):
        out = {}
        for name in ENGINES:
            if self._disabled(name):
                out[name] = {"engine": name, "state": "unavailable", "detail": "disabled in config", "elapsed_s": 0.0}
                continue
            try:
                out[name] = self._gemini_status() if name == "gemini" else self._engine(name).status()
            except Exception as exc:
                out[name] = {"engine": name, "state": "error", "detail": f"status check raised: {exc}", "elapsed_s": 0.0}
            log(f"status {name}: {out[name]['state']} — {out[name]['detail']}")
        return out

    def ask_gemini(self, prompt, model=None, timeout_s=300):
        if self._disabled("gemini"):
            return {"engine": "gemini", "status": "unavailable", "answer": None, "error": "disabled in config", "elapsed_s": 0.0}
        if not self._gemini_use_api():
            res = self._ask_gemini_browser(prompt, model=model, timeout_s=timeout_s)
            log(f"ask gemini -> {res['status']} via browser route (GeminiUseAPI=false) ({res['elapsed_s']}s)")
            return res
        route_mode = self._gemini_route()
        if route_mode == "browser-first":
            return self._ask_gemini_browser_first(prompt, model=model, timeout_s=timeout_s)
        if route_mode == "both":
            res = self._ask_gemini_both(prompt, model=model, timeout_s=timeout_s)
            log(f"ask gemini -> {res['status']} via both routes (GeminiRoute=both) ({res['elapsed_s']}s)")
            return res
        res = self._api_engine().ask(prompt, model=model, timeout_s=timeout_s)
        if is_auth_failure(res):
            log(f"ask gemini: API failed to authenticate ({res.get('error')}); falling back to the browser route (GeminiUseAPI rule)")
            fb = self._ask_gemini_browser(prompt, model=model, timeout_s=timeout_s)
            fb["api_error"] = res.get("error")
            log(f"ask gemini -> {fb['status']} via browser fallback ({fb['elapsed_s']}s)")
            return fb
        res.setdefault("route", "api")
        log(f"ask gemini -> {res['status']} via api route ({res['elapsed_s']}s)")
        return res

    # -- login (CLI only; sign-in is Sammey1995's supervised step) ------------------
    def login(self, name, supplied_code=None, code_prompt=None):
        """Supervised browser sign-in for one AI. Gemini's browser route has
        a real flow (google_login). ChatGPT and Perplexity sign in inside
        their own servers' browsers, which the driver does not drive — for
        them this reports their session state and whether credentials are
        registered, and leaves the actual sign-in to Sammey1995 in that window."""
        if name == "gemini":
            if self._disabled("gemini"):
                return {"engine": "gemini", "action": "login", "status": "unavailable", "detail": "disabled in config", "elapsed_s": 0.0}
            return self._engine("gemini_browser").login(supplied_code=supplied_code, code_prompt=code_prompt)
        creds = self._load_panel_credentials()
        registered = bool(creds and creds[name].has_credentials)
        if self._disabled(name):
            st = {"state": "unavailable", "detail": "disabled in config"}
        else:
            try:
                st = self._engine(name).status()
            except Exception as exc:
                st = {"state": "error", "detail": f"status check raised: {exc}"}
        if st["state"] == "ready":
            detail = "already signed in — the session in that engine's own browser is live"
            status = "ok"
        else:
            detail = (
                f"sign-in for {name} happens in that engine's own browser window, which the "
                f"driver does not drive — sign in there yourself (Perplexity: always 'Continue "
                f"with Google'). Current state: {st['state']} — {st['detail']}. "
                f"Credentials registered in credentials.conf: {'yes' if registered else 'no'} "
                f"(registered values are used by the Gemini browser flow today; the {name} "
                f"servers own their browsers)"
            )
            status = "needs_manual"
        return {"engine": name, "action": "login", "status": status, "detail": detail, "elapsed_s": 0.0}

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
        # Best-effort by design: one engine's broken close (a dead
        # subprocess, an already-gone browser) must not stop the
        # remaining engines from closing, or turn shutdown itself
        # into an error the caller has to handle.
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
        "description": "Ask Google Gemini a question. Routing follows credentials.conf: GeminiUseAPI=false uses the browser route (gemini.google.com web session) directly. With GeminiUseAPI=true (default), the GeminiRoute setting picks the strategy: 'api-first' (default) uses the API connector and falls back to the browser route automatically ONLY when the API fails to authenticate; 'browser-first' uses the browser route first and falls back to the API when the browser route fails; 'both' asks BOTH routes and returns both answers labeled by route (plus a per-route breakdown in 'answers_by_route'), or the surviving answer with a note when one route fails. The result's 'route' field says which route served it ('api', 'browser', or 'both'); a fallback result also carries 'api_error' or 'browser_error'. Returns the common response object {engine, status, answer, error, elapsed_s}; status is one of ok|error|refused|needs_signin|unavailable.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "The question or instruction"},
                "model": {"type": "string", "description": "Optional Gemini model: an API model name for the API route, or — for the browser route — a mode-picker selection: auto, hydrogen-low/medium/high, or neon-low/medium/high (applied and verified in the web UI before the ask; a selection that cannot be verified fails the browser ask instead of silently using the profile's leftover model)"},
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

            # Each call runs on its own thread: an ask can take
            # minutes, and handling it inline would freeze the stdio
            # loop behind it — the host's pings and any further
            # requests would go unanswered until the slowest engine
            # finished. send() is lock-guarded because these threads
            # all share the one stdout stream.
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
    login_p = sub.add_parser("login", help="supervised browser sign-in for one AI (Gemini browser route runs the Google login flow; ChatGPT/Perplexity report how their sign-in works)")
    login_p.add_argument("engine", choices=ENGINES)
    login_p.add_argument("--code", help="a 2FA code you already received (e.g. the text-message code) to finish the login with")
    login_p.add_argument("--json", action="store_true")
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
        if args.cmd == "login":
            def _prompt_code():
                try:
                    return input("Enter the 2FA code from the text message (blank to stop): ").strip() or None
                except EOFError:
                    return None

            res = panel.login(args.engine, supplied_code=args.code, code_prompt=_prompt_code)
            if args.json:
                print(json.dumps(res, indent=1))
            else:
                print(f"[{res['engine']}] login: {res['status']} — {res['detail']}")
            return 0 if res["status"] == "ok" else 1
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
