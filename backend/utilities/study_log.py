# backend/utilities/study_log.py
"""
Recording for the research study: the 'study' role.

For a study participant, U.ness records:
- every prompt and answer, in every mode (kind "turn"): the text, the files
  attached, Deep think, the model they picked in the menu and the one that
  ran, the progress notes (web searches, pages looked at), energy, time,
  tokens, and any error;
- how they use the app (kind "ui"), sent by the browser: tabs opened,
  conversations started, opened, renamed, deleted or cleared, copies,
  attachments, the model menu, the page being hidden or shown;
- signing in and out.

One JSON object per line in backend/userdata/_study/<username>.jsonl. It sits
outside the person's own folder, so deleting a chat in the app doesn't
remove it from the record, and deleting the account leaves it too. Admins
download it in Settings → Users. Nobody else is recorded: record() returns
at once for any other role.

Participants see "Recorded for the study" at the top of the app, and the
invite page tells them before they make the account. They should have agreed
to it before they get a study invite.

Recording never breaks the app: a failed write is logged and dropped.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Iterable, Optional

from utilities.access import User
from utilities.user_paths import USERDATA_DIR

logger = logging.getLogger(__name__)

# Usernames can't start with "_", so this never clashes with someone's folder
STUDY_DIR = USERDATA_DIR / "_study"

_lock = threading.Lock()

# Limits on what a browser may send, per request and per event
MAX_UI_EVENTS = 100
MAX_UI_EVENT_CHARS = 4000


def is_recorded(user: Optional[User]) -> bool:
    return user is not None and user.is_study


def path_for(username: str) -> Path:
    return STUDY_DIR / f"{username}.jsonl"


def record(user: Optional[User], kind: str, **data) -> None:
    """Append one event for a study participant; no-op for anyone else."""
    if not is_recorded(user):
        return
    now = time.time()
    entry = {
        "time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
        "ts": round(now, 3),
        "user": user.username,
        "kind": kind,
        **data,
    }
    try:
        line = json.dumps(entry, ensure_ascii=False, default=str)
        with _lock:
            if not STUDY_DIR.exists():
                STUDY_DIR.mkdir(parents=True, exist_ok=True)
                os.chmod(STUDY_DIR, 0o700)
            with open(path_for(user.username), "a", encoding="utf-8") as f:
                f.write(line + "\n")
    except Exception as e:
        logger.warning("Study recording failed for %s (%s): %s", user.username, kind, e)


def record_ui(user: Optional[User], events: list) -> int:
    """Events the browser sends ({t, action, ...}). Returns how many were kept."""
    if not is_recorded(user) or not isinstance(events, list):
        return 0
    kept = 0
    for ev in events[:MAX_UI_EVENTS]:
        if not isinstance(ev, dict) or not isinstance(ev.get("action"), str):
            continue
        if len(json.dumps(ev, default=str)) > MAX_UI_EVENT_CHARS:
            ev = {"action": ev["action"], "t": ev.get("t"), "truncated": True}
        client_ms = ev.pop("t", None)
        record(user, "ui", client_time_ms=client_ms, **{k: v for k, v in ev.items() if k not in ("time", "ts", "user", "kind")})
        kept += 1
    return kept


class Turn:
    """Collects one prompt's answer while it streams, then records it.

        turn = Turn(user, "chat", prompt, files, shown_model, model)
        ... turn.text(chunk); turn.note(status) ...
        turn.finish(energy_wh=..., ...)

    Does nothing for people who aren't recorded."""

    def __init__(self, user: User, mode: str, prompt: str, files: Iterable = (),
                 shown_model: str = "", model: str = "", **extra) -> None:
        self.on = is_recorded(user)
        self.user = user
        self.mode = mode
        self.prompt = prompt
        self.files = list(files)
        self.shown_model = shown_model or model
        self.model = model
        self.extra = extra
        self.parts: list[str] = []
        self.notes: list[str] = []
        self.error: Optional[str] = None
        self.sources: list = []
        self.started = time.time()

    def text(self, chunk: str) -> None:
        if self.on and chunk:
            self.parts.append(chunk)

    def replace(self, text: str) -> None:
        """What was shown so far is replaced (think_filter.py)."""
        if self.on:
            self.parts = [text] if text else []

    def set_sources(self, sources: list) -> None:
        """The document excerpts sent with the question: where each is from."""
        if self.on:
            self.sources = [{k: s.get(k) for k in ("n", "source", "page", "section")} for s in sources]

    def note(self, status: str) -> None:
        # Progress lines say what happened: searches, pages looked at
        if self.on and status and (not self.notes or self.notes[-1] != status):
            self.notes.append(status)

    def fail(self, error: str) -> None:
        self.error = str(error)

    def finish(self, **metrics) -> None:
        if not self.on:
            return
        record(
            self.user, "turn",
            mode=self.mode,
            prompt=self.prompt,
            files=self.files,
            model_shown=self.shown_model,
            model_used=self.model,
            response="".join(self.parts),
            notes=self.notes,
            sources=self.sources,
            error=self.error,
            seconds=round(time.time() - self.started, 1),
            **self.extra,
            **metrics,
        )


def file_info(name: str, size: Optional[int] = None) -> dict:
    return {"name": name, "size": size}


# -- for admins -----------------------------------------------------------------

def participants() -> list[dict]:
    """Everyone with a recording: username, events, size, last event time."""
    out = []
    if not STUDY_DIR.exists():
        return out
    for p in sorted(STUDY_DIR.glob("*.jsonl")):
        with open(p, encoding="utf-8") as f:
            lines = sum(1 for _ in f)
        out.append({"username": p.stem, "events": lines, "bytes": p.stat().st_size,
                    "last": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(p.stat().st_mtime))})
    return out


def _events(path: Path):
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


_CSV_FIELDS = [
    "time", "user", "mode", "prompt", "files", "deep_think", "docs_only", "model_shown", "model_used",
    "response", "sources", "notes", "error", "seconds", "energy_wh", "cloud_wh", "input_tokens", "output_tokens",
]


def turns_csv(username: Optional[str] = None) -> str:
    """Every recorded prompt and answer as a spreadsheet: one person, or all."""
    paths = [path_for(username)] if username else sorted(STUDY_DIR.glob("*.jsonl")) if STUDY_DIR.exists() else []
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=_CSV_FIELDS, extrasaction="ignore")
    writer.writeheader()
    for path in paths:
        if not path.exists():
            continue
        for ev in _events(path):
            if ev.get("kind") != "turn":
                continue
            row = dict(ev)
            row["files"] = "; ".join(f.get("name", "") for f in ev.get("files") or [] if isinstance(f, dict))
            row["notes"] = " | ".join(ev.get("notes") or [])
            row["sources"] = "; ".join(
                f"[{x.get('n')}] {x.get('source')}" + (f" p.{x['page']}" if x.get("page") is not None else "")
                for x in ev.get("sources") or [] if isinstance(x, dict))
            writer.writerow(row)
    return out.getvalue()
