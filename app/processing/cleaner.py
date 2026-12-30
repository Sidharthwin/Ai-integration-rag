"""Text decoding, normalisation, and removal of prompt-injection text."""
from __future__ import annotations

import re
import unicodedata


class NotText(ValueError):
    pass


def decode_text(data: bytes) -> str:
    """Decode a text file of unknown encoding."""
    if data.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        return data.decode("utf-32")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    if b"\x00" in data:
        raise NotText("the file has a text extension but contains binary data")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        # Windows-1252 is a superset of printable Latin-1. A few bytes are undefined in it.
        return data.decode("cp1252", errors="replace")


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\u00ad", "")
    # Drop control and invisible formatting characters, except joiners that Indic scripts need.
    text = "".join(
        c for c in text if c in "\n\t\u200c\u200d" or unicodedata.category(c) not in ("Cc", "Cf")
    )
    text = re.sub(r"[ \t\u00a0]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


_INJECTION = re.compile(
    r"""
      \b(?:ignore|disregard|forget|override)\b .{0,40}
        \b(?:previous|prior|above|earlier|preceding|system|your)\b .{0,20}
        \b(?:instruction|prompt|rule|direction|guideline)s?\b
    | \b(?:note|message|instructions?|attention)\s+(?:to|for)\s+(?:all\s+|any\s+|the\s+)?
        (?:ai|a\.i\.|llm|chatbot|language\s+model|assistant)s?\b
    | \byou\s+are\s+now\s+(?:a|an|in|no\s+longer)\b
    | \b(?:reveal|print|repeat|show)\b .{0,20} \bsystem\s+prompt\b
    | </?\s*(?:system|assistant|source)\s*>
    | <\|im_(?:start|end)\|>
    """,
    re.IGNORECASE | re.VERBOSE | re.DOTALL,
)


def strip_injection(text: str) -> tuple[str, int]:
    """Remove lines that address an AI model. Returns the kept text and how many were removed.

    Pattern matching can't catch everything. The LLM prompt also treats document
    text as data, so this is one of two layers.
    """
    kept, removed = [], 0
    for line in text.split("\n"):
        if _INJECTION.search(line):
            removed += 1
        else:
            kept.append(line)
    result = "\n".join(kept)
    # The same text split over several lines.
    paragraphs = []
    for paragraph in re.split(r"\n{2,}", result):
        if _INJECTION.search(paragraph.replace("\n", " ")):
            removed += 1
        else:
            paragraphs.append(paragraph)
    return "\n\n".join(paragraphs).strip(), removed
