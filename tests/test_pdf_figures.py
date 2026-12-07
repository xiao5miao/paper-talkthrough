"""Generic figure extraction, placement, cropping and migration checks."""
import asyncio
import io
import json
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

import pymupdf
from fastapi import UploadFile

import server


def figure_pdf(kind="raster", caption="below", panels=False, columns=False, rotation=0, label="Figure 1"):
    pdf = pymupdf.open()
    page = pdf.new_page(width=612, height=792)
    page.insert_text((72, 60), "A Different Paper With Figures", fontsize=20)
    page.insert_text((72, 100), "1. Findings", fontsize=14, fontname="hebo")
    page.insert_text((72, 132), "Text before the figure remains before it.", fontsize=11)
    bitmap = pymupdf.Pixmap(pymupdf.csRGB, (0, 0, 480, 200), False)
    bitmap.clear_with(255)
    for rect in ((40, 90, 120, 175), (180, 50, 260, 175), (320, 20, 400, 175)):
        bitmap.set_rect(pymupdf.IRect(rect), (43, 106, 101))
    if caption == "above":
        page.insert_text((72, 164), "Table 1: A graphic with its caption above.", fontsize=10)
    if kind == "raster":
        if panels:
            for rect in ((72, 190, 276, 340), (294, 190, 498, 340)):
                page.insert_image(rect, pixmap=bitmap, keep_proportion=False)
        else:
            page.insert_image((72, 190, 280 if columns else 540, 340), pixmap=bitmap, keep_proportion=False)
    else:
        if kind not in ("disconnected", "lines"):
            page.draw_line((100, 330), (500, 330), color=(0, 0, 0))
            page.draw_line((100, 190), (100, 330), color=(0, 0, 0))
        if kind == "lines":
            for i in range(5):
                page.draw_line((110 + i * 10, 200 + i * 30), (480 - i * 20, 200 + i * 30), width=2)
        else:
            for x, height in ((130, 60), (260, 100), (390, 140)):
                page.draw_rect((x, 330 - height, x + 55, 330), color=None if kind == "filled" else (.1, .3, .5), fill=(.2, .5, .7))
            page.insert_text((130, 350), "Category A", fontsize=9)
            page.insert_text((260, 350), "Category B", fontsize=9)
            page.insert_text((390, 350), "Category C", fontsize=9)
    if caption == "below":
        text = label + ": This figure belongs next to its own caption and illustrates the results in the article."
        page.insert_textbox((72, 375, 280 if columns else 540, 430), text, fontsize=10)
    page.insert_text((72, 460), "Text after the figure remains after it.", fontsize=11)
    if columns:
        page.insert_textbox((330, 180, 540, 440), "Unrelated prose in the other column must remain outside the figure. " * 6, fontsize=11)
    if rotation:
        page.set_rotation(rotation)
    data = pdf.tobytes()
    pdf.close()
    return data


