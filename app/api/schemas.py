from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class AskFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file_names: list[str] = Field(default=[], max_length=50, description="Exact file names or paths")
    folders: list[str] = Field(default=[], max_length=50, description="Folder names or paths, e.g. 'HR'")
    doc_ids: list[str] = Field(default=[], max_length=50)
    include_superseded: bool = Field(default=False, description="Also search replaced versions of policies")


class AskRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid", json_schema_extra={"example": {"query": "What is our refund policy?"}}
    )
    query: str = Field(max_length=2000)
    filters: AskFilters = AskFilters()
    top_k: int | None = Field(default=None, ge=1, le=20)

    @field_validator("query")
    @classmethod
    def not_blank(cls, value: str) -> str:
        if not any(c.isalnum() for c in value):
            raise ValueError("query must contain at least one word")
        return value


class Citation(BaseModel):
    file_name: str
    path: str
    doc_id: str
    source: str
    section: str
    page: int | None
    version: str
    superseded: bool
    score: float
    snippet: str


class AskResponse(BaseModel):
    answer: str
    sources: list[str]
    found: bool
    mode: Literal["llm", "quote"]
    citations: list[Citation]
    warnings: list[str]
    cached: bool


class SyncResponse(BaseModel):
    added: list[str]
    updated: list[str]
    renamed_or_moved: list[str]
    deleted: list[str]
    unchanged: int
    skipped: list[dict]
    failed: list[dict]
    warnings: list[dict]
    chunks_embedded: int
    chunks_reused: int
    seconds: float


class SyncStatus(BaseModel):
    state: Literal["never_run", "running", "completed", "error"]
    started_at: str | None = None
    finished_at: str | None = None
    error: str | None = None
    report: SyncResponse | None = None


class DocumentOut(BaseModel):
    doc_id: str
    file_name: str
    path: str
    source: str
    status: str
    reason: str
    warnings: list[str]
    title: str
    version: str
    effective_date: str
    superseded: bool
    synced_at: str
