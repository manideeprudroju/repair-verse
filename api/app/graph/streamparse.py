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
_JSON_MARKER = re.compile(r"json\s*:|```|\n\s*\{", re.I)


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
            if len(stripped) < 4 and "SAY:".startswith(stripped.upper()):
                return []  # might still become "SAY:"
            if stripped.upper().startswith("SAY:"):
                stripped = stripped[4:]
            self.buf, self.started = stripped.lstrip(), True
        if self.buf.lstrip().startswith("{"):  # JSON started right after a finished sentence
            self.in_json, self.json_text, self.buf = True, self.buf.lstrip(), ""
            return []
        m = _JSON_MARKER.search(self.buf)
        if m:
            say, rest = self.buf[: m.start()], self.buf[m.start():]
            self.in_json, self.buf = True, ""
            self.json_text = rest[m.end() - m.start():] if m.group(0).lower().startswith("json") else rest
            return [s for s in (x.strip() for x in _SENTENCE_END.split(say)) if s]
        parts = _SENTENCE_END.split(self.buf)
        ready, self.buf = parts[:-1], parts[-1]
        # hold back a tail that could be the start of a marker ("JS", "``")
        return [s.strip() for s in ready if s.strip()]

    def finish(self) -> tuple[list[str], str]:
        """End of stream: remaining SAY sentences and the raw JSON text."""
        tail = [] if self.in_json else [s.strip() for s in _SENTENCE_END.split(self.buf) if s.strip()]
        self.buf = ""
        return tail, self.json_text
