# -*- coding: utf-8 -*-
"""OpenCode Bridge — A2A integration module for AgentScope.

This module provides the :class:`OpenCodeA2ABridge` middleware that
connects AgentScope to an external OpenCode coding agent via the
opencode-a2a adapter.

Architecture::

    AgentScope Service
        └── OpenCodeA2ABridge (middleware)
                ├── OpenCodeRuntimeManager  — process lifecycle
                ├── OpenCodeEventMapper     — A2A SSE → AgentEvent
                ├── OpenCodeWorkspaceBinder — workspace isolation
                └── OpenCodeBridgeConfig    — configuration

Usage::

    from agentscope.app import create_app
    from agentscope.app._opencode import OpenCodeA2ABridge, OpenCodeBridgeConfig
    from fastapi.middleware import Middleware

    config = OpenCodeBridgeConfig(a2a_bearer_token="...")
    app = create_app(
        storage=...,
        message_bus=...,
        workspace_manager=...,
        extra_middlewares=[
            Middleware(OpenCodeA2ABridge, config=config),
        ],
    )
"""

from ._artifact import ArtifactManager
from ._audit import AuditEntry, AuditLogger
from ._bridge import OpenCodeA2ABridge
from ._config import OpenCodeBridgeConfig
from ._events import OpenCodeEventMapper
from ._permission import PermissionProxy, PermissionResult
from ._runtime import OpenCodeRuntimeManager
from ._types import (
    A2ASSEEvent,
    EventMappingResult,
    RuntimeBinding,
    RuntimeHealth,
    RuntimeState,
)
from ._workspace import OpenCodeWorkspaceBinder

__all__ = [
    "ArtifactManager",
    "AuditEntry",
    "AuditLogger",
    "OpenCodeA2ABridge",
    "OpenCodeBridgeConfig",
    "OpenCodeEventMapper",
    "OpenCodeRuntimeManager",
    "OpenCodeWorkspaceBinder",
    "PermissionProxy",
    "PermissionResult",
    "A2ASSEEvent",
    "EventMappingResult",
    "RuntimeBinding",
    "RuntimeHealth",
    "RuntimeState",
]
