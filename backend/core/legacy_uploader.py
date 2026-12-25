"""
Загрузчик медиа в Google Photos через внутренний API Android-приложения.

4 этапа (как в захваченном трафике Google Photos для Pixel XL):
  1. pre-check по SHA-1
  2. init upload -> Location (upload session URL)
  3. PUT байтов файла -> 96-байтный file ID (поле 2 ответа, СЫРЫЕ байты)
  4. finalize -> привязка к библиотеке аккаунта с метаданными "Pixel XL"

Важно: ID из шага 3 нельзя парсить как вложенное protobuf-сообщение —
он передаётся в шаг 4 байт-в-байт.
"""

import logging
import threading
import time
from typing import Any, Dict, Optional

import requests

from .auth_manager import AuthManager
from ..utils.file_utils import get_media_metadata
from ..utils.protobuf_utils import (
    describe_fields,
    generate_binary_protobuf,
    get_bytes_field,
    get_varint_field,
    parse_fields,
)

logger = logging.getLogger(__name__)


class UploadError(Exception):
    """Ошибка загрузки с человекочитаемым описанием этапа."""


class GooglePhotosUploader:
    URL_PRE_CHECK = "https://photosdata-pa.googleapis.com/6439526531001121323/5084965799730810217"
    URL_INIT_UPLOAD = "https://photos.googleapis.com/data/upload/uploadmedia/background"
    URL_FINALIZE = "https://photosdata-pa.googleapis.com/6439526531001121323/16538846908252377752"

    # Заголовки Android-приложения Google Photos (Pixel XL, Android 9, app 49275856)
    USER_AGENT = (
        "com.google.android.apps.photos/49275856 (Linux; U; Android 9; ru_RU; "
        "Pixel XL; Build/PI; Cronet/108.0.5359.61) (gzip)"
    )

    MAGIC_HEADERS = {
        "x-goog-ext-174067345-bin": "CgIIAQ==",
        "x-goog-ext-173412678-bin": "CgcIAhClARgC",
        "x-goog-ext-353267353-bin": "IIvvBw==",
    }

    # Информация об устройстве, которая уходит в финализацию.
    # Именно эта часть даёт безлимит original quality (как модуль UnlimitedGooglePhoto).
    DEVICE_INFO = {3: "Pixel XL", 4: "Google", 5: 28}

    def __init__(self, auth_manager: AuthManager, timeout: int = 60):
        self.auth_manager = auth_manager
        self.timeout = timeout
        self._upload_lock = threading.Lock()
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": self.USER_AGENT,
            "Accept-Language": "ru-RU",
            "Accept-Encoding": "gzip, deflate",
        })

    # ------------------------------------------------------------------
    # Вспомогательное
    # ------------------------------------------------------------------

    def _auth_headers(self, force_refresh: bool = False) -> Dict[str, str]:
        token = self.auth_manager.get_valid_token(force_refresh=force_refresh)
        if not token:
            error = self.auth_manager.last_refresh_error or "нет валидного access token"
            raise UploadError(f"Авторизация недоступна: {error}")
        return {
            "Authorization": f"Bearer {token}",
            "x-auth-time": str(int(time.time() * 1000)),
        }

    @staticmethod
    def _format_google_error(content: bytes) -> str:
        """Достаёт код и текст ошибки из protobuf-ответа ESF."""
        if not content:
            return "пустой ответ"
        try:
            code = get_varint_field(content, 1)
            message = get_bytes_field(content, 2, required=False)
            text = message.decode("utf-8", errors="replace") if message else ""
            if code is not None or text:
                return f"code={code}: {text or '(без текста)'}"
        except Exception:  # noqa: BLE001
            pass
        try:
            return content.decode("utf-8", errors="replace")[:300]
        except Exception:  # noqa: BLE001
            return repr(content[:200])

    def _post_with_auth_retry(self, url: str, **kwargs) -> requests.Response:
        """POST с Bearer-токеном; при 401/403 один раз пробует обновить токен."""
        headers = dict(kwargs.pop("headers", {}))
        headers.update(self._auth_headers())
        response = self.session.post(url, headers=headers, **kwargs)
        if response.status_code in (401, 403):
            logger.warning("Получен %s — пробую обновить access token", response.status_code)
            self.auth_manager.invalidate_access_token()
            headers.update(self._auth_headers(force_refresh=True))
            response = self.session.post(url, headers=headers, **kwargs)
        return response

    # ------------------------------------------------------------------
    # Основной сценарий
    # ------------------------------------------------------------------

    def upload_media(self, file_path: str, folder_name: str = "Pictures") -> Dict[str, Any]:
        """Полный 4-этапный цикл. Возвращает словарь результата."""
        with self._upload_lock:
            return self._upload_media_locked(file_path, folder_name)

    def _upload_media_locked(self, file_path: str, folder_name: str = "Pictures") -> Dict[str, Any]:
        metadata = get_media_metadata(file_path)
        metadata["folder_name"] = folder_name or "Pictures"

        logger.info(
            "Загрузка %s: %s байт, %sx%s, %s, timestamp=%s, rotation=%s, sha1=%s",
            metadata["name"], metadata["file_size"], metadata["width"], metadata["height"],
            metadata["mime_type"], metadata["timestamp"], metadata["rotation"],
            metadata["sha1_base64"],
        )

        try:
            self._step_1_pre_check(metadata)
            upload_url = self._step_2_init_upload(metadata)
            file_id = self._step_3_upload_file(upload_url, metadata)
            self._step_4_finalize(file_id, metadata)
            return {
                "success": True,
                "file_name": metadata["name"],
                "file_id_hex": file_id.hex(),
                "file_id_length": len(file_id),
                "file_size": metadata["file_size"],
                "timestamp": metadata["timestamp"],
                "rotation": metadata["rotation"],
            }
        except UploadError as exc:
            logger.error("Ошибка загрузки %s: %s", metadata["name"], exc)
            return {"success": False, "file_name": metadata["name"], "error": str(exc)}
        except Exception as exc:  # noqa: BLE001
            logger.exception("Непредвиденная ошибка загрузки %s", metadata["name"])
            return {"success": False, "file_name": metadata["name"], "error": f"{type(exc).__name__}: {exc}"}

    # Совместимость со старым API
    def upload_photo(self, file_path: str, folder_name: str = "Pictures") -> bool:
        return bool(self.upload_media(file_path, folder_name).get("success"))

    # ------------------------------------------------------------------
    # Шаг 1
    # ------------------------------------------------------------------

    def _step_1_pre_check(self, metadata: Dict) -> bytes:
        logger.info("[1/4] Pre-check по SHA-1...")
        body = generate_binary_protobuf({
            1: {
                1: {1: metadata["sha1_hash"], 6: 1},
                2: {1: {}},
            }
        })
        response = self._post_with_auth_retry(
            self.URL_PRE_CHECK,
            headers={**self.MAGIC_HEADERS, "Content-Type": "application/x-protobuf"},
            data=body,
            timeout=self.timeout,
            allow_redirects=False,
        )
        if response.status_code != 200:
            raise UploadError(
                f"Шаг 1 (pre-check): HTTP {response.status_code} — {self._format_google_error(response.content)}"
            )
        logger.info("[1/4] OK; ответ: %s", describe_fields(response.content))
        return response.content

    # ------------------------------------------------------------------
    # Шаг 2
    # ------------------------------------------------------------------

    def _step_2_init_upload(self, metadata: Dict) -> str:
        logger.info("[2/4] Инициализация upload-сессии...")
        body = generate_binary_protobuf({
            1: 1,
            2: 1,
            3: 1,
            4: 2,
            5: metadata["width"],
            6: metadata["height"],
            7: metadata["file_size"],
            9: metadata["folder_name"],
        })
        headers = {
            **self.MAGIC_HEADERS,
            "Content-Type": "application/x-protobuf",
            "x-upload-content-length": str(metadata["file_size"]),
            "x-goog-hash": f"sha1={metadata['sha1_base64']}",
            "x-goog-upload-file-name": metadata["name"],
        }
        response = self._post_with_auth_retry(
            self.URL_INIT_UPLOAD,
            headers=headers,
            data=body,
            timeout=self.timeout,
            allow_redirects=False,
        )
        location = response.headers.get("Location")
        if response.status_code in (301, 302, 303, 307, 308) and location and "accounts.google.com" in location:
            raise UploadError(
                f"Шаг 2: сервер перенаправил на страницу входа Google — токен не принят ({location[:120]})"
            )
        if response.status_code != 200 or not location:
            raise UploadError(
                f"Шаг 2 (init upload): HTTP {response.status_code}, Location={'да' if location else 'нет'} — "
                f"{self._format_google_error(response.content)}"
            )
        logger.info("[2/4] OK; upload URL получен (%s...)", location[:70])
        return location

    # ------------------------------------------------------------------
    # Шаг 3
    # ------------------------------------------------------------------

    def _step_3_upload_file(self, upload_url: str, metadata: Dict) -> bytes:
        logger.info("[3/4] Отправка файла (%s байт)...", metadata["file_size"])
        size = metadata["file_size"]
        headers = {
            **self._auth_headers(),
            "Content-Length": str(size),
            "Content-Range": f"bytes 0-{size - 1}/{size}",
            "Content-Type": metadata["mime_type"],
        }
        # Файл отправляется потоково (не читаем целиком в память).
        with open(metadata["path"], "rb") as file_obj:
            response = self.session.put(
                upload_url,
                headers=headers,
                data=file_obj,
                timeout=max(self.timeout, 300),
                allow_redirects=False,
            )

        if response.status_code not in (200, 201):
            raise UploadError(
                f"Шаг 3 (PUT файла): HTTP {response.status_code} — {self._format_google_error(response.content)}"
            )

        # ВАЖНО: поле 2 — это сырые байты ID (обычно 96 байт), не protobuf-сообщение!
        try:
            fields = parse_fields(response.content)
        except Exception as exc:  # noqa: BLE001
            raise UploadError(f"Шаг 3: не удалось разобрать protobuf-ответ: {exc}") from exc

        file_id: Optional[bytes] = None
        for number, wire_type, value in fields:
            if number == 2 and wire_type == 2:
                file_id = value
        if not file_id:
            raise UploadError(
                f"Шаг 3: в ответе нет поля 2 (file ID); поля: {describe_fields(response.content)}"
            )
        logger.info(
            "[3/4] OK; получен file ID: %s байт, начало %s...",
            len(file_id), file_id[:12].hex(),
        )
        return file_id

    # ------------------------------------------------------------------
    # Шаг 4
    # ------------------------------------------------------------------

    @staticmethod
    def _build_processing_options() -> Dict:
        """Структура настроек обработки из захваченного запроса приложения."""
        return {
            1: {
                1: {}, 3: {}, 4: {},
                5: {1: {}, 2: {}, 3: {}, 4: {}, 5: {}, 7: {}},
                6: {}, 7: {2: {}},
                15: {}, 16: {}, 17: {}, 19: {}, 20: {},
                21: {5: {3: {}}, 6: {}},
                25: {}, 30: {2: {}}, 31: {}, 32: {},
                33: {1: {}}, 34: {}, 36: {}, 37: {}, 38: {}, 39: {}, 40: {}, 41: {},
            },
            5: {
                2: {
                    2: {3: {2: {}}, 4: {2: {}, 4: {}}},
                    4: {2: {2: 1}},
                    5: {2: {}},
                    6: 1,
                },
                3: {
                    2: {3: {}, 4: {}},
                    3: {2: {}, 3: {2: 1, 3: {}}},
                    4: {},
                    5: {2: {2: 1}},
                    7: {},
                },
                4: {2: {2: {}}},
                5: {1: {2: {3: {}, 4: {}}, 3: {2: {}, 3: {2: 1, 3: {}}}}, 3: 1},
            },
            8: {},
            9: {
                2: {}, 3: {1: {}, 2: {}},
                4: {
                    1: {
                        3: {
                            1: {
                                1: {5: {1: {}}, 6: {}, 7: {}},
                                2: {},
                                3: {1: {5: {1: {}}, 6: {}, 7: {}}, 2: {}},
                            }
                        },
                        4: {1: {2: {}}},
                    }
                },
            },
            11: {2: {}, 3: {}, 4: {2: {1: 1, 2: 2}}},
            12: {},
            14: {2: {}, 3: {}, 4: {2: {1: 1, 2: 2}}},
            15: {1: {}, 4: {}},
            17: {1: {}, 4: {}},
            19: {2: {}, 3: {}, 4: {2: {1: 1, 2: 2}}},
            21: {1: {}},
            22: {}, 23: {}, 24: {},
        }

    def _build_finalize_message(self, file_id: bytes, metadata: Dict) -> Dict:
        return {
            1: {
                1: {
                    1: {1: 2, 2: file_id},
                    2: metadata["name"],
                    3: metadata["sha1_hash"],
                    4: {1: int(metadata["timestamp"]), 2: 0},
                    7: 2,
                    8: self._build_processing_options(),
                    10: 1,
                    11: metadata.get("folder_name", "Pictures"),
                    17: int(metadata.get("rotation", 0)),
                    21: {1: 1729036, 2: 354000000},
                    28: 1,
                }
            },
            2: dict(self.DEVICE_INFO),
            3: [1, 3],
        }

    def _step_4_finalize(self, file_id: bytes, metadata: Dict) -> bytes:
        logger.info("[4/4] Финализация (привязка к аккаунту)...")
        message = self._build_finalize_message(file_id, metadata)
        body = generate_binary_protobuf(message)
        response = self._post_with_auth_retry(
            self.URL_FINALIZE,
            headers={**self.MAGIC_HEADERS, "Content-Type": "application/x-protobuf"},
            data=body,
            timeout=self.timeout,
            allow_redirects=False,
        )
        if response.status_code != 200:
            raise UploadError(
                f"Шаг 4 (finalize): HTTP {response.status_code} — {self._format_google_error(response.content)}"
            )
        logger.info("[4/4] OK; ответ: %s", describe_fields(response.content))
        return response.content

    # ------------------------------------------------------------------
    # Пакетная загрузка
    # ------------------------------------------------------------------

    def batch_upload(self, file_paths: list, folder_name: str = "Pictures", on_progress=None) -> Dict[str, Dict]:
        results: Dict[str, Dict] = {}
        total = len(file_paths)
        for index, file_path in enumerate(file_paths, 1):
            logger.info("Файл %s/%s: %s", index, total, file_path)
            result = self.upload_media(file_path, folder_name)
            results[file_path] = result
            if on_progress:
                try:
                    on_progress(index, total, file_path, bool(result.get("success")))
                except Exception:  # noqa: BLE001
                    pass
        return results
