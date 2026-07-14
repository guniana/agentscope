# -*- coding: utf-8 -*-
"""Context injection for the OpenCode Bridge (L2-5).

Retrieves conversation history and RAG context from AgentScope's
storage and knowledge-base infrastructure, then injects them as
a system-prompt prefix into the A2A message sent to opencode-a2a.

Architecture::

    OpenCodeContextInjector (composite)
        ├── MemoryContextInjector  — Storage.list_messages()
        ├── RAGContextInjector     — KnowledgeBase.search()
        └── custom injectors       — user-supplied

All retrieval is **non-critical**: failures are logged at DEBUG
level and never interrupt the streaming flow.
"""
import logging
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ...rag.knowledge_base_manager._base import KnowledgeBaseManagerBase
    from ..storage import StorageBase

logger = logging.getLogger(__name__)

# Default XML-like tags for context wrapping
_HISTORY_OPEN = "<conversation_history>"
_HISTORY_CLOSE = "</conversation_history>"
_RAG_OPEN = "<retrieved_context>"
_RAG_CLOSE = "</retrieved_context>"


@dataclass
class ContextSnippet:
    """A single context snippet assembled for injection.

    Attributes:
        source: Origin label (``"history"``, ``"rag"``, ``"custom"``).
        text: The formatted context text.
        metadata: Extra debugging info (counts, scores, etc.).
    """

    source: str
    text: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class InjectionResult:
    """Result of context injection.

    Attributes:
        parts: A2A message parts (``{"text": "..."}``) to prepend.
        snippets: The assembled snippets for audit/debugging.
    """

    parts: list[dict[str, Any]] = field(default_factory=list)
    snippets: list[ContextSnippet] = field(default_factory=list)

    @property
    def has_context(self) -> bool:
        """Whether any context was produced."""
        return bool(self.parts)


class ContextInjector(ABC):
    """Abstract base for context injectors."""

    @abstractmethod
    async def inject(
        self,
        session_id: str,
        user_text: str,
        message: dict[str, Any],
        *,
        user_id: str = "",
        agent_id: str = "",
    ) -> InjectionResult:
        """Retrieve and assemble context for injection.

        Args:
            session_id: AgentScope session ID.
            user_text: Plain text of the user's message.
            message: The A2A message dict (read-only).
            user_id: Owner user ID (for storage access).
            agent_id: Agent ID (for storage access).

        Returns:
            `InjectionResult`: Parts to prepend and snippets for audit.
        """


class MemoryContextInjector(ContextInjector):
    """Inject conversation history from AgentScope Storage.

    Retrieves recent messages from the session's message list and
    formats them as a conversation history prefix so opencode has
    context from prior turns.
    """

    def __init__(
        self,
        storage: "StorageBase",
        max_messages: int = 20,
    ) -> None:
        self._storage = storage
        self._max_messages = max_messages

    async def inject(
        self,
        session_id: str,
        user_text: str,
        message: dict[str, Any],
        *,
        user_id: str = "",
        agent_id: str = "",
    ) -> InjectionResult:
        if not user_id:
            return InjectionResult()
        try:
            msgs = await self._storage.list_messages(
                user_id,
                session_id,
                offset=0,
                limit=self._max_messages,
            )
        except Exception:
            logger.debug(
                "Memory context retrieval failed (non-critical)",
                exc_info=True,
            )
            return InjectionResult()

        lines: list[str] = []
        for msg in msgs:
            role = msg.role
            name = msg.name
            # Extract text from content blocks
            texts: list[str] = []
            for block in msg.content:
                text_val = getattr(block, "text", None)
                if text_val:
                    texts.append(text_val)
            text = " ".join(texts).strip()
            if not text:
                continue
            lines.append(f"[{role}] {name}: {text}")

        if not lines:
            return InjectionResult()

        history_text = "\n".join(lines)
        snippet = ContextSnippet(
            source="history",
            text=history_text,
            metadata={"message_count": len(lines)},
        )
        return InjectionResult(
            parts=[
                {"text": f"{_HISTORY_OPEN}\n{history_text}\n{_HISTORY_CLOSE}"},
            ],
            snippets=[snippet],
        )


