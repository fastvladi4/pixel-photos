"""
Вход в Google через настоящее окно Chrome (Playwright) на странице Embedded Setup.

Пользователь просто выбирает аккаунт и вводит пароль в открывшемся окне Chrome.
После нажатия «I agree» Google выставляет cookie oauth_token, мы автоматически
забираем его, меняем на master token и сохраняем auth_data. Телефон, эмулятор и
mitmproxy не нужны.
"""

import logging
import os
import shutil
import tempfile
import threading
import time
from typing import Dict, Optional

from .google_auth import (
    EMBEDDED_SETUP_URL,
    GoogleAuthError,
    oauth_token_to_auth_data,
    validate_photos_credential,
)

logger = logging.getLogger(__name__)


class BrowserLoginManager:
    """Управляет одноразовым входом через браузер (Chrome)."""

    def __init__(self, auth_manager, timeout: int = 600):
        self.auth_manager = auth_manager
        self.timeout = timeout
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._state: Dict = self._idle_state()

    @staticmethod
    def _idle_state() -> Dict:
        return {
            "state": "idle",  # idle | starting | waiting | exchanging | success | error | cancelled
            "message": "",
            "error": None,
            "email": None,
            "started_at": None,
            "finished_at": None,
        }

    def get_state(self) -> Dict:
        with self._lock:
            return dict(self._state)

    def _set_state(self, state: str, message: str = "", error: str = None, email: str = None) -> None:
        with self._lock:
            self._state.update({
                "state": state,
                "message": message,
                "error": error,
                "email": email,
            })
            if state in ("success", "error", "cancelled"):
                self._state["finished_at"] = time.time()
        logger.info("Browser login: %s %s %s", state, message, error or "")

    def start(self) -> Dict:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return dict(self._state)
            self._cancel.clear()
            self._state = self._idle_state()
            self._state["state"] = "starting"
            self._state["message"] = "Запускаю Chrome..."
            self._state["started_at"] = time.time()
            self._thread = threading.Thread(target=self._run, name="browser-login", daemon=True)
            self._thread.start()
            return dict(self._state)

    def cancel(self) -> Dict:
        self._cancel.set()
        with self._lock:
            if self._state["state"] in ("starting", "waiting"):
                self._state.update({
                    "state": "cancelled",
                    "message": "Вход отменён",
                    "finished_at": time.time(),
                })
            return dict(self._state)

    def _is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _run(self) -> None:
        profile_dir = tempfile.mkdtemp(prefix="gp_login_")
        oauth_token: Optional[str] = None
        failure: Optional[str] = None
        cancelled = False

        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as p:
                if self._cancel.is_set():
                    cancelled = True
                    return
                context = p.chromium.launch_persistent_context(
                    profile_dir,
                    channel="chrome",
                    headless=False,
                    ignore_default_args=["--enable-automation"],
                    args=[
                        "--disable-blink-features=AutomationControlled",
                        "--no-first-run",
                        "--no-default-browser-check",
                        "--disable-features=Translate",
                    ],
                    locale="ru-RU",
                )
                try:
                    page = context.pages[0] if context.pages else context.new_page()
                    try:
                        page.goto(EMBEDDED_SETUP_URL, wait_until="domcontentloaded", timeout=60000)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("Не удалось открыть EmbeddedSetup: %s", exc)

                    self._set_state(
                        "waiting",
                        "Войдите в Google в открытом окне Chrome и нажмите «I agree». "
                        "Окно можно не закрывать — всё произойдёт автоматически.",
                    )

                    deadline = time.time() + self.timeout
                    while time.time() < deadline:
                        if self._cancel.is_set():
                            cancelled = True
                            break
                        try:
                            cookies = context.cookies()
                        except Exception:  # окно закрыто пользователем
                            break
                        for cookie in cookies:
                            if cookie.get("name") == "oauth_token" and cookie.get("value"):
                                oauth_token = cookie["value"]
                                break
                        if oauth_token:
                            break
                        if not context.pages:
                            break
                        time.sleep(1.0)
                finally:
                    try:
                        context.close()
                    except Exception:  # noqa: BLE001
                        pass
        except Exception as exc:  # noqa: BLE001
            failure = f"{type(exc).__name__}: {exc}"
            logger.exception("Ошибка запуска браузера для входа")
        finally:
            shutil.rmtree(profile_dir, ignore_errors=True)

        if cancelled or self._cancel.is_set():
            self._set_state("cancelled", "Вход отменён")
            return

        if not oauth_token:
            self._set_state(
                "error",
                "Не удалось получить oauth_token из браузера",
                error=failure or "Окно входа закрыто или время ожидания истекло. Попробуйте ещё раз.",
            )
            return

        self._set_state("exchanging", "Токен получен, подключаю аккаунт Google...")
        try:
            auth_data, email = oauth_token_to_auth_data(oauth_token)
            validate_photos_credential(auth_data)
            self.auth_manager.set_auth_data(auth_data)
            self._set_state("success", f"Аккаунт {email} подключён", email=email)
        except GoogleAuthError as exc:
            self._set_state("error", "Не удалось подключить аккаунт", error=str(exc))
        except Exception as exc:  # noqa: BLE001
            logger.exception("Ошибка обмена oauth_token")
            self._set_state("error", "Не удалось подключить аккаунт", error=f"{type(exc).__name__}: {exc}")
