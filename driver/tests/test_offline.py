#!/usr/bin/env python3
"""Offline tests for the muse-ai-panel driver (fake engines, no network).

Run:  python3 -m unittest discover -s driver/tests -v
or:   python3 driver/tests/test_offline.py
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, REPO)

from driver.panel import Panel  # noqa: E402

FAKE_SERVER = os.path.join(HERE, "fake_mcp_server.py")
FAKE_GEMINI = os.path.join(HERE, "fake_gemini.py")
FAKE_GEMINI_KEYS = os.path.join(HERE, "fake_gemini_keys.py")
FAKE_GEMINI_RAISES = os.path.join(HERE, "fake_gemini_raises.py")


def write_conf(text):
    fd, path = tempfile.mkstemp(suffix=".conf")
    with os.fdopen(fd, "w") as fh:
        fh.write(text)
    return path


EMPTY_CONF = write_conf("# hermetic empty credentials for tests\n")


def fake_config():
    return {
        "gemini": {"enabled": True, "script": FAKE_GEMINI, "model": None,
                   "browser": {"profile_dir": "/tmp/fake-gemini-profile", "headless": True, "env": {}, "login_timeout_s": 5,
                               # Hermetic route state: on a device whose Gemini
                               # failsafe route is cached (e.g. the S10's
                               # non-root-user route), the engine would adopt
                               # it and bypass the mocked standard factory.
                               # Point the state file at a fresh temp path so
                               # the engine starts on the standard route in
                               # tests. (Same fix the Perplexity config below
                               # got during the v1.1.0 rollout.)
                               "route_state_file": os.path.join(
                                   tempfile.mkdtemp(prefix="panel-test-"), "no-gemini-route.json")}},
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
            # Hermetic route state: on a device whose Perplexity failsafe
            # route is cached (e.g. the S10's non-root-user route), the
            # engine would adopt it and remap the fake server's paths
            # into the failsafe home, where the fake server does not
            # exist. Point the state file at a fresh temp path so the
            # engine starts on the standard route in tests.
            "route_state_file": os.path.join(
                tempfile.mkdtemp(prefix="panel-test-"), "no-route.json"),
        },
    }


class PanelOfflineTests(unittest.TestCase):
    def setUp(self):
        # Hermetic credentials: a real credentials.conf on this machine
        # (e.g. with GeminiUseAPI=false) must never leak into these tests.
        self._env = mock.patch.dict(os.environ, {"PANEL_CREDENTIALS": EMPTY_CONF})
        self._env.start()
        self.panel = Panel(config=fake_config())

    def tearDown(self):
        self.panel.close()
        self._env.stop()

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
        env["PANEL_CREDENTIALS"] = EMPTY_CONF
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


class CredentialsConfTests(unittest.TestCase):
    """The credentials.conf assignment-line format (Sammey1995's style:
    GeminiLogin='fake@fakemail.com')."""

    def _load(self, text):
        from driver import credentials
        path = write_conf(text)
        with mock.patch.dict(os.environ, {"PANEL_CREDENTIALS": path}):
            return credentials.load_credentials()

    def test_template_parses_with_placeholders(self):
        from driver import credentials
        template = os.path.join(REPO, "driver", "credentials.example.conf")
        with mock.patch.dict(os.environ, {"PANEL_CREDENTIALS": template}):
            settings = credentials.load_credentials()
        for name in ("gemini", "chatgpt", "perplexity"):
            self.assertEqual(settings[name].username, "")
            self.assertEqual(settings[name].password, "")
            self.assertFalse(settings[name].has_credentials)
            self.assertEqual(settings[name].use2fa_google, 0)
        self.assertTrue(settings["gemini"].gemini_use_api)  # default: API route
        self.assertEqual(settings["gemini"].gemini_route, "api-first")  # template ships the default
        self.assertEqual(settings["gemini"].gemini_api_key, "")  # ships empty
        self.assertTrue(settings["gemini"].use_login_with_google)
        self.assertTrue(settings["perplexity"].use_login_with_google)  # always Google (Sammey1995's rule)
        self.assertFalse(settings["chatgpt"].use_login_with_google)

    def test_sammey1995_style_assignments(self):
        settings = self._load(
            "GeminiLogin='fake@fakemail.com'\n"
            "GeminiPass='notrealfakepass'\n"
            "GeminiUseAPI=false\n"
            "GeminiUse2FAGoogle=2\n"
            "ChatGPTLogin='a@b.c'\n"
            "ChatGPTPass='p@ss word!'\n"
        )
        self.assertEqual(settings["gemini"].username, "fake@fakemail.com")
        self.assertEqual(settings["gemini"].password, "notrealfakepass")
        self.assertTrue(settings["gemini"].has_credentials)
        self.assertFalse(settings["gemini"].gemini_use_api)
        self.assertEqual(settings["gemini"].use2fa_google, 2)
        self.assertEqual(settings["chatgpt"].password, "p@ss word!")

    def test_password_with_inner_single_quote(self):
        settings = self._load("GeminiPass='a'b'\n")
        self.assertEqual(settings["gemini"].password, "a'b")

    def test_gemini_api_key_parsed_as_string(self):
        fake = "fak3-k3y_w!th#spec@l.chars"
        settings = self._load(f"GeminiAPIKey='{fake}'\n")
        self.assertEqual(settings["gemini"].gemini_api_key, fake)
        # Password-style handling: the value never appears in the repr.
        self.assertNotIn(fake, repr(settings["gemini"]))
        self.assertIn("gemini_api_key_set=True", repr(settings["gemini"]))
        # Other AIs never pick the Gemini key up.
        self.assertEqual(settings["chatgpt"].gemini_api_key, "")
        self.assertEqual(settings["perplexity"].gemini_api_key, "")

    def test_gemini_api_key_absent_defaults_empty(self):
        settings = self._load("GeminiLogin='fake@fakemail.com'\n")
        self.assertEqual(settings["gemini"].gemini_api_key, "")

    def test_gemini_route_absent_defaults_api_first(self):
        # A config written before GeminiRoute existed must behave exactly
        # as it always did: api-first.
        settings = self._load("GeminiLogin='fake@fakemail.com'\n")
        self.assertEqual(settings["gemini"].gemini_route, "api-first")

    def test_gemini_route_empty_defaults_api_first(self):
        settings = self._load("GeminiRoute=''\n")
        self.assertEqual(settings["gemini"].gemini_route, "api-first")

    def test_gemini_route_values_parse(self):
        for raw, want in (
            ("GeminiRoute='browser-first'\n", "browser-first"),
            ("GeminiRoute='both'\n", "both"),
            ("GeminiRoute='api-first'\n", "api-first"),
            ("GeminiRoute=Both\n", "both"),            # case-insensitive, bare value
            ("GeminiRoute='browser_first'\n", "browser-first"),  # underscore tolerated
        ):
            settings = self._load(raw)
            self.assertEqual(settings["gemini"].gemini_route, want, raw)
            # The Gemini-only key never leaks into the other sections.
            self.assertEqual(settings["chatgpt"].gemini_route, "api-first")
            self.assertEqual(settings["perplexity"].gemini_route, "api-first")

    def test_gemini_route_bad_value_raises(self):
        from driver.credentials import CredentialsError
        with self.assertRaises(CredentialsError):
            self._load("GeminiRoute='sideways'\n")

    def test_missing_file_defaults(self):
        from driver import credentials
        with mock.patch.object(credentials, "credentials_candidates", return_value=["/nonexistent/credentials.conf"]):
            settings = credentials.load_credentials()
        self.assertTrue(settings["gemini"].gemini_use_api)
        self.assertFalse(settings["gemini"].has_credentials)

    def test_bad_line_raises(self):
        from driver.credentials import CredentialsError
        with self.assertRaises(CredentialsError):
            self._load("this is not an assignment\n")

    def test_unterminated_quote_raises(self):
        from driver.credentials import CredentialsError
        with self.assertRaises(CredentialsError):
            self._load("GeminiPass='oops\n")

    def test_bad_bool_raises(self):
        from driver.credentials import CredentialsError
        with self.assertRaises(CredentialsError):
            self._load("GeminiUseAPI=maybe\n")

    def test_bad_2fa_raises(self):
        from driver.credentials import CredentialsError
        with self.assertRaises(CredentialsError):
            self._load("GeminiUse2FAGoogle=5\n")

    def _load_with_log(self, text):
        """load_credentials with a log collector, for warning tests."""
        from driver import credentials
        path = write_conf(text)
        messages = []
        with mock.patch.dict(os.environ, {"PANEL_CREDENTIALS": path}):
            settings = credentials.load_credentials(log=messages.append)
        return settings, messages

    def test_duplicate_key_warns_and_last_wins(self):
        # A hand-edited file can grow a duplicated key by copy-paste
        # (e.g. a password rotation that adds the new line and leaves
        # the old). The parser keeps last-wins, but must SAY so through
        # the log — and the warning may name the key only, never a value.
        settings, messages = self._load_with_log(
            "GeminiLogin='first@x.y'\n"
            "GeminiLogin='second@x.y'\n"
        )
        self.assertEqual(settings["gemini"].username, "second@x.y")
        warnings = [m for m in messages if "duplicate" in m.lower()]
        self.assertTrue(warnings, messages)
        self.assertIn("GeminiLogin", warnings[0])
        self.assertNotIn("first@x.y", warnings[0])
        self.assertNotIn("second@x.y", warnings[0])

    def test_no_duplicate_no_warning(self):
        # The duplicate warning must not cry wolf on a clean file.
        _, messages = self._load_with_log(
            "GeminiLogin='only@x.y'\nGeminiPass='pw'\n"
        )
        self.assertFalse([m for m in messages if "duplicate" in m.lower()], messages)

    def test_bare_value_with_hash_survives(self):
        # A # glued to a bare value is part of the value (passwords and
        # API keys contain #); only a whitespace-led # starts a comment.
        settings = self._load("GeminiPass=pass#word#2\n")
        self.assertEqual(settings["gemini"].password, "pass#word#2")

    def test_quoted_value_with_hash_still_parses(self):
        settings = self._load("GeminiPass='pa#ss # word'\n")
        self.assertEqual(settings["gemini"].password, "pa#ss # word")

    def test_bare_trailing_comment_still_stripped(self):
        # The documented format: a trailing comment after whitespace is
        # still a comment on bare values.
        settings = self._load("GeminiLogin=user@example.com # the main account\n")
        self.assertEqual(settings["gemini"].username, "user@example.com")

    def test_comment_lines_still_ignored(self):
        # Whole-line comments are skipped even when they look like
        # assignments — the commented-out line must not win or raise.
        settings = self._load(
            "# GeminiLogin='nobody@x.y'\n"
            "GeminiLogin='real@x.y'\n"
            "# just a note\n"
        )
        self.assertEqual(settings["gemini"].username, "real@x.y")

    def test_totp_windows_batch_shim_goes_through_cmd(self):
        # On Windows the machine TOTP route is a .cmd shim (CreateProcess
        # cannot launch one directly): generate_totp_code must route it
        # through cmd /c and still extract the code from its output.
        from unittest import mock
        import driver.credentials as creds

        captured = {}

        class FakeProc:
            pid = 4242

            def __init__(self, cmd, **kwargs):
                captured["cmd"] = cmd
                captured["kwargs"] = kwargs
                kwargs["stdout"].write(b"Google: 123456")
                kwargs["stdout"].flush()

            def wait(self, timeout=None):
                return 0

        with mock.patch.object(creds.os, "name", "nt"), \
                mock.patch.object(creds.shutil, "which", return_value=r"C:\CLI\oauthgen.cmd"), \
                mock.patch.object(creds.subprocess, "Popen", FakeProc):
            code = creds.generate_totp_code(["oauthgen", "Google"])
        self.assertEqual(code, "123456")
        self.assertEqual(captured["cmd"], ["cmd", "/c", "oauthgen", "Google"])
        # The TOTP command must never inherit stdin or a pipe for stdout
        # (an ssh shim's grandchild could hold a pipe open forever).
        import subprocess as _sp
        self.assertEqual(captured["kwargs"].get("stdin"), _sp.DEVNULL)
        self.assertNotEqual(captured["kwargs"].get("stdout"), _sp.PIPE)

    def test_totp_hung_command_times_out_and_kills_tree(self):
        # A stalled TOTP route (the PC -> VM ssh path flapping) must fail
        # in bounded time with the process tree killed, never wedge the
        # login flow.
        from unittest import mock
        import driver.credentials as creds

        killed = []

        class HungProc:
            pid = 777

            def __init__(self, cmd, **kwargs):
                pass

            def wait(self, timeout=None):
                raise creds.subprocess.TimeoutExpired("cmd", timeout or 0)

        with mock.patch.object(creds.subprocess, "Popen", HungProc), \
                mock.patch.object(creds, "_kill_tree", side_effect=lambda p: killed.append(p.pid)), \
                mock.patch.object(creds.time, "sleep", lambda s: None):
            code = creds.generate_totp_code(["oauthgen", "Google"], timeout_s=1)
        self.assertIsNone(code)
        self.assertEqual(killed, [777, 777])  # one kill per attempt (2 attempts)


class GoogleLoginFlowTests(unittest.TestCase):
    """The sign-in choreography against scripted fake pages."""

    def _settings(self, mode=0):
        from driver.credentials import LoginSettings
        return LoginSettings("gemini", username="fake@fakemail.com", password="notrealfakepass",
                             use_login_with_google=True, use2fa_google=mode)

    def _flow(self, page, settings, totp_provider=None, max_steps=24):
        from driver.engines.google_login import GoogleLoginFlow
        return GoogleLoginFlow(page, settings, is_done=lambda: page.finished,
                               totp_provider=totp_provider, max_steps=max_steps)

    def test_consent_passkey_then_password(self):
        from driver.engines.google_login import OK
        from fake_gemini_web import FakeLoginPage, script_consent_identifier_passkey_password
        page = FakeLoginPage(script_consent_identifier_passkey_password())
        res = self._flow(page, self._settings(mode=0)).run()
        self.assertEqual(res.status, OK)
        self.assertIn("Accept all", page.clicked)          # cookie popup handled
        self.assertIn("Try another way", page.clicked)     # passkey prompt bypassed
        self.assertIn("Enter your password", page.clicked)  # ...to the password path
        self.assertEqual(page.filled["email"], "fake@fakemail.com")
        self.assertEqual(page.filled["password"], "notrealfakepass")

    def test_totp_mode2_with_method_choice(self):
        from driver.engines.google_login import OK
        from fake_gemini_web import FakeLoginPage, script_identifier_password_method_code
        page = FakeLoginPage(script_identifier_password_method_code())
        res = self._flow(page, self._settings(mode=2), totp_provider=lambda: "123456").run()
        self.assertEqual(res.status, OK)
        self.assertIn("Google Authenticator", page.clicked)
        self.assertEqual(page.filled["code"], "123456")

    def test_sms_mode1_needs_code_then_submit(self):
        from driver.engines.google_login import NEEDS_CODE, OK
        from fake_gemini_web import FakeLoginPage, script_identifier_password_code
        page = FakeLoginPage(script_identifier_password_code())
        flow = self._flow(page, self._settings(mode=1))
        res = flow.run()
        self.assertEqual(res.status, NEEDS_CODE)  # the hand-off point: panel cannot read SMS
        res = flow.submit_code("654321")
        self.assertEqual(res.status, OK)
        self.assertEqual(page.filled["code"], "654321")

    def test_mode0_code_screen_is_manual(self):
        from driver.engines.google_login import NEEDS_MANUAL
        from fake_gemini_web import FakeLoginPage, script_identifier_password_code
        page = FakeLoginPage(script_identifier_password_code())
        res = self._flow(page, self._settings(mode=0)).run()
        self.assertEqual(res.status, NEEDS_MANUAL)

    def test_totp_provider_failure_is_manual(self):
        from driver.engines.google_login import NEEDS_MANUAL
        from fake_gemini_web import FakeLoginPage
        page = FakeLoginPage([
            {"text": "Sign in to continue. Email or phone", "fields": ["email"]},
            {"text": "Welcome. Enter your password", "fields": ["password"]},
            {"text": "Enter the 6-digit code from the Google Authenticator app", "fields": ["code"]},
        ])
        res = self._flow(page, self._settings(mode=2), totp_provider=lambda: None).run()
        self.assertEqual(res.status, NEEDS_MANUAL)

    def test_captcha_is_manual(self):
        from driver.engines.google_login import NEEDS_MANUAL
        from fake_gemini_web import FakeLoginPage
        page = FakeLoginPage([{"text": "Verify you are not a robot — recaptcha", "fields": []}])
        res = self._flow(page, self._settings(mode=2), totp_provider=lambda: "123456").run()
        self.assertEqual(res.status, NEEDS_MANUAL)

    def test_selection_page_not_treated_as_passkey_prompt(self):
        # Regression (live on the Windows PC, Dec 1 2026): the challenge
        # selection page lists a passkey option and a 'Try another way'
        # control; the passkey branch must fire only on the security-key
        # page itself — on the selection page the method choice owns it.
        from driver.engines.google_login import OK
        from fake_gemini_web import FakeLoginPage
        selection = {
            "text": "2-Step Verification. Choose how you want to sign in: Use your passkey. "
                    "Get a verification code from the Google Authenticator app. Try another way",
            "clicks": {"Google Authenticator": True, "Try another way": True},
        }
        page = FakeLoginPage([
            {"text": "Sign in to continue. Email or phone", "fields": ["email"]},
            {"text": "Welcome. Enter your password", "fields": ["password"]},
            {"text": "2-Step Verification. Complete sign-in using your security key (passkey). Try another way",
             "clicks": {"Try another way": True}},
            dict(selection),
            dict(selection),
            {"text": "Enter the 6-digit code from the Google Authenticator app", "fields": ["code"]},
        ])
        res = self._flow(page, self._settings(mode=2), totp_provider=lambda: "123456").run()
        self.assertEqual(res.status, OK)
        self.assertEqual(page.clicked.count("Try another way"), 1)
        self.assertIn("Google Authenticator", page.clicked)
        self.assertEqual(page.filled["code"], "123456")

    def test_account_chooser_picks_remembered_account(self):
        # A profile that remembers the account but is signed out lands on
        # Google's account chooser (no email field): the flow must click
        # the account entry and continue to the password step.
        from driver.engines.google_login import OK
        from fake_gemini_web import FakeLoginPage
        page = FakeLoginPage([
            {"text": "Choose an account. Sammey1995 fake@fakemail.com Signed out. Use another account",
             "clicks": {"fake@fakemail.com": True}},
            {"text": "Welcome. Enter your password", "fields": ["password"]},
            {"text": "Enter the 6-digit code from the Google Authenticator app", "fields": ["code"]},
        ])
        res = self._flow(page, self._settings(mode=2), totp_provider=lambda: "123456").run()
        self.assertEqual(res.status, OK)
        self.assertIn("fake@fakemail.com", page.clicked)
        self.assertEqual(page.filled["password"], "notrealfakepass")
        self.assertEqual(page.filled["code"], "123456")

    def test_code_submit_settling_page_is_success_not_error(self):
        # After a correct code submit, the settling page can still show
        # code-step text with no field; is_done() is the truth — the flow
        # must report success, not 'code field not found' (live on the
        # Windows PC, Dec 1 2026).
        from driver.engines.google_login import GoogleLoginFlow, OK
        from fake_gemini_web import FakeLoginPage
        page = FakeLoginPage([
            {"text": "Sign in to continue. Email or phone", "fields": ["email"]},
            {"text": "Welcome. Enter your password", "fields": ["password"]},
            {"text": "Enter the 6-digit code from the Google Authenticator app", "fields": ["code"]},
            {"text": "Enter the 6-digit code — one moment", "fields": []},
        ])
        flow = GoogleLoginFlow(page, self._settings(mode=2),
                               is_done=lambda: page.index >= 3,
                               totp_provider=lambda: "123456")
        res = flow.run()
        self.assertEqual(res.status, OK)
        self.assertEqual(page.filled["code"], "123456")

    def test_browser_rejected_is_manual_with_reason(self):
        from driver.engines.google_login import NEEDS_MANUAL
        from fake_gemini_web import FakeLoginPage
        page = FakeLoginPage([
            {"text": "Sign in to continue. Email or phone", "fields": ["email"]},
            {"text": "Couldn’t sign you in. This browser or app may not be secure. Try using a different browser.", "fields": []},
        ])
        res = self._flow(page, self._settings(mode=2), totp_provider=lambda: "123456").run()
        self.assertEqual(res.status, NEEDS_MANUAL)
        self.assertIn("may not be secure", res.detail)

    def test_password_page_with_passkey_upsell_fills_password(self):
        # The S10's password page carries a passkey upsell mentioning
        # 'Try another way' (Dec 1 2026): the flow must fill the
        # password there, not steer away to the challenge list (which
        # looped pwd -> selection -> pwd until the step budget died).
        from driver.engines.google_login import OK
        from fake_gemini_web import FakeLoginPage, script_password_page_with_passkey_upsell
        page = FakeLoginPage(script_password_page_with_passkey_upsell())
        res = self._flow(page, self._settings(mode=2), totp_provider=lambda: "123456").run()
        self.assertEqual(res.status, OK)
        self.assertNotIn("Try another way", page.clicked)
        self.assertEqual(page.filled.get("password"), "notrealfakepass")

    def test_unknown_screen_stops_instead_of_guessing(self):
        from driver.engines.google_login import NEEDS_MANUAL
        from fake_gemini_web import FakeLoginPage
        page = FakeLoginPage([{"text": "Something went wrong", "fields": []}])
        res = self._flow(page, self._settings(mode=0), max_steps=3).run()
        self.assertEqual(res.status, NEEDS_MANUAL)


class GeminiBrowserEngineTests(unittest.TestCase):
    def test_create_session_defaults_profile_dir(self):
        # A partial browser config (no profile_dir — e.g. a device config
        # that only sets executable_path) must still get the default
        # profile location, never an empty path.
        session = self._orig_factory({}, lambda msg: None)
        self.assertTrue(session.profile_dir)
        self.assertTrue(session.profile_dir.endswith("gemini-profile"))

    def setUp(self):
        import driver.engines.gemini_browser_engine as gbe
        from fake_gemini_web import FakeGeminiSession
        self.gbe = gbe
        self.session = FakeGeminiSession()
        self._orig_factory = gbe.create_session
        gbe.create_session = lambda cfg, log: self.session
        self._env = mock.patch.dict(os.environ, {"PANEL_CREDENTIALS": EMPTY_CONF})
        self._env.start()

    def tearDown(self):
        self.gbe.create_session = self._orig_factory
        self._env.stop()

    def _engine(self):
        return self.gbe.GeminiBrowserEngine(fake_config()["gemini"], lambda msg: None)

    def test_status_ready_and_ask_ok(self):
        engine = self._engine()
        st = engine.status()
        self.assertEqual(st["state"], "ready")
        self.assertEqual(st["route"], "browser")
        res = engine.ask("banana?")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["route"], "browser")
        self.assertIn("FAKE BROWSER ANSWER", res["answer"])

    def test_signed_out_is_needs_signin(self):
        from fake_gemini_web import FakeGeminiSession
        self.session = FakeGeminiSession(signed_in=False)
        engine = self._engine()
        self.assertEqual(engine.status()["state"], "needs_signin")
        self.assertEqual(engine.ask("hi")["status"], "needs_signin")

    def test_missing_playwright_is_unavailable(self):
        def boom(cfg, log):
            raise ImportError("no playwright")
        self.gbe.create_session = boom
        engine = self._engine()
        self.assertEqual(engine.status()["state"], "unavailable")
        self.assertEqual(engine.ask("hi")["status"], "unavailable")

    def test_login_with_credentials_and_totp(self):
        from fake_gemini_web import FakeGeminiSession, FakeLoginPage, script_identifier_password_method_code
        page = FakeLoginPage(script_identifier_password_method_code())
        self.session = FakeGeminiSession(signed_in=False, login_page=page)
        conf = write_conf(
            "GeminiLogin='fake@fakemail.com'\n"
            "GeminiPass='notrealfakepass'\n"
            "GeminiUseLoginWithGoogle=true\n"
            "GeminiUse2FAGoogle=2\n"
            f"GeminiTotpCommand='\"{sys.executable}\" -c print(123456)'\n"
        )
        with mock.patch.dict(os.environ, {"PANEL_CREDENTIALS": conf}):
            res = self._engine().login()
        self.assertEqual(res["status"], "ok")
        self.assertEqual(page.filled["code"], "123456")

    def test_login_without_credentials_waits_for_manual_signin(self):
        from fake_gemini_web import FakeGeminiSession
        self.session = FakeGeminiSession(signed_in=False, sign_in_after=1)
        with mock.patch.object(self.gbe.time, "sleep", lambda s: None):
            res = self._engine().login()
        self.assertEqual(res["status"], "ok")

    def test_login_google_off_is_manual_for_gemini(self):
        conf = write_conf("GeminiLogin='fake@fakemail.com'\nGeminiPass='x'\nGeminiUseLoginWithGoogle=false\n")
        with mock.patch.dict(os.environ, {"PANEL_CREDENTIALS": conf}):
            res = self._engine().login()
        self.assertEqual(res["status"], "needs_manual")


class GeminiFailsafeTests(unittest.TestCase):
    """Launch-death on the standard route engages the worker failsafe
    (the Galaxy S10 condition: the browser dies at launch for the panel's
    own user, so the session runs in a worker subprocess, optionally as
    another user via su). Keyed ONLY to the launch-death signature."""

    LAUNCH_DEATH = ("BrowserType.launchPersistentContext: Target page, context or "
                    "browser has been closed (browser process exited, SIGTRAP)")

    def setUp(self):
        import driver.engines.gemini_browser_engine as gbe
        self.gbe = gbe
        self._orig_factory = gbe.create_session

        def dying(cfg, log):
            session = mock.Mock()
            session.open.side_effect = RuntimeError(self.LAUNCH_DEATH)
            return session

        gbe.create_session = dying
        self._env = mock.patch.dict(os.environ, {"PANEL_CREDENTIALS": EMPTY_CONF})
        self._env.start()
        self._tmp = tempfile.mkdtemp(prefix="panel-failsafe-")

    def tearDown(self):
        self.gbe.create_session = self._orig_factory
        self._env.stop()

    def _engine(self, worker_mode="signedin"):
        cfg = fake_config()["gemini"]
        cfg["browser"] = {
            "profile_dir": "/tmp/fake-gemini-profile",
            "headless": True, "env": {}, "login_timeout_s": 5,
            "worker_command": [sys.executable,
                               os.path.join(HERE, "fake_gemini_worker.py"), worker_mode],
            "route_state_file": os.path.join(self._tmp, "route.json"),
        }
        return self.gbe.GeminiBrowserEngine(cfg, lambda msg: None)

    def test_launch_death_falls_back_to_worker(self):
        engine = self._engine()
        st = engine.status()
        self.assertEqual(st["state"], "ready")
        self.assertEqual(st["route"], "failsafe:browser")
        res = engine.ask("banana?")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["route"], "failsafe:browser")
        self.assertIn("FAKE BROWSER ANSWER", res["answer"])
        engine.close()
        with open(os.path.join(self._tmp, "route.json")) as fh:
            state = json.load(fh)
        self.assertEqual(state["route"], "worker_command")

    def test_cached_route_skips_dying_factory(self):
        first = self._engine()
        self.assertEqual(first.status()["state"], "ready")
        first.close()

        def forbidden(cfg, log):
            raise AssertionError("standard factory must not run on the cached route")

        self.gbe.create_session = forbidden
        second = self._engine()
        self.assertEqual(second.status()["state"], "ready")
        self.assertEqual(second.ask("hi")["status"], "ok")
        second.close()

    def test_login_totp_through_worker(self):
        conf = write_conf(
            "GeminiLogin='fake@fakemail.com'\n"
            "GeminiPass='notrealfakepass'\n"
            "GeminiUseLoginWithGoogle=true\n"
            "GeminiUse2FAGoogle=2\n"
            f"GeminiTotpCommand='\"{sys.executable}\" -c print(123456)'\n"
        )
        with mock.patch.dict(os.environ, {"PANEL_CREDENTIALS": conf}):
            engine = self._engine(worker_mode="totp")
            res = engine.login()
            engine.close()
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["route"], "failsafe:browser")

    def test_generic_failure_does_not_engage_failsafe(self):
        def plain_boom(cfg, log):
            session = mock.Mock()
            session.open.side_effect = RuntimeError("some ordinary failure")
            return session

        self.gbe.create_session = plain_boom
        engine = self._engine()
        self.assertEqual(engine.status()["state"], "error")
        self.assertFalse(os.path.exists(os.path.join(self._tmp, "route.json")))


class _ProbeLoc:
    def __init__(self, page, selector):
        self._page = page
        self._selector = selector

    @property
    def first(self):
        return self

    def is_visible(self, timeout=None):
        return self._page.visible(self._selector)


class _ProbePage:
    """Minimal Playwright-page stand-in for signed_in() tests: the
    test supplies visible_fn(selector) -> bool, so each test scripts
    exactly which decisive selectors the "page" shows."""

    def __init__(self, visible_fn):
        self.url = "https://gemini.google.com/app"
        self._visible_fn = visible_fn

    def locator(self, selector):
        return _ProbeLoc(self, selector)

    def visible(self, selector):
        return self._visible_fn(selector)

    def wait_for_timeout(self, ms):
        pass


class GeminiSignedInProbeTests(unittest.TestCase):
    """The hardened signed_in() probe (Dec 2, 2026): only the account
    button proves a session; a persistent Sign-in control proves none;
    the prompt editor — present on the signed-out guest page too — is
    never evidence; unresolved states fail closed."""

    def _session(self, visible_fn):
        import driver.engines.gemini_web as gw
        session = gw.PlaywrightGeminiSession(
            profile_dir="/tmp/probe-profile", headless=True, env={}, log=lambda msg: None)
        session._ctx = object()  # pretend the browser is already open
        session._page = _ProbePage(visible_fn)
        session._goto_app = lambda: None
        return session

    def test_account_button_means_signed_in(self):
        session = self._session(lambda sel: "Google Account" in sel)
        self.assertTrue(session.signed_in())

    def test_persistent_signin_cta_means_signed_out(self):
        session = self._session(lambda sel: "ServiceLogin" in sel)
        self.assertFalse(session.signed_in())

    def test_editor_only_fails_closed(self):
        import itertools
        ticks = itertools.count(1000.0, 10.0)
        session = self._session(lambda sel: "rich-textarea" in sel)
        with mock.patch("time.time", side_effect=lambda: next(ticks)):
            self.assertFalse(session.signed_in())

    def test_transient_signin_cta_then_account_button(self):
        state = {"sightings": 0}

        def visible(sel):
            if "Google Account" in sel:
                return state["sightings"] >= 1
            if "ServiceLogin" in sel:
                state["sightings"] += 1
                return state["sightings"] == 1
            return False

        session = self._session(visible)
        self.assertTrue(session.signed_in())

    def test_any_tag_account_chip_means_signed_in(self):
        # The S24 daemon shell carries the account affordance on an
        # element that is neither <a> nor <button>: only the any-tag
        # aria-label selector matches.
        session = self._session(lambda sel: sel == "[aria-label*='Google Account']")
        self.assertTrue(session.signed_in())

    def test_signout_options_link_means_signed_in(self):
        session = self._session(lambda sel: "SignOutOptions" in sel)
        self.assertTrue(session.signed_in())

    def test_accounts_page_is_signed_out(self):
        session = self._session(lambda sel: True)
        session._page.url = "https://accounts.google.com/v3/signin/identifier"
        self.assertFalse(session.signed_in())


class _TimedProbeLoc:
    def __init__(self, page, selector):
        self._page = page
        self._selector = selector

    @property
    def first(self):
        return self

    def is_visible(self, timeout=None):
        return self._page.visible(self._selector, timeout or 0)


class _TimedProbePage:
    """A probe page whose elements answer only when the check gives
    them time — the S24 shell's failure mode (Dec 2, 2026): the
    renderer is so starved that short-timeout visibility checks time
    out on a fully rendered page while patient ones land."""

    def __init__(self, visible_fn, evaluate_fn=None):
        self.url = "https://gemini.google.com/app"
        self._visible_fn = visible_fn
        self._evaluate_fn = evaluate_fn

    def locator(self, selector):
        return _TimedProbeLoc(self, selector)

    def visible(self, selector, timeout_ms):
        return self._visible_fn(selector, timeout_ms)

    def evaluate(self, script):
        if self._evaluate_fn is None:
            raise RuntimeError("no evaluate on this fake")
        return self._evaluate_fn(script)

    def wait_for_timeout(self, ms):
        pass


class GeminiSignedInSlowShellTests(unittest.TestCase):
    """The patient second poll phase (Dec 2, 2026): on a loaded shell
    the decisive signals land only under multi-second checks or via
    the DOM existence scan. The standard is unchanged — only positive
    account proof signs in, a persistent Sign-in control signs out,
    and an unreadable page still fails closed."""

    def _session(self, page):
        import itertools

        import driver.engines.gemini_web as gw
        session = gw.PlaywrightGeminiSession(
            profile_dir="/tmp/probe-profile", headless=True, env={}, log=lambda msg: None)
        session._ctx = object()  # pretend the browser is already open
        session._page = page
        session._goto_app = lambda: None
        ticks = itertools.count(1000.0, 0.6)
        patcher = mock.patch("time.time", side_effect=lambda: next(ticks))
        patcher.start()
        self.addCleanup(patcher.stop)
        return session

    def test_account_chip_needs_patient_timeouts(self):
        # The chip is in the DOM the whole time, but no 300 ms check
        # ever sees it; the patient phase's 1500 ms checks do.
        page = _TimedProbePage(lambda sel, ms: "Google Account" in sel and ms >= 1000)
        session = self._session(page)
        self.assertTrue(session.signed_in())

    def test_existence_scan_proves_session_when_locators_starve(self):
        # No locator check ever lands, but the account proof exists in
        # the DOM (pre-rendered, hidden): the existence scan signs in.
        page = _TimedProbePage(lambda sel, ms: False, evaluate_fn=lambda script: True)
        session = self._session(page)
        self.assertTrue(session.signed_in())

    def test_patient_cta_streak_means_signed_out(self):
        # The Sign-in control is equally slow to answer: visible only
        # under patient checks, persistent across them -> signed out.
        page = _TimedProbePage(lambda sel, ms: "ServiceLogin" in sel and ms >= 1000)
        session = self._session(page)
        self.assertFalse(session.signed_in())

    def test_existence_scan_negative_still_fails_closed(self):
        page = _TimedProbePage(lambda sel, ms: False, evaluate_fn=lambda script: False)
        session = self._session(page)
        self.assertFalse(session.signed_in())

    def test_existence_scan_inconclusive_still_fails_closed(self):
        # evaluate itself is unreachable (raises): the scan must not
        # turn into evidence either way.
        page = _TimedProbePage(lambda sel, ms: False)
        session = self._session(page)
        self.assertFalse(session.signed_in())


class _AskLoc:
    """Locator stand-in for ask() tests. is_visible() simulates the
    starved-renderer shells the ask path exists for: an element only
    "appears" when the caller's timeout reaches the page state's
    *_min_ms threshold, so a test can prove the patient passes see
    what the brisk passes cannot."""

    def __init__(self, page, selector):
        self._page = page
        self._selector = selector

    @property
    def first(self):
        return self

    @property
    def last(self):
        return self

    def _kind(self):
        import driver.engines.gemini_web as gw
        if self._selector in gw._EDITOR_SELECTORS:
            return "editor"
        if self._selector in gw._SEND_SELECTORS:
            return "send"
        if self._selector in gw._RESPONSE_SELECTORS:
            return "response"
        return "other"

    def is_visible(self, timeout=None):
        st = self._page.state
        if "Stop" in self._selector:
            # The page's generation signal (gemini_web._generating).
            # A slow_answer turn runs its generation clock down one
            # Stop check at a time; the check that runs it out
            # renders the pending answer and reports generation
            # over. Otherwise the static `generating` knob rules.
            if st.get("gen_checks_left", 0) > 0:
                st["gen_checks_left"] -= 1
                return True
            if st.get("slow_answer") and st.get("pending_response") is not None:
                st["responses"].append(st["pending_response"])
                st["pending_response"] = None
                st["responded"] = True
                return False
            return bool(st.get("generating", False))
        kind = self._kind()
        if kind == "editor":
            return (timeout or 0) >= st["editor_min_ms"]
        if kind == "send":
            return (timeout or 0) >= st["send_min_ms"]
        if kind == "response":
            if st.get("response_via_dom_only"):
                return False
            return st["responded"]
        return False

    def count(self):
        if self._kind() == "response":
            return 1 if self._page.state["responded"] else 0
        return 0

    def click(self, timeout=None):
        st = self._page.state
        if self._kind() == "editor" and st.get("editor_click_raises"):
            raise RuntimeError("click timed out waiting for actionability")
        if self._kind() == "send" and st["click_sends"]:
            self._page.do_send()

    def evaluate(self, expression, arg=None):
        return None

    def fill(self, text, timeout=None):
        if self._kind() == "editor":
            self._page.state["composer"] = text

    def inner_text(self, timeout=None):
        st = self._page.state
        if self._kind() == "editor":
            if st.get("editor_inner_text_lies"):
                return ""
            return st["composer"]
        if self._kind() == "response":
            return "banana" if st["responded"] else ""
        return ""


class _AskKeyboard:
    def __init__(self, page):
        self._page = page

    def press(self, key):
        st = self._page.state
        if key == "Enter" and st["enter_sends"] and st["composer"]:
            self._page.do_send()

    def insert_text(self, text):
        self._page.state["composer"] += text


class _AskPage:
    """A fake Gemini app page for ask(): the composer, send control
    and response element, with knobs for the loaded-shell behaviors
    (controls that answer only under patient timeouts, a send click
    swallowed by a still-disabled button, an Enter that never sends)."""

    def __init__(self, **state):
        self.url = "https://gemini.google.com/app"
        self.state = {"composer": "", "responded": False,
                      "editor_min_ms": 0, "send_min_ms": 0,
                      "click_sends": True, "enter_sends": True,
                      "dom_sends": False, "editor_inner_text_lies": False,
                      # Conversation model for the Dec 2 dialog/stale-
                      # answer tests: `responses` holds the response
                      # elements' texts in document order;
                      # `prior_response` seeds it with an earlier
                      # turn's answer; `answer_text` is what a new
                      # turn produces; `block_response` = the turn
                      # posts but its answer never renders;
                      # `dialog_on_send` = the break interstitial is
                      # served with the send and holds the answer
                      # until dismissed.
                      "responses": None, "prior_response": None,
                      "user_turns": None,
                      "answer_text": "banana", "block_response": False,
                      "dialog_up": False, "dialog_on_send": False,
                      "pending_response": None}
        self.state.update(state)
        if self.state["responses"] is None:
            prior = self.state["prior_response"]
            self.state["responses"] = [prior] if prior else []
        if self.state["user_turns"] is None:
            # A seeded prior response implies its prompt posted
            # earlier; the turn list mirrors the response list.
            self.state["user_turns"] = ["earlier prompt"] if self.state["responses"] else []
        self.keyboard = _AskKeyboard(self)

    def do_send(self):
        """A send that took: the composer empties and the turn posts.
        The answer renders immediately — unless it is blocked
        outright, or the break interstitial is up / served with the
        send, in which case it stays pending until the dialog is
        dismissed (the live Laptop VM guest pattern, Dec 2 2026).

        Knobs for the Dec 5 2026 reload-round defects:
        `clears_without_turn` — the composer empties (so the send
        "confirms") but no turn ever posts and no answer can come
        (the Laptop VM guest's round-2 send); `answer_on_reload` —
        the turn posts but its answer never renders on this page
        instance, while the reloaded instance answers normally;
        `slow_answer` — the turn posts and generation starts, but
        the answer renders only when generation ends (modeled by
        the Stop-button checks in _AskLoc.is_visible)."""
        st = self.state
        prompt_text = st["composer"]
        st["composer"] = ""
        if st.get("clears_without_turn"):
            return
        st["user_turns"].append(prompt_text)
        if st["block_response"]:
            return
        if st.get("slow_answer"):
            st["pending_response"] = st["answer_text"]
            st["gen_checks_left"] = st.get("gen_checks", 3)
            return
        if st.get("answer_on_reload") and not st.get("_reloaded"):
            return
        if st["dialog_on_send"]:
            st["dialog_up"] = True
        if st["dialog_up"]:
            st["pending_response"] = st["answer_text"]
            return
        st["responses"].append(st["answer_text"])
        st["responded"] = True

    def evaluate(self, expression, arg=None):
        import driver.engines.gemini_web as gw
        st = self.state
        if expression == gw._COMPOSER_TEXT_JS:
            return st["composer"]
        if expression == gw._DOM_SEND_JS:
            if st["dom_sends"] and st["composer"]:
                self.do_send()
                return "button"
            return "enter-event" if st["composer"] else ""
        if expression == gw._USER_TURNS_JS:
            # The reload re-render lag applies to the turn list too:
            # a just-reloaded page reads as an empty conversation
            # until its history paints in (see reload()).
            if st.get("_render_lag", 0) > 0:
                st["_render_lag"] -= 1
                return {"count": 0, "last": ""}
            turns = st["user_turns"]
            return {"count": len(turns), "last": turns[-1] if turns else ""}
        if expression == gw._RESPONSE_TEXT_JS:
            if st.get("_render_lag", 0) > 0:
                st["_render_lag"] -= 1
                return ""
            if st.get("response_via_dom_only") and st["responses"]:
                return st["responses"][-1]
            return ""
        if expression == gw._RESPONSE_COUNT_JS:
            if st.get("_render_lag", 0) > 0:
                st["_render_lag"] -= 1
                return 0
            if st.get("render_flicker"):
                # A conversation whose rendered count changes on
                # every read — the stabilization poll can never
                # settle on it.
                st["_flick"] = not st.get("_flick", False)
                return len(st["responses"]) + (1 if st["_flick"] else 0)
            return len(st["responses"])
        if expression == gw._DISMISS_DIALOG_JS:
            if st["dialog_up"]:
                st["dialog_up"] = False
                if st["pending_response"] is not None:
                    st["responses"].append(st["pending_response"])
                    st["pending_response"] = None
                    st["responded"] = True
                return "You've been chatting with Gemini for a while… Got it"
            return ""
        return None

    def locator(self, selector):
        return _AskLoc(self, selector)

    def goto(self, url, wait_until=None, timeout=None):
        self.url = url

    def bring_to_front(self):
        pass

    def reload(self, wait_until=None, timeout=None):
        # A reload clears the composer; on shells whose first load's
        # composer was inert it also wires the send (the live S24/S9+
        # failure the ask retry exists for). `reload_render_lag`
        # models the Dec 5 2026 re-render: for the first N DOM reads
        # after the reload the conversation reads as EMPTY — its
        # history has not painted in yet — and only then do the
        # pre-existing turns and responses become visible.
        self.state["composer"] = ""
        self.state["reloads"] = self.state.get("reloads", 0) + 1
        self.state["_reloaded"] = True
        if self.state.get("reload_render_lag"):
            self.state["_render_lag"] = self.state["reload_render_lag"]
        if self.state.get("heals_on_reload"):
            self.state["click_sends"] = True
        if self.state.get("heals_clears_on_reload"):
            self.state["clears_without_turn"] = False

    def wait_for_timeout(self, ms):
        pass


class GeminiAskSendConfirmTests(unittest.TestCase):
    """ask()'s send-and-confirm (Dec 2, 2026): the send is only done
    when the composer empties. On the S9+ shell the single click +
    assumed send burned the full response wait twice with the prompt
    still in the composer; these fakes pin the escalation behavior."""

    def _session(self, page):
        import driver.engines.gemini_web as gw
        session = gw.PlaywrightGeminiSession(
            profile_dir="/tmp/ask-profile", headless=True, env={}, log=lambda msg: None)
        session._ctx = object()  # pretend the browser is already open
        session._page = page
        return session

    def test_slow_send_button_still_sends(self):
        page = _AskPage(send_min_ms=2000, click_sends=True, enter_sends=False)
        session = self._session(page)
        self.assertEqual(session.ask("Reply with exactly one word: banana", timeout_s=30), "banana")

    def test_swallowed_click_escalates_to_enter(self):
        page = _AskPage(click_sends=False, enter_sends=True)
        session = self._session(page)
        self.assertEqual(session.ask("Reply with exactly one word: banana", timeout_s=30), "banana")

    def test_editor_needs_patient_pass(self):
        page = _AskPage(editor_min_ms=2000, click_sends=True)
        session = self._session(page)
        self.assertEqual(session.ask("Reply with exactly one word: banana", timeout_s=30), "banana")

    def test_unsendable_prompt_returns_empty(self):
        page = _AskPage(click_sends=False, enter_sends=False)
        session = self._session(page)
        self.assertEqual(session.ask("Reply with exactly one word: banana", timeout_s=30), "")

    def test_dom_send_rescues_swallowed_trusted_paths(self):
        page = _AskPage(click_sends=False, enter_sends=False, dom_sends=True)
        session = self._session(page)
        self.assertEqual(session.ask("Reply with exactly one word: banana", timeout_s=30), "banana")

    def test_lying_inner_text_does_not_fake_a_send(self):
        # The S9+ regression: inner_text read empty while the prompt
        # sat in the composer, so a locator-only confirm would pass
        # spuriously. The DOM read keeps the confirm honest: with no
        # send path working, ask() must return "" — promptly, not
        # after a full response wait on a turn that never began.
        page = _AskPage(editor_inner_text_lies=True, click_sends=False,
                        enter_sends=False, dom_sends=False)
        session = self._session(page)
        self.assertEqual(session.ask("Reply with exactly one word: banana", timeout_s=30), "")

    def test_lying_inner_text_still_confirms_a_real_send(self):
        page = _AskPage(editor_inner_text_lies=True, click_sends=True)
        session = self._session(page)
        self.assertEqual(session.ask("Reply with exactly one word: banana", timeout_s=30), "banana")

    def test_response_read_via_dom_when_locators_blind(self):
        # The response renders but locator reads never see it (the
        # starved-renderer S9+ case): the DOM read still extracts it.
        page = _AskPage(click_sends=True, response_via_dom_only=True)
        session = self._session(page)
        self.assertEqual(session.ask("Reply with exactly one word: banana", timeout_s=30), "banana")

    def test_editor_click_timeout_falls_back_to_dom_focus(self):
        page = _AskPage(editor_click_raises=True, click_sends=True)
        session = self._session(page)
        self.assertEqual(session.ask("Reply with exactly one word: banana", timeout_s=30), "banana")

    def test_reload_round_rescues_inert_composer(self):
        # Round 1: no send path works (the post-login inert composer).
        # The ask reloads the app; round 2's composer sends.
        page = _AskPage(click_sends=False, enter_sends=False, dom_sends=False,
                        heals_on_reload=True)
        session = self._session(page)
        self.assertEqual(session.ask("Reply with exactly one word: banana", timeout_s=30), "banana")


class GeminiAskDialogAndStaleAnswerTests(unittest.TestCase):
    """The Dec 2, 2026 Laptop VM guest defects: (1) Gemini's "Try a
    short break" interstitial gates a sent turn's answer — the ask
    loop must dismiss it and log the dismissal; (2) a blocked turn
    must return "" — never the previous turn's answer, which the
    longest-match response read + deadline return used to hand back
    (the primes list for a "banana" ask)."""

    def _session(self, page, log=None):
        import driver.engines.gemini_web as gw
        session = gw.PlaywrightGeminiSession(
            profile_dir="/tmp/ask-profile", headless=True, env={},
            log=log if log is not None else (lambda msg: None))
        session._ctx = object()  # pretend the browser is already open
        session._page = page
        return session

    def _fast_clock(self):
        import itertools
        ticks = itertools.count(1000.0, 2.0)
        time_patcher = mock.patch("time.time", side_effect=lambda: next(ticks))
        sleep_patcher = mock.patch("time.sleep", side_effect=lambda s: None)
        time_patcher.start()
        sleep_patcher.start()
        self.addCleanup(time_patcher.stop)
        self.addCleanup(sleep_patcher.stop)

    def test_break_dialog_dismissed_during_wait(self):
        # The interstitial is served with the send and holds the
        # answer; the wait's poll dismisses it, the answer renders,
        # and the dismissal is logged.
        logs = []
        page = _AskPage(dialog_on_send=True, click_sends=True)
        session = self._session(page, log=logs.append)
        self.assertEqual(session.ask("Reply with exactly one word: banana", timeout_s=30), "banana")
        self.assertTrue(any("dismissed a blocking dialog" in line for line in logs),
                        f"no dismissal logged: {logs}")

    def test_blocked_turn_never_returns_previous_answer(self):
        # The conversation already holds a longer earlier answer;
        # the new turn posts but is never answered. ask must return
        # "" (after its retry round), not the earlier text.
        page = _AskPage(prior_response="2, 3, 5, 7, 11, 13, 17, 19, 23, 29",
                        response_via_dom_only=True, block_response=True,
                        click_sends=True)
        session = self._session(page)
        self._fast_clock()
        self.assertEqual(session.ask("Reply with exactly one word: banana", timeout_s=30), "")

    def test_await_returns_fresh_answer_not_baseline(self):
        page = _AskPage(prior_response="the primes list", response_via_dom_only=True)
        page.state["responses"].append("fresh answer")
        session = self._session(page)
        self._fast_clock()
        self.assertEqual(session._await_response(10, baseline=(1, "the primes list")),
                         "fresh answer")

    def test_await_identical_repeat_answer_still_counts(self):
        # "banana" after "banana": the text matches the baseline,
        # but the response ELEMENT is new (count grew), so the wait
        # must accept it — the count gate, not text identity, is
        # what separates a repeat from a stale read.
        page = _AskPage(prior_response="banana", response_via_dom_only=True)
        page.state["responses"].append("banana")
        session = self._session(page)
        self._fast_clock()
        self.assertEqual(session._await_response(10, baseline=(1, "banana")), "banana")

    def test_await_blocked_turn_returns_empty_at_deadline(self):
        page = _AskPage(prior_response="the primes list", response_via_dom_only=True)
        session = self._session(page)
        self._fast_clock()
        self.assertEqual(session._await_response(10, baseline=(1, "the primes list")), "")


class GeminiAskReloadRoundStaleAnswerTests(unittest.TestCase):
    """The Dec 5, 2026 Laptop VM guest failure, end to end: round 1's
    turn generated past its cap, the reload round's baseline snapshot
    was taken before the conversation re-rendered (so the previous
    turn's "4" registered as fresh), and the round-2 send's composer
    cleared while no turn ever posted — ask returned "4" for
    "What is 3+3?" with ok:true. The three-part fix pinned here:
    (1) the reload round waits for the conversation to settle before
    snapshotting its baseline, and does not send at all when it
    never settles; (2) a confirmed send must be followed by a turn
    actually starting, else the round is unanswered; (3) a turn that
    is still generating is never reloaded over."""

    def _session(self, page, log=None):
        import driver.engines.gemini_web as gw
        session = gw.PlaywrightGeminiSession(
            profile_dir="/tmp/ask-profile", headless=True, env={},
            log=log if log is not None else (lambda msg: None))
        session._ctx = object()  # pretend the browser is already open
        session._page = page
        return session

    def _fast_clock(self):
        import itertools
        ticks = itertools.count(1000.0, 2.0)
        time_patcher = mock.patch("time.time", side_effect=lambda: next(ticks))
        sleep_patcher = mock.patch("time.sleep", side_effect=lambda s: None)
        time_patcher.start()
        sleep_patcher.start()
        self.addCleanup(time_patcher.stop)
        self.addCleanup(sleep_patcher.stop)

    def test_reload_round_never_returns_previous_turns_answer(self):
        # The exact Dec 5 shape: the conversation holds turn 1's "4";
        # every send clears the composer but posts no turn; the
        # reload's history paints in late. ask must return "" — on
        # the pre-fix code this returned "4".
        page = _AskPage(prior_response="4", response_via_dom_only=True,
                        clears_without_turn=True, reload_render_lag=6)
        session = self._session(page)
        self._fast_clock()
        self.assertEqual(session.ask("What is 3+3?", timeout_s=120), "")
        # The baseline round 2 finally sent against was the SETTLED
        # conversation (turn 1's answer included), not the transient
        # empty read the lag opened with.
        self.assertEqual(session._last_baseline, (1, "4"))
        self.assertEqual(page.state.get("reloads", 0), 1)

    def test_reload_round_answers_once_conversation_settles(self):
        # Same lag, but the reloaded instance's send works: round 1
        # clears without posting (fails the turn check), round 2
        # waits out the paint-in, sends for real, and returns the
        # NEW turn's own answer.
        page = _AskPage(prior_response="4", answer_text="6",
                        response_via_dom_only=True,
                        clears_without_turn=True, heals_clears_on_reload=True,
                        reload_render_lag=4)
        session = self._session(page)
        self._fast_clock()
        self.assertEqual(session.ask("What is 3+3?", timeout_s=120), "6")
        self.assertEqual(page.state.get("reloads", 0), 1)

    def test_stabilization_waits_out_render_lag(self):
        page = _AskPage(prior_response="4", response_via_dom_only=True,
                        reload_render_lag=6)
        session = self._session(page)
        self._fast_clock()
        page.reload()
        self.assertEqual(session._wait_for_conversation_stable(deadline_s=60), (1, "4"))

    def test_stabilization_fails_closed_when_never_settled(self):
        # A conversation whose rendered count changes on every read
        # never settles: the stabilization gives up (None) and the
        # reload round then refuses to send at all — no turn is
        # posted against an untrusted baseline.
        page = _AskPage(prior_response="4", response_via_dom_only=True,
                        render_flicker=True, clears_without_turn=True)
        session = self._session(page)
        self._fast_clock()
        self.assertIsNone(session._wait_for_conversation_stable(deadline_s=30))
        self.assertEqual(session.ask("What is 3+3?", timeout_s=120), "")
        self.assertEqual(page.state.get("reloads", 0), 1)
        self.assertEqual(page.state["user_turns"], ["earlier prompt"])

    def test_no_reload_while_turn_still_generating(self):
        # Round 1's turn posts but its answer never renders, and the
        # page is still generating when the round gives up: ask must
        # NOT reload (the reload would tear the live stream down) —
        # it ends with an honest "" and zero reloads.
        page = _AskPage(prior_response="4", response_via_dom_only=True,
                        block_response=True, generating=True)
        session = self._session(page)
        self._fast_clock()
        self.assertEqual(session.ask("What is 3+3?", timeout_s=30), "")
        self.assertEqual(page.state.get("reloads", 0), 0)

    def test_live_turn_answer_collected_without_reload(self):
        # The slow-generation case the no-reload rule protects: the
        # round-1 turn is still streaming at its cap, then finishes.
        # ask waits on the live turn (never reloads) and returns its
        # own answer when it lands.
        page = _AskPage(prior_response="4", answer_text="6",
                        response_via_dom_only=True, slow_answer=True,
                        gen_checks=3)
        session = self._session(page)
        self._fast_clock()
        self.assertEqual(session.ask("What is 3+3?", timeout_s=300), "6")
        self.assertEqual(page.state.get("reloads", 0), 0)


@unittest.skipIf(os.name == "nt", "X11 display handling is POSIX-only")
class GeminiEnsureDisplayTests(unittest.TestCase):
    """_ensure_display's stale-socket handling (Dec 2, 2026): a dead
    X server's leftover socket file must not suppress the Xvfb start
    (the tablet's X99 died hours before the panel's first launch and
    every headed launch failed against the missing display)."""

    def _session(self, display):
        import driver.engines.gemini_web as gw
        return gw.PlaywrightGeminiSession(
            profile_dir="/tmp/x-profile", headless=False,
            env={"DISPLAY": display}, log=lambda msg: None)

    def test_x_socket_live(self):
        import socket as socket_mod
        import driver.engines.gemini_web as gw
        path = "/tmp/test-x-live.sock"
        srv = socket_mod.socket(socket_mod.AF_UNIX, socket_mod.SOCK_STREAM)
        try:
            srv.bind(path)
            srv.listen(1)
            self.assertTrue(gw.PlaywrightGeminiSession._x_socket_live(path))
        finally:
            srv.close()
            os.unlink(path)
        plain = "/tmp/test-x-plain.sock"
        with open(plain, "w") as fh:
            fh.write("")
        try:
            self.assertFalse(gw.PlaywrightGeminiSession._x_socket_live(plain))
        finally:
            os.unlink(plain)
        self.assertFalse(gw.PlaywrightGeminiSession._x_socket_live("/tmp/test-x-missing.sock"))

    def test_stale_socket_cleared_and_xvfb_started(self):
        import shutil
        import subprocess
        from unittest import mock
        os.makedirs("/tmp/.X11-unix", exist_ok=True)
        sock = "/tmp/.X11-unix/X77"
        with open(sock, "w") as fh:
            fh.write("")
        popen_calls = []
        try:
            with mock.patch.object(shutil, "which", return_value="/usr/bin/Xvfb"), \
                 mock.patch.object(subprocess, "Popen", side_effect=lambda *a, **k: popen_calls.append(a)), \
                 mock.patch("time.sleep", lambda s: None):
                self._session(":77")._ensure_display()
            self.assertFalse(os.path.exists(sock))
            self.assertEqual(len(popen_calls), 1)
            self.assertEqual(popen_calls[0][0][:2], ["Xvfb", ":77"])
        finally:
            if os.path.exists(sock):
                os.unlink(sock)

    def test_live_socket_left_alone(self):
        import socket as socket_mod
        import subprocess
        from unittest import mock
        os.makedirs("/tmp/.X11-unix", exist_ok=True)
        sock = "/tmp/.X11-unix/X78"
        srv = socket_mod.socket(socket_mod.AF_UNIX, socket_mod.SOCK_STREAM)
        popen_calls = []
        try:
            srv.bind(sock)
            srv.listen(1)
            with mock.patch.object(subprocess, "Popen", side_effect=lambda *a, **k: popen_calls.append(a)):
                self._session(":78")._ensure_display()
            self.assertEqual(popen_calls, [])
            self.assertTrue(os.path.exists(sock))
        finally:
            srv.close()
            if os.path.exists(sock):
                os.unlink(sock)


class GeminiLoginPageNavigationTests(unittest.TestCase):
    """login_page()'s follow-the-Sign-in-control step (Dec 2, 2026):
    skipped entirely while the flow sits on the Google sign-in page
    (navigating back to the app would destroy the flow), retried on
    the app page so a first attempt made while the guest shell was
    transiently broken does not strand later logins."""

    class _Loc:
        def __init__(self, page, selector):
            self._page = page
            self._selector = selector

        @property
        def first(self):
            return self

        def is_visible(self, timeout=None):
            return self._page.visible(self._selector)

        def click(self, timeout=None):
            self._page.clicked.append(self._selector)

    class _Page:
        def __init__(self, url, visible_fn):
            self.url = url
            self._visible_fn = visible_fn
            self.clicked = []

        def locator(self, selector):
            return GeminiLoginPageNavigationTests._Loc(self, selector)

        def visible(self, selector):
            return self._visible_fn(selector)

        def wait_for_timeout(self, ms):
            pass

    def _session(self, page):
        import driver.engines.gemini_web as gw
        session = gw.PlaywrightGeminiSession(
            profile_dir="/tmp/probe-profile", headless=True, env={}, log=lambda msg: None)
        session._ctx = object()
        session._page = page
        session._goto_calls = 0

        def _goto():
            session._goto_calls += 1

        session._goto_app = _goto
        return session

    def test_accounts_page_is_left_alone(self):
        page = self._Page("https://accounts.google.com/v3/signin/identifier", lambda sel: False)
        session = self._session(page)
        adapter = session.login_page()
        self.assertIsNotNone(adapter)
        self.assertEqual(session._goto_calls, 0)
        self.assertEqual(page.clicked, [])

    def test_app_page_signed_out_clicks_sign_in(self):
        page = self._Page(
            "https://gemini.google.com/app",
            lambda sel: "ServiceLogin" in sel or sel.startswith("a:text-is"),
        )
        session = self._session(page)
        session.login_page()
        self.assertTrue(page.clicked)

    def test_broken_shell_reloads_then_clicks_sign_in(self):
        # The proot Chromium's first load can render the degraded
        # 'Couldn't connect' shell: no Sign in control, only Reload.
        # After Reload the full guest shell (with the control) lands.
        import itertools

        state = {"reloaded": False}

        def visible(sel):
            if sel == ":text-is('Reload')":
                return not state["reloaded"]
            if "ServiceLogin" in sel:
                return state["reloaded"]
            return False

        page = self._Page("https://gemini.google.com/app", visible)
        real_locator = page.locator

        def locator(sel):
            loc = real_locator(sel)
            if sel == ":text-is('Reload')":
                real_click = loc.click

                def click(timeout=None):
                    state["reloaded"] = True
                    return real_click(timeout=timeout)

                loc.click = click
            return loc

        page.locator = locator
        session = self._session(page)
        ticks = itertools.count(1000.0, 10.0)
        with mock.patch("time.time", side_effect=lambda: next(ticks)):
            session.login_page()
        self.assertEqual(page.clicked[0], ":text-is('Reload')")
        self.assertTrue(any("ServiceLogin" in sel for sel in page.clicked[1:]))


class GeminiWorkerHolderTests(unittest.TestCase):
    """The worker's session holder caches the login page (a flow's
    page ops must not re-run the navigation step mid-flow) — but only
    when the navigation demonstrably took. A cached first attempt
    made while the app page was broken stranded every later login
    for the daemon's life (S24, Dec 2 2026)."""

    class _StubPage:
        def __init__(self, url):
            self.url = url

    class _StubSession:
        def __init__(self, url, signed=False):
            self.calls = 0
            self._page = GeminiWorkerHolderTests._StubPage(url)
            self._signed = signed

        def login_page(self):
            self.calls += 1
            return object()

        def signed_in(self):
            return self._signed

    def _holder(self, url, signed=False):
        import driver.engines.gemini_web_worker as gww

        stub = self._StubSession(url, signed)
        return gww._SessionHolder(stub), stub

    def test_caches_once_navigation_reached_signin_page(self):
        holder, stub = self._holder("https://accounts.google.com/v3/signin/identifier")
        holder.login_page()
        holder.login_page()
        self.assertEqual(stub.calls, 1)

    def test_caches_when_session_already_signed_in(self):
        holder, stub = self._holder("https://gemini.google.com/app", signed=True)
        holder.login_page()
        holder.login_page()
        self.assertEqual(stub.calls, 1)

    def test_retries_when_navigation_did_not_take(self):
        holder, stub = self._holder("https://gemini.google.com/app", signed=False)
        holder.login_page()
        holder.login_page()
        self.assertEqual(stub.calls, 2)


@unittest.skipIf(os.name == "nt", "the worker daemon serves a Unix socket (POSIX-only route)")
class GeminiWorkerDaemonRobustnessTests(unittest.TestCase):
    """The resident daemon must survive a client that vanishes
    mid-request: the error reply to a dead socket raised BrokenPipeError
    out of the accept loop and killed the daemon (and its browser
    session) on the S24, Dec 2 2026. (The test itself was de-flaked on
    Dec 4 2026 — it had raced the daemon's bind/listen gap and guessed
    the daemon's progress with a fixed sleep; see the comments inside
    the test.)"""

    def test_dead_client_does_not_kill_the_daemon(self):
        import socket as socket_mod
        import threading
        import time

        import driver.engines.gemini_web_worker as gww

        class _StubSession:
            def __init__(self):
                # Set the moment the doomed dispatch has run, so the
                # test can wait until the daemon has actually taken the
                # dead client's request — and is about to attempt the
                # error reply to a socket whose owner is gone — instead
                # of guessing that moment with a fixed sleep.
                self.dispatch_ran = threading.Event()

            def open(self):
                return None

            def signed_in(self):
                time.sleep(0.3)  # let the client finish vanishing
                self.dispatch_ran.set()
                raise RuntimeError("boom")

            def close(self):
                return None

        def connect_when_listening(path, deadline_s=10):
            # The socket FILE appears at bind(), a moment before the
            # daemon thread calls listen() (a chmod sits between them);
            # a connect() landing in that window is refused with
            # ECONNREFUSED even though the daemon is perfectly healthy.
            # That bind/listen gap was this test's flake on the Mint VM
            # (Dec 2 2026: intermittent ConnectionRefusedError, passing
            # on rerun): the old code waited only for the file to exist
            # and then connected exactly once, so the refusal failed
            # the test. Retry until the daemon is actually accepting,
            # bounded by a deadline: here a refused connect means "not
            # listening YET", never "daemon dead" — daemon death is
            # what the request/response exchanges below prove or
            # disprove, and if the daemon really never comes up this
            # helper re-raises the last error at the deadline and the
            # test still fails, as it should.
            deadline = time.time() + deadline_s
            while True:
                sock = socket_mod.socket(socket_mod.AF_UNIX, socket_mod.SOCK_STREAM)
                try:
                    sock.connect(path)
                    return sock
                except OSError:
                    sock.close()
                    if time.time() >= deadline:
                        raise
                    time.sleep(0.025)

        stub = _StubSession()
        holder = gww._SessionHolder(stub)
        sock_path = os.path.join(self._tmp_dir(), "gw.sock")
        thread = threading.Thread(target=gww._serve_socket, args=(holder, sock_path), daemon=True)
        thread.start()

        # Client 1: ask a question whose dispatch raises, then vanish
        # without reading the reply.
        gone = connect_when_listening(sock_path)
        gone.sendall(b'{"id": 1, "op": "signed_in"}\n')
        gone.close()
        # Wait until the daemon has run the doomed dispatch. Its very
        # next step is the error reply to client 1's dead socket — the
        # exact send that used to kill the daemon — and the accept loop
        # serves connections strictly one at a time, so it cannot
        # answer client 2 before it has survived that send. The old
        # fixed sleep(0.8) here guessed at this timing; on a loaded
        # machine the guess and the daemon's progress could drift
        # apart, which is the second half of the original flake.
        self.assertTrue(stub.dispatch_ran.wait(timeout=10))

        # Client 2: the daemon must still be serving.
        alive = connect_when_listening(sock_path)
        alive.settimeout(10)
        alive.sendall(b'{"id": 2, "op": "open"}\n')
        buf = b""
        while b"\n" not in buf:
            chunk = alive.recv(4096)
            self.assertTrue(chunk)
            buf += chunk
        alive.close()
        reply = json.loads(buf.split(b"\n")[0])
        self.assertTrue(reply["ok"])
        self.assertTrue(reply["result"])

        # Clean stop so the thread and socket file go away.
        stop = connect_when_listening(sock_path)
        stop.settimeout(10)
        stop.sendall(b'{"id": 3, "op": "shutdown"}\n')
        stop.recv(4096)
        stop.close()
        thread.join(timeout=10)
        self.assertFalse(thread.is_alive())

    def _tmp_dir(self):
        import tempfile

        return tempfile.mkdtemp(prefix="panel-daemon-test-")


class GeminiDaemonCallRetryTests(unittest.TestCase):
    """_DaemonSession._call's retry (Dec 2, 2026): read-only ops
    re-send once after _ensure_daemon (the daemon may have died
    between panel processes), but ask must NOT — a timed-out ask is
    still running in the daemon, and the re-send queued a duplicate
    behind it while the caller burned a second full window and then
    reported the healthy daemon unreachable."""

    def _session(self):
        import driver.engines.gemini_browser_engine as gbe
        session = gbe._DaemonSession([], "/tmp/no-such-daemon.sock", lambda msg: None)
        calls = {"roundtrip": 0, "ensure": 0}

        def failing_roundtrip(payload, timeout):
            calls["roundtrip"] += 1
            raise TimeoutError("timed out")

        session._roundtrip = failing_roundtrip
        session._ensure_daemon = lambda: calls.__setitem__("ensure", calls["ensure"] + 1)
        return session, calls

    def test_ask_is_not_retried_on_timeout(self):
        session, calls = self._session()
        with self.assertRaises(RuntimeError):
            session.ask("hello", timeout_s=30)
        self.assertEqual(calls["roundtrip"], 1)

    def test_readonly_op_is_retried_once(self):
        session, calls = self._session()
        with self.assertRaises(RuntimeError):
            session.signed_in()
        self.assertEqual(calls["roundtrip"], 2)
        self.assertEqual(calls["ensure"], 1)


@unittest.skipIf(os.name == "nt", "the worker daemon serves a Unix socket (POSIX-only route)")
class GeminiDaemonTests(unittest.TestCase):
    """The resident worker daemon (Dec 2, 2026): with worker_daemon on,
    the engine attaches to a long-lived worker over a Unix socket
    instead of a per-process browser, so the session survives panel
    processes. Two engine instances must be served by the SAME daemon
    (the fake's ask counter proves it), and an engine's close() must
    not end the daemon."""

    def setUp(self):
        import driver.engines.gemini_browser_engine as gbe
        self.gbe = gbe
        self._orig_factory = gbe.create_session

        def forbidden(cfg, log):
            raise AssertionError("standard factory must not run in daemon mode")

        gbe.create_session = forbidden
        self._env = mock.patch.dict(os.environ, {"PANEL_CREDENTIALS": EMPTY_CONF})
        self._env.start()
        self._tmp = tempfile.mkdtemp(prefix="panel-daemon-")
        self._sock = os.path.join(self._tmp, "worker.sock")

    def tearDown(self):
        self._shutdown_daemon()
        self.gbe.create_session = self._orig_factory
        self._env.stop()

    def _shutdown_daemon(self):
        import socket as socket_mod
        if not os.path.exists(self._sock):
            return
        try:
            with socket_mod.socket(socket_mod.AF_UNIX, socket_mod.SOCK_STREAM) as sock:
                sock.settimeout(5)
                sock.connect(self._sock)
                sock.sendall(b'{"id": 1, "op": "shutdown"}\n')
                sock.recv(4096)
        except OSError:
            pass

    def _engine(self, worker_mode="signedin"):
        cfg = fake_config()["gemini"]
        cfg["browser"] = {
            "profile_dir": "/tmp/fake-gemini-profile",
            "headless": True, "env": {}, "login_timeout_s": 5,
            "worker_daemon": True,
            "worker_socket": self._sock,
            "worker_command": [sys.executable,
                               os.path.join(HERE, "fake_gemini_daemon.py"), worker_mode],
            "route_state_file": os.path.join(self._tmp, "route.json"),
        }
        return self.gbe.GeminiBrowserEngine(cfg, lambda msg: None)

    def test_daemon_shared_across_engine_instances(self):
        first = self._engine()
        st = first.status()
        self.assertEqual(st["state"], "ready")
        self.assertEqual(st["route"], "failsafe:browser")
        res = first.ask("one?")
        self.assertIn("#1", res["answer"])
        first.close()  # must NOT stop the daemon

        second = self._engine()
        self.assertEqual(second.status()["state"], "ready")
        res = second.ask("two?")
        self.assertIn("#2", res["answer"])  # same daemon process served both
        second.close()

    def test_login_totp_through_daemon(self):
        conf = write_conf(
            "GeminiLogin='fake@fakemail.com'\n"
            "GeminiPass='notrealfakepass'\n"
            "GeminiUseLoginWithGoogle=true\n"
            "GeminiUse2FAGoogle=2\n"
            f"GeminiTotpCommand='\"{sys.executable}\" -c print(123456)'\n"
        )
        with mock.patch.dict(os.environ, {"PANEL_CREDENTIALS": conf}):
            engine = self._engine(worker_mode="totp")
            res = engine.login()
            engine.close()
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["route"], "failsafe:browser")


