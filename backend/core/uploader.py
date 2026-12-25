"""
Загрузчик Google Photos (режим Pixel XL, безлимит original quality).

Использует библиотеку gpmc (https://github.com/xob0t/gpmc) — открытый клиент
внутреннего мобильного API Google Photos. Наш класс добавляет:
  * потокобезопасные клиенты gpmc (по одному на поток — для многопоточной загрузки);
  * опциональное добавление в архив («скрытые») и в избранное;
  * работу с альбомами (создание и добавление в существующий альбом).
"""

import logging
import os
import random
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import requests
from requests.adapters import HTTPAdapter, Retry

from gpmc import Client
from gpmc import utils as gpmc_utils

from .auth_manager import AuthManager
from ..utils.file_utils import get_sha1_hash

logger = logging.getLogger(__name__)

ALBUM_LIMIT = 20000
ALBUM_BATCH_SIZE = 500
UPLOAD_ATTEMPTS = 3

# gpmc при ошибке загрузки одного файла НЕ выбрасывает исключение наружу:
# пишет ERROR в логгер "rich" и возвращает пустой словарь {}. Перехватываем
# текст ошибки, чтобы показать реальную причину и повторить загрузку.
_LAST_GPMC_ERRORS: Dict[str, str] = {}
_GPMC_ERR_LOCK = threading.Lock()
_GPMC_CAPTURE_INSTALLED = False
_TRANSIENT_MARKERS = (
    "connection aborted", "remotedisconnected", "connection reset", "connectionreset",
    "timed out", "timeout", "temporarily", "try again", "chunkedencodingerror",
    "protocolerror", "ssleoferror", "eof occurred", "broken pipe", "connection refused",
    "bad gateway", "service unavailable", "too many requests",
    " 429 ", " 500 ", " 502 ", " 503 ", " 504 ",
)


class _GpmcErrorCapture(logging.Handler):
    _RE = re.compile(r"Error uploading file (.+?): (.+)$")

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001
            return
        match = self._RE.search(message)
        if not match:
            return
        path = os.path.abspath(match.group(1).strip())
        with _GPMC_ERR_LOCK:
            _LAST_GPMC_ERRORS[path] = match.group(2).strip()


def _install_gpmc_error_capture() -> None:
    global _GPMC_CAPTURE_INSTALLED
    if _GPMC_CAPTURE_INSTALLED:
        return
    handler = _GpmcErrorCapture(level=logging.ERROR)
    for name in ("rich", "gpmc"):
        logging.getLogger(name).addHandler(handler)
    _GPMC_CAPTURE_INSTALLED = True


def _is_transient_error(text: Optional[str]) -> bool:
    if not text:
        return True
    lowered = f" {text.lower()} "
    return any(marker in lowered for marker in _TRANSIENT_MARKERS)


class UploadError(Exception):
    pass


class _SessionScope:
    """Контекстный менеджер как у requests.Session, но НЕ закрывает общую сессию потока."""

    def __init__(self, session: requests.Session):
        self._session = session

    def __enter__(self) -> requests.Session:
        return self._session

    def __exit__(self, exc_type, exc, tb) -> bool:
        # Соединения (TCP/TLS keep-alive) остаются открытыми для следующего файла этого потока
        return False


class _ThreadSessionPool:
    """Постоянные HTTP-сессии на поток для экземпляра gpmc Api (подмена _new_session)."""

    def __init__(self, proxy: str = ""):
        self.proxy = proxy if isinstance(proxy, str) and proxy else ""
        self._local = threading.local()
        self._lock = threading.Lock()
        self._all_sessions: List[requests.Session] = []

    def _create_session(self) -> requests.Session:
        sess = requests.Session()
        # Вместо скрытых 10 ретраев gpmc с паузой до 8 минут — короткие повторы с потолком 6 сек;
        # основные повторы и логирование выполняет наш цикл upload_media.
        retries = Retry(
            total=3,
            backoff_factor=1,
            backoff_max=6,
            status_forcelist=[429, 502, 503, 504],
            respect_retry_after_header=True,
        )
        adapter = HTTPAdapter(max_retries=retries, pool_connections=2, pool_maxsize=4)
        sess.mount("http://", adapter)
        sess.mount("https://", adapter)
        if self.proxy:
            sess.proxies = {"http": self.proxy, "https": self.proxy}
            sess.verify = False
        with self._lock:
            self._all_sessions.append(sess)
        return sess

    def new_session(self) -> _SessionScope:
        sess = getattr(self._local, "session", None)
        if sess is None:
            sess = self._create_session()
            self._local.session = sess
        return _SessionScope(sess)

    def close_all(self) -> None:
        with self._lock:
            sessions = list(self._all_sessions)
            self._all_sessions.clear()
        for sess in sessions:
            try:
                sess.close()
            except Exception:  # noqa: BLE001
                pass


