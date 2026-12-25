"""Тесты очереди заданий, альбомов и журнала (без сети)."""

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.core.jobs import JobManager, Ledger, scan_media_paths  # noqa: E402


class FakeUploader:
    def __init__(self):
        self.calls = []
        self.album_calls = []
        self.archive_flags = []

    def upload_media(self, file_path, folder_name="Pictures", archive=False, favorite=False, **kwargs):
        self.calls.append(file_path)
        self.archive_flags.append((archive, favorite))
        key = "KEY:" + os.path.basename(file_path)
        return {
            "success": True,
            "file_name": os.path.basename(file_path),
            "file_id_hex": key,
            "media_key": key,
            "archived": archive,
            "favorited": favorite,
        }

    def add_media_to_album_group(self, album_name, media_keys, existing_album_key=None, fallback_media_keys=None):
        self.album_calls.append((album_name, list(media_keys), existing_album_key))
        return {
            "album_key": "ALBUM:" + album_name,
            "created": existing_album_key is None,
            "added": len(media_keys),
        }


def _wait_done(jobs, job_id, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        current = jobs.get_job(job_id)
        if current["status"] in ("done", "error", "cancelled"):
            return current
        time.sleep(0.05)
    raise AssertionError("Задание не завершилось вовремя")


class JobManagerTests(unittest.TestCase):
    def _make_media(self, tmp):
        media_dir = os.path.join(tmp, "media")
        os.makedirs(os.path.join(media_dir, "sub"))
        files = [
            os.path.join(media_dir, "a.jpg"),
            os.path.join(media_dir, "sub", "b.png"),
            os.path.join(media_dir, "sub", "clip.mp4"),
            os.path.join(media_dir, "note.txt"),
        ]
        for path in files:
            with open(path, "wb") as file:
                file.write(b"x" * 10)
        return media_dir

    def test_scan_filters_by_media_type(self):
        with tempfile.TemporaryDirectory() as tmp:
            media_dir = self._make_media(tmp)
            self.assertEqual(
                sorted(os.path.basename(p) for p in scan_media_paths(media_dir, True, "image")),
                ["a.jpg", "b.png"],
            )
            self.assertEqual(
                sorted(os.path.basename(p) for p in scan_media_paths(media_dir, True, "video")),
                ["clip.mp4"],
            )
            self.assertEqual(len(scan_media_paths(media_dir, True, "all")), 3)

    def test_albums_per_folder_and_skip_on_second_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            media_dir = self._make_media(tmp)
            found = scan_media_paths(media_dir, recursive=True)
            uploader = FakeUploader()
            ledger = Ledger(os.path.join(tmp, "history.db"))
            jobs = JobManager(uploader, ledger)

            job = jobs.start_job(found, folder_name="Pictures", skip_uploaded=True, workers=2, album_mode="per_folder")
            done = _wait_done(jobs, job["id"])
            self.assertEqual(done["status"], "done")
            self.assertEqual(done["success"], 3)
            self.assertEqual(done["failed"], 0)
            self.assertEqual(len(uploader.calls), 3)
            self.assertEqual(len(done["albums"]), 2)
            album_names = sorted(a["name"] for a in done["albums"])
            self.assertEqual(album_names, ["media", "sub"])
            self.assertEqual(len(uploader.album_calls), 2)
            self.assertEqual(ledger.stats()["success"], 3)

            # Повторный запуск: файлы пропускаются, существующие альбомы не трогаем
            job2 = jobs.start_job(found, skip_uploaded=True, album_mode="per_folder")
            done2 = _wait_done(jobs, job2["id"])
            self.assertEqual(done2["skipped"], 3)
            self.assertEqual(len(uploader.calls), 3)
            self.assertEqual(len(uploader.album_calls), 2)
            self.assertTrue(all(album["up_to_date"] for album in done2["albums"]))
            self.assertTrue(all(not album["created"] and album["added"] == 0 for album in done2["albums"]))

            # Добавили новый файл в уже существующую папку — он уходит в существующий альбом
            with open(os.path.join(media_dir, "new.jpg"), "wb") as file:
                file.write(b"y" * 12)
            found2 = scan_media_paths(media_dir, recursive=True)
            job3 = jobs.start_job(found2, skip_uploaded=True, album_mode="per_folder")
            done3 = _wait_done(jobs, job3["id"])
            self.assertEqual(done3["skipped"], 3)
            self.assertEqual(done3["success"], 4)
            self.assertEqual(len(uploader.calls), 4)
            self.assertEqual(len(uploader.album_calls), 3)
            album_name, keys, existing_key = uploader.album_calls[2]
            self.assertEqual(album_name, "media")
            self.assertEqual(keys, ["KEY:new.jpg"])
            self.assertEqual(existing_key, "ALBUM:media")
            ledger.close()

    def test_zip_album_namespace_uses_archive_name_and_relative_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "gp_zip_temp")
            os.makedirs(os.path.join(root, "sub"))
            files = [os.path.join(root, "a.jpg"), os.path.join(root, "sub", "b.jpg")]
            for path in files:
                with open(path, "wb") as file:
                    file.write(b"x" * 10)
            uploader = FakeUploader()
            ledger = Ledger(os.path.join(tmp, "history.db"))
            jobs = JobManager(uploader, ledger)
            job = jobs.start_job(
                files, album_mode="per_folder", root_dir=root, root_name="Мой архив",
                album_key_namespace="zip:мой архив", cleanup_dir=None,
            )
            done = _wait_done(jobs, job["id"])
            self.assertEqual(done["status"], "done")
            albums = {album["name"]: album for album in done["albums"]}
            self.assertEqual(set(albums), {"Мой архив", "sub"})
            self.assertEqual(albums["Мой архив"]["directory"], "zip:мой архив:root")
            self.assertEqual(albums["sub"]["directory"], "zip:мой архив:sub:sub")
            ledger.close()

    def test_single_album_archive_and_favorite(self):
        with tempfile.TemporaryDirectory() as tmp:
            media_dir = self._make_media(tmp)
            found = scan_media_paths(media_dir, recursive=True, media_type="image")
            uploader = FakeUploader()
            ledger = Ledger(os.path.join(tmp, "history.db"))
            jobs = JobManager(uploader, ledger)

            job = jobs.start_job(
                found, workers=2, album_mode="single", album_name="Мой альбом",
                root_dir=media_dir, root_name="media", archive=True, favorite=True,
            )
            done = _wait_done(jobs, job["id"])
            self.assertEqual(done["status"], "done")
            self.assertEqual(len(done["albums"]), 1)
            self.assertEqual(done["albums"][0]["name"], "Мой альбом")
            self.assertEqual(done["albums"][0]["added"], 2)
            self.assertEqual(len(uploader.album_calls), 1)
            self.assertEqual(uploader.album_calls[0][0], "Мой альбом")
            self.assertEqual(len(uploader.album_calls[0][1]), 2)
            self.assertTrue(all(flag == (True, True) for flag in uploader.archive_flags))

            recent = ledger.recent(10)
            self.assertTrue(all(item["archived"] and item["favorite"] for item in recent))
            ledger.close()


if __name__ == "__main__":
    unittest.main()
