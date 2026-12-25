"""
Pixel Photos — локальное веб-приложение для безлимитной загрузки медиа с ПК
в Google Photos (режим Pixel XL, original quality).

Авторизация: вход через Google в окне браузера (Embedded Setup) -> автоматическое
получение auth_data -> постоянное обновление токенов на ПК. Телефон/эмулятор/
mitmproxy не требуются.
"""

import base64
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path
from typing import List

from flask import Flask, Response, jsonify, redirect, render_template, request, send_file
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge

from backend.core.app_settings import load_settings, save_settings
from backend.core.auth_manager import AuthManager
from backend.core.browser_login import BrowserLoginManager
from backend.core.context_drafts import ContextDraftManager
from backend.core.ingest import IngestManager
from backend.core.folder_watch import FolderWatchManager
from backend.core.server_control import SystemIntegration, get_lan_ipv4s, make_qr_svg
from backend.core import updater
from backend.core.google_auth import (
    GoogleAuthError,
    normalize_oauth_token,
    oauth_token_to_auth_data,
    validate_photos_credential,
)
from backend.core.jobs import JobManager, Ledger, scan_media_paths
from backend.core.sharex_bridge_manager import (
    apply_bridge_settings,
    control_bridge,
    get_bridge_info,
)
from backend.core.sharex_config import build_custom_uploader
from backend.core.uploader import GooglePhotosUploader
from backend.utils.file_utils import (
    IMAGE_EXTENSIONS,
    VIDEO_EXTENSIONS,
    is_supported_media,
    validate_media_file,
)

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
LOGS_DIR = BASE_DIR / "logs"
SETTINGS_PATH = str(DATA_DIR / "app_settings.json")
APP_PORT = int(os.environ.get("GP_PORT", "5000"))
DATA_DIR.mkdir(exist_ok=True)
LOGS_DIR.mkdir(exist_ok=True)
_SERVER_STARTED_AT = time.time()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[
        logging.FileHandler(LOGS_DIR / "app.log", encoding="utf-8"),
        logging.StreamHandler(),
    ],
)
logger = logging.getLogger(__name__)

app = Flask(
    __name__,
    template_folder=str(BASE_DIR / "frontend" / "templates"),
    static_folder=str(BASE_DIR / "frontend" / "static"),
)
app.config["SECRET_KEY"] = os.urandom(24)
app.config["MAX_CONTENT_LENGTH"] = 32 * 1024 * 1024 * 1024  # 32 ГБ (больше лимита Google Photos на видео ~20 ГБ)
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0  # локальное приложение: всегда свежие static JS/CSS


@app.errorhandler(RequestEntityTooLarge)
def handle_entity_too_large(error):
    """Возвращает понятную JSON-ошибку 413 вместо HTML/500."""
    return jsonify({
        "error": (
            "Файл больше 32 ГБ — это лимит веб-сервера приложения, а не Google Photos. "
            "Для больших видео используйте вкладку «Папка на ПК» (загрузка по пути с диска без браузера)."
        )
    }), 413

auth_manager: AuthManager = None
uploader: GooglePhotosUploader = None
ledger: Ledger = None
jobs: JobManager = None
browser_login: BrowserLoginManager = None
ingest_manager: IngestManager = None
draft_manager: ContextDraftManager = None
sys_integration: SystemIntegration = None
hot_folders_manager: FolderWatchManager = None

_SETTINGS_CACHE = {"mtime": None, "data": None}
_SETTINGS_CACHE_LOCK = threading.Lock()


def _get_cached_app_settings() -> dict:
    with _SETTINGS_CACHE_LOCK:
        try:
            mt = os.path.getmtime(SETTINGS_PATH)
        except OSError:
            mt = None
        if mt is not None and _SETTINGS_CACHE["mtime"] == mt and _SETTINGS_CACHE["data"] is not None:
            return _SETTINGS_CACHE["data"]
        data = load_settings(SETTINGS_PATH)
        _SETTINGS_CACHE["mtime"] = mt
        _SETTINGS_CACHE["data"] = data
        return data


@app.before_request
def _lan_key_guard():
    """Опциональная защита LAN-ключом: локальный доступ (127.0.0.1) всегда свободен."""
    if request.path.startswith("/static/"):
        return None
    settings = _get_cached_app_settings()
    lan_key = (settings.get("lan_key") or "").strip()
    if not lan_key:
        return None
    remote = (request.remote_addr or "").split("%")[0]
    if remote in ("127.0.0.1", "::1", "localhost"):
        return None
    provided = request.headers.get("X-LAN-Key") or request.args.get("key") or ""
    if provided == lan_key:
        return None
    if request.path in ("/", "/favicon.ico", "/api/system/qr.svg"):
        return None  # HTML и картинка QR загрузятся без ключа (ключ вводится в модалке один раз)
    return jsonify({"error": "Требуется ключ доступа локальной сети (LAN key)", "code": "lan_key_required"}), 401


def get_ingest_manager() -> IngestManager:
    global ingest_manager
    if ingest_manager is None or ingest_manager.jobs is not jobs:
        ingest_manager = IngestManager(jobs, is_supported_media)
    return ingest_manager


def _tree_node_for_path(path: str, media_type: str = "all"):
    """Строит узел дерева для папки или одиночного файла на диске сервера."""
    if os.path.isdir(path):
        name = os.path.basename(path.rstrip("\\/")) or path
        return _build_tree_node(path, name, [20000], media_type)
    if os.path.isfile(path):
        ext = os.path.splitext(path)[1].lower()
        if not _ext_allowed(ext, media_type):
            return None
        st = os.stat(path)
        return {
            "type": "file", "name": os.path.basename(path), "path": path,
            "size": int(st.st_size), "file_count": 1,
            "created": float(st.st_mtime), "mtime": float(st.st_mtime), "children": [],
        }
    return None


def _take_workspaces_dirs(wids: list) -> list:
    dirs = []
    with ZIP_WS_LOCK:
        for wid in wids:
            d = ZIP_WORKSPACES.pop(str(wid), None)
            if d and d not in dirs:
                dirs.append(d)
    return dirs


def _cleanup_workspaces_now(wids: list) -> None:
    for d in _take_workspaces_dirs(wids):
        shutil.rmtree(d, ignore_errors=True)


def _zip_prepare_root(zip_path: str) -> dict:
    result = _create_zip_workspace(zip_path, "all")
    return result


def get_draft_manager() -> ContextDraftManager:
    global draft_manager
    if draft_manager is None or draft_manager.jobs is not jobs:
        draft_manager = ContextDraftManager(
            jobs=jobs,
            tree_node_fn=lambda p: _tree_node_for_path(p, "all"),
            is_media_fn=is_supported_media,
            zip_prepare_fn=_zip_prepare_root,
            take_workspaces_fn=_take_workspaces_dirs,
            cleanup_workspaces_fn=_cleanup_workspaces_now,
        )
    return draft_manager


def get_sys_integration() -> SystemIntegration:
    global sys_integration
    if sys_integration is None:
        sys_integration = SystemIntegration(BASE_DIR)
    return sys_integration


def get_hot_folders_manager() -> FolderWatchManager:
    global hot_folders_manager
    if hot_folders_manager is None:
        hot_folders_manager = FolderWatchManager(
            jobs, ledger,
            str(DATA_DIR / "hot_folders.json"),
            str(DATA_DIR / "hot_folders_state.json"),
            auto_start=True,
        )
    return hot_folders_manager


def _has_active_jobs() -> int:
    if not jobs:
        return 0
    try:
        return sum(1 for j in jobs.list_jobs() if j.get("status") in ("running", "queued"))
    except Exception:  # noqa: BLE001
        return 0


_PENDING_WORKER_STARTED = False


def _start_pending_update_worker() -> None:
    global _PENDING_WORKER_STARTED
    if _PENDING_WORKER_STARTED:
        return
    _PENDING_WORKER_STARTED = True

    def _loop():
        while True:
            try:
                time.sleep(5.0)
                pend = updater._read_pending(BASE_DIR)
                if pend and _has_active_jobs() == 0:
                    updater.clear_pending(BASE_DIR)
                    logger.info("Выполняю отложенное обновление из Git...")
                    res = updater.apply_update(BASE_DIR, install_deps=True, stash_local=bool(pend.get("stash_local")))
                    logger.info("Отложенное обновление завершено: %s", res.get("message"))
                    updater.schedule_restart(BASE_DIR, port=APP_PORT, delay=1.5)
            except Exception:  # noqa: BLE001
                logger.exception("Ошибка отложенного обновления")

    threading.Thread(target=_loop, name="pending-update-worker", daemon=True).start()


