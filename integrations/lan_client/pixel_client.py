#!/usr/bin/env python3
"""
Pixel Photos — лёгкий клиент для ПК в локальной сети (LAN Client Agent).

Работает на чистом Python 3.10+ (только стандартная библиотека, pip не нужен).
Устанавливается на ПК пользователя (например, на ПК jwadow), тогда как сам сервер
Pixel Photos с авторизованным Google-аккаунтом стоит на другом ПК в локалке.

Возможности:
1) send <пути...> — быстрая передача файлов/папок/ZIP по LAN на сервер (через /api/ingest):
   клиент отдаёт файлы параллельно (по умолчанию 4 потока) и не ждёт заливки в Google —
   сервер ставит их в свою фоновую очередь и грузит в Google сам.
2) send-modal <пути...> — открывает модальное окно загрузки на сервере в браузере этого ПК
   с выбранными файлами (догружает недоступные серверу файлы в черновик и открывает окно).
3) watch — фоновый режим «горячих папок»: следит за папками из client.json и автоматически
   отправляет новые фото/видео на сервер в Архив и/или в альбом по имени папки.
"""

import argparse
import ctypes
import json
import mimetypes
import os
import sys
import threading
import time
import uuid
import webbrowser
from concurrent.futures import ThreadPoolExecutor, as_completed
from http.client import HTTPException
from pathlib import Path
from urllib import error as urlerror
from urllib import request as urlrequest

MEDIA_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".heic", ".heif", ".tif", ".tiff", ".avif",
    ".mp4", ".mov", ".m4v", ".mkv", ".avi", ".3gp", ".webm", ".mts", ".m2ts", ".mpg", ".mpeg",
}


def app_dir() -> Path:
    appdata = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
    d = appdata / "PixelPhotosClient"
    d.mkdir(parents=True, exist_ok=True)
    return d


def config_path() -> Path:
    return app_dir() / "client.json"


