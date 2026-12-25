"""Тесты LAN-клиента (pixel_client.py) и лаунчера ПКМ (context_menu_launcher.py)."""

import importlib.util
import json
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_module(name, rel_path):
    path = ROOT / rel_path
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


client_mod = _load_module("pixel_client_test", "integrations/lan_client/pixel_client.py")
launcher_mod = _load_module("ctx_launcher_test", "integrations/windows/context_menu_launcher.py")


class MockIngestServer(BaseHTTPRequestHandler):
    calls = []

    def _send(self, obj, status=200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length) if length else b""
        MockIngestServer.calls.append((self.path, self.headers.get("X-LAN-Key"), body))
        if self.path == "/api/ingest/start":
            self._send({"success": True, "session": {"id": "S1", "received": 0}})
        elif self.path.startswith("/api/ingest/S1/file"):
            self._send({"success": True, "received": 1})
        elif self.path == "/api/ingest/S1/seal":
            self._send({"success": True, "session": {"id": "S1", "status": "running", "phase": "uploading"}})
        else:
            self._send({"error": "unknown path"}, 404)

    def log_message(self, *args):
        pass


class LanClientTests(unittest.TestCase):
    def test_scan_local_inputs_and_send_paths_pipeline(self):
        MockIngestServer.calls = []
        server = ThreadingHTTPServer(("127.0.0.1", 0), MockIngestServer)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_address[1]

        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                sub = root / "2026-12"
                sub.mkdir()
                big_data = os.urandom(2 * 1024 * 1024)  # 2 МБ — проверяем потоковую отправку тела
                (sub / "a.jpg").write_bytes(big_data)
                (sub / "b.mp4").write_bytes(b"video-bytes")
                (sub / "notes.txt").write_text("skip")

                items, zips = client_mod.scan_local_inputs([str(root)])
                self.assertEqual(len(items), 2)
                self.assertEqual(len(zips), 0)
                # rel_dir содержит имя родительской папки 2026-12 для файлов из неё
                rels = [r for _p, r in items]
                self.assertTrue(any(r.endswith("2026-12") for r in rels), rels)

                cfg = {
                    "server": f"http://127.0.0.1:{port}",
                    "lan_key": "lan-secret",
                    "workers": 2,
                    "archive": True,
                    "favorite": False,
                }
                sess = client_mod.send_paths([str(root)], cfg, archive=True, album_from_folder=True)
                self.assertEqual(sess["id"], "S1")

                file_posts = [(k, body) for p, k, body in MockIngestServer.calls if p.startswith("/api/ingest/S1/file")]
                self.assertEqual(len(file_posts), 2)
                for key, body in file_posts:
                    self.assertEqual(key, "lan-secret")  # ключ LAN передаётся заголовком
                    self.assertIn(b'name="archive"\r\n\r\n1', body)
                    self.assertIn(b"2026-12", body)
                # В теле одного из запросов ровно наши 2 МБ данных (потоковая отправка без искажения)
                self.assertTrue(any(big_data[:1024] in body and big_data[-1024:] in body for _k, body in file_posts))
                self.assertTrue(any(p == "/api/ingest/S1/seal" for p, _k, _b in MockIngestServer.calls))
        finally:
            server.shutdown()
            server.server_close()


class ContextLauncherHelperTests(unittest.TestCase):
    def test_expand_missing_paths_for_dir_and_zip(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            folder = base / "Trip"
            (folder / "2026-05").mkdir(parents=True)
            (folder / "root.png").write_bytes(b"png")
            (folder / "2026-05" / "sub.jpg").write_bytes(b"jpg")
            (folder / "ignore.docx").write_text("doc")
            (base / "pack.zip").write_bytes(b"PK")

            media_items, zip_files = launcher_mod.expand_missing_paths([str(folder), str(base / "pack.zip")])
            names = sorted(os.path.basename(fp) for fp, _rel in media_items)
            self.assertEqual(names, ["root.png", "sub.jpg"])
            rels = sorted(rel for _fp, rel in media_items)
            self.assertIn(os.path.join("Trip", "2026-05"), rels)
            self.assertEqual(zip_files, [str(base / "pack.zip")])

    def test_send_modal_multiselect_single_window_with_lan_key_and_staging(self):
        import webbrowser
        from urllib import request as urlrequest

        requested = []

        class FakeResp:
            def __init__(self, payload):
                self._payload = json.dumps(payload).encode("utf-8")
                self.status = 200

            def read(self):
                return self._payload

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_urlopen(req, timeout=30):
            url = req.full_url
            path = url.split("/", 3)[3] if url.count("/") >= 3 else url
            path = "/" + path if not path.startswith("/") else path
            requested.append((path, req.headers.get("X-lan-key") or req.headers.get("X-LAN-Key")))
            if path.endswith("/api/context/prepare"):
                # Сервер не видит пути клиентского ПК -> просит догрузить их в staging
                return FakeResp({"draft_id": "LD1", "ready": False, "missing_paths": last_missing["paths"]})
            if path.endswith("/expect") or path.endswith("/finalize-upload") or path.endswith("/file"):
                return FakeResp({"success": True})
            return FakeResp({"error": "unexpected url " + path}, )

        last_missing = {"paths": []}

        with tempfile.TemporaryDirectory() as tmp:
            appdata = Path(tmp) / "AppData"
            media_dir = Path(tmp) / "Holiday"
            media_dir.mkdir()
            f1 = media_dir / "one.jpg"
            f2 = media_dir / "two.jpg"
            f1.write_bytes(b"img1")
            f2.write_bytes(b"img2")
            last_missing["paths"] = [str(media_dir)]

            env = {"APPDATA": str(appdata), "PIXEL_PHOTOS_CTX_CONFIG": ""}
            with mock.patch.dict(os.environ, env), \
                 mock.patch("urllib.request.urlopen", side_effect=fake_urlopen), \
                 mock.patch.object(webbrowser, "open") as open_mock:
                client_mod.save_config({
                    "server": "http://192.168.1.50:5000",
                    "lan_key": "secretLAN",
                    "workers": 4,
                })
                rc = client_mod.main(["send-modal", str(f1), str(f2)])

            self.assertEqual(rc, 0)
            # Окно браузера открыто РОВНО ОДИН раз и содержит ключ LAN + draft
            self.assertEqual(open_mock.call_count, 1, f"Ожидали 1 окно браузера, открыто {open_mock.call_count}")
            opened_url = open_mock.call_args.args[0]
            self.assertIn("key=secretLAN", opened_url)
            self.assertIn("draft=LD1", opened_url)

            # Файлы догружены в staging черновика, ключ LAN передавался заголовком, finalize отправлен
            paths_hit = [p for p, _k in requested]
            self.assertIn("/api/context/draft/LD1/file", paths_hit)
            self.assertIn("/api/context/draft/LD1/expect", paths_hit)
            self.assertIn("/api/context/draft/LD1/finalize-upload", paths_hit)
            self.assertTrue(all(k == "secretLAN" for _p, k in requested), f"Нет X-LAN-Key в части запросов: {requested[:5]}")

    def test_collect_paths_for_single_call_returns_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            f1 = Path(tmp) / "one.jpg"
            f1.write_bytes(b"1")
            res = launcher_mod.collect_multi_select_paths([str(f1)])
            self.assertEqual(res, [str(f1.resolve())])


if __name__ == "__main__":
    unittest.main()
