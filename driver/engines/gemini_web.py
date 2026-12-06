"""Playwright session for the Gemini BROWSER route (Dec 1, 2026).

Drives gemini.google.com in a persistent browser profile owned by this
panel install (~/.config/muse-ai-panel/gemini-profile by default), the
same arrangement the Perplexity server uses for its own session: the
profile holds the signed-in session; sign-in itself is Sammey1995's step
(run `panel.py login gemini`, supervised, or sign in in the profile's
browser window by hand).

This module is the only place that touches Playwright for Gemini. The
engine adapter (gemini_browser_engine.py) talks to the small session
interface below — open / signed_in / ask / login_page / close — so the
engine logic is unit-testable offline with a fake session.

Honest failure modes, in the panel's house style: no Playwright on the
machine -> ImportError surfaces as `unavailable`; a browser that dies at
launch surfaces its error text (the engine recognizes the known
launch-death signature for its detail line); a signed-out profile is
reported, never papered over.
"""

import os
import time

APP_URL = "https://gemini.google.com/app"

_EDITOR_SELECTORS = (
    "rich-textarea div[contenteditable='true']",
    "div[contenteditable='true'][role='textbox']",
    "div[contenteditable='true']",
)
_SEND_SELECTORS = (
    "button[aria-label='Send message']",
    "button[aria-label*='Send']",
    "button.send-button",
)
_RESPONSE_SELECTORS = ("model-response", ".model-response-text", "message-content")
# The signed-OUT Gemini page still shows a working-looking prompt editor
# (verified live on the Mint VM, Dec 1 2026: the public page has the
# editor AND 'Sign in' controls) — so the editor alone is NOT proof of a
# session. Detection in signed_in() (hardened Dec 2, 2026): poll for a
# decisive signal — the account button (proof of session) or a 'Sign in'
# control that persists across consecutive checks (proof of none). The
# editor is never consulted: an earlier version of this check trusted it
# as a last-resort fallback and reported guest answers as signed-in ones
# on the proot installs, where the app shell renders slowly and neither
# decisive signal had appeared yet.
#
# The poll runs in two phases (see _PROBE_PHASES): a brisk pass that
# resolves every healthy shell, then a patient pass for loaded shells.
# The second phase exists for the S24 proot build (verified live,
# Dec 2 2026): its renderer is so starved under memory pressure that a
# 250 ms visibility check times out on a fully rendered, demonstrably
# signed-in page — the account name was sitting in the page text while
# every short-timeout probe failed closed. The patient pass gives the
# decisive selectors multi-second checks and adds a DOM existence scan
# for the same two proofs (a signed-out page contains neither, visible
# or not, so an existence hit is as decisive as a visible one).
_SIGNIN_SELECTORS = (
    "a[href*='accounts.google.com/ServiceLogin']",
    "a[href*='accounts.google.com/SignIn']",
    "a:text-is('Sign in')",
    "button:text-is('Sign in')",
)
_ACCOUNT_SELECTORS = (
    "a[aria-label*='Google Account']",
    "button[aria-label*='Google Account']",
    # The S24 daemon Chromium's signed-in shell (verified live, Dec 2
    # 2026: conversation URL, full history list, and the account name +
    # plan chip all rendered) carries its Google Account affordance on
    # NEITHER an <a> nor a <button> — the two selectors above match
    # nothing there and the probe failed closed on a demonstrably
    # signed-in page. The any-element form below keeps the same proof
    # standard (an element labelled 'Google Account' is rendered only
    # for a signed-in session) without assuming the tag.
    "[aria-label*='Google Account']",
    # The Google account menu's sign-out link: present only when a
    # session exists (the signed-out shell links to ServiceLogin
    # instead — see _SIGNIN_SELECTORS).
    "a[href*='SignOutOptions']",
)
# signed_in() poll phases: (budget seconds, per-check timeout ms, pause
# between sweeps ms). Phase 1 is the brisk pass; phase 2 is the patient
# pass for loaded shells (see the detection notes above). The combined
# worst case (~65 s plus sweep overrun) stays well inside the engine's
# 180 s signed_in op timeout.
_PROBE_PHASES = (
    (10, 300, 400),
    (55, 1500, 600),
)
# The patient pass's existence scan: the two positive proofs, searched
# through the whole DOM including open shadow roots (locator visibility
# checks can miss a pre-rendered-but-hidden account menu, and a pegged
# renderer can starve every timed check while a single evaluate still
# lands — both seen on the S24 shell, Dec 2 2026).
_ACCOUNT_PROOF_JS = """() => {
    const hits = (root) => {
        if (root.querySelector("[aria-label*='Google Account'], a[href*='SignOutOptions']")) {
            return true;
        }
        for (const el of root.querySelectorAll('*')) {
            if (el.shadowRoot && hits(el.shadowRoot)) return true;
        }
        return false;
    };
    return hits(document);
}"""

# The ask path's DOM helpers (see _composer_text / _dom_send): read
# the composer's text in-page, and send in-page — the mechanisms that
# still answer on the loaded proot shells where locator round-trips
# and trusted clicks are swallowed.
_COMPOSER_TEXT_JS = """(sels) => {
    // The longest text across ALL matches: a shell can carry more
    // than one composer-shaped element (a hidden template beside the
    // live one), and reading only the first match can report an
    // empty composer while the prompt sits in the real one.
    let best = "";
    for (const s of sels) {
        for (const el of document.querySelectorAll(s)) {
            const t = el.innerText || el.textContent || "";
            if (t.length > best.length) best = t;
        }
    }
    return best;
}"""

