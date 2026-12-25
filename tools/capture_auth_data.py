"""
mitmproxy addon: автоматически ловит auth_data Google Photos и сохраняет в data/auth_data.txt.

Запуск (из папки google_photos_uploader):
    python -m mitmproxy.tools.main -s tools/capture_auth_data.py --listen-port 8080
или:
    mitmdump -s tools/capture_auth_data.py --listen-port 8080

На телефоне: proxy = IP компьютера:8080, сертификат mitmproxy установлен,
TrustMeAlready/LSPosed отключает pinning для Google Photos.
Затем выйдите из аккаунта в Google Photos и войдите снова (или очистите данные
приложения Google Photos) — в трафике появится запрос с телом, содержащим
auth%2Fphotos.native. Addon сохранит это тело в data/auth_data.txt.
"""

import logging
import os
from urllib.parse import unquote

from mitmproxy import http

logger = logging.getLogger("capture_auth_data")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_PATH = os.path.join(ROOT, "data", "auth_data.txt")


def _extract_auth_data(body: str):
    if "Token=" not in body or "Email=" not in body:
        return None
    decoded = unquote(body)
    if "photos.native" not in decoded and "plus.photos" not in decoded:
        return None
    known = ("androidId=", "Email=", "Token=", "app=")
    positions = [body.find(key) for key in known if body.find(key) != -1]
    if not positions:
        return None
    candidate = body[min(positions):].strip()
    # На всякий случай отрезаем возможный мусор после пробела/перевода строки
    candidate = candidate.split()[0]
    return candidate


class CaptureAuthData:
    def request(self, flow: http.HTTPFlow) -> None:
        if flow.request.method != "POST":
            return
        if "google" not in flow.request.pretty_host:
            return
        try:
            body = flow.request.get_text(strict=False) or ""
        except Exception:  # noqa: BLE001
            return
        auth_data = _extract_auth_data(body)
        if not auth_data:
            return
        os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
        with open(OUT_PATH, "w", encoding="utf-8") as file:
            file.write(auth_data)
        logger.info("auth_data перехвачена и сохранена в %s", OUT_PATH)
        logger.info("Теперь можно остановить mitmproxy и открыть приложение на localhost:5000")


addons = [CaptureAuthData()]
