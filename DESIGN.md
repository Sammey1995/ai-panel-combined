# Design: One AI Panel Program — Gemini + ChatGPT + Perplexity, driven by Muse

**Status:** Design only. Written Dec 1, 2026, at Samuel's direction (Active task #3).
No code has been written, nothing has been built, and nothing from this project
has been posted anywhere. Samuel reads this doc and decides whether and how to
proceed.

**End result (Samuel's stated goal):** one script/program that lets Muse consult
Gemini, ChatGPT, and Perplexity through a single front door — including a
mechanical version of Samuel's AI panel rule — posted on GitHub under Samuel's
account (Sammey1995) when finished.

---

## 1. Goal and non-goals

### Goal

One driver program, installed in one place, that exposes one uniform way to:

- ask any one of the three AIs a question (`ask_gemini`, `ask_chatgpt`,
  `ask_perplexity`),
- ask all three at once and run Samuel's panel rule — share answers, cross-talk
  until all three agree, Muse voting — without Muse hand-carrying messages
  between three unrelated tools (`panel_consult`),
- report which engines are actually usable right now (`panel_status`).

### Non-goals (explicit)

- **No source-level merge.** The ChatGPT engine is Python; the Perplexity
  engine is TypeScript/Node; the Gemini connector is a small Python CLI.
  Merging their source into one codebase would break all three and make every
  future upstream fix unusable. The three engines stay intact, in their own
  languages and runtimes; only the *driver* is new code.
- **No reimplementation of the engines.** The driver calls the engines Samuel
  already has working and verified. It does not grow its own ChatGPT browser
  automation, its own Perplexity scraper, or its own Gemini client logic
  beyond reusing `gemini.py`'s.
- **No account automation.** Sign-ins stay Samuel's manual step (see §7). The
  driver never enters credentials, never copies cookies or session data.
- **No general-purpose agent framework.** This is a panel/consultation tool
  for Muse to drive, not a new personal-assistant platform.
- **No changes to the engines' repos as part of this project.** The two forks
  and the connector keep their own lives; this project consumes pinned,
  hash-verified copies of them (see §2).

---

## 2. What exists today (ground truth, Dec 1, 2026)

| Engine | Form | Language / runtime | Access method | Where it works today |
|---|---|---|---|---|
| Gemini (`custom.gemini`) | CLI: `bin/gemini.py` (`models`, `ask [--model M] [--] "prompt"`; exit 0 success/help, 1 API/network failure, 2 usage error; sha256 `9791ed66…`) | Python 3, stdlib-style HTTP to the Gemini API | API key: Muse-runtime surrogate on Muse's VM; elsewhere `GEMINI_API_KEY` env (then `GOOGLE_API_KEY`), or key file `~/.config/custom-gemini/api_key` read by the script itself | All 7 machines verified Dec 1, 2026 (Muse VM, Mint VM, PC, S24, tablet, S9+, S10) |
| ChatGPT (`chatgpt-automation-mcp`) | MCP server: `server.py` + `browser_controller.py`, 21 tools (`chatgpt_launch`, `chatgpt_send_and_get_response`, `chatgpt_get_conversation`, `chatgpt_get_last_response`, …) | Python, Playwright over CDP (`CDP_URL=http://127.0.0.1:9222`) into a signed-in Chrome | Samuel's signed-in ChatGPT web session in a local Chrome | Installed on six devices; desktop + mobile `get_conversation` both verified Dec 1, 2026 (S10 mobile fix, fork commits `7c26792` / `3c698b8`) |
| Perplexity (`perplexity-web-mcp`) | MCP server, tools `search`, `search_advanced`, `continue_thread`, `login` | TypeScript/Node (FastMCP), Playwright with a **visible** Chromium (`headless: false` — Cloudflare Turnstile blocks headless) | Samuel's signed-in Perplexity web session ("Continue with Google"), persisted by the server in its own browser profile | Installed and patch-verified on Mint VM, S24, tablet, and PC; **live search verified only on the Mint VM**; no install on S9+/S10; cannot run live on Muse's VM |

Perplexity working version = upstream npm v1.1.1 **plus Samuel's local patches**
(canonical copies in `~/workspace/custom-connectors/custom.perplexity-web/patched/`:
`search.js` sha256 `be7cf291…`, `index.js` sha256 `1e6150ea…`). Any npm reinstall
restores the broken stock files, so the patched pair — not the npm package — is
the artifact this project must carry.

### Licensing / attribution (checked Dec 1, 2026)

- **ChatGPT engine:** upstream `cbusillo/chatgpt-automation-mcp` is **MIT**
  (LICENSE file in the repo; copyright upstream). Samuel's fork keeps that
  license. Vendoring or submoduling it is permitted with the license and
  copyright notice retained.
- **Perplexity engine:** upstream `quequiere/perplexity-web-mcp` declares
  **MIT** (README license badge and "License: MIT — see LICENSE"). The local
  patched `dist` files themselves carry no license header, so before anything
  is published the upstream LICENSE file must be vendored alongside them and
  the patch files attributed as Samuel's modifications of an MIT work.
- **Gemini connector:** Samuel's own code (written for his Muse setup). It
  carries **no license file today**. Samuel, as author, chooses the license
  when the combined repo is published (MIT recommended, for consistency).
- **The new driver code:** Samuel's; same license choice.
- The combined repo must ship a `NOTICE`/`ATTRIBUTION` file naming both
  upstreams, their licenses, and which parts are Samuel's modifications.
  "Not affiliated with OpenAI / Google / Perplexity AI, Inc." disclaimers —
  the Perplexity upstream carries one about Perplexity's Terms of Service, and
  the combined repo should carry the equivalent for all three services.

---

## 3. Repo layout (for the eventual GitHub repo)

```
<repo>/
  README.md                What it is, install, usage, disclaimers
  LICENSE                  Samuel's license for driver + Gemini connector
  NOTICE.md                Upstream attribution (cbusillo MIT, quequiere MIT, patch notes)
  DESIGN.md                This document
  driver/
    panel.py               The driver: engine adapters, panel loop, CLI + MCP front door
    engines/
      gemini_engine.py     Thin wrapper importing the vendored gemini.py as a library
      chatgpt_engine.py    MCP-stdio client adapter for the ChatGPT server
      perplexity_engine.py MCP-stdio client adapter for the Perplexity server
    config.example.json    Paths/ports/model defaults — no secrets, ever
    tests/                 Offline tests (fake engines) + live smoke tests (marked as such)
  engines/
    gemini/
      gemini.py            Vendored copy of custom.gemini/bin/gemini.py (hash-pinned)
    chatgpt/
      ...                  Vendored copy of Samuel's fork (src/, pyproject, LICENSE, FIXES.md)
    perplexity/
      patched-dist/
        search.js          Samuel's patched v1.1.1 dist pair (hash-pinned)
        index.js
        PATCH-NOTE.md
      install-notes.md     "npm install v1.1.1, then overwrite dist with patched-dist, verify hashes"
  scripts/
    install.sh             Per-machine install (see §6); refuses to overwrite differing files without a hash check
    verify_hashes.sh       Compares every vendored engine file against the pinned hashes in HASHES.txt
  HASHES.txt               sha256 of every vendored engine file, as verified on Samuel's machines
```

### How the engines are brought in: vendored copies (recommended)

Three options were considered:

1. **Vendored copies (recommended).** The exact, hash-verified files Samuel
   runs today are copied into `engines/`. Pros: the repo is self-contained —
   anyone (including future Samuel) gets the *working* code, including the
   Perplexity patched dist pair that **does not exist anywhere upstream**;
   no dependency on upstream repos staying up (the ChatGPT upstream is
   already archived/read-only). Cons: updates are manual — when an engine
   changes, someone re-vendors and updates `HASHES.txt`. That is a feature
   here, not a bug: every engine change Samuel has shipped went through
   on-device verification first, and vendoring preserves that gate.
2. **Git submodules.** Cons: a submodule of Samuel's ChatGPT fork works, but
   the Perplexity engine can't be a submodule — the working artifact is two
   patched files *inside* an npm install, not a repo state; and the Gemini
   connector lives inside a connector folder, not its own repo. Submodules
   also make the GitHub page show near-empty folders to a casual visitor.
3. **Links / install-from-upstream instructions only.** Cons: reproduces
   exactly the broken state Samuel spent Nov 29–Dec 1 fixing (stock
   Perplexity v1.1.1 search does not work at all). Rejected.

**Recommendation: vendor all three, pin hashes, keep each engine's own
LICENSE in its folder, and document the re-vendor procedure in the README.**

---

## 4. The driver design

### Language: Python

- Two of the three engines are already Python (Gemini CLI, ChatGPT MCP), so
  the Gemini engine can be reused *in-process* with zero translation layer,
  and the ChatGPT adapter shares the ecosystem its server lives in.
- Python is present on every machine Samuel runs these on (including the
  Termux/proot installs); Node is only guaranteed where the Perplexity engine
  is installed. A Python driver starts everywhere; the Node engine is a child
  process it manages, not a runtime it needs for itself.
- Muse's existing helper scripts and connectors in Samuel's setup are
  predominantly Python/shell, so the driver fits the maintenance pattern
  Samuel already has.

### One internal shape for every engine

The driver defines one internal request/response pair; each engine adapter
translates to and from it. Nothing above the adapters ever sees an
engine-specific format.

**Request (in):**

```json
{
  "prompt": "string — the question or instruction",
  "thread": "optional — engine-specific continuation handle (ChatGPT: conversation state in the live browser; Perplexity: thread URL for continue_thread; Gemini: none — stateless, prior turns are resent as context)",
  "model": "optional — engine-specific model name (Gemini only in practice)",
  "timeout_s": 300
}
```

**Response (out), one per engine per call:**

```json
{
  "engine": "gemini | chatgpt | perplexity",
  "status": "ok | error | refused | needs_signin | unavailable",
  "answer": "string or null — the AI's reply text",
  "thread": "optional — continuation handle for the next call",
  "sources": ["optional — Perplexity citations when present"],
  "error": "string or null — one clean line when status is not ok",
  "elapsed_s": 0.0
}
```

`status` is deliberately richer than ok/error: `needs_signin` (browser
session gone — Samuel's manual step, the driver must say so instead of
retrying) and `refused` (the AI declined or went off-topic — panel_consult
treats this differently from a technical error, see §5) are first-class.

### How the driver talks to each engine

- **Gemini — in-process library call.** `gemini.py` is already structured as
  importable functions behind a CLI. The adapter imports the vendored copy
  and calls its ask path directly (same credential resolution order the CLI
  uses today: surrogate on Muse's VM, env vars, then the key file — the
  driver adds no new credential handling). Exit-code semantics map to the
  common shape: 0 → `ok`, 2 → caller error (driver bug, surfaced loudly),
  1 → `error` (or `unavailable` on quota, see §5).
- **ChatGPT — managed subprocess over MCP stdio.** The adapter starts
  Samuel's `server.py` as a child process and speaks MCP to it over
  stdin/stdout, using only three of its 21 tools for panel purposes:
  `chatgpt_send_and_get_response`, `chatgpt_get_conversation` (thread
  verification), and `chatgpt_status`. Prerequisites the adapter checks
  before starting: a Chrome is reachable at the configured CDP URL
  (default `http://127.0.0.1:9222`) **and** that session is signed in —
  checked via `chatgpt_status`, never assumed. If Chrome isn't up, the
  adapter reports `unavailable` with the reason; it does not launch a
  browser itself in v1 (each machine's Chrome/CDP startup differs — proot
  helper on the phones, native Chrome + `nchrome` on the S10, Xvfb Chrome
  on the Mint VM — and auto-launch is a per-machine problem for a later
  phase; see Open Decisions).
- **Perplexity — managed subprocess over MCP stdio.** The adapter starts
  the Node server (`node dist/index.js` in the patched install) and calls
  `search` for a fresh question or `continue_thread` with the stored thread
  URL for follow-ups. It first calls `login` to learn whether a session
  exists; `login` reporting no session maps to `needs_signin` and the
  driver stops there — Samuel signs in himself, in that server's visible
  Chromium window, exactly as today.

### Process lifecycle

- **Lazy start:** an engine subprocess starts on first use, not at driver
  start. `ask_gemini` never starts two browser servers.
- **One instance per engine per driver process,** reused across calls in a
  panel session (starting the Perplexity Chromium per question would be
  minutes of waste and repeated Turnstile exposure).
- **Health check before reuse:** a dead child is detected on write/read
  failure, restarted once, and the failure is reported in the response if
  the restart also fails — never silently retried in a loop.
- **Clean shutdown:** on driver exit, children get SIGTERM, then SIGKILL
  after a grace period; the *browsers themselves* (Samuel's Chrome, the
  Perplexity Chromium profile) are left as they were found — the driver
  owns server processes, not Samuel's browser sessions.
- **Timeouts everywhere:** every engine call carries the request timeout;
  a hung engine returns `error: timeout` and its subprocess is restarted
  before the next call. Panel rounds must never hang forever on one AI.

### The alternative considered: driver as a pure MCP proxy server

The driver could skip owning a CLI/library core and exist *only* as an MCP
server that proxies the two engine MCP servers and adds Gemini as a native
tool. That is in fact the front door recommended in §5 — but built **on top
of** the adapter core above, not instead of it: the same core also powers a
plain CLI, which is what makes the thing testable from a shell on a phone
(`panel ask gemini "…"`) and debuggable when the MCP layer itself is the
problem. One core, two front doors.

---

## 5. The front door: one MCP server + one CLI

Muse drives through whichever front door fits the moment; both call the
same core.

### MCP tools

| Tool | Inputs | Outputs | Notes |
|---|---|---|---|
| `ask_gemini` | `prompt`, optional `model`, optional `context` (prior turns to resend) | Common response object | Stateless engine; the driver resends context explicitly when a conversation matters. Gemini payloads pass through Headroom + Toonify compression when available (§5, panel rule). |
| `ask_chatgpt` | `prompt`, optional `new_chat` (bool) | Common response object (+ thread state lives in the browser session) | Uses `chatgpt_send_and_get_response`; verifies with `chatgpt_get_conversation` when the caller asks for verification. |
| `ask_perplexity` | `prompt`, optional `thread` (URL), optional `advanced` (bool → `search_advanced`) | Common response object incl. `sources` and `thread` | Fresh `search` returns the thread URL; follow-ups use `continue_thread`. |
| `panel_consult` | `question`, optional `max_rounds` (default 3), optional `engines` (default all three) | Panel result object (below) | The mechanical panel rule — §6. Long-running: minutes, not seconds. |
| `panel_status` | — | Per-engine: `ready / needs_signin / unavailable / quota`, one line each, with the reason | Cheap, no AI calls. This is what Muse checks before promising Samuel a panel run. |

**Panel result object:** the final agreed answer (or the explicit
non-agreement record), every engine's round-by-round answers, each engine's
final vote, Muse's vote and reasoning note, rounds used, and per-engine
status — so Samuel can audit *how* a consensus was reached, not just read
its conclusion.

### CLI (same verbs)

```
panel status
panel ask gemini|chatgpt|perplexity "prompt" [--thread URL] [--model M]
panel consult "question" [--max-rounds 3]
```

Exit codes follow the Gemini connector's convention Samuel already knows:
0 success, 1 operational failure (any required engine failed), 2 usage error.
`panel consult` exits 0 only on full agreement; non-agreement after max
rounds is exit 1 with the disagreement record printed — a script can tell
the difference.

---

## 6. `panel_consult`: Samuel's panel rule, mechanically

Samuel's standing rule (Dec 1, 2026, strengthened): consult ChatGPT, Gemini,
and Perplexity as a panel; share each one's answers with the others; keep
cross-talk going until **all three agree**; if one gets off topic or won't
answer, bring it back and be pushy; **Muse is a voting member** — the run
ends only when Muse also agrees with the conclusion. `panel_consult`
implements exactly that, no more and no less:

### Round structure

- **Round 0 — independent answers.** The question goes to all three engines
  (sequentially — see pacing below; the browser engines share one machine).
  No engine sees another's answer yet. This preserves three genuinely
  independent first takes.
- **Round 1..N — cross-talk.** Each engine receives: the original question,
  the *other two* engines' current answers (attributed by name), and a
  direct instruction: state whether you agree with the emerging conclusion;
  if not, say exactly what you disagree with and why. Each engine's reply
  is captured as (a) its updated answer and (b) its vote (below).
- **Muse's vote.** After each cross-talk round, Muse (the driver agent —
  the program records the vote; the *judgment* is Muse's, supplied through
  the MCP call or an interactive CLI prompt) records agree/disagree with a
  one-line reason. The program does not and cannot manufacture Muse's vote;
  in unattended runs `panel_consult` returns `awaiting_claude_vote` with the
  full record instead of faking consensus.
