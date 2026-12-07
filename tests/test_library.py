"""Library renaming changes document titles while preserving document identity and data."""
import asyncio
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pymupdf
from fastapi import UploadFile

import server


class RenameTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.library_patch = patch.object(server, "LIB", self.root)
        self.library_patch.start()
        self.doc_id = "0123456789abcdef"
        self.path, self.state_path = server.doc_path(self.doc_id)
        self.doc = {"id":self.doc_id,"title":"Original paper","v":server.PARSER_VERSION,
                    "sents":[{"t":"The original paper content.","p":1,"g":0}],
                    "figures":[{"id":0,"page":1,"bbox":[10,10,100,100]}]}
        self.path.write_text(json.dumps(self.doc))
        self.state_path.write_text(json.dumps({"v":server.PARSER_VERSION,"pos":0,
            "hls":[{"id":"note","s1":0,"s2":0,"o1":0,"o2":3,"note":"Keep this note","c":2}],
            "chat":[{"role":"user","text":"Keep this conversation","a":0}]}))
        self.pdf, self.geo, self.cache = server.extra_paths(self.doc_id)
        self.pdf.write_bytes(b"%PDF-1.7\nOriginal PDF bytes")
        self.geo.write_text(json.dumps({"pages":[[612,792]],"words":[]}))
        self.cache.mkdir(); (self.cache / "figure-v5-0.png").write_bytes(b"Cached figure")

    def tearDown(self):
        self.library_patch.stop(); self.folder.cleanup()

    def test_unicode_name_is_trimmed_persisted_and_visible_everywhere(self):
        untouched = {p:p.read_bytes() for p in (self.state_path,self.pdf,self.geo,self.cache / "figure-v5-0.png")}
        result = server.rename_doc(self.doc_id, server.RenameDocReq(title="  论文笔记 — Results <review>  "))
        self.assertEqual(result, {"id":self.doc_id,"title":"论文笔记 — Results <review>"})
        changed = json.loads(self.path.read_text())
        self.assertEqual(changed, {**self.doc,"title":result["title"]})
        self.assertEqual(server.library()[0]["title"], result["title"])
        self.assertEqual(server.get_doc(self.doc_id)["doc"]["title"], result["title"])
        for path, content in untouched.items(): self.assertEqual(path.read_bytes(), content)
        self.assertFalse(list(self.root.glob("*.tmp")))

    def test_invalid_names_do_not_change_saved_documents(self):
        original = self.path.read_bytes()
        for title in ("", "   ", "a" * 201, "name\nnext line", "name\x00", "name\x7f"):
            with self.subTest(title=repr(title)):
                with self.assertRaises(server.HTTPException) as error:
                    server.rename_doc(self.doc_id, server.RenameDocReq(title=title))
                self.assertEqual(error.exception.status_code, 400)
                self.assertEqual(self.path.read_bytes(), original)

    def test_missing_or_invalid_document_id_does_not_create_files(self):
        for doc_id, status in (("abcdef0123456789",404),("../outside",400)):
            with self.subTest(doc_id=doc_id):
                with self.assertRaises(server.HTTPException) as error:
                    server.rename_doc(doc_id, server.RenameDocReq(title="New title"))
                self.assertEqual(error.exception.status_code,status)

    def test_rename_does_not_trigger_parser_migration(self):
        self.path.write_text(json.dumps({**self.doc,"v":1}))
        state = self.state_path.read_bytes()
        with patch.object(server,"parse_pdf",side_effect=AssertionError("Renaming must not parse the PDF")):
            server.rename_doc(self.doc_id,server.RenameDocReq(title="Legacy paper renamed"))
        saved = json.loads(self.path.read_text())
        self.assertEqual(saved["v"],1)
        self.assertEqual(saved["title"],"Legacy paper renamed")
        self.assertEqual(self.state_path.read_bytes(),state)

    def test_custom_name_survives_reimporting_the_same_pdf(self):
        pdf = pymupdf.open(); page = pdf.new_page(); page.insert_text((72,100),"Some real PDF text.")
        data = pdf.tobytes(); pdf.close()
        result = asyncio.run(server.upload(UploadFile(file=io.BytesIO(data),filename="Uploaded.pdf")))
        server.rename_doc(result["id"],server.RenameDocReq(title="My saved name"))
        again = asyncio.run(server.upload(UploadFile(file=io.BytesIO(data),filename="A different filename.pdf")))
        self.assertEqual(again["id"],result["id"])
        self.assertEqual(server.load_doc(result["id"])["title"],"My saved name")


if __name__ == "__main__":
    unittest.main()
