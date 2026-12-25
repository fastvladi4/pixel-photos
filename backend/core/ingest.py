"""
Потоковый приём файлов от браузера или LAN-клиентов с постановкой в очередь JobManager.

Зачем: синхронный /api/upload заставляет клиента ждать, пока сервер зальёт файл в Google,
поэтому сеть LAN идёт «пилами» (пачка на 500 Мбит/с → простой → заливка в Google ~100 Мбит/с).
Здесь клиент быстро передаёт файлы на диск сервера (несколько потоков) и сразу получает ответ,
а сервер порциями ставит их в фоновые задания JobManager. LAN и WAN работают параллельно.
"""

import os
import shutil
import tempfile
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

TERMINAL_STATUSES = ("done", "error", "cancelled")


def _safe_name(filename: str) -> str:
    name = os.path.basename(str(filename or "").replace("\\", "/"))
    name = name.replace("\x00", "").strip()
    if not name or name in (".", ".."):
        raise ValueError("Некорректное имя файла")
    return name[:200]


class IngestManager:
    """Хранит активные сессии приёма файлов и агрегирует прогресс их заданий."""

    def __init__(
        self,
        jobs,
        is_media_fn,
        chunk_max_files: int = 20,
        chunk_max_bytes: int = 256 * 1024 * 1024,
        ttl_seconds: int = 6 * 3600,
    ):
        self.jobs = jobs
        self.is_media_fn = is_media_fn
        self.chunk_max_files = max(1, int(chunk_max_files))
        self.chunk_max_bytes = max(1024 * 1024, int(chunk_max_bytes))
        self.ttl_seconds = int(ttl_seconds)
        self._sessions: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.RLock()

    def create_session(
        self,
        expected_total: Optional[int] = None,
        workers: int = 3,
        album_mode: str = "per_folder",
        album_name: str = "Files",
        skip_uploaded: bool = True,
        default_archive: bool = False,
        default_favorite: bool = False,
        auto_flush: bool = True,
        draft_label: str = "",
    ) -> Dict[str, Any]:
        sid = uuid.uuid4().hex[:12]
        base_dir = tempfile.mkdtemp(prefix=f"gp_ingest_{sid[:6]}_")
        if album_mode not in ("per_folder", "single", "none"):
            album_mode = "per_folder"
        with self._lock:
            self._gc_locked()
            session = {
                "id": sid,
                "dir": base_dir,
                "expected_total": max(0, int(expected_total)) if expected_total else None,
                "workers": max(1, min(8, int(workers or 3))),
                "album_mode": album_mode,
                "album_name": (album_name or "Files").strip() or "Files",
                "skip_uploaded": bool(skip_uploaded),
                "default_archive": bool(default_archive),
                "default_favorite": bool(default_favorite),
                "auto_flush": bool(auto_flush),
                "draft_label": draft_label,
                "sealed": False,
                "cancelled": False,
                "error": None,
                "created_at": time.time(),
                "updated_at": time.time(),
                "received": 0,
                "received_bytes": 0,
                "job_ids": [],
                # Текущий незаполненный чанк (открытый для записи)
                "open_dir": self._make_chunk_dir(base_dir, 1),
                "open_index": 1,
                "open_items": [],
                "open_bytes": 0,
                "open_counter": 0,
            }
            self._sessions[sid] = session
            return self._public_locked(session)

    def _make_chunk_dir(self, base_dir: str, index: int) -> str:
        path = os.path.join(base_dir, f"c_{index:05d}")
        os.makedirs(path, exist_ok=True)
        return path

    def _get_locked(self, sid: str) -> Dict[str, Any]:
        session = self._sessions.get(sid)
        if not session:
            raise KeyError(f"Сессия приёма не найдена: {sid}")
        return session

    def add_file(
        self,
        sid: str,
        file_storage,
        original_name: Optional[str] = None,
        album_name: str = "",
        rel_dir: str = "",
        archive: Optional[bool] = None,
        favorite: Optional[bool] = None,
        last_modified: Optional[float] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            session = self._get_locked(sid)
            if session["sealed"] or session["cancelled"]:
                raise ValueError("Сессия приёма уже закрыта")

            name = _safe_name(original_name or file_storage.filename)
            if not self.is_media_fn(name):
                raise ValueError(f"Неподдерживаемый тип файла: {name}")

            session["open_counter"] += 1
            file_dir = os.path.join(session["open_dir"], f"f_{session['open_counter']:06d}")
            os.makedirs(file_dir, exist_ok=True)
            target = os.path.join(file_dir, name)
            # Пишем во временный файл внутри папки и переименовываем — недописанный файл не попадёт в чанк
            tmp_target = os.path.join(file_dir, ".part")
            file_storage.save(tmp_target)
            os.replace(tmp_target, target)

            try:
                size = os.path.getsize(target)
            except OSError:
                size = 0
            if size <= 0:
                shutil.rmtree(file_dir, ignore_errors=True)
                raise ValueError(f"Файл пустой (0 байт): {name}")

            if last_modified:
                try:
                    ts = float(last_modified)
                    if ts > 10_000_000_000:  # миллисекунды JS -> секунды
                        ts = ts / 1000.0
                    if ts > 0:
                        os.utime(target, (ts, ts))
                except (TypeError, ValueError, OSError):
                    pass

            # Имя альбома: явное > имя исходной папки (rel_dir) > имя сессии
            clean_album = (album_name or "").strip()
            if not clean_album and rel_dir:
                parts = [p for p in str(rel_dir).replace("\\", "/").split("/") if p and p not in (".", "..")]
                if parts:
                    clean_album = parts[-1]
            if not clean_album:
                clean_album = session["album_name"]

            item_flags = {
                "archive": session["default_archive"] if archive is None else bool(archive),
                "favorite": session["default_favorite"] if favorite is None else bool(favorite),
                "album_name": "" if session["album_mode"] == "none" else clean_album,
            }
            session["open_items"].append({"path": target, "flags": item_flags})
            session["open_bytes"] += size
            session["received"] += 1
            session["received_bytes"] += size
            session["updated_at"] = time.time()

            if session["auto_flush"] and (
                len(session["open_items"]) >= self.chunk_max_files
                or session["open_bytes"] >= self.chunk_max_bytes
            ):
                self._flush_open_locked(session)

            return {
                "received": session["received"],
                "received_bytes": session["received_bytes"],
                "queued_files": len(session["open_items"]),
            }

    def _flush_open_locked(self, session: Dict[str, Any]) -> None:
        items = session["open_items"]
        if not items:
            return
        paths = [it["path"] for it in items]
        item_flags = {os.path.abspath(it["path"]): it["flags"] for it in items}
        job = self.jobs.start_job(
            paths,
            folder_name="Pictures",
            skip_uploaded=session["skip_uploaded"],
            workers=session["workers"],
            album_mode=session["album_mode"],
            album_name=session["album_name"],
            root_dir=os.path.abspath(session["open_dir"]),
            root_name=session["album_name"],
            archive=session["default_archive"],
            favorite=session["default_favorite"],
            item_flags=item_flags,
            cleanup_dirs=[session["open_dir"]],
        )
        session["job_ids"].append(job["id"])
        session["open_index"] += 1
        session["open_dir"] = self._make_chunk_dir(session["dir"], session["open_index"])
        session["open_items"] = []
        session["open_bytes"] = 0
        session["updated_at"] = time.time()

    def seal_session(self, sid: str) -> Dict[str, Any]:
        with self._lock:
            session = self._get_locked(sid)
            if not session["sealed"] and not session["cancelled"]:
                self._flush_open_locked(session)
                session["sealed"] = True
                # Удаляем пустой последний чанк (если файлы не остались)
                if not session["open_items"]:
                    shutil.rmtree(session["open_dir"], ignore_errors=True)
                session["updated_at"] = time.time()
            return self._public_locked(session)

    def cancel_session(self, sid: str) -> Dict[str, Any]:
        with self._lock:
            session = self._get_locked(sid)
            session["cancelled"] = True
            session["sealed"] = True
            job_ids = list(session["job_ids"])
            pending_dirs = [session["open_dir"]] if session["open_items"] else []
            session["open_items"] = []
        for jid in job_ids:
            try:
                self.jobs.cancel_job(jid)
            except Exception:  # noqa: BLE001
                pass
        for d in pending_dirs:
            shutil.rmtree(d, ignore_errors=True)
        with self._lock:
            return self._public_locked(self._get_locked(sid))

    def get_session(self, sid: str) -> Dict[str, Any]:
        with self._lock:
            return self._public_locked(self._get_locked(sid))

    def close_for_external_job(self, sid: str) -> Dict[str, Any]:
        """Закрывает staging-сессию и отдаёт её накопленные файлы внешнему заданию.

        Вызывающий обязан передать пути в JobManager с cleanup_dirs=[возвращённый dir],
        чтобы JobManager сам удалил временную папку после завершения загрузки.
        """
        with self._lock:
            session = self._get_locked(sid)
            if session["sealed"] or session["cancelled"]:
                raise ValueError("Сессия уже закрыта")
            items = list(session["open_items"])
            session["open_items"] = []
            session["sealed"] = True
            session["updated_at"] = time.time()
            root_dir = session["dir"]
            # Удаляем пустую папку последнего чанка сразу
            shutil.rmtree(session["open_dir"], ignore_errors=True)
            return {
                "dir": root_dir,
                "items": items,
                "options": {
                    "workers": session["workers"],
                    "album_mode": session["album_mode"],
                    "album_name": session["album_name"],
                    "skip_uploaded": session["skip_uploaded"],
                    "archive": session["default_archive"],
                    "favorite": session["default_favorite"],
                },
            }

    def get_staged_items(self, sid: str) -> Dict[str, Any]:
        with self._lock:
            session = self._get_locked(sid)
            return {
                "dir": session["dir"],
                "sealed": session["sealed"],
                "items": [dict(it) for it in session["open_items"]],
                "options": {
                    "workers": session["workers"],
                    "album_mode": session["album_mode"],
                    "album_name": session["album_name"],
                    "skip_uploaded": session["skip_uploaded"],
                    "archive": session["default_archive"],
                    "favorite": session["default_favorite"],
                },
            }

    def _public_locked(self, session: Dict[str, Any]) -> Dict[str, Any]:
        if session["sealed"] and session["job_ids"]:
            all_done = True
            for jid in session["job_ids"]:
                j = self.jobs.get_job(jid)
                if j and j.get("status") not in TERMINAL_STATUSES:
                    all_done = False
                    break
            if all_done and not session.get("cleaned"):
                shutil.rmtree(session["dir"], ignore_errors=True)
                session["cleaned"] = True

        jobs_data = []
        for jid in session["job_ids"]:
            j = self.jobs.get_job(jid)
            if j:
                jobs_data.append(j)

        done = sum(j.get("done", 0) for j in jobs_data)
        success = sum(j.get("success", 0) for j in jobs_data)
        failed = sum(j.get("failed", 0) for j in jobs_data)
        skipped = sum(j.get("skipped", 0) for j in jobs_data)
        dispatched = sum(j.get("total", 0) for j in jobs_data)
        open_count = len(session["open_items"])

        total = session["expected_total"] or (dispatched + open_count)
        total = max(total, dispatched + open_count)

        if session["cancelled"]:
            status = "cancelled"
            phase = "done"
        elif not session["sealed"]:
            status = "running"
            phase = "receiving"
        elif not jobs_data or all(j.get("status") in TERMINAL_STATUSES for j in jobs_data):
            status = "done"
            phase = "done"
        else:
            status = "running"
            phases = {j.get("phase") for j in jobs_data if j.get("status") not in TERMINAL_STATUSES}
            phase = "albums" if (phases and phases <= {"albums", "done"}) else "uploading"

        current_files = []
        results: List[Dict[str, Any]] = []
        albums_map: Dict[str, Dict[str, Any]] = {}
        for j in jobs_data:
            current_files.extend(j.get("current_files") or [])
            results.extend(j.get("results") or [])
            for alb in j.get("albums") or []:
                key = alb.get("album_key") or alb.get("name") or ""
                existing = albums_map.get(key)
                if existing:
                    existing["added"] = int(existing.get("added") or 0) + int(alb.get("added") or 0)
                    existing["created"] = bool(existing.get("created")) or bool(alb.get("created"))
                    if alb.get("error") and not existing.get("error"):
                        existing["error"] = alb["error"]
                else:
                    albums_map[key] = dict(alb)
            if j.get("status") not in TERMINAL_STATUSES:
                # Считаем done по активным заданиям честно, включая те, что в очереди (их done=0)
                pass

        current_files.sort(key=lambda x: -(x.get("total") or 0))
        results = results[-50:]
        current_text = None
        if phase == "receiving":
            current_text = f"Приём файлов на сервер: {session['received']} из {total}"
        elif current_files:
            cf = current_files[0]
            if cf.get("phase") == "uploading" and cf.get("total"):
                pct = min(100, int(cf["completed"] * 100 / max(1, cf["total"])))
                current_text = f"{cf['name']} — {pct}%"
            else:
                current_text = cf.get("name")

        return {
            "id": session["id"],
            "ingest_session_id": session["id"],
            "is_ingest_session": True,
            "status": status,
            "phase": phase,
            "sealed": session["sealed"],
            "workers": session["workers"],
            "expected_total": session["expected_total"],
            "received": session["received"],
            "received_bytes": session["received_bytes"],
            "dispatched": dispatched,
            "total": total if session["sealed"] else max(total, session["received"]),
            "done": done,
            "success": success,
            "failed": failed,
            "skipped": skipped,
            "current": current_text,
            "current_files": current_files,
            "results": results,
            "albums": list(albums_map.values()),
            "error": session["error"],
            "created_at": session["created_at"],
        }

    def _gc_locked(self) -> None:
        now = time.time()
        stale = [
            sid for sid, s in self._sessions.items()
            if now - s["updated_at"] > self.ttl_seconds and (s["sealed"] or s["cancelled"])
        ]
        for sid in stale:
            s = self._sessions.pop(sid, None)
            if s and not s["job_ids"]:
                shutil.rmtree(s["dir"], ignore_errors=True)
