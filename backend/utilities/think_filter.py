# backend/utilities/think_filter.py
"""
With thinking turned off, qwen3.8 now and then writes its reasoning anyway,
ends it with a bare </think>, and then writes the answer. Ollama passes all
of it through as the answer, so the person sees the reasoning, the tag, and
the answer, sometimes twice.

ThinkLeakFilter sits on a streamed answer. Text passes straight through,
except a few characters held back in case they're the start of the tag.
When </think> arrives, it says "reset": the caller tells the browser to
clear what it has shown, and keeps only what comes after the tag. The
history and the study record get the answer alone.
"""

from __future__ import annotations

from typing import List, Optional, Tuple

TAG = "</think>"
OPEN_TAG = "<think>"

Piece = Tuple[str, Optional[str]]  # ("text", s) or ("reset", None)


def _partial_tag(text: str) -> int:
    """How many characters at the end of text could start the tag."""
    for n in range(min(len(TAG) - 1, len(text)), 0, -1):
        if TAG.startswith(text[-n:]):
            return n
    return 0


class ThinkLeakFilter:
    def __init__(self) -> None:
        self._held = ""
        self._done = False  # past the tag: nothing more to watch for
        self._lead = False  # just past it: drop the blank lines before the answer

    def feed(self, text: str) -> List[Piece]:
        if self._done:
            text = text.replace(TAG, "")
            if self._lead:
                text = text.lstrip()
                self._lead = not text
            return [("text", text)] if text else []
        buf = (self._held + text).replace(OPEN_TAG, "")
        cut = buf.find(TAG)
        if cut >= 0:
            self._done = True
            self._held = ""
            rest = buf[cut + len(TAG):].lstrip()
            self._lead = not rest
            return [("reset", None)] + ([("text", rest)] if rest else [])
        keep = _partial_tag(buf)
        self._held = buf[len(buf) - keep:] if keep else ""
        out = buf[: len(buf) - keep]
        return [("text", out)] if out else []

    def flush(self) -> List[Piece]:
        """At the end of the answer: whatever was held back."""
        held, self._held = self._held, ""
        return [("text", held)] if held else []


def strip_leak(text: str) -> str:
    """For an answer that arrives whole: keep what follows a stray </think>."""
    if not text:
        return text
    text = text.replace(OPEN_TAG, "")
    cut = text.rfind(TAG)
    return text[cut + len(TAG):].lstrip() if cut >= 0 else text
