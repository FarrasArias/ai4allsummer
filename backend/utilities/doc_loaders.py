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
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import PyPDF2
import docx
import pandas as pd

logger = logging.getLogger(__name__)

Segment = Tuple[Optional[int], str]
Figures = Dict[int, Tuple[str, str]]  # page or picture number -> (kind, description)

_LABELS = {"figure": "Figure on page {n}", "scanned": "Scanned page {n}", "picture": "Picture {n}"}


def _figure_text(number: int, kind: str, description: str) -> str:
    label = _LABELS.get(kind, _LABELS["figure"]).format(n=number)
    return f"\n\n[{label}, as read by the model]\n{description}"


def load_pdf_segments(pdf_path: str, figures: Optional[Figures] = None) -> List[Segment]:
    """Extract per-page text from a PDF, with the descriptions of its figures."""
    figures = figures or {}
    segments: List[Segment] = []
    with open(pdf_path, "rb") as file:
        reader = PyPDF2.PdfReader(file)
        for page_num, page in enumerate(reader.pages, start=1):
            page_text = page.extract_text() or ""

            kind, description = figures.get(page_num, (None, ""))
            if kind == "unread":
                # Past doc_figures.MAX_FIGURE_PAGES: there, but not described
                page_text += f"\n[Note: page {page_num} has a figure that wasn't read; it can be looked at.]"
            elif kind:
                page_text += _figure_text(page_num, kind, description)
            else:
                try:
                    image_count = len(page.images)
                except Exception:
                    image_count = 0
                if image_count:
                    page_text += f"\n[Note: page {page_num} contains {image_count} picture(s) that weren't read.]"

            if page_text.strip():
                segments.append((page_num, page_text))
    return segments


def load_docx_text(docx_path: str, figures: Optional[Figures] = None) -> str:
    """Extract text from a DOCX file, with the descriptions of its pictures."""
    doc = docx.Document(docx_path)
    text = "\n\n".join(
        paragraph.text for paragraph in doc.paragraphs if paragraph.text
    )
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


def load_csv_text(csv_path: str) -> str:
    """Summarize a CSV file as readable text instead of dumping the whole thing."""
    df = pd.read_csv(csv_path)

    text = "CSV File Summary:\n"
    text += f"Rows: {len(df)}, Columns: {len(df.columns)}\n"
    text += f"Column Names: {', '.join(df.columns)}\n\n"
    text += "First 20 rows:\n"
    text += f"{df.head(20).to_string()}\n\n"
    text += "Data Types:\n"
    text += f"{df.dtypes.to_string()}\n\n"
    text += "Basic Statistics:\n"
    text += f"{df.describe().to_string()}"
    return text


def extract_document(file_path: str, figures: Optional[Figures] = None) -> List[Segment]:
    """
    Extract a document into segments by file type.

    Supports .pdf (per-page segments), .docx/.doc, .txt, .md/.markdown, .csv
    (single segment). `figures` are doc_figures.describe()'s descriptions.
    Raises ValueError for unsupported types.
    """
    path = Path(file_path)
    suffix = path.suffix.lower()

    if suffix == ".pdf":
        return load_pdf_segments(str(path), figures)
    if suffix in (".docx", ".doc"):
        return [(None, load_docx_text(str(path), figures))]
    # Markdown is plain text — same loader. Conduct logs are .md, and the
    # knowledge layer indexes them like any other source document.
    if suffix in (".txt", ".md", ".markdown"):
        return [(None, load_txt_text(str(path)))]
    if suffix == ".csv":
        return [(None, load_csv_text(str(path)))]
    raise ValueError(f"Unsupported file type: {suffix}")


def segments_to_text(segments: List[Segment]) -> str:
    """Join segments into one string with page markers (legacy full-text form)."""
    parts: List[str] = []
    for page, text in segments:
        if page is not None:
            parts.append(f"\n--- Page {page} ---\n{text}")
        else:
            parts.append(text)
    return "".join(parts)
