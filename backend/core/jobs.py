"""
Фоновая очередь загрузки (многопоточная), сканер папок, журнал загрузок (SQLite)
и создание альбомов Google Photos по папкам.
"""

import logging
import os
import queue
import shutil
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional

from ..utils.file_utils import IMAGE_EXTENSIONS, VIDEO_EXTENSIONS

logger = logging.getLogger(__name__)


def scan_media_paths(root_path: str, recursive: bool = True, media_type: str = "all") -> List[str]:
    """Возвращает отсортированный список поддерживаемых медиафайлов.

    media_type: 'all' | 'image' | 'video'.
    """
    if not os.path.exists(root_path):
        raise FileNotFoundError(f"Путь не найден: {root_path}")
    root_path = os.path.abspath(root_path)

    def accept(path: str) -> bool:
        extension = os.path.splitext(path)[1].lower()
        if extension in IMAGE_EXTENSIONS:
            return media_type in ("all", "image")
        if extension in VIDEO_EXTENSIONS:
            return media_type in ("all", "video")
        return False

    if os.path.isfile(root_path):
        return [root_path] if accept(root_path) else []

    found: List[str] = []
    if recursive:
        for current, dirs, files in os.walk(root_path):
            dirs.sort()
            for name in sorted(files):
                full_path = os.path.join(current, name)
                if accept(full_path):
                    found.append(full_path)
    else:
        for name in sorted(os.listdir(root_path)):
            full_path = os.path.join(root_path, name)
            if os.path.isfile(full_path) and accept(full_path):
                found.append(full_path)
    return found


