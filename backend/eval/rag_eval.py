# backend/eval/rag_eval.py
"""
How well does document search find the passage that answers a question?

    cd backend
    .venv/bin/python -m eval.rag_eval --fetch          # once: download the papers
    .venv/bin/python -m eval.rag_eval --label "my change"

Indexes the papers in eval/papers.json with the current code (text only: no
figure reading, which needs the chat model), asks every question, and reports:

- Recall@k: share of questions where a passage containing the answer is in
  the top k. Recall@5 is the main number: Chat and Web give the model 5.
- MRR@10: 1/rank of the first passage with the answer, averaged (0 if none
  in the top 10). Rewards putting it first.
- Lost in reading: answers whose text the PDF reader never produced, so no
  search could find them.
- Time to index the papers and per question.

A passage contains the answer when it contains one of the question's
evidence phrases, compared on letters and digits only (line breaks,
hyphenation and ligatures don't matter). Follow-up questions are asked with
the question before them, as Chat does. --with-prev also gives every other
question the one before it in the file, to check that follow-up handling
doesn't hurt questions that aren't follow-ups.

Each run appends a row to eval/results.csv.
"""

from __future__ import annotations

import argparse
import csv
import inspect
import json
import statistics
import time
import unicodedata
import urllib.request
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
DOCS = HERE / "docs"
RESULTS = HERE / "results.csv"


def norm(text: str) -> str:
    """Letters and digits only, lowercased, ligatures unfolded."""
    text = unicodedata.normalize("NFKC", text).lower()
    return "".join(c for c in text if c.isalnum())


def fetch(papers: list[dict]) -> None:
    DOCS.mkdir(exist_ok=True)
    for p in papers:
        dest = DOCS / p["file"]
        if dest.exists():
            continue
        print(f"Downloading {p['file']} from {p['url']}")
        req = urllib.request.Request(p["url"], headers={"User-Agent": "Mozilla/5.0 (Uness eval)"})
        with urllib.request.urlopen(req, timeout=60) as r:
            data = r.read()
        if not data.startswith(b"%PDF"):
            raise SystemExit(f"{p['file']}: the download isn't a PDF")
        dest.write_bytes(data)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--set", default=str(HERE / "papers.json"))
    ap.add_argument("--fetch", action="store_true", help="download the papers first")
    ap.add_argument("--label", default="", help="a name for this run in results.csv (default: the --opt settings)")
    ap.add_argument("--with-prev", action="store_true", help="ask every question with the one before it")
    ap.add_argument("--show-misses", action="store_true")
    ap.add_argument("--opt", action="append", default=[], metavar="NAME=VALUE",
                    help="change a rag_store setting for this run, e.g. --opt HYBRID=False --opt TOP_K=4")
    args = ap.parse_args()

    spec = json.loads(Path(args.set).read_text())
    if args.fetch:
        fetch(spec["papers"])

    # Imported here so --fetch works without the backend's dependencies
    from utilities import rag_store
    from utilities import doc_loaders
    from utilities.doc_loaders import extract_document

    for opt in args.opt:
        name, _, value = opt.partition("=")
        setattr(rag_store, name, json.loads(value.lower()) if value.lower() in ("true", "false") else json.loads(value))
    store = rag_store.RagStore()
    takes_title = "title" in inspect.signature(store.add_document).parameters
    can_follow = "previous" in inspect.signature(store.search).parameters
    texts: dict[str, str] = {}
    t0 = time.perf_counter()
    for p in spec["papers"]:
        path = DOCS / p["file"]
        if not path.exists():
            raise SystemExit(f"Missing {path}: run with --fetch first")
        segments = extract_document(str(path))
        texts[p["file"]] = norm(" ".join(t for _, t in segments))
        if takes_title:
            store.add_document(p["file"], segments, title=doc_loaders.document_title(str(path)))
        else:
            store.add_document(p["file"], segments)
    index_s = time.perf_counter() - t0
    n_chunks = len(store._chunks)

    rows, times = [], []
    prev_q = None
    for q in spec["questions"]:
        evidence = [norm(e) for e in q["evidence"]]
        lost = not any(e in texts[q["doc"]] for e in evidence)
        previous = q.get("prev") or (prev_q if args.with_prev else None)
        t = time.perf_counter()
        if can_follow:
            hits = store.search(q["q"], k=10, previous=previous)
        else:
            hits = store.search(q["q"], k=10)
        times.append(time.perf_counter() - t)
        rank = next(
            (i for i, h in enumerate(hits, 1)
             if h["source"] == q["doc"] and any(e in norm(h["text"]) for e in evidence)),
            None,
        )
        rows.append({"id": q["id"], "type": q["type"], "rank": rank, "lost": lost})
        prev_q = q["q"]

    n = len(rows)
    recall = lambda k: sum(1 for r in rows if r["rank"] and r["rank"] <= k) / n
    mrr = sum(1 / r["rank"] for r in rows if r["rank"]) / n
    lost = [r["id"] for r in rows if r["lost"]]

    print(f"\n{n} questions, {len(spec['papers'])} papers, {n_chunks} passages"
          f"{'  (follow-ups not supported by this code)' if not can_follow else ''}")
    print(f"Recall@1 {recall(1):.2f}   Recall@3 {recall(3):.2f}   Recall@5 {recall(5):.2f}   "
          f"Recall@10 {recall(10):.2f}   MRR@10 {mrr:.3f}")
    top_k = getattr(rag_store, "TOP_K", 4)
    print(f"Recall@{top_k} (the passages the model gets) {recall(top_k):.2f}")
    print(f"Indexing {index_s:.1f} s   per question {statistics.median(times) * 1000:.0f} ms (median)")
    if lost:
        print(f"Lost in reading ({len(lost)}): {', '.join(lost)}")
    by_type: dict[str, list] = {}
    for r in rows:
        by_type.setdefault(r["type"], []).append(r)
    print("Recall@5 by type: " + ", ".join(
        f"{t} {sum(1 for r in rs if r['rank'] and r['rank'] <= 5)}/{len(rs)}" for t, rs in sorted(by_type.items())))
    if args.show_misses:
        for r in rows:
            if not r["rank"] or r["rank"] > 5:
                print(f"  miss: {r['id']} (rank {r['rank']}{', lost in reading' if r['lost'] else ''})")

    new = not RESULTS.exists()
    with open(RESULTS, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["when", "label", "with_prev", "questions", "passages", "recall@1", "recall@3",
                        "recall@5", "recall@10", "mrr@10", "lost_in_reading", "index_s", "query_ms"])
        w.writerow([datetime.now().strftime("%Y-%m-%d %H:%M"), args.label or " ".join(args.opt) or "defaults",
                    args.with_prev, n, n_chunks,
                    f"{recall(1):.3f}", f"{recall(3):.3f}", f"{recall(5):.3f}", f"{recall(10):.3f}",
                    f"{mrr:.3f}", len(lost), f"{index_s:.1f}", f"{statistics.median(times) * 1000:.0f}"])


if __name__ == "__main__":
    main()
