#!/usr/bin/env python3
"""Fake vendored gemini.py for offline tests (same surface the adapter uses)."""
import sys

DEFAULT_MODEL = "fake-model-1"


def cmd_models():
    print('{"count": 1, "models": ["models/fake-model-1"]}')
    return 0


def cmd_ask(model, prompt):
    if "BLOCKME" in prompt:
        print("error: the provider blocked the prompt (SAFETY)", file=sys.stderr)
        return 1
    if "RATEME" in prompt:
        print("error: HTTP 429 Too Many Requests: quota exceeded", file=sys.stderr)
        return 1
    if "NOKEY" in prompt:
        print("error: no gemini api key configured for this account", file=sys.stderr)
        return 1
    if "BADKEY" in prompt:
        print("error: HTTP 403 PERMISSION_DENIED: API key not valid", file=sys.stderr)
        return 1
    print(f"FAKE GEMINI ANSWER (model={model}): {prompt}")
    return 0
