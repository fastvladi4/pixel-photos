"""Тесты новых модулей: Git-обновление, системная интеграция (fake реестр/Startup), потоковый приём, черновики ПКМ и LAN-ключ."""

import io
import json
import os
import shutil
import subprocess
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
from backend.core import updater  # noqa: E402
from backend.core.app_settings import save_settings  # noqa: E402
from backend.core.ingest import IngestManager  # noqa: E402
from backend.core.jobs import JobManager, Ledger  # noqa: E402
from backend.core.server_control import SystemIntegration, make_qr_svg, get_lan_ipv4s  # noqa: E402
from backend.core.uploader import GooglePhotosUploader, _ThreadSessionPool  # noqa: E402
from backend.utils.file_utils import is_supported_media  # noqa: E402


# ---------------------------------------------------------------------------
# Git updater
# ---------------------------------------------------------------------------

class UpdaterTests(unittest.TestCase):
    def test_find_git_searches_github_desktop_bundled(self):
        with tempfile.TemporaryDirectory() as tmp:
            local_app = Path(tmp)
            for ver in ("app-4.0.1", "app-4.0.2"):
                exe = local_app / "GitHubDesktop" / ver / "resources" / "app" / "git" / "cmd" / "git.exe"
                exe.parent.mkdir(parents=True)
                exe.write_text("MZ", encoding="ascii")
            with mock.patch.object(updater.shutil, "which", return_value=None), \
                 mock.patch.dict(os.environ, {"LOCALAPPDATA": str(local_app), "GP_GIT": ""}):
                found = updater.find_git()
                self.assertIsNotNone(found)
                self.assertIn("GitHubDesktop", found)
                self.assertTrue(Path(found).is_file())

    def test_get_status_reports_behind_and_requirements(self):
        def fake_run_git(base_dir, args, timeout=45):
            key = " ".join(args)
            out = ""
            if key == "rev-parse --abbrev-ref HEAD":
                out = "main\n"
            elif key == "rev-parse HEAD":
                out = "aaaa1111\n"
            elif key == "rev-parse --short HEAD":
                out = "aaaa111\n"
            elif key == "log -1 --format=%s":
                out = "Current commit\n"
            elif key == "log -1 --format=%cI":
                out = "2026-12-25T12:00:00Z\n"
            elif key == "rev-parse --verify origin/main":
                out = "bbbb2222\n"
            elif key == "log -1 --format=%s origin/main":
                out = "Remote commit\n"
            elif key == "rev-list --count HEAD..origin/main":
                out = "3\n"
            elif key == "rev-list --count origin/main..HEAD":
                out = "1\n"
            elif key.startswith("diff --name-only"):
                out = "requirements.txt\napp.py\n"
            elif key.startswith("status --porcelain"):
                out = " M app.py\n"
            return subprocess.CompletedProcess(args, 0, stdout=out, stderr="")

        with mock.patch.object(updater, "find_git", return_value="git"), \
             mock.patch.object(updater, "_run_git", side_effect=fake_run_git):
            with tempfile.TemporaryDirectory() as tmp:
                (Path(tmp) / ".git").mkdir()
                st = updater.get_status(Path(tmp), fetch=False)
                self.assertTrue(st["is_repo"])
                self.assertTrue(st["dirty"])
                self.assertEqual(st["behind"], 3)
                self.assertEqual(st["ahead"], 1)
                self.assertTrue(st["requirements_changed"])
                self.assertEqual(st["short_head"], "aaaa111")

    def test_apply_update_ff_only_stash_and_pip(self):
        calls = []

        def fake_runner(base_dir, kind, args, timeout):
            calls.append((kind, list(args)))
            if kind == "pip":
                return subprocess.CompletedProcess(args, 0, stdout="installed", stderr="")
            key = " ".join(args)
            out = ""
            code = 0
            if key == "rev-parse --abbrev-ref HEAD":
                out = "main\n"
            elif key == "rev-parse HEAD":
                out = "bbbb2222\n" if any(c[1][:2] == ["pull"] or c[1][:1] == ["pull"] for c in calls) else "aaaa1111\n"
            elif key.startswith("rev-list --count"):
                out = "2\n" if "..origin/main" in key and not key.startswith("origin") else "0\n"
            elif key.startswith("status --porcelain"):
                out = " M local.py\n"
            elif key.startswith("diff --name-only"):
                out = "requirements.txt\n" if "aaaa1111..bbbb2222" in key else ""
            elif key.startswith("rev-parse --verify"):
                out = "bbbb2222\n"
            return subprocess.CompletedProcess(args, code, stdout=out, stderr="")

        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".git").mkdir()
            with mock.patch.object(updater, "find_git", return_value="git"):
                # Без stash локальные правки запрещают pull
                with self.assertRaises(updater.UpdateError) as ctx:
                    updater.apply_update(Path(tmp), runner=fake_runner, stash_local=False)
                self.assertEqual(ctx.exception.code, "dirty_tree")
                self.assertFalse(any(c[0] == "git" and c[1][:1] == ["pull"] for c in calls))

                calls.clear()
                res = updater.apply_update(Path(tmp), runner=fake_runner, stash_local=True)
                self.assertTrue(res["updated"])
                self.assertTrue(res["stashed"])
                self.assertTrue(res["deps_installed"])
                git_cmds = [c[1] for c in calls if c[0] == "git"]
                self.assertTrue(any(c[:1] == ["stash"] for c in git_cmds))
                self.assertTrue(any(c == ["pull", "--ff-only", "origin", "main"] for c in git_cmds))
                self.assertTrue(any(c[0] == "pip" and c[1] == ["install", "-r", "requirements.txt"] for c in calls))

    def test_pending_update_and_supervised_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            self.assertIsNone(updater._read_pending(base))
            updater.set_pending(base, {"stash_local": True})
            self.assertTrue(updater._read_pending(base)["stash_local"])
            updater.clear_pending(base)
            self.assertIsNone(updater._read_pending(base))

            with mock.patch.dict(os.environ, {"GP_SUPERVISED": "1"}):
                self.assertTrue(updater.is_supervised(base))
            with mock.patch.dict(os.environ, {"GP_SUPERVISED": "0"}):
                self.assertFalse(updater.is_supervised(base))


