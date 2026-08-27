"""
Phase 5: LLM Provider Abstraction
Supports Gemini (primary) with graceful error handling.
Gemini API is used via direct httpx calls (no SDK dependency needed).
"""
import httpx
import logging
from typing import AsyncIterator, List, Dict, Optional

from app.core.config import settings

logger = logging.getLogger(__name__)

GEMINI_STREAM_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    "{model}:streamGenerateContent?alt=sse&key={key}"
)
GEMINI_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    "{model}:generateContent?key={key}"
)


def _build_gemini_contents(messages: List[Dict]) -> List[Dict]:
    """Convert internal message list to Gemini API contents format."""
    contents = []
    for msg in messages:
        role = "user" if msg["role"] == "user" else "model"
        contents.append({"role": role, "parts": [{"text": msg["content"]}]})
    return contents


def _normalize_model_name(model_name: Optional[str]) -> str:
    """Pass model name directly to API, defaulting to settings if not provided."""
    if not model_name or model_name.strip() in ("", "default", "gemini"):
        return settings.gemini_model_name or "gemini-3-flash-preview"
    return model_name.strip()


class GeminiProvider:
    """Direct Gemini API provider via httpx (no google-generativeai SDK)."""

    def __init__(self, model_name: Optional[str] = None):
        self.api_key = settings.gemini_api_key
        self.model = _normalize_model_name(model_name or settings.gemini_model_name)

    async def generate(
        self,
        messages: List[Dict],
        system_prompt: Optional[str] = None,
        temperature: float = 0.3,
        max_tokens: int = 2048,
    ) -> str:
        """Non-streaming generation. Returns full response string."""
        url = GEMINI_URL.format(model=self.model, key=self.api_key)
        body = {
            "contents": _build_gemini_contents(messages),
            "generationConfig": {
                "temperature": temperature,
                "maxOutputTokens": max_tokens,
            },
        }
        if system_prompt:
            body["systemInstruction"] = {"parts": [{"text": system_prompt}]}

        async with httpx.AsyncClient(timeout=60.0) as client:
            r = await client.post(url, json=body)
            r.raise_for_status()
            data = r.json()

        try:
            candidate = data["candidates"][0]
            content = candidate.get("content", {})
            parts = content.get("parts", [])
            if parts and "text" in parts[0]:
                return parts[0]["text"]
            return ""
        except (KeyError, IndexError) as e:
            logger.error(f"Unexpected Gemini response shape: {data}")
            return ""

    async def stream(
        self,
        messages: List[Dict],
        system_prompt: Optional[str] = None,
        temperature: float = 0.3,
        max_tokens: int = 2048,
    ) -> AsyncIterator[str]:
        """SSE streaming generation. Yields text chunks as they arrive."""
        url = GEMINI_STREAM_URL.format(model=self.model, key=self.api_key)
        body = {
            "contents": _build_gemini_contents(messages),
            "generationConfig": {
                "temperature": temperature,
                "maxOutputTokens": max_tokens,
            },
        }
        if system_prompt:
            body["systemInstruction"] = {"parts": [{"text": system_prompt}]}

        import json
        async with httpx.AsyncClient(timeout=120.0) as client:
            async with client.stream("POST", url, json=body) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if line.startswith("data:"):
                        raw = line[5:].strip()
                        if raw == "[DONE]":
                            break
                        try:
                            chunk = json.loads(raw)
                            text = chunk["candidates"][0]["content"]["parts"][0]["text"]
                            yield text
                        except (json.JSONDecodeError, KeyError, IndexError):
                            continue


class OllamaCloudProvider:
    """Provider for Ollama Cloud & OpenAI-compatible endpoints."""

    def __init__(self, model_name: Optional[str] = None):
        self.api_key = settings.ollama_cloud_api_key
        self.base_url = (settings.ollama_cloud_base_url or "https://api.ollama.com/v1").rstrip("/")
        self.model = model_name or settings.ollama_cloud_model_name or "glm-5.3-flash:cloud"

    async def generate(
        self,
        messages: List[Dict],
        system_prompt: Optional[str] = None,
        temperature: float = 0.3,
        max_tokens: int = 2048,
    ) -> str:
        url = f"{self.base_url}/chat/completions"
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        formatted_messages = []
        if system_prompt:
            formatted_messages.append({"role": "system", "content": system_prompt})
        formatted_messages.extend(messages)

        body = {
            "model": self.model,
            "messages": formatted_messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }

        async with httpx.AsyncClient(timeout=60.0) as client:
            r = await client.post(url, headers=headers, json=body)
            r.raise_for_status()
            data = r.json()
            return data["choices"][0]["message"]["content"]

    async def stream(
        self,
        messages: List[Dict],
        system_prompt: Optional[str] = None,
        temperature: float = 0.3,
        max_tokens: int = 2048,
    ) -> AsyncIterator[str]:
        if not self.api_key or not settings.ollama_cloud_base_url:
            logger.warning(f"Ollama Cloud not fully configured, falling back to Gemini for model {self.model}")
            fallback = GeminiProvider(model_name="gemini-1.5-flash-latest")
            async for chunk in fallback.stream(messages, system_prompt, temperature, max_tokens):
                yield chunk
            return

        url = f"{self.base_url}/chat/completions"
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        formatted_messages = []
        if system_prompt:
            formatted_messages.append({"role": "system", "content": system_prompt})
        formatted_messages.extend(messages)

        body = {
            "model": self.model,
            "messages": formatted_messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
        }

        try:
            async with httpx.AsyncClient(timeout=120.0) as client:
                async with client.stream("POST", url, headers=headers, json=body) as response:
                    response.raise_for_status()
                    async for line in response.aiter_lines():
                        if line.startswith("data:"):
                            raw = line[5:].strip()
                            if raw == "[DONE]":
                                break
                            try:
                                chunk = json.loads(raw)
                                delta = chunk["choices"][0]["delta"].get("content", "")
                                if delta:
                                    yield delta
                            except (json.JSONDecodeError, KeyError, IndexError):
                                continue
        except Exception as e:
            logger.error(f"Ollama Cloud stream failed: {e}. Falling back to Gemini.")
            fallback = GeminiProvider(model_name="gemini-1.5-flash-latest")
            async for chunk in fallback.stream(messages, system_prompt, temperature, max_tokens):
                yield chunk


def get_llm_provider(model_name: Optional[str] = None):
    model = (model_name or settings.gemini_model_name).lower()
    if "glm" in model or "ollama" in model or "llama" in model or "cloud" in model:
        return OllamaCloudProvider(model_name=model_name)
    return GeminiProvider(model_name=model_name)
