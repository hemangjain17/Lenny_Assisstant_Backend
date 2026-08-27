"""
Phase 5: Pi Agent Orchestration Layer
Pi acts as the agentic reasoning layer on top of Gemini.
It uses Gemini API with a multi-turn tool-use loop (bounded iterations).
Pi can decide to: retrieve more context, decompose sub-queries, or finalize an answer.
"""
import json
import logging
from typing import List, Dict, AsyncIterator, Optional

from app.core.config import settings
from app.agents.llm_provider import get_llm_provider
from app.agents.query_classifier import classify_query, QueryType
from app.retrieval.retriever import Retriever
from app.agents.skills.ship30 import generate_ship30_essay
from app.agents.skills.artifact import generate_general_artifact
from pathlib import Path

logger = logging.getLogger(__name__)

# Load system prompt
PROMPT_PATH = Path(__file__).parent / "prompts" / "system.md"
PI_SYSTEM_PROMPT = PROMPT_PATH.read_text(encoding="utf-8") if PROMPT_PATH.exists() else "You are Lenny's Growth Assistant."

CONTEXT_TEMPLATE = """
## Retrieved Context (from Lenny's Podcast transcripts)

{context_blocks}

---
Answer the user's question based solely on the above context.
"""


def _format_context(chunks: List[Dict]) -> str:
    blocks = []
    for i, chunk in enumerate(chunks, 1):
        episode = chunk.get("episode", {})
        guest = episode.get("guest") or chunk.get("speaker") or "Unknown"
        title = episode.get("title", "")
        yt_url = episode.get("youtube_url", "")
        ts = chunk.get("start_timestamp", "")
        
        # Build clickable YouTube link if we have a timestamp
        if yt_url and ts:
            try:
                # Convert timestamp like "01:23:45" to seconds for YT
                parts = ts.split(':')
                seconds = 0
                if len(parts) == 3:
                    seconds = int(parts[0])*3600 + int(parts[1])*60 + float(parts[2])
                elif len(parts) == 2:
                    seconds = int(parts[0])*60 + float(parts[1])
                yt_link = f"[Watch here]({yt_url}&t={int(seconds)}s)"
            except:
                yt_link = f"[Watch here]({yt_url})"
        elif yt_url:
            yt_link = f"[Watch here]({yt_url})"
        else:
            yt_link = ""
            
        content = chunk.get("content", "").strip()
        blocks.append(
            f"### [{i}] {guest} — {title} {f'({ts})' if ts else ''} {yt_link}\n{content}"
        )
    return "\n\n".join(blocks)