# ---------------------------------------------------------------------------
# Fake реестр Windows (не трогает системный реестр!)
# ---------------------------------------------------------------------------

class FakeWinReg:
    HKEY_CURRENT_USER = "HKCU"
    KEY_READ = 0x20019
    KEY_SET_VALUE = 0x0002
    REG_SZ = 1

    def __init__(self):
        self.store = {}  # subkey.lower() -> {value_name: value}
        self.closed = []

    def OpenKey(self, root, subkey, reserved=0, access=0):
        if subkey.lower() not in self.store:
            raise FileNotFoundError(subkey)
        return ("handle", subkey.lower())

    def CreateKeyEx(self, root, subkey, reserved=0, access=0):
        key = subkey.lower()
        self.store.setdefault(key, {})
        return ("handle", key)

    def SetValueEx(self, handle, name, reserved, typ, value):
        key = handle[1]
        self.store[key][name] = value

    def CloseKey(self, handle):
        self.closed.append(handle[1])

    def DeleteKey(self, root, subkey):
        key = subkey.lower()
        if key not in self.store:
            raise FileNotFoundError(subkey)
        del self.store[key]


class SystemIntegrationTests(unittest.TestCase):
    def test_context_menu_register_unregister_fake_registry(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_reg = FakeWinReg()
            base = ROOT
            si = SystemIntegration(
                base_dir=base,
                startup_dir=Path(tmp) / "Startup",
                config_dir=Path(tmp) / "AppData" / "PixelPhotos",
                reg=fake_reg,
            )
            self.assertFalse(si.is_context_menu_enabled())
            si.set_context_menu(True, server_url="http://192.168.1.50:5000", lan_key="abc")
            self.assertTrue(si.is_context_menu_enabled())

            cmd = fake_reg.store[r"software\classes\*\shell\pixelphotos\command"][""]
            self.assertIn("context_menu_launcher.py", cmd)
            self.assertIn('"%1"', cmd)
            verb = fake_reg.store[r"software\classes\directory\shell\pixelphotos"]["MUIVerb"]
            self.assertEqual(verb, "Загрузить через Pixel Photos")
            cfg = si.read_context_config()
            self.assertEqual(cfg["server_url"], "http://192.168.1.50:5000")
            self.assertEqual(cfg["lan_key"], "abc")

            # Переключение сервера без перезаписи реестра и без потери ключа
            si.write_context_config("http://192.168.1.77:5000", cfg["lan_key"])
            self.assertEqual(si.read_context_config()["server_url"], "http://192.168.1.77:5000")

            si.set_context_menu(False)
            self.assertFalse(si.is_context_menu_enabled())
            self.assertEqual(len(fake_reg.store), 0)

    def test_autostart_shortcut_in_temp_startup_dir(self):
        written = []

        def fake_writer(target, pythonw, arguments, workdir):
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(f"{pythonw}|{arguments}|{workdir}", encoding="utf-8")
            written.append(str(target))

        with tempfile.TemporaryDirectory() as tmp:
            si = SystemIntegration(
                base_dir=ROOT,
                startup_dir=Path(tmp) / "Startup",
                config_dir=Path(tmp) / "Cfg",
                shortcut_writer=fake_writer,
            )
            self.assertFalse(si.is_autostart_enabled())
            si.set_autostart(True)
            self.assertTrue(si.is_autostart_enabled())
            self.assertEqual(written, [str(si.shortcut_path())])
            content = si.shortcut_path().read_text(encoding="utf-8")
            self.assertIn("tray_app.py", content)
            si.set_autostart(False)
            self.assertFalse(si.is_autostart_enabled())

    def test_qr_svg_and_lan_ips(self):
        svg = make_qr_svg("http://192.168.1.50:5000")
        self.assertTrue(svg.lstrip().startswith("<svg"), svg[:60])
        self.assertIn("<path", svg)
        ips = get_lan_ipv4s()
        self.assertIsInstance(ips, list)
        for ip in ips:
            self.assertFalse(ip.startswith("127."))


# ---------------------------------------------------------------------------
# Потоковый приём (реальный JobManager с фейковым загрузчиком)
# ---------------------------------------------------------------------------

class FakeUploader:
    def __init__(self):
        self.uploaded = []
        self.albums = []

    def upload_media(self, path, folder_name="Pictures", archive=False, favorite=False, **kwargs):
        time.sleep(0.01)
        self.uploaded.append((os.path.basename(path), archive, favorite))
        cb = kwargs.get("progress_callback")
        if cb:
            cb({"phase": "uploading", "path": path, "filename": os.path.basename(path), "bytes_completed": 50, "bytes_total": 100})
        return {"success": True, "file_name": os.path.basename(path), "media_key": "MK_" + os.path.basename(path)}

    def add_media_to_album_group(self, album_name, keys, existing_album_key=None, fallback_media_keys=None):
        self.albums.append((album_name, list(keys)))
        return {"album_key": "ALB_" + album_name, "created": existing_album_key is None, "added": len(keys)}


class IngestTests(unittest.TestCase):
    def test_ingest_streaming_chunks_cleanup_and_albums(self):
        from werkzeug.datastructures import FileStorage
        with tempfile.TemporaryDirectory() as tmp:
            uploader = FakeUploader()
            ledger = Ledger(str(Path(tmp) / "ledger.db"))
            jm = JobManager(uploader, ledger)
            try:
                mgr = IngestManager(jm, is_supported_media, chunk_max_files=2, chunk_max_bytes=50 * 1024 * 1024)
                st = mgr.create_session(expected_total=5, workers=2, album_mode="per_folder", auto_flush=True, default_archive=True)
                sid = st["id"]
                self.assertEqual(st["phase"], "receiving")
                session_dir = mgr._sessions[sid]["dir"]

                for i in range(5):
                    fs = FileStorage(stream=io.BytesIO(f"data-{i}".encode()), filename=f"pic_{i}.jpg")
                    mgr.add_file(sid, fs, rel_dir=f"2026-12", album_name="", archive=True, favorite=(i % 2 == 0), last_modified=1700000000000 + i * 1000)
                # После 4 файлов два чанка должны уже стартовать, пока сессия ещё открыта (приём не ждёт Google!)
                mid = mgr.get_session(sid)
                self.assertEqual(mid["received"], 5)
                self.assertGreaterEqual(mid["dispatched"], 4)
                self.assertEqual(mid["phase"], "receiving")

                # Файл после закрытия сессии запрещён
                mgr.seal_session(sid)
                with self.assertRaises(ValueError):
                    mgr.add_file(sid, FileStorage(stream=io.BytesIO(b"x"), filename="late.jpg"))

                deadline = time.time() + 10
                final = None
                while time.time() < deadline:
                    final = mgr.get_session(sid)
                    if final["status"] == "done":
                        break
                    time.sleep(0.05)
                self.assertEqual(final["status"], "done")
                self.assertEqual(final["done"], 5)
                self.assertEqual(final["success"], 5)
                self.assertFalse(os.path.exists(session_dir), "Папка staging должна быть очищена после завершения заданий")
                self.assertTrue(all(arc is True for _n, arc, _f in uploader.uploaded))
                self.assertIn(("pic_0.jpg", True, True), uploader.uploaded)
                self.assertTrue(any(name == "2026-12" for name, _keys in uploader.albums), uploader.albums)
            finally:
                ledger.close()

    def test_ingest_rejects_non_media_and_empty_files(self):
        from werkzeug.datastructures import FileStorage
        mgr = IngestManager(object(), is_supported_media)
        with tempfile.TemporaryDirectory() as tmp:
            st = mgr.create_session()
            sid = st["id"]
            try:
                with self.assertRaises(ValueError):
                    mgr.add_file(sid, FileStorage(stream=io.BytesIO(b"hi"), filename="notes.txt"))
                with self.assertRaises(ValueError):
                    mgr.add_file(sid, FileStorage(stream=io.BytesIO(b""), filename="empty.jpg"))
            finally:
                sdir = mgr._sessions[sid]["dir"]
                mgr._sessions.pop(sid, None)
                shutil.rmtree(sdir, ignore_errors=True)


# ---------------------------------------------------------------------------
# Черновики контекстного меню ПКМ
# ---------------------------------------------------------------------------

class ContextDraftTests(unittest.TestCase):
    def _make_managers(self, tmp):
        started = []

        class FakeJobs:
            def start_job(self, paths, **kwargs):
                started.append((list(paths), kwargs))
                return {"id": "JOBCTX", "total": len(paths), "workers": kwargs.get("workers", 3)}

        ctx_mod = sys.modules["backend.core.context_drafts"]
        orig_zip_prepare = app_module._zip_prepare_root
        # Используем реальный _create_zip_workspace (не трогает сеть), но очищаем в finally
        mgr = app_module.ContextDraftManager(
            jobs=FakeJobs(),
            tree_node_fn=lambda p: app_module._tree_node_for_path(p, "all"),
            is_media_fn=is_supported_media,
            zip_prepare_fn=app_module._zip_prepare_root,
            take_workspaces_fn=app_module._take_workspaces_dirs,
            cleanup_workspaces_fn=app_module._cleanup_workspaces_now,
        )
        return mgr, started

    def test_local_draft_and_security_path_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Sub").mkdir()
            (root / "a.jpg").write_bytes(b"a" * 100)
            (root / "Sub" / "b.jpg").write_bytes(b"b" * 200)
            outside = root.parent / "outside_ctx_test.jpg"
            outside.write_bytes(b"outside")
            try:
                mgr, started = self._make_managers(root)
                res = mgr.create([str(root)])
                did = res["draft_id"]
                self.assertTrue(res["ready"])
                d = mgr.get_draft(did)
                self.assertEqual(d["file_count"], 2)

                # Пытаемся подсунуть чужой файл outside в items — должен быть отфильтрован!
                a_path = str(root / "a.jpg")
                with self.assertRaises(ValueError):
                    mgr.start_job(did, {"items": [{"path": str(outside), "archive": False, "favorite": False}]})
                self.assertEqual(len(started), 0)

                job = mgr.start_job(did, {"items": [{"path": a_path, "archive": True, "favorite": True}], "album_mode": "per_folder"})
                self.assertEqual(job["id"], "JOBCTX")
                paths, kwargs = started[0]
                self.assertEqual(paths, [os.path.abspath(a_path)])
                self.assertEqual(kwargs["item_flags"][os.path.abspath(a_path)], {"archive": True, "favorite": True, "album_name": root.name})
                # У локальных путей staging нет — cleanup_dirs пуст, пользовательские папки НЕ удаляются
                self.assertEqual(kwargs["cleanup_dirs"], [])
                self.assertTrue(outside.exists(), "Чужой файл не должен удаляться")
            finally:
                outside.unlink(missing_ok=True)

    def test_remote_draft_staging_idempotent_tree_and_cleanup_dirs(self):
        from werkzeug.datastructures import FileStorage
        with tempfile.TemporaryDirectory() as tmp:
            mgr, started = self._make_managers(Path(tmp))
            res = mgr.create([r"\\OTHER_PC\Photos\Holiday2026"])
            did = res["draft_id"]
            self.assertFalse(res["ready"])
            self.assertEqual(res["missing_paths"], [r"\\OTHER_PC\Photos\Holiday2026"])

            mgr.expect_upload(did, 2)
            mgr.add_uploaded_file(did, FileStorage(stream=io.BytesIO(b"1"), filename="x1.jpg"), rel_dir="Holiday2026", last_modified=1700000000)
            mgr.add_uploaded_file(did, FileStorage(stream=io.BytesIO(b"22"), filename="x2.jpg"), rel_dir="Holiday2026/Sub", last_modified=1700000001)
            mgr.finalize_upload(did)

            d1 = mgr.get_draft(did)
            time.sleep(0.01)
            d2 = mgr.get_draft(did)
            # Повторные опросы НЕ должны дублировать узлы!
            self.assertEqual(d1["file_count"], 2)
            self.assertEqual(d2["file_count"], 2)
            self.assertEqual(d2["root"]["file_count"], 2)
            self.assertFalse(d2["staging_open"])

            st_dir = mgr._drafts[did]["staging_dir"]
            items = [{"path": it["path"], "archive": False, "favorite": True} for it in mgr._drafts[did]["uploaded_items"]]
            job = mgr.start_job(did, {"items": items[:1], "album_mode": "per_folder"})
            self.assertEqual(job["total"], 1)
            paths, kwargs = started[0]
            self.assertEqual(len(paths), 1)
            self.assertEqual(kwargs["cleanup_dirs"], [st_dir])
            self.assertTrue(kwargs["item_flags"][paths[0]]["favorite"])

    def test_context_endpoints_via_flask_client(self):
        fake_auth = mock.MagicMock()
        fake_auth.is_authenticated.return_value = True
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "solo.jpg"
            f.write_bytes(b"solo")
            with mock.patch.object(app_module, "auth_manager", fake_auth):
                # Подменяем jobs в глобали приложения на фейковый, чтобы draft_manager создался под него
                orig_jobs = app_module.jobs
                orig_dm = app_module.draft_manager

                class FakeJobs:
                    def start_job(self, paths, **kw):
                        return {"id": "APIJOB", "total": len(paths), "workers": kw.get("workers", 3)}

                app_module.jobs = FakeJobs()
                app_module.draft_manager = None
                try:
                    client = app_module.app.test_client()
                    r = client.post("/api/context/prepare", json={"paths": [str(f)]})
                    self.assertEqual(r.status_code, 200, r.get_json())
                    did = r.get_json()["draft_id"]
                    g = client.get(f"/api/context/draft/{did}")
                    self.assertEqual(g.status_code, 200)
                    st = client.post(f"/api/context/draft/{did}/start", json={
                        "items": [{"path": str(f), "archive": True, "favorite": False}],
                        "album_mode": "none",
                    })
                    self.assertEqual(st.status_code, 200, st.get_json())
                    self.assertEqual(st.get_json()["job"]["id"], "APIJOB")
                finally:
                    app_module.jobs = orig_jobs
                    app_module.draft_manager = orig_dm


# ---------------------------------------------------------------------------
# LAN-ключ и keep-alive сессии / SHA-1
# ---------------------------------------------------------------------------

class LanKeyAndUploaderOptimizationTests(unittest.TestCase):
    def test_lan_client_bat_carries_sanitized_key_to_downloads_and_install(self):
        client = app_module.app.test_client()
        r = client.get("/api/client/install-client.bat?server=http://192.168.1.50:5000&key=myLAN-key_1", environ_base={"REMOTE_ADDR": "127.0.0.1"})
        self.assertEqual(r.status_code, 200)
        text = r.data.decode("ascii")
        self.assertIn("\r\n", text)
        self.assertIn('set "LAN_KEY=myLAN-key_1"', text)
        self.assertIn("/api/client/pixel_client.py%LAN_KEY_QS%", text)
        self.assertIn('install --server "%SERVER_URL%" --lan-key "%LAN_KEY%"', text)

        # Попытка подсунуть кавычки/операторы в ключ санитизируется
        r_bad = client.get('/api/client/install-client.bat?key=abc%22%26bad%3D1', environ_base={"REMOTE_ADDR": "127.0.0.1"})
        t_bad = r_bad.data.decode("ascii")
        self.assertIn('set "LAN_KEY=abcbad1"', t_bad)
        self.assertNotIn('set "LAN_KEY=abc"', t_bad)

    def test_lan_key_guard_blocks_remote_without_key_and_allows_loopback(self):
        fake_auth = mock.MagicMock()
        fake_auth.get_status.return_value = {"authenticated": True, "email": "test@example.com"}
        fake_auth.is_authenticated.return_value = True
        with tempfile.TemporaryDirectory() as tmp:
            spath = str(Path(tmp) / "app_settings.json")
            save_settings(spath, {"lan_key": "secretLAN", "lan_access": True})
            with mock.patch.object(app_module, "SETTINGS_PATH", spath), \
                 mock.patch.object(app_module, "auth_manager", fake_auth):
                app_module._SETTINGS_CACHE["mtime"] = None
                app_module._SETTINGS_CACHE["data"] = None
                client = app_module.app.test_client()
                try:
                    r1 = client.get("/api/auth/status", environ_base={"REMOTE_ADDR": "192.168.1.13"})
                    self.assertEqual(r1.status_code, 401)
                    self.assertEqual(r1.get_json()["code"], "lan_key_required")

                    r2 = client.get("/api/auth/status", environ_base={"REMOTE_ADDR": "192.168.1.13"}, headers={"X-LAN-Key": "secretLAN"})
                    self.assertEqual(r2.status_code, 200)

                    r3 = client.get("/api/auth/status", environ_base={"REMOTE_ADDR": "127.0.0.1"})
                    self.assertEqual(r3.status_code, 200)
                finally:
                    app_module._SETTINGS_CACHE["mtime"] = None
                    app_module._SETTINGS_CACHE["data"] = None

    def test_session_pool_reuses_connection_and_does_not_close_on_scope_exit(self):
        pool = _ThreadSessionPool()
        try:
            with pool.new_session() as s1:
                pass
            with pool.new_session() as s2:
                pass
            self.assertIs(s1, s2)
        finally:
            pool.close_all()

    def test_uploader_hashes_once_and_passes_hash_to_gpmc(self):
        with tempfile.TemporaryDirectory() as tmp:
            fp = os.path.join(tmp, "photo.jpg")
            with open(fp, "wb") as f:
                f.write(b"hello world" * 50)
            auth = mock.MagicMock()
            auth.get_auth_data.return_value = "androidId=x&Email=a%40b.c&Token=t&service=photos.native"
            fake_client = mock.MagicMock()
            fake_client.upload.return_value = {Path(fp).as_posix(): "MK1"}

            real_get_sha1 = app_module.__dict__ and __import__("backend.utils.file_utils", fromlist=["get_sha1_hash"]).get_sha1_hash
            with mock.patch("backend.core.uploader.Client", return_value=fake_client), \
                 mock.patch("backend.core.uploader.get_sha1_hash", wraps=real_get_sha1) as sha_spy:
                up = GooglePhotosUploader(auth)
                res = up.upload_media(fp, archive=True, favorite=True)
            self.assertTrue(res["success"])
            self.assertTrue(res["archived"])
            self.assertTrue(res["favorited"])
            self.assertEqual(sha_spy.call_count, 1, "SHA-1 должен вычисляться только один раз")
            target_arg = fake_client.upload.call_args.kwargs["target"]
            self.assertIsInstance(target_arg, dict)
            entry = next(iter(target_arg.values()))
            self.assertIn("hash", entry)


if __name__ == "__main__":
    unittest.main()
