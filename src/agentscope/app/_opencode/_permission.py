# -*- coding: utf-8 -*-
"""Permission proxy for the OpenCode Bridge.

The proxy sits between the A2A SSE event stream and the AgentScope
event bus, auditing every tool call that opencode attempts to execute.
Dangerous tool calls matching the blacklist are denied and logged as
security events.

Blacklist entries are matched as case-insensitive substrings against
the tool name + stringified arguments.  For example:

- ``"rm -rf /"`` matches any bash command containing ``rm -rf /``
- ``"sudo"`` matches any command containing ``sudo``
- ``"chmod 777"`` matches any command containing ``chmod 777``

The proxy also supports an ``allowlist`` mode where only explicitly
allowed tools can execute — useful for restrictive deployments.
"""

import logging
from dataclasses import dataclass
from typing import Any

from ._audit import AuditLogger

logger = logging.getLogger(__name__)

# Default blacklist — patterns that are always denied
DEFAULT_BLACKLIST: set[str] = {
    "rm -rf /",
    "rm -rf ~",
    "rm -rf *",
    "sudo ",
    "chmod 777",
    "dd if=",
    "mkfs",
    "shutdown",
    "reboot",
    "halt",
    "init 0",
    "init 6",
    ":(){:|:&};:",
    "> /dev/sda",
    "mv / ",
    "cp /dev/zero",
}


@dataclass
class PermissionResult:
    """Result of a permission check.

    Attributes:
        allowed: Whether the tool call is allowed.
        reason: Human-readable explanation.
        decision: Machine-readable decision (``allow`` or ``deny``).
    """

    allowed: bool
    reason: str = ""
    decision: str = "allow"


class PermissionProxy:
    """Audit and enforce tool call permissions for the OpenCode Bridge.

    The proxy checks each tool call against a blacklist of dangerous
    patterns and logs every decision to the :class:`AuditLogger`.
    """

    def __init__(
        self,
        audit_logger: AuditLogger,
        *,
        blacklist: set[str] | None = None,
        allowlist: set[str] | None = None,
    ) -> None:
        """Initialize the permission proxy.

        Args:
            audit_logger: The audit logger for recording decisions.
            blacklist: Set of case-insensitive patterns to deny.
                Defaults to :data:`DEFAULT_BLACKLIST`.
            allowlist: If provided, only tools whose names appear in
                this set are allowed (overrides blacklist).
        """
        self._audit = audit_logger
        self._blacklist = blacklist if blacklist is not None else DEFAULT_BLACKLIST
        self._allowlist = allowlist

    @property
    def blacklist(self) -> set[str]:
        """The current blacklist patterns."""
        return self._blacklist

    @property
    def allowlist(self) -> set[str] | None:
        """The current allowlist (or ``None`` if not in allowlist mode)."""
        return self._allowlist

    def check_tool_call(
        self,
        tool_name: str,
        tool_args: dict[str, Any] | str,
    ) -> PermissionResult:
        """Check a tool call against the blacklist/allowlist.

        This is a synchronous, non-blocking check.  The audit log is
        written asynchronously by the caller via :meth:`audit_tool_call`.

        Args:
            tool_name: Name of the tool being called.
            tool_args: Tool arguments (dict or stringified form).

        Returns:
            :class:`PermissionResult` with the decision.
        """
        # Build a searchable string from tool name + args
        if isinstance(tool_args, dict):
            args_str = " ".join(str(v) for v in tool_args.values())
        else:
            args_str = str(tool_args)
        search_target = f"{tool_name} {args_str}".lower()

        # Allowlist mode: only listed tools are allowed
        if self._allowlist is not None:
            if tool_name not in self._allowlist:
                return PermissionResult(
                    allowed=False,
                    reason=f"Tool '{tool_name}' not in allowlist",
                    decision="deny",
                )
            return PermissionResult(allowed=True, reason="allowlisted")

        # Blacklist mode: check against dangerous patterns
        for pattern in self._blacklist:
            if pattern.lower() in search_target:
                return PermissionResult(
                    allowed=False,
                    reason=f"Blacklisted pattern matched: '{pattern}'",
                    decision="deny",
                )

        return PermissionResult(allowed=True, reason="no blacklist match")

    async def audit_tool_call(
        self,
        session_id: str,
        tool_name: str,
        tool_args: dict[str, Any] | str,
        result: PermissionResult | None = None,
    ) -> PermissionResult:
        """Check and audit a tool call in one step.

        Args:
            session_id: AgentScope session ID.
            tool_name: Name of the tool.
            tool_args: Tool arguments.
            result: Pre-computed result (if None, checks are run).

        Returns:
            The :class:`PermissionResult` for this tool call.
        """
        if result is None:
            result = self.check_tool_call(tool_name, tool_args)

        args_dict = tool_args if isinstance(tool_args, dict) else {"_raw": str(tool_args)}

        await self._audit.log_tool_call(
            session_id=session_id,
            tool_name=tool_name,
            tool_args=args_dict,
            decision=result.decision,
            reason=result.reason,
        )

        if not result.allowed:
            await self._audit.log_security(
                session_id=session_id,
                event="blacklist_hit",
                reason=result.reason,
                tool_name=tool_name,
            )
            logger.warning(
                "Tool call denied [session=%s tool=%s]: %s",
                session_id, tool_name, result.reason,
            )

        return result
