# backend/utilities/rag_store.py
"""
Document search for Chat and Web: the passages of the user's documents that
best answer a question, with where each came from.

Indexing a document (add_document):
- It arrives as segments, one per PDF page, with section headings marked
  "## Heading" (doc_loaders.py). It's split into passages of up to
  CHUNK_CHARS at paragraph boundaries; a new section starts a new passage,
  and each passage remembers its page and section.
- Each passage is embedded with its label (document title > section, page)
  in front, and with the embedding model's document prefix: nomic-embed-text
  expects "search_document: " and "search_query: ", and finds noticeably
  less without them.
- A keyword index (BM25) is kept from the same passages, in memory.

Searching (search):
- Meaning: the question's embedding against every passage (cosine).
- Words: BM25, which finds exact terms (drug names, gene symbols,
  abbreviations, numbers) that embeddings blur.
- For a follow-up, the question before it, embedded with this one, at half
  weight: "what about its MRR?" means little alone.
- The rankings are merged by reciprocal rank fusion (each passage scores
  sum(weight / (RRF_K + rank))), and the top TOP_K are returned, numbered,
  so answers can cite them as [1], [2].

eval/rag_eval.py measures all this on six open papers. Each setting below is
a module constant it can change (--opt NAME=VALUE).

Stores persist per mode and model (meta.json + matrix.npy). A store made by
an earlier version, or with another embedding model, is re-embedded from its
saved passages when it's opened, instead of being thrown away.

No vector database and no framework: for the documents one person has, a
numpy matrix and a dictionary are simpler and fast enough (milliseconds).
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import shutil
import unicodedata
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
import ollama

logger = logging.getLogger(__name__)

Segment = Tuple[Optional[int], str]  # (pdf page number or None, text)


def _default_embed_model() -> str:
    env = os.environ.get("OLLAMA_EMBED_MODEL")
    if env:
        return env
    try:
        with open(os.path.join("configs", "models.json"), "r", encoding="utf-8") as f:
            cfg = json.load(f)
        model = cfg.get("embedding", {}).get("default")
        if model:
            return model
    except (OSError, json.JSONDecodeError):
        pass
    return "nomic-embed-text"


EMBED_MODEL = _default_embed_model()

# ── Settings (eval/rag_eval.py --opt NAME=VALUE tries others) ──

CHUNK_CHARS = 1500      # ~375 tokens per passage
CHUNK_OVERLAP = 200     # only when one paragraph is split
TOP_K = 6               # passages given to the model (eval: 5 → 6 took recall 95% → 98%)
CANDIDATES = 30         # from each ranking, before merging
RRF_K = 60              # the usual reciprocal rank fusion constant
HYBRID = True           # add keyword (BM25) search to meaning search
PREV_WEIGHT = 0.5       # the follow-up ranking's weight; 0 turns it off
PREFIXES = True         # the embedding model's document / query prefixes
LABELS = True           # embed each passage with its title, section and page

# Document and query prefixes, by embedding model name. Models not listed get
# none. Qwen3-Embedding takes an instruction on the query only.
_PREFIXES: Dict[str, Tuple[str, str]] = {
    "nomic-embed-text": ("search_document: ", "search_query: "),
    "qwen3-embedding": ("", "Instruct: Given a question, retrieve passages from the user's documents that answer it\nQuery: "),
    "mxbai-embed-large": ("", "Represent this sentence for searching relevant passages: "),
    "snowflake-arctic-embed": ("", "Represent this sentence for searching relevant passages: "),
}

# Bumped when what's embedded changes, so older stores are re-embedded
INDEX_VERSION = 2

_EMBED_BATCH = 64


def _prefixes(model: str) -> Tuple[str, str]:
    if not PREFIXES:
        return "", ""
    for name, pair in _PREFIXES.items():
        if model.startswith(name):
            return pair
    return "", ""


# ── splitting into passages ──

_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9(\[])")


def _split_long(para: str, max_chars: int, overlap: int) -> List[str]:
    """A paragraph over max_chars, as pieces ending at sentence ends where
    possible; a single sentence that's still too long is cut, overlapping."""
    pieces: List[str] = []
    current = ""
    for sentence in _SENTENCE_END.split(para):
        if len(sentence) > max_chars:
            if current:
                pieces.append(current)
                current = ""
            start = 0
            while start < len(sentence):
                pieces.append(sentence[start:start + max_chars])
                start += max_chars - overlap
        elif len(current) + len(sentence) + 1 > max_chars:
            pieces.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}" if current else sentence
    if current:
        pieces.append(current)
    return [p.strip() for p in pieces if p.strip()]


