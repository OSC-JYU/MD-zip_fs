"""unzip in disk and HTTP mode, the set ZIP, the limits and the routes."""

import importlib
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from starlette.datastructures import UploadFile


class LegacyNameInfo(zipfile.ZipInfo):
    """A name as Windows tools store it: UTF-8 bytes without the UTF-8 flag."""

    __slots__ = ()

    def _encodeFilenameFlags(self):
        return self.filename.encode("utf-8"), self.flag_bits & ~0x800


class ZipFsTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tempdir = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tempdir.name)
        (cls.root / "data").mkdir()
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        os.environ["MD_PATH"] = cls.tempdir.name
        os.environ.pop("STORAGE_MODE", None)
        os.environ["OUTPUT_DIR"] = str(cls.root / "output")
        import md_storage

        importlib.reload(md_storage)
        sys.modules.pop("api", None)
        cls.api = importlib.import_module("api")

    @classmethod
    def tearDownClass(cls):
        cls.tempdir.cleanup()

    def make_zip(self, rel_path, entries, utf8_names=True):
        path = self.root / rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, data in entries.items():
                info = (zipfile.ZipInfo if utf8_names else LegacyNameInfo)(name)
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, data)
        return path

    def message(self, rel_path, task="unzip", **params):
        return {"task": {"id": task, "params": params},
                "file": {"@rid": "#79:18", "label": "letters.zip", "path": rel_path, "type": "zip"},
                "process": {"@rid": "#106:13"}, "output_set": "#127:5", "userId": "#49:0"}

    async def call(self, message, content=None):
        upload = UploadFile(filename="message.json", file=io.BytesIO(json.dumps(message).encode()))
        return await self.api.process_files(upload, content)

    def tmp(self):
        return self.root / "data/db1/tmp"

    async def test_unzip_on_disk(self):
        rel = "data/db1/projects/1_4/files/a/letters.zip"
        self.make_zip(rel, {"letters/kirje_1.pdf": b"%PDF-1.4", "letters/notes.txt": b"hello", "scan.jpg": b"jpg"})
        result = await self.call(self.message(rel))
        files = result["response"]["files"]
        self.assertEqual(result["response"]["type"], "disk")
        self.assertEqual([(f["label"], f["type"], f["extension"]) for f in files],
                         [("kirje_1.pdf", "pdf", "pdf"), ("notes.txt", "text", "txt"), ("scan.jpg", "image", "jpg")])
        self.assertEqual((self.tmp() / files[1]["path"]).read_bytes(), b"hello")

    async def test_junk_is_left_out_and_windows_names_are_recovered(self):
        rel = "data/db1/projects/1_4/files/b/mac.zip"
        self.make_zip(rel, {"__MACOSX/._kirje.txt": b"fork", "._kirje.txt": b"fork", ".DS_Store": b"x",
                            "Thumbs.db": b"x", "päiväkirja ö.txt": b"text"}, utf8_names=False)
        files = (await self.call(self.message(rel)))["response"]["files"]
        self.assertEqual([f["label"] for f in files], ["päiväkirja ö.txt"])

    async def test_extension_filter(self):
        rel = "data/db1/projects/1_4/files/c/mixed.zip"
        self.make_zip(rel, {"a.pdf": b"%PDF", "b.TXT": b"t", "c.exe": b"x"})
        files = (await self.call(self.message(rel, allowed_extensions="pdf, .txt")))["response"]["files"]
        self.assertEqual(sorted(f["label"] for f in files), ["a.pdf", "b.TXT"])
        with self.assertRaises(HTTPException) as ctx:
            await self.call(self.message(rel, allowed_extensions="png"))
        self.assertEqual(ctx.exception.status_code, 404)

    async def test_limits_refuse_bombs_and_leave_nothing(self):
        rel = "data/db1/projects/1_4/files/d/bomb.zip"
        self.make_zip(rel, {"zeros.txt": b"\0" * (12 * 1024 ** 2), "ok.txt": b"fine"})
        before = set(os.listdir(self.tmp())) if self.tmp().exists() else set()
        with self.assertRaises(HTTPException) as ctx:
            await self.call(self.message(rel))
        self.assertEqual(ctx.exception.status_code, 413)
        with patch.object(self.api, "MAX_FILES", 1), self.assertRaises(HTTPException):
            await self.call(self.message(rel))
        after = set(os.listdir(self.tmp())) if self.tmp().exists() else set()
        self.assertEqual(after, before)

    async def test_bad_zip_and_paths(self):
        rel = "data/db1/projects/1_4/files/e/broken.zip"
        (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.root / rel).write_bytes(b"not a zip")
        for path, status in ((rel, 400), ("../../etc/passwd", 400), ("/etc/passwd", 400), ("data/db1/none.zip", 400)):
            with self.assertRaises(HTTPException) as ctx:
                await self.call(self.message(path))
            self.assertEqual(ctx.exception.status_code, status, path)

    async def test_unzip_over_http(self):
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("dir/a.txt", "alpha")
            z.writestr("b.png", b"png")
        message = self.message("ignored.zip")
        result = await self.call(message, UploadFile(filename="letters.zip", file=io.BytesIO(archive.getvalue())))
        uris = result["response"]["uri"]
        self.assertEqual(result["response"]["type"], "stored")
        self.assertEqual([(u["label"], u["type"]) for u in uris], [("a.txt", "text"), ("b.png", "image")])
        _, _, output_id, name = uris[0]["uri"].split("/")
        self.assertEqual((self.root / "output" / output_id / name).read_text(), "alpha")
        self.assertFalse((self.root / "output" / output_id / ".input.zip").exists())

    async def test_set_zip_reports_done_without_an_output_file(self):
        for name in ("a.txt", "b.txt"):
            path = self.root / "data/db1/projects/1_4/files/f" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name)
        message = {
            "task": {"id": "zip", "params": {}}, "set_rid": "#40:1", "db_name": "db1",
            "zip_output_name": "files_40_1_abcd.zip", "file": {"@rid": "#40:1", "@type": "Set"},
            "readme_markdown": "# Exported set\n\n## How the set was made\n\nUsed OCR.",
            "set_files": [
                {"path": "data/db1/projects/1_4/files/f/a.txt", "label": "README.md"},
                {"path": "data/db1/projects/1_4/files/f/a.txt", "label": "page.txt"},
                {"path": "data/db1/projects/1_4/files/f/b.txt", "label": "page.txt"},
                {"path": "data/db1/projects/1_4/files/f/gone.txt", "label": "gone.txt"},
            ],
        }
        result = await self.call(message)
        self.assertEqual(result["response"]["files"], [])
        self.assertEqual((result["response"]["zipped_files"], result["response"]["skipped_files"]), (3, 1))
        with zipfile.ZipFile(self.tmp() / "files_40_1_abcd.zip") as archive:
            self.assertEqual(archive.namelist(), ["README (2).md", "page.txt", "page (2).txt", "README.md"])
            self.assertEqual(archive.read("README (2).md"), b"a.txt")
            readme = archive.read("README.md").decode()
            self.assertIn(message["readme_markdown"], readme)
            self.assertIn("Files included: 3. Files not found: 1.", readme)
            self.assertNotIn("page.txt", readme)
        self.assertFalse((self.tmp() / "files_40_1_abcd.zip.part").exists())

    def test_routes(self):
        from fastapi.testclient import TestClient

        with TestClient(self.api.app) as client:
            config = client.get("/config").json()
            self.assertEqual((config["id"], config["adapter"]), ("md-zip_fs", "elg_fs"))
            self.assertEqual(config["tasks"]["zip"]["filter"], "internal")
            self.assertTrue(client.get("/help").text.startswith("# Zip"))
            self.assertEqual(client.get("/health").json()["status"], "ok")
            self.assertEqual(client.get("/files/x/..%2F..%2Fapi.py").status_code, 404)

    def test_startup_rejects_missing_or_invalid_md_path(self):
        from fastapi.testclient import TestClient

        for value in (None, "  ", str(self.root / "missing")):
            with self.subTest(md_path=value), patch.dict(os.environ):
                if value is None:
                    os.environ.pop("MD_PATH", None)
                else:
                    os.environ["MD_PATH"] = value
                with self.assertRaisesRegex(RuntimeError, r"requires MD_PATH.*shared data/"):
                    with TestClient(self.api.app):
                        self.fail("service started without a usable MD_PATH")


if __name__ == "__main__":
    unittest.main()