def log_path() -> Path:
    return app_dir() / "client.log"


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    try:
        with open(log_path(), "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:  # noqa: BLE001
        pass
    if sys.stdout and sys.stdin and sys.stdin.isatty():
        try:
            print(line, flush=True)
        except Exception:  # noqa: BLE001
            pass


def load_config() -> dict:
    defaults = {
        "server": "http://127.0.0.1:5000",
        "lan_key": "",
        "workers": 4,
        "archive": True,
        "favorite": False,
        "album_from_parent": True,
        "watch_folders": [],
        "sync_existing": False,
        "start_after": time.time(),
    }
    try:
        p = config_path()
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                defaults.update(data)
    except Exception as exc:  # noqa: BLE001
        log(f"Ошибка чтения конфига: {exc}")
    return defaults


def save_config(cfg: dict) -> None:
    p = config_path()
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def headers_for(cfg: dict, json_body: bool = True) -> dict:
    h = {}
    if json_body:
        h["Content-Type"] = "application/json; charset=utf-8"
    if cfg.get("lan_key"):
        h["X-LAN-Key"] = cfg["lan_key"]
    return h


def api_json(cfg: dict, method: str, path: str, payload=None, timeout: int = 60) -> dict:
    server = cfg["server"].rstrip("/")
    data = json.dumps(payload or {}).encode("utf-8") if method != "GET" else None
    req = urlrequest.Request(server + path, data=data, headers=headers_for(cfg, True), method=method)
    with urlrequest.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def api_multipart(cfg: dict, path: str, fields: dict, file_path: str, timeout: int = 3600) -> dict:
    boundary = "----PixelClient" + uuid.uuid4().hex
    filename = os.path.basename(file_path)
    # Безопасный заголовок filename: кодируем UTF-8 (как делает браузер в multipart)
    disp_name = filename.replace('"', "_")
    head = bytearray()
    for k, v in fields.items():
        head += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{str(v)}\r\n".encode("utf-8")
    mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    head += f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{disp_name}\"\r\nContent-Type: {mime}\r\n\r\n".encode("utf-8")
    tail = f"\r\n--{boundary}--\r\n".encode("utf-8")
    size = os.path.getsize(file_path)
    total_len = len(head) + size + len(tail)

    # Отправляем потоково (без чтения гигабайтного видео целиком в RAM клиента)
    import http.client
    from urllib.parse import urlparse
    u = urlparse(cfg["server"].rstrip("/") + path)
    conn_cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
    host = u.hostname
    port = u.port or (443 if u.scheme == "https" else 80)
    full_path = (u.path or "") + (("?" + u.query) if u.query else "")
    conn = conn_cls(host, port, timeout=timeout)
    try:
        conn.putrequest("POST", full_path)
        hdrs = headers_for(cfg, False)
        hdrs["Content-Type"] = f"multipart/form-data; boundary={boundary}"
        hdrs["Content-Length"] = str(total_len)
        for k, v in hdrs.items():
            conn.putheader(k, v)
        conn.endheaders()
        conn.send(bytes(head))
        with open(file_path, "rb") as f:
            while True:
                chunk = f.read(512 * 1024)
                if not chunk:
                    break
                conn.send(chunk)
        conn.send(tail)
        resp = conn.getresponse()
        raw = resp.read()
        if resp.status >= 400:
            raise RuntimeError(f"HTTP {resp.status}: {raw[:300].decode('utf-8', errors='replace')}")
        return json.loads(raw.decode("utf-8"))
    finally:
        conn.close()


def is_media(name: str) -> bool:
    return Path(name).suffix.lower() in MEDIA_EXTENSIONS


def scan_local_inputs(inputs):
    """Возвращает (items=[(path, rel_dir)], zip_files=[path]) по выбранным файлам/папкам на этом ПК."""
    items = []
    zips = []
    for raw in inputs:
        p = Path(raw.strip().strip('"'))
        if not p.exists():
            log(f"[ПРОПУСК] Не найдено: {p}")
            continue
        if p.is_dir():
            for root, _dirs, files in os.walk(p):
                rel_dir = os.path.relpath(root, str(p.parent))
                for name in sorted(files):
                    ext = os.path.splitext(name)[1].lower()
                    fp = os.path.join(root, name)
                    if ext == ".zip":
                        zips.append(fp)
                    elif is_media(name):
                        items.append((fp, rel_dir))
        elif p.is_file():
            if p.suffix.lower() == ".zip":
                zips.append(str(p))
            elif is_media(p.name):
                items.append((str(p), p.parent.name))
    return items, zips


def _to_bool_flag(s: str, default):
    if s is None:
        return default
    return str(s).lower() in ("1", "true", "yes", "on")


def send_paths(inputs, cfg: dict, archive=None, favorite=None, album_name="", album_from_folder=True, wait=False, items_override=None) -> dict:
    """Быстрая конвейерная отправка на сервер через /api/ingest (LAN без пачек-ожиданий)."""
    if items_override is not None:
        items, zips = list(items_override), []
    else:
        items, zips = scan_local_inputs(inputs)
    if not items and not zips:
        raise RuntimeError("В указанных путях не найдено фото или видео.")

    # ZIP отправляем на сервер как файл? /api/ingest принимает только медиа.
    # Поэтому ZIP распаковываем локально только если они есть? Нет — лучше сказать пользователю
    # использовать модальное окно (там ZIP распакует сервер) либо предварительно распаковать в temp.
    extra_dirs = []
    if zips:
        import shutil
        import tempfile
        import zipfile
        for zp in zips:
            tmp_d = tempfile.mkdtemp(prefix="pp_client_zip_")
            extra_dirs.append(tmp_d)
            try:
                with zipfile.ZipFile(zp) as zf:
                    for info in zf.infolist():
                        if info.is_dir():
                            continue
                        clean_rel = info.filename.replace("\\", "/")
                        base = os.path.basename(clean_rel)
                        if not base or not is_media(base) or base.startswith("._") or "__MACOSX" in clean_rel.split("/"):
                            continue
                        rel_parts = [seg for seg in clean_rel.split("/")[:-1] if seg and seg not in (".", "..")]
                        target_dir = Path(tmp_d).joinpath(*rel_parts)
                        target_dir.resolve().relative_to(Path(tmp_d).resolve())
                        target_dir.mkdir(parents=True, exist_ok=True)
                        target = target_dir / base
                        with zf.open(info) as src, open(target, "wb") as dst:
                            dst.write(src.read())
                        rel = str(Path(target).parent.relative_to(tmp_d))
                        items.append((str(target), Path(zp).stem if rel in (".", "") else rel.replace("\\", "/")))
            except Exception as exc:  # noqa: BLE001
                log(f"Ошибка распаковки ZIP {zp}: {exc}")

    total = len(items)
    start_res = api_json(cfg, "POST", "/api/ingest/start", {
        "expected_total": total,
        "workers": int(cfg.get("workers") or 4),
        "album_mode": "per_folder" if album_from_folder else ("single" if album_name else "none"),
        "album_name": album_name or "Files",
        "archive": bool(cfg.get("archive") if archive is None else archive),
        "favorite": bool(cfg.get("favorite") if favorite is None else favorite),
    }, timeout=30)
    sid = start_res["session"]["id"]
    workers = max(1, min(8, int(cfg.get("workers") or 4)))
    log(f"Начинаю передачу на сервер {cfg['server']}: файлов {total}, потоков {workers}, сессия {sid}")

    sent = 0
    sent_bytes = 0
    errors = 0
    lock = threading.Lock()
    t0 = time.time()

    arc_val = bool(cfg.get("archive")) if archive is None else bool(archive)
    fav_val = bool(cfg.get("favorite")) if favorite is None else bool(favorite)

    def _one(it):
        fp, rel_dir = it
        use_album = album_name if album_name else (os.path.basename(str(rel_dir).replace("\\", "/").rstrip("/")) if album_from_folder and rel_dir else "")
        fields = {
            "album_name": use_album,
            "rel_dir": rel_dir,
            "archive": "1" if arc_val else "0",
            "favorite": "1" if fav_val else "0",
            "last_modified": str(int(os.path.getmtime(fp) * 1000)),
        }
        api_multipart(cfg, f"/api/ingest/{sid}/file", fields, fp, timeout=3600)
        return fp, os.path.getsize(fp)

    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = {pool.submit(_one, it): it for it in items}
            for fut in as_completed(futs):
                fp = futs[fut][0]
                try:
                    _, sz = fut.result()
                    with lock:
                        sent += 1
                        sent_bytes += sz
                except Exception as exc:  # noqa: BLE001
                    with lock:
                        errors += 1
                    log(f"[ОШИБКА] Передача {os.path.basename(fp)}: {exc}")
                done = sent + errors
                if done % 5 == 0 or done == total:
                    dt = max(0.1, time.time() - t0)
                    mbps = (sent_bytes / (1024 * 1024)) * 8 / dt
                    print(f"\rПередача на сервер (LAN): {done}/{total}, объём {sent_bytes/(1024*1024):.1f} МБ, ~{mbps:.0f} Мбит/с   ", end="", flush=True)
        print()
        seal = api_json(cfg, "POST", f"/api/ingest/{sid}/seal", {}, timeout=60)
        sess = seal["session"]
        log(f"Передано на сервер: {sent}, ошибок передачи: {errors}. Сервер ставит файлы в очередь и продолжает заливку в Google в фоне.")

        if wait:
            deadline = time.time() + 24 * 3600
            while time.time() < deadline:
                st = api_json(cfg, "GET", f"/api/ingest/{sid}", timeout=20)["session"]
                print(f"\rЗагрузка в Google Photos: {st['done']}/{st['total']} (успешно {st['success']}, ошибок {st['failed']})   ", end="", flush=True)
                if st["status"] in ("done", "cancelled", "error"):
                    print()
                    break
                time.sleep(2.0)
        return sess
    finally:
        for d in extra_dirs:
            try:
                import shutil
                shutil.rmtree(d, ignore_errors=True)
            except Exception:  # noqa: BLE001
                pass


# ---------------------------------------------------------------------------
# Фоновый режим watch (горячие папки на этом ПК -> сервер в локалке)
# ---------------------------------------------------------------------------

class FolderWatcher:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.watch_dirs = [Path(p).resolve() for p in (cfg.get("watch_folders") or []) if p]
        self.start_after = float(cfg.get("start_after") or time.time())
        self.sync_existing = bool(cfg.get("sync_existing"))
        self.seen_sizes = {}  # path -> (size, mtime) недавно увиденных (для стабильности записи)
        self.pending_batch = []
        self.last_flush = time.time()
        self.lock = threading.Lock()
        self.state_path = app_dir() / "client_state.json"
        self.uploaded = self._load_state()

    def _load_state(self) -> set:
        try:
            if self.state_path.exists():
                data = json.loads(self.state_path.read_text(encoding="utf-8"))
                return set(data.get("uploaded", [])[-50000:])
        except Exception:  # noqa: BLE001
            pass
        return set()

    def _save_state(self) -> None:
        try:
            tmp = self.state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"uploaded": list(self.uploaded)[-50000:]}, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.state_path)
        except Exception:  # noqa: BLE001
            pass

    def key_for(self, path: str, st) -> str:
        return f"{os.path.abspath(path)}|{st.st_size}|{int(st.st_mtime)}"

    def scan_once(self) -> None:
        now = time.time()
        with self.lock:
            for w in self.watch_dirs:
                if not w.is_dir():
                    continue
                for root, _dirs, files in os.walk(w):
                    for name in files:
                        if not is_media(name):
                            continue
                        fp = os.path.join(root, name)
                        try:
                            st = os.stat(fp)
                        except OSError:
                            continue
                        if st.st_size <= 0:
                            continue
                        key = self.key_for(fp, st)
                        if key in self.uploaded:
                            continue
                        if not self.sync_existing and st.st_mtime < self.start_after - 1:
                            continue
                        # Проверка, что файл дописался (размер не меняется между двумя сканами)
                        prev = self.seen_sizes.get(fp)
                        if prev and prev == (st.st_size, st.st_mtime):
                            self.seen_sizes.pop(fp, None)
                            self.pending_batch.append((fp, Path(root).name, key, st.st_mtime))
                        else:
                            self.seen_sizes[fp] = (st.st_size, st.st_mtime)

            if self.pending_batch and (len(self.pending_batch) >= 10 or now - self.last_flush >= 8):
                batch = self.pending_batch
                self.pending_batch = []
                self.last_flush = now
                entries = []
                keys = []
                for fp, parent_name, key, mt in batch:
                    entries.append((fp, parent_name))
                    keys.append(key)
                try:
                    # Вся пачка за тик — одной сессией приёма (параллельные потоки внутри JobManager на сервере)
                    send_paths(
                        [], self.cfg, archive=self.cfg.get("archive"), favorite=self.cfg.get("favorite"),
                        album_from_folder=True, wait=False, items_override=entries,
                    )
                    for k in keys:
                        self.uploaded.add(k)
                    self._save_state()
                except Exception as exc:  # noqa: BLE001
                    log(f"Ошибка watch-отправки пачки ({len(entries)} файлов): {exc}")


