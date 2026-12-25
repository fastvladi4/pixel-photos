"""Вспомогательный процесс: ждёт завершения старого сервера и поднимает новый без окна консоли."""

import argparse
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path


def _pid_alive(pid: int) -> bool:
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    import ctypes
    handle = ctypes.windll.kernel32.OpenProcess(0x00100000, False, int(pid))
    if not handle:
        return False
    try:
        return ctypes.windll.kernel32.WaitForSingleObject(handle, 0) != 0
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def _server_ready(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/update/ping", timeout=1.0) as resp:
            return resp.status == 200
    except Exception:  # noqa: BLE001
        return False


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pid", type=int, required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument("--delay", type=float, default=1.5)
    args = parser.parse_args()

    base = Path(args.base).resolve()
    time.sleep(max(0.2, args.delay))

    # Ждём завершения старого процесса (до 15 сек)
    deadline = time.time() + 15
    while time.time() < deadline and _pid_alive(args.pid):
        time.sleep(0.2)
    if _pid_alive(args.pid):
        try:
            subprocess.run(["taskkill", "/PID", str(args.pid), "/F"], capture_output=True, timeout=10)
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1.0)

    # Если супервизор уже поднял новый сервер — ничего не делаем
    check_until = time.time() + 4
    while time.time() < check_until:
        if _server_ready(args.port):
            return 0
        time.sleep(0.3)

    python_dir = Path(sys.executable).resolve().parent
    # Предпочитаем pythonw.exe (совсем без консоли), иначе python.exe с CREATE_NO_WINDOW
    pythonw = python_dir / "pythonw.exe"
    exe = str(pythonw) if pythonw.is_file() else str(python_dir / "python.exe")

    logs_dir = base / "logs"
    logs_dir.mkdir(exist_ok=True)
    creationflags = 0
    if os.name == "nt":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

    with open(logs_dir / "server.log", "ab") as log_f:
        proc = subprocess.Popen(
            [exe, str(base / "app.py")],
            cwd=str(base),
            stdout=log_f,
            stderr=subprocess.STDOUT,
            creationflags=creationflags,
            close_fds=True,
        )

    # Дожидаемся поднятия порта (до 30 сек)
    ready_deadline = time.time() + 30
    while time.time() < ready_deadline:
        if _server_ready(args.port):
            return 0
        if proc.poll() is not None:
            break
        time.sleep(0.5)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
