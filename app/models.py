from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class SourceFile:
    """One file as listed by a connector, before download."""

    id: str
    name: str
    mime_type: str
    folders: tuple[str, ...]  # path from the synced root, e.g. ("HR",)
    fingerprint: str  # changes whenever the content changes
    size: int | None = None
    modified: str = ""
    source: str = "gdrive"

    @property
    def path(self) -> str:
        return "/".join((*self.folders, self.name))


@dataclass
class Block:
    """A piece of a parsed document, in reading order."""

    kind: str  # heading | text | table
    text: str = ""
    rows: list[list[str]] = field(default_factory=list)  # tables: first row is the header
    page: int | None = None


@dataclass
class ParsedDocument:
    title: str
    blocks: list[Block]
    warnings: list[str] = field(default_factory=list)


@dataclass
class Chunk:
    text: str  # what the LLM and the user see
    heading: str = ""
    page: int | None = None


@dataclass
class DocumentRow:
    """A document as stored, whether or not it could be indexed."""

    doc_id: str
    file_name: str
    folders: tuple[str, ...]
    mime_type: str
    source: str
    fingerprint: str
    pipeline: str
    kind: str
    status: str  # indexed | skipped | failed
    reason: str = ""
    warnings: list[str] = field(default_factory=list)
    title: str = ""
    content_hash: str = ""
    policy_code: str = ""
    version: str = ""
    effective_date: str = ""  # ISO date
    modified: str = ""
    synced_at: str = ""

    @property
    def path(self) -> str:
        return "/".join((*self.folders, self.file_name))
