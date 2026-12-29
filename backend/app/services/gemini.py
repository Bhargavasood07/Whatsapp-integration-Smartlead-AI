"""Gemini structured output & 768-dim embedding service using google-genai SDK."""

import asyncio
import json
import logging
import math
from typing import Any

from google import genai
from google.genai import types

from app.config import settings
from app.schemas import GeminiAnalysis

logger = logging.getLogger(__name__)

SYSTEM_INSTRUCTION = """You are the background WhatsApp lead & conversation analyst for O-Mission Crafting.
Your job is to classify the customer's message, detect sentiment, extract concise topic keywords, extract lead details/requirements, and (when requested) draft a grounded reply.

Strict rules:
1. Classify intent accurately (greeting, faq, shipping, hours, catalog, delivery_areas, pricing, quote, discount, custom_order, delivery_date, complaint, payment, refund, human_request, abuse, other).
2. Classify sentiment accurately as one of: positive, neutral, negative, urgent.
3. Extract 2 to 5 concise lowercase keywords describing the customer's inquiry (e.g., ["wedding boxes", "gold foil", "50 units", "upi"]).
4. Answer/draft ONLY from the Approved Business Facts provided. NEVER invent prices, discounts, stock, return terms, or delivery dates.
5. Mention fact IDs you relied on in used_fact_ids.
"""


def normalize_vector(values: list[float]) -> list[float]:
    """L2-normalize truncated MRL embeddings (recommended for cosine similarity at 768 dims)."""
    norm = math.sqrt(sum(v * v for v in values))
    if norm == 0.0:
        return values
    return [v / norm for v in values]


def _format_facts(facts: list[dict[str, Any]]) -> str:
    if not facts:
        return "(No matching approved facts found. Do NOT invent business details; set needs_human=true.)"
    lines = []
    for f in facts:
        lines.append(
            f"[FACT id={f.get('id')} category={f.get('category')}] {f.get('title')}: {f.get('content')}"
        )
    return "\n".join(lines)


def _format_history(messages: list[dict[str, Any]]) -> str:
    if not messages:
        return "(No prior messages)"
    lines = []
    for m in messages:
        role = "Customer" if m.get("direction") == "inbound" else "O-Mission Crafting"
        lines.append(f"{role}: {m.get('body', '')}")
    return "\n".join(lines)


def _format_style_examples(examples: list[dict[str, Any]]) -> str:
    if not examples:
        return "(No historical style examples yet)"
    return "\n".join(f"- {e.get('body', '')[:300]}" for e in examples[:5])


class GeminiService:
    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        embedding_model: str | None = None,
        embedding_dimensions: int | None = None,
        max_retries: int = 3,
    ) -> None:
        self.api_key = settings.gemini_api_key if api_key is None else api_key
        self.model = settings.gemini_model if model is None else model
        self.embedding_model = (
            settings.gemini_embedding_model if embedding_model is None else embedding_model
        )
        self.embedding_dimensions = (
            settings.gemini_embedding_dimensions
            if embedding_dimensions is None
            else embedding_dimensions
        )
        self.max_retries = max_retries
        self._client: genai.Client | None = None

    def _get_client(self) -> genai.Client:
        if not self.api_key:
            raise RuntimeError("GEMINI_API_KEY is not configured.")
        if self._client is None:
            self._client = genai.Client(api_key=self.api_key)
        return self._client

    def embed_text_sync(self, text: str, task_type: str = "RETRIEVAL_DOCUMENT") -> list[float]:
        client = self._get_client()
        response = client.models.embed_content(
            model=self.embedding_model,
            contents=text,
            config=types.EmbedContentConfig(
                output_dimensionality=self.embedding_dimensions,
                task_type=task_type,
            ),
        )
        values = list(response.embeddings[0].values)
        return normalize_vector(values)

    async def embed_text(self, text: str, task_type: str = "RETRIEVAL_DOCUMENT") -> list[float]:
        last_exc: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            try:
                return await asyncio.to_thread(self.embed_text_sync, text, task_type)
            except Exception as exc:
                last_exc = exc
                if attempt == self.max_retries:
                    break
                delay = 2 ** (attempt - 1)
                logger.warning("Gemini embed attempt %d failed (%s); retrying in %ds", attempt, type(exc).__name__, delay)
                await asyncio.sleep(delay)
        raise RuntimeError(f"Gemini embedding failed: {last_exc}")

    def _analyze_sync(
        self,
        incoming_text: str,
        facts: list[dict[str, Any]],
        recent_messages: list[dict[str, Any]],
        style_examples: list[dict[str, Any]],
        customer_memory: dict[str, Any] | None,
    ) -> GeminiAnalysis:
        client = self._get_client()
        mem_text = json.dumps(customer_memory or {}, default=str)
        prompt = (
            f"### Approved Business Facts\n{_format_facts(facts)}\n\n"
            f"### Owner Style Examples (tone only, NOT prices/policies)\n{_format_style_examples(style_examples)}\n\n"
            f"### Customer Memory\n{mem_text}\n\n"
            f"### Last 10 Messages\n{_format_history(recent_messages)}\n\n"
            f"### Latest Customer Message\n{incoming_text}\n\n"
            "Return the structured JSON analysis and draft reply."
        )
        response = client.models.generate_content(
            model=self.model,
            contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM_INSTRUCTION,
                response_mime_type="application/json",
                response_schema=GeminiAnalysis,
                temperature=0.2,
            ),
        )
        if getattr(response, "parsed", None) is not None and isinstance(
            response.parsed, GeminiAnalysis
        ):
            return response.parsed
        return GeminiAnalysis.model_validate_json(response.text)

    async def analyze_message(
        self,
        incoming_text: str,
        facts: list[dict[str, Any]],
        recent_messages: list[dict[str, Any]],
        style_examples: list[dict[str, Any]] | None = None,
        customer_memory: dict[str, Any] | None = None,
    ) -> GeminiAnalysis:
        last_exc: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            try:
                return await asyncio.to_thread(
                    self._analyze_sync,
                    incoming_text,
                    facts,
                    recent_messages,
                    style_examples or [],
                    customer_memory,
                )
            except Exception as exc:
                last_exc = exc
                if attempt == self.max_retries:
                    break
                delay = 2 ** (attempt - 1)
                logger.warning("Gemini generate attempt %d failed (%s); retrying in %ds", attempt, type(exc).__name__, delay)
                await asyncio.sleep(delay)
        raise RuntimeError(f"Gemini analysis failed: {last_exc}")


gemini_service = GeminiService()