class GeminiRoutingTests(unittest.TestCase):
    """GeminiUseAPI: true = API first, browser ONLY on auth failure;
    false = browser directly."""

    def setUp(self):
        import driver.engines.gemini_browser_engine as gbe
        from fake_gemini_web import FakeGeminiSession
        self.gbe = gbe
        self.session = FakeGeminiSession()
        self._orig_factory = gbe.create_session
        gbe.create_session = lambda cfg, log: self.session

    def tearDown(self):
        self.gbe.create_session = self._orig_factory

    def _panel(self, conf_text):
        path = write_conf(conf_text)
        env = mock.patch.dict(os.environ, {"PANEL_CREDENTIALS": path})
        env.start()
        self.addCleanup(env.stop)
        panel = Panel(config=fake_config())
        self.addCleanup(panel.close)
        return panel

    def test_api_route_by_default(self):
        panel = self._panel("# nothing set\n")
        res = panel.ask_gemini("Reply with exactly one word: banana")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["route"], "api")
        self.assertIn("FAKE GEMINI ANSWER", res["answer"])
        self.assertEqual(self.session.asked, [])  # browser never touched

    def test_fallback_on_missing_key(self):
        panel = self._panel("# nothing set\n")
        res = panel.ask_gemini("NOKEY please")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["route"], "browser")
        self.assertIn("FAKE BROWSER ANSWER", res["answer"])
        self.assertIn("no gemini api key", res["api_error"])

    def test_fallback_on_rejected_key(self):
        panel = self._panel("# nothing set\n")
        res = panel.ask_gemini("BADKEY please")
        self.assertEqual(res["route"], "browser")
        self.assertIn("api_error", res)

    def test_no_fallback_on_quota(self):
        panel = self._panel("# nothing set\n")
        res = panel.ask_gemini("RATEME please")
        self.assertEqual(res["status"], "unavailable")
        self.assertEqual(res["route"], "api")
        self.assertNotIn("api_error", res)
        self.assertEqual(self.session.asked, [])

    def test_browser_direct_when_use_api_false(self):
        panel = self._panel("GeminiUseAPI=false\n")
        res = panel.ask_gemini("Reply with exactly one word: banana")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["route"], "browser")
        self.assertIn("FAKE BROWSER ANSWER", res["answer"])

    def test_status_browser_route_when_use_api_false(self):
        panel = self._panel("GeminiUseAPI=false\n")
        st = panel.panel_status()
        self.assertEqual(st["gemini"]["state"], "ready")
        self.assertEqual(st["gemini"]["route"], "browser")

    def test_status_falls_back_when_api_cannot_authenticate(self):
        fd, path = tempfile.mkstemp(suffix=".py")
        with os.fdopen(fd, "w") as fh:
            fh.write(
                "import sys\n"
                "DEFAULT_MODEL = 'fake'\n"
                "def cmd_models():\n"
                "    print('error: no gemini api key configured', file=sys.stderr)\n"
                "    return 1\n"
                "def cmd_ask(model, prompt):\n"
                "    print('error: no gemini api key configured', file=sys.stderr)\n"
                "    return 1\n"
            )
        cfg = fake_config()
        cfg["gemini"]["script"] = path
        conf = write_conf("# nothing set\n")
        with mock.patch.dict(os.environ, {"PANEL_CREDENTIALS": conf}):
            panel = Panel(config=cfg)
            try:
                st = panel.panel_status()
            finally:
                panel.close()
        self.assertEqual(st["gemini"]["route"], "browser")
        self.assertEqual(st["gemini"]["state"], "ready")
        self.assertIn("failed to authenticate", st["gemini"]["detail"])