def chunk_segments(
    segments: Sequence[Segment], max_chars: Optional[int] = None, overlap: Optional[int] = None,
) -> List[Tuple[Optional[int], Optional[str], str]]:
    """Segments → passages (page, section, text). Paragraphs stay whole and
    together up to max_chars; a "## Heading" paragraph starts a new passage
    and names the section of what follows, across pages."""
    max_chars = max_chars or CHUNK_CHARS
    overlap = CHUNK_OVERLAP if overlap is None else overlap
    out: List[Tuple[Optional[int], Optional[str], str]] = []
    section: Optional[str] = None
    for page, text in segments:
        current: List[str] = []
        size = 0

        def flush():
            nonlocal current, size
            # A heading with nothing after it on this page isn't a passage:
            # it still names the section of the next one
            if current and not all(p.startswith("## ") for p in current):
                out.append((page, section, "\n\n".join(current)))
            current, size = [], 0

        for para in (p.strip() for p in text.split("\n\n")):
            if not para:
                continue
            if para.startswith("## "):
                flush()
                section = para[3:].strip() or section
                current, size = [para], len(para)
                continue
            if len(para) > max_chars:
                flush()
                for piece in _split_long(para, max_chars, overlap):
                    out.append((page, section, piece))
                continue
            if size + len(para) + 2 > max_chars:
                flush()
            current.append(para)
            size += len(para) + 2
        flush()
    return out


def chunk_text(text: str, max_chars: int = CHUNK_CHARS, overlap: int = CHUNK_OVERLAP) -> List[str]:
    """Plain text → passage texts (kept for callers outside this module)."""
    return [t for _, _, t in chunk_segments([(None, text)], max_chars, overlap)]


# ── keyword search ──

_STOPWORDS = frozenset(
    "a an and are as at be been but by can could did do does for from had has have how i if in into is it its "
    "may me might my no not of on or our should so than that the their them then there these they this those "
    "to us was we were what when where which while who whom why will with would you your about also any".split()
)
_TOKEN = re.compile(r"[a-z0-9]+(?:[.\-/'][a-z0-9]+)*")


def _tokens(text: str) -> List[str]:
    """Words for keyword search, lowercased. Compounds are kept whole and in
    parts: "covid-19" → covid-19, covid, 19; "0.83" → 0.83, 0, 83."""
    out: List[str] = []
    for tok in _TOKEN.findall(unicodedata.normalize("NFKC", text).lower()):
        if tok in _STOPWORDS:
            continue
        out.append(tok)
        if any(c in tok for c in ".-/'"):
            out.extend(p for p in re.split(r"[.\-/']", tok) if p and p not in _STOPWORDS)
    return out


