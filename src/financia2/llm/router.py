from __future__ import annotations

import os
from typing import Any

import httpx


class ModelRouter:
    """Minimal local Ollama / OpenAI-compatible chat router."""

    def __init__(self, timeout_seconds: float = 90):
        self.timeout = timeout_seconds

    async def chat(self, messages: list[dict[str, str]], provider: str = "ollama") -> str:
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            if provider == "ollama":
                base = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
                model = os.getenv("OLLAMA_MODEL", "")
                if not model:
                    raise RuntimeError("OLLAMA_MODEL is not configured")
                response = await client.post(f"{base}/api/chat", json={
                    "model": model, "messages": messages, "stream": False,
                    "options": {"num_ctx": 4096, "num_predict": 1024},
                })
                response.raise_for_status()
                return response.json()["message"]["content"]
            if provider == "openai_compatible":
                base = os.getenv("OPENAI_BASE_URL", "").rstrip("/")
                key = os.getenv("OPENAI_API_KEY", "")
                model = os.getenv("OPENAI_MODEL", "")
                if not base or not key or not model:
                    raise RuntimeError("OPENAI_BASE_URL, OPENAI_API_KEY and OPENAI_MODEL are required")
                response = await client.post(
                    f"{base}/chat/completions",
                    headers={"Authorization": f"Bearer {key}"},
                    json={"model": model, "messages": messages, "temperature": 0.1},
                )
                response.raise_for_status()
                return response.json()["choices"][0]["message"]["content"]
        raise ValueError(f"Unsupported provider: {provider}")
