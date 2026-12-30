"""Splits a parsed document into chunks that make sense on their own.

- Chunks follow the document's headings. Small neighbouring sections are merged.
- Long sections are split between sentences, with one sentence of overlap.
- Every table row carries its column names, so "6400" is never separated from
  "Hotel (INR)", even when a table runs over a page.
"""
from __future__ import annotations

import re

from app.models import Block, Chunk, ParsedDocument


def table_lines(rows: list[list[str]]) -> list[str]:
    if len(rows) == 1:
        return [" | ".join(c for c in rows[0] if c)]
    header, lines = rows[0], []
    for row in rows[1:]:
        if row == header:
            continue
        cells = []
        for index, value in enumerate(row):
            name = header[index] if index < len(header) else ""
            if value:
                cells.append(f"{name}: {value}" if name else value)
        if cells:
            lines.append("; ".join(cells))
    return lines


def split_sentences(text: str) -> list[str]:
    parts = []
    for line in text.split("\n"):
        # Don't split after list numbers ("1. Report ...") or common abbreviations.
        parts += re.split(r"(?<=[.!?।])(?<!\b\d\.)(?<!\b\d\d\.)(?<!Mr\.)(?<!Dr\.)(?<!No\.)(?<!e\.g\.)(?<!i\.e\.)\s+", line)
    return [p.strip() for p in parts if p.strip()]


def _hard_split(text: str, limit: int) -> list[str]:
    pieces = []
    while len(text) > limit:
        cut = text.rfind(" ", limit // 2, limit)
        cut = cut if cut > 0 else limit
        pieces.append(text[:cut].strip())
        text = text[cut:].strip()
    return pieces + [text] if text else pieces


def _split_section(units: list[str], limit: int, overlap: bool) -> list[str]:
    result, current, size = [], [], 0
    for unit in (piece for u in units for piece in _hard_split(u, limit)):
        if current and size + len(unit) + 1 > limit:
            result.append("\n".join(current))
            carry = [current[-1]] if overlap and len(current) > 1 and len(current[-1]) < limit // 4 else []
            current, size = carry, sum(len(c) + 1 for c in carry)
        current.append(unit)
        size += len(unit) + 1
    if current:
        result.append("\n".join(current))
    return result


def chunk_document(doc: ParsedDocument, limit: int = 700) -> list[Chunk]:
    # 1. Group blocks into sections: (heading, page, text pieces)
    sections: list[tuple[str, int | None, list[str]]] = []
    heading = ""
    pending: list[Block] = []

    def close() -> None:
        body = [b for b in pending]
        pending.clear()
        prose: list[str] = []
        pieces: list[str] = []
        page = body[0].page if body else None

        def flush_prose() -> None:
            text = "\n".join(prose)
            prose.clear()
            if len(text) <= limit:
                pieces.extend([text] if text else [])
            else:
                pieces.extend(_split_section(split_sentences(text), limit, overlap=True))

        for block in body:
            if block.kind == "table":
                flush_prose()
                pieces.extend(_split_section(table_lines(block.rows), limit, overlap=False))
            else:
                prose.append(block.text)
        flush_prose()
        if pieces:
            sections.append((heading, page, pieces))

    for block in doc.blocks:
        if block.kind == "heading":
            if heading and not pending:
                # A heading with nothing under it before the next one: keep its text.
                heading = f"{heading} - {block.text}"
            else:
                close()
                heading = "" if block.text == doc.title else block.text
        else:
            pending.append(block)
    if heading and not pending:
        pending.append(Block("text", heading))
        heading = ""
    close()

    # 2. Turn sections into chunks, merging small neighbours
    chunks: list[Chunk] = []
    for heading, page, pieces in sections:
        for index, piece in enumerate(pieces):
            text = f"{heading}\n{piece}" if heading else piece
            last = chunks[-1] if chunks else None
            if index and last and len(last.text) + len(piece) + 1 <= limit:
                last.text += "\n" + piece
            elif index == 0 and last and len(last.text) + len(text) + 2 <= limit:
                last.text += "\n\n" + text
                if heading:
                    last.heading = f"{last.heading}, {heading}" if last.heading else heading
            else:
                chunks.append(Chunk(text, heading, page))
    return chunks