def init_services() -> bool:
    global auth_manager, uploader, ledger, jobs, browser_login, ingest_manager, draft_manager, hot_folders_manager
    try:
        auth_manager = AuthManager(
            token_file=str(DATA_DIR / "tokens.json"),
            credentials_file=str(DATA_DIR / "credentials.json"),
            auth_data_file=str(DATA_DIR / "auth_data.txt"),
        )
        uploader = GooglePhotosUploader(auth_manager, timeout=1800)
        ledger = Ledger(str(DATA_DIR / "history.db"))
        jobs = JobManager(uploader, ledger)
        browser_login = BrowserLoginManager(auth_manager)
        ingest_manager = IngestManager(jobs, is_supported_media)
        draft_manager = ContextDraftManager(
            jobs=jobs,
            tree_node_fn=lambda p: _tree_node_for_path(p, "all"),
            is_media_fn=is_supported_media,
            zip_prepare_fn=_zip_prepare_root,
            take_workspaces_fn=_take_workspaces_dirs,
            cleanup_workspaces_fn=_cleanup_workspaces_now,
        )
        hot_folders_manager = FolderWatchManager(
            jobs, ledger,
            str(DATA_DIR / "hot_folders.json"),
            str(DATA_DIR / "hot_folders_state.json"),
            auto_start=True,
        )
        _start_pending_update_worker()
        logger.info("Сервисы инициализированы")
        return True
    except Exception as exc:  # noqa: BLE001
        logger.exception("Ошибка инициализации сервисов: %s", exc)
        return False


# ---------------------------------------------------------------------------
# Страницы
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/setup")
def setup():
    return redirect("/?login=1")


# ---------------------------------------------------------------------------
# Авторизация
# ---------------------------------------------------------------------------

@app.route("/api/auth/status", methods=["GET"])
def auth_status():
    try:
        status = auth_manager.get_status()
        status["upload_mode"] = "pixel-xl-original"
        status["browser"] = browser_login.get_state() if browser_login else None
        return jsonify(status)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Ошибка проверки статуса")
        return jsonify({"authenticated": False, "error": str(exc)}), 500


@app.route("/api/auth/browser/start", methods=["POST"])
def browser_start():
    try:
        state = browser_login.start()
        return jsonify({"success": True, "browser": state})
    except Exception as exc:  # noqa: BLE001
        logger.exception("Ошибка запуска входа через браузер")
        return jsonify({"error": str(exc)}), 500


@app.route("/api/auth/browser/status", methods=["GET"])
def browser_status():
    state = browser_login.get_state()
    return jsonify({"browser": state, "auth": auth_manager.get_status()})


@app.route("/api/auth/browser/cancel", methods=["POST"])
def browser_cancel():
    return jsonify({"success": True, "browser": browser_login.cancel()})


@app.route("/api/auth/oauth-token", methods=["POST"])
def auth_from_oauth_token():
    """Ручной ввод cookie oauth_token (запасной вариант, если окно Chrome не подошло)."""
    try:
        data = request.get_json(force=True, silent=True) or {}
        token = normalize_oauth_token(data.get("oauth_token") or "")
        auth_data, email = oauth_token_to_auth_data(token)
        validate_photos_credential(auth_data)
        status = auth_manager.set_auth_data(auth_data)
        uploader.reset_client()
        logger.info("Аккаунт %s подключён по oauth_token", email)
        return jsonify({"success": True, "email": email, "status": status})
    except GoogleAuthError as exc:
        return jsonify({"error": str(exc)}), 400
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:  # noqa: BLE001
        logger.exception("Ошибка подключения по oauth_token")
        return jsonify({"error": str(exc)}), 500


@app.route("/api/auth/auth-data", methods=["POST"])
def auth_from_auth_data():
    """Дополнительно: вставить готовую строку auth_data (androidId=...&Token=...)."""
    try:
        data = request.get_json(force=True, silent=True) or {}
        raw = (data.get("auth_data") or "").strip()
        if not raw:
            return jsonify({"error": "Вставьте auth_data"}), 400
        status = auth_manager.set_auth_data(raw)
        uploader.reset_client()
        return jsonify({"success": True, "status": status})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:  # noqa: BLE001
        logger.exception("Ошибка сохранения auth_data")
        return jsonify({"error": str(exc)}), 500


@app.route("/api/auth/logout", methods=["POST"])
def logout():
    try:
        browser_login.cancel()
        auth_manager.logout()
        uploader.reset_client()
        return jsonify({"success": True, "status": auth_manager.get_status()})
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 500


# ---------------------------------------------------------------------------
# Загрузка файлов из браузера
# ---------------------------------------------------------------------------

def _photo_url(media_key) -> str:
    """Ссылка на фото в библиотеке Google Photos (открывается в аккаунте владельца)."""
    if not media_key:
        return ""
    return "https://photos.google.com/photo/" + str(media_key)


def _safe_original_name(raw_name: str) -> str:
    name = os.path.basename((raw_name or "").replace("\\", "/")).strip()
    name = name.replace("\x00", "")
    if not name or name in (".", ".."):
        raise ValueError("Некорректное имя файла")
    return name[:255]


def _save_uploaded_file(file_storage, preferred_name: str = None) -> str:
    original_name = _safe_original_name(preferred_name or file_storage.filename)
    temp_dir = tempfile.mkdtemp(prefix="gp_upload_")
    temp_path = os.path.join(temp_dir, original_name)
    file_storage.save(temp_path)
    return temp_path


@app.route("/api/upload", methods=["POST"])
def upload_single():
    temp_path = None
    try:
        if not auth_manager.is_authenticated():
            return jsonify({"error": "Аккаунт не подключён. Войдите через Google."}), 401
        if "file" not in request.files:
            return jsonify({"error": "Файл не найден в запросе"}), 400
        file_storage = request.files["file"]
        if not file_storage.filename:
            return jsonify({"error": "Файл не выбран"}), 400
        preferred_name = (request.form.get("original_name") or "").strip() or file_storage.filename
        if not is_supported_media(preferred_name):
            return jsonify({"error": "Неподдерживаемый тип файла"}), 400

        temp_path = _save_uploaded_file(file_storage, preferred_name)
        # Сохраняем исходную дату изменения файла (drag & drop): иначе gpmc возьмёт
        # время создания временного файла, и фото получит дату «сейчас».
        last_modified = request.form.get("last_modified")
        if last_modified:
            try:
                mtime = float(last_modified) / 1000.0
                if mtime > 0:
                    os.utime(temp_path, (mtime, mtime))
            except (TypeError, ValueError, OSError):
                logger.warning("Некорректная дата файла: %r", last_modified)
        if not validate_media_file(temp_path):
            return jsonify({"error": "Файл не является валидным изображением/видео"}), 400

        archive = str(request.form.get("archive", "")).lower() in ("1", "true", "on", "yes")
        favorite = str(request.form.get("favorite", "")).lower() in ("1", "true", "on", "yes")
        album_name = (request.form.get("album_name") or "").strip()

        logger.info("Загрузка из браузера: %s (archive=%s, favorite=%s)", os.path.basename(temp_path), archive, favorite)
        result = uploader.upload_media(temp_path, archive=archive, favorite=favorite)
        if result.get("success"):
            try:
                stat = os.stat(temp_path)
                ledger.record(temp_path, result, stat.st_size, stat.st_mtime)
            except Exception:  # noqa: BLE001
                logger.exception("Не удалось записать загрузку в журнал")
            if album_name and result.get("media_key"):
                try:
                    album_key_id = "single:" + album_name.lower()
                    info = uploader.add_media_to_album_group(
                        album_name, [result["media_key"]], existing_album_key=ledger.get_album(album_key_id)
                    )
                    ledger.save_album(album_key_id, album_name, info["album_key"])
                    result["album"] = {"name": album_name, "album_key": info["album_key"], "created": bool(info.get("created"))}
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Не удалось добавить файл в альбом «%s»: %s", album_name, exc)
                    result.setdefault("warnings", []).append(f"Альбом: {exc}")
            return jsonify({"success": True, "message": f"Файл {result['file_name']} загружен", "url": _photo_url(result.get("media_key")), **result})
        return jsonify({"success": False, "error": result.get("error", "Не удалось загрузить файл"), **result}), 500
    except HTTPException:
        # 413 и другие HTTP-ошибки обрабатываются Flask (errorhandler), а не превращаются в 500
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("Ошибка загрузки файла")
        return jsonify({"error": str(exc)}), 500
    finally:
        if temp_path:
            shutil.rmtree(os.path.dirname(temp_path), ignore_errors=True)


# ---------------------------------------------------------------------------
# Загрузка локальных папок с ПК (быстрый режим)
# ---------------------------------------------------------------------------

@app.route("/api/scan", methods=["POST"])
def scan_path():
    try:
        data = request.get_json(force=True, silent=True) or {}
        raw_path = (data.get("path") or "").strip().strip('"')
        if not raw_path:
            return jsonify({"error": "Укажите путь к папке или файлу на ПК"}), 400
        recursive = bool(data.get("recursive", True))
        media_type = data.get("media_type") or "all"
        if media_type not in ("all", "image", "video"):
            media_type = "all"
        paths = scan_media_paths(raw_path, recursive=recursive, media_type=media_type)
        total_size = 0
        for path in paths[:2000]:
            try:
                total_size += os.path.getsize(path)
            except OSError:
                pass
        return jsonify({
            "success": True,
            "path": os.path.abspath(raw_path),
            "count": len(paths),
            "total_size": total_size if len(paths) <= 2000 else None,
            "sample": [os.path.basename(p) for p in paths[:10]],
        })
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 400


