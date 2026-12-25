"""Тесты интеграции с ShareX и лимита размера файлов (без сети и без реального ShareX)."""

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.core.sharex_config import build_custom_uploader  # noqa: E402
import app as app_module  # noqa: E402

INSTALLER_PATH = ROOT / "integrations" / "sharex" / "install_sharex.py"
_spec = importlib.util.spec_from_file_location("install_sharex", INSTALLER_PATH)
installer = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(installer)


class ShareXConfigTests(unittest.TestCase):
    def test_build_custom_uploader_fields(self):
        cfg = build_custom_uploader("http://192.168.1.50:5000/", album="ShareX", archive=True, favorite=True)
        self.assertEqual(cfg["RequestURL"], "http://192.168.1.50:5000/api/upload")
        self.assertEqual(cfg["FileFormName"], "file")
        self.assertEqual(cfg["Body"], "MultipartFormData")
        self.assertEqual(cfg["URL"], "{json:url}")
        self.assertEqual(cfg["ErrorMessage"], "{json:error}")
        self.assertEqual(cfg["Arguments"]["album_name"], "ShareX")
        self.assertEqual(cfg["Arguments"]["archive"], "true")
        self.assertEqual(cfg["Arguments"]["favorite"], "true")

    def test_accepts_full_upload_url(self):
        cfg = build_custom_uploader("http://127.0.0.1:5000/api/upload")
        self.assertEqual(cfg["RequestURL"], "http://127.0.0.1:5000/api/upload")

    def test_installer_preserves_existing_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_dir = Path(tmp)
            existing = {
                "CustomUploadersList": [{"Name": "Other host", "RequestURL": "http://other"}],
                "SomeToken": "keep-me",
                "CustomImageUploaderSelected": 0,
            }
            (config_dir / "UploadersConfig.json").write_text(json.dumps(existing), encoding="utf-8")

            cfg = build_custom_uploader("http://127.0.0.1:5000")
            sxcu_path = installer.install_into_config(config_dir, cfg)
            self.assertTrue(sxcu_path.exists())

            saved = json.loads((config_dir / "UploadersConfig.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["SomeToken"], "keep-me")
            names = [item["Name"] for item in saved["CustomUploadersList"]]
            self.assertEqual(names.count("Pixel Photos"), 1)
            self.assertIn("Other host", names)
            self.assertTrue(list(config_dir.glob("UploadersConfig.json.bak-pixel-photos-*")))

            # Повторная установка не создаёт дубликат
            installer.install_into_config(config_dir, build_custom_uploader("http://127.0.0.1:5000", archive=True))
            saved2 = json.loads((config_dir / "UploadersConfig.json").read_text(encoding="utf-8"))
            self.assertEqual(len(saved2["CustomUploadersList"]), 2)

            installer.uninstall_from_config(config_dir, "Pixel Photos")
            saved3 = json.loads((config_dir / "UploadersConfig.json").read_text(encoding="utf-8"))
            self.assertEqual(saved3["CustomUploadersList"], [{"Name": "Other host", "RequestURL": "http://other"}])


class ServerLimitAndShareXEndpointTests(unittest.TestCase):
    def test_max_content_length_allows_large_videos(self):
        self.assertGreaterEqual(app_module.app.config["MAX_CONTENT_LENGTH"], 20 * 1024 * 1024 * 1024)

    def test_413_returns_json_not_500(self):
        with app_module.app.app_context():
            response, status = app_module.handle_entity_too_large(None)
        self.assertEqual(status, 413)
        data = json.loads(response.get_data(as_text=True))
        self.assertIn("error", data)
        self.assertNotIn("Exception", data["error"])

    def test_sharex_download_endpoint(self):
        client = app_module.app.test_client()
        response = client.get("/api/sharex/custom-uploader.sxcu?server=http://192.168.1.50:5000&album=ShareX&archive=1")
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response.headers.get("Content-Disposition", ""))
        data = response.get_json()
        self.assertEqual(data["RequestURL"], "http://192.168.1.50:5000/api/upload")
        self.assertEqual(data["Arguments"]["album_name"], "ShareX")
        self.assertEqual(data["Arguments"]["archive"], "true")


if __name__ == "__main__":
    unittest.main()
