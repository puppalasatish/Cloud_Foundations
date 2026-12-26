"""Start all three services locally (no Docker) and stop them on Ctrl+C.

Usage (from the repo root, with app/requirements.txt installed):
    python scripts/run_local.py
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent / "app"
SERVICES = [
    ("catalog", "catalog.main:app", 8001),
    ("orders", "orders.main:app", 8002),
    ("gateway", "gateway.main:app", 8000),
]


def main() -> int:
    env = {
        **os.environ,
        "CATALOG_URL": "http://127.0.0.1:8001",
        "ORDERS_URL": "http://127.0.0.1:8002",
        "PYTHONUNBUFFERED": "1",
    }
    procs = []
    for name, target, port in SERVICES:
        cmd = [sys.executable, "-m", "uvicorn", target, "--port", str(port), "--no-access-log"]
        procs.append(subprocess.Popen(cmd, cwd=APP_DIR, env={**env, "SERVICE_NAME": name}))
        print(f"started {name} on http://127.0.0.1:{port}")
    print("gateway: http://127.0.0.1:8000/api/books   (Ctrl+C to stop)")
    try:
        while all(p.poll() is None for p in procs):
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        for p in procs:
            if p.poll() is None:
                p.terminate()
        for p in procs:
            p.wait(timeout=10)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
