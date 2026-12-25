"""
Лаунчер пункта контекстного меню Windows «Загрузить через Pixel Photos».

Запускается Проводником как `pythonw context_menu_launcher.py "%1"`.
При выделении нескольких файлов Проводник запускает несколько копий — скрипт собирает
их пути в один список за ~0.8 сек (через файловый лок msvcrt в %TEMP%) и открывает ОДНО
модальное окно в браузере пользователя по умолчанию.

Работает как с локальным сервером (127.0.0.1), так и с сервером в локальной сети:
если сервер не видит пути с этого ПК, файлы догружаются на сервер в staging-черновик.
"""

import ctypes
import json
import mimetypes
import os
import sys
import tempfile
import time
import uuid
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib import request as urlrequest
from urllib.error import URLError

MEDIA_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".heic", ".heif", ".tif", ".tiff", ".avif",
    ".mp4", ".mov", ".m4v", ".mkv", ".avi", ".3gp", ".webm", ".mts", ".m2ts", ".mpg", ".mpeg",
}


def is_media_file(name: str) -> bool:
    return Path(name).suffix.lower() in MEDIA_EXTENSIONS


def read_config() -> dict:
    override = os.environ.get("PIXEL_PHOTOS_CTX_CONFIG")
    if override:
        try:
            p = Path(override)
            if p.is_file():
                return json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            pass
    appdata = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
    cfg_path = appdata / "PixelPhotos" / "context_menu.json"
    try:
        if cfg_path.is_file():
            return json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        pass
    return {"server_url": "http://127.0.0.1:5000", "lan_key": ""}


