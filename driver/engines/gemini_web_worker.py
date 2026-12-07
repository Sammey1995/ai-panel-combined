#!/usr/bin/env python3
"""Gemini web worker: runs a PlaywrightGeminiSession in a subprocess and
serves it over JSON-lines — either on stdin/stdout (per-panel-process
mode) or on a Unix socket (resident daemon mode, --serve-socket).

Why this exists (Dec 1, 2026): on the Galaxy S10 the browser process dies
at launch when the panel runs as the standard (root-in-proot) user — the
known launch-death signature (old proot FD handling vs Chromium). The
Perplexity engine survives there because its server is a subprocess that
the driver relaunches as a non-root user via `su`. The Gemini browser
engine drives Playwright in-process, so its equivalent failsafe is this
worker: the engine spawns it (directly, or as the non-root user via su)
and proxies the session + login-page calls over the pipe. ALL decision
logic — route choice, the Google login flow, TOTP generation, the
NEEDS_CODE hand-off — stays in the engine process; the worker only
touches the browser.

Why the daemon mode exists (Dec 2, 2026): on the proot Android installs
(S24, S9+, tablet) a Gemini session registered by one browser process is
invalidated by Google when a DIFFERENT browser process presents it (the
session cookies are actively expired server-side; verified live — the
full cookie set reaches disk and decrypts fine, and the next-but-one
browser process is served the signed-out guest page). The durable
installs (Mint VM, PC, laptop, S10) hold sessions registered under
different conditions that cannot be reproduced from this environment.
Keeping ONE browser process resident — panel processes attach to it over
the socket instead of spawning a browser per command — is the fix the
panel consultation converged on: the session then lives exactly as long
as the browser does, and a re-login is needed only when the worker or
browser actually restarts. In daemon mode the "close" op is a no-op (a
panel process disconnecting must not end the session); "shutdown" is the
explicit stop.

Protocol: one JSON object per line, one JSON response per line:
{"id": n, "op": ...} -> {"id": n, "ok": true, "result": ...}
or {"id": n, "ok": false, "error": "..."}.
Ops: open, signed_in, ask, server_state (diagnostic probe; the
session refuses it unless the send-path capture is installed in the
worker process), page_url, page_text, page_click, page_fill,
page_submit, page_wait, close (daemon mode: no-op), shutdown (daemon
mode only).
"""

import argparse
import json
import os
import socket
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from driver.engines.gemini_web import PlaywrightGeminiSession  # noqa: E402

# One request line past this size is a garbled stream, not a request:
# refuse it rather than buffer without bound waiting for its newline.
# The engine side enforces the same cap on replies.
_MAX_LINE = 32 * 1024 * 1024


class _SessionHolder:
    """The one browser session + its login page, shared by both serving
    modes so the op semantics can never drift between them."""

    def __init__(self, session):
        self.session = session
        self._login_page = None

    def login_page(self):
        # Cached — a login flow's page ops must not re-run the
        # session's navigation step mid-flow (it can hunt controls
        # and Reload under a session that is still settling after
        # the password step). But cache only when the navigation
        # demonstrably TOOK: session.login_page() performs the
        # "follow the app page's Sign in control" step, and a first
        # call made while the app page is transiently broken (no
        # control rendered) otherwise strands every later login for
        # this daemon's whole life on the guest page (verified live
        # on the S24, Dec 2 2026). When it did not take, return the
        # adapter uncached so the next page op retries the step.
        if self._login_page is None:
            page = self.session.login_page()
            if self._navigation_took():
                self._login_page = page
            return page
        return self._login_page

    def _navigation_took(self):
        try:
            url = self.session._page.url or ""
        except Exception:
            return True  # cannot tell — fall back to plain caching
        if "accounts.google.com" in url:
            return True
        try:
            return bool(self.session.signed_in())
        except Exception:
            return True

    def dispatch(self, req):
        """Run one request; returns the result value. Raises on failure.
        The 'close'/'shutdown' ops are handled by the serving loops,
        whose lifecycles differ; everything else lands here."""
        op = req.get("op")
        session = self.session
        if op == "open":
            session.open()
            return True
        if op == "signed_in":
            return bool(session.signed_in())
        if op == "ask":
            # The model field carries a canonical picker selection
            # key (or None) resolved by the engine — see
            # gemini_web.MODEL_SELECTIONS. A worker older than the
            # field simply never sends it, and req.get keeps the
            # session's model=None (no selection) behavior.
            return session.ask(req.get("prompt", ""), timeout_s=int(req.get("timeout_s", 300)),
                               model=req.get("model"))
        if op == "server_state":
            # Diagnostic probe (Dec 7, 2026): the server-side half
            # of the Gemini send-drop diagnosis — after a dropped
            # send, read what the server actually holds for the
            # conversation. The session method itself refuses
            # unless the send-path capture is installed in THIS
            # worker process, so a production daemon answers with
            # that refusal rather than performing the probe.
            return session.capture_server_state(req.get("needle", ""))
        if op == "page_url":
            return self.login_page().url()
        if op == "page_text":
            return self.login_page().text()
        if op == "page_click":
            return bool(self.login_page().click_button(*req.get("labels", [])))
        if op == "page_click_point":
            return bool(self.login_page().click_text_at_point(req.get("label", "")))
        if op == "page_fill":
            return bool(self.login_page().fill_field(req.get("kind", ""), req.get("value", "")))
        if op == "page_submit":
            return bool(self.login_page().submit())
        if op == "page_wait":
            self.login_page().wait(req.get("ms", 1000))
            return True
        raise ValueError(f"unknown op: {op}")


