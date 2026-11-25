# backend/utilities/doc_figures.py
"""
Pictures inside uploaded documents: charts, diagrams, photos, scanned pages.

Read once, when a document is added: each PDF page holding a figure is
rendered and the model describes it, and the description joins that page's
text ("[Figure on page 3, as read by the model] ..."), so document search
finds it and answers can cite the page. A scanned page (a picture of text) is
transcribed. Pictures inside Word files are described the same way.

When a description isn't enough for a question, the model can look at the
page itself with the look_at_pages tool (PAGE_TOOL): the original PDF is kept
beside the document's index (RagStore.keep_file), and the pages it asks for
are rendered and shown to it — energy spent only when it's needed.

Both run inside the uploader's metered prompt, so the energy is charged to
them, and the tokens are added to the GPT-4o comparison (cloud_estimate.py).
"""

from __future__ import annotations

import base64
import io
import logging
import os
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

import ollama
import pymupdf

from utilities.main_model import KEEP_ALIVE

logger = logging.getLogger(__name__)

# At most this many figure pages (or Word pictures) are described per
# document, each about 10-15 s and 100-150 mWh on qwen3.8:27b; the rest are
# noted, and can still be looked at with the tool
MAX_FIGURE_PAGES = int(os.environ.get("UNESS_MAX_FIGURE_PAGES", "10"))
MAX_LOOK_PAGES = 3          # pages per look_at_pages call

# Longest side of a rendered page, px. Reading the picture is most of the
# cost (about 95 tokens/s): 1024 px is ~820 tokens and still reads small
# labels; looking again, for detail, gets more
DESCRIBE_MAX_SIDE = 1024
LOOK_MAX_SIDE = 1280

# What counts as a figure on a PDF page
_MIN_IMAGE_SHARE = 0.03     # smaller pictures are logos and icons
_SCANNED_SHARE = 0.5        # a picture this big and
_SCANNED_TEXT_CHARS = 80    # less text than this = a scanned page
# A chart or diagram drawn as vector shapes: at least this many shapes,
# together covering at least this share of the page. Thin rules (table
# lines, fraction bars, underlines) and shaded table rows aren't shapes:
# counting every path made table and equation pages "figures", and they
# took 10-15 s each to describe, while a plain bar chart was missed.
_MIN_SHAPES = 3
_MIN_SHAPE_SHARE = 0.015
_RULE_PT = 1.5              # thinner than this is a line, not a shape
_BAND_HEIGHT_PT = 30        # a wide band this short is a shaded row

Figures = Dict[int, Tuple[str, str]]  # page or picture number -> (kind, description)

_FIGURE_PROMPT = (
    "This is page {page} of {name}. Describe each chart, diagram, photo or other figure on it "
    "for someone who can't see it: what it shows, its title, axis labels and legend, the values "
    "you can read, and its main point. Skip the page's ordinary text. If the page has no figure, "
    "reply only NONE."
)
_SCAN_PROMPT = (
    "This is page {page} of {name}, a scanned page. Transcribe its text, then describe any "
    "chart, diagram or photo on it."
)
_PICTURE_PROMPT = (
    "This is picture {page} in {name}. Describe it for someone who can't see it: what it shows, "
    "any labels or text in it, the values you can read, and its main point."
)


def _is_none(text: str) -> bool:
    return not text or text.strip().strip(".").upper() == "NONE"


def _describe(model: str, prompt: str, image_b64: str, tokens: Dict[str, int], limit: int) -> str:
    r = ollama.chat(
        model=model,
        keep_alive=KEEP_ALIVE,
        think=False,
        messages=[{"role": "user", "content": prompt, "images": [image_b64]}],
        options={"temperature": 0.2, "num_predict": limit},
    )
    # One stateless call each: the whole prompt, picture included, is new input
    tokens["input"] += r.prompt_eval_count or 0
    tokens["output"] += r.eval_count or 0
    return (r.message.content or "").strip()


# -- PDF pages --------------------------------------------------------------------

