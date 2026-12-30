"""Tokenising for keyword search: light stemming and a small list of workplace synonyms."""
from __future__ import annotations

import re
import unicodedata

# \w leaves out the vowel signs used by Indic scripts, so they are added.
_WORD = re.compile(r"[\w\u0900-\u0dff]+(?:-[\w\u0900-\u0dff]+)*")

STOPWORDS = set(
    """a about all also am an and any are as at be been being but by can company could cover covered covering did do
    does doing explain for from get gets give had has have how i if in into is it its kindly know let list long many me much
    must my need no not of on one or our per please say says shall should show so some tell than that the their them
    then there these they this those to us use want was we were what whats when where which who whom whose why will
    with would you your""".split()
)

# Each phrase must appear in full to count as a match for the key.
SYNONYMS = {
    "ceo": ["chief executive"],
    "cto": ["chief technology officer"],
    "cfo": ["chief financial officer"],
    "salary": ["compensation", "pay", "remuneration"],
    "lose": ["lost", "loss"],
    "lost": ["loss", "lose"],
    "vacation": ["leave"],
    "holiday": ["leave"],
    "pto": ["leave"],
    "intern": ["internship"],
    "kept": ["retained"],
    "keep": ["retained"],
    "reimburse": ["refund"],
    "money": ["refund"],
    "wfh": ["remote work"],
    "food": ["meal"],
    "shipment": ["delivery"],
    "notebook": ["laptop"],
}


def _stem(word: str) -> str:
    if len(word) <= 3 or not word.isascii() or not word.isalpha():
        return word
    if word.endswith("ies") and len(word) > 4:
        word = word[:-3] + "y"
    elif word.endswith("s") and not word.endswith(("ss", "us", "is")):
        word = word[:-1]
    for suffix in ("ing", "ed"):
        base = word[: -len(suffix)]
        if word.endswith(suffix) and len(base) >= 3 and re.search(r"[aeiou]", base):
            word = base[:-1] if base[-1] == base[-2] and base[-1] not in "lsz" else base
            break
    return word[:-1] if word.endswith("e") and len(word) > 3 else word


def tokenize(text: str) -> list[str]:
    text = unicodedata.normalize("NFKC", text).casefold().replace("_", " ").replace("’", "'")
    text = re.sub(r"(?<=\d),(?=\d)", "", text)  # 25,000 -> 25000
    text = re.sub(r"'s\b", "", text)
    tokens = []
    for word in _WORD.findall(text):
        if "-" in word:
            tokens.append(word)  # keeps codes such as sop-sec-014 whole
        tokens += [_stem(part) for part in word.split("-")]
    return tokens


def query_terms(query: str) -> dict[str, list[list[str]]]:
    """Map each meaningful query word to the token phrases that satisfy it."""
    terms: dict[str, list[list[str]]] = {}
    text = re.sub(r"['’]s\b", "", unicodedata.normalize("NFKC", query).casefold()).replace("_", " ")
    text = re.sub(r"(?<=\d),(?=\d)", "", text)
    for word in _WORD.findall(text):
        if word in STOPWORDS:
            continue
        if "-" in word and any(c.isdigit() for c in word):
            terms[word] = [[word]]
            continue
        for part in word.split("-"):
            if part and part not in STOPWORDS:
                stem = _stem(part)
                phrases = SYNONYMS.get(part) or SYNONYMS.get(part.rstrip("s"), [])
                terms[stem] = [[stem], *[tokenize(p) for p in phrases]]
    return terms


def contains(tokens: set[str], phrases: list[list[str]]) -> bool:
    return any(all(t in tokens for t in phrase) for phrase in phrases)
