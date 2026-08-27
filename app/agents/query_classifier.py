"""
Phase 5: Query Classifier
Classifies user queries to determine retrieval strategy and response type.
Uses lightweight Gemini call with a small prompt.
"""
import json
import logging
from enum import Enum
from typing import Dict

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)

GEMINI_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    "{model}:generateContent?key={key}"
)


class QueryType(str, Enum):
    SIMPLE = "simple"        # Single-episode factual lookup
    COMPLEX = "complex"      # Multi-episode synthesis / comparison
    ARTIFACT = "artifact"    # Requests a structured output (table, essay, newsletter)
    CHITCHAT = "chitchat"    # Greeting / off-topic, no retrieval needed


CLASSIFICATION_SYSTEM = """
You are a query router for a podcast knowledge base assistant.
Classify the user query into ONE of these types and return ONLY valid JSON:

- simple: direct factual question about what a guest said
- complex: comparison across multiple guests, synthesis, or strategic analysis
- artifact: request for a structured output like an essay, Ship 30 for 30, newsletter, table, report, or plan
- chitchat: greeting, thanks, off-topic, or query that doesn't need podcast knowledge

Note: If the user asks to write, create, generate, or turn content into an essay, Ship 30, newsletter, table, report, or document, you MUST classify it as "artifact".

Response format (JSON only, no markdown):
{"type": "<type>", "confidence": 0.0-1.0, "reason": "<one sentence>"}
"""


async def classify_query(query: str, model_name: str = None) -> Dict:
    """
    Returns a dict: { type: QueryType, confidence: float, reason: str }
    Falls back to "complex" on API error.
    """
    classifier_model = model_name or settings.gemini_model_name
    url = GEMINI_URL.format(model=classifier_model, key=settings.gemini_api_key)

    if not settings.gemini_api_key:
        return {"type": QueryType.COMPLEX, "confidence": 0.5, "reason": "No API key, defaulting to complex"}

    body = {
        "contents": [{"role": "user", "parts": [{"text": query}]}],
        "systemInstruction": {"parts": [{"text": CLASSIFICATION_SYSTEM}]},
        "generationConfig": {"temperature": 0.0, "maxOutputTokens": 128},
    }

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.post(url, json=body)
            r.raise_for_status()
        raw_text = r.json()["candidates"][0]["content"]["parts"][0]["text"]
        result = json.loads(raw_text.strip())
        result["type"] = QueryType(result.get("type", "complex"))
        return result
    except Exception as e:
        logger.warning(f"Query classification failed: {e}. Defaulting to complex.")
        return {"type": QueryType.COMPLEX, "confidence": 0.5, "reason": "Classification failed"}