class Ledger:
    """Журнал загрузок и альбомов (SQLite)."""

    def __init__(self, db_path: str):
        self.db_path = db_path
        os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS uploads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                path TEXT NOT NULL,
                name TEXT,
                size INTEGER,
                mtime REAL,
                status TEXT NOT NULL,
                file_id_hex TEXT,
                error TEXT,
                uploaded_at REAL
            )
            """
        )
        columns = {row[1] for row in self._conn.execute("PRAGMA table_info(uploads)")}
        if "archived" not in columns:
            self._conn.execute("ALTER TABLE uploads ADD COLUMN archived INTEGER DEFAULT 0")
        if "favorite" not in columns:
            self._conn.execute("ALTER TABLE uploads ADD COLUMN favorite INTEGER DEFAULT 0")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS albums (
                directory TEXT PRIMARY KEY,
                album_name TEXT,
                album_key TEXT,
                updated_at REAL
            )
            """
        )
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001
                pass

    def was_uploaded(self, path: str, size: int, mtime: float) -> bool:
        return self.get_uploaded(path, size, mtime) is not None

    def get_uploaded(self, path: str, size: int, mtime: float) -> Optional[str]:
        """Возвращает media_key ранее загруженного файла или None."""
        with self._lock:
            row = self._conn.execute(
                "SELECT file_id_hex FROM uploads WHERE path=? AND size=? AND mtime=? AND status='success' "
                "ORDER BY id DESC LIMIT 1",
                (os.path.abspath(path), int(size), float(mtime)),
            ).fetchone()
            return row[0] if row else None

    def record(self, path: str, result: Dict[str, Any], size: int, mtime: float) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO uploads(path, name, size, mtime, status, file_id_hex, error, uploaded_at, archived, favorite) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    os.path.abspath(path),
                    result.get("file_name") or os.path.basename(path),
                    int(size),
                    float(mtime),
                    "success" if result.get("success") else "error",
                    result.get("file_id_hex") or result.get("media_key"),
                    result.get("error"),
                    time.time(),
                    1 if result.get("archived") else 0,
                    1 if result.get("favorited") else 0,
                ),
            )
            self._conn.commit()

    def recent(self, limit: int = 100) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT path, name, size, status, file_id_hex, error, uploaded_at, archived, favorite "
                "FROM uploads ORDER BY id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [
            {
                "path": row[0], "name": row[1], "size": row[2], "status": row[3],
                "file_id_hex": row[4], "error": row[5], "uploaded_at": row[6],
                "archived": bool(row[7]), "favorite": bool(row[8]),
            }
            for row in rows
        ]

    def get_album(self, directory: str) -> Optional[str]:
        with self._lock:
            row = self._conn.execute(
                "SELECT album_key FROM albums WHERE directory=?", (directory,)
            ).fetchone()
            return row[0] if row else None

    def save_album(self, directory: str, album_name: str, album_key: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO albums(directory, album_name, album_key, updated_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(directory) DO UPDATE SET album_name=excluded.album_name, "
                "album_key=excluded.album_key, updated_at=excluded.updated_at",
                (directory, album_name, album_key, time.time()),
            )
            self._conn.commit()

    def stats(self) -> Dict[str, int]:
        """Статистика по последнему результату каждого файла (повторы не задваивают счётчики)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT "
                "SUM(CASE WHEN status='success' THEN 1 ELSE 0 END), "
                "SUM(CASE WHEN status='error' THEN 1 ELSE 0 END), "
                "COALESCE(SUM(CASE WHEN status='success' THEN size ELSE 0 END), 0) "
                "FROM uploads u WHERE u.id = ("
                "  SELECT MAX(id) FROM uploads u2 WHERE u2.path = u.path AND u2.size = u.size AND u2.mtime = u.mtime"
                ")"
            ).fetchone()
        return {"success": row[0] or 0, "errors": row[1] or 0, "bytes_uploaded": row[2] or 0}


class JobManager:
    """Очередь фоновых заданий загрузки (одно задание за раз, внутри — пул потоков)."""

    def __init__(self, uploader, ledger: Ledger, max_history: int = 50):
        self.uploader = uploader
        self.ledger = ledger
        self.max_history = max_history
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._order: List[str] = []
        self._lock = threading.Lock()
        self._queue: "queue.Queue[str]" = queue.Queue()
        self._worker = threading.Thread(target=self._worker_loop, name="upload-worker", daemon=True)
        self._worker.start()

    def start_job(
        self,
        file_paths: List[str],
        folder_name: str = "Pictures",
        skip_uploaded: bool = True,
        workers: int = 3,
        album_mode: str = "per_folder",
        album_name: Optional[str] = None,
        root_dir: Optional[str] = None,
        root_name: Optional[str] = None,
        archive: bool = False,
        favorite: bool = False,
        cleanup_dir: Optional[str] = None,
        album_key_namespace: Optional[str] = None,
        item_flags: Optional[Dict[str, Any]] = None,
        cleanup_dirs: Optional[list] = None,
    ) -> Dict[str, Any]:
        workers = max(1, min(8, int(workers or 3)))
        if album_mode not in ("per_folder", "single", "none"):
            album_mode = "per_folder"
        job_id = uuid.uuid4().hex[:12]
        job = {
            "id": job_id,
            "status": "queued",
            "phase": "queued",  # queued | uploading | albums | done
            "folder": folder_name or "Pictures",
            "total": len(file_paths),
            "done": 0,
            "success": 0,
            "failed": 0,
            "skipped": 0,
            "current": None,
            "current_files": {},
            "results": [],
            "albums": [],
            "error": None,
            "workers": workers,
            "album_mode": album_mode,
            "album_name": album_name,
            "archive": bool(archive),
            "favorite": bool(favorite),
            "created_at": time.time(),
            "started_at": None,
            "finished_at": None,
            "cancel_requested": False,
            "_paths": list(file_paths),
            "_options": {
                "folder_name": folder_name or "Pictures",
                "skip_uploaded": bool(skip_uploaded),
                "album_mode": album_mode,
                "album_name": album_name,
                "root_dir": root_dir,
                "root_name": root_name,
                "archive": bool(archive),
                "favorite": bool(favorite),
                "cleanup_dir": cleanup_dir,
                "cleanup_dirs": [str(d) for d in (cleanup_dirs or []) if d],
                "album_key_namespace": album_key_namespace,
                "item_flags": {
                    os.path.abspath(k): {
                        "favorite": bool(v.get("favorite")),
                        "archive": bool(v.get("archive")),
                        "album_name": (v.get("album_name") or "").strip(),
                    }
                    for k, v in (item_flags or {}).items()
                    if isinstance(v, dict)
                },
            },
        }
        with self._lock:
            self._jobs[job_id] = job
            self._order.append(job_id)
            while len(self._order) > self.max_history:
                old_id = self._order.pop(0)
                self._jobs.pop(old_id, None)
        self._queue.put(job_id)
        return self._public(job)

    def _public(self, job: Dict[str, Any]) -> Dict[str, Any]:
        result = {key: value for key, value in job.items() if not key.startswith("_")}
        result["current_files"] = [
            {k: v for k, v in item.items() if not k.startswith("_")}
            for item in (job.get("current_files") or {}).values()
        ]
        return result

    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            job = self._jobs.get(job_id)
            return self._public(job) if job else None

    def list_jobs(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [self._public(self._jobs[job_id]) for job_id in reversed(self._order) if job_id in self._jobs]

    def cancel_job(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job["status"] in ("done", "error", "cancelled"):
                return False
            job["cancel_requested"] = True
            if job["status"] == "queued":
                job["status"] = "cancelled"
                job["phase"] = "done"
                job["finished_at"] = time.time()
            return True

    def _worker_loop(self) -> None:
        while True:
            job_id = self._queue.get()
            try:
                self._run_job(job_id)
            except Exception:  # noqa: BLE001
                logger.exception("Ошибка воркера заданий")
                with self._lock:
                    job = self._jobs.get(job_id)
                    if job:
                        job["status"] = "error"
                        job["error"] = "Внутренняя ошибка задания"
                        job["finished_at"] = time.time()
            finally:
                self._queue.task_done()

    # ------------------------------------------------------------------
    # Обработка одного файла (в потоке пула)
    # ------------------------------------------------------------------

    def _process_path(self, path: str, options: Dict[str, Any], job_id: Optional[str] = None) -> Dict[str, Any]:
        try:
            stat = os.stat(path)
        except OSError as exc:
            return {"success": False, "file_name": os.path.basename(path), "error": str(exc), "path": path}

        flags_map = options.get("item_flags") or {}
        item_flag = flags_map.get(os.path.abspath(path))
        album_override = (item_flag.get("album_name") or "") if item_flag else ""

        if options["skip_uploaded"]:
            existing_key = self.ledger.get_uploaded(path, stat.st_size, stat.st_mtime)
            if existing_key:
                skipped_res = {
                    "success": True,
                    "skipped": True,
                    "file_name": os.path.basename(path),
                    "path": path,
                    "media_key": existing_key,
                    "file_id_hex": existing_key,
                    "file_size": stat.st_size,
                }
                if album_override:
                    skipped_res["album_override"] = album_override
                return skipped_res

        archive_flag = item_flag["archive"] if item_flag is not None else options["archive"]
        favorite_flag = item_flag["favorite"] if item_flag is not None else options["favorite"]
        def on_progress(event: Dict[str, Any]) -> None:
            if not job_id:
                return
            phase = str(event.get("phase") or "")
            now = time.time()
            try:
                key = os.path.abspath(str(event.get("path") or path))
                completed = int(event.get("bytes_completed") or 0)
                total = int(event.get("bytes_total") or 0)
            except Exception:  # noqa: BLE001
                return
            with self._lock:
                job = self._jobs.get(job_id)
                if not job:
                    return
                cf = job.setdefault("current_files", {})
                prev = cf.get(key) or {}
                if phase == "uploading" and prev.get("phase") == "uploading" and now - prev.get("_ts", 0) < 0.2 and completed < total:
                    return
                cf[key] = {
                    "name": event.get("filename") or os.path.basename(key),
                    "phase": phase,
                    "completed": completed,
                    "total": total,
                    "_ts": now,
                }

        result = self.uploader.upload_media(
            path,
            folder_name=options["folder_name"],
            archive=archive_flag,
            favorite=favorite_flag,
            progress_callback=on_progress,
        )
        if item_flag is not None and item_flag.get("album_name"):
            result["album_override"] = item_flag["album_name"]
        result.setdefault("path", path)
        try:
            self.ledger.record(path, result, stat.st_size, stat.st_mtime)
        except Exception:  # noqa: BLE001
            logger.exception("Не удалось записать результат в журнал: %s", path)
        return result

    # ------------------------------------------------------------------
    # Основной цикл задания
    # ------------------------------------------------------------------

    def _run_job(self, job_id: str) -> None:
        """Обёртка: после завершения задания удаляет временную папку (например, распакованный ZIP)."""
        try:
            self._run_job_inner(job_id)
        finally:
            with self._lock:
                job = self._jobs.get(job_id)
                opts = job["_options"] if job else {}
            if opts.get("cleanup_dir"):
                shutil.rmtree(opts["cleanup_dir"], ignore_errors=True)
                logger.info("Временная папка задания удалена: %s", opts["cleanup_dir"])
            for d in opts.get("cleanup_dirs") or []:
                shutil.rmtree(d, ignore_errors=True)
                logger.info("Временная папка задания удалена: %s", d)

    def _run_job_inner(self, job_id: str) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job.get("cancel_requested"):
                return
            job["status"] = "running"
            job["phase"] = "uploading"
            job["started_at"] = time.time()
            paths = list(job["_paths"])
            options = dict(job["_options"])
            workers = job["workers"]

        logger.info(
            "Задание %s: старт, файлов=%s, потоков=%s, альбомы=%s, архив=%s, избранное=%s",
            job_id, len(paths), workers, options["album_mode"], options["archive"], options["favorite"],
        )

        executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="upload")
        futures = {executor.submit(self._process_path, path, options, job_id): path for path in paths}
        cancelled = False
        try:
            for future in as_completed(futures):
                with self._lock:
                    job = self._jobs.get(job_id)
                    if not job:
                        cancelled = True
                        break
                    if job.get("cancel_requested"):
                        cancelled = True
                        for pending in futures:
                            pending.cancel()
                        break

                try:
                    result = future.result()
                except Exception as exc:  # noqa: BLE001
                    path = futures[future]
                    result = {"success": False, "file_name": os.path.basename(path), "error": str(exc), "path": path}

                with self._lock:
                    job = self._jobs.get(job_id)
                    if not job:
                        continue
                    job["done"] += 1
                    if result.get("skipped"):
                        job["skipped"] += 1
                        job["success"] += 1
                    elif result.get("success"):
                        job["success"] += 1
                    else:
                        job["failed"] += 1
                    job["current"] = None
                    job.setdefault("current_files", {}).pop(os.path.abspath(futures[future]), None)
                    job["results"].append({
                        "path": result.get("path") or futures[future],
                        "file_name": result.get("file_name") or os.path.basename(futures[future]),
                        "success": bool(result.get("success")),
                        "skipped": bool(result.get("skipped")),
                        "error": result.get("error"),
                        "media_key": result.get("media_key") or result.get("file_id_hex"),
                        "album_override": result.get("album_override"),
                        "archived": bool(result.get("archived")),
                        "favorited": bool(result.get("favorited")),
                        "warnings": result.get("warnings") or [],
                    })
                    if len(job["results"]) > 500:
                        job["results"] = job["results"][-500:]
        finally:
            executor.shutdown(wait=True, cancel_futures=True)

        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            if cancelled or job.get("cancel_requested"):
                job["status"] = "cancelled"
                job["phase"] = "done"
                job["current"] = None
                job["finished_at"] = time.time()
                logger.info("Задание %s отменено", job_id)
                return
            job["phase"] = "albums" if options["album_mode"] != "none" else "done"
            job["current"] = "Создаю альбомы..." if options["album_mode"] != "none" else None

        if options["album_mode"] != "none":
            try:
                self._create_albums(job_id, options)
            except Exception:  # noqa: BLE001
                logger.exception("Ошибка создания альбомов для задания %s", job_id)

        with self._lock:
            job = self._jobs.get(job_id)
            if job:
                job["status"] = "done"
                job["phase"] = "done"
                job["current"] = None
                job["finished_at"] = time.time()
        logger.info("Задание %s завершено", job_id)

    # ------------------------------------------------------------------
    # Альбомы
    # ------------------------------------------------------------------

    def _create_albums(self, job_id: str, options: Dict[str, Any]) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            results = list(job["results"])
            mode = options["album_mode"]

        successful = [r for r in results if r.get("success") and r.get("media_key")]
        if not successful:
            return

        groups: Dict[str, Dict[str, Any]] = {}
        if mode == "single":
            name = (options.get("album_name") or options.get("root_name") or options.get("folder_name") or "Album").strip() or "Album"
            key = "single:" + name.lower()
            groups[key] = {"directory": key, "name": name, "keys": [], "new_keys": []}
            for item in successful:
                groups[key]["keys"].append(item["media_key"])
                if not item.get("skipped"):
                    groups[key]["new_keys"].append(item["media_key"])
        else:  # per_folder
            root_dir_norm = os.path.normpath(options["root_dir"]) if options.get("root_dir") else None
            namespace = options.get("album_key_namespace")
            for item in successful:
                override_name = (item.get("album_override") or "").strip()
                if override_name:
                    name = override_name
                    directory_key = "album:" + override_name.lower()
                else:
                    path = item.get("path") or ""
                    directory_abs = os.path.normpath(os.path.dirname(os.path.abspath(path))) if path else (root_dir_norm or "")
                    if root_dir_norm and directory_abs == root_dir_norm:
                        name = options.get("root_name") or "Album"
                    else:
                        name = os.path.basename(directory_abs.rstrip("\\/")) or options.get("root_name") or "Album"
                    if namespace:
                        if root_dir_norm:
                            rel = os.path.relpath(directory_abs, root_dir_norm)
                            directory_key = namespace + (":root" if rel == "." else ":sub:" + rel.replace("\\", "/").lower())
                        else:
                            directory_key = namespace + ":" + directory_abs.lower()
                    else:
                        directory_key = directory_abs

                group = groups.setdefault(directory_key, {"directory": directory_key, "name": name, "keys": [], "new_keys": []})
                group["keys"].append(item["media_key"])
                if not item.get("skipped"):
                    group["new_keys"].append(item["media_key"])

        for directory, group in groups.items():
            with self._lock:
                job = self._jobs.get(job_id)
                if not job or job.get("cancel_requested"):
                    return
            existing_key = self.ledger.get_album(directory)
            # Если альбом уже есть — добавляем только новые файлы (пропущенные уже в нём).
            # Если альбома ещё нет — создаём сразу со всеми файлами, включая ранее загруженные.
            keys_to_add = group["new_keys"] if existing_key else group["keys"]
            if existing_key and not keys_to_add:
                record = {
                    "directory": directory,
                    "name": group["name"],
                    "album_key": existing_key,
                    "created": False,
                    "added": 0,
                    "up_to_date": True,
                    "error": None,
                }
                with self._lock:
                    job = self._jobs.get(job_id)
                    if job:
                        job["albums"].append(record)
                continue
            try:
                info = self.uploader.add_media_to_album_group(
                    group["name"], keys_to_add, existing_album_key=existing_key,
                    fallback_media_keys=group["keys"],
                )
                self.ledger.save_album(directory, group["name"], info["album_key"])
                record = {
                    "directory": directory,
                    "name": group["name"],
                    "album_key": info["album_key"],
                    "created": bool(info.get("created")),
                    "added": int(info.get("added") or 0),
                    "up_to_date": False,
                    "error": None,
                }
            except Exception as exc:  # noqa: BLE001
                logger.exception("Не удалось создать/дополнить альбом «%s»", group["name"])
                record = {
                    "directory": directory,
                    "name": group["name"],
                    "album_key": existing_key,
                    "created": False,
                    "added": 0,
                    "up_to_date": False,
                    "error": str(exc),
                }
            with self._lock:
                job = self._jobs.get(job_id)
                if job:
                    job["albums"].append(record)
