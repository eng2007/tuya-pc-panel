#!/usr/bin/env python3
"""
Запуск Tuya PC Panel.

    python run.py               # http://127.0.0.1:8777
    python run.py --port 9000
    python run.py --no-browser
"""

from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import time
import webbrowser

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(ROOT, "app"))

from server import serve  # noqa: E402


def _alive(port: int) -> bool:
    """Уже запущено? На Windows два процесса могут сесть на один порт
    (SO_REUSEADDR), и тогда запросы уходят в «чужой» экземпляр."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8777)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()
    url = f"http://127.0.0.1:{args.port}"

    if _alive(args.port):
        print(f"Приложение уже запущено: {url}", flush=True)
        if not args.no_browser:
            webbrowser.open(url)
        return 0

    if not args.no_browser:
        threading.Thread(
            target=lambda: (time.sleep(0.8), webbrowser.open(url)),
            daemon=True,
        ).start()

    try:
        serve(args.port)
    except KeyboardInterrupt:
        print("\nостановлено")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
