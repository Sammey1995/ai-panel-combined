#!/usr/bin/env python3
"""muse-ai-panel entry point.

Usage:
  python3 panel.py status [--json]
  python3 panel.py ask gemini|chatgpt|perplexity "prompt" [--json]
  python3 panel.py serve            # MCP server on stdio
"""
import os
import sys

# The driver package lives next to this file, not on the caller's path:
# panel.py gets invoked from arbitrary working directories (scheduled
# jobs, other machines' shells, MCP host configs), so anchor the import
# to this file's own location rather than the cwd — otherwise the same
# command would work in one shell and fail with ModuleNotFoundError in
# another.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from driver.panel import main

if __name__ == "__main__":
    sys.exit(main())
