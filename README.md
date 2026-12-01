# muse-ai-panel

One front door to three AIs — **Gemini**, **ChatGPT**, and **Perplexity** —
for a Muse (or any MCP client) to drive, on **Windows, Linux, and Android**.

The three engines are completely different under the hood (a Gemini API
connector, a Python MCP server driving a signed-in Chrome, a Node MCP server
driving a signed-in Chromium). This project does **not** merge their source.
It vendors each engine intact, hash-pinned, and puts one small Python
**driver** on top that speaks to all three through one common
request/response shape.

> Design rationale, alternatives considered, and risks: [DESIGN.md](DESIGN.md).
> Attribution and licenses: [NOTICE.md](NOTICE.md).

## The tools

Exposed identically through an MCP server and a CLI:

| Tool | What it does |
|---|---|
| `ask_gemini` | Ask Gemini (API connector, vendored `gemini.py` reused in-process) |
| `ask_chatgpt` | Ask ChatGPT (managed subprocess of the ChatGPT MCP; needs its Chrome/CDP session up and signed in) |
| `ask_perplexity` | Ask Perplexity (managed subprocess of the patched Perplexity MCP; can continue an existing thread by URL) |
| `panel_status` | Per-engine state — `ready` / `needs_signin` / `unavailable` / `error` — with a one-line reason each |

Every ask returns the same shape:

```json
{"engine": "gemini", "status": "ok", "answer": "…", "error": null, "elapsed_s": 1.23}
```

`status` is one of `ok | error | refused | needs_signin | unavailable`.
`needs_signin` and `unavailable` are first-class on purpose: the driver
**never launches a browser** and **never signs anyone in** — when a browser
isn't up or a session has expired, it says so plainly instead of retrying or
faking it. (Browser auto-launch is a planned later phase.)

There is deliberately **no consensus/panel-vote tool**. Cross-AI panel
rounds are carried by the driving agent itself, using the three ask tools.

## Quick start

```sh
# CLI
python3 panel.py status
python3 panel.py ask gemini "Reply with exactly one word: banana"
python3 panel.py ask chatgpt "Reply with exactly one word: banana"
python3 panel.py ask perplexity "What is a banana, briefly?" 
python3 panel.py ask perplexity "And its calories?" --thread <thread-url-from-previous-answer>

# MCP server (stdio) — point any MCP client at:
python3 panel.py serve
```

Exit codes follow the Gemini connector's convention: 0 success, 1
operational failure, 2 usage error. `--json` on `status`/`ask` prints the
raw response object. `-v` logs to stderr; a timestamped log file is always
kept (`PANEL_LOG_FILE`, default `<tempdir>/muse-ai-panel.log`).

## Configuration

`driver/config.json` (copy `driver/config.example.json`) — per machine:
engine install paths, the ChatGPT CDP URL, the Perplexity `DISPLAY`, command
lines. Paths may use `{HOME}`, `$VARS`, `~`. **No secrets in config, ever:**
the Gemini API key is read by the vendored `gemini.py` itself from its own
mechanisms (`GEMINI_API_KEY`/`GOOGLE_API_KEY` env, or
`~/.config/custom-gemini/api_key`); ChatGPT/Perplexity sessions live only in
those servers' own browsers.

Config lookup order: `$PANEL_CONFIG`, then `driver/config.json`, then
`~/.config/muse-ai-panel/config.json`, then built-in defaults.

## Install

The panel installs **alongside** the engine installs it drives; it does not
replace them.

- **Linux / Android (Termux, proot-Debian):** `sh scripts/install.sh`
  (copies to `~/muse-ai-panel`, writes a default config).
- **Windows:** `powershell -ExecutionPolicy Bypass -File scripts\install.ps1`.
- **Engines:** Gemini needs only Python 3 and a key. ChatGPT needs its
  install (see `engines/chatgpt/`) plus a Chrome running with CDP on
  `127.0.0.1:9222` signed in to ChatGPT. Perplexity needs the npm install
  with the patched dist pair — full procedure in
  `engines/perplexity/install-notes.md`.
- **Verify the vendored engines:** `sh scripts/verify_hashes.sh` checks
  every pinned file against `HASHES.txt`.
- **Perplexity browser failsafe (automatic, no per-device config):** on a
  device whose Chromium dies the instant it launches as the current user
  (the Galaxy S10's old-PRoot fake-root FD handling is the known case —
  Playwright reports `launchPersistentContext: Target page, context or
  browser has been closed`), the driver detects that exact launch-death
  signature on the first tool call and retries the server as a non-root
  user whose HOME carries its own Perplexity install + Playwright browsers
  (via `su`). The working route is cached in `driver/.perplexity_route.json`
  (never in `config.json`), results carry `"route": "failsafe:<user>"`
  while it is in use, and a cached route that later dies is dropped and
  re-detected. Every other device simply uses the standard launch.

## Tests

```sh
python3 driver/tests/test_offline.py   # fake engines; no network, no browsers
```

## Layout

```
panel.py                  entry point (CLI + MCP serve)
driver/                   the driver (core, MCP client, engine adapters, tests)
engines/gemini/           vendored Gemini connector CLI (hash-pinned)
engines/chatgpt/          vendored ChatGPT MCP fork (hash-pinned)
engines/perplexity/       patched dist pair + install notes (hash-pinned)
scripts/                  install + hash verification, per platform
HASHES.txt                sha256 of every vendored engine file
DESIGN.md                 the design document this was built from
NOTICE.md                 upstream attribution
LICENSE                   MIT for the driver + Gemini connector (Samuel Alan Falk)
```

## Not affiliated

Not affiliated with Google, OpenAI, or Perplexity AI, Inc. See NOTICE.md.