def _drawn_figure(page: "pymupdf.Page") -> bool:
    """Whether the page has a chart or diagram drawn as vector shapes."""
    width, height = page.rect.width, page.rect.height
    area = width * height or 1
    shapes, covered = 0, 0.0
    for d in page.get_drawings():
        r = d["rect"]
        if min(r.width, r.height) < _RULE_PT:
            continue  # a rule: table line, fraction bar, underline, axis
        if r.width > 0.4 * width and r.height < _BAND_HEIGHT_PT:
            continue  # a shaded table row or heading band
        if r.width * r.height > 0.5 * area:
            continue  # a page frame or background
        shapes += 1
        covered += r.width * r.height
    return shapes >= _MIN_SHAPES and covered >= _MIN_SHAPE_SHARE * area


def _page_kind(page: "pymupdf.Page") -> Optional[str]:
    """'scanned', 'figure', or None for a page of plain text (tables and
    equations included: their text is already read)."""
    area = page.rect.width * page.rect.height or 1
    shares = [(x1 - x0) * (y1 - y0) / area for x0, y0, x1, y1 in (i["bbox"] for i in page.get_image_info())]
    largest = max(shares, default=0)
    if largest >= _SCANNED_SHARE and len(page.get_text().strip()) < _SCANNED_TEXT_CHARS:
        return "scanned"
    if largest >= _MIN_IMAGE_SHARE:
        return "figure"
    try:
        return "figure" if _drawn_figure(page) else None
    except Exception:
        return None


def render_page(doc: "pymupdf.Document", page_num: int, max_side: int) -> str:
    """A page as base64 PNG, its longest side max_side pixels."""
    page = doc[page_num - 1]
    zoom = min(max_side / max(page.rect.width, page.rect.height), 3.0)
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
    return base64.b64encode(pix.tobytes("png")).decode("ascii")


def _describe_pdf(path: str, name: str, model: str, tokens: Dict[str, int]) -> Iterator[Tuple[str, object]]:
    figures: Figures = {}
    with pymupdf.open(path) as doc:
        pages = [(i + 1, kind) for i, page in enumerate(doc) if (kind := _page_kind(page))]
        # Counts only, never the document's name or content
        logger.info("Figure pages: %d of %d (describing %d)", len(pages), doc.page_count,
                    min(len(pages), MAX_FIGURE_PAGES))
        for page_num, _ in pages[MAX_FIGURE_PAGES:]:
            figures[page_num] = ("unread", "")
        pages = pages[:MAX_FIGURE_PAGES]
        for n, (page_num, kind) in enumerate(pages, 1):
            yield "status", f"Reading figures in {name}: page {page_num} ({n} of {len(pages)})"
            scanned = kind == "scanned"
            prompt = (_SCAN_PROMPT if scanned else _FIGURE_PROMPT).format(page=page_num, name=name)
            image = render_page(doc, page_num, DESCRIBE_MAX_SIDE)
            text = _describe(model, prompt, image, tokens, 1200 if scanned else 700)
            if not _is_none(text):
                figures[page_num] = (kind, text)
    yield "figures", figures


# -- Word pictures ------------------------------------------------------------------

def _docx_pictures(path: str) -> List[str]:
    """The pictures in a .docx as base64 PNG, skipping tiny ones and formats
    the model can't read (EMF/WMF drawings)."""
    import docx
    from PIL import Image

    out: List[str] = []
    for rel in docx.Document(path).part.rels.values():
        if "image" not in rel.reltype or rel.is_external:
            continue
        try:
            img = Image.open(io.BytesIO(rel.target_part.blob))
            if min(img.size) < 64:
                continue
            buf = io.BytesIO()
            img.convert("RGB").save(buf, "PNG")
            out.append(base64.b64encode(buf.getvalue()).decode("ascii"))
        except Exception:
            continue
    return out