class GeminiRouteModeTests(unittest.TestCase):
    """GeminiRoute (Dec 2, 2026): 'browser-first' = browser serves first,
    API is the fallback on any browser-route failure; 'both' = both
    routes are asked and both answers come back labeled. GeminiUseAPI
    keeps its exact meaning: false = browser directly, GeminiRoute not
    consulted; an absent GeminiRoute = api-first (today's behavior)."""

    def setUp(self):
        import driver.engines.gemini_browser_engine as gbe
        self.gbe = gbe
        self._orig_factory = gbe.create_session
        self.session = None
        gbe.create_session = lambda cfg, log: self.session

    def tearDown(self):
        self.gbe.create_session = self._orig_factory

    def _panel(self, conf_text, session=None):
        from fake_gemini_web import FakeGeminiSession
        self.session = session if session is not None else FakeGeminiSession()
        path = write_conf(conf_text)
        env = mock.patch.dict(os.environ, {"PANEL_CREDENTIALS": path})
        env.start()
        self.addCleanup(env.stop)
        panel = Panel(config=fake_config())
        self.addCleanup(panel.close)
        return panel

    # -- browser-first ------------------------------------------------------

    def test_browser_first_success_api_never_called(self):
        panel = self._panel("GeminiRoute='browser-first'\n")
        res = panel.ask_gemini("Reply with exactly one word: banana")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["route"], "browser")
        self.assertIn("FAKE BROWSER ANSWER", res["answer"])
        self.assertNotIn("FAKE GEMINI ANSWER", res["answer"])
        self.assertEqual(self.session.asked, ["Reply with exactly one word: banana"])
        self.assertNotIn("browser_error", res)

    def test_browser_first_falls_back_when_browser_needs_signin(self):
        from fake_gemini_web import FakeGeminiSession
        panel = self._panel("GeminiRoute='browser-first'\n",
                            session=FakeGeminiSession(signed_in=False))
        res = panel.ask_gemini("Reply with exactly one word: banana")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["route"], "api")
        self.assertIn("FAKE GEMINI ANSWER", res["answer"])
        self.assertIn("browser_error", res)
        self.assertIn("no signed-in Gemini web session", res["browser_error"])

    def test_browser_first_falls_back_when_browser_gives_no_answer(self):
        from fake_gemini_web import FakeGeminiSession
        panel = self._panel("GeminiRoute='browser-first'\n",
                            session=FakeGeminiSession(answer=""))
        res = panel.ask_gemini("Reply with exactly one word: banana")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["route"], "api")
        self.assertIn("FAKE GEMINI ANSWER", res["answer"])
        self.assertIn("browser_error", res)

    # -- both ---------------------------------------------------------------

    def test_both_returns_two_labeled_answers(self):
        panel = self._panel("GeminiRoute='both'\n")
        res = panel.ask_gemini("Reply with exactly one word: banana")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["route"], "both")
        self.assertIn("[Gemini — API route]", res["answer"])
        self.assertIn("FAKE GEMINI ANSWER", res["answer"])
        self.assertIn("[Gemini — browser route]", res["answer"])
        self.assertIn("FAKE BROWSER ANSWER", res["answer"])
        self.assertIsNone(res["error"])
        by_route = res["answers_by_route"]
        self.assertEqual(by_route["api"]["status"], "ok")
        self.assertIn("FAKE GEMINI ANSWER", by_route["api"]["answer"])
        self.assertEqual(by_route["browser"]["status"], "ok")
        self.assertIn("FAKE BROWSER ANSWER", by_route["browser"]["answer"])
        self.assertEqual(self.session.asked, ["Reply with exactly one word: banana"])

    def test_both_browser_failure_returns_api_answer_with_note(self):
        from fake_gemini_web import FakeGeminiSession
        panel = self._panel("GeminiRoute='both'\n",
                            session=FakeGeminiSession(signed_in=False))
        res = panel.ask_gemini("Reply with exactly one word: banana")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["route"], "both")
        self.assertIn("FAKE GEMINI ANSWER", res["answer"])
        self.assertIn("the browser route failed", res["answer"])
        self.assertNotIn("FAKE BROWSER ANSWER", res["answer"])
        self.assertEqual(res["answers_by_route"]["browser"]["status"], "needs_signin")
        self.assertEqual(res["answers_by_route"]["api"]["status"], "ok")

    def test_both_api_failure_returns_browser_answer_with_note(self):
        panel = self._panel("GeminiRoute='both'\n")
        res = panel.ask_gemini("NOKEY please")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["route"], "both")
        self.assertIn("FAKE BROWSER ANSWER", res["answer"])
        self.assertIn("the API route failed", res["answer"])
        self.assertNotIn("FAKE GEMINI ANSWER", res["answer"])
        self.assertEqual(res["answers_by_route"]["api"]["status"], "unavailable")
        self.assertEqual(res["answers_by_route"]["browser"]["status"], "ok")

    def test_both_failure_note_is_one_line_full_error_kept_per_route(self):
        # A browser engine error can be a multi-line launch log (seen live
        # on the S10). The note in the answer must stay one plain line;
        # the full error remains available in answers_by_route.
        from fake_gemini_web import FakeGeminiSession

        class ExplodingSession(FakeGeminiSession):
            def ask(self, prompt, timeout_s=300):
                raise RuntimeError("kaboom first line\nSECOND LINE SHOULD NOT LEAK\nthird line")

        panel = self._panel("GeminiRoute='both'\n", session=ExplodingSession())
        res = panel.ask_gemini("Reply with exactly one word: banana")
        self.assertEqual(res["status"], "ok")
        self.assertIn("FAKE GEMINI ANSWER", res["answer"])
        self.assertIn("the browser route failed (browser session failed: kaboom first line)", res["answer"])
        self.assertNotIn("SECOND LINE SHOULD NOT LEAK", res["answer"])
        self.assertIn("SECOND LINE SHOULD NOT LEAK", res["answers_by_route"]["browser"]["error"])

    def test_both_both_routes_fail_is_an_honest_error(self):
        from fake_gemini_web import FakeGeminiSession
        panel = self._panel("GeminiRoute='both'\n",
                            session=FakeGeminiSession(signed_in=False))
        res = panel.ask_gemini("NOKEY please")
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["route"], "both")
        self.assertIsNone(res["answer"])
        self.assertIn("both Gemini routes failed", res["error"])

    # -- precedence / defaults ----------------------------------------------

    def test_use_api_false_overrides_route_both(self):
        # GeminiUseAPI=false keeps its exact meaning — browser directly,
        # the API is never attempted — whatever GeminiRoute says.
        panel = self._panel("GeminiUseAPI=false\nGeminiRoute='both'\n")
        res = panel.ask_gemini("Reply with exactly one word: banana")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["route"], "browser")
        self.assertIn("FAKE BROWSER ANSWER", res["answer"])
        self.assertNotIn("answers_by_route", res)

    def test_explicit_api_first_matches_default(self):
        panel = self._panel("GeminiRoute='api-first'\n")
        res = panel.ask_gemini("Reply with exactly one word: banana")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["route"], "api")
        self.assertIn("FAKE GEMINI ANSWER", res["answer"])
        self.assertEqual(self.session.asked, [])  # browser never touched


