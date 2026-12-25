#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Автоматическая установка интеграции Pixel Photos в ShareX (Custom Uploader).

Что делает:
  1. Находит папку настроек ShareX (обычно C:\\Users\\<user>\\Documents\\ShareX).
  2. Бэкапит UploadersConfig.json и добавляет туда Custom Uploader «Pixel Photos»
     (для изображений и файлов) — остальные настройки и твои загрузчики не трогает.
  3. Пишет рядом файл `Pixel Photos.sxcu` (можно импортировать вручную двойным кликом).
  4. Перезапускает ShareX, чтобы настройки подхватились.

Примеры:
  python install_sharex.py --yes
  python install_sharex.py --server http://192.168.1.50:5000 --album "ShareX" --yes
  python install_sharex.py --uninstall --yes
"""

import argparse
import json
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib import request as urlrequest

PROJECT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_DIR))

from backend.core.sharex_config import build_custom_uploader  # noqa: E402

DEFAULT_SERVER = "http://127.0.0.1:5000"


def find_sharex_config_dir(explicit: str = None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()

    candidates = []
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", "[Environment]::GetFolderPath('MyDocuments')"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
        )
        docs = (result.stdout or "").strip()
        if docs:
            candidates.append(Path(docs) / "ShareX")
    except Exception:  # noqa: BLE001
        pass

    home = Path.home()
    candidates.extend([
        home / "Documents" / "ShareX",
        home / "OneDrive" / "Documents" / "ShareX",
    ])
    for folder in candidates:
        if (folder / "UploadersConfig.json").exists() or (folder / "ApplicationConfig.json").exists():
            return folder
    return candidates[0]


def find_sharex_exe() -> str:
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", "(Get-Process -Name ShareX -ErrorAction SilentlyContinue | Select-Object -First 1).Path"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
        )
        path = (result.stdout or "").strip()
        if path and Path(path).exists():
            return path
    except Exception:  # noqa: BLE001
        pass
    for candidate in (
        Path(r"C:\Program Files\ShareX\ShareX.exe"),
        Path(r"C:\Program Files (x86)\ShareX\ShareX.exe"),
    ):
        if candidate.exists():
            return str(candidate)
    return "ShareX.exe"


def is_sharex_running() -> bool:
    # Читаем байтами, чтобы tasklist не падал с UnicodeDecodeError на разных кодировках Windows
    result = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq ShareX.exe", "/NH"],
        capture_output=True, timeout=10,
    )
    out = (result.stdout or b"").decode("latin-1", errors="ignore").lower()
    return "sharex.exe" in out


def stop_sharex() -> None:
    if not is_sharex_running():
        return
    # Штатное закрытие через CLI ShareX (сохраняет настройки), затем мягкий taskkill, и лишь потом /F
    exe = find_sharex_exe()
    try:
        subprocess.Popen([exe, "-exit"], cwd=str(Path(exe).parent) if Path(exe).is_absolute() else None)
    except Exception:  # noqa: BLE001
        pass
    deadline = time.time() + 10
    while time.time() < deadline and is_sharex_running():
        time.sleep(0.5)
    if is_sharex_running():
        subprocess.run(["taskkill", "/IM", "ShareX.exe"], capture_output=True, timeout=10)
        deadline = time.time() + 5
        while time.time() < deadline and is_sharex_running():
            time.sleep(0.5)
    if is_sharex_running():
        subprocess.run(["taskkill", "/IM", "ShareX.exe", "/F"], capture_output=True, timeout=10)
        time.sleep(1.5)


def start_sharex() -> None:
    exe = find_sharex_exe()
    try:
        subprocess.Popen([exe], cwd=str(Path(exe).parent) if Path(exe).is_absolute() else None)
    except Exception as exc:  # noqa: BLE001
        print(f"Не удалось автоматически запустить ShareX ({exe}): {exc}")


def server_reachable(server_url: str, timeout: int = 4) -> bool:
    url = server_url.rstrip("/") + "/api/auth/status"
    try:
        with urlrequest.urlopen(url, timeout=timeout) as response:
            return response.status == 200
    except Exception:  # noqa: BLE001
        return False


def is_local_server(server_url: str) -> bool:
    lowered = server_url.lower()
    return "127.0.0.1" in lowered or "localhost" in lowered


def start_local_server(server_url: str) -> bool:
    """Запускает локальный сервер Pixel Photos в фоне, если он на этой машине."""
    venv_python = PROJECT_DIR / "venv" / "Scripts" / "python.exe"
    python_exe = str(venv_python) if venv_python.exists() else sys.executable
    app_py = PROJECT_DIR / "app.py"
    if not app_py.exists():
        return False
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen(
        [python_exe, str(app_py)],
        cwd=str(PROJECT_DIR),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creation_flags,
    )
    deadline = time.time() + 20
    while time.time() < deadline:
        if server_reachable(server_url, timeout=2):
            return True
        time.sleep(0.5)
    return False


def read_config(config_dir: Path) -> dict:
    config_path = config_dir / "UploadersConfig.json"
    if config_path.exists():
        with open(config_path, "r", encoding="utf-8-sig") as file:
            return json.load(file)
    return {}


def backup_config(config_dir: Path) -> None:
    config_path = config_dir / "UploadersConfig.json"
    if not config_path.exists():
        return
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = config_dir / f"UploadersConfig.json.bak-pixel-photos-{stamp}"
    shutil.copy2(config_path, backup)
    print(f"Резервная копия: {backup}")


def write_config(config_dir: Path, data: dict) -> None:
    config_dir.mkdir(parents=True, exist_ok=True)
    config_path = config_dir / "UploadersConfig.json"
    tmp = config_dir / "UploadersConfig.json.pixel-tmp"
    with open(tmp, "w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)
    # Если ShareX всё ещё держит файл — остановим силой и повторим
    try:
        tmp.replace(config_path)
    except PermissionError:
        stop_sharex()
        time.sleep(1)
        tmp.replace(config_path)


def install_into_config(config_dir: Path, uploader: dict) -> Path:
    """Добавляет/обновляет Custom Uploader в UploadersConfig.json (для тестов и установки)."""
    config_dir.mkdir(parents=True, exist_ok=True)
    backup_config(config_dir)
    data = read_config(config_dir)
    items = data.get("CustomUploadersList") or []
    name = uploader["Name"]
    items = [item for item in items if item.get("Name") != name]
    items.append(uploader)
    data["CustomUploadersList"] = items
    write_config(config_dir, data)
    # Кладём копию .sxcu рядом с настройками ShareX, не трогая шаблон в репозитории.
    sxcu_path = config_dir / f"{name}.sxcu"
    with open(sxcu_path, "w", encoding="utf-8") as file:
        json.dump(uploader, file, ensure_ascii=False, indent=2)
    return sxcu_path


def uninstall_from_config(config_dir: Path, name: str) -> None:
    data = read_config(config_dir)
    items = data.get("CustomUploadersList") or []
    data["CustomUploadersList"] = [item for item in items if item.get("Name") != name]
    write_config(config_dir, data)


def main() -> int:
    parser = argparse.ArgumentParser(description="Установка Custom Uploader Pixel Photos в ShareX")
    parser.add_argument("--server", help=f"Адрес сервера Pixel Photos (по умолчанию {DEFAULT_SERVER})")
    parser.add_argument("--album", default="", help="Добавлять скриншоты из ShareX в этот альбом (необязательно)")
    parser.add_argument("--archive", action="store_true", help="Добавлять файлы из ShareX в архив Google Photos")
    parser.add_argument("--favorite", action="store_true", help="Добавлять файлы из ShareX в избранное")
    parser.add_argument("--name", default="Pixel Photos", help="Имя Custom Uploader в ShareX")
    parser.add_argument("--config-dir", help="Путь к папке настроек ShareX (если нестандартная)")
    parser.add_argument("--yes", "-y", action="store_true", help="Без вопросов (не спрашивать подтверждения/адрес)")
    parser.add_argument("--no-restart", action="store_true", help="Не перезапускать ShareX (понадобится вручную)")
    parser.add_argument("--no-start-server", action="store_true", help="Не запускать локальный сервер автоматически")
    parser.add_argument("--uninstall", action="store_true", help="Удалить интеграцию Pixel Photos из ShareX")
    args = parser.parse_args()

    config_dir = find_sharex_config_dir(args.config_dir)
    name = args.name

    if args.uninstall:
        was_running = is_sharex_running()
        if was_running:
            stop_sharex()
        uninstall_from_config(config_dir, name)
        if was_running and not args.no_restart:
            start_sharex()
        print(f"Интеграция «{name}» удалена из ShareX.")
        return 0

    server = args.server
    if not server and not args.yes and sys.stdin.isatty():
        entered = input(f"Адрес сервера Pixel Photos [{DEFAULT_SERVER}] (или IP машины, где запущен сервер): ").strip()
        server = entered or DEFAULT_SERVER
    server = (server or DEFAULT_SERVER).rstrip("/")

    print(f"Папка настроек ShareX: {config_dir}")

    if not server_reachable(server):
        print(f"Сервер {server} пока не отвечает...")
        if is_local_server(server) and not args.no_start_server:
            print("Пробую запустить локальный сервер Pixel Photos...")
            if start_local_server(server):
                print("Локальный сервер запущен.")
            else:
                print("Не удалось запустить сервер автоматически — запустите его через start.bat вручную.")
        else:
            print(
                "Укажите этот адрес позже в настройках Custom Uploader в ShareX или перезапустите установщик "
                f"с --server http://IP:5000. Сервер должен быть доступен по сети (GP_HOST=0.0.0.0 и открытый порт)."
            )

    uploader = build_custom_uploader(
        server, album=args.album, archive=args.archive, favorite=args.favorite, name=name,
    )

    was_running = is_sharex_running()
    restart = not args.no_restart
    if was_running and restart:
        if not args.yes and sys.stdin.isatty():
            answer = input("ShareX запущен — нужно перезапустить его, чтобы применить настройки. Перезапустить? [Y/n]: ").strip().lower()
            if answer in ("n", "no") or (answer and answer[0] in ("н", "н")):
                restart = False
        if restart:
            print("Останавливаю ShareX...")
            stop_sharex()

    sxcu_path = install_into_config(config_dir, uploader)
    print(f"Custom Uploader «{name}» добавлен в ShareX (файл конфигурации: {sxcu_path}).")
    print(f"Загрузка идёт на: {uploader['RequestURL']}")

    if restart:
        print("Запускаю ShareX...")
        start_sharex()

    print()
    print("Как включить в ShareX:")
    print("  1. Destinations -> Image uploader / File uploader -> выберите Custom uploader.")
    print(f"  2. В списке Custom uploader выберите «{name}».")
    print("     (Либо в Hotkey settings у нужной клавиши: Use default destinations = false -> Custom uploader.)")
    print("  3. После загрузки ссылка на фото копируется в буфер — она открывается в вашем Google Photos.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
