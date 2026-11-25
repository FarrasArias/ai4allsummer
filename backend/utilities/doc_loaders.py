# backend/utilities/doc_loaders.py
"""
Shared document text extraction for the chat and web modes.

Extracts the text. Figures are read separately, once, by doc_figures.py: pass
its descriptions as `figures` and they're added to the text of the page (or,
for Word files, the end of the document) they belong to. Pictures that weren't
read get a short note instead, so the model knows they're there.

The unit of output is a segment: (page_number | None, text). PDFs produce one
segment per page so retrieval excerpts can cite page numbers; other formats
produce a single segment with page None.

Text comes out as paragraphs separated by blank lines, and section headings
as their own "## Heading" paragraph, which rag_store uses to split documents
by section and to label each passage with its section.

PDFs are read with PyMuPDF (it reads the figures too, doc_figures.py). The
earlier reader, PyPDF2, is unmaintained and turned some journals' PDFs into
gibberish: every answer in a PLOS Medicine trial paper was lost (eval/).
Per page it keeps paragraphs, finds headings by their bold or larger font,
drops the running header and footer repeated on most pages, and leaves out
the reference list, which otherwise matches almost any question.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import docx
import pandas as pd
import pymupdf

logger = logging.getLogger(__name__)

Segment = Tuple[Optional[int], str]
Figures = Dict[int, Tuple[str, str]]  # page or picture number -> (kind, description)

_LABELS = {"figure": "Figure on page {n}", "scanned": "Scanned page {n}", "picture": "Picture {n}"}


def _figure_text(number: int, kind: str, description: str) -> str:
    label = _LABELS.get(kind, _LABELS["figure"]).format(n=number)
    return f"\n\n[{label}, as read by the model]\n{description}"


# Headings after which a document's text is its reference list, and those
# that end it again
_REFS_RE = re.compile(r"^(\d+\.?\s*)?(references?|bibliography|literature cited|works cited|reference list)\s*:?$", re.I)
_AFTER_REFS_RE = re.compile(r"^(\d+\.?\s*)?(appendix|appendices|supplementary|supplemental|supporting information)\b", re.I)
_CAPTION_RE = re.compile(r"^(table|fig\.?|figure)\s*\d", re.I)


def _block_text(block: dict) -> str:
    """A block's lines as one paragraph, words hyphenated across lines joined."""
    out = ""
    for line in block["lines"]:
        text = re.sub(r"\s+", " ", "".join(s["text"] for s in line["spans"])).strip()
        if not text:
            continue
        if out.endswith("-") and text[:1].islower():
            out = out[:-1] + text          # "classifica-" + "tion"
        else:
            out = f"{out} {text}" if out else text
    return out


def _horizontal(block: dict) -> bool:
    return all(abs(line.get("dir", (1, 0))[1]) < 0.1 for line in block.get("lines", []))


def _is_heading(block: dict, text: str, body_size: float) -> bool:
    if len(text) > 100 or len(block["lines"]) > 2 or not re.search(r"[A-Za-z]{2}", text):
        return False
    if _CAPTION_RE.match(text) or (text.endswith(".") and not re.match(r"^\d+(\.\d+)*\.$", text.split(" ")[0])):
        return False
    # A table's header row is bold too: "Aspirin (n = 194)", "p-value"
    first_letter = next((c for c in text if c.isalpha()), "")
    if re.search(r"[=<>±%]", text) or not first_letter.isupper():
        return False
    # Fragments of a table or a formula: "CI)", "(n"
    if text.count("(") != text.count(")") or sum(c.isalpha() for c in text) < 4:
        return False
    spans = [s for line in block["lines"] for s in line["spans"] if s["text"].strip()]
    chars = sum(len(s["text"]) for s in spans) or 1
    bold = sum(len(s["text"]) for s in spans if s["flags"] & 16 or "bold" in s["font"].lower()) / chars
    size = max((s["size"] for s in spans), default=0)
    letters = [c for c in text if c.isalpha()]
    caps = len(letters) >= 4 and all(c.isupper() for c in letters)
    return bold >= 0.6 or size >= body_size * 1.15 or caps