class PiOrchestrator:
    """
    Bounded agentic loop (max MAX_AGENT_ITERATIONS).
    Each iteration:
      1. Classify / re-classify query
      2. Retrieve relevant context
      3. Generate or stream response
    For complex/artifact queries, a second retrieval pass with a decomposed
    sub-query may be triggered before final generation.
    """

    def __init__(self, model_name: Optional[str] = None):
        self.llm = get_llm_provider(model_name=model_name)
        self.model_name = model_name
        self.retriever = Retriever()
        self.max_iterations = settings.max_agent_iterations
        self.last_retrieved_chunks: List[Dict] = []

    async def run(
        self,
        query: str,
        history: List[Dict],
        session_id: str,
    ) -> AsyncIterator[str]:
        """
        Async generator that streams the final LLM response token by token.
        Yields SSE-compatible text chunks or status JSON strings.
        """
        # Step 1: Classify query
        yield json.dumps({"type": "status", "stage": "intent", "label": "Analyzing query intent & strategy..."})
        classification = await classify_query(query, model_name=self.model_name)
        query_type = classification["type"]
        logger.info(f"Query classified as: {query_type} (conf={classification['confidence']:.2f})")

        # Step 2: Short-circuit chitchat (no retrieval)
        if query_type == QueryType.CHITCHAT:
            async for token in self.llm.stream(
                messages=[*history, {"role": "user", "content": query}],
                system_prompt="You are a helpful assistant. Respond warmly and briefly.",
            ):
                yield token
            return

        # Step 3: First retrieval pass
        yield json.dumps({"type": "status", "stage": "search", "label": f"Searching transcript database for '{query[:40]}...'"})
        retrieval = await self.retriever.retrieve(query)
        chunks = retrieval["chunks"]
        self.last_retrieved_chunks = chunks
        logger.info(f"Retrieved {len(chunks)} chunks for query")

        results_summary = []
        for c in chunks[:5]:
            ep = c.get("episode", {})
            guest = ep.get("guest") or c.get("speaker") or "Lenny's Podcast"
            title = ep.get("title", "Episode")
            yt_url = ep.get("youtube_url", "")
            results_summary.append({"guest": guest, "title": title, "url": yt_url})

        yield json.dumps({
            "type": "status", 
            "stage": "results", 
            "label": f"Found {len(chunks)} relevant excerpts from {len(results_summary)} guest discussions",
            "results": results_summary
        })

        # Step 4: For COMPLEX queries, do a second retrieval pass with a rewritten sub-query
        if query_type in (QueryType.COMPLEX, QueryType.ARTIFACT) and self.max_iterations > 1:
            yield json.dumps({"type": "status", "stage": "synthesis", "label": "Synthesizing cross-episode insights..."})
            rewritten = await self._rewrite_query(query, chunks)
            if rewritten and rewritten != query:
                logger.info(f"Second retrieval pass with rewritten query: {rewritten}")
                second_retrieval = await self.retriever.retrieve(rewritten)
                # Merge and de-duplicate by chunk id
                seen = {c["id"] for c in chunks}
                for c in second_retrieval["chunks"]:
                    if c["id"] not in seen:
                        chunks.append(c)
                        seen.add(c["id"])

        # Step 5: Route to specialized skills if needed
        q_lower = query.lower()
        is_ship30_query = any(kw in q_lower for kw in ["ship 30", "ship30", "essay"])
        is_artifact_query = (
            query_type == QueryType.ARTIFACT 
            or is_ship30_query 
            or any(kw in q_lower for kw in ["artifact", "newsletter", "playbook", "table", "guide", "report", "template", "document"])
        )

        if is_ship30_query:
            logger.info(f"Routing to Ship30 Skill using model {self.model_name}")
            yield json.dumps({"type": "status", "stage": "building", "label": "Generating Ship 30 for 30 Essay Artifact..."})
            async for token in generate_ship30_essay(query, chunks, history, model_name=self.model_name):
                yield token
            return
            
        if is_artifact_query:
            logger.info(f"Routing to General Artifact Skill using model {self.model_name}")
            yield json.dumps({"type": "status", "stage": "building", "label": "Generating Structured Artifact..."})
            async for token in generate_general_artifact(query, chunks, history, model_name=self.model_name):
                yield token
            return

        # Step 6: Normal generation for SIMPLE / COMPLEX
        yield json.dumps({"type": "status", "stage": "thinking", "label": "Formulating grounded response..."})
        context_str = _format_context(chunks)
        augmented_user_msg = CONTEXT_TEMPLATE.format(context_blocks=context_str) + f"\n\n**Question:** {query}"

        messages = [
            *history,
            {"role": "user", "content": augmented_user_msg},
        ]

        # Step 6: Stream final answer
        async for token in self.llm.stream(
            messages=messages,
            system_prompt=PI_SYSTEM_PROMPT,
            temperature=0.3,
            max_tokens=3000 if query_type == QueryType.ARTIFACT else 1500,
        ):
            yield token

    async def _rewrite_query(self, original_query: str, initial_chunks: List[Dict]) -> Optional[str]:
        """
        Uses a lightweight LLM call to rewrite the query for a second retrieval pass,
        informed by what the first pass found.
        """
        if not initial_chunks:
            return None

        context_summary = "; ".join(
            chunk.get("episode", {}).get("guest", "Unknown") for chunk in initial_chunks[:3]
        )
        rewrite_prompt = (
            f"Original question: {original_query}\n"
            f"Initial retrieval found context from: {context_summary}\n\n"
            "Write ONE alternative search query that would find DIFFERENT but COMPLEMENTARY context. "
            "Return ONLY the rewritten query string, nothing else."
        )

        try:
            return await self.llm.generate(
                messages=[{"role": "user", "content": rewrite_prompt}],
                temperature=0.2,
                max_tokens=80,
            )
        except Exception as e:
            logger.warning(f"Query rewrite failed: {e}")
            return None
