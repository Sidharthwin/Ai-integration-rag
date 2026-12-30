"""Client for any OpenAI-compatible chat endpoint: OpenAI, Gemini, Groq, Ollama and others."""
from __future__ import annotations

import re
import time

import requests

from app.config import Settings


class LLMError(RuntimeError):
    pass


class LLMClient:
    def __init__(self, settings: Settings, backoff: float = 1.0):
        self.url = settings.llm_base_url + "/chat/completions"
        self.model = settings.llm_model
        self.timeout = settings.llm_timeout
        self.backoff = backoff
        self.headers = {"Authorization": f"Bearer {settings.llm_api_key}"} if settings.llm_api_key else {}

    def complete(self, system: str, user: str) -> str:
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        error = ""
        for attempt in range(3):
            if attempt:
                time.sleep(self.backoff * 2 ** (attempt - 1))
            try:
                response = requests.post(self.url, json=body, headers=self.headers, timeout=self.timeout)
            except requests.Timeout:
                raise LLMError(f"no reply within {self.timeout} seconds") from None
            except requests.RequestException as exc:
                error = f"could not connect ({type(exc).__name__})"
                continue
            if response.status_code == 429 or response.status_code >= 500:
                error = f"HTTP {response.status_code}"
                continue
            if response.status_code >= 400:
                # The body isn't included: some providers echo part of the key in it.
                raise LLMError(f"HTTP {response.status_code}; check LLM_API_KEY, LLM_MODEL and LLM_BASE_URL")
            try:
                text = response.json()["choices"][0]["message"]["content"]
            except (ValueError, KeyError, IndexError, TypeError):
                raise LLMError("the reply was not in the expected format") from None
            text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.DOTALL).strip()
            if not text:
                raise LLMError("the reply was empty")
            return text
        raise LLMError(error)
