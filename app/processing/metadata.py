"""Finds the policy code, version and effective date that a document states about itself."""
from __future__ import annotations

import re
from datetime import date, datetime

_CODE = re.compile(r"\b(?:policy|document|sop)\s+(?:code|no\.?|number|id)\s*:?\s*([A-Z0-9]+(?:-[A-Z0-9]+)+)", re.I)
_LEADING_CODE = re.compile(r"^\s*([A-Z]{2,6}(?:-[A-Z]{2,6})*-\d{1,6})\b")
_VERSION = re.compile(r"\bversion\s*:?\s*v?(\d+(?:\.\d+)*)", re.I)
_DATE = r"(\d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z]+\s+\d{4}|[A-Za-z]+\s+\d{1,2},?\s+\d{4}|\d{4}-\d{2}-\d{2})"
_EFFECTIVE = re.compile(r"\beffective\s*(?:date|from|on|as of)?\s*:?\s*" + _DATE, re.I)


def extract_metadata(title: str, text: str) -> dict[str, str]:
    head = text[:1500]
    code = _CODE.search(head) or _LEADING_CODE.search(title)
    version = _VERSION.search(head)
    effective = _EFFECTIVE.search(head)
    return {
        "policy_code": code.group(1).upper() if code else "",
        "version": version.group(1) if version else "",
        "effective_date": parse_date(effective.group(1)) if effective else "",
    }


def parse_date(raw: str) -> str:
    raw = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", raw).replace(",", "")
    for pattern in ("%d %B %Y", "%d %b %Y", "%B %d %Y", "%b %d %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, pattern).date().isoformat()
        except ValueError:
            continue
    return ""


def is_future(iso_date: str, today: date) -> bool:
    return bool(iso_date) and date.fromisoformat(iso_date) > today