_RESPONSE_TEXT_JS = """(sels) => {
    // The LAST response element in document order — the current
    // turn's answer. The longest-match rule this replaces returned
    // an earlier turn's longer answer for a turn whose own answer
    // never rendered (verified live on the Laptop VM guest, Dec 2
    // 2026: a blocked "banana" ask was handed back the previous
    // turn's primes list). _await_response additionally gates on
    // the pre-send snapshot, so even this last element is only
    // accepted when it belongs to the new turn.
    const els = document.querySelectorAll(sels.join(","));
    if (!els.length) return "";
    const el = els[els.length - 1];
    return (el.innerText || el.textContent || "").trim();
}"""

_RESPONSE_COUNT_JS = """(sels) => {
    // How many elements match the response selectors. Compared
    // against the count snapshotted before the send, this is how
    // _await_response knows a response element belongs to the NEW
    // turn (an identical repeat answer — "banana" after "banana" —
    // still counts: the element is new even when its text is not).
    return document.querySelectorAll(sels.join(",")).length;
}"""

_USER_TURN_SELECTORS = ("user-query", ".user-query-text", "user-query-content")

_USER_TURNS_JS = """(sels) => {
    // The conversation's USER turns (the prompts already posted), in
    // document order: how many there are and the last one's text.
    // _turn_started compares a post-send read against the pre-send
    // snapshot to prove a send actually posted a turn. The composer
    // emptying is NOT that proof (see _turn_started): on the Laptop
    // VM guest, Dec 5 2026, a reload round's composer cleared — the
    // send "confirmed" — while no turn ever appeared in the
    // conversation, and the wait then mistook the previous turn's
    // answer for this turn's.
    const els = document.querySelectorAll(sels.join(","));
    if (!els.length) return {count: 0, last: ""};
    const el = els[els.length - 1];
    return {count: els.length, last: (el.innerText || el.textContent || "").trim()};
}"""

_DISMISS_DIALOG_JS = r"""() => {
    // A visible modal dialog carrying a dismiss control. Gemini's
    // "Try a short break" usage interstitial ("You've been chatting
    // with Gemini for a while…" with a "Got it" button) gates the
    // page: while it is up, a sent turn's answer never renders
    // (verified live on the Laptop VM guest, Dec 2 2026 — an
    // unanswered turn sat behind it for 4+ minutes and answered
    // within seconds of the click). Click the dismiss control via
    // the DOM — the mechanism _js_click/_dom_send rely on — and
    // return a snippet of the dialog text so the caller can log
    // what was dismissed; "" when no such dialog is up.
    const dialogs = document.querySelectorAll(
        "[role='dialog'], [role='alertdialog'], mat-dialog-container");
    for (const d of dialogs) {
        if (!d.getClientRects().length) continue;
        const btns = [...d.querySelectorAll("button, [role='button']")]
            .filter(b => b.getClientRects().length && !b.disabled);
        if (!btns.length) continue;
        const got = btns.find(b => (b.textContent || "").trim() === "Got it");
        const target = got || (btns.length === 1 ? btns[0] : null);
        if (!target) continue;
        const label = (d.textContent || "").replace(/\s+/g, " ").trim().slice(0, 80);
        target.click();
        return label;
    }
    return "";
}"""

_DOM_SEND_JS = """() => {
    const btns = [...document.querySelectorAll("button[aria-label*='Send'], button.send-button")];
    const vis = btns.filter(b => b.getClientRects().length && !b.disabled);
    if (vis.length) { vis[0].click(); return "button"; }
    const ed = document.querySelector("rich-textarea div[contenteditable='true']")
        || document.querySelector("div[contenteditable='true']");
    if (ed) {
        ed.focus();
        for (const type of ["keydown", "keypress", "keyup"]) {
            ed.dispatchEvent(new KeyboardEvent(type, {
                key: "Enter", code: "Enter", keyCode: 13, which: 13,
                bubbles: true, cancelable: true,
            }));
        }
        return "enter-event";
    }
    return "";
}"""

_FIELD_SELECTORS = {
    "email": ("input#identifierId", "input[name='identifier']", "input[type='email']"),
    "password": ("input[name='Passwd']", "input[type='password']"),
    "code": ("input[name='totpPin']", "input[autocomplete='one-time-code']", "input#totpPin", "input[type='tel']"),
}
_NEXT_SELECTORS = ("#identifierNext", "#passwordNext", "#totpNext", "#next")


