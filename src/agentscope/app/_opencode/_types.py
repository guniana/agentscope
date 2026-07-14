# -*- coding: utf-8 -*-
"""Type definitions for the OpenCode Bridge."""
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class RuntimeState(StrEnum):
    """Lifecycle state of an OpenCode runtime instance."""

    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    UNHEALTHY = "unhealthy"
    RECYCLING = "recycling"


@dataclass
class RuntimeBinding:
    """Binding between an AgentScope session and an OpenCode runtime.

    Attributes:
        workspace_path: Absolute path to the OpenCode workspace directory.
        a2a_url: Base URL of the opencode-a2a adapter.
        opencode_url: Base URL of the opencode serve process.
        session_id: AgentScope session ID (set when a session is bound).
        a2a_context_id: A2A context ID (maps to opencode session).
    """

    workspace_path: str
    a2a_url: str
    opencode_url: str
    session_id: str | None = None
    a2a_context_id: str | None = None


@dataclass
class RuntimeHealth:
    """Health check result for an OpenCode runtime.

    Attributes:
        state: Current runtime state.
        a2a_reachable: Whether the A2A adapter responds.
        opencode_reachable: Whether opencode serve responds.
        detail: Human-readable detail message.
        timestamp: ISO 8601 timestamp of the check.
    """

    state: RuntimeState
    a2a_reachable: bool = False
    opencode_reachable: bool = False
    detail: str = ""
    timestamp: str = ""


@dataclass
class RuntimeInstance:
    """A single runtime entry in the :class:`OpenCodeRuntimePool`.

    Attributes:
        id: Unique identifier (e.g. ``"rt-0"``).
        port_offset: Offset added to base ports for this instance.
        workspace_path: Workspace directory path for this runtime.
        session_id: Currently bound session ID, or ``None`` if free.
        last_activity: Monotonic timestamp of last activity.
        state: Current lifecycle state.
    """

    id: str
    port_offset: int = 0
    workspace_path: str = ""
    session_id: str | None = None
    last_activity: float = 0.0
    state: RuntimeState = RuntimeState.STOPPED


@dataclass
class PoolStats:
    """Snapshot statistics for the runtime pool.

    Attributes:
        total: Total number of runtime slots configured.
        running: Number of runtimes currently in RUNNING state.
        idle: Number of running runtimes with no bound session.
        busy: Number of running runtimes bound to a session.
        stopped: Number of runtimes in STOPPED state.
        unhealthy: Number of runtimes in UNHEALTHY state.
    """

    total: int = 0
    running: int = 0
    idle: int = 0
    busy: int = 0
    stopped: int = 0
    unhealthy: int = 0


@dataclass
class A2ASSEEvent:
    """Parsed A2A SSE event from opencode-a2a.

    Represents one JSON-RPC notification received from the SSE stream.

    Attributes:
        method: Event type (``artifactUpdate`` or ``statusUpdate``).
        params: The event payload dict.
        raw: The raw JSON string for debugging.
    """

    method: str
    params: dict[str, Any]
    raw: str = ""


@dataclass
class EventMappingResult:
    """Result of mapping an A2A SSE event to AgentEvent(s).

    One A2A event may produce zero, one, or multiple AgentEvents.

    Attributes:
        events: List of AgentEvent instances to publish.
        terminal: Whether this event signals end-of-stream.
        skip: Whether to skip publishing (e.g. heartbeat, user echo).
    """

    events: list[Any] = field(default_factory=list)
    terminal: bool = False
    skip: bool = False
