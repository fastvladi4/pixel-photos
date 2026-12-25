"""
«Горячие папки» на сервере — универсальный авто-загрузчик любых папок.

Работает фоновым потоком внутри сервера Pixel Photos (ничего отдельно ставить/запускать не надо).
Отслеживает любые папки на диске сервера и сетевые UNC-папки (\\\\ПК\\Папка), ждёт пока файл
допишется и перестанет меняться, группирует новые файлы в пачки и ставит их в JobManager.

Отличие от разовой загрузки и аккуратность с данными:
- По умолчанию при создании правила текущие файлы в папке помечаются базовыми (не заливаются) —
  в очередь попадают только НОВЫЕ файлы, появившиеся после включения (можно включить «загрузить
  существующие» или нажать «Догрузить существующие» в любой момент).
- Состояние (какие файлы уже ставились) хранится на диске и переживает перезапуск сервера.
- Папки назначения перемещения (например _Загружено) исключены из наблюдения — зацикливания нет.
- Исходники НИКОГДА не удаляются папками: удаление/перемещение выполняет JobManager строго пофайлово
  и ТОЛЬКО после подтверждённого Google успеха (media_key). При delete/move локальный skip отключается,
  чтобы наличие файла в Google проверялось по SHA-1 в момент проверки, а не по старому журналу.
"""

import json
import logging
import os
import shutil
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from ..utils.file_utils import IMAGE_EXTENSIONS, VIDEO_EXTENSIONS

logger = logging.getLogger(__name__)

_SKIP_DIR_NAMES = {
    ".git", "__pycache__", "node_modules", "$recycle.bin", "system volume information",
    "@eadir", ".spotlight", "_uploaded", "_загружено", "thumbs.db",
}


def _is_media_ext(filename: str, media_type: str = "all") -> bool:
    ext = os.path.splitext(filename)[1].lower()
    if ext in IMAGE_EXTENSIONS:
        return media_type in ("all", "image")
    if ext in VIDEO_EXTENSIONS:
        return media_type in ("all", "video")
    return False


def _is_drive_root(path: str) -> bool:
    drive, tail = os.path.splitdrive(path)
    return bool(drive) and tail in ("\\", "/")


def default_move_dir(rule_path: str) -> str:
    return os.path.join(os.path.abspath(rule_path), "_Загружено")


