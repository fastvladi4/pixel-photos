"""
Настройки приложения, изменяемые из веб-интерфейса (хранятся в data/app_settings.json).
"""

import json
import os
import threading
from typing import Dict

_LOCK = threading.RLock()

DEFAULT_SETTINGS: Dict = {
    "workers": 3,
    "album_mode": "per_folder",  # per_folder | single | none
    "archive": False,
    "favorite": False,
    "skip_uploaded": True,
    "recursive": True,
    "media_type": "all",  # all | image | video
    "lan_access": False,   # слушать 0.0.0.0 (доступ из локальной сети)
    "lan_key": "",         # необязательный ключ доступа для клиентов не с 127.0.0.1
}


def validate_settings(data: Dict, base: Dict = None) -> Dict:
    result = dict(DEFAULT_SETTINGS if base is None else base)
    data = data or {}

    if "workers" in data:
        try:
            result["workers"] = max(1, min(8, int(data["workers"])))
        except (TypeError, ValueError):
            pass
    if data.get("album_mode") in ("per_folder", "single", "none"):
        result["album_mode"] = data["album_mode"]
    if data.get("media_type") in ("all", "image", "video"):
        result["media_type"] = data["media_type"]
    for key in ("archive", "favorite", "skip_uploaded", "recursive", "lan_access"):
        if key in data:
            result[key] = bool(data[key])
    if "lan_key" in data:
        raw_key = str(data.get("lan_key") or "").strip()
        result["lan_key"] = "".join(ch for ch in raw_key if ch.isalnum() or ch in "-_")[:64]
    return result


def load_settings(path: str) -> Dict:
    with _LOCK:
        try:
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as file:
                    data = json.load(file)
                return validate_settings(data)
        except Exception:  # noqa: BLE001
            pass
        return dict(DEFAULT_SETTINGS)


def save_settings(path: str, updates: Dict) -> Dict:
    with _LOCK:
        current = load_settings(path)
        merged = validate_settings(updates, current)
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as file:
            json.dump(merged, file, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        return merged