@app.route("/api/upload/path", methods=["POST"])
def upload_path():
    try:
        if not auth_manager.is_authenticated():
            return jsonify({"error": "Аккаунт не подключён. Войдите через Google."}), 401
        data = request.get_json(force=True, silent=True) or {}
        recursive = bool(data.get("recursive", True))
        skip_uploaded = bool(data.get("skip_uploaded", True))
        media_type = data.get("media_type") or "all"
        if media_type not in ("all", "image", "video"):
            media_type = "all"

        item_flags = {}
        cleanup_dirs = []
        workspace_ids = data.get("workspace_ids") or []
        if workspace_ids:
            with ZIP_WS_LOCK:
                for wid in workspace_ids:
                    ws_dir = ZIP_WORKSPACES.get(str(wid))
                    if ws_dir and os.path.isdir(ws_dir) and ws_dir not in cleanup_dirs:
                        cleanup_dirs.append(ws_dir)

        items = data.get("items")
        if isinstance(items, list) and items:
            paths = []
            for entry in items[:100000]:
                if not isinstance(entry, dict):
                    continue
                p = os.path.abspath(str(entry.get("path") or ""))
                if not os.path.isfile(p) or not is_supported_media(p):
                    continue
                paths.append(p)
                item_flags[p] = {
                    "favorite": bool(entry.get("favorite")),
                    "archive": bool(entry.get("archive")),
                    "album_name": (entry.get("album_name") or "").strip(),
                }
            if not paths:
                return jsonify({"error": "Не выбрано поддерживаемых файлов"}), 400
            dirs = [os.path.dirname(p) for p in paths]
            try:
                root_dir = os.path.commonpath(dirs)
            except ValueError:
                root_dir = dirs[0]
            root_name = os.path.basename(root_dir.rstrip("\\/")) or "Album"
        else:
            raw_path = (data.get("path") or "").strip().strip('"')
            if not raw_path:
                return jsonify({"error": "Укажите путь к папке или файлу на ПК"}), 400
            paths = scan_media_paths(raw_path, recursive=recursive, media_type=media_type)
            if not paths:
                return jsonify({"error": "В указанном пути нет поддерживаемых медиафайлов"}), 400
            abs_raw = os.path.abspath(raw_path)
            root_dir = abs_raw if os.path.isdir(abs_raw) else os.path.dirname(abs_raw)
            root_name = os.path.basename(root_dir.rstrip("\\/")) or "Album"

        try:
            workers = int(data.get("workers") or 3)
        except (TypeError, ValueError):
            workers = 3
        album_mode = data.get("album_mode") or "per_folder"
        if album_mode not in ("per_folder", "single", "none"):
            album_mode = "per_folder"
        album_name = (data.get("album_name") or "").strip() or root_name
        archive = bool(data.get("archive", False))
        favorite = bool(data.get("favorite", False))

        job = jobs.start_job(
            paths,
            folder_name="Pictures",
            skip_uploaded=skip_uploaded,
            workers=workers,
            album_mode=album_mode,
            album_name=album_name,
            root_dir=root_dir,
            root_name=root_name,
            archive=archive,
            favorite=favorite,
            item_flags=item_flags or None,
            cleanup_dirs=cleanup_dirs,
        )
        if cleanup_dirs:
            with ZIP_WS_LOCK:
                for wid in workspace_ids:
                    ZIP_WORKSPACES.pop(str(wid), None)
        return jsonify({"success": True, "job": job})
    except Exception as exc:  # noqa: BLE001
        logger.exception("Ошибка запуска загрузки папки")
        return jsonify({"error": str(exc)}), 400


@app.route("/api/jobs", methods=["GET"])
def list_jobs():
    return jsonify({"jobs": jobs.list_jobs()})


@app.route("/api/jobs/<job_id>", methods=["GET"])
def get_job(job_id: str):
    job = jobs.get_job(job_id)
    if not job:
        return jsonify({"error": "Задание не найдено"}), 404
    return jsonify({"job": job})


@app.route("/api/jobs/<job_id>/cancel", methods=["POST"])
def cancel_job(job_id: str):
    ok = jobs.cancel_job(job_id)
    return jsonify({"success": ok, "job": jobs.get_job(job_id)})


# ---------------------------------------------------------------------------
# Нативные диалоги Windows (выбор папки / ZIP-файла)
# ---------------------------------------------------------------------------

def _run_native_dialog(kind: str) -> str:
    """Открывает нативное окно Windows (PowerShell + WinForms) и возвращает выбранный путь.

    Поддерживаются kind='folder' (папка), kind='zip' (ZIP-архив), kind='media' (фото/видео).
    """
    if kind == "folder":
        dialog_code = """
$dialog = New-Object System.Windows.Forms.FolderBrowserDialog
$dialog.Description = 'Выберите папку для загрузки'
$dialog.ShowNewFolderButton = $false
$result = $dialog.ShowDialog($form)
if ($result -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $dialog.SelectedPath }
"""
    elif kind == "media":
        dialog_code = """
$dialog = New-Object System.Windows.Forms.OpenFileDialog
$dialog.Title = 'Выберите фото или видео'
$filterItems = '*.jpg;*.jpeg;*.png;*.gif;*.bmp;*.webp;*.heic;*.heif;*.mp4;*.mov;*.m4v;*.mkv;*.avi;*.3gp'
$dialog.Filter = 'Медиафайлы (' + $filterItems + ')|' + $filterItems + '|Все файлы (*.*)|*.*'
$dialog.Multiselect = $false
$result = $dialog.ShowDialog($form)
if ($result -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $dialog.FileName }
"""
    else:
        dialog_code = """
$dialog = New-Object System.Windows.Forms.OpenFileDialog
$dialog.Title = 'Выберите ZIP-архив'
$dialog.Filter = 'ZIP-архивы (*.zip)|*.zip|Все файлы (*.*)|*.*'
$dialog.Multiselect = $false
$result = $dialog.ShowDialog($form)
if ($result -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $dialog.FileName }
"""
    script = f"""
Add-Type -AssemblyName System.Windows.Forms
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$form = New-Object System.Windows.Forms.Form
$form.TopMost = $true
$form.ShowInTaskbar = $false
$form.WindowState = 'Minimized'
$form.Show()
{dialog_code}
$form.Close()
"""
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-STA", "-EncodedCommand", encoded],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("Нативные диалоги выбора папки/ZIP доступны только в Windows") from exc
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "Не удалось открыть диалог Windows")
    lines = [line.strip() for line in (result.stdout or "").splitlines() if line.strip()]
    return lines[-1] if lines else ""


@app.route("/api/dialog/select-folder", methods=["POST"])
def dialog_select_folder():
    try:
        path = _run_native_dialog("folder")
        if not path:
            return jsonify({"success": False, "cancelled": True})
        return jsonify({"success": True, "path": path})
    except Exception as exc:  # noqa: BLE001
        logger.exception("Ошибка открытия диалога выбора папки")
        return jsonify({"error": str(exc)}), 500


@app.route("/api/dialog/select-zip", methods=["POST"])
def dialog_select_zip():
    try:
        path = _run_native_dialog("zip")
        if not path:
            return jsonify({"success": False, "cancelled": True})
        return jsonify({"success": True, "path": path})
    except Exception as exc:  # noqa: BLE001
        logger.exception("Ошибка открытия диалога выбора ZIP")
        return jsonify({"error": str(exc)}), 500


@app.route("/api/dialog/select-file", methods=["POST"])
def dialog_select_file():
    try:
        path = _run_native_dialog("media")
        if not path:
            return jsonify({"success": False, "cancelled": True})
        return jsonify({"success": True, "path": path})
    except Exception as exc:  # noqa: BLE001
        logger.exception("Ошибка открытия диалога выбора файла")
        return jsonify({"error": str(exc)}), 500


@app.route("/api/sharex/custom-uploader.sxcu", methods=["GET"])
def sharex_custom_uploader():
    """Готовый конфиг Custom Uploader (.sxcu) для ShareX с учётом адреса этого сервера."""
    server = (request.args.get("server") or request.url_root.rstrip("/")).strip()
    album = request.args.get("album") or ""
    archive = request.args.get("archive", "0").lower() in ("1", "true", "on")
    favorite = request.args.get("favorite", "0").lower() in ("1", "true", "on")
    config = build_custom_uploader(server, album=album, archive=archive, favorite=favorite)
    return Response(
        json.dumps(config, ensure_ascii=False, indent=2),
        mimetype="application/json",
        headers={"Content-Disposition": "attachment; filename=Pixel-Photos.sxcu"},
    )


