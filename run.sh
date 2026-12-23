#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Run the agent in the foreground (see deploy/install.sh for systemd --user service).
set -euo pipefail
cd "$(dirname "$0")"
export DISPLAY="${DISPLAY:-:0}"
export XAUTHORITY="${XAUTHORITY:-$HOME/.Xauthority}"
exec python3 agent.py "$@"