class GeminiRaisedAuthFailureTests(unittest.TestCase):
    """The REAL vendored gemini.py raises operational errors from
    cmd_ask/cmd_models (only its CLI wrappers print them). A rejected
    API key therefore reaches the adapter as a raised HTTPError whose
    response body carries 'API key not valid' — the panel must still
    classify it as an authentication failure and fall back to the
    browser route, while a raised quota error must NOT fall back."""

    def setUp(self):
        import driver.engines.gemini_browser_engine as gbe
        from fake_gemini_web import FakeGeminiSession
        self.gbe = gbe
        self.session = FakeGeminiSession()
        self._orig_factory = gbe.create_session
        gbe.create_session = lambda cfg, log: self.session

    def tearDown(self):
        self.gbe.create_session = self._orig_factory

    def _panel(self):
        cfg = fake_config()
        cfg["gemini"]["script"] = FAKE_GEMINI_RAISES
        conf = write_conf("# nothing set\n")
        env = mock.patch.dict(os.environ, {"PANEL_CREDENTIALS": conf})
        env.start()
        self.addCleanup(env.stop)
        panel = Panel(config=cfg)
        self.addCleanup(panel.close)
        return panel

    def test_ask_falls_back_when_key_rejected_by_raise(self):
        panel = self._panel()
        res = panel.ask_gemini("hello")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["route"], "browser")
        self.assertIn("API key not valid", res["api_error"])

    def test_status_falls_back_when_key_rejected_by_raise(self):
        panel = self._panel()
        st = panel.panel_status()
        self.assertEqual(st["gemini"]["route"], "browser")
        self.assertEqual(st["gemini"]["state"], "ready")
        self.assertIn("failed to authenticate", st["gemini"]["detail"])

    def test_no_fallback_when_raised_error_is_quota(self):
        panel = self._panel()
        res = panel.ask_gemini("RATEME please")
        self.assertEqual(res["status"], "unavailable")
        self.assertEqual(res["route"], "api")
        self.assertNotIn("api_error", res)
        self.assertEqual(self.session.asked, [])