class GooglePhotosUploader:
    """Обёртка над gpmc.Client с поддержкой многопоточности и альбомов."""

    def __init__(self, auth_manager: AuthManager, timeout: int = 120):
        self.auth_manager = auth_manager
        self.timeout = timeout
        self._local = threading.local()
        self._generation = 0
        self._gen_lock = threading.Lock()
        self._session_pools: List[_ThreadSessionPool] = []

    def reset_client(self) -> None:
        with self._gen_lock:
            self._generation += 1
            pools = list(self._session_pools)
            self._session_pools.clear()
        for pool in pools:
            pool.close_all()

    def _get_client(self) -> Client:
        auth_data = self.auth_manager.get_auth_data()
        if not auth_data:
            raise UploadError(
                "Нет авторизации. Войдите через Google в приложении (кнопка «Войти через Google»)."
            )
        generation = self._generation
        cached = getattr(self._local, "client", None)
        if (
            cached is None
            or getattr(self._local, "auth_data", None) != auth_data
            or getattr(self._local, "generation", None) != generation
        ):
            logger.info("Создаю gpmc.Client для потока %s", threading.current_thread().name)
            cached = Client(auth_data=auth_data, timeout=self.timeout, log_level="WARNING")
            pool = _ThreadSessionPool(proxy=getattr(cached.api, "proxy", ""))
            try:
                cached.api._new_session = pool.new_session
            except Exception:  # noqa: BLE001
                logger.debug("Не удалось установить keep-alive сессии gpmc", exc_info=True)
            else:
                with self._gen_lock:
                    self._session_pools.append(pool)
            self._local.client = cached
            self._local.auth_data = auth_data
            self._local.generation = generation
        return cached

    @staticmethod
    def dedup_key_for_file(file_path: str) -> str:
        """URL-safe base64 от SHA-1 файла — dedup key для архива/избранного."""
        _, sha1_b64 = get_sha1_hash(file_path)
        return gpmc_utils.urlsafe_base64(sha1_b64)

    def upload_media(
        self,
        file_path: str,
        folder_name: str = "Pictures",
        use_quota: bool = False,
        saver: bool = False,
        force_upload: bool = False,
        archive: bool = False,
        favorite: bool = False,
        progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
        defer_flags: bool = False,
    ) -> Dict[str, Any]:
        """Загружает один файл. Возвращает словарь результата."""
        abs_path = os.path.abspath(file_path)
        file_name = os.path.basename(abs_path)
        if not os.path.isfile(abs_path):
            return {"success": False, "file_name": file_name, "error": f"Файл не найден: {abs_path}"}
        try:
            file_size = os.path.getsize(abs_path)
        except OSError as exc:
            return {"success": False, "file_name": file_name, "error": str(exc)}
        if file_size == 0:
            return {"success": False, "file_name": file_name, "error": "Файл пустой (0 байт) — загружать нечего"}

        # Для больших видео/файлов (>=512 МБ) — до 5 попыток с более длинными паузами и джиттером:
        # сеть и Google edge успевают восстановиться после обрыва большой передачи.
        is_large = file_size >= 512 * 1024 * 1024
        max_attempts = 5 if is_large else UPLOAD_ATTEMPTS

        _install_gpmc_error_capture()
        media_key = None
        last_error: Optional[str] = None
        attempts = 0

        # SHA-1 считаем один раз: передаём готовый хеш в gpmc (чтобы не читал файл повторно)
        # и используем его же для dedup_key архива/избранного (раньше файл читался дважды!).
        hash_bytes: Optional[bytes] = None
        dedup_key: Optional[str] = None
        try:
            hash_bytes, sha1_b64 = get_sha1_hash(abs_path)
            dedup_key = gpmc_utils.urlsafe_base64(sha1_b64)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Не удалось предварительно вычислить SHA-1 для %s: %s", file_name, exc)

        target_arg: Any = abs_path
        if hash_bytes is not None:
            target_arg = {Path(abs_path): {"hash": hash_bytes, "filename": file_name}}

        for attempt in range(1, max_attempts + 1):
            attempts = attempt
            with _GPMC_ERR_LOCK:
                _LAST_GPMC_ERRORS.pop(abs_path, None)
            result = None
            last_error = None
            try:
                client = self._get_client()
                logger.info("Загрузка через gpmc: %s (%s байт), попытка %s/%s",
                            abs_path, file_size, attempt, max_attempts)
                result = client.upload(
                    target=target_arg,
                    use_quota=use_quota,
                    saver=saver,
                    recursive=False,
                    show_progress=False,
                    threads=1,
                    force_upload=force_upload,
                    progress_callback=progress_callback,
                )
            except UploadError as exc:
                logger.error("Ошибка загрузки %s: %s", file_name, exc)
                return {"success": False, "file_name": file_name, "error": str(exc)}
            except Exception as exc:  # noqa: BLE001
                last_error = f"{type(exc).__name__}: {exc}"
                logger.warning("Исключение gpmc при загрузке %s: %s", file_name, last_error)

            with _GPMC_ERR_LOCK:
                captured_error = _LAST_GPMC_ERRORS.pop(abs_path, None)
            if captured_error:
                last_error = captured_error

            if isinstance(result, dict) and result:
                posix_key = Path(abs_path).as_posix()
                media_key = result.get(posix_key) or result.get(abs_path) or next(iter(result.values()), None)
            if media_key:
                break

            # gpmc вернул пустой результат — повторяем только при похожей на
            # временную сетевой/серверной ошибке (обрыв соединения, 429, 5xx).
            if attempt < max_attempts and _is_transient_error(last_error):
                base_delay = ([4, 10, 20, 35][min(attempt - 1, 3)] if is_large else attempt * 2)
                delay = round(base_delay + random.uniform(0.5, 2.5), 1)
                logger.warning(
                    "Попытка %s/%s загрузить %s не удалась (%s) — повторяю через %s с",
                    attempt, max_attempts, file_name, last_error or "gpmc вернул пустой ответ", delay,
                )
                time.sleep(delay)
                continue
            break

        if not media_key:
            reason = last_error or "gpmc вернул пустой результат"
            suffix = f" (после {attempts} попыток)" if attempts > 1 else ""
            logger.error("Не удалось загрузить %s: %s%s", file_name, reason, suffix)
            return {
                "success": False,
                "file_name": file_name,
                "error": f"Не удалось загрузить файл: {reason}{suffix}",
            }

        response: Dict[str, Any] = {
            "success": True,
            "file_name": file_name,
            "media_key": media_key,
            "file_id_hex": media_key,  # совместимость с полем журнала
            "file_size": os.path.getsize(abs_path),
            "path": abs_path,
            "archived": False,
            "favorited": False,
            "warnings": [],
            "dedup_key": dedup_key,
            "deferred_flags": bool(defer_flags and (archive or favorite)),
        }

        sync_fav = favorite and not defer_flags
        sync_arc = archive and not defer_flags
        if sync_fav or sync_arc:
            if not dedup_key:
                try:
                    dedup_key = self.dedup_key_for_file(abs_path)
                    response["dedup_key"] = dedup_key
                except Exception as exc:  # noqa: BLE001
                    response["warnings"].append(f"Не удалось вычислить SHA-1 для архива/избранного: {exc}")
                    dedup_key = None
            if dedup_key:
                if sync_fav:
                    fav_ok = False
                    fav_err = None
                    for fa in range(1, 4):
                        try:
                            client.api.set_favorite(dedup_key, True)
                            fav_ok = True
                            break
                        except Exception as exc:  # noqa: BLE001
                            fav_err = exc
                            if fa < 3:
                                time.sleep(fa * 2)
                    if fav_ok:
                        response["favorited"] = True
                    else:
                        logger.warning("Не удалось добавить %s в избранное: %s", file_name, fav_err)
                        response["warnings"].append(f"Избранное: {fav_err}")
                if sync_arc:
                    arc_ok = False
                    arc_err = None
                    for aa in range(1, 4):
                        try:
                            client.api.set_archived([dedup_key], True)
                            arc_ok = True
                            break
                        except Exception as exc:  # noqa: BLE001
                            arc_err = exc
                            if aa < 3:
                                time.sleep(aa * 2)
                    if arc_ok:
                        response["archived"] = True
                    else:
                        logger.warning("Не удалось добавить %s в архив: %s", file_name, arc_err)
                        response["warnings"].append(f"Архив: {arc_err}")

        logger.info(
            "Загружено: %s -> media_key=%s%s%s",
            file_name, media_key,
            " [архив]" if response["archived"] else "",
            " [избранное]" if response["favorited"] else "",
        )
        return response

    # ------------------------------------------------------------------
    # Альбомы
    # ------------------------------------------------------------------

    def add_media_to_album_group(
        self,
        album_name: str,
        media_keys: List[str],
        existing_album_key: Optional[str] = None,
        fallback_media_keys: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Создаёт альбом (или добавляет в существующий) и кладёт туда media_keys.

        Если existing_album_key передан, но добавить не удалось (альбом удалён),
        создаётся новый альбом: с fallback_media_keys (все файлы группы) или media_keys.
        Возвращает {album_key, album_keys, album_name, created, added}.
        """
        keys = list(dict.fromkeys(k for k in media_keys if k))
        fallback = list(dict.fromkeys(k for k in (fallback_media_keys or media_keys) if k))
        if not keys:
            return {"album_key": existing_album_key, "album_keys": [], "album_name": album_name, "created": False, "added": 0}

        client = self._get_client()

        def add_batches(album_key: str, items: List[str]) -> None:
            for start in range(0, len(items), ALBUM_BATCH_SIZE):
                client.api.add_media_to_album(album_key, items[start:start + ALBUM_BATCH_SIZE])

        if existing_album_key:
            try:
                add_batches(existing_album_key, keys)
                logger.info("Добавлено %s элемент(ов) в существующий альбом «%s»", len(keys), album_name)
                return {
                    "album_key": existing_album_key,
                    "album_keys": [existing_album_key],
                    "album_name": album_name,
                    "created": False,
                    "added": len(keys),
                }
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Не удалось добавить в существующий альбом «%s» (%s): %s — создаю новый",
                    album_name, existing_album_key, exc,
                )
                keys = fallback or keys

        chunks = [keys] if len(keys) <= ALBUM_LIMIT else [
            keys[i:i + ALBUM_LIMIT] for i in range(0, len(keys), ALBUM_LIMIT)
        ]
        album_keys: List[str] = []
        for index, chunk in enumerate(chunks, 1):
            name = album_name if len(chunks) == 1 else f"{album_name} {index}"
            first_batch = chunk[:ALBUM_BATCH_SIZE]
            album_key = client.api.create_album(album_name=name, media_keys=first_batch)
            album_keys.append(album_key)
            if len(chunk) > ALBUM_BATCH_SIZE:
                add_batches(album_key, chunk[ALBUM_BATCH_SIZE:])
            logger.info("Создан альбом «%s» (%s), элементов: %s", name, album_key, len(chunk))

        return {
            "album_key": album_keys[0],
            "album_keys": album_keys,
            "album_name": album_name,
            "created": True,
            "added": len(keys),
        }

    # Совместимость со старым API
    def upload_photo(self, file_path: str, folder_name: str = "Pictures") -> bool:
        return bool(self.upload_media(file_path, folder_name).get("success"))

    def batch_upload(self, file_paths: list, folder_name: str = "Pictures", on_progress=None) -> Dict[str, Dict]:
        results: Dict[str, Dict] = {}
        total = len(file_paths)
        for index, file_path in enumerate(file_paths, 1):
            result = self.upload_media(file_path, folder_name)
            results[file_path] = result
            if on_progress:
                try:
                    on_progress(index, total, file_path, bool(result.get("success")))
                except Exception:  # noqa: BLE001
                    pass
        return results
