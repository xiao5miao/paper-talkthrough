"""Check that fresh uploads get document hierarchy across different PDF layouts."""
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


BODY = "The study compares writing across courses using a consistent measurement procedure. " * 6


def import_fixture(layout):
    pdf = pymupdf.open()
    page = pdf.new_page(width=612, height=792)
    page.insert_text((72, 80), "A New Paper: " + layout.title(), fontsize=13 if layout == "compact" else 20)
    if layout in ("numbered", "compact"):
        headings = [("1. Evidence Collection", 13 if layout == "compact" else 11, "helv", 2),
                    ("1.1. Corpus Design", 11, "helv", 3),
                    ("1.1.1. Eligibility Checks", 11, "helv", 4)]
    elif layout == "bookmarks":
        headings = [("Evidence Collection", 11, "helv", 2),
                    ("Corpus Design", 11, "helv", 3),
                    ("Fine-Grained\nEligibility Checks", 11, "helv", 4)]
    elif layout == "font styles":
        headings = [("Evidence Collection", 11, "hebo", 2),
                    ("Corpus Design", 11, "heit", 3)]
    elif layout == "chinese":
        headings = [("第一章 证据收集", 11, "china-s", 2),
                    ("第一节 语料设计", 11, "china-s", 3),
                    ("（一）筛选规则", 11, "china-s", 3)]
    else:
        raise ValueError(layout)
    expected = []
    for (text, size, font, level), y in zip(headings, (150, 330, 510)):
        page.insert_text((72, y), text, fontsize=size, fontname=font)
        remaining = page.insert_textbox((72, y + 38, 540, y + 158), BODY, fontsize=11)
        assert remaining >= 0, "Fixture body text must fit on the page"
        expected.append((text.replace("\n", " "), level))
    if layout == "bookmarks":
        pdf.set_toc([[level - 1, text.replace("\n", " "), 1, y]
                     for (text, _, _, level), y in zip(headings, (150, 330, 510))])
    data = pdf.tobytes()
    pdf.close()
    return data, expected


class NewImportTests(unittest.TestCase):
    def check_upload(self, layout):
        data, expected = import_fixture(layout)
        with tempfile.TemporaryDirectory() as folder, patch.object(server, "LIB", Path(folder)):
            upload = UploadFile(file=io.BytesIO(data), filename="Completely new article.pdf")
            result = asyncio.run(server.upload(upload))
            response = server.get_doc(result["id"])
            doc = response["doc"]
            self.assertEqual(doc["v"], server.PARSER_VERSION)
            self.assertEqual(doc["title"], "Completely new article")
            for text, level in expected:
                heading = next((s for s in doc["sents"] if s["t"].replace(" ", "") == text.replace(" ", "")), None)
                self.assertIsNotNone(heading, text)
                self.assertEqual(heading.get("h"), level, text)
                self.assertNotIn("k", heading, text)
            self.assertEqual(sum(s.get("h") == 1 for s in doc["sents"]), 1)
            self.assertTrue(any(not s.get("h") and "measurement procedure" in s["t"] for s in doc["sents"]))
            # Check the saved artifact, not just the parser's return value.
            stored = json.loads((Path(folder) / f'{result["id"]}.json').read_text())
            self.assertEqual(stored, doc)
            geometry = json.loads((Path(folder) / f'{result["id"]}.geo.json').read_text())
            with pymupdf.open(stream=data, filetype="pdf") as pdf:
                self.assertEqual(len(geometry["words"]), sum(len(p.get_text("words")) for p in pdf))
            # Re-importing the file uses its structured cache and keeps reading state.
            saved = {"v": doc["v"], "pos": 3, "hls": [], "chat": []}
            server.save_state(doc["id"], saved)
            again = asyncio.run(server.upload(UploadFile(file=io.BytesIO(data), filename="Renamed.pdf")))
            self.assertEqual(again["id"], doc["id"])
            self.assertEqual(server.load_state(doc["id"]), saved)
            self.assertEqual(server.load_doc(doc["id"]), doc)

    def test_new_numbered_paper_with_body_size_headings(self):
        self.check_upload("numbered")

    def test_compact_paper_title_does_not_turn_equal_size_sections_into_titles(self):
        self.check_upload("compact")

    def test_new_paper_uses_pdf_bookmark_hierarchy(self):
        self.check_upload("bookmarks")

    def test_new_paper_distinguishes_bold_and_italic_heading_levels(self):
        self.check_upload("font styles")

    def test_new_paper_supports_chinese_chapter_numbering(self):
        self.check_upload("chinese")

    def test_numbered_sentences_and_years_stay_body_text(self):
        pdf = pymupdf.open()
        page = pdf.new_page()
        for i, text in enumerate(("2024. A year at the start does not create a heading.",
                                  "1. We collected the samples.",
                                  "1.23 is the measured value.",
                                  "0.028 standard deviations above the baseline",
                                  "1.23 standard deviations above the baseline",
                                  "C. E., & Example, K. (2021). A framework for measuring learning",
                                  "The results follow in a normal paragraph.")):
            page.insert_text((72, 100 + i * 40), text, fontsize=11)
        sents, _ = server.parse_pdf(pdf.tobytes())
        pdf.close()
        self.assertTrue(sents)
        self.assertFalse(any(s.get("h") for s in sents))

    def test_bookmarked_heading_can_share_a_regular_font_block_with_body(self):
        pdf = pymupdf.open()
        page = pdf.new_page()
        page.insert_text((72, 70), "A New Bookmarked Paper", fontsize=20)
        page.insert_text((72, 120), "Evidence Collection\nThis paragraph is ordinary body text.", fontsize=11)
        page.insert_textbox((72, 180, 540, 400), BODY, fontsize=11)
        # This fixture deliberately stores the heading and body as one text block.
        self.assertTrue(any(len(b.get("lines", [])) == 2 for b in page.get_text("dict")["blocks"]))
        pdf.set_toc([[1, "Evidence Collection", 1, 120]])
        sents, _ = server.parse_pdf(pdf.tobytes())
        pdf.close()
        heading = next(s for s in sents if s["t"] == "Evidence Collection")
        body = next(s for s in sents if s["t"] == "This paragraph is ordinary body text.")
        self.assertEqual(heading.get("h"), 2)
        self.assertNotIn("h", body)
        self.assertNotEqual(heading["g"], body["g"])

    def test_adjacent_numbered_sections_are_separate_headings(self):
        pdf = pymupdf.open()
        page = pdf.new_page()
        page.insert_text((72, 70), "A New Numbered Paper", fontsize=20)
        page.insert_text((72, 120), "1. Evidence Collection\n2. Corpus Design", fontsize=11)
        page.insert_textbox((72, 180, 540, 400), BODY, fontsize=11)
        sents, _ = server.parse_pdf(pdf.tobytes())
        pdf.close()
        headings = [s for s in sents if s.get("h") == 2]
        self.assertEqual([s["t"] for s in headings], ["1. Evidence Collection", "2. Corpus Design"])


if __name__ == "__main__":
    unittest.main()
