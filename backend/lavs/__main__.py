"""Backend entry point. The desktop shell passes the token in LAVS_TOKEN and reads the READY line."""
from __future__ import annotations

import argparse
import json
import os
import secrets
import socket
import sys
import threading
from pathlib import Path

import uvicorn


def main() -> None:
    a = argparse.ArgumentParser()
    a.add_argument("--port", type=int, default=0)
    a.add_argument("--frontend", default=str(Path(__file__).resolve().parents[2] / "frontend" / "dist"))
    a.add_argument("--watch-stdin", action="store_true", help="exit when the parent process closes our stdin")
    o = a.parse_args()
    token = os.environ.pop("LAVS_TOKEN", "") or secrets.token_urlsafe(32)
    from .api import create
    s = socket.socket()
    s.bind(("127.0.0.1", o.port))
    port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(create(token, Path(o.frontend)), log_level="warning", access_log=False, timeout_graceful_shutdown=4))
    if o.watch_stdin:
        def watch() -> None:
            try:
                while sys.stdin.buffer.read(1):
                    pass
            except (OSError, ValueError):
                pass
            server.should_exit = True
            threading.Timer(15, lambda: os._exit(1)).start()
        threading.Thread(target=watch, daemon=True).start()
    ready = {"port": port}
    if not o.watch_stdin:
        ready["url"] = f"http://127.0.0.1:{port}/auth?t={token}"

    original = server.startup

    async def startup(sockets=None):  # type: ignore[no-untyped-def]
        await original(sockets)
        print("READY " + json.dumps(ready), flush=True)
    server.startup = startup  # type: ignore[method-assign]
    server.run(sockets=[s])


if __name__ == "__main__":
    main()
