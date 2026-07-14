# -*- coding: utf-8 -*-
"""Permission policy with enforce mode, rate limiting, and decision logging.

This module extends the basic :class:`PermissionProxy` (audit-only) with
three enforcement modes:

- **AUDIT** — log every tool call, never block (default, backward compatible)
- **ENFORCE** — deny blacklisted tool calls by cancelling the A2A task
- **ASK** — emit a permission request event for interactive approval

Additionally, the policy supports per-session rate limiting (max tool
calls per minute) and a queryable :class:`DecisionLog` backed by the
MessageBus replay log for the admin API.
"""

import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any

from ..message_bus import MessageBus, MessageBusKeys
from ._audit import AuditLogger
from ._permission import PermissionProxy, PermissionResult

logger = logging.getLogger(__name__)


class EnforceMode(StrEnum):
    """Permission enforcement mode.

    Attributes:
        AUDIT: Log all tool calls but never block them.
        ENFORCE: Actively deny blacklisted calls by cancelling the task.
        ASK: Emit a permission request event for human approval.
    """

    AUDIT = "audit"
    ENFORCE = "enforce"
    ASK = "ask"


@dataclass
class DecisionEntry:
    """A single permission decision record.

    Attributes:
        timestamp: ISO 8601 UTC timestamp.
        session_id: AgentScope session ID.
        task_id: A2A task ID (if available).
        tool_name: Name of the tool being called.
        tool_args: Arguments passed to the tool.
        decision: ``allow`` or ``deny``.
        reason: Human-readable explanation.
        mode: Enforcement mode at the time of the decision.
    """

    timestamp: str
    session_id: str
    task_id: str = ""
    tool_name: str = ""
    tool_args: dict = field(default_factory=dict)
    decision: str = ""
    reason: str = ""
    mode: str = "audit"


class DecisionLog:
    """Queryable permission decision log backed by MessageBus.

    Decisions are stored as replay-log entries (JSON dicts) in the
    MessageBus, enabling cursor-based queries from the admin API.
    """

    def __init__(self, message_bus: MessageBus) -> None:
        """Initialize the decision log.

        Args:
            message_bus: MessageBus for replay-log storage.
        """
        self._bus = message_bus

    async def record(
        self,
        session_id: str,
        tool_name: str,
        tool_args: dict[str, Any] | str,
        decision: str,
        reason: str,
        mode: str,
        task_id: str = "",
    ) -> str:
        """Record a permission decision.

        Args:
            session_id: AgentScope session ID.
            tool_name: Name of the tool.
            tool_args: Tool arguments.
            decision: ``allow`` or ``deny``.
            reason: Explanation for the decision.
            mode: Enforcement mode.
            task_id: A2A task ID (optional).

        Returns:
            The replay-log entry ID.
        """
        args_dict = (
            tool_args if isinstance(tool_args, dict) else {"_raw": str(tool_args)}
        )
        entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "session_id": session_id,
            "task_id": task_id,
            "tool_name": tool_name,
            "tool_args": args_dict,
            "decision": decision,
            "reason": reason,
            "mode": mode,
        }
        key = MessageBusKeys.opencode_decisions(session_id)
        return await self._bus.log_append(
            key, entry, max_len=MessageBusKeys.OC_DECISIONS_MAX_LEN,
        )

    async def query(
        self,
        session_id: str,
        *,
        since: str | None = None,
        max_count: int = 100,
    ) -> list[tuple[str, dict]]:
        """Query decisions for a session.

        Args:
            session_id: AgentScope session ID.
            since: Cursor (entry ID) to start after.
            max_count: Maximum entries to return.

        Returns:
            List of ``(entry_id, decision_dict)`` tuples.
        """
        key = MessageBusKeys.opencode_decisions(session_id)
        return await self._bus.log_read(key, since=since, max_count=max_count)

    async def stats(self, session_id: str) -> dict[str, Any]:
        """Return aggregate stats for a session's decisions.

        Args:
            session_id: AgentScope session ID.

        Returns:
            Dict with ``total``, ``allowed``, ``denied`` counts.
        """
        entries = await self.query(session_id, max_count=MessageBusKeys.OC_DECISIONS_MAX_LEN)
        total = len(entries)
        allowed = sum(1 for _, d in entries if d.get("decision") == "allow")
        denied = sum(1 for _, d in entries if d.get("decision") == "deny")
        return {
            "session_id": session_id,
            "total": total,
            "allowed": allowed,
            "denied": denied,
        }