@app.route("/api/sharex/bridge.py", methods=["GET"])
def sharex_bridge_script():
    """Исходный код фонового помощника sharex_bridge.py (stdlib only) для скачивания."""
    script_path = BASE_DIR / "integrations" / "sharex" / "sharex_bridge.py"
    return Response(
        script_path.read_text(encoding="utf-8"),
        mimetype="text/x-python; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=sharex_bridge.py"},
    )


@app.route("/api/sharex/install-bridge.bat", methods=["GET"])
def sharex_install_bridge_bat():
    """Самодостаточный .bat (ASCII): скачивает помощник с сервера и ставит его в фон/автозагрузку."""
    server = (request.args.get("server") or request.url_root.rstrip("/")).strip()
    server = "".join(ch for ch in server if ch not in '"&|^<>%\r\n').rstrip("/")
    bat = f"""@echo off
chcp 65001 > nul
setlocal
set "SERVER_URL={server}"
set "APP_DIR=%APPDATA%\\PixelPhotos"
if not exist "%APP_DIR%" mkdir "%APP_DIR%"
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "Invoke-WebRequest -Uri '%SERVER_URL%/api/sharex/bridge.py' -OutFile '%APP_DIR%\\sharex_bridge.py' -UseBasicParsing"
if errorlevel 1 (
    echo Failed to download bridge from %SERVER_URL%. Check server and network.
    pause
    exit /b 1
)
set "PYCMD=python"
where python.exe >nul 2>nul
if errorlevel 1 set "PYCMD=py"
"%PYCMD%" "%APP_DIR%\\sharex_bridge.py" install --server "%SERVER_URL%" --yes
if errorlevel 1 (
    echo Installation stopped. Check the error message above.
    pause
    exit /b 1
)
timeout /t 3 /nobreak >nul
echo.
echo Pixel Photos ShareX Auto-Bridge installed and started.
echo ShareX hotkeys were NOT changed. New screenshots will be uploaded automatically.
echo.
pause
"""
    bat = bat.replace("\n", "\r\n")
    return Response(
        bat,
        mimetype="application/x-bat",
        headers={"Content-Disposition": "attachment; filename=PixelPhotos-ShareX-Auto-Install.bat"},
    )


# ---------------------------------------------------------------------------
# ZIP-архивы
# ---------------------------------------------------------------------------

def _decode_zip_name(info: zipfile.ZipInfo) -> str:
    """Имя файла в ZIP; исправляет cp437-кракозябры русских имён из Windows-архивов."""
    name = info.filename
    if not (info.flag_bits & 0x800):
        try:
            raw = name.encode("cp437")
            for encoding in ("utf-8", "cp866", "cp1251"):
                try:
                    candidate = raw.decode(encoding)
                except UnicodeDecodeError:
                    continue
                if candidate != name and any("\u0400" <= ch <= "\u04FF" for ch in candidate):
                    name = candidate
                    break
        except Exception:  # noqa: BLE001
            pass
    return name.replace("\\", "/")


def _zip_member_target(dest_dir: str, member_name: str) -> str:
    member_name = member_name.replace("\\", "/")
    if member_name.startswith("/") or (len(member_name) > 1 and member_name[1] == ":"):
        return ""
    parts: List[str] = []
    for part in member_name.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            return ""  # защита от path traversal
        clean = "".join(ch for ch in part if ch not in '<>:"|?*').strip().rstrip(".")
        if clean:
            parts.append(clean)
    if not parts:
        return ""
    target = os.path.join(dest_dir, *parts)
    base = os.path.abspath(dest_dir)
    if os.path.commonpath([base, os.path.abspath(target)]) != base:
        return ""
    return target


def _unique_path(path: str) -> str:
    if not os.path.exists(path):
        return path
    stem, ext = os.path.splitext(path)
    index = 1
    while os.path.exists(f"{stem} ({index}){ext}"):
        index += 1
    return f"{stem} ({index}){ext}"


def _extract_zip_media(zip_path: str, dest_dir: str, media_type: str = "all") -> List[str]:
    """Распаковывает из ZIP только фото/видео, сохраняя структуру папок и даты файлов."""
    extracted: List[str] = []
    skipped_unsafe = 0
    with zipfile.ZipFile(zip_path) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            name = _decode_zip_name(info)
            base_name = os.path.basename(name)
            if not base_name or base_name.startswith("._") or "__MACOSX" in name.split("/"):
                continue
            if base_name.lower() in (".ds_store", "thumbs.db", "desktop.ini"):
                continue
            extension = os.path.splitext(base_name)[1].lower()
            if extension in IMAGE_EXTENSIONS:
                if media_type == "video":
                    continue
            elif extension in VIDEO_EXTENSIONS:
                if media_type == "image":
                    continue
            else:
                continue

            target = _zip_member_target(dest_dir, name)
            if not target:
                skipped_unsafe += 1
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            target = _unique_path(target)
            try:
                with archive.open(info) as source, open(target, "wb") as output:
                    shutil.copyfileobj(source, output, 1024 * 1024)
                try:
                    mtime = datetime(*info.date_time).timestamp()
                    if mtime > 0:
                        os.utime(target, (mtime, mtime))
                except Exception:  # noqa: BLE001
                    pass
                extracted.append(target)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Не удалось распаковать %s из ZIP: %s", name, exc)
                try:
                    os.remove(target)
                except OSError:
                    pass
    if skipped_unsafe:
        logger.warning("Пропущено небезопасных путей в ZIP: %s", skipped_unsafe)
    return extracted


ZIP_WORKSPACES = {}
ZIP_WS_LOCK = threading.Lock()


def _create_zip_workspace(zip_path: str, media_type: str) -> dict:
    """Распаковывает ZIP во временную папку и строит дерево для выбора файлов."""
    extract_dir = tempfile.mkdtemp(prefix="gp_zip_ws_")
    try:
        files = _extract_zip_media(zip_path, extract_dir, media_type)
        if not files:
            shutil.rmtree(extract_dir, ignore_errors=True)
            raise ValueError("В ZIP-архиве не найдено медиафайлов выбранного типа")
        archive_name = os.path.splitext(os.path.basename(zip_path))[0] or "Archive"
        root = _build_tree_node(extract_dir, archive_name, [50000], "all")
        ws_id = os.path.basename(extract_dir)
        with ZIP_WS_LOCK:
            # Чистим старые недоиспользованные workspace при большом количестве
            if len(ZIP_WORKSPACES) > 25:
                for old_id, old_dir in list(ZIP_WORKSPACES.items())[:10]:
                    shutil.rmtree(old_dir, ignore_errors=True)
                    ZIP_WORKSPACES.pop(old_id, None)
            ZIP_WORKSPACES[ws_id] = extract_dir
        return {
            "success": True,
            "workspace_id": ws_id,
            "name": archive_name,
            "root": root,
            "file_count": len(files),
        }
    except Exception:
        shutil.rmtree(extract_dir, ignore_errors=True)
        raise


@app.route("/api/zip/prepare", methods=["POST"])
def zip_prepare():
    """Подготовка локального ZIP-архива к отображению в дереве (без загрузки в Google)."""
    try:
        if not auth_manager.is_authenticated():
            return jsonify({"error": "Аккаунт не подключён. Войдите через Google."}), 401
        data = request.get_json(force=True, silent=True) or {}
        raw_path = (data.get("path") or "").strip().strip('"')
        if not raw_path:
            return jsonify({"error": "Укажите путь к ZIP-архиву"}), 400
        zip_path = os.path.abspath(raw_path)
        if not os.path.isfile(zip_path) or not zipfile.is_zipfile(zip_path):
            return jsonify({"error": f"ZIP-архив не найден или повреждён: {zip_path}"}), 400
        media_type = data.get("media_type") or "all"
        if media_type not in ("all", "image", "video"):
            media_type = "all"
        # Временное имя папки используем только как ключ; отображаемое имя — от оригинального архива
        result = _create_zip_workspace(zip_path, media_type)
        result["name"] = os.path.splitext(os.path.basename(zip_path))[0] or "Archive"
        result["root"]["name"] = result["name"]
        return jsonify(result)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:  # noqa: BLE001
        logger.exception("Ошибка подготовки ZIP")
        return jsonify({"error": str(exc)}), 400


@app.route("/api/zip/prepare-upload", methods=["POST"])
def zip_prepare_upload():
    """Приём ZIP-файла из браузера (drag & drop) → распаковка → дерево содержимого."""
    zip_tmp = None
    try:
        if not auth_manager.is_authenticated():
            return jsonify({"error": "Аккаунт не подключён. Войдите через Google."}), 401
        if "file" not in request.files or not request.files["file"].filename:
            return jsonify({"error": "ZIP-файл не передан"}), 400
        file_storage = request.files["file"]
        orig_name = _safe_original_name(file_storage.filename)
        if not orig_name.lower().endswith(".zip"):
            return jsonify({"error": "Файл должен иметь расширение .zip"}), 400
        zip_tmp = _save_uploaded_file(file_storage)
        if not zipfile.is_zipfile(zip_tmp):
            return jsonify({"error": "Файл не является корректным ZIP-архивом"}), 400
        media_type = request.form.get("media_type") or "all"
        if media_type not in ("all", "image", "video"):
            media_type = "all"
        result = _create_zip_workspace(zip_tmp, media_type)
        archive_name = os.path.splitext(orig_name)[0] or "Archive"
        result["name"] = archive_name
        result["root"]["name"] = archive_name
        return jsonify(result)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:  # noqa: BLE001
        logger.exception("Ошибка распаковки загруженного ZIP")
        return jsonify({"error": str(exc)}), 400
    finally:
        if zip_tmp:
            shutil.rmtree(os.path.dirname(zip_tmp), ignore_errors=True)


