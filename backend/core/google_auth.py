"""
Получение постоянной авторизации Google Photos из браузера (Embedded Setup).

Схема (та же, что в gotohp / PhotosBackup):
  1. Пользователь входит в Google на странице https://accounts.google.com/EmbeddedSetup
     и нажимает «I agree». Google ставит cookie `oauth_token` для accounts.google.com.
  2. Меняем oauth_token на Android master token через https://android.clients.google.com/auth
     (service=ac2dm, source=android).
  3. Собираем строку auth_data (credential) для пакета com.google.android.apps.photos
     с master token внутри. По ней gpmc получает access token для
     oauth2:...photos.native и работает без телефона и без mitmproxy.
"""

import logging
import secrets
import time
from typing import Dict, Tuple
from urllib.parse import urlencode

import requests

logger = logging.getLogger(__name__)

ANDROID_AUTH_URL = "https://android.clients.google.com/auth"
EMBEDDED_SETUP_URL = "https://accounts.google.com/EmbeddedSetup"

# Первопартийные подписи Android-пакетов (публичные константы)
PLAY_SERVICES_SIG = "38918a453d07199354f8b19af05ec6562ced5788"
PHOTOS_PACKAGE = "com.google.android.apps.photos"
PHOTOS_SIG = "24bb24c05e47e0aefa68a58a766179d9b613a600"
PHOTOS_SERVICE = (
    "oauth2:openid https://www.googleapis.com/auth/mobileapps.native "
    "https://www.googleapis.com/auth/photos.native"
)
GOOGLE_PLAY_SERVICES_VERSION = "240913000"


class GoogleAuthError(Exception):
    """Ошибка обмена oauth_token / проверки credential."""


def generate_android_id() -> str:
    """16 hex-символов (8 случайных байт), как в gotohp."""
    return secrets.token_hex(8)


def normalize_oauth_token(value: str) -> str:
    token = (value or "").strip()
    if token.startswith("oauth_token="):
        token = token[len("oauth_token="):]
    token = token.strip().strip('"').strip("'")
    if len(token) < 16 or len(token) > 8192 or any(ch in token for ch in "\r\n"):
        raise GoogleAuthError("Некорректный oauth_token: скопируйте значение cookie oauth_token целиком")
    return token


def _parse_key_values(body: str) -> Dict[str, str]:
    result: Dict[str, str] = {}
    for line in body.splitlines():
        line = line.strip()
        if not line or "=" not in line:
            continue
        key, value = line.split("=", 1)
        result[key] = value
    return result


def _post_auth(fields: list, timeout: int = 30) -> Dict[str, str]:
    """POST на auth-эндпоинт Google с повторами и запасным хостом.

    Возвращает Key=Value ответ. Кратковременные SSL/сетевые обрывы (SSLEOFError,
    ConnectionReset) повторяются; если android.clients.google.com недоступен,
    пробуем android.googleapis.com (тот же протокол, его использует gpmc).
    """
    body = urlencode(sorted(fields))
    headers = {
        "Accept-Encoding": "identity",
        "Content-Type": "application/x-www-form-urlencoded",
        "User-Agent": "GoogleAuth/1.4",
    }
    endpoints = [
        "https://android.clients.google.com/auth",
        "https://android.googleapis.com/auth",
    ]
    last_error = None
    response = None

    for endpoint in endpoints:
        for attempt in range(3):
            try:
                response = requests.post(
                    endpoint,
                    data=body,
                    headers=headers,
                    timeout=timeout,
                    allow_redirects=False,
                )
                last_error = None
                break
            except requests.exceptions.RequestException as exc:
                last_error = exc
                logger.warning(
                    "Сбой связи с %s (попытка %s/3): %s: %s",
                    endpoint, attempt + 1, type(exc).__name__, exc,
                )
                time.sleep(1.0 + attempt)
        if response is not None and last_error is None:
            break

    if response is None or last_error is not None:
        raise GoogleAuthError(
            f"Не удалось связаться с Google (проверьте интернет/VPN): {last_error}"
        ) from last_error

    if 300 <= response.status_code < 400:
        raise GoogleAuthError(
            f"Google перенаправил запрос (HTTP {response.status_code}) — oauth_token отклонён или устарел"
        )
    values = _parse_key_values(response.text or "")
    if response.status_code not in (200, 403):
        raise GoogleAuthError(f"Google вернул HTTP {response.status_code}: {response.text[:200]}")
    if values.get("Error"):
        code = values["Error"]
        messages = {
            "BadAuthentication": "oauth_token недействителен или уже использован — пройдите вход в Google заново",
            "NeedsBrowser": "Google требует заново пройти вход в браузере (Embedded Setup)",
            "MissingDroidguard": "Google отклонил проверку устройства",
        }
        detail = messages.get(code, f"ошибка Google: {code}")
        if values.get("ErrorDetail"):
            detail += f" ({values['ErrorDetail']})"
        raise GoogleAuthError(detail)
    return values