- **Termination.** The run ends in `agreement` only when, in the same round,
  all three engines vote agree **and** Muse votes agree. Anything else
  continues to the next round or ends in `no_agreement` (§ below).

### How agreement is judged: explicit asks (recommended)

Two options were considered:

1. **Explicit agreement asks (recommended).** Every cross-talk prompt ends
   with a required verdict line — the engine must reply with
   `VERDICT: AGREE` or `VERDICT: DISAGREE — <what and why>`. The driver
   parses that line; a missing/unparseable verdict counts as *not agreed*
   (fail-closed, the same philosophy as Samuel's other tools). This matches
   how the Dec 1 panels were actually run by hand — the AIs were asked
   directly and answered directly, and it worked (three rounds to consensus
   on the mobile-conversation fix, including one refinement round).
2. **Text similarity between answers.** Rejected: two answers can use
   near-identical words and disagree on the one number that matters, or
   agree completely in different words. Similarity measures wording, not
   agreement, and would let the program declare consensus Samuel's rule
   doesn't recognize.

### Max rounds and non-agreement

- Default `max_rounds = 3` cross-talk rounds (so up to 4 answers per
  engine). The Dec 1 panels converged in 2–3; 3 is a sane default, and the
  caller can raise it for a hard question.
- On `no_agreement` the driver returns the complete record — final answers,
  who disagreed with what, Muse's vote — and stops. It does **not** pick a
  winner, average the answers, or keep badgering forever. Samuel's rule is
  that disagreement gets carried back and forth; the machine's job is to do
  the carrying faithfully and then hand the honest deadlock to Samuel/Muse,
  not to manufacture agreement.

### Refusals and off-topic answers (the pushy rule)

- An engine reply with `status: refused`, an empty answer, or a reply that
  plainly doesn't address the question gets **one** firm re-ask per round:
  the original question restated, a note that the previous reply didn't
  answer it, and the verdict-line requirement repeated.
- A second refusal in the same round marks that engine `refused` for the
  round; the panel continues with the other two, and the final record says
  so. A panel that ends with an engine marked refused can end in
  `agreement` only if that engine later answers and agrees — otherwise
  `no_agreement` naming the refusal. (This mirrors Samuel's instruction to
  be pushy, without letting the program loop forever on a stonewalling AI.)

### Compression of Gemini payloads

Per Samuel's standing rule: when Headroom + Toonify (the tools in
`~/workspace/llm-optimization-tools/`) are available on the machine, Gemini
payloads — which in cross-talk rounds carry three AIs' answers and get
large — are compressed before sending, **when possible, and never blocking**:
if compression isn't available or fails on a payload, the uncompressed
payload is sent and the panel record notes it. (Known Dec 1 caveat:
Headroom's stubs were unresolvable on prose payloads in the CSP panel, so
in practice TOON-format compression is the working half today.)