def http_json(server: str, path: str, payload=None, method: str = "POST", key: str = "", timeout: int = 30):
    url = server.rstrip("/") + path
    data = json.dumps(payload or {}).encode("utf-8") if method != "GET" else None
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if key:
        headers["X-LAN-Key"] = key
    req = urlrequest.Request(url, data=data, headers=headers, method=method)
    with urlrequest.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def multipart_post(server: str, path: str, fields: dict, filename: str, file_path: str, key: str = "", timeout: int = 600):
    boundary = "----PixelPhotosCtx" + uuid.uuid4().hex
    body = bytearray()
    for k, v in fields.items():
        body += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n".encode("utf-8")
        body += str(v).encode("utf-8")
        body += b"\r\n"
    safe_name = filename.replace('"', "_")
    body += (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{safe_name}\"\r\n"
        f"Content-Type: {mimetypes.guess_type(filename)[0] or 'application/octet-stream'}\r\n\r\n"
    ).encode("utf-8")
    with open(file_path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            body += chunk
    body += f"\r\n--{boundary}--\r\n".encode("utf-8")

    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    if key:
        headers["X-LAN-Key"] = key
    req = urlrequest.Request(server.rstrip("/") + path, data=bytes(body), headers=headers, method="POST")
    with urlrequest.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def collect_multi_select_paths(initial_paths):
    """Объединяет одновременные вызовы Проводника (по 1 файлу) в единый список путей."""
    coord_dir = Path(tempfile.gettempdir()) / "pixel_photos_ctx"
    coord_dir.mkdir(parents=True, exist_ok=True)
    token = f"{os.getpid()}_{time.time_ns()}"
    req_file = coord_dir / f"req_{token}.json"
    tmp_file = coord_dir / f"req_{token}.tmp"
    tmp_file.write_text(json.dumps(list(initial_paths), ensure_ascii=False), encoding="utf-8")
    os.replace(tmp_file, req_file)

    lock_fd = os.open(str(coord_dir / "master.lock"), os.O_CREAT | os.O_RDWR, 0o666)
    is_master = False
    try:
        try:
            os.lseek(lock_fd, 0, 0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock_fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            is_master = True
        except OSError:
            is_master = False

        if not is_master:
            # Не мастер — мастер заберёт наш req_*.json
            time.sleep(0.05)
            return None

        # Ждём, пока Проводник запустит остальные копии для выделенных файлов
        start = time.time()
        last_count = -1
        last_change = time.time()
        deadline = start + 3.0
        while time.time() < deadline:
            time.sleep(0.25)
            files = list(coord_dir.glob("req_*.json"))
            if len(files) != last_count:
                last_count = len(files)
                last_change = time.time()
            elif time.time() - last_change >= 0.65 and time.time() - start >= 0.8:
                break

        merged = []
        seen = set()
        for f in sorted(coord_dir.glob("req_*.json"), key=lambda p: p.stat().st_mtime):
            try:
                paths = json.loads(f.read_text(encoding="utf-8"))
                for p in paths:
                    ap = os.path.abspath(str(p))
                    if ap not in seen and os.path.exists(ap):
                        seen.add(ap)
                        merged.append(ap)
            except Exception:  # noqa: BLE001
                pass
            try:
                f.unlink()
            except OSError:
                pass
        return merged
    finally:
        try:
            os.lseek(lock_fd, 0, 0)
            if is_master:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(lock_fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(lock_fd, fcntl.LOCK_UN)
        except Exception:  # noqa: BLE001
            pass
        try:
            os.close(lock_fd)
        except OSError:
            pass


def expand_missing_paths(missing_paths):
    """Возвращает ([(file_path, rel_dir)], [zip_paths]) для файлов/папок, недоступных серверу."""
    media_items = []
    zip_files = []
    for raw in missing_paths:
        p = Path(raw)
        if p.is_dir():
            for root, _dirs, files in os.walk(p):
                # Относительный путь от родителя выбранной папки: для C:\Photos\Trip\Sub -> Trip\Sub
                rel_dir = os.path.relpath(root, str(p.parent))
                for name in sorted(files):
                    fp = os.path.join(root, name)
                    ext = os.path.splitext(name)[1].lower()
                    if ext == ".zip":
                        zip_files.append(fp)
                    elif is_media_file(name):
                        media_items.append((fp, rel_dir))
        elif p.is_file():
            ext = p.suffix.lower()
            if ext == ".zip":
                zip_files.append(str(p))
            elif is_media_file(p.name):
                media_items.append((str(p), p.parent.name))
    return media_items, zip_files


def show_error_box(message: str) -> None:
    if os.name == "nt":
        try:
            ctypes.windll.user32.MessageBoxW(0, message, "Pixel Photos", 0x10)
            return
        except Exception:  # noqa: BLE001
            pass
    sys.stderr.write(message + "\n")


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    initial = [a for a in argv if a and not a.startswith("--")]
    if not initial:
        return 0
    paths = collect_multi_select_paths(initial)
    if paths is None:
        return 0  # не мастер-процесс
    if not paths:
        return 0

    cfg = read_config()
    server = (cfg.get("server_url") or "http://127.0.0.1:5000").rstrip("/")
    key = cfg.get("lan_key") or ""

    try:
        info = http_json(server, "/api/context/prepare", {"paths": paths}, key=key, timeout=30)
    except Exception as exc:  # noqa: BLE001
        show_error_box(
            f"Не удалось связаться с сервером Pixel Photos:\n{server}\n\n{exc}\n\n"
            "Проверьте, что сервер запущен (или откройте его веб-интерфейс вручную)."
        )
        return 1

    draft_id = info["draft_id"]
    if key:
        from urllib.parse import quote
        draft_url = f"{server}/?key={quote(key, safe='')}&draft={draft_id}"
    else:
        draft_url = f"{server}/?draft={draft_id}"
    # Сразу открываем окно с модальным окном загрузки — не заставляем пользователя ждать передачи по LAN
    try:
        webbrowser.open(draft_url)
    except Exception:  # noqa: BLE001
        pass

    missing = info.get("missing_paths") or []
    if not missing:
        return 0

    # Сервер не видит пути этого ПК (сервер на другом ПК в локалке) — догружаем файлы в черновик сервера
    media_items, zip_files = expand_missing_paths(missing)
    total = len(media_items) + len(zip_files)
    try:
        http_json(server, f"/api/context/draft/{draft_id}/expect", {"count": total}, key=key, timeout=15)
    except Exception:  # noqa: BLE001
        pass

    def upload_media_item(item):
        fp, rel_dir = item
        try:
            multipart_post(
                server, f"/api/context/draft/{draft_id}/file",
                {"rel_dir": rel_dir, "last_modified": str(int(os.path.getmtime(fp) * 1000))},
                os.path.basename(fp), fp, key=key, timeout=1800,
            )
            return True
        except Exception:  # noqa: BLE001
            http_json_safe_error(server, draft_id, os.path.basename(fp), key)
            return False

    def upload_zip_item(fp):
        try:
            multipart_post(
                server, f"/api/context/draft/{draft_id}/zip",
                {}, os.path.basename(fp), fp, key=key, timeout=1800,
            )
            return True
        except Exception:  # noqa: BLE001
            http_json_safe_error(server, draft_id, os.path.basename(fp), key)
            return False

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(upload_media_item, it) for it in media_items]
        futures += [pool.submit(upload_zip_item, zp) for zp in zip_files]
        for f in futures:
            try:
                f.result()
            except Exception:  # noqa: BLE001
                pass

    try:
        http_json(server, f"/api/context/draft/{draft_id}/finalize-upload", {}, key=key, timeout=15)
    except Exception:  # noqa: BLE001
        pass
    return 0


def http_json_safe_error(server, draft_id, name, key):
    try:
        http_json(server, f"/api/context/draft/{draft_id}/upload-error", {"name": name}, key=key, timeout=10)
    except Exception:  # noqa: BLE001
        pass


if __name__ == "__main__":
    raise SystemExit(main())