class RAGContextInjector(ContextInjector):
    """Inject RAG context from AgentScope KnowledgeBase.

    Retrieves relevant documents from knowledge bases attached to
    the session (via ``SessionKnowledgeConfig``) and formats them
    as a retrieved-context prefix.
    """

    def __init__(
        self,
        knowledge_base_manager: "KnowledgeBaseManagerBase",
        storage: "StorageBase",
        top_k: int = 5,
        score_threshold: float | None = None,
    ) -> None:
        self._kbm = knowledge_base_manager
        self._storage = storage
        self._default_top_k = top_k
        self._default_score_threshold = score_threshold

    async def inject(
        self,
        session_id: str,
        user_text: str,
        message: dict[str, Any],
        *,
        user_id: str = "",
        agent_id: str = "",
    ) -> InjectionResult:
        if not user_id or not agent_id:
            return InjectionResult()

        # Get session record to find attached knowledge bases
        try:
            session = await self._storage.get_session(
                user_id, agent_id, session_id,
            )
        except Exception:
            logger.debug(
                "Session lookup for RAG failed (non-critical)",
                exc_info=True,
            )
            return InjectionResult()

        if session is None:
            return InjectionResult()

        knowledge_config = session.config.knowledge_config
        if knowledge_config is None or not knowledge_config.knowledge_base_ids:
            return InjectionResult()

        # Get RAG parameters from session config
        params = knowledge_config.parameters or {}
        top_k = params.get("top_k", self._default_top_k)
        score_threshold = params.get(
            "score_threshold", self._default_score_threshold,
        )

        # Search each knowledge base
        all_results: list[Any] = []
        for kb_id in knowledge_config.knowledge_base_ids:
            try:
                kb = await self._kbm.get_knowledge(user_id, kb_id)
                results = await kb.search(
                    queries=[user_text],
                    top_k=top_k,
                    score_threshold=score_threshold,
                )
                all_results.extend(results)
            except Exception:
                logger.debug(
                    "RAG search for KB %s failed (non-critical)",
                    kb_id,
                    exc_info=True,
                )

        if not all_results:
            return InjectionResult()

        # Format results — VectorSearchResult has .score, .document_id, .chunk
        lines: list[str] = []
        for i, result in enumerate(all_results, 1):
            score = getattr(result, "score", 0.0)
            doc_id = getattr(result, "document_id", "")
            chunk = getattr(result, "chunk", None)
            content_text = ""
            if chunk is not None:
                content = getattr(chunk, "content", None)
                if content is not None:
                    content_text = getattr(content, "text", "") or str(content)
            source = getattr(chunk, "source", "") if chunk else ""
            if content_text:
                header = f"[{i}] (score={score:.3f}"
                if doc_id:
                    header += f", doc={doc_id}"
                if source:
                    header += f", source={source}"
                header += ")"
                lines.append(f"{header}\n{content_text}")

        if not lines:
            return InjectionResult()

        rag_text = "\n\n".join(lines)
        snippet = ContextSnippet(
            source="rag",
            text=rag_text,
            metadata={
                "kb_count": len(knowledge_config.knowledge_base_ids),
                "result_count": len(all_results),
                "top_k": top_k,
            },
        )
        return InjectionResult(
            parts=[
                {"text": f"{_RAG_OPEN}\n{rag_text}\n{_RAG_CLOSE}"},
            ],
            snippets=[snippet],
        )