class PermissionPolicy:
    """Enhanced permission proxy with enforce mode and rate limiting.

    Wraps :class:`PermissionProxy` and adds:

    - :class:`EnforceMode` selection (AUDIT / ENFORCE / ASK)
    - Per-session rate limiting (max tool calls per minute)
    - :class:`DecisionLog` for queryable decision history
    - Enforce callback for cancelling A2A tasks on denial
    """

    def __init__(
        self,
        audit_logger: AuditLogger,
        *,
        mode: EnforceMode = EnforceMode.AUDIT,
        blacklist: set[str] | None = None,
        allowlist: set[str] | None = None,
        rate_limit_per_min: int = 0,
        decision_log: DecisionLog | None = None,
    ) -> None:
        """Initialize the permission policy.

        Args:
            audit_logger: Audit logger for recording decisions.
            mode: Enforcement mode (default AUDIT).
            blacklist: Case-insensitive patterns to deny.
            allowlist: If provided, only listed tools are allowed.
            rate_limit_per_min: Max tool calls per minute per session
                (0 = unlimited).
            decision_log: Optional decision log for queryable history.
        """
        self._proxy = PermissionProxy(
            audit_logger,
            blacklist=blacklist,
            allowlist=allowlist,
        )
        self._mode = mode
        self._rate_limit_per_min = rate_limit_per_min
        self._decision_log = decision_log
        # Per-session sliding-window rate counters: session_id -> [timestamps]
        self._rate_counters: dict[str, list[float]] = {}

    @property
    def mode(self) -> EnforceMode:
        """Current enforcement mode."""
        return self._mode

    @property
    def proxy(self) -> PermissionProxy:
        """Underlying PermissionProxy."""
        return self._proxy

    @property
    def decision_log(self) -> DecisionLog | None:
        """The decision log, if configured."""
        return self._decision_log

    def _check_rate_limit(self, session_id: str) -> bool:
        """Check if the session has exceeded its rate limit.

        Returns:
            ``True`` if within limit, ``False`` if exceeded.
        """
        if self._rate_limit_per_min <= 0:
            return True

        now = time.monotonic()
        window_start = now - 60.0

        # Get or create counter list
        timestamps = self._rate_counters.setdefault(session_id, [])

        # Prune old entries
        self._rate_counters[session_id] = [
            t for t in timestamps if t > window_start
        ]
        timestamps = self._rate_counters[session_id]

        if len(timestamps) >= self._rate_limit_per_min:
            return False

        timestamps.append(now)
        return True

    def check(
        self,
        tool_name: str,
        tool_args: dict[str, Any] | str,
        *,
        session_id: str = "",
    ) -> PermissionResult:
        """Check a tool call against all policy rules.

        1. Rate limit check (if configured)
        2. Blacklist/allowlist check via :class:`PermissionProxy`

        Args:
            tool_name: Name of the tool.
            tool_args: Tool arguments.
            session_id: Session ID for rate limiting.

        Returns:
            :class:`PermissionResult` with the decision.
        """
        # Rate limit check
        if session_id and not self._check_rate_limit(session_id):
            return PermissionResult(
                allowed=False,
                reason=f"Rate limit exceeded ({self._rate_limit_per_min}/min)",
                decision="deny",
            )

        # Delegate to PermissionProxy for blacklist/allowlist
        return self._proxy.check_tool_call(tool_name, tool_args)

    async def enforce(
        self,
        session_id: str,
        tool_name: str,
        tool_args: dict[str, Any] | str,
        *,
        task_id: str = "",
        cancel_callback: Callable[[], Awaitable[None]] | None = None,
    ) -> PermissionResult:
        """Check, log, and optionally enforce a tool call permission.

        In ENFORCE mode, denied tool calls trigger the ``cancel_callback``
to cancel the A2A task.  In AUDIT mode, denials are logged but not
        enforced.  In ASK mode, denials are logged and the caller is
        expected to handle interactive approval.

        Args:
            session_id: AgentScope session ID.
            tool_name: Name of the tool.
            tool_args: Tool arguments.
            task_id: A2A task ID (for logging and cancellation).
            cancel_callback: Async callback to cancel the A2A task
                when enforcement is triggered.

        Returns:
            :class:`PermissionResult` with the final decision.
        """
        result = self.check(tool_name, tool_args, session_id=session_id)

        # Record in decision log (non-critical)
        if self._decision_log:
            try:
                await self._decision_log.record(
                    session_id=session_id,
                    tool_name=tool_name,
                    tool_args=tool_args,
                    decision=result.decision,
                    reason=result.reason,
                    mode=self._mode.value,
                    task_id=task_id,
                )
            except Exception:
                logger.debug("Decision log record failed (non-critical)", exc_info=True)

        # Audit log via PermissionProxy
        await self._proxy.audit_tool_call(
            session_id=session_id,
            tool_name=tool_name,
            tool_args=tool_args,
            result=result,
        )

        # Enforce: cancel task if denied in ENFORCE mode
        if not result.allowed and self._mode == EnforceMode.ENFORCE:
            if cancel_callback:
                try:
                    await cancel_callback()
                    logger.warning(
                        "Tool call enforced-deny: cancelled task %s "
                        "[session=%s tool=%s reason=%s]",
                        task_id, session_id, tool_name, result.reason,
                    )
                except Exception:
                    logger.debug(
                        "Enforce cancel_callback failed (non-critical)",
                        exc_info=True,
                    )

        return result