class _BM25:
    """Okapi BM25 over the passages (k1 = 1.5, b = 0.75)."""

    def __init__(self, docs: Sequence[Sequence[str]], k1: float = 1.5, b: float = 0.75):
        self.n = len(docs)
        self.k1, self.b = k1, b
        self.lengths = np.array([len(d) for d in docs], dtype=np.float32)
        self.avg = float(self.lengths.mean()) if self.n else 0.0
        self.postings: Dict[str, Dict[int, int]] = defaultdict(dict)
        for i, doc in enumerate(docs):
            for tok in doc:
                self.postings[tok][i] = self.postings[tok].get(i, 0) + 1

    def scores(self, query: Sequence[str]) -> np.ndarray:
        out = np.zeros(self.n, dtype=np.float32)
        if not self.n:
            return out
        norm = self.k1 * (1 - self.b + self.b * self.lengths / (self.avg or 1))
        for tok in set(query):
            hits = self.postings.get(tok)
            if not hits:
                continue
            idf = math.log(1 + (self.n - len(hits) + 0.5) / (len(hits) + 0.5))
            idx = np.fromiter(hits.keys(), dtype=np.int64)
            tf = np.fromiter(hits.values(), dtype=np.float32)
            out[idx] += idf * tf * (self.k1 + 1) / (tf + norm[idx])
        return out


# ── embeddings ──

def _embed_batch(texts: List[str]) -> List[List[float]]:
    """Embed texts via Ollama, in batches."""
    out: List[List[float]] = []
    for start in range(0, len(texts), _EMBED_BATCH):
        resp = ollama.embed(model=EMBED_MODEL, input=list(texts[start:start + _EMBED_BATCH]))
        embs = resp.get("embeddings") if isinstance(resp, dict) else getattr(resp, "embeddings", None)
        if not embs:
            raise RuntimeError("the embedding model returned nothing")
        out.extend([float(x) for x in e] for e in embs)
    return out


