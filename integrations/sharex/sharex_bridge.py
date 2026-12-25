#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ShareX Auto-Bridge для Pixel Photos — фоновая загрузка новых скриншотов в Google Photos
БЕЗ изменения горячих клавиш и настроек ShareX.

Принцип работы:
  ShareX сам по себе сохраняет скриншоты в папку Screenshots (обычно
  %USERPROFILE%\\Documents\\ShareX\\Screenshots\\ГГГГ-ММ\\). Этот фоновый скрипт
  периодически проверяет эту папку (включая подпапки), находит НОВЫЕ файлы,
  дожидается, пока файл допишется, и отправляет его на сервер Pixel Photos
  по HTTP (/api/upload) — дальше сервер грузит его в твой Google Photos.

Чистый стандартный Python (stdlib), внешние библиотеки не нужны.

Команды:
  python sharex_bridge.py install [--server http://127.0.0.1:5000] [--album ShareX] [--archive] [--favorite] [--yes]
  python sharex_bridge.py run
  python sharex_bridge.py status
  python sharex_bridge.py stop
  python sharex_bridge.py uninstall
"""

import argparse
import ctypes
import http.client
import json
import mimetypes
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".heic", ".heif", ".tif", ".tiff", ".avif"}
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".3gp", ".webm", ".mts", ".m2ts"}
SKIP_NAMES = {"thumbs.db", "desktop.ini", ".ds_store"}

APP_DIR = Path(os.environ.get("APPDATA") or str(Path.home())) / "PixelPhotos"
CONFIG_PATH = APP_DIR / "sharex_bridge.json"
STATE_PATH = APP_DIR / "sharex_bridge_state.json"
STATUS_PATH = APP_DIR / "sharex_bridge_status.json"
PID_PATH = APP_DIR / "sharex_bridge.pid"
LOG_PATH = APP_DIR / "sharex_bridge.log"
STARTUP_NAME = "PixelPhotosShareXBridge.lnk"


def log(message: str) -> None:
    try:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        if LOG_PATH.exists() and LOG_PATH.stat().st_size > 1024 * 1024:
            log_text = LOG_PATH.read_text(encoding="utf-8", errors="replace")[-500_000:]
            LOG_PATH.write_text(log_text, encoding="utf-8")
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(LOG_PATH, "a", encoding="utf-8") as file:
            file.write(f"[{stamp}] {message}\n")
    except Exception:  # noqa: BLE001
        pass


def is_supported(filename: str) -> bool:
    name = filename.lower()
    if name in SKIP_NAMES or name.startswith(".") or name.endswith((".tmp", ".part", ".crdownload")):
        return False
    ext = os.path.splitext(name)[1]
    return ext in IMAGE_EXT or ext in VIDEO_EXT


def _windows_documents_dir() -> Path:
    docs = Path(os.environ.get("USERPROFILE") or str(Path.home())) / "Documents"
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", "[Environment]::GetFolderPath('MyDocuments')"],
            capture_output=True, timeout=10,
        )
        out = (result.stdout or b"").decode("utf-8", errors="ignore").strip()
        if out:
            return Path(out)
    except Exception:  # noqa: BLE001
        pass
    return docs


def scan_standard_sharex_folder() -> "Path | None":
    """Сканирует стандартные пути ShareX Screenshots. Возвращает существующую папку или None."""
    docs = _windows_documents_dir()
    user_profile = Path(os.environ.get("USERPROFILE") or str(Path.home()))
    candidates = [
        docs / "ShareX" / "Screenshots",
        user_profile / "Documents" / "ShareX" / "Screenshots",
        user_profile / "OneDrive" / "Documents" / "ShareX" / "Screenshots",
    ]
    seen = set()
    for candidate in candidates:
        key = str(candidate).lower()
        if key in seen:
            continue
        seen.add(key)
        if candidate.is_dir():
            return candidate
    return None


def find_sharex_screenshots_dir() -> Path:
    """Стандартная папка (если существует) или путь из ApplicationConfig.json."""
    strict = scan_standard_sharex_folder()
    if strict is not None:
        return strict
    docs = _windows_documents_dir()
    default_dir = docs / "ShareX" / "Screenshots"
    try:
        app_cfg_path = docs / "ShareX" / "ApplicationConfig.json"
        if app_cfg_path.exists():
            app_cfg = json.loads(app_cfg_path.read_text(encoding="utf-8-sig"))
            if app_cfg.get("UseCustomScreenshotsPath") and app_cfg.get("CustomScreenshotsPath"):
                return Path(app_cfg["CustomScreenshotsPath"])
    except Exception:  # noqa: BLE001
        pass
    return default_dir


# ---------------------------------------------------------------------------
# HTTP multipart POST на stdlib (потоковая отправка файла)
# ---------------------------------------------------------------------------

def upload_file(server_url: str, file_path: str, fields: dict, timeout: int = 1800) -> dict:
    parsed = urlsplit(server_url.rstrip("/"))
    base_path = parsed.path.rstrip("/")
    if base_path.endswith("/api/upload"):
        base_path = base_path[:-len("/api/upload")]
    path = base_path + "/api/upload"
    if parsed.query:
        path += "?" + parsed.query

    boundary = "----PixelPhotosBridge" + os.urandom(12).hex()
    field_parts = {}
    for key, value in fields.items():
        text = str(value)
        head = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{key}"\r\n\r\n'
        ).encode("utf-8")
        field_parts[key] = head + text.encode("utf-8") + b"\r\n"

    original_name = os.path.basename(file_path)
    # ASCII-имя в заголовке multipart (настоящее имя передаём в original_name)
    ascii_name = "".join(ch if 32 <= ord(ch) < 127 and ch not in '\\"' else "_" for ch in original_name) or "file.bin"
    file_head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{ascii_name}"\r\n'
        f"Content-Type: {mimetypes.guess_type(original_name)[0] or 'application/octet-stream'}\r\n\r\n"
    ).encode("utf-8")
    tail = f"\r\n--{boundary}--\r\n".encode("utf-8")

    file_size = os.path.getsize(file_path)
    content_length = sum(len(v) for v in field_parts.values()) + len(file_head) + file_size + len(tail)

    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    conn_cls = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
    conn = conn_cls(host, port, timeout=timeout)
    try:
        conn.putrequest("POST", path)
        conn.putheader("Content-Type", f"multipart/form-data; boundary={boundary}")
        conn.putheader("Content-Length", str(content_length))
        conn.endheaders()
        for part in field_parts.values():
            conn.send(part)
        conn.send(file_head)
        with open(file_path, "rb") as file:
            while True:
                chunk = file.read(1024 * 256)
                if not chunk:
                    break
                conn.send(chunk)
        conn.send(tail)
        response = conn.getresponse()
        body = response.read()
        status = response.status
    finally:
        conn.close()

    try:
        data = json.loads(body.decode("utf-8", errors="replace"))
    except Exception:  # noqa: BLE001
        data = {"error": body[:300].decode("utf-8", errors="replace")}

    if status != 200 or not data.get("success"):
        raise RuntimeError(f"HTTP {status}: {data.get('error') or str(data)[:200]}")
    return data


# ---------------------------------------------------------------------------
# Состояние / логика мониторинга
# ---------------------------------------------------------------------------

def load_json(path: Path, default=None):
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        pass
    return {} if default is None else default


def save_json_atomic(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


class Bridge:
    def __init__(self, config: dict):
        self.server = config.get("server", "http://127.0.0.1:5000").rstrip("/")
        self.watch_folder = Path(config.get("watch_folder") or str(find_sharex_screenshots_dir()))
        self.album_name = config.get("album_name") or ""
        self.album_from_parent = bool(config.get("album_from_parent", False))
        self.archive = bool(config.get("archive", False))
        self.favorite = bool(config.get("favorite", False))
        self.poll_interval = float(config.get("poll_interval") or 3.0)
        self.settle_seconds = float(config.get("settle_seconds") or 2.0)
        self.start_after = float(config.get("start_after") or 0)
        self.sync_existing = bool(config.get("sync_existing", False))
        self.server_app_path = config.get("server_app_path") or ""
        self.server_python = config.get("server_python") or sys.executable
        self._last_server_check = 0.0
        self._server_started = False
        self._config_mtime = 0.0
        self._config_check_ts = 0.0

        state = load_json(STATE_PATH, {})
        self.processed = state.get("processed", {})
        self.pending_sizes = {}  # path -> (size, first_seen_ts)
        self.failures = {}  # path -> (attempts, next_retry_ts)
        self.uploaded_count = 0
        self.error_count = 0
        self.last_upload = None
        self.last_error = None
        self._last_state_save = time.time()
        self._last_status_write = time.time()

    def apply_config(self, config: dict) -> None:
        """Горячее применение настроек из файла без потери истории processed."""
        self.server = config.get("server", self.server).rstrip("/")
        self.watch_folder = Path(config.get("watch_folder") or self.watch_folder)
        self.album_name = config.get("album_name") or ""
        self.album_from_parent = bool(config.get("album_from_parent", self.album_from_parent))
        self.archive = bool(config.get("archive", self.archive))
        self.favorite = bool(config.get("favorite", self.favorite))
        self.poll_interval = float(config.get("poll_interval") or self.poll_interval)
        self.settle_seconds = float(config.get("settle_seconds") or self.settle_seconds)
        self.start_after = float(config.get("start_after") or self.start_after)
        self.sync_existing = bool(config.get("sync_existing", False))
        self.server_app_path = config.get("server_app_path") or self.server_app_path
        self.server_python = config.get("server_python") or self.server_python

    def check_config_reload(self) -> None:
        now = time.time()
        if now - self._config_check_ts < 2.0:
            return
        self._config_check_ts = now
        try:
            mtime = CONFIG_PATH.stat().st_mtime
        except OSError:
            return
        if self._config_mtime and abs(mtime - self._config_mtime) > 1e-6:
            cfg = load_json(CONFIG_PATH, None)
            if cfg:
                self.apply_config(cfg)
                self.pending_sizes.clear()
                self.failures.clear()
                log("Настройки помощника обновлены из файла конфигурации")
        self._config_mtime = mtime

    def write_status(self) -> None:
        save_json_atomic(STATUS_PATH, {
            "running": True,
            "pid": os.getpid(),
            "updated_at": time.time(),
            "server": self.server,
            "watch_folder": str(self.watch_folder),
            "album_name": self.album_name,
            "archive": self.archive,
            "album_from_parent": self.album_from_parent,
            "uploaded_this_session": self.uploaded_count,
            "errors_this_session": self.error_count,
            "last_upload": self.last_upload,
            "last_error": self.last_error,
        })

    def save_state(self, force: bool = False) -> None:
        now = time.time()
        if not force and now - self._last_state_save < 10:
            return
        self._last_state_save = now
        # Ограничим размер памяти старых записей (оставляем последние 30 000)
        if len(self.processed) > 30000:
            items = sorted(self.processed.items(), key=lambda kv: kv[1][2] if isinstance(kv[1], list) and len(kv[1]) > 2 else 0)
            self.processed = dict(items[-30000:])
        save_json_atomic(STATE_PATH, {"processed": self.processed})

    def scan_files(self) -> list:
        found = []
        root = self.watch_folder
        if not root.exists():
            return found
        try:
            for current, _dirs, files in os.walk(root):
                for name in files:
                    if not is_supported(name):
                        continue
                    full = os.path.join(current, name)
                    try:
                        st = os.stat(full)
                    except OSError:
                        continue
                    found.append((full, st.st_size, st.st_mtime))
        except OSError as exc:
            log(f"Ошибка сканирования папки {root}: {exc}")
        return found

    def is_candidate(self, path: str, size: int, mtime: float) -> bool:
        if size <= 0:
            return False
        if path in self.processed:
            prev = self.processed[path]
            if isinstance(prev, list) and len(prev) >= 2 and prev[0] == size and abs(prev[1] - mtime) < 0.01:
                return False
        if not self.sync_existing and self.start_after and mtime < self.start_after - 1:
            return False
        attempts, next_retry = self.failures.get(path, (0, 0))
        if time.time() < next_retry:
            return False
        return True

    def is_stable(self, path: str, size: int) -> bool:
        now = time.time()
        prev = self.pending_sizes.get(path)
        if prev is None or prev[0] != size:
            self.pending_sizes[path] = (size, now)
            return False
        if now - prev[1] < self.settle_seconds:
            return False
        # Проверяем, что файл можно открыть на чтение (не заблокирован записью)
        try:
            with open(path, "rb") as file:
                file.read(1)
            return True
        except (PermissionError, OSError):
            self.pending_sizes[path] = (size, now)
            return False

    def process_file(self, path: str, size: int, mtime: float) -> None:
        fields = {
            "archive": "true" if self.archive else "false",
            "favorite": "true" if self.favorite else "false",
            "last_modified": str(int(mtime * 1000)),
            "original_name": os.path.basename(path),
        }
        album = self.album_name
        if self.album_from_parent:
            # Например: Screenshots\\2026-12\\shot.png -> альбом «2026-12»
            parent_name = os.path.basename(os.path.dirname(os.path.abspath(path)).rstrip("\\/"))
            if parent_name:
                album = parent_name
        if album:
            fields["album_name"] = album
        try:
            result = upload_file(self.server, path, fields)
            self.processed[path] = [size, mtime, time.time()]
            self.failures.pop(path, None)
            self.pending_sizes.pop(path, None)
            self.uploaded_count += 1
            self.last_upload = {
                "file": os.path.basename(path),
                "url": result.get("url", ""),
                "at": time.time(),
            }
            log(f"OK: {os.path.basename(path)} -> {result.get('url', '')}")
            self.save_state()
        except Exception as exc:  # noqa: BLE001
            attempts, _ = self.failures.get(path, (0, 0))
            attempts += 1
            backoff = min(300, 5 * (2 ** min(attempts - 1, 6)))
            self.failures[path] = (attempts, time.time() + backoff)
            self.error_count += 1
            self.last_error = f"{os.path.basename(path)}: {exc}"
            log(f"ERR ({attempts}): {os.path.basename(path)}: {exc} (повтор через {int(backoff)}s)")
            self.save_state()

    def ensure_local_server(self) -> None:
        """Если сервер локальный (127.0.0.1) и не отвечает — запускает локальный app.py."""
        lowered = self.server.lower()
        if not ("127.0.0.1" in lowered or "localhost" in lowered):
            return
        now = time.time()
        if now - self._last_server_check < 20:
            return
        self._last_server_check = now
        if server_http_ok(self.server, timeout=3):
            return
        if not self.server_app_path or not Path(self.server_app_path).exists():
            return

        # Если работает трей-супервизор Pixel Photos — сервером управляет он (перезапускает за пару секунд),
        # чтобы мост и трей не запускали app.py одновременно и не создавали гонку за порт.
        try:
            sup_file = Path(self.server_app_path).resolve().parent / "data" / "supervisor.json"
            if sup_file.exists() and time.time() - sup_file.stat().st_mtime < 20:
                sup_data = json.loads(sup_file.read_text(encoding="utf-8"))
                sup_pid = int(sup_data.get("pid") or 0)
                if sup_pid and sup_pid != os.getpid() and process_alive(sup_pid):
                    return
        except Exception:  # noqa: BLE001
            pass

        log("Локальный сервер Pixel Photos не отвечает — запускаю его в фоне...")
        try:
            app_path = str(Path(self.server_app_path).resolve())
            workdir = str(Path(app_path).parent)
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            subprocess.Popen(
                [self.server_python or sys.executable, app_path],
                cwd=workdir,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
        except Exception as exc:  # noqa: BLE001
            log(f"Не удалось запустить локальный сервер: {exc}")

    def run(self) -> None:
        PID_PATH.parent.mkdir(parents=True, exist_ok=True)
        PID_PATH.write_text(str(os.getpid()), encoding="ascii")
        log(f"ShareX Bridge запущен: папка={self.watch_folder}, сервер={self.server}, альбом={self.album_name or '-'}")
        try:
            self.check_config_reload()
            self.write_status()
            self.ensure_local_server()
            while True:
                self.check_config_reload()
                self.ensure_local_server()
                for path, size, mtime in self.scan_files():
                    if self.is_candidate(path, size, mtime) and self.is_stable(path, size):
                        self.process_file(path, size, mtime)
                        time.sleep(0.3)
                self.save_state()
                if time.time() - self._last_status_write > 5:
                    self._last_status_write = time.time()
                    self.write_status()
                time.sleep(self.poll_interval)
        finally:
            self.save_state(force=True)
            try:
                if PID_PATH.exists() and PID_PATH.read_text().strip() == str(os.getpid()):
                    PID_PATH.unlink()
            except Exception:  # noqa: BLE001
                pass


# ---------------------------------------------------------------------------
# PID / процессы / автозапуск Windows
# ---------------------------------------------------------------------------

def server_http_ok(server_url: str, timeout: int = 3) -> bool:
    from urllib import request as urlrequest
    try:
        with urlrequest.urlopen(server_url.rstrip("/") + "/api/auth/status", timeout=timeout) as response:
            return response.status == 200
    except Exception:  # noqa: BLE001
        return False


def process_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x100000, False, int(pid))  # SYNCHRONIZE
        if handle:
            kernel32.CloseHandle(handle)
            return True
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def running_bridge_pid() -> int:
    try:
        pid = int(PID_PATH.read_text(encoding="ascii").strip())
        return pid if process_alive(pid) else 0
    except Exception:  # noqa: BLE001
        return 0


def startup_shortcut_path() -> Path:
    return Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / STARTUP_NAME


def create_startup_shortcut(pythonw: str, script: str) -> None:
    shortcut = str(startup_shortcut_path())
    ps = f'''
$ws = New-Object -ComObject WScript.Shell
$s = $ws.CreateShortcut("{shortcut}")
$s.TargetPath = "{pythonw}"
$s.Arguments = '"{script}" run'
$s.WorkingDirectory = "{str(Path(script).parent)}"
$s.WindowStyle = 7
$s.Description = "Pixel Photos ShareX Auto-Bridge"
$s.Save()
'''
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command", ps],
        capture_output=True, timeout=15,
    )


def stop_bridge() -> bool:
    pid = running_bridge_pid()
    if not pid:
        return False
    subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=10)
    deadline = time.time() + 5
    while time.time() < deadline and process_alive(pid):
        time.sleep(0.3)
    if PID_PATH.exists():
        try:
            PID_PATH.unlink()
        except OSError:
            pass
    return True


def start_background_bridge() -> None:
    if running_bridge_pid():
        return
    script = str(Path(__file__).resolve())
    python_exe = sys.executable
    pythonw = python_exe.replace("python.exe", "pythonw.exe")
    if not Path(pythonw).exists():
        pythonw = python_exe
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    subprocess.Popen(
        [pythonw, script, "run"],
        cwd=str(Path(script).parent),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
    )


# ---------------------------------------------------------------------------
# CLI: install / run / status / stop / uninstall
# ---------------------------------------------------------------------------

def _resolve_install_folder(args) -> "Path | None":
    """Сканирует стандартную папку ShareX; если не найдена — просит ввести вручную."""
    if args.folder:
        folder = Path(args.folder.strip().strip('"'))
        if folder.is_dir():
            return folder
        print(f"[ОШИБКА] Указанная папка не найдена: {folder}")

    if not args.folder:
        found = scan_standard_sharex_folder()
        if found is not None:
            print(f"Папка скриншотов ShareX найдена по стандартному пути: {found}")
            return found
        print("[ОШИБКА] Папка скриншотов ShareX по стандартному пути не найдена "
              f"(искали: {find_sharex_screenshots_dir()} и стандартные каталоги Documents).")

    # Если мы в интерактивной консоли (например, запустили .bat руками) — просим ввести путь вручную
    if sys.stdin.isatty():
        while True:
            try:
                entered = input("Введите путь к папке скриншотов ShareX вручную (пусто — отмена): ").strip().strip('"')
            except (EOFError, KeyboardInterrupt):
                return None
            if not entered:
                return None
            folder = Path(entered)
            if folder.is_dir():
                return folder
            print(f"[ОШИБКА] Такой папки нет: {folder}. Попробуйте ещё раз.")

    print("Невозможно продолжить: укажите существующую папку через --folder ПУТЬ и повторите.")
    return None


def install(args) -> int:
    APP_DIR.mkdir(parents=True, exist_ok=True)
    server = args.server
    if not server and not args.yes and sys.stdin.isatty():
        entered = input("Адрес сервера Pixel Photos [http://127.0.0.1:5000]: ").strip()
        server = entered or "http://127.0.0.1:5000"
    server = (server or "http://127.0.0.1:5000").rstrip("/")

    folder = _resolve_install_folder(args)
    if folder is None:
        print("Установка прервана: папка скриншотов ShareX не найдена.")
        return 1
    watch_folder = str(folder)
    existing_cfg = load_json(CONFIG_PATH, {})

    # Пути к app.py и venv-python — чтобы bridge мог сам поднять локальный сервер после перезагрузки
    project_root = Path(__file__).resolve().parents[2]
    server_app_path = existing_cfg.get("server_app_path") or str(project_root / "app.py")
    default_venv_py = project_root / "venv" / "Scripts" / "python.exe"
    server_python = existing_cfg.get("server_python") or (str(default_venv_py) if default_venv_py.exists() else sys.executable)

    archive_default = existing_cfg.get("archive", True)
    archive = True if args.archive else (False if args.no_archive else bool(archive_default))
    album_parent_default = existing_cfg.get("album_from_parent", True)
    album_from_parent = True if args.album_from_parent else (False if args.no_album_from_parent else bool(album_parent_default))

    config = {
        "server": server,
        "watch_folder": watch_folder,
        "album_name": args.album if args.album is not None else existing_cfg.get("album_name", ""),
        "album_from_parent": album_from_parent,
        "archive": archive,
        "favorite": bool(args.favorite or existing_cfg.get("favorite", False)),
        "poll_interval": 3.0,
        "settle_seconds": 2.0,
        # По умолчанию старые скриншоты не заливаем — только новые после включения
        "start_after": 0 if args.sync_existing else time.time(),
        "sync_existing": bool(args.sync_existing),
        "server_app_path": server_app_path,
        "server_python": server_python,
    }
    save_json_atomic(CONFIG_PATH, config)

    # Остановим предыдущую копию и запустим новую с актуальным конфигом
    stop_bridge()
    start_background_bridge()

    if not args.no_startup:
        python_exe = sys.executable
        pythonw = python_exe.replace("python.exe", "pythonw.exe")
        if not Path(pythonw).exists():
            pythonw = python_exe
        create_startup_shortcut(pythonw, str(Path(__file__).resolve()))
        print(f"Автозапуск в Windows добавлен: {startup_shortcut_path()}")

    print("ShareX Auto-Bridge установлен и запущен.")
    print(f"  Папка скриншотов: {watch_folder}")
    print(f"  Сервер Pixel Photos: {server}")
    print(f"  Альбом: {'по имени папки (например, 2026-12)' if config['album_from_parent'] else (config['album_name'] or '(без альбома)')}")
    print(f"  В Архив (скрытые): {'да' if config['archive'] else 'нет'}")
    print(f"  Загружать старые скриншоты: {'да' if args.sync_existing else 'нет — только новые после включения'}")
    print("Твои горячие клавиши ShareX не менялись: просто делай скриншоты как обычно.")
    print("Проверить статус: python sharex_bridge.py status")
    return 0


def show_status() -> int:
    pid = running_bridge_pid()
    status = load_json(STATUS_PATH, {})
    cfg = load_json(CONFIG_PATH, {})
    print(f"Процесс: {'работает (PID ' + str(pid) + ')' if pid else 'не запущен'}")
    print(f"Конфиг: {json.dumps(cfg, ensure_ascii=False)}")
    print(f"Статус: {json.dumps(status, ensure_ascii=False, indent=2)}")
    print(f"Лог: {LOG_PATH}")
    return 0


def uninstall(remove_config: bool) -> int:
    stop_bridge()
    shortcut = startup_shortcut_path()
    if shortcut.exists():
        shortcut.unlink()
        print(f"Автозапуск удалён: {shortcut}")
    if remove_config:
        for p in (CONFIG_PATH, STATE_PATH, STATUS_PATH):
            if p.exists():
                p.unlink()
        print(f"Конфиг удалён из {APP_DIR}")
    print("ShareX Auto-Bridge удалён. Настройки самого ShareX не менялись.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="ShareX Auto-Bridge для Pixel Photos")
    sub = parser.add_subparsers(dest="command")

    p_install = sub.add_parser("install", help="Установить и запустить авто-загрузку новых скриншотов")
    p_install.add_argument("--server", help="Адрес сервера Pixel Photos (по умолчанию http://127.0.0.1:5000)")
    p_install.add_argument("--folder", help="Папка скриншотов ShareX (по умолчанию определяется автоматически)")
    p_install.add_argument("--album", help="Альбом для скриншотов (необязательно)")
    p_install.add_argument("--archive", action="store_true", help="Добавлять в архив (скрытые)")
    p_install.add_argument("--no-archive", action="store_true", help="Не добавлять в архив")
    p_install.add_argument("--album-from-parent", action="store_true", help="Альбом по имени папки, куда попал файл")
    p_install.add_argument("--no-album-from-parent", action="store_true", help="Не создавать альбом по имени папки")
    p_install.add_argument("--favorite", action="store_true", help="Добавлять в избранное")
    p_install.add_argument("--sync-existing", action="store_true", help="Загрузить и уже существующие скриншоты в папке")
    p_install.add_argument("--no-startup", action="store_true", help="Не добавлять в автозагрузку Windows")
    p_install.add_argument("--yes", "-y", action="store_true", help="Без интерактивных вопросов")

    sub.add_parser("run", help="Запустить мониторинг в текущем процессе")
    sub.add_parser("status", help="Показать статус")
    sub.add_parser("stop", help="Остановить фоновый процесс")

    p_uninstall = sub.add_parser("uninstall", help="Удалить авто-загрузку (остановить, убрать из автозагрузки)")
    p_uninstall.add_argument("--keep-config", action="store_true", help="Сохранить файл конфигурации")

    args = parser.parse_args()
    cmd = args.command or "run"

    if cmd == "install":
        return install(args)
    if cmd == "run":
        config = load_json(CONFIG_PATH, None)
        if not config:
            print(f"Конфиг не найден ({CONFIG_PATH}). Сначала выполни: python sharex_bridge.py install")
            return 1
        Bridge(config).run()
        return 0
    if cmd == "status":
        return show_status()
    if cmd == "stop":
        print("Остановлен." if stop_bridge() else "Процесс не был запущен.")
        return 0
    if cmd == "uninstall":
        return uninstall(remove_config=not args.keep_config)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