def _describe_docx(path: str, name: str, model: str, tokens: Dict[str, int]) -> Iterator[Tuple[str, object]]:
    figures: Figures = {}
    pictures = _docx_pictures(path)[:MAX_FIGURE_PAGES]
    for n, picture in enumerate(pictures, 1):
        yield "status", f"Reading pictures in {name}: {n} of {len(pictures)}"
        text = _describe(model, _PICTURE_PROMPT.format(page=n, name=name), picture, tokens, 700)
        if not _is_none(text):
            figures[n] = ("picture", text)
    yield "figures", figures


def describe(path: str, name: str, model: str, tokens: Dict[str, int]) -> Iterator[Tuple[str, object]]:
    """Yields ("status", text) while it works, then ("figures", {number: (kind, text)})
    once — empty for other file types, or if reading the pictures failed."""
    suffix = Path(path).suffix.lower()
    try:
        if suffix == ".pdf":
            yield from _describe_pdf(path, name, model, tokens)
            return
        if suffix == ".docx":
            yield from _describe_docx(path, name, model, tokens)
            return
    except Exception as e:
        # The document's text is still indexed; only the pictures are missed
        logger.warning("Could not read the figures in %s: %s", name, e)
    yield "figures", {}


# -- Looking at pages again -----------------------------------------------------------

PAGE_TOOL = {
    "type": "function",
    "function": {
        "name": "look_at_pages",
        "description": (
            "Look at pages of an uploaded PDF as images. Use it when a question needs detail "
            "from a figure, table or scanned page that the excerpts don't give: an exact value, "
            "a label, a part the description doesn't mention."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "document": {"type": "string", "description": "The PDF's file name, as in the excerpts"},
                "pages": {"type": "array", "items": {"type": "integer"},
                          "description": f"Page numbers, at most {MAX_LOOK_PAGES}"},
            },
            "required": ["document", "pages"],
        },
    },
}

# Only for pictures: looking at a page costs about 1,300 tokens of picture
# reading (~15 s). Asked to "look when the excerpts lack detail", the model
# also used it to hunt for text the excerpts didn't include, which took a
# follow-up question from ~25 s to 3 minutes.
PAGE_TOOL_RULE = (
    "Excerpts may include descriptions of figures and scanned pages, marked [Figure on page N, "
    "as read by the model]. They are summaries. When a question is about a figure or scanned "
    "page and needs detail its description doesn't give, call look_at_pages with the document's "
    f"name and up to {MAX_LOOK_PAGES} page numbers to see the pages themselves. Don't use it to "
    "look for text the excerpts don't include: the excerpts are already the best matches from "
    "the documents' text."
)


def look_at_pages(store, args: dict) -> Tuple[str, List[str], str]:
    """Run a look_at_pages call against an engine's RagStore. Returns the tool
    message's text, the page images, and a status line for the person."""
    wanted = str(args.get("document", "")).strip()
    kept = store.kept_files()
    name = next((n for n in kept if n == wanted), None) \
        or next((n for n in kept if n.lower() == wanted.lower()), None) \
        or (kept[0] if len(kept) == 1 else None)
    if name is None:
        return f"No PDF named {wanted!r}. Available: {', '.join(kept) or 'none'}.", [], "Looking for a page…"

    try:
        pages = [int(p) for p in (args.get("pages") or [])]
    except (TypeError, ValueError):
        pages = []
    with pymupdf.open(store.file_path(name)) as doc:
        pages = [p for p in dict.fromkeys(pages) if 1 <= p <= doc.page_count][:MAX_LOOK_PAGES]
        if not pages:
            return f"{name} has pages 1 to {doc.page_count}; ask for pages in that range.", [], "Looking for a page…"
        images = [render_page(doc, p, LOOK_MAX_SIDE) for p in pages]
    logger.info("look_at_pages: %d page(s)", len(pages))
    listed = ", ".join(str(p) for p in pages)
    word = "page" if len(pages) == 1 else "pages"
    return (
        f"{word.capitalize()} {listed} of {name} are attached as images, in that order.",
        images,
        f"Looking at {word} {listed} of {name}",
    )
