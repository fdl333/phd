from __future__ import annotations

import json
import os
import socket
import struct
import subprocess
import sys
from pathlib import Path


BRIDGE_HOST = "127.0.0.1"
BRIDGE_PORT = 49273


def app_dir() -> Path:
    return Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent


def gui_exe() -> Path:
    if getattr(sys, "frozen", False):
        return app_dir() / "PH Downloader.exe"
    return app_dir() / "ph_gui.py"


def read_message() -> dict | None:
    raw_length = sys.stdin.buffer.read(4)
    if len(raw_length) == 0:
        return None
    if len(raw_length) != 4:
        raise ValueError("Invalid native message length")

    message_length = struct.unpack("<I", raw_length)[0]
    if message_length <= 0 or message_length > 1024 * 1024:
        raise ValueError("Native message length out of range")

    message = sys.stdin.buffer.read(message_length)
    if len(message) != message_length:
        raise ValueError("Incomplete native message")

    return json.loads(message.decode("utf-8"))


def write_message(message: dict) -> None:
    encoded = json.dumps(message).encode("utf-8")
    sys.stdout.buffer.write(struct.pack("<I", len(encoded)))
    sys.stdout.buffer.write(encoded)
    sys.stdout.buffer.flush()


def send_to_running_app(url: str) -> bool:
    try:
        with socket.create_connection((BRIDGE_HOST, BRIDGE_PORT), timeout=0.5) as client:
            payload = json.dumps({"type": "enqueue_urls", "urls": [url]}).encode("utf-8")
            client.sendall(payload + b"\n")
        return True
    except OSError:
        return False


def start_app(url: str) -> None:
    target = gui_exe()
    if getattr(sys, "frozen", False):
        subprocess.Popen([str(target), url], cwd=str(app_dir()), close_fds=True)
        return

    subprocess.Popen([sys.executable, str(target), url], cwd=str(app_dir()), close_fds=True)


def enqueue_url(url: str) -> bool:
    if send_to_running_app(url):
        return True

    start_app(url)
    return True


def main() -> int:
    try:
        message = read_message()
        if not message:
            return 0

        url = str(message.get("url") or "").strip()
        if not url:
            write_message({"ok": False, "error": "No URL provided"})
            return 0

        enqueue_url(url)
        write_message({"ok": True})
    except Exception as exc:
        write_message({"ok": False, "error": str(exc)})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