class FigureTests(unittest.TestCase):
    def parse(self, **kwargs):
        data = figure_pdf(**kwargs)
        sents, geo = server.parse_pdf(data)
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            self.assertEqual(len(geo["words"]), sum(len(p.get_text("words")) for p in pdf))
        self.assertEqual(len(geo["figures"]), 1)
        return data, sents, geo, geo["figures"][0]

    def test_raster_figure_stays_immediately_before_its_caption(self):
        _, sents, _, figure = self.parse()
        self.assertEqual(figure["label"], "Figure 1")
        self.assertEqual(figure["caption_position"], "below")
        self.assertTrue(sents[figure["before"]]["t"].startswith("Figure 1:"))
        before = next(i for i, s in enumerate(sents) if s["t"].startswith("Text before"))
        after = next(i for i, s in enumerate(sents) if s["t"].startswith("Text after"))
        self.assertLess(before, figure["before"])
        self.assertGreater(after, figure["before"])
        self.assertEqual(figure["text_sentences"], [])

    def test_vector_graph_includes_its_labels_and_keeps_transcript_text(self):
        _, sents, _, figure = self.parse(kind="vector")
        labels = [sents[i]["t"] for i in figure["text_sentences"]]
        self.assertTrue(any("Category A" in t for t in labels))
        self.assertTrue(any("Category C" in t for t in labels))
        self.assertGreater(figure["bbox"][3], 350)
        self.assertTrue(all(sents[i].get("k") == "small" for i in figure["text_sentences"]))

    def test_disconnected_vector_shapes_are_grouped_using_the_caption(self):
        _, _, _, figure = self.parse(kind="disconnected")
        self.assertLess(figure["bbox"][0], 131)
        self.assertGreater(figure["bbox"][2], 444)

    def test_line_only_vector_figure_is_retained(self):
        _, _, _, figure = self.parse(kind="lines")
        self.assertLess(figure["bbox"][0], 110)
        self.assertGreater(figure["bbox"][2], 480)
        self.assertGreater(figure["height"], 120)

    def test_fill_only_vector_shapes_do_not_require_a_stroke_width(self):
        _, _, _, figure = self.parse(kind="filled")
        self.assertEqual(figure["label"], "Figure 1")

    def test_two_panels_with_one_caption_form_one_figure(self):
        _, _, _, figure = self.parse(panels=True)
        self.assertLess(figure["bbox"][0], 73)
        self.assertGreater(figure["bbox"][2], 497)

    def test_appendix_figure_numbers_match_their_captions(self):
        _, sents, _, figure = self.parse(label="Figure A.1")
        self.assertEqual(figure["label"], "Figure A.1")
        self.assertTrue(sents[figure["before"]]["t"].startswith("Figure A.1:"))

    def test_uncaptioned_image_is_placed_between_surrounding_paragraphs(self):
        _, sents, _, figure = self.parse(caption=None)
        self.assertIsNone(figure["caption_group"])
        self.assertTrue(sents[figure["before"]]["t"].startswith("Text after"))

    def test_caption_above_the_graphic_retains_its_order(self):
        _, sents, _, figure = self.parse(caption="above")
        self.assertEqual(figure["label"], "Table 1")
        self.assertEqual(figure["caption_position"], "above")
        indices = [i for i, s in enumerate(sents) if s["g"] == figure["caption_group"]]
        self.assertEqual(figure["before"], max(indices) + 1)

    def test_two_column_prose_is_not_cropped_into_the_figure(self):
        _, sents, _, figure = self.parse(columns=True)
        self.assertLess(figure["bbox"][2], 310)
        self.assertFalse(any("Unrelated prose" in sents[i]["t"] for i in figure["text_sentences"]))

    def test_figure_endpoint_crops_rotated_pages_and_caches_original_pixels(self):
        for rotation in (0, 90):
            with self.subTest(rotation=rotation):
                data, _, _, _ = self.parse(rotation=rotation)
                with tempfile.TemporaryDirectory() as folder, patch.object(server, "LIB", Path(folder)):
                    result = asyncio.run(server.upload(UploadFile(file=io.BytesIO(data), filename="New graphic.pdf")))
                    doc = server.load_doc(result["id"])
                    response = server.figure_image(result["id"], 0)
                    self.assertEqual(response.media_type, "image/png")
                    image = pymupdf.Pixmap(str(response.path))
                    figure = doc["figures"][0]
                    self.assertAlmostEqual(image.width / image.height, figure["width"] / figure["height"], delta=.02)
                    self.assertGreater(max(image.width, image.height), 1000)
                    self.assertTrue(any(v < 200 for v in image.samples))
                    stamp = Path(response.path).stat().st_mtime_ns
                    server.figure_image(result["id"], 0)
                    self.assertEqual(Path(response.path).stat().st_mtime_ns, stamp)
                    with self.assertRaises(server.HTTPException):
                        server.figure_image(result["id"], 99)

    def test_small_header_icons_and_page_backgrounds_are_not_figures(self):
        pdf = pymupdf.open()
        page = pdf.new_page()
        pix = pymupdf.Pixmap(pymupdf.csRGB, (0, 0, 20, 20), False)
        pix.clear_with(230)
        page.insert_image((10, 10, 25, 25), pixmap=pix)
        page.insert_image(page.rect, pixmap=pix)
        page.insert_textbox((72, 120, 540, 700), "An OCR text layer is body text, not a figure. " * 20, fontsize=11)
        _, geo = server.parse_pdf(pdf.tobytes())
        pdf.close()
        self.assertEqual(geo["figures"], [])

    def test_cached_older_import_receives_figures_without_losing_reading_state(self):
        data = figure_pdf()
        sents, geo = server.parse_pdf(data)
        with tempfile.TemporaryDirectory() as folder, patch.object(server, "LIB", Path(folder)):
            doc_id = "abcdef0123456789"
            path, state_path = server.doc_path(doc_id)
            pdf_path, geo_path, _ = server.extra_paths(doc_id)
            path.write_text(json.dumps({"id":doc_id,"title":"Older paper","v":4,"sents":sents}))
            pdf_path.write_bytes(data)
            geo_path.write_text(json.dumps({"pages":geo["pages"],"words":geo["words"]}))
            state_path.write_text(json.dumps({"v":4,"pos":1,"hls":[],"chat":[{"role":"user","text":"Keep this conversation","a":1}]}))
            updated = server.load_doc(doc_id)
            saved = server.load_state(doc_id)
            self.assertEqual(len(updated["figures"]), 1)
            self.assertEqual(Counter(s["t"] for s in sents), Counter(s["t"] for s in updated["sents"]))
            self.assertEqual(saved["chat"][0]["text"], "Keep this conversation")
            self.assertEqual(updated["sents"][saved["pos"]]["t"], sents[1]["t"])


if __name__ == "__main__":
    unittest.main()