@app.route("/api/upload/zip", methods=["POST"])
def upload_zip():
    """Распаковывает локальный ZIP-архив и ставит медиафайлы в очередь загрузки."""
    try:
        if not auth_manager.is_authenticated():
            return jsonify({"error": "Аккаунт не подключён. Войдите через Google."}), 401
        data = request.get_json(force=True, silent=True) or {}
        raw_path = (data.get("path") or "").strip().strip('"')
        if not raw_path:
            return jsonify({"error": "Укажите путь к ZIP-архиву"}), 400
        zip_path = os.path.abspath(raw_path)
        if not os.path.isfile(zip_path):
            return jsonify({"error": f"ZIP-архив не найден: {zip_path}"}), 400
        if not zip_path.lower().endswith(".zip") or not zipfile.is_zipfile(zip_path):
            return jsonify({"error": "Файл не является ZIP-архивом"}), 400

        media_type = data.get("media_type") or "all"
        if media_type not in ("all", "image", "video"):
            media_type = "all"
        try:
            workers = int(data.get("workers") or 3)
        except (TypeError, ValueError):
            workers = 3
        album_mode = data.get("album_mode") or "per_folder"
        if album_mode not in ("per_folder", "single", "none"):
            album_mode = "per_folder"
        archive = bool(data.get("archive", False))
        favorite = bool(data.get("favorite", False))

        extract_dir = tempfile.mkdtemp(prefix="gp_zip_")
        try:
            files = _extract_zip_media(zip_path, extract_dir, media_type)
        except Exception as exc:  # noqa: BLE001
            shutil.rmtree(extract_dir, ignore_errors=True)
            return jsonify({"error": f"Не удалось распаковать ZIP: {exc}"}), 400
        if not files:
            shutil.rmtree(extract_dir, ignore_errors=True)
            return jsonify({"error": "В ZIP-архиве не найдено поддерживаемых фото или видео"}), 400

        archive_name = os.path.splitext(os.path.basename(zip_path))[0] or "Archive"
        album_name = (data.get("album_name") or "").strip() or archive_name
        job = jobs.start_job(
            files,
            folder_name="Pictures",
            skip_uploaded=bool(data.get("skip_uploaded", True)),
            workers=workers,
            album_mode=album_mode,
            album_name=album_name,
            root_dir=extract_dir,
            root_name=archive_name,
            archive=archive,
            favorite=favorite,
            cleanup_dir=extract_dir,
            album_key_namespace="zip:" + archive_name.lower(),
        )
        logger.info("ZIP %s распакован: %s медиафайлов", os.path.basename(zip_path), len(files))
        return jsonify({"success": True, "job": job, "extracted": len(files), "zip_name": os.path.basename(zip_path)})
    except Exception as exc:  # noqa: BLE001
        logger.exception("Ошибка обработки ZIP-архива")
        return jsonify({"error": str(exc)}), 500


# ---------------------------------------------------------------------------
# Настройки приложения и ShareX Auto-Bridge
# ---------------------------------------------------------------------------

@app.route("/api/settings", methods=["GET"])
def settings_get():
    return jsonify({
        "app": load_settings(SETTINGS_PATH),
        "sharex": get_bridge_info(APP_PORT),
    })


@app.route("/api/settings/app", methods=["POST"])
def settings_app_save():
    try:
        data = request.get_json(force=True, silent=True) or {}
        saved = save_settings(SETTINGS_PATH, data)
        return jsonify({"success": True, "app": saved})
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 400


@app.route("/api/settings/sharex", methods=["POST"])
def settings_sharex_save():
    try:
        data = request.get_json(force=True, silent=True) or {}
        reset_baseline = bool(data.get("reset_baseline", False))
        autostart = data.get("autostart", True)
        ensure_running = data.get("ensure_running", True)
        info = apply_bridge_settings(
            data,
            port=APP_PORT,
            reset_baseline=reset_baseline,
            autostart=bool(autostart),
            ensure_running=bool(ensure_running),
        )
        return jsonify({"success": True, "sharex": info})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:  # noqa: BLE001
        logger.exception("Ошибка сохранения настроек ShareX")
        return jsonify({"error": str(exc)}), 500


@app.route("/api/sharex/bridge/control", methods=["POST"])
def sharex_bridge_control():
    try:
        data = request.get_json(force=True, silent=True) or {}
        info = control_bridge(data.get("action") or "", APP_PORT)
        return jsonify({"success": True, "sharex": info})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:  # noqa: BLE001
        logger.exception("Ошибка управления ShareX bridge")
        return jsonify({"error": str(exc)}), 500


# ---------------------------------------------------------------------------
# Дерево папок (для выбора галочками подпапок/файлов, архива и избранного)
# ---------------------------------------------------------------------------

_SKIP_DIRS = {".git", "$recycle.bin", "system volume information", "node_modules", "__pycache__"}


def _ext_allowed(ext: str, media_type: str) -> bool:
    if ext in IMAGE_EXTENSIONS:
        return media_type in ("all", "image")
    if ext in VIDEO_EXTENSIONS:
        return media_type in ("all", "video")
    return False


def _build_tree_node(path: str, name: str, budget: list, media_type: str):
    """Рекурсивно строит узел дерева медиафайлов/папок с размером и датой создания."""
    if budget[0] <= 0:
        return None
    budget[0] -= 1
    children = []
    try:
        with os.scandir(path) as entries:
            entries_list = sorted(entries, key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()))
    except OSError:
        entries_list = []

    for entry in entries_list:
        if budget[0] <= 0:
            break
        try:
            if entry.is_symlink():
                continue
            if entry.is_dir(follow_symlinks=False):
                if entry.name.lower() in _SKIP_DIRS:
                    continue
                child = _build_tree_node(entry.path, entry.name, budget, media_type)
                if child is not None and child.get("file_count", 0) > 0:
                    children.append(child)
            else:
                ext = os.path.splitext(entry.name)[1].lower()
                if not _ext_allowed(ext, media_type):
                    continue
                st = entry.stat(follow_symlinks=False)
                children.append({
                    "type": "file",
                    "name": entry.name,
                    "path": entry.path,
                    "size": int(st.st_size),
                    "file_count": 1,
                    "created": float(st.st_mtime),
                    "mtime": float(st.st_mtime),
                    "children": [],
                })
        except OSError:
            continue

    try:
        st_root = os.stat(path)
        mtime = float(st_root.st_mtime)
        created = mtime
    except OSError:
        created = time.time()
        mtime = created

    size = sum(c["size"] for c in children)
    file_count = sum(c["file_count"] for c in children)
    return {
        "type": "dir",
        "name": name,
        "path": path,
        "size": size,
        "file_count": file_count,
        "created": created,
        "mtime": mtime,
        "children": children,
    }


@app.route("/api/fs/tree", methods=["POST"])
def fs_tree():
    try:
        data = request.get_json(force=True, silent=True) or {}
        raw_path = (data.get("path") or "").strip().strip('"')
        if not raw_path:
            return jsonify({"error": "Укажите путь к папке"}), 400
        abs_path = os.path.abspath(raw_path)
        media_type = data.get("media_type") or "all"
        if media_type not in ("all", "image", "video"):
            media_type = "all"
        if os.path.isfile(abs_path):
            if zipfile.is_zipfile(abs_path) or abs_path.lower().endswith(".zip"):
                return jsonify({"error": "Для ZIP используйте /api/zip/prepare"}), 400
            root = _tree_node_for_path(abs_path, media_type)
            if not root:
                return jsonify({"error": f"Файл не подходит под выбранный тип медиа: {abs_path}"}), 400
            return jsonify({"success": True, "root": root, "truncated": False, "root_path": abs_path})
        if not os.path.isdir(abs_path):
            return jsonify({"error": f"Папка не найдена: {abs_path}"}), 400
        media_type = data.get("media_type") or "all"
        if media_type not in ("all", "image", "video"):
            media_type = "all"
        budget = [int(data.get("max_nodes") or 20000)]
        root = _build_tree_node(abs_path, os.path.basename(abs_path.rstrip("\\/")) or abs_path, budget, media_type)
        return jsonify({
            "success": True,
            "root": root,
            "truncated": budget[0] <= 0,
            "root_path": abs_path,
        })
    except Exception as exc:  # noqa: BLE001
        logger.exception("Ошибка построения дерева папок")
        return jsonify({"error": str(exc)}), 500


@app.route("/api/history", methods=["GET"])
def history():
    return jsonify({"stats": ledger.stats(), "recent": ledger.recent(100)})


