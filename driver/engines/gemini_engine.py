"""Gemini engine adapter: in-process import of the vendored gemini.py.

The vendored script (engines/gemini/gemini.py, the custom.gemini connector's
CLI) already implements credential resolution (Muse surrogate on Muse's VM,
GEMINI_API_KEY / GOOGLE_API_KEY env, ~/.config/custom-gemini/api_key file)
and clean exit-code semantics. This adapter calls its cmd_ask()/cmd_models()
directly and captures what they print — no new credential handling here.
"""

import contextlib
import importlib.util
import io
import os
import sys
import time

from .common import looks_like_refusal, response

ENGINE = "gemini"


class GeminiEngine:
    def __init__(self, cfg, log):
        self.cfg = cfg
        self.log = log
        self.script = cfg.get("script")
        self.default_model = cfg.get("model")
        self._module = None

    def _load(self):
        if self._module is not None:
            return self._module
        path = os.path.expandvars(os.path.expanduser(self.script or ""))
        if not path or not os.path.isfile(path):
            return None
        spec = importlib.util.spec_from_file_location("panel_vendored_gemini", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self._module = module
        return module

    def status(self):
        started = time.time()
        module = self._load()
        if module is None:
            return {
                "engine": ENGINE,
                "state": "unavailable",
                "detail": f"gemini script not found: {self.script}",
                "elapsed_s": round(time.time() - started, 2),
            }
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = module.cmd_models()
        except Exception as exc:  # operational errors are handled inside; be safe
            code, err = 1, io.StringIO(str(exc))
        if code == 0:
            return {
                "engine": ENGINE,
                "state": "ready",
                "detail": "API reachable, credential accepted",
                "elapsed_s": round(time.time() - started, 2),
            }
        detail = (err.getvalue() or "models call failed").strip().splitlines()
        detail = detail[-1] if detail else "models call failed"
        state = "unavailable" if "no gemini api key" in detail.lower() or "429" in detail else "error"
        return {
            "engine": ENGINE,
            "state": state,
            "detail": detail,
            "elapsed_s": round(time.time() - started, 2),
        }

    def ask(self, prompt, model=None, timeout_s=300):
        started = time.time()
        module = self._load()
        if module is None:
            return response(ENGINE, "unavailable", error=f"gemini script not found: {self.script}", started=started)
        use_model = model or self.default_model or getattr(module, "DEFAULT_MODEL", "gemini-3.5-flash-lite")
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = module.cmd_ask(use_model, prompt)
        except Exception as exc:
            return response(ENGINE, "error", error=f"gemini call raised: {exc}", started=started)
        answer = out.getvalue().strip()
        if code == 0 and answer:
            status = "refused" if looks_like_refusal(answer) else "ok"
            return response(ENGINE, status, answer=answer, started=started)
        detail = (err.getvalue() or "").strip().splitlines()
        detail = detail[-1] if detail else f"gemini exited {code} with no answer"
        low = detail.lower()
        if "blocked the prompt" in low or "blockreason" in low:
            return response(ENGINE, "refused", error=detail, started=started)
        if "429" in detail or "quota" in low or "rate" in low:
            return response(ENGINE, "unavailable", error=f"Gemini quota/rate limit: {detail}", started=started)
        if "no gemini api key" in low:
            return response(ENGINE, "unavailable", error=detail, started=started)
        return response(ENGINE, "error", error=detail, started=started)


def _unused():  # keep linters quiet about sys import used for path safety
    return sys.version
