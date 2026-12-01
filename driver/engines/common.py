"""Shared types for the muse-ai-panel driver engines."""

import time

STATUSES = ("ok", "error", "refused", "needs_signin", "unavailable")


def response(engine, status, answer=None, thread=None, sources=None, error=None, started=None):
    out = {
        "engine": engine,
        "status": status,
        "answer": answer,
        "error": error,
        "elapsed_s": round(time.time() - started, 2) if started else 0.0,
    }
    if thread:
        out["thread"] = thread
    if sources:
        out["sources"] = sources
    return out


# Phrases that mean the AI itself declined, as opposed to a technical failure.
REFUSAL_MARKERS = (
    "i can't help with that",
    "i cannot help with that",
    "i'm unable to help with that",
    "i am unable to help with that",
    "i can't assist with that",
    "i cannot assist with that",
)


def looks_like_refusal(text):
    if not text:
        return False
    low = text.lower()
    return any(marker in low for marker in REFUSAL_MARKERS)