class GeminiApiKeyTests(unittest.TestCase):
    """GeminiAPIKey in credentials.conf: when non-empty it is the API
    route's FIRST key source, ahead of env GEMINI_API_KEY/GOOGLE_API_KEY
    and the key file; when empty, those sources serve in their existing
    order. All key values here are fake."""

    def _panel(self, conf_text):
        conf = write_conf(conf_text)
        env = mock.patch.dict(os.environ, {"PANEL_CREDENTIALS": conf})
        env.start()
        self.addCleanup(env.stop)
        # Hermetic key sources: no env keys, and a key-file path that
        # does not exist unless a test writes one. (patch.dict restores
        # the real environment on cleanup.)
        os.environ.pop("GEMINI_API_KEY", None)
        os.environ.pop("GOOGLE_API_KEY", None)
        os.environ["FAKE_GEMINI_KEY_FILE"] = os.path.join(
            tempfile.mkdtemp(prefix="panel-test-"), "no-key-file")
        cfg = fake_config()
        cfg["gemini"]["script"] = FAKE_GEMINI_KEYS
        panel = Panel(config=cfg)
        self.addCleanup(panel.close)
        return panel

    def _write_key_file(self, value):
        fd, path = tempfile.mkstemp(prefix="panel-test-key-")
        with os.fdopen(fd, "w") as fh:
            fh.write(value + "\n")
        os.environ["FAKE_GEMINI_KEY_FILE"] = path

    def test_config_key_beats_env(self):
        panel = self._panel("GeminiAPIKey='config-fake-key'\n")
        os.environ["GEMINI_API_KEY"] = "env-fake-key"
        res = panel.ask_gemini("banana?")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["route"], "api")
        self.assertIn("KEY=config-fake-key", res["answer"])

    def test_config_key_beats_google_env_and_file(self):
        panel = self._panel("GeminiAPIKey='config-fake-key'\n")
        os.environ["GOOGLE_API_KEY"] = "google-env-fake-key"
        self._write_key_file("file-fake-key")
        res = panel.ask_gemini("banana?")
        self.assertIn("KEY=config-fake-key", res["answer"])

    def test_empty_config_key_falls_through_to_env(self):
        panel = self._panel("GeminiAPIKey=''\n")
        os.environ["GEMINI_API_KEY"] = "env-fake-key"
        res = panel.ask_gemini("banana?")
        self.assertEqual(res["status"], "ok")
        self.assertIn("KEY=env-fake-key", res["answer"])

    def test_absent_config_key_falls_through_to_env(self):
        panel = self._panel("# no GeminiAPIKey line at all\n")
        os.environ["GEMINI_API_KEY"] = "env-fake-key"
        res = panel.ask_gemini("banana?")
        self.assertIn("KEY=env-fake-key", res["answer"])

    def test_empty_config_key_falls_through_to_file(self):
        panel = self._panel("GeminiAPIKey=''\n")
        self._write_key_file("file-fake-key")
        res = panel.ask_gemini("banana?")
        self.assertEqual(res["status"], "ok")
        self.assertIn("KEY=file-fake-key", res["answer"])

    def test_env_restored_after_config_key_ask(self):
        panel = self._panel("GeminiAPIKey='config-fake-key'\n")
        os.environ["GEMINI_API_KEY"] = "env-fake-key"
        panel.ask_gemini("banana?")
        self.assertEqual(os.environ.get("GEMINI_API_KEY"), "env-fake-key")

    def test_env_stays_unset_after_config_key_ask(self):
        panel = self._panel("GeminiAPIKey='config-fake-key'\n")
        panel.ask_gemini("banana?")
        self.assertNotIn("GEMINI_API_KEY", os.environ)

    def test_status_uses_config_key(self):
        panel = self._panel("GeminiAPIKey='config-fake-key'\n")
        st = panel.panel_status()
        self.assertEqual(st["gemini"]["state"], "ready")
        self.assertEqual(st["gemini"]["route"], "api")


if __name__ == "__main__":
    unittest.main(verbosity=2)
