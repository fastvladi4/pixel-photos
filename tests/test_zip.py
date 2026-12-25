"""Тесты распаковки ZIP-архивов (без сети и без диалогов Windows)."""

import datetime
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import _decode_zip_name, _extract_zip_media  # noqa: E402


class ZipExtractTests(unittest.TestCase):
    def _make_zip(self, tmp):
        zip_path = os.path.join(tmp, "photos.zip")
        with zipfile.ZipFile(zip_path, "w") as archive:
            archive.writestr(zipfile.ZipInfo("photo.jpg", date_time=(2021, 5, 10, 12, 30, 0)), b"jpeg-bytes-1")
            archive.writestr(zipfile.ZipInfo("sub/clip.mp4", date_time=(2022, 6, 11, 10, 0, 0)), b"video-bytes")
            archive.writestr("readme.txt", b"ignore me")
            archive.writestr("__MACOSX/._junk.jpg", b"junk")
            archive.writestr("._hidden.jpg", b"junk")
            archive.writestr("../evil.jpg", b"evil")
            archive.writestr("sub2/../../evil2.jpg", b"evil")
        return zip_path

    def test_extracts_only_media_with_folders_and_dates(self):
        with tempfile.TemporaryDirectory() as tmp:
            zip_path = self._make_zip(tmp)
            dest = os.path.join(tmp, "out")
            os.makedirs(dest)
            files = _extract_zip_media(zip_path, dest, "all")
            names = sorted(os.path.relpath(p, dest).replace("\\", "/") for p in files)
            self.assertEqual(names, ["photo.jpg", "sub/clip.mp4"])
            for path in files:
                self.assertTrue(os.path.abspath(path).startswith(os.path.abspath(dest)))
                self.assertGreater(os.path.getmtime(path), 0)
            photo = next(p for p in files if p.endswith(".jpg"))
            self.assertEqual(datetime.datetime.fromtimestamp(os.path.getmtime(photo)).year, 2021)
            self.assertFalse(os.path.exists(os.path.join(tmp, "evil.jpg")))
            self.assertFalse(os.path.exists(os.path.join(tmp, "evil2.jpg")))

    def test_filters_by_media_type(self):
        with tempfile.TemporaryDirectory() as tmp:
            zip_path = self._make_zip(tmp)
            dest = os.path.join(tmp, "out")
            os.makedirs(dest)
            images = _extract_zip_media(zip_path, dest, "image")
            self.assertEqual([os.path.basename(p) for p in images], ["photo.jpg"])
            dest2 = os.path.join(tmp, "out2")
            os.makedirs(dest2)
            videos = _extract_zip_media(zip_path, dest2, "video")
            self.assertEqual([os.path.basename(p) for p in videos], ["clip.mp4"])

    def test_decodes_cp866_russian_names(self):
        raw_name = "Фото/привет.jpg".encode("cp866")
        info = zipfile.ZipInfo("placeholder")
        info.filename = raw_name.decode("cp437")  # как Python читает cp866-имя без UTF-8 флага
        info.flag_bits &= ~0x800
        self.assertEqual(_decode_zip_name(info), "Фото/привет.jpg")

    def test_keeps_utf8_names(self):
        info = zipfile.ZipInfo("Отпуск/море.jpg")
        self.assertEqual(_decode_zip_name(info), "Отпуск/море.jpg")


if __name__ == "__main__":
    unittest.main()