class PlaywrightLoginPage:
    """The google_login.LoginPage interface over a Playwright page."""

    def __init__(self, page):
        self.page = page

    def url(self):
        try:
            return self.page.url or ""
        except Exception:
            return ""

    def text(self):
        try:
            return self.page.inner_text("body", timeout=2500) or ""
        except Exception:
            return ""

    def _first_visible(self, locator):
        try:
            if locator.is_visible(timeout=600):
                return locator
        except Exception:
            pass
        return None

    def _js_click(self, label):
        """DOM-click the visible element whose exact text is the label.

        Needed for Google's passkey challenge page (verified live on the
        Mint VM, Dec 1 2026): while the page waits on a WebAuthn ceremony,
        a synthesized trusted click on 'Try another way' reports success
        but is swallowed — the page never leaves the security-key screen.
        A DOM click() on the button itself navigates to the challenge
        selection as expected."""
        try:
            return bool(self.page.evaluate(
                """(label) => {
                    const els = [...document.querySelectorAll('button, a, [role="button"], [role="link"], [role="option"], li')];
                    const visible = els.filter(e => e.getClientRects().length);
                    const exact = visible.find(e => (e.textContent || '').trim() === label);
                    if (exact) { exact.click(); return true; }
                    // Chooser rows and challenge options carry the label
                    // inside longer text ('Sammey1995 <email> Signed
                    // out', 'Get a verification code from the Google
                    // Authenticator app'): click the most specific
                    // (shortest-text) clickable element containing it.
                    const containing = visible
                        .filter(e => (e.textContent || '').includes(label))
                        .sort((a, b) => (a.textContent || '').length - (b.textContent || '').length);
                    if (containing.length) { containing[0].click(); return true; }
                    return false;
                }""",
                label,
            ))
        except Exception:
            return False

    def click_button(self, *labels):
        for label in labels:
            if self._js_click(label):
                return True
            candidates = []
            try:
                candidates.append(self.page.get_by_role("button", name=label).first)
            except Exception:
                pass
            try:
                candidates.append(self.page.get_by_role("link", name=label).first)
            except Exception:
                pass
            try:
                candidates.append(self.page.get_by_role("option", name=label).first)
            except Exception:
                pass
            try:
                candidates.append(self.page.get_by_text(label).first)
            except Exception:
                pass
            for loc in candidates:
                if self._first_visible(loc) is not None:
                    try:
                        loc.click(timeout=2500)
                        return True
                    except Exception:
                        continue
        return False

    def click_text_at_point(self, label):
        """Mouse-click the center of the visible element carrying this
        text. The account-chooser rows need it (verified live on the S24,
        Dec 1 2026): they are plain jsaction divs whose handlers swallow
        both locator clicks and DOM clicks in some Chromium builds, while
        a real point click on the row navigates as expected."""
        try:
            loc = self.page.get_by_text(label).first
            if loc.is_visible(timeout=700):
                box = loc.bounding_box(timeout=2500)
                if box:
                    self.page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                    return True
        except Exception:
            pass
        return False

    def fill_field(self, kind, value):
        for selector in _FIELD_SELECTORS.get(kind, ()):
            loc = self._first_visible(self.page.locator(selector).first)
            if loc is not None:
                try:
                    loc.fill(value, timeout=2500)
                    return True
                except Exception:
                    continue
        return False

    def submit(self):
        for selector in _NEXT_SELECTORS:
            loc = self._first_visible(self.page.locator(f"{selector} button, {selector}").first)
            if loc is not None:
                try:
                    loc.click(timeout=2500)
                    return True
                except Exception:
                    continue
        return self.click_button("Next")

    def wait(self, ms):
        try:
            self.page.wait_for_timeout(int(ms))
        except Exception:
            time.sleep(max(0, int(ms)) / 1000.0)


