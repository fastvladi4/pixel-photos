"""Тесты ShareX Auto-Bridge (фоновой авто-загрузки новых скриншотов) без реального ShareX."""

import importlib.util
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app as app_module  # noqa: E402

BRIDGE_PATH = ROOT / "integrations" / "sharex" / "sharex_bridge.py"
_spec = importlib.util.spec_from_file_location("sharex_bridge", BRIDGE_PATH)
bridge_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bridge_mod)


class MockReceiver(BaseHTTPRequestHandler):
    received = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        ctype = self.headers.get("Content-Type", "")
        MockReceiver.received.append((self.path, ctype, body))
        payload = json.dumps({"success": True, "url": "https://photos.google.com/photo/TEST_KEY"}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


class BridgeTests(unittest.TestCase):
    def test_upload_file_multipart_and_bridge_processing(self):
        MockReceiver.received = []
        server = ThreadingHTTPServer(("127.0.0.1", 0), MockReceiver)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_address[1]}"

        try:
            with tempfile.TemporaryDirectory() as tmp:
                # Перенаправляем служебные файлы bridge в temp
                old_paths = (bridge_mod.STATE_PATH, bridge_mod.STATUS_PATH, bridge_mod.LOG_PATH, bridge_mod.APP_DIR)
                bridge_mod.APP_DIR = Path(tmp)
                bridge_mod.STATE_PATH = Path(tmp) / "state.json"
                bridge_mod.STATUS_PATH = Path(tmp) / "status.json"
                bridge_mod.LOG_PATH = Path(tmp) / "bridge.log"
                try:
                    watch = Path(tmp) / "Screenshots" / "2026-12"
                    watch.mkdir(parents=True)
                    mtime = 1700000000.0
                    f1 = watch / "shot_test.png"
                    f1.write_bytes(b"png-binary-data-1234")
                    os.utime(f1, (mtime, mtime))
                    (watch / "notes.txt").write_text("ignore")

                    bridge = bridge_mod.Bridge({
                        "server": url,
                        "watch_folder": str(watch.parent),
                        "album_name": "ShareX",
                        "archive": False,
                        "favorite": False,
                        "start_after": 0,
                        "sync_existing": True,
                    })
                    scanned = bridge.scan_files()
                    self.assertEqual(len(scanned), 1)
                    path, size, mtime2 = scanned[0]
                    self.assertTrue(bridge.is_candidate(path, size, mtime2))
                    # Первая проверка фиксирует размер, не отправляет
                    self.assertFalse(bridge.is_stable(path, size))
                    time.sleep(0.05)
                    bridge.settle_seconds = 0.01
                    self.assertTrue(bridge.is_stable(path, size))
                    bridge.process_file(path, size, mtime2)

                    self.assertEqual(bridge.uploaded_count, 1)
                    self.assertEqual(len(MockReceiver.received), 1)
                    req_path, ctype, body = MockReceiver.received[0]
                    self.assertEqual(req_path, "/api/upload")
                    self.assertIn("multipart/form-data; boundary=", ctype)
                    self.assertIn(b'Content-Disposition: form-data; name="original_name"', body)
                    self.assertIn(b'shot_test.png', body)
                    self.assertIn(b'png-binary-data-1234', body)
                    self.assertIn(b'name="album_name"', body)
                    # Повторный скан не должен считать файл кандидатом
                    self.assertFalse(bridge.is_candidate(path, size, mtime2))
                finally:
                    bridge_mod.STATE_PATH, bridge_mod.STATUS_PATH, bridge_mod.LOG_PATH, bridge_mod.APP_DIR = old_paths
        finally:
            server.shutdown()
            server.server_close()


class BridgeServerEndpointsTests(unittest.TestCase):
    def test_bridge_endpoints(self):
        client = app_module.app.test_client()
        r1 = client.get("/api/sharex/bridge.py")
        self.assertEqual(r1.status_code, 200)
        self.assertIn(b"sharex_bridge", r1.data)

        r2 = client.get("/api/sharex/install-bridge.bat?server=http://192.168.1.50:5000")
        self.assertEqual(r2.status_code, 200)
        text = r2.data.decode("ascii")
        self.assertIn('set "SERVER_URL=http://192.168.1.50:5000"', text)
        self.assertIn("/api/sharex/bridge.py", text)
        self.assertIn("\r\n", text)
        self.assertNotIn("%*", text)

    def test_original_name_field_used(self):
        app_module.init_services()
        # Без реальной загрузки — только проверяем helper сохранения файла
        from werkzeug.datastructures import FileStorage
        import io
        with tempfile.TemporaryDirectory() as tmp:
            prev_cwd = os.getcwd()
            try:
                os.chdir(tmp)
                storage = FileStorage(stream=io.BytesIO(b"abc"), filename="ascii_name.png")
                saved = app_module._save_uploaded_file(storage, "Привет мир.png")
                self.assertEqual(os.path.basename(saved), "Привет мир.png")
                self.assertTrue(os.path.exists(saved))
            finally:
                os.chdir(prev_cwd)
            import shutil
            shutil.rmtree(os.path.dirname(saved), ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
