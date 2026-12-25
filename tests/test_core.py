"""Юнит-тесты ядра (запуск: python -m unittest discover -s tests -v)."""

import ast
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402

from backend.core.auth_manager import AuthManager  # noqa: E402
from backend.core.legacy_uploader import GooglePhotosUploader as LegacyUploader  # noqa: E402
from backend.utils.file_utils import get_media_metadata, get_timestamp_and_rotation  # noqa: E402
from backend.utils.protobuf_utils import (  # noqa: E402
    generate_binary_protobuf,
    get_bytes_field,
    parse_fields,
    parse_protobuf,
)


def _to_int_keys(obj):
    if isinstance(obj, dict):
        return {int(k): _to_int_keys(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_to_int_keys(v) for v in obj]
    return obj


class ProtobufTests(unittest.TestCase):
    def test_raw_parser_preserves_media_id(self):
        output_json = ROOT.parent / "legacy" / "files" / "output.json"
        if not output_json.exists():
            self.skipTest("нет files/output.json")
        data = json.loads(output_json.read_text(encoding="utf-8"))
        media_id = ast.literal_eval(data["1"]["1"]["2"])
        self.assertEqual(len(media_id), 96)
        self.assertTrue(media_id.startswith(b"\x00\x26"))

        response = generate_binary_protobuf({2: media_id})
        parsed = parse_protobuf(response)
        self.assertIsInstance(parsed[2], bytes)
        self.assertEqual(parsed[2], media_id)
        self.assertEqual(get_bytes_field(response, 2), media_id)

    def test_finalize_contains_raw_media_id(self):
        uploader = LegacyUploader(auth_manager=None)
        media_id = bytes(range(96))
        metadata = {
            "name": "PXL_test.jpg",
            "sha1_hash": b"\x11" * 20,
            "timestamp": 1727267089,
            "rotation": 0,
            "folder_name": "Pictures",
        }
        body = generate_binary_protobuf(uploader._build_finalize_message(media_id, metadata))

        # 1 -> 1 -> 1 -> {1: 2, 2: media_id}
        level1 = get_bytes_field(body, 1)
        level2 = get_bytes_field(level1, 1)
        level3 = get_bytes_field(level2, 1)
        nested = parse_protobuf(level3)
        self.assertEqual(nested[1], 2)
        self.assertEqual(nested[2], media_id)

        # Проверяем устройство Pixel XL в поле 2
        device = parse_protobuf(get_bytes_field(body, 2))
        self.assertEqual(device[3].decode(), "Pixel XL")
        self.assertEqual(device[4].decode(), "Google")
        self.assertEqual(device[5], 28)

    def test_processing_options_match_captured_traffic(self):
        output_json = ROOT.parent / "legacy" / "files" / "output.json"
        if not output_json.exists():
            self.skipTest("нет files/output.json")
        data = _to_int_keys(json.loads(output_json.read_text(encoding="utf-8")))
        uploader = LegacyUploader(auth_manager=None)
        self.assertEqual(uploader._build_processing_options(), data[1][8])

    def test_varint_above_uint32(self):
        size = 20 * 1024 * 1024 * 1024  # 20 GB
        encoded = generate_binary_protobuf({7: size})
        self.assertEqual(parse_protobuf(encoded)[7], size)


class MetadataTests(unittest.TestCase):
    def test_pixel_photo_metadata(self):
        photo = ROOT.parent / "legacy" / "files" / "PXL_20240604_173108779.jpg"
        if not photo.exists():
            self.skipTest("нет тестового фото")
        metadata = get_media_metadata(str(photo))
        self.assertEqual((metadata["width"], metadata["height"]), (3000, 4000))
        self.assertEqual(metadata["mime_type"], "image/jpeg")
        self.assertEqual(len(metadata["sha1_hash"]), 20)
        self.assertEqual(metadata["rotation"], 0)
        self.assertEqual(metadata["name"], "PXL_20240604_173108779.jpg")
        # EXIF DateTimeOriginal: 2024-06-04 17:31:09 (локальное время)
        self.assertEqual(metadata["timestamp"], int(__import__("datetime").datetime(2024, 6, 4, 17, 31, 9).timestamp()))

    def test_exif_orientation_6_gives_90(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "rot.jpg")
            image = Image.new("RGB", (32, 16), "red")
            exif = Image.Exif()
            exif[274] = 6
            image.save(path, "JPEG", exif=exif)
            _timestamp, rotation = get_timestamp_and_rotation(path)
            self.assertEqual(rotation, 90)


class AuthManagerTests(unittest.TestCase):
    def test_manual_token_does_not_wipe_refresh_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = AuthManager(
                client_id="cid",
                client_secret="secret",
                token_file=os.path.join(tmp, "tokens.json"),
                credentials_file=os.path.join(tmp, "credentials.json"),
            )
            manager.set_tokens_manually("ya29.first", refresh_token="1//refresh")
            self.assertEqual(manager.refresh_token, "1//refresh")
            manager.set_tokens_manually("ya29.second")
            self.assertEqual(manager.refresh_token, "1//refresh")

            reloaded = AuthManager(
                client_id="cid",
                client_secret="secret",
                token_file=os.path.join(tmp, "tokens.json"),
                credentials_file=os.path.join(tmp, "credentials.json"),
            )
            self.assertEqual(reloaded.access_token, "ya29.second")
            self.assertEqual(reloaded.refresh_token, "1//refresh")

    def test_parse_auth_data(self):
        raw = (
            "androidId=abc123&Email=user%40gmail.com&Token=master_token"
            "&service=oauth2%3Ahttps%3A%2F%2Fwww.googleapis.com%2Fauth%2Fphotos.native"
        )
        parsed = AuthManager.parse_auth_data("prefix " + raw)
        self.assertEqual(parsed["androidId"], "abc123")
        self.assertEqual(parsed["Email"], "user@gmail.com")
        self.assertEqual(parsed["Token"], "master_token")
        self.assertIn("photos.native", parsed["service"])

    def test_set_auth_data_rejects_incomplete_string(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = AuthManager(
                client_id="cid", client_secret="secret",
                token_file=os.path.join(tmp, "tokens.json"),
                credentials_file=os.path.join(tmp, "credentials.json"),
                auth_data_file=os.path.join(tmp, "auth_data.txt"),
            )
            with self.assertRaises(ValueError) as ctx:
                manager.set_auth_data("androidId=abc&Email=a%40b.c&Token=t&service=photos.native")
            self.assertIn("неполной", str(ctx.exception))


class GoogleAuthTests(unittest.TestCase):
    def test_normalize_oauth_token(self):
        from backend.core.google_auth import GoogleAuthError, normalize_oauth_token

        self.assertEqual(normalize_oauth_token("  oauth_token=abcdefghijklmnop1234  "), "abcdefghijklmnop1234")
        with self.assertRaises(GoogleAuthError):
            normalize_oauth_token("short")

    def test_build_photos_credential_fields(self):
        from urllib.parse import parse_qsl

        from backend.core.google_auth import build_photos_credential

        credential = build_photos_credential("user@gmail.com", "master-token", "0123456789abcdef")
        parsed = dict(parse_qsl(credential))
        self.assertEqual(parsed["Email"], "user@gmail.com")
        self.assertEqual(parsed["Token"], "master-token")
        self.assertEqual(parsed["androidId"], "0123456789abcdef")
        self.assertEqual(parsed["app"], "com.google.android.apps.photos")
        self.assertEqual(parsed["sdk_version"], "33")
        self.assertIn("photos.native", parsed["service"])
        self.assertEqual(parsed["oauth2_foreground"], "1")

    def test_parse_auth_data_accepts_credential_starting_with_email(self):
        from backend.core.google_auth import build_photos_credential

        credential = build_photos_credential("user@gmail.com", "master-token", "0123456789abcdef")
        self.assertTrue(credential.startswith("Email="))  # сортировка ключей как в Go url.Values.Encode()
        parsed = AuthManager.parse_auth_data(credential)
        self.assertEqual(parsed["Email"], "user@gmail.com")
        self.assertEqual(parsed["Token"], "master-token")
        self.assertEqual(parsed["androidId"], "0123456789abcdef")

    def test_set_auth_data_accepts_generated_credential(self):
        from unittest import mock

        from backend.core.google_auth import build_photos_credential

        with tempfile.TemporaryDirectory() as tmp:
            manager = AuthManager(
                client_id="cid", client_secret="secret",
                token_file=os.path.join(tmp, "tokens.json"),
                credentials_file=os.path.join(tmp, "credentials.json"),
                auth_data_file=os.path.join(tmp, "auth_data.txt"),
            )
            credential = build_photos_credential("user@gmail.com", "master-token", "0123456789abcdef")
            with mock.patch.object(AuthManager, "_mint_from_auth_data", return_value=True), \
                 mock.patch.object(AuthManager, "get_status", return_value={"ok": True}):
                manager.set_auth_data(credential)
            self.assertTrue(os.path.exists(os.path.join(tmp, "auth_data.txt")))
            self.assertEqual(manager.get_auth_data(), credential)

    def test_parse_auth_data_strips_log_prefix(self):
        credential = "Email=user%40gmail.com&Token=master-token&androidId=abc&service=photos.native"
        parsed = AuthManager.parse_auth_data("2026-12-25 logcat: auth " + credential)
        self.assertEqual(parsed["Email"], "user@gmail.com")
        self.assertEqual(parsed["Token"], "master-token")


class UploaderWrapperTests(unittest.TestCase):
    def test_upload_media_uses_gpmc_without_quota(self):
        from unittest import mock

        from backend.core import uploader as uploader_module
        from backend.core.uploader import GooglePhotosUploader

        with tempfile.TemporaryDirectory() as tmp:
            file_path = os.path.join(tmp, "photo.jpg")
            with open(file_path, "wb") as file:
                file.write(b"fake-jpeg-bytes")
            auth = mock.MagicMock()
            auth.get_auth_data.return_value = "androidId=x&Email=a%40b.c&Token=t&service=photos.native"
            fake_client = mock.MagicMock()
            fake_client.upload.return_value = {Path(file_path).as_posix(): "MEDIA_KEY_123"}

            with mock.patch.object(uploader_module, "Client", return_value=fake_client) as client_cls:
                uploader = GooglePhotosUploader(auth)
                result = uploader.upload_media(file_path)

            self.assertTrue(result["success"])
            self.assertEqual(result["media_key"], "MEDIA_KEY_123")
            self.assertEqual(result["file_id_hex"], "MEDIA_KEY_123")
            client_cls.assert_called_once()
            kwargs = fake_client.upload.call_args.kwargs
            self.assertFalse(kwargs["use_quota"])
            self.assertFalse(kwargs["saver"])
            self.assertEqual(kwargs["threads"], 1)

    def test_upload_media_empty_file_returns_clear_error(self):
        from unittest import mock

        from backend.core import uploader as uploader_module
        from backend.core.uploader import GooglePhotosUploader

        with tempfile.TemporaryDirectory() as tmp:
            file_path = os.path.join(tmp, "PICT0001.AVI")
            open(file_path, "wb").close()
            auth = mock.MagicMock()
            auth.get_auth_data.return_value = "Email=a%40b.c&Token=t&androidId=x&service=photos.native"
            with mock.patch.object(uploader_module, "Client") as client_cls:
                uploader = GooglePhotosUploader(auth)
                result = uploader.upload_media(file_path)
            self.assertFalse(result["success"])
            self.assertIn("пустой", result["error"])
            client_cls.assert_not_called()

    def test_upload_media_retries_after_connection_abort(self):
        import logging
        from unittest import mock

        from backend.core import uploader as uploader_module
        from backend.core.uploader import GooglePhotosUploader

        with tempfile.TemporaryDirectory() as tmp:
            file_path = os.path.join(tmp, "PICT0008.JPG")
            with open(file_path, "wb") as file:
                file.write(b"fake-jpeg-bytes")
            auth = mock.MagicMock()
            auth.get_auth_data.return_value = "Email=a%40b.c&Token=t&androidId=x&service=photos.native"
            fake_client = mock.MagicMock()
            calls = {"n": 0}

            def flaky_upload(**kwargs):
                calls["n"] += 1
                if calls["n"] == 1:
                    logging.getLogger("rich").error(
                        "Error uploading file %s: ('Connection aborted.', RemoteDisconnected('Remote end closed connection without response'))",
                        file_path,
                    )
                    return {}
                return {Path(file_path).as_posix(): "MEDIA_KEY_AFTER_RETRY"}

            fake_client.upload.side_effect = flaky_upload
            with mock.patch.object(uploader_module, "Client", return_value=fake_client), \
                 mock.patch.object(uploader_module.time, "sleep", return_value=None):
                uploader = GooglePhotosUploader(auth)
                result = uploader.upload_media(file_path)

            self.assertTrue(result["success"])
            self.assertEqual(result["media_key"], "MEDIA_KEY_AFTER_RETRY")
            self.assertEqual(calls["n"], 2)

    def test_upload_media_reports_real_error_after_retries(self):
        import logging
        from unittest import mock

        from backend.core import uploader as uploader_module
        from backend.core.uploader import GooglePhotosUploader

        with tempfile.TemporaryDirectory() as tmp:
            file_path = os.path.join(tmp, "bad.jpg")
            with open(file_path, "wb") as file:
                file.write(b"fake-jpeg-bytes")
            auth = mock.MagicMock()
            auth.get_auth_data.return_value = "Email=a%40b.c&Token=t&androidId=x&service=photos.native"
            fake_client = mock.MagicMock()

            def always_fail(**kwargs):
                logging.getLogger("rich").error(
                    "Error uploading file %s: ('Connection aborted.', RemoteDisconnected('Remote end closed connection without response'))",
                    file_path,
                )
                return {}

            fake_client.upload.side_effect = always_fail
            with mock.patch.object(uploader_module, "Client", return_value=fake_client), \
                 mock.patch.object(uploader_module.time, "sleep", return_value=None):
                uploader = GooglePhotosUploader(auth)
                result = uploader.upload_media(file_path)

            self.assertFalse(result["success"])
            self.assertIn("RemoteDisconnected", result["error"])
            self.assertIn("после 3 попыток", result["error"])
            self.assertEqual(fake_client.upload.call_count, 3)

    def test_upload_media_archive_and_favorite(self):
        from unittest import mock

        from backend.core import uploader as uploader_module
        from backend.core.uploader import GooglePhotosUploader

        with tempfile.TemporaryDirectory() as tmp:
            file_path = os.path.join(tmp, "photo.jpg")
            with open(file_path, "wb") as file:
                file.write(b"fake-jpeg-bytes")
            auth = mock.MagicMock()
            auth.get_auth_data.return_value = "Email=a%40b.c&Token=t&androidId=x&service=photos.native"
            fake_client = mock.MagicMock()
            fake_client.upload.return_value = {Path(file_path).as_posix(): "MEDIA_KEY"}
            with mock.patch.object(uploader_module, "Client", return_value=fake_client):
                uploader = GooglePhotosUploader(auth)
                result = uploader.upload_media(file_path, archive=True, favorite=True)
            self.assertTrue(result["success"])
            self.assertTrue(result["archived"])
            self.assertTrue(result["favorited"])
            fake_client.api.set_favorite.assert_called_once()
            fake_client.api.set_archived.assert_called_once()
            dedup_key = fake_client.api.set_archived.call_args.args[0][0]
            self.assertNotIn("+", dedup_key)
            self.assertNotIn("/", dedup_key)
            self.assertFalse(dedup_key.endswith("="))

    def test_upload_media_without_auth_data_returns_error(self):
        from unittest import mock

        from backend.core.uploader import GooglePhotosUploader

        auth = mock.MagicMock()
        auth.get_auth_data.return_value = None
        uploader = GooglePhotosUploader(auth)
        result = uploader.upload_media(__file__)
        self.assertFalse(result["success"])
        self.assertIn("авторизац", result["error"].lower())


if __name__ == "__main__":
    unittest.main()
