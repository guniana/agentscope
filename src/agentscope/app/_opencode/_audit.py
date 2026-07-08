# -*- coding: utf-8 -*-
"""Audit logger for the OpenCode Bridge.

Records all tool calls, permission decisions, and security-relevant
events to a structured JSON log file.  Each entry is a single JSON
object on its own line (JSON Lines / NDJSON format) for easy ingestion
by log analysis tools.

Log rotation: when the current log file exceeds ``max_file_size``
bytes, it is renamed to ``<name>.<timestamp>.log`` and a new file
is started.
"""

import asyncio
import json
import logging
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)


@dataclass
class AuditEntry:
    """A single audit log entry.

    Attributes:
        timestamp: ISO 8601 UTC timestamp.
        session_id: AgentScope session ID.
        event_type: Type of audited event (``tool_call``, ``permission``,
            ``security``, ``lifecycle``).
        tool_name: Name of the tool being called (empty for non-tool events).
        tool_args: Arguments passed to the tool (empty dict for non-tool events).
        decision: Permission decision (``allow``, ``deny``, ``ask``).
        reason: Human-readable explanation for the decision.
        extra: Additional context-specific fields.
    """

    timestamp: str
    session_id: str
    event_type: str
    tool_name: str = ""
    tool_args: dict = field(default_factory=dict)
    decision: str = ""
    reason: str = ""
    extra: dict = field(default_factory=dict)


class AuditLogger:
    """Structured audit logger that writes JSON Lines to a file.

    Thread-safe via an :class:`asyncio.Lock`.  Log files are rotated
    when they exceed ``max_file_size`` bytes.
    """

    def __init__(
        self,
        log_dir: str,
        *,
        max_file_size: int = 10_000_000,
    ) -> None:
        """Initialize the audit logger.

        Args:
            log_dir: Directory for audit log files. Created if missing.
            max_file_size: Maximum bytes before log rotation (default 10MB).
        """
        self._log_dir = Path(log_dir).resolve()
        self._log_dir.mkdir(parents=True, exist_ok=True)
        self._max_file_size = max_file_size
        self._lock = asyncio.Lock()
        self._current_file: Path = self._log_dir / "opencode-audit.log"
        logger.info("AuditLogger initialized: %s", self._log_dir)

    @property
    def log_dir(self) -> Path:
        """The audit log directory."""
        return self._log_dir

    async def log(self, entry: AuditEntry) -> None:
        """Write an audit entry to the log file.

        Args:
            entry: The audit entry to write.
        """
        line = json.dumps(asdict(entry), ensure_ascii=False) + "\n"
        async with self._lock:
            await self._maybe_rotate()
            with open(self._current_file, "a", encoding="utf-8") as f:
                f.write(line)

    async def log_tool_call(
        self,
        session_id: str,
        tool_name: str,
        tool_args: dict,
        decision: str,
        reason: str = "",
        **extra: object,
    ) -> None:
        """Convenience method for logging a tool call permission decision.

        Args:
            session_id: AgentScope session ID.
            tool_name: Name of the tool.
            tool_args: Arguments passed to the tool.
            decision: Permission decision (``allow``, ``deny``, ``ask``).
            reason: Optional explanation.
            **extra: Additional context fields.
        """
        entry = AuditEntry(
            timestamp=datetime.now(timezone.utc).isoformat(),
            session_id=session_id,
            event_type="tool_call",
            tool_name=tool_name,
            tool_args=tool_args,
            decision=decision,
            reason=reason,
            extra=dict(extra),
        )
        await self.log(entry)

    async def log_security(
        self,
        session_id: str,
        event: str,
        reason: str = "",
        **extra: object,
    ) -> None:
        """Log a security-relevant event.

        Args:
            session_id: AgentScope session ID.
            event: Security event type (e.g. ``blacklist_hit``).
            reason: Explanation.
            **extra: Additional context fields.
        """
        entry = AuditEntry(
            timestamp=datetime.now(timezone.utc).isoformat(),
            session_id=session_id,
            event_type="security",
            reason=reason,
            extra={"event": event, **extra},
        )
        await self.log(entry)

    async def _maybe_rotate(self) -> None:
        """Rotate the log file if it exceeds the max size."""
        try:
            if not self._current_file.exists():
                return
            size = self._current_file.stat().st_size
            if size < self._max_file_size:
                return
        except OSError:
            return

        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        rotated = self._log_dir / f"opencode-audit.{ts}.log"
        try:
            os.rename(self._current_file, rotated)
            logger.info("Audit log rotated: %s", rotated.name)
        except OSError:
            logger.warning("Failed to rotate audit log", exc_info=True)
