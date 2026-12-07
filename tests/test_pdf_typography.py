"""Regression checks for PDF hierarchy, word retention and saved reading state.

Run with: python -m unittest discover -s tests -v
"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pymupdf

import server
from pdf_typography import split_font_blocks


TITLE = "Whose Results? A Font-Aware Paper Preserving Structure Across Imports"
BODY = "We examine " + "the language patterns of students across courses and compare their writing outcomes " * 7 + "while preserving every word in the original document."


def sample_pdf():
    pdf = pymupdf.open()
    page = pdf.new_page(width=612, height=792)
    page.insert_text((72, 80), "Whose Results? A Font-Aware Paper", fontsize=24)
    page.insert_text((72, 108), "Preserving Structure Across Imports", fontsize=24)
    page.insert_text((225, 155), "Alice Author, Bob Writer", fontsize=11)
    page.insert_text((225, 180), "University of Examples\nInstitute of Typography", fontsize=10)
    page.insert_text((280, 220), "Abstract", fontname="hebo", fontsize=10)
    page.insert_textbox((100, 235, 512, 310), "An abstract has its own smaller font. This summary introduces the study and describes how its typography should be retained.", fontsize=10)
    page.insert_text((72, 335), "1. Introduction", fontname="hebo", fontsize=16)
    page.insert_textbox((72, 355, 540, 650), BODY, fontsize=11)

    page = pdf.new_page(width=612, height=792)
    image = pymupdf.Pixmap(pymupdf.csRGB, (0, 0, 10, 10), False)
    image.clear_with(240)
    page.insert_image((72, 65, 112, 105), pixmap=image)
    page.insert_text((72, 150), "2. Methods", fontname="hebo", fontsize=16)
    page.insert_text((72, 190), "2.1. Analysis", fontname="hebo", fontsize=12)
    page.insert_textbox((72, 210, 540, 400), BODY.replace("We examine", "The analysis examines"), fontsize=11)
    x = 72
    for text, font in (("A ", "helv"), ("distinctive phrase", "heit"), (" retains its original emphasis.", "helv")):
        page.insert_text((x, 435), text, fontsize=11, fontname=font)
        x += pymupdf.get_text_length(text, fontsize=11, fontname=font)
    page.insert_text((72, 500), "Figure 1: Example.", fontname="hebo", fontsize=11)
    page.insert_text((72, 515), "Caption continuation with distinctive words belongs to this figure.", fontsize=11)
    for i, page in enumerate(pdf, 1):
        page.insert_text((72, 24), "Repeated running header", fontsize=9)
        page.insert_text((300, 775), str(i), fontsize=9)
    data = pdf.tobytes()
    pdf.close()
    return data


class TypographyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = sample_pdf()
        cls.sents, cls.geo = server.parse_pdf(cls.data)

    def sentence(self, text):
        return next(s for s in self.sents if s["t"] == text)

    def test_wrapped_title_is_one_heading_despite_question_mark(self):
        title = self.sentence(TITLE)
        self.assertEqual(title["h"], 1)
        self.assertEqual(title["role"], "title")
        self.assertEqual(title["font"]["weight"], 400)
        self.assertEqual(sum(s.get("role") == "title" for s in self.sents), 1)

    def test_section_and_subsection_retain_source_size_and_weight(self):
        section = self.sentence("2. Methods")
        subsection = self.sentence("2.1. Analysis")
        self.assertEqual((section["h"], subsection["h"]), (2, 3))
        self.assertEqual((section["font"]["size"], subsection["font"]["size"]), (16, 12))
        self.assertEqual(section["font"]["weight"], 600)
        self.assertGreater(section["font"]["scale"], subsection["font"]["scale"])

    def test_small_abstract_heading_and_body_have_distinct_roles(self):
        self.assertEqual(self.sentence("Abstract")["role"], "abstract-heading")
        abstract = next(s for s in self.sents if s["t"].startswith("An abstract"))
        self.assertEqual(abstract["role"], "abstract")
        self.assertLess(abstract["font"]["scale"], 1)
        self.assertNotIn("h", abstract)

    def test_affiliations_keep_original_line_boundaries(self):
        affiliation = next(s for s in self.sents if s.get("role") == "affiliation")
        self.assertEqual(affiliation["t"][affiliation["breaks"][0]:], "Institute of Typography")

    def test_image_does_not_shift_font_mapping_or_lose_words(self):
        with pymupdf.open(stream=self.data, filetype="pdf") as pdf:
            count = sum(len(p.get_text("words")) for p in pdf)
        # Three running-header words and one page number per page are omitted.
        self.assertEqual(len(self.geo["words"]), count - 8)
        self.assertFalse(any("Repeated running header" in s["t"] for s in self.sents))
        for i, a, b, page, *_ in self.geo["words"]:
            self.assertTrue(0 <= a < b <= len(self.sents[i]["t"]))
            self.assertIn(page, (1, 2))

    def test_italic_emphasis_uses_valid_character_offsets(self):
        sentence = next(s for s in self.sents if "distinctive phrase" in s["t"])
        italic = [sentence["t"][a:b] for a, b, flags in sentence.get("em", []) if flags & 2]
        self.assertIn("distinctive phrase", italic)

    def test_bold_caption_and_regular_continuation_stay_together(self):
        caption = next(s for s in self.sents if "Caption continuation" in s["t"])
        self.assertEqual(caption.get("k"), "caption")
        self.assertNotIn("h", caption)

    def test_heading_and_body_in_one_pdf_block_are_separated(self):
        source = {"lines": [
            {"spans": [{"text": "Methods", "size": 14, "font": "Helvetica-Bold", "flags": 16}]},
            {"spans": [{"text": "The paragraph continues.", "size": 11, "font": "Helvetica", "flags": 0}]},
        ]}
        words = [(72, 72, 130, 86, "Methods", 0, 0, 0), (72, 90, 88, 101, "The", 0, 1, 0)]
        blocks = split_font_blocks(words, source)
        self.assertEqual(len(blocks), 2)
        self.assertEqual([b[1]["size"] for b in blocks], [14, 11])
        self.assertEqual(sum(len(b[0]) for b in blocks), len(words))

    def test_migration_preserves_long_highlight_position_and_conversation_links(self):
        # The old parser split a title at '?' and stored previews capped at 300 chars.
        old = [{"t": "Whose Results?", "p": 1, "g": 0},
               {"t": TITLE[len("Whose Results? "):], "p": 1, "g": 1},
               *self.sents[1:]]
        position = next(i for i, s in enumerate(old) if s["t"] == "2.1. Analysis")
        selection = next(i for i, s in enumerate(old) if s["t"] == BODY)
        state = {"pos": position, "chat": [{"role": "user", "text": "Explain this", "a": position}],
                 "hls": [{"id": "test", "s1": selection, "o1": 0, "s2": selection, "o2": len(BODY),
                          "text": BODY[:300], "note": "Keep this note", "c": 2}],
                 "marks": [position], "notes": [{"i": position, "text": "Legacy note"}]}
        with tempfile.TemporaryDirectory() as folder, patch.object(server, "LIB", Path(folder)):
            doc_id = "0123456789abcdef"
            path, state_path = server.doc_path(doc_id)
            pdf_path, _, _ = server.extra_paths(doc_id)
            path.write_text(json.dumps({"id": doc_id, "title": "Example", "v": 2, "sents": old}))
            state_path.write_text(json.dumps(state))
            pdf_path.write_bytes(self.data)
            updated = server.load_doc(doc_id)
            saved = server.load_state(doc_id)
            self.assertEqual(updated["v"], server.PARSER_VERSION)
            self.assertEqual(updated["sents"][saved["pos"]]["t"], "2.1. Analysis")
            self.assertEqual(saved["chat"][0]["a"], saved["pos"])
            self.assertEqual(saved["marks"], [saved["pos"]])
            self.assertEqual(saved["notes"][0]["i"], saved["pos"])
            highlight = saved["hls"][0]
            self.assertEqual(highlight["o2"] - highlight["o1"], len(BODY))
            self.assertEqual(highlight["note"], "Keep this note")
            self.assertEqual(highlight["c"], 2)
            # A second load must not migrate or rewrite the state again.
            self.assertEqual(server.load_doc(doc_id), updated)
            self.assertEqual(server.load_state(doc_id), saved)

    def test_image_only_pdf_returns_no_text(self):
        pdf = pymupdf.open()
        pdf.new_page()
        sents, geo = server.parse_pdf(pdf.tobytes())
        pdf.close()
        self.assertEqual(sents, [])
        self.assertEqual(geo["words"], [])

    def test_old_browser_cannot_overwrite_migrated_reading_state(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(server, "LIB", Path(folder)):
            doc_id = "0123456789abcdef"
            path, state_path = server.doc_path(doc_id)
            path.write_text(json.dumps({"id": doc_id, "v": server.PARSER_VERSION, "sents": self.sents}))
            saved = {"v": server.PARSER_VERSION, "pos": 5, "hls": [], "chat": []}
            state_path.write_text(json.dumps(saved))
            with self.assertRaises(server.HTTPException) as error:
                server.save_state(doc_id, {"pos": 7, "hls": [], "chat": []})
            self.assertEqual(error.exception.status_code, 409)
            self.assertEqual(server.load_state(doc_id), saved)
            server.save_state(doc_id, {**saved, "pos": 6})
            self.assertEqual(server.load_state(doc_id)["pos"], 6)


if __name__ == "__main__":
    unittest.main()
