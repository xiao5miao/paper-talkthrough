"""Locate PDF graphics and anchor them in the reflowed article without losing text."""
import re

import pymupdf


FIGURE_CAPTION = re.compile(
    r"^\s*((?:fig(?:ure)?s?\.?|table|tab\.?|chart|scheme|plate|图|圖|表|図)\s*"
    r"(?:(?:[A-Z][.\-]?)?\d+(?:[.\-]\d+)*(?:[a-z]|\([a-z]\))?|[IVXLCDM]+|[A-Z]|[一二三四五六七八九十百]+))"
    r"(?:\s*[:.：．|–—]|\s*$)", re.I
)


def block_rect(block):
    if "bbox" in block:
        return pymupdf.Rect(block["bbox"])
    return pymupdf.Rect(min(w[3] for w in block["spans"]), block["y0"],
                        max(w[5] for w in block["spans"]), block["y1"])


def horizontal_overlap(a, b):
    return max(0, min(a.x1, b.x1) - max(a.x0, b.x0)) / max(1, min(a.width, b.width))


def visible_drawing_rect(drawing):
    padding = max(.5, (drawing.get("width") or 0) / 2)
    return pymupdf.Rect(drawing["rect"]) + (-padding, -padding, padding, padding)


def caption_for(rect, captions):
    matches = []
    for caption in captions:
        box = block_rect(caption)
        if horizontal_overlap(rect, box) < .25:
            continue
        for side, gap in (("below", box.y0 - rect.y1), ("above", rect.y0 - box.y1)):
            if -3 <= gap <= 72:
                preferred = "above" if re.match(r"^(?:table|tab\.|表)", caption["text"], re.I) else "below"
                score = max(0, gap) + abs((rect.x0 + rect.x1 - box.x0 - box.x1) / 2) * .03 + (0 if side == preferred else 12)
                matches.append((score, caption, side))
    return min(matches, key=lambda m: m[0])[1:] if matches else (None, None)


def significant(rect, page_rect, caption=False):
    if rect.is_empty or rect.is_infinite or rect.width < 56 or rect.height < 32 or rect.get_area() < 3000:
        return False
    if not caption and (
        (rect.y1 < page_rect.height * .12 and rect.height < page_rect.height * .1)
        or (rect.y0 > page_rect.height * .9 and rect.height < page_rect.height * .1)
    ):
        return False
    return True


def merge_regions(rectangles, blocks, tolerance=24):
    """Join overlapping components/panels, respecting captions and intervening prose."""
    regions = list(rectangles)
    changed = True
    while changed:
        changed = False
        for i, a in enumerate(regions):
            for j in range(i + 1, len(regions)):
                b = regions[j]
                expanded = a + (-tolerance, -tolerance, tolerance, tolerance)
                if not expanded.intersects(b):
                    continue
                band = None
                if a.y1 <= b.y0:
                    band = pymupdf.Rect(min(a.x0, b.x0), a.y1, max(a.x1, b.x1), b.y0)
                elif b.y1 <= a.y0:
                    band = pymupdf.Rect(min(a.x0, b.x0), b.y1, max(a.x1, b.x1), a.y0)
                if band and any((FIGURE_CAPTION.match(block["text"]) or len(block["text"]) > 80)
                                and block_rect(block).tl.y >= band.y0 and block_rect(block).br.y <= band.y1
                                and horizontal_overlap(band, block_rect(block)) > .25 for block in blocks):
                    continue
                regions[i] = a | b
                regions.pop(j)
                changed = True
                break
            if changed:
                break
    return regions


