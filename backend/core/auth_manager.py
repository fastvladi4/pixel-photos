"""
OAuth2-менеджер токенов для Google Photos.

Поддерживает:
  * OAuth-авторизацию через собственный Google Cloud клиент (client_id/secret);
  * автоматическое обновление access token по refresh token;
  * ручную установку access token (например, извлечённого из Android-приложения);
  * хранение client_id/secret вместе с токенами (нужно для «чужих» refresh token).
"""

import json
import logging
import os
import threading
import time
from datetime import datetime
from typing import Dict, List, Optional
from urllib.parse import parse_qsl, urlencode

import requests

logger = logging.getLogger(__name__)


class AuthManager:
    TOKEN_URL = "https://oauth2.googleapis.com/token"
    AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"

    # Внутренний scope Google Photos Android-приложения (используется для
    # безлимитной загрузки через внутренний API, как в модуле UnlimitedGooglePhoto).
    INTERNAL_SCOPES = ["https://www.googleapis.com/auth/photos"]
    # Публичный scope Photos Library API (для справки / диагностики).
    OFFICIAL_SCOPES = ["https://www.googleapis.com/auth/photoslibrary.appendonly"]

    def __init__(
        self,
        client_id: str = None,
        client_secret: str = None,
        token_file: str = "data/tokens.json",
        credentials_file: str = "data/credentials.json",
        auth_data_file: str = "data/auth_data.txt",
    ):
        self.token_file = token_file
        self.credentials_file = credentials_file
        self.auth_data_file = auth_data_file
        self._lock = threading.RLock()
        self.last_refresh_error: Optional[str] = None

        self.client_id = client_id
        self.client_secret = client_secret
        if not self.client_id or not self.client_secret:
            self._load_credentials()

        self.access_token: Optional[str] = None
        self.refresh_token: Optional[str] = None
        self.expires_at: Optional[float] = None
        self.scopes: List[str] = list(self.INTERNAL_SCOPES)
        self.updated_at: Optional[str] = None
        self.auth_data: Optional[str] = None

        self._load_auth_data()
        self.load_tokens()

    # ------------------------------------------------------------------
    # Загрузка / сохранение
    # ------------------------------------------------------------------

    def _load_credentials(self) -> None:
        if os.path.exists(self.credentials_file):
            try:
                with open(self.credentials_file, "r", encoding="utf-8") as file:
                    creds = json.load(file)
                self.client_id = creds.get("client_id")
                self.client_secret = creds.get("client_secret")
                logger.info("Credentials загружены из файла")
            except Exception as exc:  # noqa: BLE001
                logger.error("Ошибка загрузки credentials: %s", exc)
        else:
            logger.debug("Файл credentials не найден (необязательно): %s", self.credentials_file)

    def set_credentials(self, client_id: str, client_secret: str) -> None:
        with self._lock:
            changed = bool(self.client_id and self.client_id != client_id)
            self.client_id = client_id
            self.client_secret = client_secret
            os.makedirs(os.path.dirname(self.credentials_file) or ".", exist_ok=True)
            with open(self.credentials_file, "w", encoding="utf-8") as file:
                json.dump({"client_id": client_id, "client_secret": client_secret}, file, indent=2)
            if changed and self.refresh_token:
                # Старый refresh token почти наверняка принадлежал другому клиенту.
                logger.warning("client_id изменён — старый refresh_token может не подойти")
            self.save_tokens()

    def load_tokens(self) -> bool:
        if not os.path.exists(self.token_file):
            logger.warning("Файл токенов не найден: %s", self.token_file)
            return False
        try:
            with open(self.token_file, "r", encoding="utf-8") as file:
                data = json.load(file)
            self.access_token = data.get("access_token")
            self.refresh_token = data.get("refresh_token")
            self.expires_at = data.get("expires_at")
            self.updated_at = data.get("updated_at")
            if data.get("scopes"):
                self.scopes = list(data["scopes"])
            # Если в tokens.json сохранены client_id/secret (например, от Android-клиента) —
            # используем их, чтобы refresh token работал.
            if data.get("client_id") and data.get("client_secret"):
                self.client_id = data["client_id"]
                self.client_secret = data["client_secret"]
            logger.info(
                "Токены загружены: access=%s refresh=%s",
                bool(self.access_token), bool(self.refresh_token),
            )
            return bool(self.access_token or self.refresh_token)
        except Exception as exc:  # noqa: BLE001
            logger.error("Ошибка загрузки токенов: %s", exc)
            return False

    def save_tokens(self) -> None:
        with self._lock:
            try:
                os.makedirs(os.path.dirname(self.token_file) or ".", exist_ok=True)
                data = {
                    "access_token": self.access_token,
                    "refresh_token": self.refresh_token,
                    "expires_at": self.expires_at,
                    "updated_at": datetime.now().isoformat(),
                    "scopes": self.scopes,
                }
                if self.client_id and self.client_secret:
                    data["client_id"] = self.client_id
                    data["client_secret"] = self.client_secret
                tmp_path = self.token_file + ".tmp"
                with open(tmp_path, "w", encoding="utf-8") as file:
                    json.dump(data, file, indent=2)
                os.replace(tmp_path, self.token_file)
                self.updated_at = data["updated_at"]
                logger.info("Токены сохранены в файл")
            except Exception as exc:  # noqa: BLE001
                logger.error("Ошибка сохранения токенов: %s", exc)

    # ------------------------------------------------------------------
    # Проверка / обновление
    # ------------------------------------------------------------------

    def is_token_expired(self) -> bool:
        if not self.access_token or not self.expires_at:
            return True
        return time.time() >= (float(self.expires_at) - 120)

    def refresh_access_token(self) -> bool:
        with self._lock:
            self.last_refresh_error = None
            if not self.refresh_token:
                self.last_refresh_error = "Refresh token отсутствует"
                logger.error(self.last_refresh_error)
                return False
            if not self.client_id or not self.client_secret:
                self.last_refresh_error = "Client ID или Client Secret не настроены"
                logger.error(self.last_refresh_error)
                return False

            try:
                logger.info("Обновление access token...")
                response = requests.post(
                    self.TOKEN_URL,
                    data={
                        "client_id": self.client_id,
                        "client_secret": self.client_secret,
                        "refresh_token": self.refresh_token,
                        "grant_type": "refresh_token",
                    },
                    timeout=15,
                )
            except Exception as exc:  # noqa: BLE001
                self.last_refresh_error = f"Сетевая ошибка обновления токена: {exc}"
                logger.error(self.last_refresh_error)
                return False

            if response.status_code == 200:
                token_data = response.json()
                self.access_token = token_data["access_token"]
                expires_in = int(token_data.get("expires_in", 3600))
                self.expires_at = time.time() + expires_in
                if token_data.get("refresh_token"):
                    self.refresh_token = token_data["refresh_token"]
                self.save_tokens()
                logger.info("Access token обновлён (действует %s сек.)", expires_in)
                return True

            try:
                error_data = response.json()
                error = error_data.get("error", "")
                description = error_data.get("error_description", "")
            except Exception:  # noqa: BLE001
                error, description = "", response.text[:300]
            self.last_refresh_error = f"{response.status_code}: {error} {description}".strip()
            logger.error("Ошибка обновления токена: %s", self.last_refresh_error)
            return False

    def get_valid_token(self, force_refresh: bool = False) -> Optional[str]:
        with self._lock:
            # Приоритетный режим — постоянная авторизация через auth_data
            # (master token Google-аккаунта, как в gpmc / UnlimitedGooglePhoto).
            if self.get_auth_data():
                if force_refresh or self.is_token_expired():
                    if not self._mint_from_auth_data():
                        return None
                return self.access_token

            if force_refresh or self.is_token_expired():
                if not self.refresh_token:
                    # Нет ни access token, ни refresh token — просто не авторизованы.
                    self.last_refresh_error = None
                    return None
                if not self.refresh_access_token():
                    # Если refresh не удался, но access token ещё не истёк — пробуем его.
                    if self.access_token and not force_refresh and self.expires_at and time.time() < float(self.expires_at):
                        return self.access_token
                    return None
            return self.access_token

    def invalidate_access_token(self) -> None:
        """Помечает access token истёкшим, чтобы следующий вызов его обновил."""
        with self._lock:
            self.expires_at = 0

    def set_tokens_manually(
        self,
        access_token: str,
        refresh_token: str = None,
        expires_in: int = 3600,
        client_id: str = None,
        client_secret: str = None,
        scopes: List[str] = None,
    ) -> None:
        """Устанавливает токены вручную. Не затирает существующий refresh token,
        если новый не передан."""
        with self._lock:
            self.access_token = access_token.strip()
            if self.access_token.lower().startswith("bearer "):
                self.access_token = self.access_token[7:].strip()
            if refresh_token:
                self.refresh_token = refresh_token.strip()
            if client_id:
                self.client_id = client_id.strip()
            if client_secret:
                self.client_secret = client_secret.strip()
            if scopes:
                self.scopes = list(scopes)
            self.expires_at = time.time() + int(expires_in)
            self.last_refresh_error = None
            self.save_tokens()
            logger.info("Токены установлены вручную")

    # ------------------------------------------------------------------
    # OAuth flow
    # ------------------------------------------------------------------

    def get_authorization_url(
        self,
        redirect_uri: str = "http://localhost:5000/oauth2callback",
        scopes: List[str] = None,
        login_hint: str = None,
    ) -> str:
        scopes = scopes or self.scopes or self.INTERNAL_SCOPES
        params = {
            "client_id": self.client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(scopes),
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "false",
        }
        if login_hint:
            params["login_hint"] = login_hint
        return f"{self.AUTH_URL}?{urlencode(params)}"

    def exchange_code_for_tokens(
        self,
        code: str,
        redirect_uri: str = "http://localhost:5000/oauth2callback",
        scopes: List[str] = None,
    ) -> bool:
        with self._lock:
            try:
                response = requests.post(
                    self.TOKEN_URL,
                    data={
                        "client_id": self.client_id,
                        "client_secret": self.client_secret,
                        "code": code,
                        "redirect_uri": redirect_uri,
                        "grant_type": "authorization_code",
                    },
                    timeout=15,
                )
            except Exception as exc:  # noqa: BLE001
                self.last_refresh_error = f"Сетевая ошибка обмена кода: {exc}"
                logger.error(self.last_refresh_error)
                return False

            if response.status_code != 200:
                self.last_refresh_error = f"OAuth error {response.status_code}: {response.text[:300]}"
                logger.error(self.last_refresh_error)
                return False

            token_data = response.json()
            self.access_token = token_data["access_token"]
            if token_data.get("refresh_token"):
                self.refresh_token = token_data["refresh_token"]
            self.expires_at = time.time() + int(token_data.get("expires_in", 3600))
            if scopes:
                self.scopes = list(scopes)
            if token_data.get("scope"):
                self.scopes = token_data["scope"].split()
            self.last_refresh_error = None
            self.save_tokens()
            logger.info("Токены получены через OAuth2 flow; scopes=%s", self.scopes)
            return True

    def clear_tokens(self) -> None:
        """Удаляет сохранённые токены (выход из аккаунта)."""
        with self._lock:
            self.access_token = None
            self.refresh_token = None
            self.expires_at = None
            self.last_refresh_error = None
            self.save_tokens()
            logger.info("Токены очищены")

    # ------------------------------------------------------------------
    # Постоянная авторизация через auth_data (master token)
    # ------------------------------------------------------------------

    def _load_auth_data(self) -> None:
        try:
            if self.auth_data_file and os.path.exists(self.auth_data_file):
                with open(self.auth_data_file, "r", encoding="utf-8") as file:
                    raw = file.read().strip()
                if raw:
                    self.auth_data = raw
                    logger.info("auth_data загружена из %s", self.auth_data_file)
        except Exception as exc:  # noqa: BLE001
            logger.error("Ошибка загрузки auth_data: %s", exc)

    @staticmethod
    def parse_auth_data(raw: str) -> Dict[str, str]:
        raw = (raw or "").strip()
        if not raw:
            return {}
        # auth_data может начинаться с любого поля (Email=, Token=, androidId=...).
        # Отрезаем префикс, только если строка скопирована с мусором перед полями
        # (например, строкой лога): ищем первый известный ключ.
        known_prefixes = ("androidId=", "Email=", "Token=", "app=")
        if not raw.startswith(known_prefixes):
            positions = [raw.find(key) for key in known_prefixes if raw.find(key) != -1]
            if positions:
                raw = raw[min(positions):]
        return dict(parse_qsl(raw, keep_blank_values=True))

    def get_auth_data(self) -> Optional[str]:
        with self._lock:
            # Если файл auth_data.txt появился после запуска сервера (например,
            # его сохранил mitmproxy-addon) — подхватываем его автоматически.
            if not self.auth_data and self.auth_data_file and os.path.exists(self.auth_data_file):
                try:
                    with open(self.auth_data_file, "r", encoding="utf-8") as file:
                        raw = file.read().strip()
                    if raw:
                        self.auth_data = raw
                        self.expires_at = 0  # заставит получить свежий токен
                        logger.info("auth_data подхвачена из %s", self.auth_data_file)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Не удалось прочитать auth_data: %s", exc)
            return self.auth_data

    def _mint_from_auth_data(self) -> bool:
        """Получает новый access token по auth_data через gpmc.Api."""
        with self._lock:
            if not self.auth_data:
                self.last_refresh_error = "auth_data отсутствует"
                return False
            try:
                from gpmc.api import Api  # ленивый импорт, чтобы не тянуть gpmc при импорте модуля

                api = Api(self.auth_data)
                token = api.bearer_token
                if not token:
                    raise RuntimeError("пустой токен в ответе Google")
                cache = api.auth_response_cache or {}
                expiry = cache.get("Expiry")
                self.access_token = token
                self.expires_at = float(expiry) if expiry and str(expiry).isdigit() else time.time() + 3600
                self.last_refresh_error = None
                self.save_tokens()
                logger.info("Access token получен по auth_data (действует до %s)",
                            datetime.fromtimestamp(self.expires_at).strftime("%H:%M:%S"))
                return True
            except Exception as exc:  # noqa: BLE001
                self.last_refresh_error = f"auth_data: {exc}"
                logger.error("Не удалось получить токен по auth_data: %s", exc)
                return False

    def set_auth_data(self, raw: str) -> Dict:
        """Сохраняет auth_data (строку вида androidId=...&Token=...) и проверяет её."""
        with self._lock:
            raw = (raw or "").strip()
            if not raw:
                raise ValueError("Пустая auth_data")
            parsed = self.parse_auth_data(raw)
            required = [
                "androidId", "Email", "Token", "service", "client_sig", "callerSig",
                "device_country", "lang", "sdk_version", "google_play_services_version",
                "oauth2_foreground",
            ]
            missing = [key for key in required if not parsed.get(key)]
            if missing:
                raise ValueError(
                    "auth_data выглядит неполной: нет полей " + ", ".join(missing) +
                    ". Нужна строка, начинающаяся с androidId=... и содержащая Token=..."
                )
            if "photos" not in parsed.get("service", "").lower():
                logger.warning("service в auth_data не содержит 'photos': %s", parsed.get("service"))

            # Проверяем, что Google принимает auth_data и выдаёт токен
            old_auth_data = self.auth_data
            self.auth_data = raw
            if not self._mint_from_auth_data():
                self.auth_data = old_auth_data
                raise ValueError(
                    "Google не принял auth_data: " + (self.last_refresh_error or "неизвестная ошибка")
                )

            os.makedirs(os.path.dirname(self.auth_data_file) or ".", exist_ok=True)
            tmp_path = self.auth_data_file + ".tmp"
            with open(tmp_path, "w", encoding="utf-8") as file:
                file.write(raw)
            os.replace(tmp_path, self.auth_data_file)
            self.save_tokens()
            logger.info("auth_data сохранена для %s", parsed.get("Email"))
            return self.get_status()

    def clear_auth_data(self) -> None:
        with self._lock:
            self.auth_data = None
            try:
                if self.auth_data_file and os.path.exists(self.auth_data_file):
                    os.remove(self.auth_data_file)
            except OSError as exc:
                logger.warning("Не удалось удалить auth_data: %s", exc)

    def logout(self) -> None:
        """Полный выход: удаляет токены и auth_data."""
        self.clear_tokens()
        self.clear_auth_data()
        logger.info("Выход из аккаунта выполнен")

    # ------------------------------------------------------------------
    # Статус
    # ------------------------------------------------------------------

    def is_authenticated(self) -> bool:
        return self.get_valid_token() is not None

    def get_status(self) -> Dict:
        with self._lock:
            now = time.time()
            expires_in = int(self.expires_at - now) if self.expires_at else None
            auth_data = self.get_auth_data()
            auth_parsed = self.parse_auth_data(auth_data) if auth_data else {}
            return {
                "authenticated": self.is_authenticated(),
                "has_access_token": bool(self.access_token),
                "has_refresh_token": bool(self.refresh_token),
                "has_credentials": bool(self.client_id and self.client_secret),
                "has_auth_data": bool(auth_data),
                "email": auth_parsed.get("Email"),
                "auth_data_service": auth_parsed.get("service"),
                "client_id": self.client_id,
                "expires_in": expires_in,
                "expires_at": self.expires_at,
                "updated_at": self.updated_at,
                "scopes": self.scopes,
                "last_refresh_error": self.last_refresh_error,
            }
