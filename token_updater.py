#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Ручное обновление токенов Google Photos Uploader (CLI).

Больше НЕ стирает refresh token: если ввести только access token, сохранённый
refresh token и client_id/secret остаются на месте.
"""

import json
import os
import sys
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

from backend.core.auth_manager import AuthManager  # noqa: E402


def main() -> int:
    auth = AuthManager(
        token_file=os.path.join(BASE_DIR, "data", "tokens.json"),
        credentials_file=os.path.join(BASE_DIR, "data", "credentials.json"),
    )

    if len(sys.argv) > 1 and sys.argv[1] == "info":
        print(json.dumps(auth.get_status(), ensure_ascii=False, indent=2))
        return 0

    print("=" * 60)
    print("Google Photos Uploader - Token Updater")
    print("=" * 60)
    status = auth.get_status()
    print("Сейчас: access=%s, refresh=%s, ошибка=%s" % (
        bool(status.get("has_access_token")), bool(status.get("has_refresh_token")),
        status.get("last_refresh_error"),
    ))
    print()
    print("Вставьте Access Token (ya29...), пустая строка — отмена:")
    access_token = input("> ").strip()
    if not access_token:
        print("Отменено")
        return 1
    if access_token.lower().startswith("bearer "):
        access_token = access_token[7:].strip()

    print("Refresh Token (опционально, Enter — оставить существующий):")
    refresh_token = input("> ").strip() or None

    auth.set_tokens_manually(access_token, refresh_token=refresh_token)
    print("Готово. Токены сохранены в", os.path.join(BASE_DIR, "data", "tokens.json"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
