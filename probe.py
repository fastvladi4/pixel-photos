#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
CLI-диагностика загрузки одного файла в Google Photos (режим Pixel XL).

Примеры:
  python probe.py --status
  python probe.py --token "ya29...." path/to/photo.jpg
  python probe.py path/to/photo.jpg            (использует data/tokens.json)
"""

import argparse
import json
import logging
import os
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

from backend.core.auth_manager import AuthManager  # noqa: E402
from backend.core.uploader import GooglePhotosUploader  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Диагностика загрузки в Google Photos (Pixel XL mode)")
    parser.add_argument("file", nargs="?", help="Путь к фото/видео")
    parser.add_argument("--auth-data", dest="auth_data", help="Строка auth_data (androidId=...&Token=...)")
    parser.add_argument("--token", help="Access token (ya29...), переопределяет data/tokens.json")
    parser.add_argument("--refresh-token", help="Refresh token для ручной установки")
    parser.add_argument("--client-id", help="client_id для refresh token")
    parser.add_argument("--client-secret", help="client_secret для refresh token")
    parser.add_argument("--folder", default="Pictures", help="Папка в Google Photos (по умолчанию Pictures)")
    parser.add_argument("--status", action="store_true", help="Показать статус авторизации и выйти")
    parser.add_argument("--verbose", action="store_true", help="Подробные логи")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s - %(levelname)s - %(message)s",
    )

    auth = AuthManager(
        token_file=os.path.join(BASE_DIR, "data", "tokens.json"),
        credentials_file=os.path.join(BASE_DIR, "data", "credentials.json"),
        auth_data_file=os.path.join(BASE_DIR, "data", "auth_data.txt"),
    )

    if args.auth_data:
        try:
            auth.set_auth_data(args.auth_data)
        except ValueError as exc:
            print(f"Ошибка auth_data: {exc}", file=sys.stderr)
            return 1

    if args.token:
        auth.set_tokens_manually(
            args.token,
            refresh_token=args.refresh_token,
            client_id=args.client_id,
            client_secret=args.client_secret,
        )

    if args.status:
        print(json.dumps(auth.get_status(), ensure_ascii=False, indent=2))
        return 0

    if not args.file:
        parser.print_help()
        return 2

    uploader = GooglePhotosUploader(auth)
    result = uploader.upload_media(os.path.abspath(args.file), args.folder)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("success") else 1


if __name__ == "__main__":
    raise SystemExit(main())