class FolderWatchManager:
    def __init__(
        self,
        jobs,
        ledger,
        settings_path: str,
        state_path: str,
        poll_interval: float = 3.0,
        settle_seconds: float = 6.0,
        auto_start: bool = True,
    ):
        self.jobs = jobs
        self.ledger = ledger
        self.settings_path = settings_path
        self.state_path = state_path
        self.poll_interval = max(0.5, float(poll_interval))
        self.settle_seconds = max(1.0, float(settle_seconds))

        self._cfg_lock = threading.RLock()
        self._rules: List[Dict[str, Any]] = []
        self._seen: Dict[str, float] = {}   # key:path|size|int_mtime -> ts (0.0 = базовый снимок)
        self._stability: Dict[str, tuple] = {}  # abspath -> (size, mtime, first_seen_ts)
        self._stats: Dict[str, Dict[str, Any]] = {}
        self._scan_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self._load()

        # Проверяем базовые снимки для правил без baseline_done (например созданные вручную файлом)
        self._ensure_baselines()

        if auto_start:
            self.start()

    # ------------------------------------------------------------------
    # Хранение правил и состояния
    # ------------------------------------------------------------------

    def _load(self) -> None:
        from pathlib import Path
        try:
            if os.path.exists(self.settings_path):
                data = json.loads(Path(self.settings_path).read_text(encoding="utf-8"))
                if isinstance(data, list):
                    self._rules = [r for r in data if isinstance(r, dict) and r.get("id") and r.get("path")]
                elif isinstance(data, dict) and isinstance(data.get("rules"), list):
                    self._rules = [r for r in data["rules"] if isinstance(r, dict) and r.get("id") and r.get("path")]
        except Exception as exc:  # noqa: BLE001
            logger.warning("Ошибка чтения hot_folders.json: %s", exc)

        try:
            if os.path.exists(self.state_path):
                st = json.loads(Path(self.state_path).read_text(encoding="utf-8"))
                if isinstance(st, dict) and isinstance(st.get("seen"), dict):
                    self._seen = {str(k): float(v) for k, v in st["seen"].items() if isinstance(v, (int, float))}
        except Exception as exc:  # noqa: BLE001
            logger.warning("Ошибка чтения состояния горячих папок: %s", exc)

    def _save_rules_locked(self) -> None:
        self._write_json_atomic(self.settings_path, {"rules": self._rules})

    def _save_state_locked(self) -> None:
        # Ограничиваем размер seen (оставляем самые свежие 60_000 ключей)
        if len(self._seen) > 60_000:
            items = sorted(self._seen.items(), key=lambda kv: kv[1], reverse=True)[:60_000]
            self._seen = dict(items)
        self._write_json_atomic(self.state_path, {"seen": self._seen})

    @staticmethod
    def _write_json_atomic(path: str, obj: Any) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)
        os.replace(tmp, path)

    def _key_for(self, path: str, st: os.stat_result) -> str:
        return f"{os.path.abspath(path)}|{int(st.st_size)}|{int(st.st_mtime)}"

    # ------------------------------------------------------------------
    # CRUD правил
    # ------------------------------------------------------------------

    def _validate_rule(self, data: Dict[str, Any], base: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        base = dict(base or {})
        raw_path = str(data.get("path", base.get("path", "")) or "").strip().strip('"')
        if not raw_path:
            raise ValueError("Укажите путь к папке")
        abs_path = os.path.abspath(raw_path)
        if _is_drive_root(abs_path):
            raise ValueError("Не указывайте корень диска (C:\\ и т.п.) — выберите конкретную папку для фото")
        win_dir = os.environ.get("SystemRoot") or r"C:\Windows"
        if os.path.normcase(abs_path) == os.path.normcase(os.path.abspath(win_dir)):
            raise ValueError("Папку Windows наблюдать нельзя — выберите конкретную папку с фото")
        if not os.path.isdir(abs_path):
            raise ValueError(f"Папка не найдена на сервере: {abs_path}. Укажите существующий путь.")

        album_mode = data.get("album_mode", base.get("album_mode", "per_folder"))
        if album_mode not in ("per_folder", "single", "none"):
            album_mode = "per_folder"
        media_type = data.get("media_type", base.get("media_type", "all"))
        if media_type not in ("all", "image", "video"):
            media_type = "all"
        source_action = data.get("source_action", base.get("source_action", "keep"))
        if source_action not in ("keep", "move", "delete"):
            source_action = "keep"

        move_to = data.get("move_to_dir", base.get("move_to_dir", "")) or ""
        move_to = str(move_to).strip().strip('"')
        if source_action == "move" and move_to:
            move_abs = os.path.abspath(move_to)
            if os.path.normcase(move_abs) == os.path.normcase(abs_path):
                raise ValueError("Папка назначения перемещения не должна совпадать с наблюдаемой папкой")
            # move_abs внутри наблюдаемой папки допускается — она исключается из сканирования в _collect_files

        try:
            workers = max(1, min(8, int(data.get("workers", base.get("workers", 3)) or 3)))
        except (TypeError, ValueError):
            workers = 3

        result = {
            "id": base.get("id") or uuid.uuid4().hex[:8],
            "path": abs_path,
            "enabled": bool(data.get("enabled", base.get("enabled", True))),
            "recursive": bool(data.get("recursive", base.get("recursive", True))),
            "media_type": media_type,
            "album_mode": album_mode,
            "album_name": str(data.get("album_name", base.get("album_name", "")) or "").strip(),
            "archive": bool(data.get("archive", base.get("archive", False))),
            "favorite": bool(data.get("favorite", base.get("favorite", False))),
            "workers": workers,
            "source_action": source_action,
            "move_to_dir": move_to,
            "include_existing": bool(data.get("include_existing", False)),
            "created_at": float(base.get("created_at") or time.time()),
            "baseline_done": bool(base.get("baseline_done", False)),
        }

        path_changed = bool(base and base.get("path") and os.path.normcase(base["path"]) != os.path.normcase(abs_path))
        include_existing = bool(data.get("include_existing", False))
        if include_existing or path_changed:
            result["baseline_done"] = False
        elif not base:
            # Новое правило по умолчанию: существующие файлы становятся базовыми (не заливаются автоматически)
            result["baseline_done"] = False

        return result

    def add_rule(self, data: Dict[str, Any]) -> Dict[str, Any]:
        with self._cfg_lock:
            rule = self._validate_rule(data)
            self._rules.append(rule)
            self._ensure_baseline_for_rule_locked(rule)
            self._save_rules_locked()
            self._save_state_locked()
            return self._rule_public(rule)

    def update_rule(self, rule_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
        with self._cfg_lock:
            existing = next((r for r in self._rules if r["id"] == rule_id), None)
            if not existing:
                raise KeyError(f"Правило не найдено: {rule_id}")
            merged_input = dict(data)
            rule = self._validate_rule(merged_input, existing)
            idx = self._rules.index(existing)
            self._rules[idx] = rule
            self._ensure_baseline_for_rule_locked(rule)
            self._save_rules_locked()
            self._save_state_locked()
            return self._rule_public(rule)

    def delete_rule(self, rule_id: str) -> bool:
        with self._cfg_lock:
            before = len(self._rules)
            self._rules = [r for r in self._rules if r["id"] != rule_id]
            changed = len(self._rules) != before
            if changed:
                self._save_rules_locked()
            return changed

    def set_rule_enabled(self, rule_id: str, enabled: bool) -> Dict[str, Any]:
        with self._cfg_lock:
            rule = next((r for r in self._rules if r["id"] == rule_id), None)
            if not rule:
                raise KeyError(f"Правило не найдено: {rule_id}")
            rule["enabled"] = bool(enabled)
            self._save_rules_locked()
            return self._rule_public(rule)

    # ------------------------------------------------------------------
    # Базовый снимок и сбор файлов
    # ------------------------------------------------------------------

    def _collect_files(self, rule: Dict[str, Any]) -> List[str]:
        root = rule["path"]
        if not os.path.isdir(root):
            return []
        recursive = bool(rule.get("recursive", True))
        media_type = rule.get("media_type", "all")

        exclude_abs = None
        if rule.get("source_action") == "move":
            exclude_abs = os.path.normcase(os.path.abspath(rule.get("move_to_dir") or default_move_dir(root)))
        root_norm = os.path.normcase(os.path.abspath(root))

        found: List[str] = []
        if recursive:
            for current, dirs, files in os.walk(root):
                cur_norm = os.path.normcase(os.path.abspath(current))
                # Пропускаем папку назначения перемещения и системные папки
                kept_dirs = []
                for d in dirs:
                    if d.lower() in _SKIP_DIR_NAMES:
                        continue
                    d_full = os.path.normcase(os.path.abspath(os.path.join(current, d)))
                    if exclude_abs and (d_full == exclude_abs or d_full.startswith(exclude_abs + os.sep)):
                        continue
                    kept_dirs.append(d)
                dirs[:] = kept_dirs
                if exclude_abs and (cur_norm == exclude_abs or cur_norm.startswith(exclude_abs + os.sep)):
                    continue
                for name in sorted(files):
                    if _is_media_ext(name, media_type):
                        found.append(os.path.join(current, name))
        else:
            try:
                names = sorted(os.listdir(root))
            except OSError:
                return []
            for name in names:
                full = os.path.join(root, name)
                if os.path.isfile(full) and _is_media_ext(name, media_type):
                    found.append(full)
        return found

    def _baseline_keys(self, rule: Dict[str, Any]) -> List[str]:
        keys = []
        for fp in self._collect_files(rule):
            try:
                st = os.stat(fp)
                if st.st_size > 0:
                    keys.append(self._key_for(fp, st))
            except OSError:
                pass
        return keys

    def _ensure_baseline_for_rule_locked(self, rule: Dict[str, Any]) -> None:
        if rule.get("baseline_done"):
            return
        include_existing = bool(rule.pop("include_existing", False))
        if not include_existing:
            for k in self._baseline_keys(rule):
                # Не затираем положительный ts уже поставленных файлов
                self._seen.setdefault(k, 0.0)
        else:
            # «Загрузить существующие» — сбрасываем отметку 0 у ключей, чтобы они попали в очередь
            for k in self._baseline_keys(rule):
                if self._seen.get(k, 0) == 0:
                    self._seen.pop(k, None)
        rule["baseline_done"] = True

    def _ensure_baselines(self) -> None:
        with self._cfg_lock:
            changed = False
            for rule in self._rules:
                if not rule.get("baseline_done"):
                    self._ensure_baseline_for_rule_locked(rule)
                    changed = True
            if changed:
                self._save_rules_locked()
                self._save_state_locked()

    # ------------------------------------------------------------------
    # Сканирование и постановка заданий
    # ------------------------------------------------------------------

    def scan_existing(self, rule_id: str) -> Dict[str, Any]:
        """Вручную ставит в очередь уже лежащие в папке файлы (те, что ещё не ставились движком)."""
        with self._cfg_lock:
            rule = next((r for r in self._rules if r["id"] == rule_id), None)
            if not rule:
                raise KeyError(f"Правило не найдено: {rule_id}")
            if not os.path.isdir(rule["path"]):
                raise ValueError(f"Папка не найдена на сервере: {rule['path']}")
            files = self._collect_files(rule)
            to_queue = []
            keys = []
            for fp in files:
                try:
                    st = os.stat(fp)
                    if st.st_size <= 0:
                        continue
                except OSError:
                    continue
                key = self._key_for(fp, st)
                # 0.0 = был только в базовом снимке (ещё ни разу не загружался через это правило)
                if self._seen.get(key, 0) > 0:
                    continue
                to_queue.append(fp)
                keys.append((fp, key))

            keys_by_path = {os.path.abspath(fp): key for fp, key in keys}
            started_paths = self._submit_rule_files(rule, to_queue) if to_queue else []
            ts_now = time.time()
            for p in started_paths:
                if p in keys_by_path:
                    self._seen[keys_by_path[p]] = ts_now
            self._save_state_locked()
            return {"queued": len(started_paths), "scanned": len(files)}

    def scan_once(self) -> int:
        """Один проход сканирования всех включённых правил. Возвращает число поставленных файлов."""
        if not self._scan_lock.acquire(blocking=False):
            return 0
        try:
            now = time.time()
            total_queued = 0
            with self._cfg_lock:
                rules = [dict(r) for r in self._rules if r.get("enabled")]

            for rule in rules:
                try:
                    files = self._collect_files(rule)
                    ready: List[str] = []
                    seen_keys_now = set()
                    for fp in files:
                        try:
                            st = os.stat(fp)
                        except OSError:
                            continue
                        if st.st_size <= 0:
                            continue
                        key = self._key_for(fp, st)
                        if key in self._seen:
                            continue
                        seen_keys_now.add(fp)

                        # Проверка доступности чтения (не заблокирован ли файл ещё другой программой)
                        try:
                            with open(fp, "rb") as fh:
                                fh.read(1)
                        except OSError:
                            continue

                        prev = self._stability.get(fp)
                        if prev and prev[0] == st.st_size and prev[1] == st.st_mtime:
                            need_wait = max(self.settle_seconds, 10.0 if st.st_size >= 500 * 1024 * 1024 else self.settle_seconds)
                            if now - prev[2] >= need_wait:
                                ready.append(fp)
                        else:
                            # Первый раз видим (или файл ещё дописывается) — фиксируем размер и время
                            self._stability[fp] = (st.st_size, st.st_mtime, now)

                    # Чистим _stability от исчезнувших/уже учтённых файлов этой папки
                    root_prefix = os.path.abspath(rule["path"]) + os.sep
                    for p in list(self._stability.keys()):
                        if p.startswith(root_prefix) and (p not in seen_keys_now or p in ready):
                            self._stability.pop(p, None)

                    if ready:
                        keys_by_path = {}
                        for fp in ready:
                            try:
                                st = os.stat(fp)
                                keys_by_path[os.path.abspath(fp)] = self._key_for(fp, st)
                            except OSError:
                                pass
                        started_paths = self._submit_rule_files(rule, ready)
                        if started_paths:
                            ts_now = time.time()
                            for p in started_paths:
                                if p in keys_by_path:
                                    self._seen[keys_by_path[p]] = ts_now
                            with self._cfg_lock:
                                self._save_state_locked()
                            total_queued += len(started_paths)
                except Exception as exc:  # noqa: BLE001
                    logger.exception("Ошибка сканирования горячей папки %s", rule.get("path"))
                    st = self._stats.setdefault(rule["id"], {"queued": 0, "errors": 0})
                    st["errors"] += 1
                    st["last_error"] = str(exc)[:300]
            return total_queued
        finally:
            self._scan_lock.release()

    def _submit_rule_files(self, rule: Dict[str, Any], files: List[str]) -> int:
        """Ставит файлы правила в JobManager (одной или несколькими пачками). Возвращает число поставленных."""
        if not files:
            return []
        mode = rule.get("album_mode", "per_folder")
        album_name_rule = (rule.get("album_name") or "").strip() or os.path.basename(rule["path"].rstrip("\\/")) or "Album"
        archive = bool(rule.get("archive"))
        favorite = bool(rule.get("favorite"))

        item_flags = {}
        for fp in files:
            p = os.path.abspath(fp)
            if mode == "single":
                alb = album_name_rule
            elif mode == "none":
                alb = ""
            else:
                alb = os.path.basename(os.path.dirname(p)) or album_name_rule
            item_flags[p] = {"archive": archive, "favorite": favorite, "album_name": alb}

        source_action = rule.get("source_action") if rule.get("source_action") in ("move", "delete") else None
        source_move_dir = ""
        if source_action == "move":
            source_move_dir = rule.get("move_to_dir") or default_move_dir(rule["path"])

        # Для delete/move проверка наличия в Google выполняется через SHA-1 (gpmc сам не перезаливает
        # существующие байты), поэтому локальный ledger-skip при этих режимах выключен — надёжнее.
        skip_uploaded = False if source_action in ("delete", "move") else True

        started_paths: List[str] = []
        # Разбиваем очень большие списки на пачки до 200 файлов (чтобы очередь стартовала сразу)
        chunks = [files[i:i + 200] for i in range(0, len(files), 200)]
        for chunk in chunks:
            paths = [os.path.abspath(fp) for fp in chunk]
            flags_sub = {p: item_flags[p] for p in paths}
            try:
                self.jobs.start_job(
                    paths,
                    folder_name="Pictures",
                    skip_uploaded=skip_uploaded,
                    workers=rule.get("workers", 3),
                    album_mode=mode,
                    album_name=album_name_rule,
                    root_dir=os.path.abspath(rule["path"]),
                    root_name=album_name_rule,
                    archive=archive,
                    favorite=favorite,
                    item_flags=flags_sub,
                    source_action=source_action,
                    source_move_dir=source_move_dir,
                )
                started_paths.extend(paths)
            except Exception as exc:  # noqa: BLE001
                logger.exception("Ошибка постановки пачки горячей папки %s", rule["path"])
                st = self._stats.setdefault(rule["id"], {"queued": 0, "errors": 0})
                st["errors"] += 1
                st["last_error"] = str(exc)[:300]

        if started_paths:
            st = self._stats.setdefault(rule["id"], {"queued": 0, "errors": 0})
            st["queued"] = st.get("queued", 0) + len(started_paths)
            st["last_queued_at"] = time.time()
        return started_paths

    # ------------------------------------------------------------------
    # Поток и статус
    # ------------------------------------------------------------------

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="hot-folders-watcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.scan_once()
            except Exception as exc:  # noqa: BLE001
                logger.exception("Ошибка цикла горячих папок: %s", exc)
            self._stop.wait(self.poll_interval)

    def _rule_public(self, rule: Dict[str, Any]) -> Dict[str, Any]:
        rid = rule["id"]
        st = self._stats.get(rid, {})
        watch_ok = os.path.isdir(rule["path"])
        if not watch_ok:
            status_text = "Папка недоступна на сервере (ждём подключения)"
        elif not rule.get("enabled"):
            status_text = "Пауза"
        else:
            status_text = "Наблюдает"
        pending = sum(1 for p in self._stability if p.startswith(os.path.abspath(rule["path"]) + os.sep))
        move_dir_effective = (rule.get("move_to_dir") or default_move_dir(rule["path"])) if rule.get("source_action") == "move" else ""
        return {
            **{k: v for k, v in rule.items() if k != "baseline_done"},
            "watch_ok": watch_ok,
            "status_text": status_text,
            "pending_stability": pending,
            "move_dir_effective": move_dir_effective,
            "queued_session": st.get("queued", 0),
            "session_errors": st.get("errors", 0),
            "last_error": st.get("last_error"),
            "last_queued_at": st.get("last_queued_at"),
        }

    def get_status(self) -> Dict[str, Any]:
        with self._cfg_lock:
            rules = [self._rule_public(r) for r in self._rules]
        running = bool(self._thread and self._thread.is_alive()) or not self._stop.is_set()
        return {
            "running": running,
            "poll_interval": self.poll_interval,
            "settle_seconds": self.settle_seconds,
            "rules": rules,
        }