def load_pdf_segments(pdf_path: str, figures: Optional[Figures] = None) -> List[Segment]:
    """Extract per-page text from a PDF, with the descriptions of its figures."""
    figures = figures or {}
    segments: List[Segment] = []
    with pymupdf.open(pdf_path) as doc:
        pages = [page.get_text("dict") for page in doc]
        # Sideways text (arXiv's stamp in the margin) isn't part of the paper
        blocks_by_page = [
            [(b, _block_text(b)) for b in p["blocks"] if b.get("type") == 0 and _horizontal(b)] for p in pages
        ]
        # The body text's size: the one most characters are set in
        sizes = Counter()
        for blocks in blocks_by_page:
            for b, _ in blocks:
                for line in b["lines"]:
                    for s in line["spans"]:
                        sizes[round(s["size"], 1)] += len(s["text"])
        body_size = sizes.most_common(1)[0][0] if sizes else 10.0
        # Running headers and footers: short lines on most pages, page numbers aside
        key = lambda t: re.sub(r"\d+", "#", t.lower())
        seen = Counter(k for blocks in blocks_by_page for k in {key(t) for _, t in blocks if len(t) < 150})
        repeated = {k for k, n in seen.items() if len(pages) >= 3 and n >= max(3, len(pages) * 0.5)}

        in_refs = False
        for page_num, (page, blocks) in enumerate(zip(doc, blocks_by_page), start=1):
            paras: List[str] = []
            for block, text in blocks:
                if not text or key(text) in repeated or re.fullmatch(r"[\d\s/|.,-]+", text):
                    continue
                if _is_heading(block, text, body_size):
                    if _REFS_RE.match(text):
                        in_refs = True
                        continue
                    if in_refs and _AFTER_REFS_RE.match(text):
                        in_refs = False
                    if not in_refs:
                        paras.append(f"## {text}")
                    continue
                if not in_refs:
                    paras.append(text)
            page_text = "\n\n".join(paras)

            kind, description = figures.get(page_num, (None, ""))
            if kind == "unread":
                # Past doc_figures.MAX_FIGURE_PAGES: there, but not described
                page_text += f"\n\n[Note: page {page_num} has a figure that wasn't read; it can be looked at.]"
            elif kind:
                page_text += _figure_text(page_num, kind, description)
            else:
                try:
                    image_count = len(page.get_images())
                except Exception:
                    image_count = 0
                if image_count and not in_refs:
                    page_text += f"\n\n[Note: page {page_num} contains {image_count} picture(s) that weren't read.]"

            if page_text.strip():
                segments.append((page_num, page_text))
    return segments


def pdf_title(pdf_path: str) -> Optional[str]:
    """The paper's title: from the file's properties when they hold a real
    one (not "PLME0208_696-701.indd" or "OP-CBIO190693 1..7"), else the
    largest text on the first page."""
    try:
        with pymupdf.open(pdf_path) as doc:
            meta = (doc.metadata or {}).get("title", "").strip()
            if len(meta.split()) >= 3 and not re.search(r"\.(indd|docx?|tex|pdf)\b|\d\.\.\d", meta, re.I):
                return meta[:200]
            if not doc.page_count:
                return None
            lines = []
            for b in doc[0].get_text("dict")["blocks"]:
                if not _horizontal(b):
                    continue
                for line in b.get("lines", []):
                    text = "".join(s["text"] for s in line["spans"]).strip()
                    size = max((s["size"] for s in line["spans"]), default=0)
                    if len(text) > 3:
                        lines.append((size, text))
            if not lines:
                return None
            top = max(size for size, _ in lines)
            title = " ".join(t for size, t in lines if size >= top - 0.5)
            return re.sub(r"\s+", " ", title)[:200] or None
    except Exception:
        return None


def _docx_table(table) -> str:
    """A Word table as Markdown rows, so its cells stay together and in order."""
    rows = []
    for row in table.rows:
        cells = [re.sub(r"\s+", " ", c.text).strip().replace("|", "/") for c in row.cells]
        # Merged cells repeat their text in python-docx: keep one copy
        dedup = [c for i, c in enumerate(cells) if i == 0 or c != cells[i - 1]]
        rows.append("| " + " | ".join(dedup) + " |")
    if len(rows) > 1:
        rows.insert(1, "|" + " --- |" * rows[0].count(" | ") + " --- |")
    return "\n".join(rows)


