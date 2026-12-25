"""
Отложенное и пакетное применение флагов «Архив» и «Избранное» после загрузки файлов.

Зачем: когда архив/избранное ставились синхронно в потоке загрузки, каждый файл после передачи
байт ждал 1–2 RPC к Google и перечитывался с диска. Теперь поток загрузки сразу берёт следующий файл,
а отдельный надёжный механизм ставит флаги по dedup_key (SHA-1, файл на диске уже не нужен!):

- Архив — пачками до batch_size (50) ключей через штатный батч-вызов gpmc `set_archived(keys, True)`.
- Избранное — штатный `set_favorite(key, True)` (схема protobuf там одиночная, не выдумываем батчи)
  в параллельном пуле из 2 потоков.
- Каждый вызов имеет короткий сетевой таймаут (45 с вместо 1800 с от больших видео) и повторы.
- Если пачка из N ключей упала после всех попыток — делим пополам (бинарный поиск проблемного ключа),
  чтобы успешные 49 файлов не теряли флаг из-за 1 сбойного.
- Задание НЕ получает статус «done», пока finish() не сбросит и не дождётся всех поставленных флагов.
"""

import logging
import queue
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


class FlagBatcher:
    def __init__(
        self,
        client_factory: Callable[[], Any],
        batch_size: int = 50,
        flush_interval: float = 2.5,
        max_attempts: int = 3,
        meta_timeout: float = 45.0,
        fav_workers: int = 2,
        on_flag: Optional[Callable[[str, str, bool, Optional[str]], None]] = None,
    ):
        self.client_factory = client_factory
        self.batch_size = max(1, int(batch_size))
        self.flush_interval = max(0.2, float(flush_interval))
        self.max_attempts = max(1, int(max_attempts))
        self.meta_timeout = float(meta_timeout)
        self.fav_workers = max(1, int(fav_workers))
        self.on_flag = on_flag

        self._cond = threading.Condition()
        self._arc_items: List[Tuple[str, str]] = []
        self._arc_deadline = 0.0
        self._closing = False

        self._fav_q: "queue.Queue[Optional[Tuple[str, str]]]" = queue.Queue()

        self._arc_thread = threading.Thread(target=self._arc_loop, name="flags-archive", daemon=True)
        self._arc_thread.start()
        self._fav_threads = []
        for i in range(self.fav_workers):
            t = threading.Thread(target=self._fav_loop, name=f"flags-fav-{i}", daemon=True)
            t.start()
            self._fav_threads.append(t)

        self._finish_lock = threading.Lock()
        self._finished = False
        self.stats = {"archived": 0, "favorited": 0, "errors": 0}

    def add(self, path: str, dedup_key: str, archive: bool, favorite: bool) -> None:
        if not dedup_key:
            self._emit(path, "archive", False, "Пустой dedup_key для флагов")
            return
        now = time.time()
        with self._cond:
            if self._closing:
                # Сессия уже закрывается — применяем синхронно, чтобы не потерять флаг
                pass
            else:
                if archive:
                    if not self._arc_items:
                        self._arc_deadline = now + self.flush_interval
                    self._arc_items.append((path, dedup_key))
                    if len(self._arc_items) >= self.batch_size:
                        self._cond.notify_all()
                if favorite:
                    self._fav_q.put((path, dedup_key))
                return
        # Если finish уже вызван — обрабатываем напрямую синхронно (крайне редкий случай)
        if favorite:
            ok, err = self._send_fav(dedup_key)
            self._emit(path, "favorite", ok, err)
        if archive:
            ok, err = self._send_arc_single(dedup_key)
            self._emit(path, "archive", ok, err)

    def _get_api(self):
        client = self.client_factory()
        try:
            client.api.timeout = self.meta_timeout
        except Exception:  # noqa: BLE001
            pass
        return client.api

    @staticmethod
    def _err_text(exc: Exception) -> str:
        txt = str(exc) or type(exc).__name__
        return txt[:250]

    def _send_arc_single(self, key: str) -> Tuple[bool, Optional[str]]:
        last_err = None
        for attempt in range(1, self.max_attempts + 1):
            try:
                self._get_api().set_archived([key], True)
                return True, None
            except Exception as exc:  # noqa: BLE001
                last_err = self._err_text(exc)
                if attempt < self.max_attempts:
                    time.sleep(min(8.0, attempt * 2.0))
        logger.warning("Не удалось поставить архив для ключа %s...: %s", key[:8], last_err)
        return False, last_err

    def _send_arc_batch(self, items: List[Tuple[str, str]]) -> None:
        keys = [k for _p, k in items]
        last_err = None
        for attempt in range(1, self.max_attempts + 1):
            try:
                self._get_api().set_archived(keys, True)
                for p, _k in items:
                    self._emit(p, "archive", True, None)
                return
            except Exception as exc:  # noqa: BLE001
                last_err = self._err_text(exc)
                logger.warning("Пачка архива (%s ключей) попытка %s/%s: %s", len(keys), attempt, self.max_attempts, last_err)
                if attempt < self.max_attempts:
                    time.sleep(min(8.0, attempt * 2.0))

        # Батч не прошёл — делим пополам, чтобы не терять рабочие ключи из-за одного сбойного
        if len(items) == 1:
            ok, err = self._send_arc_single(items[0][1])
            self._emit(items[0][0], "archive", ok, err or last_err)
            return
        mid = len(items) // 2
        self._send_arc_batch(items[:mid])
        self._send_arc_batch(items[mid:])

    def _send_fav(self, key: str) -> Tuple[bool, Optional[str]]:
        last_err = None
        for attempt in range(1, self.max_attempts + 1):
            try:
                self._get_api().set_favorite(key, True)
                return True, None
            except Exception as exc:  # noqa: BLE001
                last_err = self._err_text(exc)
                logger.warning("Избранное %s... попытка %s/%s: %s", key[:8], attempt, self.max_attempts, last_err)
                if attempt < self.max_attempts:
                    time.sleep(min(6.0, attempt * 2.0))
        return False, last_err

    def _emit(self, path: str, kind: str, ok: bool, error: Optional[str]) -> None:
        if ok:
            self.stats["archived" if kind == "archive" else "favorited"] += 1
        else:
            self.stats["errors"] += 1
        if self.on_flag:
            try:
                self.on_flag(path, kind, ok, error)
            except Exception:  # noqa: BLE001
                logger.exception("Ошибка callback применения флага")

    def _arc_loop(self) -> None:
        while True:
            batch: List[Tuple[str, str]] = []
            with self._cond:
                while True:
                    if self._closing:
                        if not self._arc_items:
                            return
                        batch = self._arc_items[: self.batch_size]
                        self._arc_items = self._arc_items[self.batch_size :]
                        break
                    if not self._arc_items:
                        self._cond.wait(timeout=self.flush_interval)
                        continue
                    remaining = self._arc_deadline - time.time()
                    if len(self._arc_items) >= self.batch_size or remaining <= 0:
                        batch = self._arc_items[: self.batch_size]
                        self._arc_items = self._arc_items[self.batch_size :]
                        if self._arc_items:
                            self._arc_deadline = time.time() + self.flush_interval
                        break
                    self._cond.wait(timeout=remaining)
            if batch:
                self._send_arc_batch(batch)

    def _fav_loop(self) -> None:
        while True:
            item = self._fav_q.get()
            try:
                if item is None:
                    return
                path, key = item
                ok, err = self._send_fav(key)
                self._emit(path, "favorite", ok, err)
            finally:
                self._fav_q.task_done()

    def finish(self, timeout: float = 180.0) -> Dict[str, int]:
        """Сбрасывает все остатки и ждёт завершения всех операций. Идемпотентен."""
        with self._finish_lock:
            if self._finished:
                return dict(self.stats)
            self._finished = True

        deadline = time.time() + timeout
        with self._cond:
            self._closing = True
            self._cond.notify_all()

        self._arc_thread.join(timeout=max(1.0, deadline - time.time()))
        # Сентинелы ставятся ПОСЛЕ всех реальных элементов в FIFO очереди — воркеры обработают их последними
        for _ in self._fav_threads:
            self._fav_q.put(None)
        for t in self._fav_threads:
            remaining = deadline - time.time()
            if remaining <= 0:
                break
            t.join(timeout=remaining)
        return dict(self.stats)
