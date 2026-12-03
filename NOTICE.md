# Attribution / NOTICE

muse-ai-panel combines original work with two upstream open-source projects.
All licenses are MIT; each vendored engine keeps its own LICENSE file in its
folder.

## Original work (this repo's driver + Gemini connector)

- `driver/`, `panel.py`, `scripts/`, and `engines/gemini/gemini.py` are
  © 2026 Sammey1995 (https://github.com/Sammey1995), released under the
  MIT License (see the root `LICENSE` file).

## ChatGPT engine — `engines/chatgpt/`

- Upstream: **cbusillo/chatgpt-automation-mcp** (MIT, © upstream authors;
  see `engines/chatgpt/LICENSE`). The upstream repo is archived/read-only.
- Vendored here from **Sammey1995/chatgpt-automation-mcp**, Sammey1995's fork,
  at its Dec 1, 2026 state (fork commits `7c26792` / `3c698b8`), which adds:
  the current composer selector, CSP-safe readiness checks, the mobile send
  fix, lazy launch in `chatgpt_status`, and the mobile-layout
  `get_conversation` fallback (`_get_conversation_mobile`). See
  `engines/chatgpt/FIXES.md` and `engines/chatgpt/FORK.md`.

## Perplexity engine — `engines/perplexity/`

- Upstream: **quequiere/perplexity-web-mcp** v1.1.1 (MIT, © quequiere; see
  `engines/perplexity/LICENSE`).
- The upstream npm package is NOT vendored whole. What is vendored is
  Sammey1995's **patched `dist` pair** (`patched-dist/search.js`,
  `patched-dist/index.js`), because stock v1.1.1 search is broken (stale
  `#ask-input` composer selector) and no upstream fix exists. The patches
  fix the composer selector, add thread continuation (`continue_thread`),
  and surface thread URLs in results. Full change list:
  `engines/perplexity/patched-dist/PATCH-NOTE.md`. Install procedure:
  `engines/perplexity/install-notes.md`.

## Disclaimers

This project is not affiliated with Google, OpenAI, or Perplexity AI, Inc.
It automates the public web interfaces of those services through the user's
own signed-in sessions and, for Gemini, the official API with the user's own
key. Automating a service's web interface may conflict with that service's
Terms of Service; you are responsible for your own use. No credentials,
cookies, or session data are included in this repository.
