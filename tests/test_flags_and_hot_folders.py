"""Тесты пакетных флагов (FlagBatcher), надёжности больших файлов и «Горячих папок» (source_action move/delete)."""

import io
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app as app_module  # noqa: E402
from backend.core.flag_batcher import FlagBatcher  # noqa: E402
from backend.core.folder_watch import FolderWatchManager  # noqa: E402
from backend.core.jobs import JobManager, Ledger  # noqa: E402
from backend.core.uploader import GooglePhotosUploader  # noqa: E402


def _wait_job(jm: JobManager, job_id: str, timeout: float = 10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        j = jm.get_job(job_id)
        if j and j.get("status") in ("done", "error", "cancelled"):
            return j
        time.sleep(0.05)
    raise AssertionError(f"Задание {job_id} не завершилось за {timeout} с")


class FakeApiForFlags:
    """Имитация gpmc api для флагов с управляемыми ошибками."""

    def __init__(self):
        self.lock = threading.Lock()
        self.arc_batches = []
        self.fav_keys = []
        self.poison_keys = set()
        self.fail_first_batch_once = False
        self._first_failed = False

    def set_archived(self, keys, flag):
        keys = list(keys)
        with self.lock:
            self.arc_batches.append(keys)
            if self.fail_first_batch_once and not self._first_failed and len(keys) > 1:
                self._first_failed = True
                raise RuntimeError("HTTP 503 Service Unavailable")
            if any(k in self.poison_keys for k in keys):
                raise RuntimeError("Bad item in batch")
        return {"ok": True}

    def set_favorite(self, key, flag):
        with self.lock:
            if key in self.poison_keys:
                raise RuntimeError("Cannot favorite")
            self.fav_keys.append(key)
        return {"ok": True}


class FlagBatcherTests(unittest.TestCase):
    def test_batching_and_binary_split_recovery(self):
        api = FakeApiForFlags()
        client = types.SimpleNamespace(api=api)
        outcomes = []
        lock = threading.Lock()

        def on_flag(path, kind, ok, err):
            with lock:
                outcomes.append((path, kind, ok))

        batcher = FlagBatcher(
            client_factory=lambda: client,
            batch_size=10,
            flush_interval=0.5,
            max_attempts=2,
            on_flag=on_flag,
        )
        with mock.patch("backend.core.flag_batcher.time.sleep", return_value=None):
            # 12 файлов: 10 уйдут батчем сразу, 2 останутся до finish
            for i in range(12):
                batcher.add(f"/tmp/f{i}.jpg", f"key_{i}", archive=True, favorite=(i < 3))
            stats = batcher.finish(timeout=10)

        self.assertEqual(stats["archived"], 12)
        self.assertEqual(stats["favorited"], 3)
        self.assertEqual(stats["errors"], 0)
        # Первый батч должен быть пачкой (10 ключей за один вызов)
        self.assertTrue(any(len(b) >= 10 for b in api.arc_batches), f"Нет батчей >=10: {api.arc_batches}")
        self.assertEqual(len(api.fav_keys), 3)
        arc_ok_paths = {p for p, k, ok in outcomes if k == "archive" and ok}
        self.assertEqual(len(arc_ok_paths), 12)
        # Идемпотентность повторного finish
        again = batcher.finish(timeout=5)
        self.assertEqual(again["archived"], 12)

    def test_poison_key_does_not_drop_other_files(self):
        api = FakeApiForFlags()
        api.poison_keys.add("BAD_KEY")
        client = types.SimpleNamespace(api=api)
        outcomes = {}

        batcher = FlagBatcher(
            client_factory=lambda: client,
            batch_size=6,
            flush_interval=0.3,
            max_attempts=1,
            on_flag=lambda p, kind, ok, err: outcomes.__setitem__(p, (ok, err)),
        )
        with mock.patch("backend.core.flag_batcher.time.sleep", return_value=None):
            for i in range(5):
                batcher.add(f"/tmp/g{i}.jpg", f"GOOD_{i}", archive=True, favorite=False)
            batcher.add("/tmp/bad.jpg", "BAD_KEY", archive=True, favorite=False)
            stats = batcher.finish(timeout=10)

        self.assertEqual(stats["archived"], 5)
        self.assertEqual(stats["errors"], 1)
        self.assertTrue(outcomes["/tmp/bad.jpg"][0] is False)
        self.assertIn("Bad item", outcomes["/tmp/bad.jpg"][1])

    def test_job_manager_deferred_flags_update_job_and_ledger(self):
        with tempfile.TemporaryDirectory() as tmp:
            api = FakeApiForFlags()

            class UploaderWithDeferred:
                def __init__(self):
                    self.upload_calls = []

                def _get_client(self):
                    return types.SimpleNamespace(api=api)

                def upload_media(self, path, folder_name="Pictures", archive=False, favorite=False, defer_flags=False, **kw):
                    self.upload_calls.append((os.path.basename(path), archive, favorite, defer_flags))
                    return {
                        "success": True,
                        "file_name": os.path.basename(path),
                        "media_key": "MK_" + os.path.basename(path),
                        "dedup_key": "DK_" + os.path.basename(path),
                        "archived": archive,
                        "favorited": favorite,
                    }

                def add_media_to_album_group(self, album_name, keys, **kw):
                    return {"album_key": "ALB", "created": True, "added": len(keys)}

            up = UploaderWithDeferred()
            ledger = Ledger(str(Path(tmp) / "ledger.db"))
            jm = JobManager(up, ledger)
            try:
                paths = []
                for i in range(6):
                    p = Path(tmp) / f"photo_{i}.jpg"
                    p.write_bytes(f"data{i}".encode())
                    paths.append(str(p))
                job = jm.start_job(paths, workers=3, archive=True, favorite=True)
                res = _wait_job(jm, job["id"])
                self.assertEqual(res["status"], "done")
                self.assertEqual(res["archived_count"], 6)
                self.assertEqual(res["favorited_count"], 6)
                self.assertTrue(all(r["archived"] and r["favorited"] for r in res["results"]))
                # Поток загрузки НЕ ставил флаги сам — archive/favorite в upload_media переданы False
                self.assertTrue(all(a is False and f is False for _n, a, f, d in up.upload_calls))
                self.assertTrue(all(d is True for *_x, d in up.upload_calls))
                # В журнале SQLite обновлены флаги
                rec = ledger.recent(10)
                self.assertEqual(len(rec), 6)
                self.assertTrue(all(r["archived"] and r["favorite"] for r in rec))
            finally:
                ledger.close()

    def test_deferred_flag_failure_honestly_recorded_in_warnings(self):
        with tempfile.TemporaryDirectory() as tmp:
            api = FakeApiForFlags()
            api.poison_keys.add("DK_photo_2.jpg")
            # Отключаем долгие паузы ретраев в воркерах флагов

            class UploaderWithDeferred:
                def _get_client(self):
                    return types.SimpleNamespace(api=api)

                def upload_media(self, path, **kw):
                    return {
                        "success": True, "file_name": os.path.basename(path),
                        "media_key": "MK_" + os.path.basename(path),
                        "dedup_key": "DK_" + os.path.basename(path),
                    }

                def add_media_to_album_group(self, album_name, keys, **kw):
                    return {"album_key": "ALB", "created": True, "added": len(keys)}

            ledger = Ledger(str(Path(tmp) / "lf.db"))
            jm = JobManager(UploaderWithDeferred(), ledger)
            try:
                paths = []
                for i in range(4):
                    p = Path(tmp) / f"photo_{i}.jpg"
                    p.write_bytes(b"x")
                    paths.append(str(p))
                with mock.patch("backend.core.flag_batcher.time.sleep", return_value=None):
                    job = jm.start_job(paths, workers=2, archive=True, favorite=False)
                    res = _wait_job(jm, job["id"], timeout=15)
                by_name = {os.path.basename(r["path"]): r for r in res["results"]}
                self.assertTrue(by_name["photo_0.jpg"]["archived"])
                self.assertFalse(by_name["photo_2.jpg"]["archived"])
                self.assertTrue(any("Архив:" in w for w in by_name["photo_2.jpg"]["warnings"]))
                self.assertGreaterEqual(res["flag_errors"], 1)
                # В SQLite у photo_2 archived=0, у остальных 1
                recs = {os.path.basename(r["path"]): r for r in ledger.recent(10)}
                self.assertFalse(recs["photo_2.jpg"]["archived"])
                self.assertTrue(recs["photo_0.jpg"]["archived"])
            finally:
                ledger.close()


class LargeFileAndSourceActionTests(unittest.TestCase):
    def test_large_file_gets_five_attempts_with_backoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            fp = os.path.join(tmp, "big.mp4")
            with open(fp, "wb") as f:
                f.write(b"x" * 100)  # физически маленький, размер подменяем в getsize для теста порога
            auth = mock.MagicMock()
            auth.get_auth_data.return_value = "androidId=x&Email=a%40b.c&Token=t&service=photos.native"
            fake_client = mock.MagicMock()
            fake_client.upload.side_effect = [{}, {}, {}, {}, {Path(fp).as_posix(): "BIG_MEDIA_KEY"}]

            with mock.patch("backend.core.uploader.Client", return_value=fake_client), \
                 mock.patch("backend.core.uploader.os.path.getsize", return_value=600 * 1024 * 1024), \
                 mock.patch("backend.core.uploader.time.sleep", return_value=None):
                up = GooglePhotosUploader(auth)
                res = up.upload_media(fp)
            self.assertTrue(res["success"])
            self.assertEqual(res["media_key"], "BIG_MEDIA_KEY")
            self.assertEqual(fake_client.upload.call_count, 5)

    def test_large_parallelism_capped_by_semaphore(self):
        state = {"active": 0, "max_active": 0}
        lock = threading.Lock()

        class SlowUploader:
            def upload_media(self, path, **kw):
                with lock:
                    state["active"] += 1
                    state["max_active"] = max(state["max_active"], state["active"])
                time.sleep(0.05)
                with lock:
                    state["active"] -= 1
                return {"success": True, "media_key": "M_" + os.path.basename(path)}

            def add_media_to_album_group(self, album_name, keys, **kw):
                return {"album_key": "ALB", "created": True, "added": len(keys)}

        with tempfile.TemporaryDirectory() as tmp:
            ledger = Ledger(str(Path(tmp) / "l.db"))
            jm = JobManager(SlowUploader(), ledger, large_threshold_mb=1, max_large_parallel=2)
            try:
                paths = []
                for i in range(5):
                    p = Path(tmp) / f"vid_{i}.mp4"
                    p.write_bytes(b"v" * (1024 * 1024 + 100))  # ~1 МБ, порог 1 МБ
                    paths.append(str(p))
                job = jm.start_job(paths, workers=5, skip_uploaded=False)
                _wait_job(jm, job["id"])
                self.assertLessEqual(state["max_active"], 2, f"Одновременно больших файлов было {state['max_active']} > 2")
            finally:
                ledger.close()

    def test_source_action_move_and_delete_only_on_confirmed_success(self):
        class PartiallyFailingUploader:
            def upload_media(self, path, **kw):
                name = os.path.basename(path)
                if "bad" in name:
                    return {"success": False, "file_name": name, "error": "Connection aborted after retries"}
                return {"success": True, "file_name": name, "media_key": "MK_" + name}

            def add_media_to_album_group(self, album_name, keys, **kw):
                return {"album_key": "ALB", "created": True, "added": len(keys)}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "in"
            dst = root / "moved"
            src.mkdir()
            dst.mkdir()
            (src / "ok1.jpg").write_bytes(b"CONTENT_OK1")
            (src / "bad1.jpg").write_bytes(b"CONTENT_BAD1")
            # Заранее существующий файл с тем же именем в папке назначения — не должен перезаписаться
            (dst / "ok2.jpg").write_bytes(b"PREEXISTING")
            (src / "ok2.jpg").write_bytes(b"CONTENT_OK2")

            ledger = Ledger(str(Path(tmp) / "l.db"))
            jm = JobManager(PartiallyFailingUploader(), ledger)
            try:
                paths = [str(src / "ok1.jpg"), str(src / "bad1.jpg"), str(src / "ok2.jpg")]
                job = jm.start_job(paths, workers=2, skip_uploaded=False, source_action="move", source_move_dir=str(dst))
                res = _wait_job(jm, job["id"])
                self.assertEqual(res["source_action_stats"]["moved"], 2)
                self.assertEqual(res["source_action_stats"]["errors"], 0)

                # ok1 перемещён, bad1 остался нетронутым!
                self.assertFalse((src / "ok1.jpg").exists())
                self.assertEqual((dst / "ok1.jpg").read_bytes(), b"CONTENT_OK1")
                self.assertTrue((src / "bad1.jpg").exists())
                self.assertEqual((src / "bad1.jpg").read_bytes(), b"CONTENT_BAD1")

                # Конфликт имени разрешён без перезаписи существующего файла
                self.assertEqual((dst / "ok2.jpg").read_bytes(), b"PREEXISTING")
                self.assertEqual((dst / "ok2 (1).jpg").read_bytes(), b"CONTENT_OK2")

                # Режим delete
                (src / "del_ok.jpg").write_bytes(b"DEL_ME")
                (src / "del_bad.jpg").write_bytes(b"KEEP_ME")
                job2 = jm.start_job([str(src / "del_ok.jpg"), str(src / "del_bad.jpg")], workers=2, skip_uploaded=False, source_action="delete")
                _wait_job(jm, job2["id"])
                self.assertFalse((src / "del_ok.jpg").exists())
                self.assertTrue((src / "del_bad.jpg").exists())
            finally:
                ledger.close()


class FakeJobsRecorder:
    def __init__(self):
        self.calls = []

    def start_job(self, paths, **kwargs):
        self.calls.append((list(paths), kwargs))
        return {"id": f"J{len(self.calls)}", "total": len(paths)}


class FolderWatchManagerTests(unittest.TestCase):
    def test_baseline_stability_albums_and_restart_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            watch = base / "watch"
            watch.mkdir()
            (watch / "old_before_rule.jpg").write_bytes(b"old")

            fj = FakeJobsRecorder()
            clock = {"t": 1000.0}
            sp = str(base / "hot_settings.json")
            stp = str(base / "hot_state.json")

            with mock.patch("backend.core.folder_watch.time.time", side_effect=lambda: clock["t"]):
                mgr = FolderWatchManager(fj, None, sp, stp, auto_start=False, settle_seconds=5.0)
                rule = mgr.add_rule({"path": str(watch), "album_mode": "per_folder", "archive": True, "media_type": "all"})
                self.assertTrue(rule["enabled"])

                # Существовавший до добавления правила файл НЕ ставится автоматически
                mgr.scan_once()
                self.assertEqual(len(fj.calls), 0)

                # Появляется новый файл — в первый момент видимости не ставится (ждём дописи)
                sub = watch / "Trip2026"
                sub.mkdir()
                (sub / "new1.jpg").write_bytes(b"n1")
                mgr.scan_once()
                self.assertEqual(len(fj.calls), 0)

                # Прошло 6 сек — размер не менялся -> ставится
                clock["t"] += 6
                queued = mgr.scan_once()
                self.assertEqual(queued, 1)
                paths, kwargs = fj.calls[-1]
                self.assertEqual([os.path.basename(p) for p in paths], ["new1.jpg"])
                self.assertEqual(kwargs["item_flags"][paths[0]]["album_name"], "Trip2026")
                self.assertTrue(kwargs["item_flags"][paths[0]]["archive"])

                # Повторный скан не ставит уже учтённый файл
                clock["t"] += 30
                self.assertEqual(mgr.scan_once(), 0)
                self.assertEqual(len(fj.calls), 1)

                # Перезапуск сервера (новый экземпляр менеджера по тем же файлам) — seen сохраняется
                mgr2 = FolderWatchManager(fj, None, sp, stp, auto_start=False, settle_seconds=5.0)
                mgr2.scan_once()
                self.assertEqual(len(fj.calls), 1, "После перезапуска не должно повторной заливки учтённых файлов")

                # Догрузка существующих ставит старый базовый файл
                res_existing = mgr2.scan_existing(rule["id"])
                self.assertEqual(res_existing["queued"], 1)
                self.assertIn("old_before_rule.jpg", [os.path.basename(p) for p in fj.calls[-1][0]])

    def test_move_mode_no_loop_end_to_end_with_real_jobmanager(self):
        class OkUploader:
            def __init__(self):
                self.uploaded = []

            def upload_media(self, path, **kw):
                self.uploaded.append(os.path.basename(path))
                return {"success": True, "file_name": os.path.basename(path), "media_key": "MK1", "dedup_key": None}

            def add_media_to_album_group(self, album_name, keys, **kw):
                return {"album_key": "ALB", "created": True, "added": len(keys)}

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            watch = base / "hot_in"
            watch.mkdir()
            (watch / "existing_skip.jpg").write_bytes(b"skipme")  # до правила — остаётся лежать!

            ledger = Ledger(str(Path(tmp) / "l.db"))
            up = OkUploader()
            jm = JobManager(up, ledger, defer_flags=False)
            try:
                mgr = FolderWatchManager(jm, ledger, str(base / "s.json"), str(base / "st.json"), auto_start=False, settle_seconds=2.0)
                rule = mgr.add_rule({"path": str(watch), "source_action": "move", "archive": False, "favorite": False})

                # Кладём новый файл — но делаем время сразу прошедшим через мок часов
                (watch / "fresh.jpg").write_bytes(b"fresh-content")
                clock = {"t": 2000.0}
                with mock.patch("backend.core.folder_watch.time.time", side_effect=lambda: clock["t"]):
                    mgr.scan_once()  # первый раз увидели — фиксируем размер
                    clock["t"] += 5
                    # перед проверкой размера идёт time.time — норм
                    mgr.scan_once()

                deadline = time.time() + 10
                while time.time() < deadline and (watch / "fresh.jpg").exists():
                    time.sleep(0.05)
                moved = watch / "_Загружено" / "fresh.jpg"
                self.assertTrue(moved.exists(), "Файл должен был переместиться в _Загружено")
                self.assertEqual(moved.read_bytes(), b"fresh-content")
                self.assertTrue((watch / "existing_skip.jpg").exists(), "Старый базовый файл не должен быть перемещён")
                self.assertEqual(up.uploaded, ["fresh.jpg"])

                # Несколько последующих тиков НЕ подхватывают перемещённый файл из _Загружено (нет цикла!)
                with mock.patch("backend.core.folder_watch.time.time", side_effect=lambda: 3000.0):
                    for _ in range(4):
                        mgr.scan_once()
                self.assertEqual(up.uploaded, ["fresh.jpg"], "Зацикливание в папке назначения!")

                # Удаление правила НЕ удаляет файлы в папке
                self.assertTrue(mgr.delete_rule(rule["id"]))
                self.assertTrue(moved.exists())
                self.assertTrue((watch / "existing_skip.jpg").exists())
            finally:
                ledger.close()

    def test_rule_validation_and_api_endpoints(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            watch = base / "w"
            watch.mkdir()
            fj = FakeJobsRecorder()
            mgr = FolderWatchManager(fj, None, str(base / "s.json"), str(base / "st.json"), auto_start=False)
            with self.assertRaises(ValueError):
                mgr.add_rule({"path": str(base / "no_such_folder")})
            with self.assertRaises(ValueError):
                mgr.add_rule({"path": str(Path(os.path.splitdrive(str(base))[0] + ":\\"))})
            with self.assertRaises(ValueError):
                mgr.add_rule({"path": str(watch), "source_action": "move", "move_to_dir": str(watch)})

            # API маршруты через Flask test_client с подменой менеджера
            with mock.patch.object(app_module, "hot_folders_manager", mgr):
                client = app_module.app.test_client()
                r = client.post("/api/hot-folders", json={"path": str(watch), "album_mode": "per_folder"})
                self.assertEqual(r.status_code, 200, r.get_json())
                rid = r.get_json()["rule"]["id"]
                r_bad = client.post("/api/hot-folders", json={"path": str(base / "missing")})
                self.assertEqual(r_bad.status_code, 400)

                r_pause = client.post(f"/api/hot-folders/{rid}/enabled", json={"enabled": False})
                self.assertEqual(r_pause.status_code, 200)
                self.assertFalse(r_pause.get_json()["rule"]["enabled"])

                r_list = client.get("/api/hot-folders")
                self.assertEqual(r_list.status_code, 200)
                self.assertEqual(len(r_list.get_json()["hot_folders"]["rules"]), 1)

                r_scan = client.post("/api/hot-folders/scan-now")
                self.assertEqual(r_scan.status_code, 200)

                r_del = client.post(f"/api/hot-folders/{rid}/delete")
                self.assertEqual(r_del.status_code, 200)
                self.assertTrue(watch.exists(), "Удаление правила не должно трогать папку на диске")


class SingleInstanceAndShutdownTests(unittest.TestCase):
    def test_file_lock_allows_only_one_holder(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(app_module, "DATA_DIR", Path(tmp)):
                h1 = app_module._acquire_single_instance_lock()
                self.assertIsNotNone(h1)
                try:
                    h2 = app_module._acquire_single_instance_lock()
                    self.assertIsNone(h2, "Второй процесс/дескриптор не должен получить тот же файловый лок")
                finally:
                    h1.close()
                h3 = app_module._acquire_single_instance_lock()
                self.assertIsNotNone(h3, "После закрытия первого дескриптора лок должен снова быть доступен")
                h3.close()

    def test_shutdown_endpoint_local_only_and_safe(self):
        fake_thread = mock.MagicMock()
        with mock.patch.object(app_module, "_has_active_jobs", return_value=0), \
             mock.patch.object(app_module.threading, "Thread", return_value=fake_thread):
            client = app_module.app.test_client()
            r_remote = client.post("/api/system/shutdown", json={}, environ_base={"REMOTE_ADDR": "192.168.1.13"})
            self.assertEqual(r_remote.status_code, 403)
            self.assertFalse(fake_thread.start.called, "Из сети shutdown не должен запускаться")

            r_local = client.post("/api/system/shutdown", json={"force": True}, environ_base={"REMOTE_ADDR": "127.0.0.1"})
            self.assertEqual(r_local.status_code, 200)
            self.assertTrue(fake_thread.start.called)

        # Активные задания без force -> 409
        with mock.patch.object(app_module, "_has_active_jobs", return_value=2):
            client = app_module.app.test_client()
            r_busy = client.post("/api/system/shutdown", json={}, environ_base={"REMOTE_ADDR": "127.0.0.1"})
            self.assertEqual(r_busy.status_code, 409)


if __name__ == "__main__":
    unittest.main()
