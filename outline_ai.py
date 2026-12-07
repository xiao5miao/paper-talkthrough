"""Ask the AI which short text blocks are the title, authors and section headings.

The font-based parser (pdf_typography.py) guesses headings from size, weight and numbering.
That guess goes wrong on some papers: an author list in a large bold font becomes a heading,
or a body line that happens to start with a number ("2 and 3, we explore ...") becomes a
numbered section. Here the AI looks only at the short blocks that could be headings, with
their font information and a glimpse of their neighbours, and decides the outline.

The AI never rewrites text. It only labels blocks that already exist, so sentence
positions, highlights and notes keep working. If there is no API key, or the call fails,
the font-based outline stays as it is.
"""
import json
import re

from pdf_typography import ABSTRACT, NUMBERING, SECTION, section_name

MAX_CANDIDATES = 400
ENDS_SENTENCE = re.compile(r"[.!?:;\"”')\]]$")

PROMPT = """You are fixing the table of contents of an academic paper that was extracted from a PDF.
Below are the short text blocks that might be headings, in reading order. Every block that is NOT listed is ordinary body text.

For each block you see:
- id, page
- size: font size relative to the body text (1.0 = body size)
- bold / italic: whether the block is set in bold or italic
- number_before: a section number printed just before the block (only when there is one)
- prev_ends_sentence: false means the block right before it ended mid-sentence, so this block is probably the continuation of a paragraph, not a heading
- text: the block's text
- next: the start of the block that follows it

Decide which blocks are:
- "title": the paper's title (one or more blocks; a wrapped title can span several blocks)
- "authors": author names, affiliations, emails, author notes and other front matter between the title and the abstract
- "headings": real section headings, with a level: 1 = main section (Introduction, 2 Methods, Discussion, References...), 2 = subsection (2.1 ...), 3 = sub-subsection or a short paragraph heading
Everything else is body text: sentence fragments, lines that start with a number but continue a sentence, reference list entries, figure labels, table cells, running headers, journal names, page furniture.

Rules:
- Use only ids from the list. Never invent or edit text.
- A heading is short and names a part of the paper. It does not continue the previous sentence.
- Section numbers ("3", "3.2", "III.") help, but a line like "3 match the observed data" is a sentence fragment, not a heading.
- Keep levels consistent: headings with the same numbering depth or the same font style get the same level.
- "Abstract", "Acknowledgments", "References", "Appendix" and similar are headings.

Reply with JSON only, no other text:
{"title": [ids], "authors": [ids], "headings": [{"id": id, "level": 1}]}

Blocks:
"""


def _candidates(pages, body):
    blocks = [b for _, page_blocks in pages for b in page_blocks]
    found = []
    for index, b in enumerate(blocks):
        text, fmt = b["text"].strip(), b["format"]
        if not text or not b["horizontal"] or len(text) > 260 or not re.search(r"[^\W\d_]", text):
            continue  # a bare section number ("3") is shown with the heading after it
        if b["kind"] in ("caption", "table", "code") and not fmt.get("h"):
            continue
        stats = b["stats"]
        marked = fmt.get("h") or fmt.get("role") in ("title", "byline", "affiliation")
        styled = (stats["size"] >= body * 1.08 or stats["bold"] >= .6
                  or (stats["italic"] >= .8 and len(text.split()) <= 14))
        numbered = bool(NUMBERING.match(text)) and len(text.split()) <= 22
        named = bool(SECTION.fullmatch(section_name(text)))
        if not (marked or styled or numbered or named):
            continue
        previous = blocks[index - 1] if index else None
        number = ""
        if previous and re.fullmatch(r"(?:\d+(?:\.\d+)*|[IVXLC]+)\.?", previous["text"].strip()):
            number = previous["text"].strip()
            previous = blocks[index - 2] if index > 1 else None
        following = blocks[index + 1] if index + 1 < len(blocks) else None
        found.append((b, {
            "page": b["page"],
            "size": round(stats["size"] / body, 2) if body else 1,
            "bold": stats["bold"] >= .6,
            "italic": stats["italic"] >= .8,
            "prev_ends_sentence": not previous or previous["kind"] is not None or bool(previous["format"].get("h"))
                                  or bool(ENDS_SENTENCE.search(previous["text"].strip())),
            **({"number_before": number} if number else {}),
            "text": text[:180],
            "next": following["text"].strip()[:80] if following else "",
        }))
        if len(found) >= MAX_CANDIDATES:
            break
    return found


def _parse_reply(reply):
    match = re.search(r"\{.*\}", reply or "", re.S)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def apply_ai_outline(pages, body, complete):
    """Relabel heading candidates using the AI. `complete(prompt)` returns the model's reply text.

    Returns a short description of what happened, for the terminal."""
    found = _candidates(pages, body)
    if not found:
        return "no heading candidates"
    lines = [json.dumps({"id": i, **info}, ensure_ascii=False) for i, (_, info) in enumerate(found)]
    data = _parse_reply(complete(PROMPT + "\n".join(lines)))
    if data is None:
        return "the AI reply wasn't readable JSON; kept the font-based outline"

    def ids(key):
        out = set()
        for x in data.get(key) or []:
            x = x.get("id") if isinstance(x, dict) else x
            if isinstance(x, int) and 0 <= x < len(found):
                out.add(x)
        return out

    titles, authors = ids("title"), ids("authors")
    levels = {}
    for x in data.get("headings") or []:
        if isinstance(x, dict) and isinstance(x.get("id"), int) and 0 <= x["id"] < len(found):
            level = x.get("level")
            levels[x["id"]] = min(3, max(1, level)) if isinstance(level, int) else 1
    if not titles and not levels:
        return "the AI found no headings; kept the font-based outline"

    first_author = min(authors, default=None)
    for i, (b, _) in enumerate(found):
        fmt = b["format"]
        if i in titles:
            fmt.update(role="title", h=1)
            b["kind"] = None
        elif i in authors:
            fmt.pop("h", None)
            fmt["role"] = "byline" if i == first_author else "affiliation"
        elif i in levels:
            if ABSTRACT.fullmatch(section_name(b["text"])):
                fmt.update(role="abstract-heading", h=2)
            else:
                fmt.update(role="heading", h=1 + levels[i])
            b["kind"] = None
        else:
            if fmt.get("h") or fmt.get("role") in ("title", "byline", "affiliation", "heading", "abstract-heading"):
                fmt.pop("h", None)
                fmt.pop("role", None)
                fmt.pop("align", None)
                b["ai_body"] = True  # lets a split-off fragment rejoin its paragraph
    return f"{len(titles)} title block(s), {len(authors)} author block(s), {len(levels)} heading(s)"
