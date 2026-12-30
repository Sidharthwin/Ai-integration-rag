"""All settings come from environment variables (or a .env file)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


class ConfigError(RuntimeError):
    """A setting is missing or invalid. The message says how to fix it."""


def _int(name: str, default: int, minimum: int = 0) -> int:
    raw = os.getenv(name, "").strip()
    try:
        value = int(raw) if raw else default
    except ValueError:
        raise ConfigError(f"{name} must be a whole number, got {raw!r}") from None
    if value < minimum:
        raise ConfigError(f"{name} must be at least {minimum}, got {value}")
    return value


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if raw not in ("", "true", "false"):
        raise ConfigError(f"{name} must be true or false, got {raw!r}")
    return raw == "true" if raw else default


def _str(name: str, default: str = "") -> str:
    return os.getenv(name, "").strip() or default


@dataclass(frozen=True)
class Settings:
    # Where documents come from
    drive_source: str = "gdrive"  # gdrive | local
    drive_folder_id: str = ""
    google_auth_mode: str = "service_account"  # service_account | oauth
    service_account_file: str = "secrets/service_account.json"
    oauth_client_file: str = "secrets/oauth_client.json"
    oauth_token_file: str = "secrets/token.json"
    local_folder: str = "sample_data/drive_upload"

    # Storage and processing
    data_dir: str = "data"
    max_file_mb: int = 25
    chunk_chars: int = 700
    ocr_languages: str = "eng"
    ocr_max_pages: int = 30
    tesseract_cmd: str = ""

    # Embeddings
    embedding_backend: str = "wordllama"  # wordllama | sentence-transformers
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"

    # LLM (any OpenAI-compatible endpoint). With no model set, answers are quoted
    # straight from the documents.
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    llm_timeout: int = 60

    # Access control
    admin_api_key: str = ""
    sync_needs_key: bool = True  # only matters when admin_api_key is set
    restricted_folders: tuple[str, ...] = ("restricted",)
    archive_folders: tuple[str, ...] = ("archive",)

    # Answering
    top_k: int = 5
    cache_size: int = 256
    cache_ttl: int = 900

    @property
    def llm_enabled(self) -> bool:
        return bool(self.llm_base_url and self.llm_model)

    @classmethod
    def from_env(cls, env_file: str | None = ".env") -> "Settings":
        if env_file and Path(env_file).exists():
            load_dotenv(env_file)

        def folders(name: str, default: str) -> tuple[str, ...]:
            # An explicitly empty value is allowed and means "none".
            raw = os.getenv(name, default)
            return tuple(p.strip().casefold() for p in raw.split(",") if p.strip())

        settings = cls(
            drive_source=_str("DRIVE_SOURCE", "gdrive").lower(),
            drive_folder_id=_folder_id(_str("DRIVE_FOLDER_ID")),
            google_auth_mode=_str("GOOGLE_AUTH_MODE", "service_account").lower(),
            service_account_file=_str("GOOGLE_SERVICE_ACCOUNT_FILE", cls.service_account_file),
            oauth_client_file=_str("GOOGLE_OAUTH_CLIENT_FILE", cls.oauth_client_file),
            oauth_token_file=_str("GOOGLE_OAUTH_TOKEN_FILE", cls.oauth_token_file),
            local_folder=_str("LOCAL_FOLDER", cls.local_folder),
            data_dir=_str("DATA_DIR", "data"),
            max_file_mb=_int("MAX_FILE_MB", 25, 1),
            chunk_chars=_int("CHUNK_CHARS", 700, 200),
            ocr_languages=_str("OCR_LANGUAGES", "eng"),
            ocr_max_pages=_int("OCR_MAX_PAGES", 30),
            tesseract_cmd=_str("TESSERACT_CMD"),
            embedding_backend=_str("EMBEDDING_BACKEND", "wordllama").lower(),
            embedding_model=_str("EMBEDDING_MODEL", cls.embedding_model),
            llm_base_url=_str("LLM_BASE_URL").rstrip("/"),
            llm_api_key=_str("LLM_API_KEY"),
            llm_model=_str("LLM_MODEL"),
            llm_timeout=_int("LLM_TIMEOUT", 60, 1),
            admin_api_key=_str("ADMIN_API_KEY"),
            sync_needs_key=_bool("SYNC_NEEDS_KEY", True),
            restricted_folders=folders("RESTRICTED_FOLDERS", "Restricted"),
            archive_folders=folders("ARCHIVE_FOLDERS", "Archive"),
            top_k=_int("TOP_K", 5, 1),
            cache_size=_int("CACHE_SIZE", 256),
            cache_ttl=_int("CACHE_TTL", 900),
        )
        if settings.drive_source not in ("gdrive", "local"):
            raise ConfigError("DRIVE_SOURCE must be 'gdrive' or 'local'")
        if settings.google_auth_mode not in ("service_account", "oauth"):
            raise ConfigError("GOOGLE_AUTH_MODE must be 'service_account' or 'oauth'")
        if bool(settings.llm_base_url) != bool(settings.llm_model):
            raise ConfigError("Set both LLM_BASE_URL and LLM_MODEL, or neither")
        return settings


def _folder_id(value: str) -> str:
    """Accept either a bare folder ID or the full URL copied from the browser."""
    if "/folders/" in value:
        value = value.split("/folders/", 1)[1]
    return value.split("?", 1)[0].split("/", 1)[0].strip()
