"""The control tag a scene reply may open with, cut out of the stream before speech (like the mood tag).

``<scene pass>``: nothing worth saying right now (the reply is then empty: a silent turn).
``<scene topic smithing in Whiterun>``: this line brings up a new subject.
``<scene leave bored>``: the speaker ends their part and walks away after this line.
A mood tag that slips in is cut too, so it is never spoken.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable

from livingworld import mood as moods

TAG = re.compile(r"<\s*scene\s*[:=]?\s*(pass|topic|subject|leave|leaves)\b[\s:=,-]*([^<>]{0,60}?)\s*>", re.IGNORECASE)
MAX_TAG_LENGTH = 80

LEAVE_REASONS = ("bored", "disagreement", "uncomfortable", "tired", "obligation")


@dataclass(frozen=True)
class Tag:
    kind: str        # 'pass' | 'topic' | 'leave'
    arg: str = ""


def parse(text: str) -> Tag | None:
    m = TAG.fullmatch((text or "").strip())
    if not m:
        return None
    kind = m.group(1).lower()
    kind = {"subject": "topic", "leaves": "leave"}.get(kind, kind)
    arg = re.sub(r"\s+", " ", (m.group(2) or "").strip(" .,;:'\""))[:60]
    if kind == "leave":
        word = arg.lower().split(" ")[0] if arg else ""
        arg = next((r for r in LEAVE_REASONS if word.startswith(r[:5])), "bored" if not word else word[:20])
    return Tag(kind, arg)


class SceneTagFilter:
    """Cuts scene (and stray mood) tags out of a streamed reply and reports each scene tag.

    Text from a ``<`` is held back until it can be told apart from a tag, so a tag split across chunks is still
    caught. Same contract as ``mood.MoodFilter``."""

    def __init__(self, on_tag: Callable[[Tag], None]) -> None:
        self.on_tag = on_tag
        self._held = ""
        self._emitted = False

    def feed(self, chunk: str) -> str:
        text = self._held + (chunk or "")
        self._held = ""
        out = []
        while text:
            start = text.find("<")
            if start < 0:
                out.append(text)
                break
            out.append(text[:start])
            rest = text[start:]
            end = rest.find(">")
            if end < 0:
                if len(rest) <= MAX_TAG_LENGTH:
                    self._held = rest
                    break
                out.append(rest[0])
                text = rest[1:]
                continue
            candidate = rest[:end + 1]
            tag = parse(candidate)
            if tag is not None:
                self.on_tag(tag)
                text = rest[end + 1:]
            elif moods.TAG.fullmatch(candidate):
                text = rest[end + 1:]
            else:
                out.append(rest[0])
                text = rest[1:]
        result = "".join(out)
        if not self._emitted:
            result = result.lstrip(" \t\r\n:;")
        self._emitted = self._emitted or bool(result.strip())
        return result

    def flush(self) -> str:
        held, self._held = self._held, ""
        if parse(held + ">") is not None or moods.TAG.match(held + ">"):
            return ""
        return held
