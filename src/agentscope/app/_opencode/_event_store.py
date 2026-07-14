# -*- coding: utf-8 -*-
"""Event persistence and replay for OpenCode Bridge.

Stores both raw A2A SSE events and mapped AgentEvents in per-session
replay logs.  Supports SSE resume via event ID cursors and provides
query capabilities for the admin dashboard.

Event logs use the MessageBus replay log primitive (``log_append`` /
``log_read``), which maps to Redis Streams in production and an
in-memory deque in single-process mode.
"""
import logging
from typing import Any

from ..message_bus import MessageBus, MessageBusKeys

logger = logging.getLogger(__name__)


class EventStore:
    """Persists OpenCode Bridge events for replay and querying.

    Two logs per session:

    - **Mapped events**: AgentEvents published to the session event
      stream (already done by ``_publish_event`` / ``log_append``).
    - **Raw A2A events**: Raw A2A SSE events stored for debugging and
      audit (new in L2-3).

    Both logs support cursor-based replay via ``log_read(since=...)``,
    enabling SSE resume with the ``Last-Event-ID`` header.
    """

    def __init__(self, message_bus: MessageBus) -> None:
        """Initialize the event store.

        Args:
            message_bus: The message bus for replay log operations.
        """
        self._bus = message_bus

    async def append_raw(
        self,
        session_id: str,
        a2a_event: dict[str, Any],
    ) -> str:
        """Append a raw A2A SSE event to the session's raw event log.

        Args:
            session_id: AgentScope session ID.
            a2a_event: Raw A2A SSE event dict (JSON-RPC notification).

        Returns:
            Transport-level entry ID (cursor for replay).
        """
        key = MessageBusKeys.opencode_raw_events(session_id)
        return await self._bus.log_append(
            key,
            a2a_event,
            max_len=MessageBusKeys.SESSION_REPLAY_MAX_LEN,
        )

    async def replay(
        self,
        session_id: str,
        since: str | None = None,
        max_count: int = 1000,
    ) -> list[tuple[str, dict]]:
        """Replay mapped AgentEvents from a session's event log.

        Args:
            session_id: AgentScope session ID.
            since: Cursor (entry ID) to start after. ``None`` starts
                from the beginning.
            max_count: Maximum number of entries to return.

        Returns:
            List of ``(entry_id, event_dict)`` tuples.
        """
        key = MessageBusKeys.session_events(session_id)
        return await self._bus.log_read(
            key,
            since=since,
            max_count=max_count,
        )

    async def replay_raw(
        self,
        session_id: str,
        since: str | None = None,
        max_count: int = 1000,
    ) -> list[tuple[str, dict]]:
        """Replay raw A2A events from a session's raw event log.

        Args:
            session_id: AgentScope session ID.
            since: Cursor to start after.
            max_count: Maximum number of entries.

        Returns:
            List of ``(entry_id, raw_event_dict)`` tuples.
        """
        key = MessageBusKeys.opencode_raw_events(session_id)
        return await self._bus.log_read(
            key,
            since=since,
            max_count=max_count,
        )

    async def get_event(
        self,
        session_id: str,
        event_id: str,
    ) -> dict[str, Any] | None:
        """Get a single event by ID from the session's event log.

        Args:
            session_id: AgentScope session ID.
            event_id: Transport-level entry ID.

        Returns:
            The event dict, or ``None`` if not found.
        """
        events = await self.replay(session_id, since=None, max_count=1000)
        for eid, evt in events:
            if eid == event_id:
                return evt
        return None
