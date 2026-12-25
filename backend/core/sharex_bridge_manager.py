"""
Серверное управление фоновым помощником ShareX Auto-Bridge (на машине сервера).

Позволяет из веб-интерфейса менять настройки помощника, запускать/останавливать его
и ставить в автозагрузку Windows. Помощник сам подхватывает изменения файла конфига
в горячем режиме (без перезапуска), поэтому большинство настроек применяются за секунды.
"""

import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]
BRIDGE_SCRIPT = BASE_DIR / "integrations" / "sharex" / "sharex_bridge.py"

_BRIDGE_MOD = None


def get_bridge_module():
    global _BRIDGE_MOD
    if _BRIDGE_MOD is None:
        spec = importlib.util.spec_from_file_location("pixel_sharex_bridge", str(BRIDGE_SCRIPT))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _BRIDGE_MOD = module
    return _BRIDGE_MOD


def default_config(port: int = 5000) -> dict:
    bmod = get_bridge_module()
    return {
        "server": f"http://127.0.0.1:{port}",
        "watch_folder": str(bmod.find_sharex_screenshots_dir()),
        "album_name": "",
        "archive": True,           # по умолчанию новые скриншоты в Архив (скрытые)
        "album_from_parent": True, # по умолчанию в альбом с именем папки (например, 2026-12)
        "favorite": False,
        "poll_interval": 3.0,
        "settle_seconds": 2.0,
        "start_after": time.time(),
        "sync_existing": False,
        "server_app_path": str(BASE_DIR / "app.py"),
        "server_python": sys.executable,
    }


def _read_json(path: Path, default=None):
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        pass
    return {} if default is None else default


def validate_bridge_config(cfg: dict) -> dict:
    result = {}
    server = str(cfg.get("server") or "").strip().rstrip("/")
    if not (server.startswith("http://") or server.startswith("https://")):
        raise ValueError("Адрес сервера должен начинаться с http:// или https://")
    result["server"] = server

    watch = str(cfg.get("watch_folder") or "").strip().strip('"')
    if not watch:
        raise ValueError("Укажите папку скриншотов ShareX")
    if not os.path.isdir(watch):
        raise ValueError(f"Папка ShareX не найдена: {watch}. Укажите существующий путь вручную.")
    result["watch_folder"] = watch
    result["album_name"] = str(cfg.get("album_name") or "").strip()
    result["archive"] = bool(cfg.get("archive", True))
    result["album_from_parent"] = bool(cfg.get("album_from_parent", True))
    result["favorite"] = bool(cfg.get("favorite", False))
    result["sync_existing"] = bool(cfg.get("sync_existing", False))

    try:
        result["poll_interval"] = max(1.0, min(60.0, float(cfg.get("poll_interval", 3.0))))
    except (TypeError, ValueError):
        result["poll_interval"] = 3.0
    try:
        result["settle_seconds"] = max(0.5, min(30.0, float(cfg.get("settle_seconds", 2.0))))
    except (TypeError, ValueError):
        result["settle_seconds"] = 2.0
    try:
        result["start_after"] = float(cfg.get("start_after") or time.time())
    except (TypeError, ValueError):
        result["start_after"] = time.time()

    result["server_app_path"] = str(cfg.get("server_app_path") or str(BASE_DIR / "app.py"))
    result["server_python"] = str(cfg.get("server_python") or sys.executable)
    return result


def get_bridge_info(port: int = 5000) -> dict:
    bmod = get_bridge_module()
    cfg_path = bmod.CONFIG_PATH
    cfg = _read_json(cfg_path, {}) if cfg_path.exists() else {}
    status = _read_json(bmod.STATUS_PATH, {})
    pid = bmod.running_bridge_pid()
    startup_shortcut = bmod.startup_shortcut_path()
    return {
        "config_exists": bool(cfg),
        "config": cfg,
        "defaults": default_config(port),
        "status": status,
        "running": bool(pid),
        "pid": pid,
        "autostart": startup_shortcut.exists(),
        "paths": {
            "config": str(cfg_path),
            "log": str(bmod.LOG_PATH),
            "status": str(bmod.STATUS_PATH),
        },
        "auto_detected_folder": str(bmod.find_sharex_screenshots_dir()),
        "script": str(BRIDGE_SCRIPT),
    }


def write_config(cfg: dict) -> None:
    bmod = get_bridge_module()
    bmod.save_json_atomic(bmod.CONFIG_PATH, cfg)


def start_bridge(port: int = 5000) -> None:
    bmod = get_bridge_module()
    if bmod.running_bridge_pid():
        return
    if not bmod.CONFIG_PATH.exists():
        write_config(default_config(port))
    script = str(BRIDGE_SCRIPT.resolve())
    python_exe = sys.executable
    pythonw = python_exe.replace("python.exe", "pythonw.exe")
    if not Path(pythonw).exists():
        pythonw = python_exe
    creationflags = (
        getattr(subprocess, "CREATE_NO_WINDOW", 0)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        | getattr(subprocess, "DETACHED_PROCESS", 0)
    )
    subprocess.Popen(
        [pythonw, script, "run"],
        cwd=str(Path(script).parent),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
    )
    deadline = time.time() + 8
    while time.time() < deadline and not bmod.running_bridge_pid():
        time.sleep(0.2)


def apply_bridge_settings(
    updates: dict,
    port: int = 5000,
    reset_baseline: bool = False,
    autostart: bool = True,
    ensure_running: bool = True,
) -> dict:
    bmod = get_bridge_module()
    existing = _read_json(bmod.CONFIG_PATH, {}) if bmod.CONFIG_PATH.exists() else {}
    base = default_config(port)
    # Сохраняем текущие значения поверх дефолтов
    base.update({k: v for k, v in existing.items() if k in base})
    merged = dict(base)
    merged.update({k: v for k, v in (updates or {}).items() if k in base})

    if reset_baseline:
        merged["start_after"] = time.time()
        merged["sync_existing"] = False
    elif "start_after" not in (updates or {}):
        # При обычном изменении настроек не сдвигаем точку начала
        if not existing:
            merged["start_after"] = time.time()

    clean = validate_bridge_config(merged)
    write_config(clean)

    if autostart:
        python_exe = clean["server_python"] or sys.executable
        pythonw = python_exe.replace("python.exe", "pythonw.exe")
        if not Path(pythonw).exists():
            pythonw = sys.executable
        try:
            bmod.create_startup_shortcut(pythonw, str(BRIDGE_SCRIPT.resolve()))
        except Exception:  # noqa: BLE001
            pass

    if ensure_running:
        if reset_baseline:
            # start_after изменился — перезапускаем, чтобы точно применился
            bmod.stop_bridge()
            start_bridge(port)
        elif not bmod.running_bridge_pid():
            start_bridge(port)
    return get_bridge_info(port)


def control_bridge(action: str, port: int = 5000) -> dict:
    bmod = get_bridge_module()
    if action == "start":
        start_bridge(port)
    elif action == "stop":
        bmod.stop_bridge()
    elif action == "restart":
        bmod.stop_bridge()
        start_bridge(port)
    elif action == "install":
        info = apply_bridge_settings({}, port=port, autostart=True, ensure_running=True)
        return info
    else:
        raise ValueError(f"Неизвестное действие: {action}")
    time.sleep(0.5)
    return get_bridge_info(port)
