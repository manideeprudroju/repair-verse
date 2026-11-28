"""Incremental parser for the reason agent's output:

    SAY: <spoken text, streamed to TTS sentence by sentence>
    JSON: {...structured decision...}

One LLM call gives both a streamed reply and structured state, so speech starts on the first
sentence instead of after the whole JSON.
"""

from __future__ import annotations

import re

_SENTENCE_END = re.compile(r"(?<=[.!?।|])\s+")
# "JSON:" in any case, a code fence, or a JSON object starting on its own line.
_JSON_MARKER = re.compile(r"\**json\**\s*:\**|```|\n\s*\{", re.I)
_SAY_PREFIX = re.compile(r"^[*_#>\s]*say[*_\s]*:[*_\s]*", re.I)


def _clean(sentence: str) -> str:
    """Markdown never reaches text-to-speech (some models wrap labels or words in ** or `)."""
    return re.sub(r"[*`#]+", "", sentence).strip()


class SayJsonStream:
    def __init__(self) -> None:
        self.buf = ""
        self.in_json = False
        self.json_text = ""
        self.started = False

    def feed(self, chunk: str) -> list[str]:
        """Add model output; return any complete SAY sentences now ready to speak."""
        if self.in_json:
            self.json_text += chunk
            return []
        self.buf += chunk
        if not self.started:
            stripped = self.buf.lstrip()
            if stripped.startswith("{"):  # model skipped SAY entirely
                self.in_json, self.json_text, self.buf = True, stripped, ""
                return []
            bare = stripped.lstrip("*_#> ").upper()
            if len(stripped) < 8 and ("SAY:".startswith(bare) or not bare):
                return []  # might still become "SAY:" / "**SAY:**"
            m = _SAY_PREFIX.match(stripped)
            if m:
                stripped = stripped[m.end():]
            self.buf, self.started = stripped.lstrip(), True
        if self.buf.lstrip().startswith("{"):  # JSON started right after a finished sentence
            self.in_json, self.json_text, self.buf = True, self.buf.lstrip(), ""
            return []
        m = _JSON_MARKER.search(self.buf)
        if m:
            say, rest = self.buf[: m.start()], self.buf[m.start():]
            self.in_json, self.buf = True, ""
            self.json_text = rest[m.end() - m.start():] if "json" in m.group(0).lower() else rest
            return [s for s in (_clean(x) for x in _SENTENCE_END.split(say)) if s]
        parts = _SENTENCE_END.split(self.buf)
        ready, self.buf = parts[:-1], parts[-1]
        # hold back a tail that could be the start of a marker ("JS", "``")
        return [s for s in (_clean(x) for x in ready) if s]

    def finish(self) -> tuple[list[str], str]:
        """End of stream: remaining SAY sentences and the raw JSON text."""
        tail = [] if self.in_json else [s for s in (_clean(x) for x in _SENTENCE_END.split(self.buf)) if s]
        self.buf = ""
        return tail, self.json_text
