"""Тесты настроек приложения, настроек ShareX (архив+альбом по папке) и дерева папок."""

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.core.app_settings import load_settings, save_settings, validate_settings  # noqa: E402
from backend.core import sharex_bridge_manager as sbm  # noqa: E402
import app as app_module  # noqa: E402


class AppSettingsTests(unittest.TestCase):
    def test_defaults_and_save(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "app_settings.json")
            defaults = load_settings(path)
            self.assertEqual(defaults["workers"], 3)
            saved = save_settings(path, {"workers": 99, "archive": True, "album_mode": "single", "media_type": "bad"})
            self.assertEqual(saved["workers"], 8)
            self.assertTrue(saved["archive"])
            self.assertEqual(saved["album_mode"], "single")
            self.assertEqual(saved["media_type"], "all")  # невалидное значение отклонено
            reloaded = load_settings(path)
            self.assertTrue(reloaded["archive"])


class ShareXBridgeSettingsTests(unittest.TestCase):
    def test_defaults_archive_and_album_from_parent(self):
        defaults = sbm.default_config(5000)
        self.assertTrue(defaults["archive"])
        self.assertTrue(defaults["album_from_parent"])

    def test_apply_settings_preserves_start_after_and_reset_baseline(self):
        bmod = sbm.get_bridge_module()
        with tempfile.TemporaryDirectory() as tmp:
            old = (bmod.CONFIG_PATH, bmod.LOG_PATH, bmod.STATUS_PATH, bmod.PID_PATH)
            bmod.CONFIG_PATH = Path(tmp) / "bridge.json"
            bmod.LOG_PATH = Path(tmp) / "bridge.log"
            bmod.STATUS_PATH = Path(tmp) / "status.json"
            bmod.PID_PATH = Path(tmp) / "bridge.pid"
            try:
                first = sbm.apply_bridge_settings({"watch_folder": str(Path(tmp))}, port=5000, autostart=False, ensure_running=False)
                first_start = first["config"]["start_after"]
                self.assertTrue(first["config"]["archive"])
                self.assertTrue(first["config"]["album_from_parent"])

                time.sleep(0.01)
                upd = sbm.apply_bridge_settings({"watch_folder": str(Path(tmp)), "archive": False, "album_from_parent": True}, port=5000, autostart=False, ensure_running=False)
                self.assertFalse(upd["config"]["archive"])
                self.assertEqual(upd["config"]["start_after"], first_start)

                reset = sbm.apply_bridge_settings({"watch_folder": str(Path(tmp)), "sync_existing": True}, port=5000, reset_baseline=True, autostart=False, ensure_running=False)
                self.assertFalse(reset["config"]["sync_existing"])
                self.assertGreater(reset["config"]["start_after"], first_start)
            finally:
                bmod.CONFIG_PATH, bmod.LOG_PATH, bmod.STATUS_PATH, bmod.PID_PATH = old

    def test_bridge_process_file_album_and_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "2026-12"
            folder.mkdir()
            photo = folder / "shot.png"
            photo.write_bytes(b"img-data")
            captured = {}

            def fake_upload(server, path, fields):
                captured.update(fields)
                return {"success": True, "url": "https://example/1"}

            bmod = sbm.get_bridge_module()
            with mock.patch.object(bmod, "upload_file", side_effect=fake_upload):
                bridge = bmod.Bridge({
                    "server": "http://127.0.0.1:5000",
                    "watch_folder": tmp,
                    "archive": True,
                    "album_from_parent": True,
                    "album_name": "",
                    "start_after": 0,
                    "sync_existing": True,
                })
                bridge.process_file(str(photo), photo.stat().st_size, photo.stat().st_mtime)
            self.assertEqual(captured["album_name"], "2026-12")
            self.assertEqual(captured["archive"], "true")
            self.assertEqual(captured["original_name"], "shot.png")


class FolderTreeAndItemFlagsTests(unittest.TestCase):
    def test_tree_and_upload_items_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sub_a = root / "A_album"
            sub_b = root / "B_album"
            sub_a.mkdir()
            sub_b.mkdir()
            (sub_a / "a1.jpg").write_bytes(b"a" * 100)
            (sub_a / "a2.jpg").write_bytes(b"b" * 200)
            (sub_b / "b1.jpg").write_bytes(b"c" * 300)
            (root / "root.jpg").write_bytes(b"r" * 50)
            (root / "skip.txt").write_text("not media")

            client = app_module.app.test_client()
            r = client.post("/api/fs/tree", json={"path": str(root), "media_type": "all"})
            self.assertEqual(r.status_code, 200)
            data = r.get_json()
            self.assertTrue(data["success"])
            tree = data["root"]
            self.assertEqual(tree["file_count"], 4)
            self.assertEqual(tree["size"], 650)
            self.assertTrue(tree["created"] > 0)
            dir_names = [c["name"] for c in tree["children"] if c["type"] == "dir"]
            self.assertEqual(sorted(dir_names), ["A_album", "B_album"])

            fake_auth = mock.MagicMock()
            fake_auth.is_authenticated.return_value = True
            fake_jobs = mock.MagicMock()
            fake_jobs.start_job.return_value = {"id": "J1", "total": 2}

            with mock.patch.object(app_module, "auth_manager", fake_auth), \
                 mock.patch.object(app_module, "jobs", fake_jobs):
                items = [
                    {"path": str(sub_a / "a1.jpg"), "archive": True, "favorite": False},
                    {"path": str(sub_b / "b1.jpg"), "archive": False, "favorite": True},
                    {"path": str(root / "nonexistent.jpg"), "archive": True},
                ]
                r2 = client.post("/api/upload/path", json={"items": items, "workers": 4})
            self.assertEqual(r2.status_code, 200)
            kwargs = fake_jobs.start_job.call_args.kwargs
            self.assertEqual(kwargs["item_flags"][str(sub_a / "a1.jpg")], {"archive": True, "favorite": False, "album_name": ""})
            self.assertEqual(kwargs["item_flags"][str(sub_b / "b1.jpg")], {"archive": False, "favorite": True, "album_name": ""})
            self.assertEqual(len(fake_jobs.start_job.call_args.args[0]), 2)


if __name__ == "__main__":
    unittest.main()
