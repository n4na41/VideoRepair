"""Double-click launcher; runs locally, and reuses a running instance."""
from __future__ import annotations

import argparse
import json
import logging
import os
import socket
import sys
import threading
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

from version import APP_NAME


def running_tool(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/info", timeout=0.5) as response:
            return json.load(response).get("name") == APP_NAME
    except (OSError, ValueError, urllib.error.URLError):
        return False


def main():
    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument("--port", type=int, default=8899)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--strict-port", action="store_true", help="Fail rather than reuse or change the requested port")
    options = parser.parse_args()
    port = options.port
    if not 1024 <= port <= 65535:
        parser.error("port must be between 1024 and 65535")
    if running_tool(port):
        if options.strict_port:
            raise RuntimeError("The requested port is already in use.")
        if not options.no_browser:
            webbrowser.open(f"http://127.0.0.1:{port}")
        return
    for candidate in range(port, min(port + 20, 65536)):
        with socket.socket() as test_socket:
            try:
                test_socket.bind(("127.0.0.1", candidate))
                port = candidate
                break
            except OSError:
                if options.strict_port:
                    raise RuntimeError("The requested port is already in use.") from None
                continue
    else:
        raise RuntimeError("No available localhost port; choose --port.")
    from app import DATA_ROOT, app
    import uvicorn

    log_path = DATA_ROOT / "server.log"
    if sys.stdout is None:
        sys.stdout = log_path.open("a", encoding="utf-8", buffering=1)
    if sys.stderr is None:
        sys.stderr = log_path.open("a", encoding="utf-8", buffering=1)
    if not options.no_browser:
        def open_when_ready():
            for _ in range(100):
                if running_tool(port):
                    webbrowser.open(f"http://127.0.0.1:{port}")
                    return
                threading.Event().wait(0.2)
        threading.Thread(target=open_when_ready, daemon=True).start()
    print(f"{APP_NAME}: http://127.0.0.1:{port}", flush=True)
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="info", access_log=False,
                            loop="asyncio", http="h11", ws="none", lifespan="off",
                            log_config=None if getattr(sys, "frozen", False) else uvicorn.config.LOGGING_CONFIG)
    server = uvicorn.Server(config)
    app.state.shutdown_callback = lambda: setattr(server, "should_exit", True)
    server.run()


if __name__ == "__main__":
    main()