### Rate limits and pacing

- The Gemini free tier returned **HTTP 429s on Dec 1, 2026** under nothing
  more than rapid same-key testing across devices. A panel run is far
  heavier: up to 12 Gemini calls plus two browser engines.
- Therefore: engine calls are **sequential, never parallel**, with a
  configurable minimum gap between Gemini calls (default 5 s), and
  exponential backoff on 429 (30 s → 60 s → 120 s, max 3 retries), after
  which Gemini is marked `quota` for the run and the panel ends
  `no_agreement (gemini quota)` rather than silently proceeding as a
  two-AI panel wearing a three-AI label.
- Browser engines get the same courtesy pacing between rounds (they share
  one machine's CPU and one Chrome profile each).

---

## 7. Where it runs

### Per-device reality (Dec 1, 2026)

| Machine | Gemini | ChatGPT | Perplexity | Full panel possible? |
|---|---|---|---|---|
| **Mint VM** | ✅ verified | ✅ verified | ✅ installed, **live-verified** | **✅ — the only machine where all three are proven together** |
| Samuel's PC | ✅ verified | ✅ installed | ✅ installed + patched, not live-verified | Probably — needs one live Perplexity test |
| S24 (phone, proot) | ✅ verified | ✅ verified | ✅ installed + patched, not live-verified | Probably — same one test |
| Tablet (proot) | ✅ verified | ✅ installed | ✅ installed + patched, not live-verified | Probably — same one test |
| S9+ | ✅ verified | ✅ installed | ❌ no install | ❌ (two-engine only) |
| S10 | ✅ verified | ✅ verified (mobile fix built here) | ❌ no install | ❌ (two-engine only) |
| Muse's VM | ✅ (surrogate) | ❌ cannot run browser engines | ❌ cannot run live | ❌ — Muse's VM *drives* panels that execute on Samuel's machines |

### Recommendation

- **Primary install: the Mint VM.** It is the only place all three engines
  are live-proven together, it's the machine Samuel's existing panel work
  already runs through, and `panel_consult` v1 is built and verified there.
- **Per-device installs after that** are the same driver + whichever engines
  that machine has: PC and phone/tablet become full-panel capable after a
  single live Perplexity verification each; S9+/S10 installs ship with
  Gemini + ChatGPT only and `panel_status` honestly reports Perplexity as
  `unavailable` there (a Perplexity install on those two is a separate
  decision — Open Decisions).
- **Muse's VM gets the driver in "remote" posture only** — i.e., Muse
  keeps doing what it does today (reaching the VM's installs over SSH) —
  because no browser engine can run on Muse's VM itself. The driver does
  not change that fact and doesn't pretend to.

---

## 8. Credentials, sign-ins, and the pre-publish sweep

- **Nothing secret in the repo. Ever.** No API keys, no cookies, no session
  files, no `.env` with real values. `config.example.json` contains paths
  and defaults only.
- **Gemini key** stays exactly where it is today: Muse-runtime surrogate
  on Muse's VM; `GEMINI_API_KEY`/`GOOGLE_API_KEY` env or
  `~/.config/custom-gemini/api_key` (mode 600) elsewhere. The driver reads
  it through `gemini.py`'s existing resolution and never logs, prints, or
  transmits it anywhere else.
- **ChatGPT and Perplexity sign-ins remain Samuel's manual step,** in the
  browsers those servers already use, exactly as today (Perplexity always
  "Continue with Google", by Samuel himself). The driver's only role is
  detecting `needs_signin` and saying so plainly.
- **Browser profiles are sealed.** The driver never opens, copies, parses,
  or moves a browser profile or session store — it talks to the running
  servers over MCP stdio and to Chrome over the CDP port Samuel's setup
  already exposes.
- **Pre-publish personal-information sweep (mandatory phase, §9):** before
  anything goes to GitHub, the whole repo tree gets the same treatment the
  two forks got on Dec 1 — grep the full tree for Samuel's name, usernames,
  email addresses, phone number, device IPs/hostnames, Tailscale addresses,
  and home paths; scrub or generalize every hit that isn't intentional
  public attribution (repo ownership itself); verify hashes after scrubbing;
  and re-run the sweep on the final tree, not a draft of it. The Perplexity
  patched files already went through this once (name scrub, Dec 1) — they
  get swept again anyway, in context.

---

## 9. Build phases (each with its verification test)

| # | Phase | Verification before moving on |
|---|---|---|
| 0 | **This design doc** — Samuel reviews and decides | Samuel's go-ahead on the Open Decisions (§11) |
| 1 | **Repo skeleton + Gemini adapter + ChatGPT adapter** — driver core, common response shape, CLI `status`/`ask`, vendored Gemini + ChatGPT engines with `HASHES.txt` | On the Mint VM: `panel ask gemini` returns "banana" to the banana prompt; `panel ask chatgpt` completes a send/get round-trip in the VM's signed-in Chrome; `verify_hashes.sh` passes; offline unit tests with fake engines pass |
| 2 | **Add the Perplexity adapter** — vendored patched dist pair + install notes | On the Mint VM: `panel ask perplexity` returns a real answer **with sources and a thread URL**, and a follow-up via `continue_thread` answers in the same thread (the exact test the connector passed Dec 1) |
| 3 | **The consensus loop** — `panel_consult` with rounds, verdict parsing, refusal re-ask, Muse's vote, pacing/backoff | A scripted dry run against fake engines (agree / disagree-then-agree / refuse / quota scenarios all terminate correctly), then one live low-stakes panel on the Mint VM that reaches agreement and produces a complete audit record |
| 4 | **Mint VM soak test** — the driver runs the way Muse will actually use it | Three live panels in a row on different question types (one factual, one judgment call, one code question) with no hung processes, no orphaned servers, and `panel_status` accurate before and after |
| 5 | **Device rollout** — PC, then phone, then tablet; S9+/S10 Gemini+ChatGPT installs | Per machine: `panel status` truthful; one live Perplexity verification on PC/phone/tablet each (promotes them to full-panel); banana test per engine per machine |
| 6 | **GitHub publish** — sweep (§8), attribution (§2), README, then post under Sammey1995 | Sweep report clean on the final tree; a fresh clone in a scratch folder passes `verify_hashes.sh` and the Phase-1 smoke tests; Samuel reviews the repo page before it's announced anywhere |

No phase starts until the previous phase's verification passes. If a phase's
verification fails twice on the same root cause, work stops and Samuel gets
the failure report before any third attempt — the same discipline the engine
fixes used.

---

## 10. Risks and fragilities (stated plainly)

- **Perplexity selector breakage — the most fragile engine, by far.** Its
  stock code already broke completely once (the `#ask-input` selector) and
  upstream's latest release is still broken; every Perplexity UI change can
  break the patched pair again. The driver cannot fix this; it can only
  report `error` honestly. Expect periodic re-patch work like Nov 29–Dec 1.
- **ChatGPT layout/CSP changes.** The Dec 1 history is the warning: a CSP
  change broke readiness checks, and the mobile layout silently broke
  `get_conversation`. OpenAI changes the web UI often and without notice;
  the desktop-first/mobile-fallback design survives *some* changes, not all.
  Known standing limitation: virtualized long mobile threads return only
  the turns rendered in the DOM.
- **Gemini free-tier quota.** 429s were hit Dec 1 under light testing. A
  panel habit will hit them harder; pacing and backoff (§6) mitigate but
  cannot create quota. A paid tier would change this math — that's Samuel's
  call, and his standing rule is free tier only, never enable billing.
- **Browser-session expiry.** Both browser engines ride Samuel's signed-in
  web sessions; those expire, get challenged (Turnstile, Google checks), or
  get logged out by the services. Every expiry is a Samuel-manual-step
  event; the driver detects and reports, never works around.
- **Single-machine contention.** On any one machine the two browser engines
  plus the panel's sequential pacing make `panel_consult` a minutes-long
  operation, and other work using the same Chrome (e.g. another agent's
  ChatGPT consultation on the shared VM Chrome, as happened Dec 1) can
  interleave. Panels should not be run in parallel on the same machine.
- **Upstream drift.** The ChatGPT upstream is archived (no fixes coming —
  Samuel's fork *is* the maintained line now). The Perplexity upstream may
  release a fixed version someday, at which point the patched pair should
  be re-evaluated against it rather than carried forever out of habit.
- **Verdict parsing.** The explicit-verdict design (§6) depends on three
  commercial AIs reliably emitting a verdict line. Fail-closed parsing
  turns a sloppy reply into "not agreed" — safe, but it can burn rounds.
  The Phase-3 dry runs exist to measure this before Samuel relies on it.

---

## 11. OPEN DECISIONS FOR SAMUEL

Nothing in this section is decided by this document. Building starts only
after Samuel answers these (or tells Muse to pick and report back):

1. **Repo name** — e.g. `ai-panel`, `muse-ai-panel`, `panel-of-three`, or a name of Samuel's. (It will sit next to his two forks on github.com/Sammey1995.)
2. **Public or private** — the forks are public; a public repo shares the fixes with everyone (and shows the personal-information sweep was done right), a private one keeps Samuel's setup details to himself until he chooses otherwise.
3. **Primary target machine confirmed** — this design recommends building and verifying v1 on the Mint VM first, with other machines in Phase 5. Confirm, or name a different first machine.
4. **Is `panel_consult`'s consensus loop in v1, or a later phase?** — v1 could ship as just the three `ask_*` tools + `panel_status` (simpler, sooner), with the consensus loop as Phase 3 exactly as scheduled — or the loop can be deferred to a v2 after the simple version proves itself in daily use.
5. **Vendored engines or submodules** — this design recommends vendored, hash-pinned copies (§3). Confirm, or direct submodules (accepting that the Perplexity patched pair still has to be vendored either way).
6. **Perplexity on the S9+ and S10** — install it there (full panel on all six devices, more sign-in/session upkeep) or leave those two as Gemini+ChatGPT machines?
7. **Browser auto-launch** — v1 as designed never launches Chrome/Chromium itself; it reports `unavailable` when a browser isn't up. Should a later phase teach the driver to start each machine's browser the way Samuel's helpers do today, or should starting browsers stay a separate, manual/helper step?
8. **License for Samuel's own code** (driver + Gemini connector) — MIT recommended for consistency with both upstreams; Samuel as author makes the final call.

---

*End of design. Awaiting Samuel's decisions on §11.*

---

## Decisions recorded (Samuel, Dec 1, 2026 — asked one at a time, answered in chat)

1. **Repo name:** `muse-ai-panel`
2. **Visibility:** Public
3. **Primary target machine:** Mint VM first
4. **Consensus loop:** NOT included — no panel_consult consensus machinery; the program provides the individual ask tools and Muse carries panel rounds manually, as today.
5. **Engines in repo:** Vendored copies, hash-pinned.
6. **Perplexity on S9+ and S10:** Install it there too — full set of three on every device.
7. **Browser auto-launch:** Yes, in a later phase — teach the driver to launch the browsers; v1 reports unavailable when a browser isn't up.
8. **License:** Engines keep their upstream licenses (both MIT; vendored copies carry their LICENSE files + NOTICE attribution). Samuel's own code (driver + Gemini connector): MIT, for consistency with the engines.
