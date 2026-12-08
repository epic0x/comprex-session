"""Ask the running gateway to reload plugins over its control socket, only when no gateway turn is active.

Only `gateway:*` rows count: `reload-plugins` touches the gateway process alone, so a long CLI session
(its own process) must not block it forever.

Usage: HERMES_SRC=<path to the Hermes source tree> <hermes venv python> reload_when_idle.py [max_wait_seconds=7200]
Uses $HERMES_HOME (default ~/.hermes) and the `hermes` command on PATH (override with HERMES_BIN).
"""
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERMES_HOME = Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes"))
if os.environ.get("HERMES_SRC"):
    sys.path.insert(0, os.environ["HERMES_SRC"])
HERMES_BIN = os.environ.get("HERMES_BIN") or shutil.which("hermes") or "hermes"
max_wait = int(sys.argv[1]) if len(sys.argv) > 1 else 7200
deadline = time.time() + max_wait
while time.time() < deadline:
    out = subprocess.run([HERMES_BIN, "sessions", "active"], capture_output=True, text=True).stdout
    busy = [line for line in out.splitlines() if line.startswith("gateway:")]
    if not busy:
        try:
            from gateway.control_socket import reload_gateway_plugins
        except ImportError:
            print("this Hermes has no reload-plugins control socket; restart the gateway service "
                  "when no turn is running")
            sys.exit(2)
        ans = reload_gateway_plugins(HERMES_HOME) or {}
        print(time.strftime("%H:%M:%S"), "reloaded:", ans.get("reloaded"),
              "session-handoff loaded:", "session-handoff" in (ans.get("plugins") or []),
              "adapters_rewired:", ans.get("adapters_rewired"))
        break
    time.sleep(10)
else:
    print("gateway never idle within", max_wait, "s; not reloaded")