# ---------------------------------------------------------------------------
# Самообновление Git, перезапуск, системный трей/автозагрузка, ПКМ и LAN
# ---------------------------------------------------------------------------

def _is_tray_supervisor_running() -> bool:
    marker = DATA_DIR / "supervisor.json"
    try:
        if not marker.exists() or time.time() - marker.stat().st_mtime > 25:
            return False
        data = json.loads(marker.read_text(encoding="utf-8"))
        pid = int(data.get("pid") or 0)
        return bool(pid and pid != os.getpid() and updater._pid_alive(pid))
    except Exception:  # noqa: BLE001
        return False


def _lan_urls(port: int) -> list:
    urls = [f"http://127.0.0.1:{port}"]
    for ip in get_lan_ipv4s():
        urls.append(f"http://{ip}:{port}")
    return urls


@app.route("/api/update/ping", methods=["GET"])
def update_ping():
    return jsonify({"ok": True, "pid": os.getpid(), "started_at": _SERVER_STARTED_AT, "uptime": round(time.time() - _SERVER_STARTED_AT, 2)})


@app.route("/api/update/status", methods=["GET", "POST"])
def update_status():
    fetch = request.args.get("fetch") == "1"
    if request.method == "POST":
        data = request.get_json(force=True, silent=True) or {}
        fetch = bool(data.get("fetch", True))
    st = updater.get_status(BASE_DIR, fetch=fetch)
    st["active_jobs"] = _has_active_jobs()
    st["supervised"] = _is_tray_supervisor_running() or os.environ.get("GP_SUPERVISED") == "1"
    return jsonify({"success": True, "update": st})


@app.route("/api/update/apply", methods=["POST"])
def update_apply():
    data = request.get_json(force=True, silent=True) or {}
    force = bool(data.get("force", False))
    defer = bool(data.get("defer", False))
    do_restart = bool(data.get("restart", True))
    install_deps = bool(data.get("install_deps", True))
    stash_local = bool(data.get("stash_local", False))

    active = _has_active_jobs()
    if active and not force:
        if defer:
            updater.set_pending(BASE_DIR, {"stash_local": stash_local, "install_deps": install_deps})
            return jsonify({"success": True, "deferred": True, "message": "Обновление запланировано: выполнится сразу после завершения текущих загрузок и сервер перезапустится."})
        return jsonify({
            "error": f"Сейчас идёт загрузка файлов (активных заданий: {active}). Можно дождаться завершения и поставить обновление в план.",
            "code": "jobs_running",
            "active_jobs": active,
        }), 409

    try:
        res = updater.apply_update(BASE_DIR, install_deps=install_deps, stash_local=stash_local)
        updater.clear_pending(BASE_DIR)
        restarted = None
        if do_restart and (res.get("updated") or res.get("up_to_date")) and not res.get("deps_error"):
            restarted = updater.schedule_restart(BASE_DIR, port=APP_PORT, delay=1.4)
        elif do_restart and not res.get("updated") and data.get("restart_even_if_clean"):
            restarted = updater.schedule_restart(BASE_DIR, port=APP_PORT, delay=1.4)
        msg = res.get("message") or ("Обновлено и перезапускаю..." if res.get("updated") else "Уже актуальная версия.")
        if res.get("deps_error"):
            msg += " | Внимание: зависимости не обновились автоматически — перезапуск отменён, проверьте pip."
        return jsonify({"success": True, "message": msg, **res, "restart": restarted})
    except updater.UpdateError as exc:
        return jsonify({"error": str(exc), "code": exc.code}), 400
    except Exception as exc:  # noqa: BLE001
        logger.exception("Ошибка обновления")
        return jsonify({"error": str(exc)}), 500


@app.route("/api/system/restart", methods=["POST"])
def system_restart():
    data = request.get_json(force=True, silent=True) or {}
    if _has_active_jobs() and not data.get("force"):
        return jsonify({"error": "Идёт загрузка — перезапуск отложен не будет. Дождитесь завершения.", "code": "jobs_running"}), 409
    return jsonify({"success": True, "restart": updater.schedule_restart(BASE_DIR, port=APP_PORT, delay=1.2)})


def _system_state() -> dict:
    si = get_sys_integration()
    ctx_cfg = si.read_context_config()
    settings = _get_cached_app_settings()
    host = request.host.split(":")[0] if request.host else "127.0.0.1"
    port = APP_PORT
    lan_ips = get_lan_ipv4s()
    server_urls = [f"http://{ip}:{port}" for ip in lan_ips]
    ctx_server = ctx_cfg.get("server_url") or f"http://{host}:{port}"
    return {
        "autostart": si.is_autostart_enabled(),
        "context_menu": si.is_context_menu_enabled(),
        "context_server_url": ctx_server,
        "tray_running": _is_tray_supervisor_running(),
        "supervised": os.environ.get("GP_SUPERVISED") == "1",
        "bind_host": "0.0.0.0" if settings.get("lan_access") else os.environ.get("GP_HOST", "127.0.0.1"),
        "port": port,
        "lan_ips": lan_ips,
        "lan_urls": server_urls,
        "lan_access": bool(settings.get("lan_access")),
        "lan_key_set": bool(settings.get("lan_key")),
        "lan_key": settings.get("lan_key") or "",
        "current_url": f"http://{host}:{port}",
    }


@app.route("/api/system/status", methods=["GET"])
def system_status():
    state = _system_state()
    state["git"] = updater.get_status(BASE_DIR, fetch=False)
    return jsonify({"success": True, "system": state})


@app.route("/api/system/autostart", methods=["POST"])
def system_autostart():
    data = request.get_json(force=True, silent=True) or {}
    enabled = bool(data.get("enabled"))
    try:
        get_sys_integration().set_autostart(enabled)
        return jsonify({"success": True, "system": _system_state()})
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 400


@app.route("/api/system/context-menu", methods=["POST"])
def system_context_menu():
    data = request.get_json(force=True, silent=True) or {}
    enabled = bool(data.get("enabled"))
    try:
        get_sys_integration().set_context_menu(
            enabled,
            server_url=(data.get("server_url") or "").strip(),
            lan_key=data.get("lan_key") if "lan_key" in data else None,
        )
        return jsonify({"success": True, "system": _system_state()})
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 400


@app.route("/api/system/context-config", methods=["POST"])
def system_context_config():
    """Меняет сервер/ключ для уже установленного пункта ПКМ без перезаписи реестра."""
    data = request.get_json(force=True, silent=True) or {}
    si = get_sys_integration()
    try:
        existing = si.read_context_config()
        server = (data.get("server_url") or existing.get("server_url") or f"http://127.0.0.1:{APP_PORT}").strip()
        if not (server.startswith("http://") or server.startswith("https://")):
            raise ValueError("Адрес сервера должен начинаться с http:// или https://")
        key = data.get("lan_key") if "lan_key" in data else existing.get("lan_key", "")
        si.write_context_config(server, key or "")
        return jsonify({"success": True, "system": _system_state()})
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 400


@app.route("/api/system/tray/start", methods=["POST"])
def system_tray_start():
    """Запускает фоновый трей-процесс (pythonw, без CMD), который перехватывает управление сервером."""
    data = request.get_json(force=True, silent=True) or {}
    takeover = bool(data.get("takeover", True))
    script = get_sys_integration().tray_script()
    if not script.is_file():
        return jsonify({"error": f"Файл трей-приложения не найден: {script}"}), 400
    try:
        from backend.core.server_control import get_pythonw
        import subprocess as sp
        args = [get_pythonw(), str(script)]
        if takeover:
            args.append("--takeover")
        creationflags = getattr(sp, "CREATE_NO_WINDOW", 0) | getattr(sp, "DETACHED_PROCESS", 0) | getattr(sp, "CREATE_NEW_PROCESS_GROUP", 0)
        sp.Popen(args, cwd=str(BASE_DIR), stdout=sp.DEVNULL, stderr=sp.DEVNULL, creationflags=creationflags)
        return jsonify({"success": True, "message": "Фоновый помощник с иконкой в трее запускается."})
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 500


@app.route("/api/system/lan", methods=["POST"])
def system_lan_save():
    data = request.get_json(force=True, silent=True) or {}
    try:
        settings = save_settings(SETTINGS_PATH, {
            "lan_access": bool(data.get("lan_access")),
            "lan_key": data.get("lan_key", ""),
        })
        _SETTINGS_CACHE["mtime"] = None
        _SETTINGS_CACHE["data"] = None
        restarted = None
        if bool(data.get("restart", True)):
            restarted = updater.schedule_restart(BASE_DIR, port=APP_PORT, delay=1.5)
        return jsonify({
            "success": True,
            "lan_access": settings["lan_access"],
            "message": "Настройки сети сохранены" + (". Сервер перезапускается — страница обновится через несколько секунд." if restarted else "."),
            "restart": restarted,
            "system": _system_state(),
        })
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 400


