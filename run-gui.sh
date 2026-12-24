#!/bin/bash
# run-gui.sh - one-click launcher for the ytdlp-downloader Web GUI (Linux / WSL)
#
# If the Web GUI is already running on port 8765, opens it immediately in the
# browser without starting a duplicate server. With an option (such as --lan) the
# app itself looks at the running one, and says so if the option cannot apply.
#
# The server listens on 127.0.0.1 only. For PIN-protected phone access over
# Wi-Fi or Tailscale, start it with: bash run-gui.sh --lan

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

URL="http://127.0.0.1:8765/"

# Fast path: already running -> just focus/open in browser.
if [[ $# -eq 0 ]] && command -v curl >/dev/null 2>&1 && curl -sf --max-time 1 "${URL}api/status" >/dev/null 2>&1; then
    if command -v cmd.exe >/dev/null 2>&1; then
        cmd.exe /c start "" "$URL" >/dev/null 2>&1 || true
    elif command -v xdg-open >/dev/null 2>&1; then
        xdg-open "$URL" >/dev/null 2>&1 &
    fi
    exit 0
fi

bash "$SCRIPT_DIR/run.sh" gui "$@"
RC=$?
if [[ $RC -ne 0 && "${YTDLP_PAUSE_ON_ERROR:-0}" == "1" ]]; then
    echo ""
    read -rp "Press Enter to close..."
fi
exit $RC
