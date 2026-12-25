#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Автоматический перехват auth_data из logcat (вариант без root: ReVanced GmsCore +
ReVanced Google Photos). Подключите устройство/эмулятор по ADB, запустите скрипт
и войдите в Google Photos — строка auth_data сохранится в data/auth_data.txt.

Использование:
    python tools/capture_adb_logcat.py [--adb adb] [--timeout 300]
"""

import argparse
import os
import re
import subprocess
import sys
import time
from urllib.parse import unquote

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_PATH = os.path.join(ROOT, "data", "auth_data.txt")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--timeout", type=int, default=300)
    args = parser.parse_args()

    print("Запускаю adb logcat... Войдите в Google Photos на устройстве/эмуляторе.")
    try:
        proc = subprocess.Popen(
            [args.adb, "logcat", "-v", "brief"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
        )
    except FileNotFoundError:
        print("adb не найден в PATH")
        return 1

    started = time.time()
    found = None
    try:
        while time.time() - started < args.timeout:
            line = proc.stdout.readline()
            if not line:
                if proc.poll() is not None:
                    break
                continue
            if "androidId=" not in line and "Email=" not in line:
                continue
            decoded = unquote(line)
            if "photos.native" not in decoded and "plus.photos" not in decoded:
                continue
            known = ("androidId=", "Email=", "Token=", "app=")
            positions = [line.find(key) for key in known if line.find(key) != -1]
            if not positions:
                continue
            candidate = line[min(positions):].strip()
            # logcat может добавить перевод строки; берём до первого пробела/перевода
            candidate = candidate.split()[0]
            if "Token=" in candidate and "Email=" in candidate:
                found = candidate
                break
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            proc.kill()

    if not found:
        print("auth_data не найдена за отведённое время.")
        print("Проверьте: ReVanced GmsCore установлен, Google Photos ReVanced открыт, вы вошли в аккаунт.")
        return 1

    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    with open(OUT_PATH, "w", encoding="utf-8") as file:
        file.write(found)
    print("auth_data сохранена в", OUT_PATH)
    print("Теперь можно отключить телефон: загрузка с ПК будет работать без него.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