@app.route("/api/system/open-firewall.bat", methods=["GET"])
def system_firewall_bat():
    """Скрипт для запуска от имени администратора: открывает порт Pixel Photos в брандмауэре Windows."""
    port = APP_PORT
    bat = f"""@echo off
net session >nul 2>&1
if errorlevel 1 (
    echo Right-click this file and choose "Run as administrator".
    pause
    exit /b 1
)
netsh advfirewall firewall delete rule name="Pixel Photos (TCP {port})" >nul 2>&1
netsh advfirewall firewall add rule name="Pixel Photos (TCP {port})" dir=in action=allow protocol=TCP localport={port}
echo Firewall rule added for TCP port {port}.
pause
"""
    bat = bat.replace("\n", "\r\n")
    return Response(bat, mimetype="application/x-bat", headers={"Content-Disposition": "attachment; filename=PixelPhotos-Open-Firewall.bat"})


@app.route("/api/system/qr.svg", methods=["GET"])
def system_qr_svg():
    text = (request.args.get("text") or "")[:600]
    if not text:
        return jsonify({"error": "Пустой текст QR"}), 400
    try:
        svg = make_qr_svg(text)
        return Response(svg, mimetype="image/svg+xml", headers={"Cache-Control": "no-store"})
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 500


@app.route("/api/lan/key-check", methods=["POST"])
def lan_key_check():
    data = request.get_json(force=True, silent=True) or {}
    lan_key = (_get_cached_app_settings().get("lan_key") or "").strip()
    if not lan_key or (data.get("key") or "") == lan_key:
        return jsonify({"ok": True})
    return jsonify({"ok": False, "error": "Неверный ключ"}), 401


# --- Потоковый приём файлов (LAN и браузер без простоя сети) ---

def _form_bool(name: str):
    raw = request.form.get(name)
    if raw is None:
        return None
    return str(raw).lower() in ("1", "true", "on", "yes")


@app.route("/api/ingest/start", methods=["POST"])
def ingest_start():
    if not auth_manager or not auth_manager.is_authenticated():
        return jsonify({"error": "Аккаунт не подключён. Войдите через Google."}), 401
    data = request.get_json(force=True, silent=True) or {}
    session = get_ingest_manager().create_session(
        expected_total=data.get("expected_total"),
        workers=data.get("workers") or 3,
        album_mode=data.get("album_mode") or "per_folder",
        album_name=data.get("album_name") or "Files",
        skip_uploaded=bool(data.get("skip_uploaded", True)),
        default_archive=bool(data.get("archive", False)),
        default_favorite=bool(data.get("favorite", False)),
        auto_flush=bool(data.get("auto_flush", True)),
        draft_label=data.get("label") or "",
    )
    return jsonify({"success": True, "session": session})


@app.route("/api/ingest/<sid>/file", methods=["POST"])
def ingest_file(sid: str):
    if not auth_manager or not auth_manager.is_authenticated():
        return jsonify({"error": "Аккаунт не подключён"}), 401
    if "file" not in request.files or not request.files["file"].filename:
        return jsonify({"error": "Файл не передан"}), 400
    last_modified = None
    if request.form.get("last_modified"):
        try:
            last_modified = float(request.form.get("last_modified"))
        except ValueError:
            pass
    try:
        res = get_ingest_manager().add_file(
            sid,
            request.files["file"],
            original_name=request.form.get("original_name"),
            album_name=request.form.get("album_name") or "",
            rel_dir=request.form.get("rel_dir") or "",
            archive=_form_bool("archive"),
            favorite=_form_bool("favorite"),
            last_modified=last_modified,
        )
        return jsonify({"success": True, **res})
    except KeyError as exc:
        return jsonify({"error": str(exc)}), 404
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:  # noqa: BLE001
        logger.exception("Ошибка приёма файла в ingest-сессию %s", sid)
        return jsonify({"error": str(exc)}), 500


@app.route("/api/ingest/<sid>/seal", methods=["POST"])
def ingest_seal(sid: str):
    try:
        return jsonify({"success": True, "session": get_ingest_manager().seal_session(sid)})
    except KeyError as exc:
        return jsonify({"error": str(exc)}), 404


@app.route("/api/ingest/<sid>", methods=["GET"])
def ingest_status(sid: str):
    try:
        return jsonify({"success": True, "session": get_ingest_manager().get_session(sid)})
    except KeyError as exc:
        return jsonify({"error": str(exc)}), 404


@app.route("/api/ingest/<sid>/cancel", methods=["POST"])
def ingest_cancel(sid: str):
    try:
        return jsonify({"success": True, "session": get_ingest_manager().cancel_session(sid)})
    except KeyError as exc:
        return jsonify({"error": str(exc)}), 404


# --- Черновики контекстного меню ПКМ ---

@app.route("/api/context/prepare", methods=["POST"])
def context_prepare():
    if not auth_manager or not auth_manager.is_authenticated():
        return jsonify({"error": "Аккаунт не подключён. Войдите через Google в веб-интерфейсе сервера."}), 401
    data = request.get_json(force=True, silent=True) or {}
    raw_paths = data.get("paths") or []
    if not isinstance(raw_paths, list) or not raw_paths:
        return jsonify({"error": "Не переданы пути файлов/папок"}), 400
    clean = []
    for p in raw_paths[:5000]:
        s = str(p or "").strip().strip('"')
        if s and "\x00" not in s:
            clean.append(s)
    try:
        result = get_draft_manager().create(clean)
        return jsonify(result)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:  # noqa: BLE001
        logger.exception("Ошибка подготовки черновика ПКМ")
        return jsonify({"error": str(exc)}), 500


@app.route("/api/context/draft/<did>", methods=["GET"])
def context_draft_get(did: str):
    try:
        return jsonify({"success": True, "draft": get_draft_manager().get_draft(did)})
    except KeyError as exc:
        return jsonify({"error": str(exc), "gone": True}), 404


@app.route("/api/context/draft/<did>/expect", methods=["POST"])
def context_draft_expect(did: str):
    data = request.get_json(force=True, silent=True) or {}
    try:
        get_draft_manager().expect_upload(did, int(data.get("count") or 0))
        return jsonify({"success": True})
    except (KeyError, ValueError) as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/context/draft/<did>/file", methods=["POST"])
def context_draft_file(did: str):
    if "file" not in request.files or not request.files["file"].filename:
        return jsonify({"error": "Файл не передан"}), 400
    last_modified = None
    if request.form.get("last_modified"):
        try:
            last_modified = float(request.form.get("last_modified"))
        except ValueError:
            pass
    try:
        get_draft_manager().add_uploaded_file(
            did, request.files["file"], rel_dir=request.form.get("rel_dir") or "", last_modified=last_modified,
        )
        return jsonify({"success": True})
    except KeyError as exc:
        return jsonify({"error": str(exc), "gone": True}), 404
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/context/draft/<did>/zip", methods=["POST"])
def context_draft_zip(did: str):
    if "file" not in request.files or not request.files["file"].filename:
        return jsonify({"error": "ZIP не передан"}), 400
    try:
        get_draft_manager().add_uploaded_zip(did, request.files["file"])
        return jsonify({"success": True})
    except KeyError as exc:
        return jsonify({"error": str(exc), "gone": True}), 404
    except Exception as exc:  # noqa: BLE001
        logger.warning("Ошибка загрузки ZIP в черновик ПКМ: %s", exc)
        try:
            get_draft_manager().record_upload_error(did, request.files["file"].filename)
        except Exception:  # noqa: BLE001
            pass
        return jsonify({"error": str(exc)}), 400


@app.route("/api/context/draft/<did>/upload-error", methods=["POST"])
def context_draft_upload_error(did: str):
    data = request.get_json(force=True, silent=True) or {}
    try:
        get_draft_manager().record_upload_error(did, data.get("name") or "")
        return jsonify({"success": True})
    except KeyError as exc:
        return jsonify({"error": str(exc)}), 404


@app.route("/api/context/draft/<did>/finalize-upload", methods=["POST"])
def context_draft_finalize_upload(did: str):
    try:
        get_draft_manager().finalize_upload(did)
        return jsonify({"success": True})
    except KeyError as exc:
        return jsonify({"error": str(exc), "gone": True}), 404


@app.route("/api/context/draft/<did>/start", methods=["POST"])
def context_draft_start(did: str):
    if not auth_manager or not auth_manager.is_authenticated():
        return jsonify({"error": "Аккаунт не подключён"}), 401
    data = request.get_json(force=True, silent=True) or {}
    try:
        job = get_draft_manager().start_job(did, data)
        return jsonify({"success": True, "job": job})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except KeyError as exc:
        return jsonify({"error": str(exc), "gone": True}), 404
    except Exception as exc:  # noqa: BLE001
        logger.exception("Ошибка запуска задания из черновика ПКМ")
        return jsonify({"error": str(exc)}), 500


@app.route("/api/context/draft/<did>/cancel", methods=["POST"])
def context_draft_cancel(did: str):
    get_draft_manager().cancel(did)
    return jsonify({"success": True})


