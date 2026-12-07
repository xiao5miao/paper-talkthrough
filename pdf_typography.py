"""Recover reading hierarchy from a PDF's fonts without depending on its wording."""
import re
import unicodedata


MONO_FONT = re.compile(r"mono|courier|typewriter|cmtt|consol|menlo|inconsolata|lmmono|nimbusmono|sourcecode|firacode", re.I)
BOLD_FONT = re.compile(r"bold|semibold|demi|black", re.I)
ITALIC_FONT = re.compile(r"italic|oblique|slant|(?:^|-)Ital$", re.I)
SECTION = re.compile(
    r"^(?:abstract|summary|introduction|background|related work|literature review|"
    r"methods?|methodology|materials and methods|results?|discussion|conclusions?|"
    r"limitations?|acknowledg(?:e)?ments?|references|bibliography|appendix(?:\s+[A-Z])?|"
    r"摘要|引言|绪论|背景|相关工作|研究方法|方法|结果|讨论|结论|参考文献|致谢|附录)$", re.I
)
ABSTRACT = re.compile(r"^(?:abstract|summary|摘要|概要)$", re.I)
NUMBERING = re.compile(r"^(\d+(?:\.\d+)*|[IVXLCDM]+)[.)]?\s+")
CHAPTER = re.compile(r"^第[一二三四五六七八九十百千万零〇两\d]+([章节篇部])\s*")
CHINESE_NUMBERING = re.compile(r"^(?:[一二三四五六七八九十百]+[、．.]|[（(][一二三四五六七八九十百]+[）)])\s*")


def numbered_heading_depth(text, allow_lowercase=False):
    """Recognize section numbering, including headings with the body font."""
    if len(text) > 180 or len(text.split()) > 22 or re.search(r"[.!?;。！？；]$|[=<>+*/∑∫]", text):
        return None
    chapter = CHAPTER.match(text)
    chinese = CHINESE_NUMBERING.match(text)
    number = NUMBERING.match(text)
    if chapter:
        depth, rest = (2 if chapter[1] == "节" else 1), text[chapter.end():]
    elif chinese:
        depth, rest = (2 if text[0] in "（(" else 1), text[chinese.end():]
    elif number:
        prefix, rest = number[1], text[number.end():]
        if prefix[0].isdigit():
            parts = prefix.split(".")
            if len(parts[0]) > 3 or any(len(part) > 1 and part.startswith("0") for part in parts):
                return None  # a year at the start of a paragraph is not a section number
            if (rest[:1].isascii() and rest[:1].islower()
                    and not allow_lowercase and not SECTION.fullmatch(rest)):
                return None  # measurements such as "1.23 standard deviations", or a line such as "3 match the data"
            depth = 1 + prefix.count(".")
        else:
            if text[len(prefix):len(prefix) + 1] not in (".", ")") and not rest.isupper():
                return None
            if re.match(r"[A-Z]\s*\.", rest):
                return None  # author initials such as "C. E., ..." in references
            depth = 1
    else:
        return None
    return depth if re.match(r"[^\W\d_]", rest, re.UNICODE) else None