class PlaywrightGeminiSession:
    """One persistent-context browser session against gemini.google.com."""

    def __init__(self, profile_dir, headless=False, env=None, log=None, executable_path=None):
        self.profile_dir = profile_dir
        self.headless = bool(headless)
        self.env = env or {}
        self.log = log or (lambda msg: None)
        self.executable_path = executable_path
        self._pw = None
        self._ctx = None
        self._page = None
        # The most recent round's pre-send response baseline, kept so
        # ask() can keep waiting on a still-generating round-1 turn
        # (with the baseline that turn was sent against) instead of
        # reloading over its live stream.
        self._last_baseline = None

    # -- lifecycle -----------------------------------------------------------
    @staticmethod
    def _x_socket_live(sock_path):
        """True when an X server actually accepts on the socket; a
        stale socket file left by a dead server refuses the connect."""
        import socket as socket_mod

        try:
            sock = socket_mod.socket(socket_mod.AF_UNIX, socket_mod.SOCK_STREAM)
            sock.settimeout(2)
            sock.connect(sock_path)
            sock.close()
            return True
        except OSError:
            return False

    def _ensure_display(self):
        """Same pattern as the Perplexity adapter: a visible browser needs
        a live X socket; start Xvfb when the configured DISPLAY has none.
        (Display server only — sign-in and browsing stay the owner's.)"""
        display = self.env.get("DISPLAY") or os.environ.get("DISPLAY", "")
        if self.headless or not display.startswith(":"):
            return
        num = display[1:].split(".")[0]
        sock_path = f"/tmp/.X11-unix/X{num}"
        if os.path.exists(sock_path):
            if self._x_socket_live(sock_path):
                return
            # A leftover socket file from a dead X server fools the
            # existence check, and the browser then launches against
            # a display that is not there (verified live on the
            # tablet, Dec 2 2026: the X99 server had died hours
            # earlier, its socket file remained, and every headed
            # launch failed). Clear the stale files and fall through
            # to the Xvfb start.
            self.log(f"gemini-browser: stale X socket for {display}; clearing it and starting Xvfb")
            for stale in (sock_path, f"/tmp/.X{num}-lock"):
                try:
                    os.unlink(stale)
                except OSError:
                    pass
        import shutil
        import subprocess

        if not shutil.which("Xvfb"):
            self.log(f"gemini-browser: no X socket for {display} and no Xvfb available")
            return
        self.log(f"gemini-browser: starting Xvfb on {display} (no live X socket found)")
        subprocess.Popen(
            ["Xvfb", display, "-screen", "0", "1440x900x24"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        time.sleep(1.5)

    def open(self):
        if self._ctx is not None:
            return
        from playwright.sync_api import sync_playwright  # ImportError -> caller reports unavailable

        self._ensure_display()
        # setdefault, not assignment: the config's env (e.g. DISPLAY)
        # supplies values only where the real process environment has
        # none — a live desktop session's own settings must win over
        # the install defaults.
        for key, value in self.env.items():
            os.environ.setdefault(key, str(value))
        os.makedirs(self.profile_dir, exist_ok=True)
        self._pw = sync_playwright().start()
        args = ["--no-first-run", "--no-default-browser-check", "--disable-blink-features=AutomationControlled"]
        if os.name == "nt":
            # Windows hands the passkey ceremony to an OS (Windows Hello /
            # security-key) dialog that page automation cannot see or
            # dismiss — the sign-in page then waits forever (verified live
            # on the Windows PC, Dec 1 2026). With WebAuthn off in this
            # dedicated profile, Google offers the method selection
            # (password / Authenticator) directly in the page.
            args.append("--disable-features=WebAuthentication")
        kwargs = {"headless": self.headless, "args": args}
        if self.executable_path:
            kwargs["executable_path"] = self.executable_path
        self._ctx = self._pw.chromium.launch_persistent_context(self.profile_dir, **kwargs)
        self._page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()
        self._goto_app()

    def _goto_app(self):
        try:
            if APP_URL not in (self._page.url or ""):
                self._page.goto(APP_URL, wait_until="domcontentloaded", timeout=45000)
            self._page.wait_for_timeout(1200)
        except Exception as exc:
            self.log(f"gemini-browser: navigation to {APP_URL} hiccup: {exc}")

    def close(self):
        try:
            if self._ctx is not None:
                self._ctx.close()
        except Exception:
            pass
        try:
            if self._pw is not None:
                self._pw.stop()
        except Exception:
            pass
        self._ctx = None
        self._pw = None
        self._page = None

    # -- session state ---------------------------------------------------------
    def _visible(self, selector, timeout_ms=700):
        try:
            return self._page.locator(selector).first.is_visible(timeout=timeout_ms)
        except Exception:
            return False

    def signed_in(self):
        if self._ctx is None:
            self.open()
        # Mid-sign-in the page sits on accounts.google.com, and the login
        # flow consults this check between steps: navigating back to the
        # app here would destroy the flow's page state on every step (the
        # bug that stalled the first live login attempts, Dec 1 2026). A
        # sign-in page is by definition not a signed-in session.
        if "accounts.google.com" in (self._page.url or ""):
            return False
        self._goto_app()
        # Poll for a decisive signal (see the selector notes at the top
        # of this module): the account button proves a session; a
        # 'Sign in' control still visible on three consecutive checks
        # proves there is none (a single sighting can be a loading
        # transient while the signed-in shell hydrates). Neither signal
        # within the poll budget fails closed — never the editor.
        signin_streak = 0
        for phase, (budget_s, check_ms, pause_ms) in enumerate(_PROBE_PHASES):
            deadline = time.time() + budget_s
            while True:
                for selector in _ACCOUNT_SELECTORS:
                    if self._visible(selector, check_ms):
                        return True
                if phase > 0 and self._dom_account_proof():
                    return True
                if any(self._visible(selector, check_ms) for selector in _SIGNIN_SELECTORS):
                    signin_streak += 1
                    if signin_streak >= 3:
                        return False
                else:
                    signin_streak = 0
                if time.time() >= deadline:
                    break
                try:
                    self._page.wait_for_timeout(pause_ms)
                except Exception:
                    time.sleep(pause_ms / 1000.0)
        return False

    def _dom_account_proof(self):
        """Existence scan for the two positive session proofs anywhere
        in the page DOM (the patient poll phase's second net — see
        _ACCOUNT_PROOF_JS). True/False when the scan ran; None when it
        could not (no evaluate, renderer unreachable) — an inconclusive
        scan changes nothing and the poll simply continues."""
        try:
            return bool(self._page.evaluate(_ACCOUNT_PROOF_JS))
        except Exception:
            return None

    # -- ask -------------------------------------------------------------------
    def ask(self, prompt, timeout_s=300):
        if self._ctx is None:
            self.open()
        # Two rounds: if the first round's send never confirms or its
        # response never stabilizes, reload the app and ask again.
        # The app instance a login flow lands on can render the full
        # signed-in shell while its composer accepts text whose send
        # silently never starts a turn (verified live on the S24 and
        # the S9+, Dec 2 2026 — repeated 315 s no-answer asks with the
        # prompt left sitting in the composer, in browsers whose next
        # lifetime asked fine); a reload gives the shell a fresh,
        # post-auth load, which is what a user would do.
        # The response waits share one budget: timeout_s plus a small
        # allowance for the send phases and the reload. Round 1's wait
        # is capped (200 s) so a page instance that will never render
        # its response cannot eat the whole window — the caller's own
        # op timeout is timeout_s + 120, and an ask that outlasts it
        # is reported as a dead daemon while it is still running
        # (verified live on the Laptop VM guest, Dec 2 2026).
        started = time.time()
        budget = timeout_s + 30
        for round_no in (1, 2):
            remaining = budget - (time.time() - started)
            if remaining <= 15:
                break
            wait_s = min(200, remaining) if round_no == 1 else remaining
            answer = self._ask_once(prompt, wait_s, reload_first=(round_no == 2))
            if answer:
                return answer
            if round_no == 1:
                # Never reload over a turn that is still generating:
                # the reload tears down the in-flight response stream,
                # so a slow-but-alive round-1 turn is guaranteed never
                # to answer, and the ask is pushed into the reload
                # round whose hazards (stale baseline, unposted turn)
                # the Dec 5 2026 Laptop VM guest failure ran through
                # end to end — round 1 hit its 200 s cap mid-stream,
                # the reload killed the stream, and round 2 returned
                # the PREVIOUS turn's answer for the new question.
                # While the page shows active generation, keep waiting
                # on the live turn with its own baseline instead.
                if self._last_baseline is not None and self._generating():
                    self.log("gemini-browser: ask round 1 produced no answer yet but the page is still generating; waiting on the live turn instead of reloading")
                    answer = self._wait_on_live_turn(budget, started)
                    if answer:
                        return answer
                    if self._generating():
                        # The budget ran out with the stream still
                        # live. Reloading now would tear it down, so
                        # the honest result is no answer — never a
                        # reload into a live stream.
                        self.log("gemini-browser: ask gave up: the round 1 turn is still generating and the budget is spent; not reloading over a live stream")
                        return ""
                self.log("gemini-browser: ask round 1 produced no answer; reloading the app and retrying")
        return ""

    def _wait_on_live_turn(self, budget, started):
        """Keep waiting for round 1's still-generating turn, in
        bounded slices, holding back a reserve so a reload round
        stays possible if the stream dies without answering. Each
        slice is a normal baseline-gated wait; when a slice ends
        because generation stopped, one final short wait collects the
        answer the stream was carrying (it renders as generation
        ends) before the caller falls through to the reload round.
        Returns the answer, or "" when the slices produced none —
        with the page possibly still generating, which the caller
        checks before daring a reload."""
        reserve_s = 45
        while True:
            remaining = budget - (time.time() - started)
            if remaining <= reserve_s:
                return ""
            answer = self._await_response(min(15, remaining - reserve_s), self._last_baseline)
            if answer:
                return answer
            if not self._generating():
                return self._await_response(10, self._last_baseline)

    def _ask_once(self, prompt, timeout_s, reload_first=False):
        if reload_first:
            try:
                self._page.reload(wait_until="domcontentloaded", timeout=60000)
            except Exception as exc:
                self.log(f"gemini-browser: ask reload hiccup: {exc}")
        self._goto_app()
        # The daemon's window can sit behind another stack's window
        # on the shared display (the guest's vmchrome owns :99's
        # focus); a page Chrome treats as backgrounded can have its
        # response stream throttled or paused — sends confirm, turns
        # start, and no response ever renders (verified live on the
        # Laptop VM guest, Dec 2 2026). Bring the tab to the front
        # before asking so the page is the active one.
        try:
            self._page.bring_to_front()
        except Exception:
            pass
        # A blocking dialog left up by earlier activity (the "Try a
        # short break" interstitial) can sit over the composer too;
        # clear it before doing anything else.
        self._dismiss_blocking_dialog()
        editor = self._find_editor()
        if editor is None:
            self.log("gemini-browser: ask found no composer editor")
            return ""
        # Focus the composer. A trusted click can time out waiting
        # for actionability on a crawling renderer (verified live on
        # the tablet, Dec 2 2026 — the unguarded click aborted the
        # whole ask with a Playwright error); fall back to a DOM
        # focus, which needs no actionability.
        try:
            editor.click(timeout=15000)
        except Exception:
            self.log("gemini-browser: ask editor click timed out; focusing via the DOM")
            try:
                editor.evaluate("el => el.focus()")
            except Exception:
                pass
        try:
            editor.fill(prompt, timeout=8000)
        except Exception:
            self.log("gemini-browser: ask fill fell back to insert_text")
            self._page.keyboard.insert_text(prompt)
        # Snapshot the conversation's responses BEFORE the send:
        # _await_response accepts only an answer that belongs to the
        # new turn, never a text the conversation already held (the
        # stale-answer hazard — see _await_response).
        if reload_first:
            # The reload round's snapshot needs more than a single
            # read: just after a reload the conversation may not have
            # re-rendered yet, and a snapshot taken then (few or no
            # response elements) makes the pre-existing answers
            # "appear" during the wait and register as the new turn's
            # — the exact stale-answer failure verified live on the
            # Laptop VM guest, Dec 5 2026 (round 2 handed back "4",
            # the previous turn's answer, for "What is 3+3?"). Wait
            # for the rendered conversation to settle and snapshot
            # THAT; when it never settles, no baseline can be
            # trusted, so the round honestly does not send at all
            # rather than risk borrowing an earlier answer.
            stab_started = time.time()
            baseline = self._wait_for_conversation_stable(
                deadline_s=min(60, max(10, timeout_s // 2)))
            if baseline is None:
                self.log("gemini-browser: ask round 2 not sent: the conversation never settled after the reload, so no baseline can be trusted")
                return ""
            # The stabilization wait is part of this round's budget:
            # deduct it so the response wait cannot overrun the
            # caller's window by the time spent settling.
            timeout_s = max(10, timeout_s - (time.time() - stab_started))
        else:
            baseline = self._response_snapshot()
        # The pre-send user-turn snapshot pairs with the baseline:
        # _turn_started uses it to prove the send posted a turn.
        turns_before = self._user_turns_snapshot()
        self._last_baseline = baseline
        if not self._send_and_confirm(editor, prompt):
            self.log("gemini-browser: ask send never confirmed; composer still holds the prompt")
            return ""
        # The interstitial can be served the moment the turn starts;
        # dismiss it before settling into the wait (the wait polls
        # for it too).
        self._dismiss_blocking_dialog()
        # A confirmed send (the composer emptied) is not proof the
        # turn started: the Dec 5 reload round's composer cleared
        # while no turn ever appeared in the conversation, and the
        # wait that followed could only ever harvest a stale answer
        # or nothing. Verify a turn actually posted before waiting
        # on its answer; a send that posted nothing fails the round
        # here, promptly and honestly.
        if not self._turn_started(turns_before, baseline, prompt):
            self.log("gemini-browser: ask send confirmed but no turn started in the conversation; treating the round as unanswered")
            return ""
        answer = self._await_response(timeout_s, baseline)
        if not answer:
            self.log("gemini-browser: ask turn started but no response text stabilized")
        return answer

    def _find_editor(self, deadline_s=90):
        """Wait for the composer editor, sweeping the selectors until
        the deadline. The first sweep resolves healthy shells at
        once; the long deadline exists because the wait doubles as
        the app-load wait — after a navigation (or the reload round)
        a loaded shell can take far longer than a few seconds to
        render the composer at all (verified live on the S9+, Dec 2
        2026: a fixed ~4 s of editor checks found no composer on a
        page that was still loading, and the ask failed in 20 s
        without ever typing)."""
        deadline = time.time() + deadline_s
        while True:
            for selector in _EDITOR_SELECTORS:
                loc = self._page.locator(selector).first
                try:
                    if loc.is_visible(timeout=2000):
                        self.log(f"gemini-browser: ask editor via {selector}")
                        return loc
                except Exception:
                    continue
            if time.time() >= deadline:
                return None
            try:
                self._page.wait_for_timeout(800)
            except Exception:
                time.sleep(0.8)

    def _click_send(self):
        """Click the composer's send control; True when one was clicked.
        Two passes over the send selectors, brisk then patient, for the
        same loaded-shell reason as the editor search."""
        for check_ms in (900, 2500):
            for selector in _SEND_SELECTORS:
                loc = self._page.locator(selector).first
                try:
                    if loc.is_visible(timeout=check_ms):
                        loc.click(timeout=5000)
                        return True
                except Exception:
                    continue
        return False

    def _composer_text(self):
        """The composer's current text read in the DOM, or None when
        the read is unavailable. inner_text alone is not trustworthy
        on the loaded proot shells (verified live on the S9+, Dec 2
        2026: it read empty while the prompt sat visibly in the
        composer, so the first send-confirm passed spuriously and the
        ask burned its full response wait on a turn that never began);
        an evaluate round-trip answers on the same shells where the
        signed_in() existence scan does."""
        try:
            text = self._page.evaluate(_COMPOSER_TEXT_JS, list(_EDITOR_SELECTORS))
            if isinstance(text, str):
                return " ".join(text.split())
        except Exception:
            pass
        return None

    def _composer_holds(self, editor, needle):
        """True while the composer still holds the unsent prompt text.
        Prefers the DOM read; falls back to the editor's inner_text,
        where an unreadable composer (the shell re-rendered the
        element on send) counts as NOT holding: the turn has taken
        the text."""
        text = self._composer_text()
        if text is None:
            try:
                text = " ".join((editor.inner_text(timeout=1500) or "").split())
            except Exception:
                return False
        return bool(needle) and needle in text

    def _dom_send(self):
        """Send via the DOM: click the send button element itself, or
        — when it is missing or still disabled — dispatch the Enter
        key events on the composer element. The same mechanism the
        login adapter's _js_click relies on: on the proot Chromium
        builds a synthesized trusted click can report success and be
        swallowed, while a DOM click navigates/acts as expected
        (verified live on the S9+, Dec 2 2026, where trusted clicks
        and trusted Enter presses never started the turn)."""
        try:
            return bool(self._page.evaluate(_DOM_SEND_JS))
        except Exception:
            return False

    def _send_and_confirm(self, editor, prompt):
        """Send the filled prompt and confirm the turn actually started
        (the composer emptied). Firing one click — or one Enter — and
        assuming the send is the failure this guards against (verified
        live on the S9+, Dec 2 2026: repeated asks burned their full
        315 s response waits with the prompt still sitting in the
        composer). Escalates trusted click -> DOM send -> both plus a
        trusted Enter, confirming after each attempt."""
        needle = " ".join(prompt.strip().split("\n")[0].split())[:60]
        for attempt in (1, 2, 3):
            if attempt in (1, 3):
                clicked = self._click_send()
                self.log(f"gemini-browser: ask send attempt {attempt}: trusted click {'landed' if clicked else 'found no button'}")
            if attempt == 2:
                dom = self._dom_send()
                self.log(f"gemini-browser: ask send attempt 2: DOM send {'acted' if dom else 'found nothing'}")
            if attempt == 3:
                try:
                    self._page.keyboard.press("Enter")
                except Exception:
                    pass
            for _ in range(6):
                if not self._composer_holds(editor, needle):
                    self.log(f"gemini-browser: ask send confirmed on attempt {attempt}")
                    return True
                try:
                    self._page.wait_for_timeout(700)
                except Exception:
                    time.sleep(0.7)
        return not self._composer_holds(editor, needle)

    def _response_text(self):
        # DOM read first (the LAST response element's text — see
        # _RESPONSE_TEXT_JS): locator round-trips are the slowest
        # path on a starved renderer and timed out for a full 300 s
        # wait on the S9+ while the answer sat rendered in the page
        # (Dec 2 2026); the in-page read is the route that kept
        # answering there. The locator pass remains as the fallback.
        try:
            text = self._page.evaluate(_RESPONSE_TEXT_JS, list(_RESPONSE_SELECTORS))
            if isinstance(text, str) and text.strip():
                return text.strip()
        except Exception:
            pass
        for selector in _RESPONSE_SELECTORS:
            try:
                loc = self._page.locator(selector).last
                if loc.count() and loc.is_visible(timeout=1500):
                    text = (loc.inner_text(timeout=1500) or "").strip()
                    if text:
                        return text
            except Exception:
                continue
        return ""

    def _response_count(self):
        """How many response elements the conversation currently
        holds, or None when the count cannot be read at all. The
        baseline and the polls use the same read, so the comparison
        in _await_response stays apples-to-apples."""
        try:
            n = self._page.evaluate(_RESPONSE_COUNT_JS, list(_RESPONSE_SELECTORS))
            if isinstance(n, int):
                return n
        except Exception:
            pass
        try:
            return self._page.locator(", ".join(_RESPONSE_SELECTORS)).count()
        except Exception:
            return None

    def _response_snapshot(self):
        """(count, text) of the conversation's responses right now.
        Taken before a send so _await_response can tell the new
        turn's answer from whatever the conversation already held."""
        return (self._response_count(), self._response_text())

    def _user_turns_snapshot(self):
        """(count, last_text) of the conversation's user turns, or
        None when the read cannot be made at all (evaluate failed or
        returned an unexpected shape). Callers treat None as "cannot
        judge" and fail open — an unreadable turn list must never by
        itself fail an ask whose other gates are sound."""
        try:
            result = self._page.evaluate(_USER_TURNS_JS, list(_USER_TURN_SELECTORS))
        except Exception:
            return None
        if isinstance(result, dict) and isinstance(result.get("count"), int):
            last = result.get("last")
            return (result["count"], last.strip() if isinstance(last, str) else "")
        return None

    def _conversation_snapshot(self):
        """The full rendered-conversation state in one read set:
        (response_count, response_text, user_turns). The reload
        round's stabilization poll compares these whole tuples, so a
        conversation that is still painting in ANY of its parts —
        responses or the user turns above them — keeps the poll
        unsettled until the render is actually finished."""
        count, text = self._response_snapshot()
        return (count, text, self._user_turns_snapshot())

    def _wait_for_conversation_stable(self, deadline_s=60):
        """Poll the conversation snapshot until the rendered
        conversation stops changing, and return the settled response
        snapshot (count, text) for use as the round's baseline.

        This exists for the reload round: a snapshot taken while the
        reloaded page is still re-rendering its history understates
        the conversation (verified live on the Laptop VM guest,
        Dec 5 2026: the snapshot read an empty conversation, the
        pre-existing "4" painted in during the wait, and the wait
        accepted it as the new turn's fresh answer). Three
        consecutive identical polls are required, and a poll only
        counts when both reads actually landed (a response count of
        None, or an unreadable user-turn list, is a page whose
        render state cannot be judged at all). Returns None when the
        deadline passes without a settled snapshot — the caller then
        refuses to send, because an untrusted baseline is exactly
        how a previous turn's answer gets borrowed."""
        deadline = time.time() + max(5, deadline_s)
        last = None
        streak = 0
        while True:
            snap = self._conversation_snapshot()
            count, _text, turns = snap
            if count is not None and turns is not None:
                if snap == last:
                    streak += 1
                    if streak >= 3:
                        return (snap[0], snap[1])
                else:
                    streak = 1
                    last = snap
            else:
                streak = 0
                last = None
            if time.time() >= deadline:
                return None
            try:
                self._page.wait_for_timeout(1200)
            except Exception:
                time.sleep(1.2)

    def _turn_started(self, turns_before, resp_before, prompt, timeout_s=30):
        """Prove the confirmed send actually posted a turn in the
        conversation before the caller waits on its answer.

        _send_and_confirm proves only that the composer emptied. On
        the Laptop VM guest (Dec 5 2026) a reload round's composer
        cleared while no turn ever appeared in the conversation —
        the shell took the text and started nothing — and every
        downstream wait was then meaningless. A turn counts as
        started when the user-turn count grows past the pre-send
        snapshot, when the last user turn newly carries the prompt
        (virtualized lists can swap elements without growing the
        count), or when the page shows active generation (only a
        posted turn generates). The check FAILS OPEN — returns True
        — whenever it cannot judge: no pre-send snapshot, a snapshot
        that reads empty on a conversation the response baseline
        proves is not empty (the turn markup is unreadable on this
        shell), or a post-send read that breaks. Only a readable
        conversation that plainly gains no turn within the deadline
        fails the round."""
        if turns_before is None:
            return True
        base_count, base_last = turns_before
        if base_count == 0 and not base_last and resp_before is not None \
                and (resp_before[0] or 0) > 0:
            return True
        needle = " ".join(prompt.strip().split("\n")[0].split())[:60]
        deadline = time.time() + max(5, timeout_s)
        while True:
            self._dismiss_blocking_dialog()
            snap = self._user_turns_snapshot()
            if snap is None:
                return True
            count, last = snap
            if count > base_count:
                return True
            if needle and needle in last and (last != base_last or needle not in base_last):
                return True
            if self._generating():
                return True
            if time.time() >= deadline:
                return False
            try:
                self._page.wait_for_timeout(1000)
            except Exception:
                time.sleep(1.0)

    def _dismiss_blocking_dialog(self):
        """Dismiss a blocking modal dialog if one is up (Gemini's
        "Try a short break" usage interstitial — see
        _DISMISS_DIALOG_JS); True when one was dismissed. While that
        dialog is up a sent turn's answer never renders, and the ask
        otherwise waits out its full budget against a gate that one
        click clears (verified live on the Laptop VM guest, Dec 2
        2026). Each dismissal is logged so the event is visible in
        the daemon log."""
        try:
            label = self._page.evaluate(_DISMISS_DIALOG_JS)
        except Exception:
            return False
        if isinstance(label, str) and label:
            self.log(f"gemini-browser: ask dismissed a blocking dialog: {label}")
            return True
        return False

    def _generating(self):
        # The Stop button is the page's own "still streaming" signal:
        # _await_response consults it so a response whose text pauses
        # mid-stream is not mistaken for a finished, stable one.
        try:
            return self._page.locator(
                "button[aria-label*='Stop'], button[aria-label*='stop']"
            ).first.is_visible(timeout=1000)
        except Exception:
            return False

    def _await_response(self, timeout_s, baseline=None):
        """Wait for the NEW turn's answer, gated on the pre-send
        baseline snapshot (count, text). A text counts as the new
        turn's only when a response element appeared after the send
        (count grew) or the last element's text changed from the
        snapshot; the deadline returns "" — never a text the
        conversation already held. The ungated version returned the
        previous turn's answer for a turn that was never answered
        (verified live on the Laptop VM guest, Dec 2 2026: the
        primes list handed back for a "banana" ask whose turn sat
        blocked behind the break interstitial). Each poll also
        dismisses that interstitial if it has been served."""
        base_count, base_text = baseline if baseline is not None else (None, None)
        deadline = time.time() + max(10, timeout_s)
        last_fresh = ""
        stable = 0
        while time.time() < deadline:
            self._dismiss_blocking_dialog()
            text = self._response_text()
            fresh = False
            if text:
                if base_count is not None:
                    count = self._response_count()
                    if count is not None:
                        fresh = count > base_count or (
                            count == base_count and bool(base_text) and text != base_text)
                    else:
                        fresh = text != base_text
                else:
                    fresh = text != base_text
            if fresh:
                if text == last_fresh and not self._generating():
                    stable += 1
                    if stable >= 2:
                        return text
                else:
                    stable = 0
                    last_fresh = text
            else:
                stable = 0
            time.sleep(1.5)
        # Deadline: a fresh text that belongs to the new turn but
        # never polled stable (its text kept flickering while
        # generation finished) may still be returned; anything else
        # is "" — a blocked turn is an honest no-answer, not the
        # previous turn's answer wearing the new turn's clothes.
        if last_fresh and not self._generating():
            return last_fresh
        return ""

    # -- login -------------------------------------------------------------------
    def login_page(self):
        """Navigate to the app and return the login-flow page adapter.

        A signed-out profile is NOT redirected to the Google sign-in any
        more (verified live on the Mint VM, Dec 1 2026): the app shows a
        guest view with 'Sign in' controls, and the login flow's first
        step lives behind one of them. Follow the control so the flow
        starts on the real Google sign-in page."""
        if self._ctx is None:
            self.open()
        # While the flow sits on the Google sign-in page, navigating
        # back to the app would destroy it, so the whole follow-the-
        # control step is skipped there and the adapter is returned
        # as-is. (The worker's session holder may re-call this when a
        # previous call's navigation demonstrably did not take — see
        # gemini_web_worker.py — so this guard is load-bearing, not
        # merely defensive.)
        if "accounts.google.com" in (self._page.url or ""):
            return PlaywrightLoginPage(self._page)
        self._goto_app()
        if not self.signed_in():
            if not self._follow_signin_control():
                self.log("gemini-browser: signed out but no 'Sign in' control found on the app page")
        return PlaywrightLoginPage(self._page)

    def _follow_signin_control(self):
        """Click the app page's 'Sign in' control; True when clicked.

        When no control is found but the shell is showing its
        'Couldn't connect' banner — the app loads in that degraded
        state on the proot Chromium builds (verified live on the S24,
        Dec 2 2026: the first load renders no 'Sign in' control at
        all, and one Reload renders the full guest shell) — click
        Reload once and look again."""
        for attempt in (1, 2):
            for selector in _SIGNIN_SELECTORS:
                loc = self._page.locator(selector).first
                try:
                    if loc.is_visible(timeout=700):
                        loc.click(timeout=5000)
                        self._page.wait_for_timeout(2500)
                        return True
                except Exception:
                    continue
            if attempt == 1:
                # The banner's Reload control is not a <button> in
                # this shell (a button:text-is locator missed it live
                # while a text click landed) — use the text engine,
                # which matches any element carrying the label.
                reload_loc = self._page.locator(":text-is('Reload')").first
                try:
                    if not reload_loc.is_visible(timeout=700):
                        return False
                    reload_loc.click(timeout=5000)
                    self._page.wait_for_timeout(3500)
                except Exception:
                    return False
        return False