def exchange_oauth_token(oauth_token: str, android_id: str = None) -> Tuple[str, str, str]:
    """Меняет oauth_token из EmbeddedSetup на (email, master_token, android_id)."""
    oauth_token = normalize_oauth_token(oauth_token)
    android_id = android_id or generate_android_id()
    fields = [
        ("accountType", "HOSTED_OR_GOOGLE"),
        ("Email", "oauth-token@example.com"),  # заглушка, реальный email придёт в ответе
        ("has_permission", "1"),
        ("add_account", "1"),
        ("ACCESS_TOKEN", "1"),
        ("Token", oauth_token),
        ("service", "ac2dm"),
        ("source", "android"),
        ("androidId", android_id),
        ("device_country", "us"),
        ("operatorCountry", "us"),
        ("lang", "en"),
        ("sdk_version", "17"),
        ("google_play_services_version", GOOGLE_PLAY_SERVICES_VERSION),
        ("client_sig", PLAY_SERVICES_SIG),
        ("callerSig", PLAY_SERVICES_SIG),
        ("droidguard_results", "dummy123"),
    ]
    values = _post_auth(fields)
    master_token = values.get("Token", "")
    email = values.get("Email", "").strip()
    if not master_token:
        raise GoogleAuthError("Google не вернул master token (oauth_token, вероятно, устарел)")
    if "@" not in email:
        raise GoogleAuthError("Google не вернул email аккаунта")
    return email, master_token, android_id


def build_photos_credential(email: str, master_token: str, android_id: str) -> str:
    """Собирает строку auth_data для gpmc (как url.Values.Encode() в gotohp)."""
    fields = [
        ("androidId", android_id),
        ("app", PHOTOS_PACKAGE),
        ("callerPkg", PHOTOS_PACKAGE),
        ("callerSig", PHOTOS_SIG),
        ("client_sig", PHOTOS_SIG),
        ("device_country", "us"),
        ("Email", email),
        ("google_play_services_version", GOOGLE_PLAY_SERVICES_VERSION),
        ("lang", "en_US"),
        ("oauth2_foreground", "1"),
        ("operatorCountry", "us"),
        ("sdk_version", "33"),
        ("service", PHOTOS_SERVICE),
        ("source", "android"),
        ("Token", master_token),
    ]
    return urlencode(sorted(fields))


def oauth_token_to_auth_data(oauth_token: str) -> Tuple[str, str]:
    """Полный цикл: oauth_token -> (auth_data, email)."""
    email, master_token, android_id = exchange_oauth_token(oauth_token)
    return build_photos_credential(email, master_token, android_id), email


def validate_photos_credential(auth_data: str, timeout: int = 30) -> None:
    """Проверяет, что credential даёт токен и доступ к внутреннему API Photos."""
    from gpmc.api import Api  # ленивый импорт

    try:
        api = Api(auth_data, timeout=timeout)
        token = api.bearer_token
        if not token:
            raise GoogleAuthError("Google не выдал access token по credential")
        # Проверяем доступ к API (поиск по заведомо несуществующему SHA-1)
        api.find_remote_media_by_hash(b"\x00" * 20)
    except GoogleAuthError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise GoogleAuthError(f"Google Photos API отклонил credential: {exc}") from exc
