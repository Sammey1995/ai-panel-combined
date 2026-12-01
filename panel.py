#!/usr/bin/env python3
"""muse-ai-panel entry point.

Usage:
  python3 panel.py status [--json]
  python3 panel.py ask gemini|chatgpt|perplexity "prompt" [--json]
  python3 panel.py serve            # MCP server on stdio
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from driver.panel import main

if __name__ == "__main__":
    sys.exit(main())
