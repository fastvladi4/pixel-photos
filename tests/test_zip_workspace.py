"""Тесты предпросмотра ZIP (workspace), cleanup_dirs/album_name в заданиях и проверки папки ShareX при установке."""

import importlib.util
import io
import os
import shutil
import sys
import tempfile
import time
import types
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app as app_module  # noqa: E402
from backend.core.jobs import JobManager, Ledger  # noqa: E402

BRIDGE_PATH = ROOT / "integrations" / "sharex" / "sharex_bridge.py"
_spec = importlib.util.spec_from_file_location("sharex_bridge_ws_test", BRIDGE_PATH)
bridge_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bridge_mod)


def _make_zip_bytes(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


class ZipWorkspaceTests(unittest.TestCase):
    def tearDown(self):
        # Убираем все тестовые workspace-папки, чтобы не оставлять мусор в %TEMP%
        with app_module.ZIP_WS_LOCK:
            dirs = list(app_module.ZIP_WORKSPACES.values())
            app_module.ZIP_WORKSPACES.clear()
        for d in dirs:
            shutil.rmtree(d, ignore_errors=True)

    def test_zip_prepare_builds_tree_and_skips_unsafe(self):
        payload = _make_zip_bytes({
            "2026-12/shot1.jpg": b"fake-jpg-1",
            "2026-12/shot2.jpg": b"fake-jpg-2-longer",
            "video.mp4": b"fake-video",
            "readme.txt": b"ignore me",
            "__MACOSX/._shot1.jpg": b"resource-fork",
            "../escape.jpg": b"evil",
        })
        with tempfile.TemporaryDirectory() as tmp:
            zip_path = Path(tmp) / "Archive 2026.zip"
            zip_path.write_bytes(payload)
            client = app_module.app.test_client()
            fake_auth = mock.MagicMock()
            fake_auth.is_authenticated.return_value = True

            with mock.patch.object(app_module, "auth_manager", fake_auth):
                r = client.post("/api/zip/prepare", json={"path": str(zip_path)})
                self.assertEqual(r.status_code, 200, r.get_json())
                data = r.get_json()
                self.assertTrue(data["success"])
                self.assertEqual(data["name"], "Archive 2026")
                self.assertEqual(data["root"]["name"], "Archive 2026")
                self.assertEqual(data["file_count"], 3)
                self.assertEqual(data["root"]["file_count"], 3)
                dir_names = [c["name"] for c in data["root"]["children"] if c["type"] == "dir"]
                self.assertEqual(dir_names, ["2026-12"])
                self.assertEqual(os.path.basename(data["root"]["path"]), data["workspace_id"])
                self.assertTrue(os.path.isdir(data["root"]["path"]))

                # Несуществующий / битый путь
                bad = client.post("/api/zip/prepare", json={"path": str(Path(tmp) / "nope.zip")})
                self.assertEqual(bad.status_code, 400)

                # Неавторизованный пользователь получает 401
                fake_auth.is_authenticated.return_value = False
                unauth = client.post("/api/zip/prepare", json={"path": str(zip_path)})
                self.assertEqual(unauth.status_code, 401)

    def test_zip_prepare_upload_multipart(self):
        payload = _make_zip_bytes({"Trip/a.png": b"png-bytes", "Trip/b.png": b"png-bytes-2"})
        client = app_module.app.test_client()
        fake_auth = mock.MagicMock()
        fake_auth.is_authenticated.return_value = True

        with mock.patch.object(app_module, "auth_manager", fake_auth):
            r = client.post(
                "/api/zip/prepare-upload",
                data={"file": (io.BytesIO(payload), "My Vacation.zip"), "media_type": "all"},
                content_type="multipart/form-data",
            )
            self.assertEqual(r.status_code, 200, r.get_json())
            data = r.get_json()
            self.assertEqual(data["name"], "My Vacation")
            self.assertEqual(data["file_count"], 2)

            # Не ZIP файл
            r_bad = client.post(
                "/api/zip/prepare-upload",
                data={"file": (io.BytesIO(b"plain"), "notes.txt")},
                content_type="multipart/form-data",
            )
            self.assertEqual(r_bad.status_code, 400)

    def test_upload_path_passes_album_and_workspace_cleanup(self):
        payload = _make_zip_bytes({"2026-12/s1.jpg": b"1", "root2.jpg": b"22"})
        with tempfile.TemporaryDirectory() as tmp:
            zip_path = Path(tmp) / "2026-12.zip"
            zip_path.write_bytes(payload)
            client = app_module.app.test_client()
            fake_auth = mock.MagicMock()
            fake_auth.is_authenticated.return_value = True
            fake_jobs = mock.MagicMock()
            fake_jobs.start_job.return_value = {"id": "JWS", "total": 2}

            with mock.patch.object(app_module, "auth_manager", fake_auth):
                prep = client.post("/api/zip/prepare", json={"path": str(zip_path)}).get_json()
            ws_id = prep["workspace_id"]
            ws_dir = prep["root"]["path"]
            s1 = next(c for c in prep["root"]["children"] if c["type"] == "dir")["children"][0]["path"]
            root2 = next(c for c in prep["root"]["children"] if c["type"] == "file")["path"]

            with mock.patch.object(app_module, "auth_manager", fake_auth), \
                 mock.patch.object(app_module, "jobs", fake_jobs):
                r = client.post("/api/upload/path", json={
                    "items": [
                        {"path": s1, "archive": True, "favorite": False, "album_name": "2026-12"},
                        {"path": root2, "archive": False, "favorite": True, "album_name": "2026-12"},
                    ],
                    "album_mode": "per_folder",
                    "workspace_ids": [ws_id, "unknown_ws"],
                })
            self.assertEqual(r.status_code, 200, r.get_json())
            kwargs = fake_jobs.start_job.call_args.kwargs
            self.assertEqual(kwargs["cleanup_dirs"], [ws_dir])
            self.assertEqual(kwargs["item_flags"][os.path.abspath(s1)]["album_name"], "2026-12")
            self.assertTrue(kwargs["item_flags"][os.path.abspath(s1)]["archive"])
            self.assertTrue(kwargs["item_flags"][os.path.abspath(root2)]["favorite"])
            self.assertNotIn(ws_id, app_module.ZIP_WORKSPACES)

    def test_job_manager_cleanup_dirs_and_album_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            cleanup_target = Path(tmp) / "ws_to_remove"
            (cleanup_target / "sub").mkdir(parents=True)
            f1 = cleanup_target / "sub" / "a.jpg"
            f1.write_bytes(b"aaa")
            f2 = cleanup_target / "b.jpg"
            f2.write_bytes(b"bbbb")

            class FakeUploader:
                def __init__(self):
                    self.upload_flags = []
                    self.albums = []

                def upload_media(self, path, folder_name="Pictures", archive=False, favorite=False, **kwargs):
                    self.upload_flags.append((os.path.basename(path), archive, favorite))
                    return {
                        "success": True,
                        "file_name": os.path.basename(path),
                        "media_key": "KEY:" + os.path.basename(path),
                        "file_id_hex": "KEY:" + os.path.basename(path),
                        "archived": archive,
                        "favorited": favorite,
                    }

                def add_media_to_album_group(self, album_name, keys, existing_album_key=None, fallback_media_keys=None):
                    self.albums.append((album_name, sorted(keys)))
                    return {"album_key": "ALB:" + album_name, "created": True, "added": len(keys)}

            uploader = FakeUploader()
            ledger = Ledger(str(Path(tmp) / "ledger.db"))
            try:
                jm = JobManager(uploader, ledger)
                flags = {
                    str(f1): {"archive": True, "favorite": False, "album_name": "2026-12"},
                    str(f2): {"archive": False, "favorite": True, "album_name": "2026-12"},
                }
                job = jm.start_job(
                    [str(f1), str(f2)],
                    workers=2,
                    album_mode="per_folder",
                    item_flags=flags,
                    cleanup_dirs=[str(cleanup_target)],
                )
                deadline = time.time() + 10
                cur = None
                while time.time() < deadline:
                    cur = jm.get_job(job["id"])
                    if cur["status"] in ("done", "error", "cancelled"):
                        break
                    time.sleep(0.05)
                self.assertIsNotNone(cur)
                self.assertEqual(cur["status"], "done", cur)
                self.assertEqual(cur["success"], 2)
                self.assertFalse(cleanup_target.exists(), "Временная папка workspace должна быть удалена после задания")
                self.assertIn(("a.jpg", True, False), uploader.upload_flags)
                self.assertIn(("b.jpg", False, True), uploader.upload_flags)
                self.assertEqual(uploader.albums, [("2026-12", sorted(["KEY:a.jpg", "KEY:b.jpg"]))])
            finally:
                ledger.close()


class ShareXFolderInstallTests(unittest.TestCase):
    def test_scan_standard_sharex_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            docs = base / "Documents"
            profile = base / "Profile"
            shots = docs / "ShareX" / "Screenshots"
            shots.mkdir(parents=True)
            with mock.patch.object(bridge_mod, "_windows_documents_dir", return_value=docs), \
                 mock.patch.dict(os.environ, {"USERPROFILE": str(profile)}):
                found = bridge_mod.scan_standard_sharex_folder()
                self.assertIsNotNone(found)
                self.assertEqual(found.resolve(), shots.resolve())

            # Удаляем Screenshots — стандартный скан должен вернуть None, даже если папка ShareX осталась
            shutil.rmtree(shots)
            with mock.patch.object(bridge_mod, "_windows_documents_dir", return_value=docs), \
                 mock.patch.dict(os.environ, {"USERPROFILE": str(profile)}):
                self.assertIsNone(bridge_mod.scan_standard_sharex_folder())

    def test_resolve_install_folder_manual_input_and_non_interactive(self):
        with tempfile.TemporaryDirectory() as tmp:
            good_dir = Path(tmp) / "MyShots"
            good_dir.mkdir()
            bad_path = str(Path(tmp) / "does_not_exist")
            args = types.SimpleNamespace(folder=None)

            fake_stdin = mock.MagicMock()
            fake_stdin.isatty.return_value = True
            with mock.patch.object(bridge_mod, "scan_standard_sharex_folder", return_value=None), \
                 mock.patch.object(sys, "stdin", fake_stdin), \
                 mock.patch("builtins.input", side_effect=[bad_path, f'"{good_dir}"']):
                resolved = bridge_mod._resolve_install_folder(args)
                self.assertEqual(resolved, good_dir)

            # Пустой ввод в интерактивном режиме -> отмена (None)
            with mock.patch.object(bridge_mod, "scan_standard_sharex_folder", return_value=None), \
                 mock.patch.object(sys, "stdin", fake_stdin), \
                 mock.patch("builtins.input", side_effect=[""]):
                self.assertIsNone(bridge_mod._resolve_install_folder(args))

            # Неинтерактивный режим без пути -> None без попытки ввода
            fake_stdin_non = mock.MagicMock()
            fake_stdin_non.isatty.return_value = False
            with mock.patch.object(bridge_mod, "scan_standard_sharex_folder", return_value=None), \
                 mock.patch.object(sys, "stdin", fake_stdin_non), \
                 mock.patch("builtins.input", side_effect=AssertionError("input must not be called")):
                self.assertIsNone(bridge_mod._resolve_install_folder(args))

            # Явно переданный существующий --folder работает без сканирования и ввода
            args_explicit = types.SimpleNamespace(folder=f'"{good_dir}"')
            with mock.patch.object(bridge_mod, "scan_standard_sharex_folder") as scan_mock, \
                 mock.patch("builtins.input", side_effect=AssertionError("input must not be called")):
                self.assertEqual(bridge_mod._resolve_install_folder(args_explicit), good_dir)
                scan_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