def _reply(req, ok, value):
    if ok:
        return {"id": req.get("id"), "ok": True, "result": value}
    return {"id": req.get("id"), "ok": False, "error": str(value)[:500]}


def _serve_stdio(holder):
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            continue
        try:
            if req.get("op") == "close":
                try:
                    holder.session.close()
                finally:
                    print(json.dumps(_reply(req, True, True)), flush=True)
                return 0
            result = holder.dispatch(req)
            print(json.dumps(_reply(req, True, result)), flush=True)
        except Exception as exc:  # noqa: BLE001 - report, never crash the pipe
            print(json.dumps(_reply(req, False, exc)), flush=True)
    return 0


def _read_line(conn):
    buf = b""
    while b"\n" not in buf:
        chunk = conn.recv(65536)
        if not chunk:
            break
        buf += chunk
        if len(buf) > _MAX_LINE:
            raise ValueError("request line too large")
    return buf.split(b"\n", 1)[0]


def _serve_socket(holder, sock_path):
    if os.path.exists(sock_path):
        os.unlink(sock_path)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(sock_path)
    try:
        os.chmod(sock_path, 0o600)
    except OSError:
        pass
    srv.listen(8)
    print(f"worker: daemon listening on {sock_path}", file=sys.stderr, flush=True)

    def _send(conn, req, ok, value):
        try:
            conn.sendall(json.dumps(_reply(req, ok, value)).encode("utf-8") + b"\n")
        except OSError:
            # The client is gone (killed panel process, timed-out
            # probe): the reply has nowhere to go. Swallow it — see
            # the accept loop below.
            pass

    try:
        while True:
            conn, _ = srv.accept()
            with conn:
                # EVERYTHING per-connection is guarded: a client that
                # vanishes mid-request must never take the resident
                # daemon — and the browser session that is its whole
                # reason to exist — down with it. (Verified live on the
                # S24, Dec 2 2026: a killed login process left an op
                # failing, the error reply hit the dead socket, and the
                # resulting BrokenPipeError killed the daemon.)
                try:
                    raw = _read_line(conn)
                    if not raw:
                        continue
                    req = json.loads(raw.decode("utf-8"))
                except Exception:
                    continue
                op = req.get("op")
                if op == "close":
                    # A panel process finishing must NOT end the resident
                    # session — that is the entire point of the daemon.
                    _send(conn, req, True, True)
                    continue
                if op == "shutdown":
                    _send(conn, req, True, True)
                    try:
                        holder.session.close()
                    except Exception:
                        pass
                    return 0
                try:
                    result = holder.dispatch(req)
                    _send(conn, req, True, result)
                except Exception as exc:  # noqa: BLE001 - report, keep serving
                    _send(conn, req, False, exc)
    finally:
        try:
            srv.close()
        finally:
            if os.path.exists(sock_path):
                os.unlink(sock_path)
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", required=True)
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--executable-path", default=None)
    ap.add_argument("--serve-socket", default=None,
                    help="resident daemon mode: serve on this Unix socket "
                         "instead of stdin/stdout; the browser stays open "
                         "across panel processes")
    args = ap.parse_args()

    session = PlaywrightGeminiSession(
        profile_dir=args.profile,
        headless=args.headless,
        env={},
        log=lambda msg: print(f"worker: {msg}", file=sys.stderr, flush=True),
        executable_path=args.executable_path,
    )
    holder = _SessionHolder(session)
    if args.serve_socket:
        return _serve_socket(holder, args.serve_socket)
    return _serve_stdio(holder)


if __name__ == "__main__":
    sys.exit(main())