def extract_figures(page, page_number, blocks):
    """Find raster images and vector charts; return crops in unrotated PDF coordinates."""
    bounds = page.rect * page.derotation_matrix
    captions = [b for b in blocks if FIGURE_CAPTION.match(b["text"])]
    rectangles = []
    for info in page.get_image_info():
        rect = pymupdf.Rect(info["bbox"]) & bounds
        caption, _ = caption_for(rect, captions)
        if not significant(rect, bounds, caption is not None):
            continue
        # OCR page backgrounds are not individual figures.
        background = rect.get_area() > bounds.get_area() * .88 or (rect.width > bounds.width * .88 and rect.height > bounds.height * .6)
        prose_inside = sum(len(b["text"]) for b in blocks if len(b["text"]) > 200 and rect.intersects(block_rect(b)) and not FIGURE_CAPTION.match(b["text"]))
        if caption is None and background and prose_inside > 250:
            continue
        rectangles.append(rect)

    drawings = [d for d in page.get_drawings() if not (
        pymupdf.Rect(d["rect"]).get_area() > bounds.get_area() * .8
        or (d["rect"].height < 1 and d["rect"].width > bounds.width * .75
            and (d["rect"].y1 < bounds.height * .12 or d["rect"].y0 > bounds.height * .9))
    )]
    # A line has a zero-height/width path box, but its visible stroke has area.
    drawings = [{**d, "rect": visible_drawing_rect(d)} for d in drawings]
    if drawings:
        if hasattr(page, "cluster_drawings"):
            clusters = page.cluster_drawings(drawings=drawings, x_tolerance=8, y_tolerance=8)
        else:
            clusters = merge_regions([pymupdf.Rect(d["rect"]) for d in drawings], [], tolerance=8)
        for rect in clusters:
            rect = pymupdf.Rect(rect) & bounds
            caption, _ = caption_for(rect, captions)
            if significant(rect, bounds, caption is not None):
                rectangles.append(rect)

    # A caption also connects disconnected graphic primitives (for example bars
    # without axes). Bound its region by prose, headings and neighboring captions.
    primitives = [*rectangles, *(pymupdf.Rect(d["rect"]) for d in drawings)]
    for caption in captions:
        box = block_rect(caption)
        table = bool(re.match(r"^(?:table|tab\.|表)", caption["text"], re.I))
        context = [b for b in blocks if b is not caption and horizontal_overlap(block_rect(b), box) >= .25
                   and (len(b["text"]) > 160 or b.get("format", {}).get("h") or FIGURE_CAPTION.match(b["text"]))]
        if table:
            edge = min((block_rect(b).y0 for b in context if block_rect(b).y0 > box.y1), default=bounds.y1 - 16)
            window = pymupdf.Rect(max(bounds.x0, box.x0 - 24), box.y1 + 1, min(bounds.x1, box.x1 + 24), edge - 1)
        else:
            edge = max((block_rect(b).y1 for b in context if block_rect(b).y1 < box.y0), default=bounds.y0 + 16)
            window = pymupdf.Rect(max(bounds.x0, box.x0 - 24), edge + 1, min(bounds.x1, box.x1 + 24), box.y0 - 1)
        inside = [r for r in primitives if not window.is_empty and window.contains(pymupdf.Point((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2))]
        if inside:
            union = pymupdf.Rect(inside[0])
            for rect in inside[1:]:
                union |= rect
            if significant(union, bounds, True):
                rectangles.append(union)

    regions = merge_regions(rectangles, blocks)
    # Components of a multi-panel figure often share one caption.
    grouped, uncaptioned = {}, []
    for rect in regions:
        caption, side = caption_for(rect, captions)
        if caption is None:
            uncaptioned.append((rect, None, None))
        else:
            key = id(caption), side
            if key in grouped:
                grouped[key] = (grouped[key][0] | rect, caption, side)
            else:
                grouped[key] = (rect, caption, side)

    figures = []
    for rect, caption, side in [*grouped.values(), *uncaptioned]:
        # Include tick labels, panel labels and legends next to the drawing.
        for _ in range(2):
            nearby = rect + (-24, -18, 24, 24)
            for block in blocks:
                box = block_rect(block)
                if FIGURE_CAPTION.match(block["text"]) or len(block["text"]) > 160:
                    continue
                label = (not block.get("format", {}).get("h") and len(block["text"].split()) <= 8
                         and not re.search(r"[.!?。！？]$", block["text"]))
                if nearby.contains(box) and (box.intersects(rect) or label):
                    rect |= box
        rect = (rect + (-2, -2, 2, 2)) & bounds
        # Keep the caption outside the crop, so it remains selectable and readable.
        if caption:
            box = block_rect(caption)
            if side == "below":
                rect.y1 = min(rect.y1, box.y0 - 1)
            else:
                rect.y0 = max(rect.y0, box.y1 + 1)
        if rect.is_empty:
            continue
        displayed = rect * page.rotation_matrix
        match = FIGURE_CAPTION.match(caption["text"]) if caption else None
        figures.append({
            "page": page_number, "bbox": [round(v, 2) for v in rect],
            "width": round(displayed.width, 2), "height": round(displayed.height, 2),
            "label": match[1] if match else "Figure",
            "caption_bbox": list(block_rect(caption)) if caption else None,
            "caption_position": side,
        })
    return sorted(figures, key=lambda f: (f["bbox"][1], f["bbox"][0]))


def anchor_figures(figures, sentences, words):
    """Attach images to caption groups or the next paragraph in reading order."""
    by_page, by_sentence = {}, {}
    for word in words:
        by_page.setdefault(word[3], []).append(word)
        by_sentence.setdefault(word[0], []).append(word)
    for index, figure in enumerate(figures):
        page_words = by_page.get(figure["page"], [])
        rect = pymupdf.Rect(figure["bbox"])
        caption_box = pymupdf.Rect(figure["caption_bbox"]) if figure["caption_bbox"] else None
        hits = [w for w in page_words if caption_box and caption_box.contains(pymupdf.Point((w[4] + w[6]) / 2, (w[5] + w[7]) / 2))]
        first_caption_word = min(hits, key=lambda w: (w[5], w[4]), default=None)
        caption_group = sentences[first_caption_word[0]]["g"] if first_caption_word else None
        if caption_group is not None:
            group_indices = [i for i, s in enumerate(sentences) if s["g"] == caption_group]
            before = min(group_indices) if figure["caption_position"] == "below" else max(group_indices) + 1
        else:
            following = [w for w in page_words if w[5] >= rect.y1 - 1 and w[0] < len(sentences)]
            same_column = [w for w in following if rect.x0 - 24 <= (w[4] + w[6]) / 2 <= rect.x1 + 24]
            next_word = min(same_column or following, key=lambda w: (w[5], w[4]), default=None)
            if next_word:
                before = next_word[0]
                if any(w[3] == figure["page"] and w[7] < rect.y0 for w in by_sentence[before]):
                    before += 1
            else:
                before = next((i for i, s in enumerate(sentences) if s["p"] > figure["page"]), len(sentences))
        interior = []
        for sent_index in {w[0] for w in page_words}:
            sentence = sentences[sent_index]
            if sentence["g"] == caption_group or sentence.get("k") == "caption":
                continue
            boxes = by_sentence[sent_index]
            if boxes and all(w[3] == figure["page"] and rect.contains(pymupdf.Point((w[4] + w[6]) / 2, (w[5] + w[7]) / 2)) for w in boxes):
                interior.append(sent_index)
                sentence["k"] = sentence.get("k") or "small"
                sentence.pop("h", None)
                if sentence.get("role") in ("heading", "title"):
                    sentence.pop("role", None)
        figure.update(id=index, before=before, caption_group=caption_group, text_sentences=sorted(interior))
        figure.pop("caption_bbox")
    return figures
