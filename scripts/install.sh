#!/bin/sh
# muse-ai-panel installer for Linux and Android (Termux / proot-Debian).
#
#   sh scripts/install.sh [--target DIR] [--force]
#
# Copies this repo to the target (default ~/muse-ai-panel) and writes a
# machine-local driver/config.json IF none exists. It never touches the
# engine installs themselves (Gemini connector, chatgpt-automation-mcp,
# perplexity-web-mcp) — the panel installs ALONGSIDE them and points at
# them through the config. If the target exists and differs, it refuses
# unless --force is given (and then it backs the old tree up first).
set -eu
SRC=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
TARGET="$HOME/muse-ai-panel"
FORCE=0
while [ $# -gt 0 ]; do
  case "$1" in
    --target) TARGET="$2"; shift 2 ;;
    --force) FORCE=1; shift ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

if [ -d "$TARGET" ] && [ "$TARGET" != "$SRC" ]; then
  if ! diff -qr --exclude=config.json --exclude=__pycache__ "$SRC" "$TARGET" >/dev/null 2>&1; then
    if [ "$FORCE" != "1" ]; then
      echo "target $TARGET exists and differs — refusing to overwrite (use --force)" >&2
      exit 1
    fi
    mv "$TARGET" "$TARGET.bak-premuseaipanel-$(date +%Y%m%d%H%M%S)"
    echo "old tree backed up"
  fi
fi
if [ "$TARGET" != "$SRC" ]; then
  mkdir -p "$TARGET"
  cp -r "$SRC/." "$TARGET/"
fi

if [ ! -f "$TARGET/driver/config.json" ]; then
  cp "$TARGET/driver/config.example.json" "$TARGET/driver/config.json"
  echo "wrote default $TARGET/driver/config.json — edit paths/DISPLAY for this machine"
else
  echo "kept existing $TARGET/driver/config.json"
fi

if [ ! -f "$TARGET/driver/credentials.conf" ]; then
  cp "$TARGET/driver/credentials.example.conf" "$TARGET/driver/credentials.conf"
  chmod 600 "$TARGET/driver/credentials.conf"
  echo "wrote $TARGET/driver/credentials.conf (mode 600, empty placeholders) — fill in browser-login credentials yourself if you want them; never commit or share this file"
else
  echo "kept existing $TARGET/driver/credentials.conf"
fi
echo "installed to $TARGET"
echo "try:  python3 $TARGET/panel.py status"