class OpenCodeContextInjector:
    """Composite context injector for the OpenCode Bridge.

    Combines memory (conversation history) and RAG (knowledge base)
    context injection.  The assembled context parts are prepended to
    the A2A message's ``parts`` list before sending to opencode-a2a.

    All retrieval is non-critical: failures are logged at DEBUG
    level and do not interrupt the streaming flow.

    Usage::

        injector = OpenCodeContextInjector(
            storage=storage,
            knowledge_base_manager=kbm,
            max_history_messages=20,
        )
        result = await injector.inject(
            session_id, user_text, message,
            user_id=user_id, agent_id=agent_id,
        )
        message = injector.apply(message, result)
    """

    def __init__(
        self,
        storage: "StorageBase | None" = None,
        knowledge_base_manager: "KnowledgeBaseManagerBase | None" = None,
        *,
        max_history_messages: int = 20,
        rag_top_k: int = 5,
        rag_score_threshold: float | None = None,
        custom_injectors: list[ContextInjector] | None = None,
    ) -> None:
        self._memory_injector: MemoryContextInjector | None = None
        self._rag_injector: RAGContextInjector | None = None
        self._custom_injectors: list[ContextInjector] = custom_injectors or []

        if storage is not None:
            self._memory_injector = MemoryContextInjector(
                storage,
                max_messages=max_history_messages,
            )
        if knowledge_base_manager is not None and storage is not None:
            self._rag_injector = RAGContextInjector(
                knowledge_base_manager,
                storage,
                top_k=rag_top_k,
                score_threshold=rag_score_threshold,
            )

    async def inject(
        self,
        session_id: str,
        user_text: str,
        message: dict[str, Any],
        *,
        user_id: str = "",
        agent_id: str = "",
    ) -> InjectionResult:
        """Retrieve and assemble context, returning parts to prepend."""
        all_snippets: list[ContextSnippet] = []
        all_parts: list[dict[str, Any]] = []

        # Memory context
        if self._memory_injector:
            try:
                result = await self._memory_injector.inject(
                    session_id,
                    user_text,
                    message,
                    user_id=user_id,
                    agent_id=agent_id,
                )
                all_snippets.extend(result.snippets)
                all_parts.extend(result.parts)
            except Exception:
                logger.debug(
                    "Memory injection failed (non-critical)",
                    exc_info=True,
                )

        # RAG context
        if self._rag_injector:
            try:
                result = await self._rag_injector.inject(
                    session_id,
                    user_text,
                    message,
                    user_id=user_id,
                    agent_id=agent_id,
                )
                all_snippets.extend(result.snippets)
                all_parts.extend(result.parts)
            except Exception:
                logger.debug(
                    "RAG injection failed (non-critical)",
                    exc_info=True,
                )

        # Custom injectors
        for injector in self._custom_injectors:
            try:
                result = await injector.inject(
                    session_id,
                    user_text,
                    message,
                    user_id=user_id,
                    agent_id=agent_id,
                )
                all_snippets.extend(result.snippets)
                all_parts.extend(result.parts)
            except Exception:
                logger.debug(
                    "Custom injection failed (non-critical)",
                    exc_info=True,
                )

        return InjectionResult(parts=all_parts, snippets=all_snippets)

    @staticmethod
    def apply(
        message: dict[str, Any],
        result: InjectionResult,
    ) -> dict[str, Any]:
        """Apply injection result to an A2A message.

        Prepends context parts to the message's ``parts`` list.
        Returns a new message dict (does not mutate the original).
        """
        if not result.has_context:
            return message
        msg = dict(message)
        existing_parts = msg.get("parts", [])
        msg["parts"] = list(result.parts) + list(existing_parts)
        return msg


# ------------------------------------------------------------------
# TTS hook (L2-5)
# ------------------------------------------------------------------

TTSHook = Callable[[str, str, str], Awaitable[None]]
"""Type alias for a TTS post-processing hook.

The hook receives ``(session_id, reply_id, text)`` — the full
concatenated text of the completed reply.  Implementations may
send the text to a TTS service and publish audio events back to
the MessageBus.

The hook is called after the streaming completes successfully
(``ReplyEndEvent`` with ``finished_reason="completed"``).  Any
exception is logged and swallowed (non-critical).
"""


async def _noop_tts_hook(
    session_id: str,
    reply_id: str,
    text: str,
) -> None:
    """Default no-op TTS hook."""