def heading_key(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    # Numbered and unnumbered versions of a bookmark title refer to the same heading.
    text = re.sub(r"^(?:\d+(?:\.\d+)*|[ivxlcdm]+)[.)]?\s+", "", text)
    text = CHAPTER.sub("", text)
    text = CHINESE_NUMBERING.sub("", text)
    return re.sub(r"[\W_]+", "", text)


def match_outline(pages, outline):
    """Use the PDF's own bookmark hierarchy and destinations when available."""
    for group, entry in enumerate(outline):
        if len(entry) < 3:
            continue
        depth, title, page = entry[:3]
        if not isinstance(page, int) or not 1 <= page <= len(pages) or depth < 1:
            continue
        key = heading_key(title)
        if not key:
            continue
        blocks, matches = pages[page - 1][1], []
        for start in range(len(blocks)):
            for stop in range(start + 1, min(start + 4, len(blocks)) + 1):
                part = blocks[start:stop]
                if any(not b["horizontal"] for b in part):
                    break
                if any(b["y0"] - a["y1"] > max(a["stats"]["size"], b["stats"]["size"]) * 1.6 for a, b in zip(part, part[1:])):
                    break
                if heading_key(" ".join(b["text"] for b in part)) == key:
                    matches.append(part)
        if not matches:
            continue
        destination = entry[3].get("to") if len(entry) > 3 and isinstance(entry[3], dict) else None
        y = getattr(destination, "y", 0)
        match = min(matches, key=lambda part: abs(part[0]["y0"] - y))
        for b in match:
            b["outline_depth"], b["outline_group"] = depth, group


def emphasis(span):
    """Bits 1 and 2 represent bold and italic; PDF flags alone can miss named fonts."""
    name, flags = span.get("font", ""), span.get("flags", 0)
    return (1 if flags & 16 or BOLD_FONT.search(name) else 0) | (2 if flags & 2 or ITALIC_FONT.search(name) else 0)


def font_stats(spans):
    # Superscripts (author affiliations, citations, powers) must not shrink the font estimate.
    regular = [s for s in spans if not s.get("flags", 0) & 1 and s["text"].strip()]
    weighted = regular or [s for s in spans if s["text"].strip()]
    chars = sum(len(s["text"].strip()) for s in weighted) or 1
    return {
        "size": sum(s["size"] * len(s["text"].strip()) for s in weighted) / chars,
        "bold": sum(len(s["text"].strip()) for s in weighted if emphasis(s) & 1) / chars,
        "italic": sum(len(s["text"].strip()) for s in weighted if emphasis(s) & 2) / chars,
        "mono": sum(len(s["text"].strip()) for s in weighted if MONO_FONT.search(s.get("font", "")) or s.get("flags", 0) & 8) / chars,
    }


def split_run_in_heading(words, lines):
    """A run-in heading ("Is Research Ethical?. Perhaps the most ...") shares a line with the
    body text. Split that line where the bold heading ends, so the heading becomes its own block.
    Only the first line that isn't entirely bold is considered, so bold words later in a
    paragraph are left alone. Returns (words, lines, index of the heading's last line or None)."""
    for li, line in enumerate(lines):
        spans = [s for s in line["spans"] if s["text"].strip()]
        if not spans:
            continue
        bold = [bool(emphasis(s) & 1) for s in spans]
        if all(bold):
            continue  # a wrapped heading can fill whole lines before the body starts
        if not bold[0]:
            return words, lines, None
        k = bold.index(False)
        head = "".join(s["text"] for s in spans[:k]).strip()
        if not re.search(r"[.:?!\u2014\u2013]$", head) or len(head.split()) > 25:
            return words, lines, None
        cut = spans[k]["bbox"][0] - .1
        first = {**line, "spans": [s for s in line["spans"] if s["bbox"][0] < cut]}
        rest = {**line, "spans": [s for s in line["spans"] if s["bbox"][0] >= cut]}
        lines = lines[:li] + [first, rest] + lines[li + 1:]
        moved = []
        for w in words:
            n = w[6]
            if n > li or (n == li and w[0] >= cut):
                w = (*w[:6], n + 1, *w[7:])
            moved.append(w)
        return moved, lines, li
    return words, lines, None


def split_font_blocks(words, source, preserve=False, heading_keys=()):
    """Separate a heading and body that the PDF has put in one text block."""
    lines = source.get("lines", [])
    if not lines:
        return [(words, font_stats([]), [], True)]
    run_in = None
    if not preserve:
        words, lines, run_in = split_run_in_heading(words, lines)
    if preserve:
        spans = [s for line in lines for s in line["spans"]]
        return [(words, font_stats(spans), spans, all(abs(line.get("dir", (1, 0))[0]) > .9 for line in lines))]
    texts = ["".join(s["text"] for s in line["spans"]).strip() for line in lines]
    headings = {}
    for i, text in enumerate(texts):
        if SECTION.fullmatch(section_name(text)) or numbered_heading_depth(text) is not None:
            headings[i] = (i, i + 1)
        for stop in range(i + 1, min(i + 4, len(lines)) + 1):
            if heading_key(" ".join(texts[i:stop])) in heading_keys:
                for index in range(i, stop):
                    headings[index] = (i, stop)
    groups, current, previous = [], [], None
    for index, line in enumerate(lines):
        spans = line["spans"]
        stats = font_stats(spans)
        if not any(s["text"].strip() for s in spans):
            continue
        text = texts[index]
        if previous:
            last_stats, last_text, last_heading = previous
            size_change = abs(stats["size"] - last_stats["size"]) > max(.8, min(stats["size"], last_stats["size"]) * .09)
            weight_change = (stats["bold"] >= .75) != (last_stats["bold"] >= .75)
            short_bold = len((text if stats["bold"] >= .75 else last_text).split()) <= 22
            heading_change = headings.get(index) != last_heading
            if size_change or (weight_change and short_bold) or heading_change:
                groups.append(current)
                current = []
        current.append(index)
        previous = stats, text, headings.get(index)
    if current:
        groups.append(current)
    result = []
    for indices in groups:
        ws = [w for w in words if w[6] in indices]
        if not ws:
            continue
        spans = [s for i in indices for s in lines[i]["spans"]]
        horizontal = all(abs(lines[i].get("dir", (1, 0))[0]) > .9 for i in indices)
        stats = font_stats(spans)
        if run_in is not None and run_in in indices and stats["bold"] >= .7:
            stats["run_in"] = True  # a bold heading that the body text followed on the same line
        result.append((ws, stats, spans, horizontal))
    return result


def emphasis_runs(word_spans, source_spans):
    """Map source emphasis onto the joined text's character offsets."""
    if not any(emphasis(s) for s in source_spans):
        return []
    runs = []
    for a, b, _, x0, y0, x1, y1 in word_spans:
        def overlap(s):
            sx0, sy0, sx1, sy1 = s["bbox"]
            return max(0, min(x1, sx1) - max(x0, sx0)) * max(0, min(y1, sy1) - max(y0, sy0))
        best = max(source_spans, key=overlap, default=None)
        flags = emphasis(best) if best and overlap(best) else 0
        if flags:
            if runs and runs[-1][2] == flags and a <= runs[-1][1] + 1:
                runs[-1][1] = b
            else:
                runs.append([a, b, flags])
    return runs


def section_name(text):
    text = CHINESE_NUMBERING.sub("", CHAPTER.sub("", NUMBERING.sub("", text)))
    return text.strip().rstrip(":：")


def assign_typography(pages, body, outline=()):
    """Annotate blocks with source font ratios, semantic roles and heading levels."""
    if not pages:
        return
    body = body or 11
    match_outline(pages, outline)
    blocks = [b for _, page_blocks in pages for b in page_blocks]
    candidates = []
    for b in blocks:
        size, text = b["stats"]["size"], b["text"]
        b["format"] = {"font": {
            "size": round(size, 2),
            "scale": round(max(.72, min(2.4, size / body)), 3),
            "weight": 600 if b["stats"]["bold"] >= .7 else 400,
            "italic": b["stats"]["italic"] >= .8,
        }}
        if not b["horizontal"]:
            b["kind"] = b["kind"] or "small"
            continue
        if b["kind"] in ("caption", "table") or (b["kind"] == "code" and "outline_depth" not in b):
            continue
        short = len(text) <= 220 and len(text.split()) <= 28 and b["lines"] <= 4
        named = bool(SECTION.fullmatch(section_name(text)))
        numbered = numbered_heading_depth(text) is not None and b["lines"] <= 2 and size >= body * .9
        styled = size >= body * 1.14 or (b["stats"].get("run_in") and size >= body * .9) or (
            size >= body * .9 and b["stats"]["bold"] >= .7 and not re.search(r"[.!?;,]$", text)
        ) or (
            size >= body * .98 and b["stats"]["italic"] >= .8 and len(text.split()) <= 12
            and not re.search(r"[.!?;,:]$", text)
        )
        if (short and (named or numbered or styled) or "outline_depth" in b) and re.search(r"[^\W\d_]", text, re.UNICODE):
            candidates.append(b)

    # The first page's largest heading style identifies the title. Rotated stamps,
    # captions, author names and superscripts cannot become a document title.
    front = [b for b in candidates if b["page"] == 1 and b["y0"] < pages[0][0] * .4 and b["stats"]["size"] >= body * 1.14]
    unnumbered = [b for b in front if numbered_heading_depth(b["text"]) is None and not SECTION.fullmatch(section_name(b["text"]))]
    front = unnumbered or front
    title_size = max((b["stats"]["size"] for b in front), default=0)
    title_candidates = [b for b in front if abs(b["stats"]["size"] - title_size) < .65]
    titles = [min(title_candidates, key=lambda b: b["y0"])] if title_candidates else []
    for b in candidates:
        if b in titles or (titles and abs(b["stats"]["size"] - title_size) < .65 and re.match(r"supplement|appendix|附录", b["text"], re.I)):
            b["format"].update(role="title", h=1)
    for previous, b in zip(blocks, blocks[1:]):
        if (previous["format"].get("role") == "title" and b in candidates
                and previous["page"] == b["page"] and abs(b["stats"]["size"] - title_size) < .65
                and numbered_heading_depth(b["text"]) is None and not SECTION.fullmatch(section_name(b["text"]))
                and 0 <= b["y0"] - previous["y1"] < title_size * 1.4):
            b["format"].update(role="title", h=1)
    titles = [b for b in pages[0][1] if b["format"].get("role") == "title"]

    # Font size establishes prominence; weight/italics distinguish same-size levels.
    heading_styles = []
    def font_style(b):
        return b["stats"]["bold"] >= .7, b["stats"]["italic"] >= .8

    for b in sorted(candidates, key=lambda b: (-round(b["stats"]["size"] * 2), not font_style(b)[0], font_style(b)[1])):
        if b["format"].get("h") or ABSTRACT.fullmatch(section_name(b["text"])):
            continue
        if not any(abs(b["stats"]["size"] - size) < .65 and font_style(b) == style for size, style in heading_styles):
            heading_styles.append((b["stats"]["size"], font_style(b)))
    outline_base = min((b["outline_depth"] for b in candidates if "outline_depth" in b and not b["format"].get("h")), default=1)
    for b in candidates:
        fmt = b["format"]
        if fmt.get("h"):
            continue
        if ABSTRACT.fullmatch(section_name(b["text"])):
            fmt.update(role="abstract-heading", h=2)
        else:
            if "outline_depth" in b:
                level = 2 + b["outline_depth"] - outline_base
            elif (depth := numbered_heading_depth(b["text"], allow_lowercase=True)) is not None:
                level = 1 + depth
            else:
                level = 2 + next((i for i, (size, style) in enumerate(heading_styles)
                                  if abs(b["stats"]["size"] - size) < .65 and font_style(b) == style), 0)
            fmt.update(role="heading", h=min(6, level))
        b["kind"] = None

    first_page = pages[0][1]
    if titles:
        last_title = max(first_page.index(b) for b in titles)
        front_matter = []
        for b in first_page[last_title + 1:]:
            if b["format"].get("h") or b["kind"] or len(b["text"]) > 700:
                break
            if len(front_matter) >= 6 or not b["centered"]:
                break
            front_matter.append(b)
        for i, b in enumerate(front_matter):
            b["format"]["role"] = "byline" if i == 0 else "affiliation"

    abstract = False
    for b in blocks:
        fmt = b["format"]
        if fmt.get("h"):
            abstract = fmt.get("role") == "abstract-heading"
        elif abstract and not b["kind"]:
            fmt["role"] = "abstract"
        if b["centered"] and (fmt.get("h") or fmt.get("role") in ("byline", "affiliation")):
            fmt["align"] = "center"


def is_heading_continuation(previous, block):
    if not previous or not block["format"].get("h") or previous["format"] != block["format"]:
        return False
    if previous["page"] != block["page"] or not 0 <= block["y0"] - previous["y1"] < block["stats"]["size"] * 1.4:
        return False
    if block["format"].get("role") == "title":
        return True
    if "outline_group" in block:
        return block["outline_group"] == previous.get("outline_group")
    return numbered_heading_depth(block["text"]) is None and not SECTION.fullmatch(section_name(block["text"]))


def join_blocks(target, block):
    """Join text while retaining word geometry and inline emphasis offsets."""
    offset = len(target["text"]) + 1
    target["text"] += " " + block["text"]
    target["spans"] += [[a + offset, b + offset, *rest] for a, b, *rest in block["spans"]]
    target["em"] += [[a + offset, b + offset, flags] for a, b, flags in block["em"]]
    target["breaks"] += [i + offset for i in block["breaks"]]
    target["y1"] = block["y1"]
