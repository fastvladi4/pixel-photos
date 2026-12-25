"""
Утилиты для работы с медиафайлами: метаданные, SHA-1, EXIF, MIME.
"""

import base64
import hashlib
import json
import logging
import mimetypes
import os
import shutil
import subprocess
from datetime import datetime
from typing import Dict, Optional, Tuple

from PIL import Image

try:  # HEIC/HEIF поддерживается, только если установлен pillow-heif
    import pillow_heif  # type: ignore

    pillow_heif.register_heif_opener()
    HEIF_SUPPORTED = True
except Exception:  # noqa: BLE001
    HEIF_SUPPORTED = False

logger = logging.getLogger(__name__)

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".heic", ".heif", ".tif", ".tiff", ".avif"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".3gp", ".webm", ".mts", ".m2ts"}

# EXIF Orientation -> угол поворота, который понимает Google Photos (поле 17)
_ORIENTATION_TO_ROTATION = {3: 180, 6: 90, 8: 270, 5: 270, 7: 90}


def get_sha1_hash(file_path: str) -> Tuple[bytes, str]:
    """Возвращает (sha1_bytes, sha1_base64). Читает файл частями."""
    digest = hashlib.sha1()
    with open(file_path, "rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    sha1_hash = digest.digest()
    sha1_base64 = base64.b64encode(sha1_hash).decode("ascii")
    return sha1_hash, sha1_base64


def detect_mime_type(file_path: str) -> str:
    """Определяет MIME по сигнатуре файла, с запасным вариантом по расширению."""
    try:
        with open(file_path, "rb") as file:
            head = file.read(64)
    except OSError:
        head = b""

    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head.startswith(b"BM"):
        return "image/bmp"
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return "image/tiff"

    if len(head) >= 12 and head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in (b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"):
            return "image/heic"
        if brand in (b"avif", b"avis"):
            return "image/avif"
        if brand in (b"qt  ",):
            return "video/quicktime"
        if brand in (b"3gp4", b"3gp5", b"3g2a"):
            return "video/3gpp"
        return "video/mp4"

    guessed, _ = mimetypes.guess_type(file_path)
    if guessed:
        return guessed

    extension = os.path.splitext(file_path)[1].lower()
    if extension in VIDEO_EXTENSIONS:
        return "video/mp4"
    return "application/octet-stream"


def get_image_dimensions(file_path: str) -> Tuple[int, int]:
    """Возвращает (width, height) изображения. Для видео пробует ffprobe."""
    extension = os.path.splitext(file_path)[1].lower()
    mime_type = detect_mime_type(file_path)

    if mime_type.startswith("video/") or extension in VIDEO_EXTENSIONS:
        return _probe_video_dimensions(file_path)

    try:
        with Image.open(file_path) as img:
            return int(img.size[0]), int(img.size[1])
    except Exception as exc:  # noqa: BLE001
        logger.warning("Не удалось определить размеры %s: %s", file_path, exc)
        raise ValueError(
            f"Не удалось открыть изображение {os.path.basename(file_path)}: {exc}"
        ) from exc


def _probe_video_dimensions(file_path: str) -> Tuple[int, int]:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        logger.warning("ffprobe не найден — размеры видео неизвестны (будут 0x0)")
        return 0, 0
    try:
        result = subprocess.run(
            [
                ffprobe, "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=width,height", "-of", "json", file_path,
            ],
            capture_output=True, text=True, timeout=15, check=True,
        )
        streams = json.loads(result.stdout).get("streams") or []
        if streams:
            return int(streams[0].get("width") or 0), int(streams[0].get("height") or 0)
    except Exception as exc:  # noqa: BLE001
        logger.warning("ffprobe не смог прочитать %s: %s", file_path, exc)
    return 0, 0


def _read_exif(file_path: str) -> Tuple[Optional[Dict], Optional[int]]:
    """Возвращает (exif_dict, orientation)."""
    try:
        with Image.open(file_path) as img:
            exif = img.getexif()
            if not exif:
                return None, None
            orientation = exif.get(274)
            merged: Dict = dict(exif.items())
            try:
                merged.update(exif.get_ifd(0x8769).items())  # Exif IFD
            except Exception:  # noqa: BLE001
                pass
            try:
                merged.update(exif.get_ifd(0x8825).items())  # GPS IFD (не используется)
            except Exception:  # noqa: BLE001
                pass
            return merged, orientation
    except Exception as exc:  # noqa: BLE001
        logger.debug("EXIF недоступен для %s: %s", file_path, exc)
        return None, None


def _parse_exif_datetime(value: str, offset: Optional[str] = None) -> Optional[int]:
    """'YYYY:MM:DD HH:MM:SS' (+ смещение вида '+03:00') -> unix timestamp."""
    if not value:
        return None
    text = str(value).strip().rstrip("\x00")
    naive = None
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y:%m:%d %H:%M"):
        try:
            naive = datetime.strptime(text[:19], fmt)
            break
        except ValueError:
            continue
    if naive is None:
        return None

    if offset:
        try:
            sign = 1 if offset[0] == "+" else -1
            hours, minutes = offset[1:6].split(":")
            from datetime import timedelta, timezone

            tz = timezone(sign * timedelta(hours=int(hours), minutes=int(minutes)))
            return int(naive.replace(tzinfo=tz).timestamp())
        except Exception:  # noqa: BLE001
            pass

    # Без таймзоны считаем время локальным для этого ПК.
    return int(naive.timestamp())


def get_timestamp_and_rotation(file_path: str) -> Tuple[int, int]:
    """Возвращает (timestamp съёмки, rotation 0/90/180/270)."""
    exif, orientation = _read_exif(file_path)
    timestamp: Optional[int] = None

    if exif:
        for tag in (36867, 36868, 306):  # DateTimeOriginal, DateTimeDigitized, DateTime
            raw = exif.get(tag)
            if raw:
                timestamp = _parse_exif_datetime(
                    raw,
                    exif.get(36880) or exif.get(36881) or exif.get(36882),
                )
                if timestamp:
                    break

    if not timestamp:
        timestamp = int(os.path.getmtime(file_path))

    rotation = _ORIENTATION_TO_ROTATION.get(int(orientation), 0) if orientation else 0
    return int(timestamp), int(rotation)


def get_media_metadata(file_path: str) -> Dict:
    """Собирает все метаданные файла, необходимые для загрузки."""
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"Файл не найден: {file_path}")
    if not os.path.isfile(file_path):
        raise ValueError(f"Это не файл: {file_path}")

    file_size = os.path.getsize(file_path)
    file_name = os.path.basename(file_path)
    sha1_hash, sha1_base64 = get_sha1_hash(file_path)
    mime_type = detect_mime_type(file_path)
    is_video = mime_type.startswith("video/")
    width, height = get_image_dimensions(file_path)
    timestamp, rotation = get_timestamp_and_rotation(file_path)

    return {
        "path": file_path,
        "name": file_name,
        "file_size": file_size,
        "sha1_hash": sha1_hash,
        "sha1_base64": sha1_base64,
        "width": width,
        "height": height,
        "timestamp": timestamp,
        "rotation": rotation,
        "mime_type": mime_type,
        "is_video": is_video,
    }


# Совместимость со старым именем
get_image_metadata = get_media_metadata


def validate_media_file(file_path: str) -> bool:
    """Проверяет, что файл является поддерживаемым медиафайлом."""
    if not os.path.isfile(file_path):
        return False
    mime_type = detect_mime_type(file_path)
    if mime_type.startswith("video/"):
        return True
    if not mime_type.startswith("image/"):
        return False
    try:
        with Image.open(file_path) as img:
            img.verify()
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("Файл %s не является валидным изображением: %s", file_path, exc)
        return False


validate_image_file = validate_media_file


def get_mime_type(file_path: str) -> str:
    return detect_mime_type(file_path)


def is_supported_media(file_path: str) -> bool:
    extension = os.path.splitext(file_path)[1].lower()
    return extension in IMAGE_EXTENSIONS or extension in VIDEO_EXTENSIONS