def load_docx_text(docx_path: str, figures: Optional[Figures] = None) -> str:
    """Extract text from a DOCX file, tables included and headings marked,
    with the descriptions of its pictures."""
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    doc = docx.Document(docx_path)
    parts: List[str] = []
    # In document order: doc.paragraphs alone skips every table
    for child in doc.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            para = Paragraph(child, doc)
            text = para.text.strip()
            if not text:
                continue
            style = (para.style.name if para.style is not None else "") or ""
            parts.append(f"## {text}" if style.startswith(("Heading", "Title")) and len(text) <= 150 else text)
        elif tag == "tbl":
            table = _docx_table(Table(child, doc))
            if table.strip():
                parts.append(table)
    text = "\n\n".join(parts)
    if figures:
        for number, (kind, description) in sorted(figures.items()):
            text += _figure_text(number, kind, description)
    else:
        try:
            image_count = len(doc.inline_shapes)
        except Exception:
            image_count = 0
        if image_count:
            text += f"\n\n[Note: this document contains {image_count} picture(s) that weren't read.]"
    return text


def load_txt_text(txt_path: str) -> str:
    """Load a text file with basic encoding fallback."""
    encodings = ["utf-8", "latin-1", "cp1252", "iso-8859-1"]
    for enc in encodings:
        try:
            with open(txt_path, "r", encoding=enc) as f:
                return f.read()
        except UnicodeDecodeError:
            continue
    raise ValueError(f"Could not decode {txt_path} with any common encoding")


# A CSV's rows go in groups this size, each with the column names, so every
# row can be found; past CSV_MAX_ROWS the rest are summarized only
CSV_ROWS_PER_GROUP = 20
CSV_MAX_ROWS = 2000


def load_csv_text(csv_path: str) -> str:
    """A CSV as a summary (its size, columns and statistics) followed by its
    rows in groups of CSV_ROWS_PER_GROUP, each group with the column names.
    Only the first 20 rows used to be searchable."""
    df = pd.read_csv(csv_path)

    summary = "## Summary\n\n"
    summary += f"Rows: {len(df)}, Columns: {len(df.columns)}\n"
    summary += f"Column names: {', '.join(map(str, df.columns))}\n\n"
    summary += f"Data types:\n{df.dtypes.to_string()}\n\n"
    try:
        summary += f"Basic statistics:\n{df.describe().to_string()}"
    except ValueError:
        pass
    parts = [summary, "## Rows"]
    shown = df.head(CSV_MAX_ROWS)
    for start in range(0, len(shown), CSV_ROWS_PER_GROUP):
        group = shown.iloc[start:start + CSV_ROWS_PER_GROUP]
        parts.append(f"Rows {start + 1}-{start + len(group)}:\n{group.to_string()}")
    if len(df) > CSV_MAX_ROWS:
        parts.append(f"[Note: only the first {CSV_MAX_ROWS} of {len(df)} rows are searchable; the summary covers all.]")
    return "\n\n".join(parts)


def extract_document(file_path: str, figures: Optional[Figures] = None) -> List[Segment]:
    """
    Extract a document into segments by file type.

    Supports .pdf (per-page segments), .docx, .txt, .md/.markdown, .csv
    (single segment). `figures` are doc_figures.describe()'s descriptions.
    Raises ValueError for unsupported types.
    """
    path = Path(file_path)
    suffix = path.suffix.lower()

    if suffix == ".pdf":
        return load_pdf_segments(str(path), figures)
    if suffix == ".docx":
        return [(None, load_docx_text(str(path), figures))]
    if suffix == ".doc":
        raise ValueError(f"{path.name} is an old Word file (.doc), which can't be read. "
                         "Save it as .docx or PDF and attach it again.")
    # Markdown is plain text — same loader. Conduct logs are .md, and the
    # knowledge layer indexes them like any other source document.
    if suffix in (".txt", ".md", ".markdown"):
        return [(None, load_txt_text(str(path)))]
    if suffix == ".csv":
        return [(None, load_csv_text(str(path)))]
    raise ValueError(f"Unsupported file type: {suffix}")


def document_title(file_path: str) -> Optional[str]:
    """A document's title, for labelling its passages: a PDF's real title,
    or a Word file's title property or first heading. None if there's none."""
    path = Path(file_path)
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return pdf_title(str(path))
    if suffix == ".docx":
        try:
            doc = docx.Document(str(path))
            if (doc.core_properties.title or "").strip():
                return doc.core_properties.title.strip()[:200]
            for para in doc.paragraphs[:30]:
                style = (para.style.name if para.style is not None else "") or ""
                if style.startswith(("Title", "Heading")) and para.text.strip():
                    return para.text.strip()[:200]
        except Exception:
            return None
    return None


def segments_to_text(segments: List[Segment]) -> str:
    """Join segments into one string with page markers (legacy full-text form)."""
    parts: List[str] = []
    for page, text in segments:
        if page is not None:
            parts.append(f"\n--- Page {page} ---\n{text}")
        else:
            parts.append(text)
    return "".join(parts)
