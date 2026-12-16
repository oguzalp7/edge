#!/usr/bin/env bash
set -euo pipefail

EDGE_ROOT="${1:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"

if ! command -v uv >/dev/null 2>&1; then
    echo "Installing uv..."
    curl -LsSf https://astral.sh/uv/install.sh | sh
    export PATH="$HOME/.local/bin:$PATH"
fi

uv python install 3.11

export PYTHONPATH="${EDGE_ROOT}${PYTHONPATH:+:$PYTHONPATH}"
uv run --python 3.11 --no-project --offline python -c "from tools.common.env import cache_python_executable; print(cache_python_executable())"

EDGE_BIN="${EDGE_ROOT}/bin/edge"

if [ "$(uname -s)" = "Darwin" ]; then
    LAUNCH_DIR="${HOME}/Library/LaunchAgents"
    mkdir -p "${LAUNCH_DIR}"
    cat > "${LAUNCH_DIR}/com.edge.node.sync.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.edge.node.sync</string>
  <key>ProgramArguments</key><array><string>${EDGE_BIN}</string><string>node</string><string>sync</string></array>
  <key>StartInterval</key><integer>900</integer>
</dict></plist>
EOF
    cat > "${LAUNCH_DIR}/com.edge.node.update.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.edge.node.update</string>
  <key>ProgramArguments</key><array><string>${EDGE_BIN}</string><string>node</string><string>update</string></array>
  <key>StartInterval</key><integer>86400</integer>
</dict></plist>
EOF
    launchctl load -w "${LAUNCH_DIR}/com.edge.node.sync.plist" >/dev/null 2>&1 || true
    launchctl load -w "${LAUNCH_DIR}/com.edge.node.update.plist" >/dev/null 2>&1 || true
else
    CURRENT_CRON="$(crontab -l 2>/dev/null || true)"
    {
        printf '%s\n' "${CURRENT_CRON}" | grep -v "${EDGE_BIN} node sync" | grep -v "${EDGE_BIN} node update" || true
        printf '*/15 * * * * %s node sync >/dev/null 2>&1\n' "${EDGE_BIN}"
        printf '0 9 * * * %s node update >/dev/null 2>&1\n' "${EDGE_BIN}"
    } | crontab -
fi

echo "Edge node setup complete (uv + Python 3.11 + scheduler)."