# --- Скачивание LAN-клиента для другого ПК в локальной сети ---

LAN_CLIENT_DIR = BASE_DIR / "integrations" / "lan_client"


@app.route("/api/client/pixel_client.py", methods=["GET"])
def download_lan_client_py():
    return send_file(LAN_CLIENT_DIR / "pixel_client.py", mimetype="text/x-python", as_attachment=True, download_name="pixel_client.py")


@app.route("/api/client/context_menu_launcher.py", methods=["GET"])
def download_lan_ctx_launcher_py():
    return send_file(get_sys_integration().launcher_script(), mimetype="text/x-python", as_attachment=True, download_name="context_menu_launcher.py")


@app.route("/api/client/install-client.bat", methods=["GET"])
def download_lan_client_bat():
    server = (request.args.get("server") or request.url_root.rstrip("/")).strip()
    server = "".join(ch for ch in server if ch not in '"&|^<>%\r\n').rstrip("/")
    key = "".join(ch for ch in str(request.args.get("key") or "").strip() if ch.isalnum() or ch in "-_")[:64]
    key_qs = f"?key={key}" if key else ""
    bat = f"""@echo off
chcp 65001 > nul
setlocal
set "SERVER_URL={server}"
set "LAN_KEY={key}"
set "LAN_KEY_QS={key_qs}"
set "APP_DIR=%APPDATA%\\PixelPhotosClient"
if not exist "%APP_DIR%" mkdir "%APP_DIR%"
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "Invoke-WebRequest -Uri '%SERVER_URL%/api/client/pixel_client.py%LAN_KEY_QS%' -OutFile '%APP_DIR%\\pixel_client.py' -UseBasicParsing"
if errorlevel 1 (
    echo Failed to download pixel_client.py from %SERVER_URL%.
    pause
    exit /b 1
)
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "Invoke-WebRequest -Uri '%SERVER_URL%/api/client/context_menu_launcher.py%LAN_KEY_QS%' -OutFile '%APP_DIR%\\context_menu_launcher.py' -UseBasicParsing"
set "PYCMD=python"
where python.exe >nul 2>nul
if errorlevel 1 set "PYCMD=py"
"%PYCMD%" "%APP_DIR%\\pixel_client.py" install --server "%SERVER_URL%" --lan-key "%LAN_KEY%"
if errorlevel 1 (
    echo Installation stopped. Check the message above.
    pause
    exit /b 1
)
echo.
echo Pixel Photos LAN Client installed!
echo Right-click any file/folder and choose "Pixel Photos" to open the upload dialog.
echo To watch a folder automatically in background, run:
echo   "%PYCMD%" "%APP_DIR%\\pixel_client.py" install --server "%SERVER_URL%" --watch-folder "D:\\FolderToWatch"
echo.
pause
"""
    bat = bat.replace("\n", "\r\n")
    return Response(bat, mimetype="application/x-bat", headers={"Content-Disposition": "attachment; filename=PixelPhotos-LAN-Client-Install.bat"})


# --- Горячие папки на сервере (авто-загрузка любых папок) ---

@app.route("/api/hot-folders", methods=["GET", "POST"])
def hot_folders_list_or_create():
    mgr = get_hot_folders_manager()
    if request.method == "GET":
        return jsonify({"success": True, "hot_folders": mgr.get_status(), "active_jobs": _has_active_jobs()})
    data = request.get_json(force=True, silent=True) or {}
    if isinstance(data.get("rule"), dict):
        data = data["rule"]
    try:
        rule = mgr.add_rule(data)
        return jsonify({"success": True, "rule": rule, "hot_folders": mgr.get_status()})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:  # noqa: BLE001
        logger.exception("Ошибка создания правила горячей папки")
        return jsonify({"error": str(exc)}), 500


@app.route("/api/hot-folders/scan-now", methods=["POST"])
def hot_folders_scan_now():
    mgr = get_hot_folders_manager()
    try:
        queued = mgr.scan_once()
        return jsonify({"success": True, "queued": queued, "hot_folders": mgr.get_status()})
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 500


@app.route("/api/hot-folders/<rid>/update", methods=["POST"])
def hot_folders_update(rid: str):
    data = request.get_json(force=True, silent=True) or {}
    try:
        rule = get_hot_folders_manager().update_rule(rid, data)
        return jsonify({"success": True, "rule": rule, "hot_folders": get_hot_folders_manager().get_status()})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except KeyError as exc:
        return jsonify({"error": str(exc)}), 404


@app.route("/api/hot-folders/<rid>/enabled", methods=["POST"])
def hot_folders_enabled(rid: str):
    data = request.get_json(force=True, silent=True) or {}
    try:
        rule = get_hot_folders_manager().set_rule_enabled(rid, bool(data.get("enabled", True)))
        return jsonify({"success": True, "rule": rule, "hot_folders": get_hot_folders_manager().get_status()})
    except KeyError as exc:
        return jsonify({"error": str(exc)}), 404


@app.route("/api/hot-folders/<rid>/delete", methods=["POST"])
def hot_folders_delete(rid: str):
    ok = get_hot_folders_manager().delete_rule(rid)
    return jsonify({"success": True, "deleted": ok, "hot_folders": get_hot_folders_manager().get_status()})


@app.route("/api/hot-folders/<rid>/scan-existing", methods=["POST"])
def hot_folders_scan_existing(rid: str):
    try:
        res = get_hot_folders_manager().scan_existing(rid)
        return jsonify({"success": True, **res, "hot_folders": get_hot_folders_manager().get_status()})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except KeyError as exc:
        return jsonify({"error": str(exc)}), 404


@app.route("/api/system/shutdown", methods=["POST"])
def system_shutdown():
    """Мягкая остановка сервера (только с локального 127.0.0.1) — используется треем при перехвате и обновлении."""
    remote = (request.remote_addr or "").split("%")[0]
    if remote not in ("127.0.0.1", "::1", "localhost"):
        return jsonify({"error": "Остановка сервера разрешена только локально с этого ПК"}), 403
    data = request.get_json(force=True, silent=True) or {}
    if _has_active_jobs() and not data.get("force"):
        return jsonify({"error": "Идёт загрузка файлов — остановка отклонена (используйте force только при крайней необходимости)", "code": "jobs_running"}), 409

    def _bye():
        time.sleep(0.7)
        os._exit(0)

    threading.Thread(target=_bye, name="shutdown-exit", daemon=True).start()
    return jsonify({"success": True, "message": "Сервер завершается"})


def _acquire_single_instance_lock():
    """Файловый лок на весь срок жизни процесса: гарантирует ровно один сервер app.py.

    На Windows SO_REUSEADDR в Werkzeug позволяет двум процессам сесть на один порт —
    лок исключает это на уровне процессов, а запись server.pid делается только держателем лока.
    """
    lock_file = open(DATA_DIR / "server.lock", "a+b")
    lock_file.seek(0)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return lock_file
    except OSError:
        try:
            lock_file.close()
        except OSError:
            pass
        return None


if __name__ == "__main__":
    logger.info("=" * 60)
    logger.info("Pixel Photos (PC, Pixel XL mode) - запуск")
    logger.info("=" * 60)

    # Проверка уже отвечающего сервера до инициализации SQLite/потоков
    port = int(os.environ.get("GP_PORT", str(APP_PORT)))
    try:
        import urllib.request
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/update/ping", timeout=1.2) as resp:
            if resp.status == 200:
                logger.info("Сервер уже запущен на порту %s — второй экземпляр не нужен, выход.", port)
                raise SystemExit(0)
    except SystemExit:
        raise
    except Exception:
        pass  # Сервер не отвечает — можно стартовать

    lock_handle = _acquire_single_instance_lock()
    if lock_handle is None:
        logger.warning("Другой экземпляр app.py уже держит server.lock — выход без записи server.pid.")
        raise SystemExit(0)

    if not init_services():
        raise SystemExit("Не удалось инициализировать сервисы")
    pid_path = DATA_DIR / "server.pid"
    try:
        pid_path.write_text(str(os.getpid()), encoding="ascii")
    except OSError:
        pass
    debug = os.environ.get("GP_DEBUG", "0") == "1"
    app_settings = _get_cached_app_settings()
    default_host = "0.0.0.0" if app_settings.get("lan_access") else "127.0.0.1"
    host = os.environ.get("GP_HOST") or default_host

    # На Windows запрещаем SO_REUSEADDR, чтобы два сервера физически не смогли разделить порт
    if os.name == "nt":
        try:
            from werkzeug.serving import WSGIServer
            WSGIServer.allow_reuse_address = False
        except Exception:  # noqa: BLE001
            pass

    logger.info("Откройте http://localhost:%s (bind %s)", port, host)
    try:
        app.run(debug=debug, host=host, port=port, threaded=True, use_reloader=False)
    finally:
        try:
            if pid_path.exists() and pid_path.read_text(encoding="ascii").strip() == str(os.getpid()):
                pid_path.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass
        try:
            lock_handle.close()
        except Exception:  # noqa: BLE001
            pass