def watch_loop(cfg: dict) -> int:
    watcher = FolderWatcher(cfg)
    cfg_mtime = config_path().stat().st_mtime if config_path().exists() else 0
    log(f"Watch запущен. Папки: {watcher.watch_dirs}, сервер: {cfg['server']}")
    while True:
        try:
            time.sleep(3.0)
            if config_path().exists():
                mt = config_path().stat().st_mtime
                if mt != cfg_mtime:
                    cfg_mtime = mt
                    cfg = load_config()
                    watcher = FolderWatcher(cfg)
                    log(f"Конфиг клиента перечитан. Папки: {watcher.watch_dirs}")
            watcher.scan_once()
        except KeyboardInterrupt:
            return 0
        except Exception as exc:  # noqa: BLE001
            log(f"Ошибка watch-цикла: {exc}")
            time.sleep(5.0)


def _pid_alive(pid: int) -> bool:
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    handle = ctypes.windll.kernel32.OpenProcess(0x00100000, False, int(pid))
    if not handle:
        return False
    try:
        return ctypes.windll.kernel32.WaitForSingleObject(handle, 0) != 0
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Pixel Photos LAN Client — отправка медиа на сервер в локальной сети")
    parser.add_argument("command", choices=["send", "send-modal", "watch", "install", "status"])
    parser.add_argument("paths", nargs="*", help="Файлы, папки или ZIP для отправки")
    parser.add_argument("--server", help="URL сервера, например http://192.168.1.50:5000")
    parser.add_argument("--lan-key", default=None, help="Ключ доступа LAN (если задан на сервере)")
    parser.add_argument("--archive", action="store_true", help="Добавлять в Архив")
    parser.add_argument("--favorite", action="store_true", help="Добавлять в Избранное")
    parser.add_argument("--album", default="", help="Фиксированное имя альбома")
    parser.add_argument("--watch-folder", action="append", default=[], help="Папка для горячего слежения (можно несколько)")
    parser.add_argument("--wait", action="store_true", help="Ждать завершения загрузки в Google Photos")
    args = parser.parse_args(argv)

    cfg = load_config()
    if args.server:
        cfg["server"] = args.server.strip().rstrip("/")
    if args.lan_key is not None:
        cfg["lan_key"] = args.lan_key
    if args.watch_folder:
        cfg["watch_folders"] = [os.path.abspath(p) for p in args.watch_folder]

    if args.command == "install":
        for p in cfg.get("watch_folders") or []:
            if not Path(p).is_dir():
                print(f"[ОШИБКА] Папка не существует: {p}")
                return 1
        save_config(cfg)
        print(f"Конфиг сохранён: {config_path()}")
        # Регистрируем ПКМ отправки на LAN-сервер в HKCU этого ПК
        try:
            import winreg
            pyw = Path(sys.executable).with_name("pythonw.exe")
            if not pyw.is_file():
                pyw = Path(sys.executable)
            script = os.path.abspath(__file__)
            for base_key in (r"Software\Classes\*\shell\PixelPhotosLan", r"Software\Classes\Directory\shell\PixelPhotosLan"):
                k = winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, base_key, 0, winreg.KEY_SET_VALUE)
                winreg.SetValueEx(k, "", 0, winreg.REG_SZ, "Загрузить через Pixel Photos (сервер в сети)")
                winreg.SetValueEx(k, "Icon", 0, winreg.REG_SZ, str(pyw))
                winreg.CloseKey(k)
                ck = winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, base_key + r"\command", 0, winreg.KEY_SET_VALUE)
                winreg.SetValueEx(ck, "", 0, winreg.REG_SZ, f'"{pyw}" "{script}" send-modal "%1"')
                winreg.CloseKey(ck)
            print("Добавлен пункт в меню ПКМ: «Загрузить через Pixel Photos (сервер в сети)»")
        except Exception as exc:  # noqa: BLE001
            print(f"ПКМ не удалось зарегистрировать (не критично): {exc}")
        print("Установка завершена. Можно пользоваться ПКМ или командами send / watch.")
        return 0

    if args.command == "watch":
        pid_path = app_dir() / "client.pid"
        try:
            if pid_path.exists():
                old = int(pid_path.read_text().strip())
                if old != os.getpid() and _pid_alive(old):
                    log(f"Watch уже запущен (PID {old}) — выход")
                    return 0
        except Exception:  # noqa: BLE001
            pass
        pid_path.write_text(str(os.getpid()), encoding="ascii")
        try:
            return watch_loop(cfg)
        finally:
            pid_path.unlink(missing_ok=True)

    if args.command == "status":
        try:
            st = api_json(cfg, "GET", "/api/auth/status", timeout=10)
            print(json.dumps({"server": cfg["server"], "reachable": True, "auth": st}, ensure_ascii=False, indent=2))
            return 0
        except Exception as exc:  # noqa: BLE001
            print(json.dumps({"server": cfg["server"], "reachable": False, "error": str(exc)}, ensure_ascii=False, indent=2))
            return 1

    if not args.paths:
        print("Укажите хотя бы один путь к файлу или папке.")
        return 1

    if args.command == "send":
        try:
            send_paths(
                args.paths, cfg,
                archive=True if args.archive else None,
                favorite=True if args.favorite else None,
                album_name=args.album,
                album_from_folder=not bool(args.album),
                wait=args.wait,
            )
            return 0
        except Exception as exc:  # noqa: BLE001
            log(f"Ошибка send: {exc}")
            print(f"Ошибка: {exc}")
            return 1

    if args.command == "send-modal":
        # Используем тот же механизм, что и ПКМ лаунчер: черновик на сервере + модалка в браузере этого ПК
        script_dir = Path(__file__).resolve().parent
        repo_root = script_dir.parents[1] if (script_dir.parent.name == "integrations") else None
        try:
            resp = api_json(cfg, "POST", "/api/context/prepare", {"paths": args.paths}, timeout=30)
            did = resp["draft_id"]
            webbrowser.open(f"{cfg['server'].rstrip('/')}/?draft={did}")
            # Для LAN-сервера пути этого ПК серверу не видны — передаём их в черновик
            import importlib.util
            launcher_candidates = [
                script_dir / "context_menu_launcher.py",
                (repo_root / "integrations" / "windows" / "context_menu_launcher.py") if repo_root else None,
                app_dir() / "context_menu_launcher.py",
            ]
            launcher_path = next((p for p in launcher_candidates if p and p.is_file()), None)
            if launcher_path is None:
                log("Не найден context_menu_launcher.py рядом с клиентом")
                return 1
            spec = importlib.util.spec_from_file_location("ctx_launcher", str(launcher_path))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            missing = resp.get("missing_paths") or []
            if missing:
                media_items, zip_files = mod.expand_missing_paths(missing)
                api_json(cfg, "POST", f"/api/context/draft/{did}/expect", {"count": len(media_items) + len(zip_files)}, timeout=15)
                futs = []
                with ThreadPoolExecutor(max_workers=4) as pool:
                    for fp, rel in media_items:
                        futs.append(pool.submit(mod.multipart_post, cfg["server"], f"/api/context/draft/{did}/file",
                                               {"rel_dir": rel, "last_modified": str(int(os.path.getmtime(fp) * 1000))},
                                               os.path.basename(fp), fp, cfg.get("lan_key") or ""))
                    for zp in zip_files:
                        futs.append(pool.submit(mod.multipart_post, cfg["server"], f"/api/context/draft/{did}/zip",
                                               {}, os.path.basename(zp), zp, cfg.get("lan_key") or ""))
                for fut in futs:
                    try:
                        fut.result()
                    except Exception as exc:  # noqa: BLE001
                        log(f"Ошибка загрузки файла в черновик: {exc}")
                api_json(cfg, "POST", f"/api/context/draft/{did}/finalize-upload", {}, timeout=15)
            return 0
        except Exception as exc:  # noqa: BLE001
            log(f"Ошибка send-modal: {exc}")
            return 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