def _normalized(vectors: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return (vectors / norms).astype(np.float32)


def label(source: str, title: Optional[str], page: Optional[int], section: Optional[str]) -> str:
    """Where a passage is: "Title > Section (page 3)"."""
    where = title or source
    if section and section != title:
        where += f" > {section}"
    if page is not None:
        where += f" (page {page})"
    return where


def _top(scores: np.ndarray, n: int, positive_only: bool = False) -> List[int]:
    order = np.argsort(-scores)[:n]
    return [int(i) for i in order if not positive_only or scores[i] > 0]


class RagStore:
    """The documents of one engine (per person, mode and model).

    Pass persist_dir to survive restarts: passages and metadata go to
    meta.json, embeddings to matrix.npy. migrate=False opens an old store
    without re-embedding it (for just listing its documents)."""

    def __init__(self, persist_dir: Optional[Union[str, Path]] = None, migrate: bool = True):
        self._chunks: List[str] = []
        self._sources: List[str] = []                  # document name per passage
        self._pages: List[Optional[int]] = []          # pdf page per passage
        self._sections: List[Optional[str]] = []       # section heading per passage
        self._titles: Dict[str, str] = {}              # document name -> title
        self._matrix: Optional[np.ndarray] = None      # (n, d), rows L2-normalized
        self._scheme = INDEX_VERSION                   # how the vectors were made
        self._bm25: Optional[_BM25] = None             # rebuilt when passages change
        self._available: Optional[bool] = None         # lazily checked once
        self._persist_dir = Path(persist_dir) if persist_dir else None
        if self._persist_dir:
            self._load_from_disk(migrate)

    # ── availability ──
    def is_available(self) -> bool:
        """True if the embedding model is installed in Ollama (checked once)."""
        if self._available is None:
            try:
                ollama.show(EMBED_MODEL)
                self._available = True
            except Exception:
                self._available = False
                logger.warning(
                    "Embedding model '%s' not found — RAG disabled, falling back "
                    "to full-document context. Enable with: ollama pull %s",
                    EMBED_MODEL, EMBED_MODEL,
                )
        return self._available

    def has_documents(self) -> bool:
        return self._matrix is not None and len(self._chunks) > 0

    def has_document(self, name: str) -> bool:
        return name in self._sources

    def document_names(self) -> List[str]:
        return list(dict.fromkeys(self._sources))

    # ── indexing ──
    def _embed_text(self, i: int) -> str:
        text = self._chunks[i]
        if LABELS:
            text = label(self._sources[i], self._titles.get(self._sources[i]), self._pages[i], self._sections[i]) + "\n\n" + text
        return _prefixes(EMBED_MODEL)[0] + text

    def _embed_rows(self, rows: Sequence[int]) -> np.ndarray:
        return _normalized(np.asarray(_embed_batch([self._embed_text(i) for i in rows]), dtype=np.float32))

    def add_document(
        self, name: str, content: Union[str, List[Segment]], title: Optional[str] = None,
    ) -> Optional[dict]:
        """Split, embed and index a document. content is a string or (page,
        text) segments; title labels its passages (the file name if None).

        Returns {"chunks": n}, or None if search is unavailable: the caller
        then falls back to putting the whole text in the prompt."""
        if not self.is_available():
            return None
        segments: List[Segment] = [(None, content)] if isinstance(content, str) else list(content)
        passages = chunk_segments(segments)
        if not passages:
            return {"chunks": 0}

        start = len(self._chunks)
        if title:
            self._titles[name] = title
        for page, section, text in passages:
            self._chunks.append(text)
            self._sources.append(name)
            self._pages.append(page)
            self._sections.append(section)
        try:
            vectors = self._embed_rows(range(start, len(self._chunks)))
        except Exception as e:
            logger.error("Embedding failed for %s: %s — falling back to full-document context", name, e)
            del self._chunks[start:], self._sources[start:], self._pages[start:], self._sections[start:]
            self._titles.pop(name, None)
            return None
        self._matrix = vectors if self._matrix is None else np.vstack([self._matrix, vectors])
        self._bm25 = None
        self._save_to_disk()
        logger.info("✓ Indexed %s: %d chunks", name, len(passages))
        return {"chunks": len(passages)}

    def remove_document(self, name: str) -> int:
        """Drop every passage of `name`. Returns how many were removed.

        add_document() appends unconditionally, so re-indexing a file that is
        still in the store would leave several copies of it in retrieval.
        Anything re-indexing a file whose contents change must call this first.
        """
        keep = [i for i, src in enumerate(self._sources) if src != name]
        removed = len(self._sources) - len(keep)
        kept = self.file_path(name)
        if kept:
            kept.unlink(missing_ok=True)
        if removed == 0:
            return 0
        if not keep:
            # Through clear(), so the on-disk cache goes too
            self.clear()
            logger.info("✓ Removed %s: %d chunks (store now empty)", name, removed)
            return removed
        self._chunks = [self._chunks[i] for i in keep]
        self._sources = [self._sources[i] for i in keep]
        self._pages = [self._pages[i] for i in keep]
        self._sections = [self._sections[i] for i in keep]
        self._titles.pop(name, None)
        self._matrix = self._matrix[keep] if self._matrix is not None else None
        self._bm25 = None
        self._save_to_disk()
        logger.info("✓ Removed %s: %d chunks", name, removed)
        return removed

    # ── originals ──
    def _files_dir(self) -> Optional[Path]:
        return self._persist_dir / "files" if self._persist_dir else None

    def keep_file(self, name: str, src: Union[str, Path]) -> None:
        """Keep a copy of an uploaded original (a PDF) under its document name."""
        files = self._files_dir()
        if files is None:
            return
        files.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, files / name)

    def file_path(self, name: str) -> Optional[Path]:
        files = self._files_dir()
        path = files / name if files else None
        return path if path and path.is_file() and path.parent == files else None

    def kept_files(self) -> List[str]:
        files = self._files_dir()
        if not files or not files.is_dir():
            return []
        return sorted(p.name for p in files.iterdir() if p.is_file())

    # ── retrieval ──
    def _embed_queries(self, queries: List[str]) -> Optional[np.ndarray]:
        # Stores whose vectors couldn't be remade keep the old way: no prefix
        prefix = _prefixes(EMBED_MODEL)[1] if self._scheme >= 2 else ""
        try:
            return _normalized(np.asarray(_embed_batch([prefix + q for q in queries]), dtype=np.float32))
        except Exception as e:
            logger.error("Query embedding failed: %s", e)
            return None

    def search(self, query: str, k: Optional[int] = None, previous: Optional[str] = None) -> List[dict]:
        """The k passages that best answer `query`, best first, as
        [{n, source, title, page, section, text, score}]: n numbers them from
        1 for citing, score is the passage's cosine similarity to the
        question. previous: the question before this one, for follow-ups."""
        if not self.has_documents():
            return []
        k = k or TOP_K
        rankings: List[Tuple[float, List[int]]] = []
        use_prev = bool(previous and previous.strip() and PREV_WEIGHT > 0)
        qvecs = self._embed_queries([query] + ([f"{previous}\n{query}"] if use_prev else []))
        dense = np.zeros(len(self._chunks), dtype=np.float32)
        if qvecs is not None and qvecs.shape[1] != self._matrix.shape[1]:
            qvecs = None  # vectors from another model that couldn't be remade
        if qvecs is not None:
            dense = self._matrix @ qvecs[0]
            rankings.append((1.0, _top(dense, CANDIDATES)))
            if use_prev:
                rankings.append((PREV_WEIGHT, _top(self._matrix @ qvecs[1], CANDIDATES)))
        if HYBRID or qvecs is None:
            if self._bm25 is None:
                self._bm25 = _BM25([
                    _tokens(label(s, self._titles.get(s), None, sec) + " " + t)
                    for s, sec, t in zip(self._sources, self._sections, self._chunks)
                ])
            rankings.append((1.0, _top(self._bm25.scores(_tokens(query)), CANDIDATES, positive_only=True)))

        fused: Dict[int, float] = defaultdict(float)
        for weight, order in rankings:
            for rank, i in enumerate(order, 1):
                fused[i] += weight / (RRF_K + rank)
        best = sorted(fused, key=lambda i: -fused[i])[:k]
        return [
            {
                "n": n,
                "source": self._sources[i],
                "title": self._titles.get(self._sources[i]),
                "page": self._pages[i],
                "section": self._sections[i],
                "text": self._chunks[i],
                "score": float(dense[i]),
            }
            for n, i in enumerate(best, 1)
        ]

    def build_context(self, query: str, k: Optional[int] = None, previous: Optional[str] = None) -> str:
        """search(), formatted for the prompt (format_excerpts)."""
        return format_excerpts(self.search(query, k, previous))

    def clear(self) -> None:
        self._chunks, self._sources, self._pages, self._sections = [], [], [], []
        self._titles = {}
        self._matrix = None
        self._bm25 = None
        if self._persist_dir and self._persist_dir.exists():
            try:
                shutil.rmtree(self._persist_dir)
            except OSError as e:
                logger.warning("Could not remove rag cache %s: %s", self._persist_dir, e)

    # ── persistence ──
    def _save_to_disk(self) -> None:
        if not self._persist_dir or self._matrix is None:
            return
        try:
            self._persist_dir.mkdir(parents=True, exist_ok=True)
            meta = {
                "version": self._scheme,
                "embed_model": EMBED_MODEL,
                "chunks": self._chunks,
                "sources": self._sources,
                "pages": self._pages,
                "sections": self._sections,
                "titles": self._titles,
            }
            with open(self._persist_dir / "meta.json", "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False)
            np.save(self._persist_dir / "matrix.npy", self._matrix)
        except OSError as e:
            logger.warning("Could not persist rag store to %s: %s", self._persist_dir, e)

    def _load_from_disk(self, migrate: bool) -> None:
        meta_path = self._persist_dir / "meta.json"
        matrix_path = self._persist_dir / "matrix.npy"
        if not (meta_path.exists() and matrix_path.exists()):
            return
        try:
            with open(meta_path, "r", encoding="utf-8") as f:
                meta = json.load(f)
            chunks = meta.get("chunks", [])
            matrix = np.load(matrix_path)
            if len(chunks) != matrix.shape[0]:
                logger.warning("Rag cache %s is inconsistent — discarding", self._persist_dir)
                shutil.rmtree(self._persist_dir, ignore_errors=True)
                return
            n = len(chunks)
            self._chunks = chunks
            self._sources = meta.get("sources", [])
            self._pages = [(int(p) if p is not None else None) for p in meta.get("pages", [None] * n)]
            self._sections = meta.get("sections") or [None] * n
            self._titles = meta.get("titles") or {}
            self._matrix = matrix.astype(np.float32)
            self._scheme = int(meta.get("version", 1))
        except Exception as e:
            logger.warning("Could not load rag cache %s: %s", self._persist_dir, e)
            return

        stale = self._scheme < INDEX_VERSION or meta.get("embed_model") != EMBED_MODEL
        if stale and migrate:
            # Re-embed the saved passages the current way, rather than
            # throwing the person's documents away
            try:
                self._matrix = self._embed_rows(range(len(self._chunks)))
                self._scheme = INDEX_VERSION
                self._save_to_disk()
                logger.info("✓ Re-indexed rag store %s (%d chunks)", self._persist_dir, len(self._chunks))
            except Exception as e:
                if meta.get("embed_model") != EMBED_MODEL:
                    # Vectors from another model can't be searched: keep the
                    # passages for keyword search only
                    self._matrix = np.zeros((len(self._chunks), 1), dtype=np.float32)
                logger.warning("Could not re-index rag store %s: %s", self._persist_dir, e)
        logger.info(
            "✓ Restored rag store from %s (%d chunks, %d documents)",
            self._persist_dir, len(self._chunks), len(self.document_names()),
        )


def format_excerpts(hits: List[dict]) -> str:
    """Numbered passages for the prompt: "[1] paper.pdf, page 3, section
    "Methods"" then the text, so the answer can cite [1]."""
    parts = []
    for h in hits:
        where = h["source"]
        if h.get("page") is not None:
            where += f", page {h['page']}"
        if h.get("section"):
            where += f', section "{h["section"]}"'
        parts.append(f"[{h['n']}] {where}\n{h['text']}")
    return "\n\n".join(parts)


# How the model is told to use excerpts from the user's documents. It goes
# with the question (with_excerpts), so the system message stays the same.
CITE_RULE = (
    "Cite the excerpts you use with their numbers in square brackets right after "
    "what they support, like [1] or [2][3]. Cite only these numbers, and only for "
    "what the excerpt says."
)
DOC_MODES = {
    "general": (
        "Use the excerpts above from the user's documents when they help. " + CITE_RULE +
        " If they don't have the answer, say so in a sentence, then answer from general "
        "knowledge, and make clear which parts come from the documents."
    ),
    "only": (
        "Answer only from the excerpts above from the user's documents. " + CITE_RULE +
        " If they don't contain the answer, reply that you couldn't find it in the "
        "documents and stop: don't answer from general knowledge or guess."
    ),
}


def with_excerpts(user_msg: Dict[str, object], hits: List[dict], doc_mode: str) -> Dict[str, object]:
    """The question as sent to the model: the excerpts, how to use them, then
    the question itself. Pictures attached to it stay attached."""
    rule = DOC_MODES.get(doc_mode, DOC_MODES["general"])
    content = (
        "Excerpts from my documents:\n\n" + format_excerpts(hits) +
        f"\n\n---\n{rule}\n\nMy question: {user_msg['content']}"
    )
    return {**user_msg, "content": content}


def public_sources(hits: List[dict]) -> List[dict]:
    """What the browser shows under the answer for each excerpt."""
    return [
        {"n": h["n"], "source": h["source"], "title": h.get("title"), "page": h.get("page"),
         "section": h.get("section"), "text": h["text"]}
        for h in hits
    ]

