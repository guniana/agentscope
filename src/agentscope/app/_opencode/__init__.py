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

from ._admin import AdminHandler
from ._admin_auth import AdminAccountStore, AdminAuthToken
from ._user_auth import UserAccountStore, UserAuthToken
from ._artifact import ArtifactManager
from ._audit import AuditEntry, AuditLogger
from ._bridge import OpenCodeA2ABridge
from ._config import OpenCodeBridgeConfig
from ._context import (
    ContextInjector,
    ContextSnippet,
    InjectionResult,
    MemoryContextInjector,
    OpenCodeContextInjector,
    RAGContextInjector,
    TTSHook,
)
from ._event_store import EventStore
from ._events import OpenCodeEventMapper
from ._lock import WorkspaceLock
from ._permission import PermissionProxy, PermissionResult
from ._policy import DecisionEntry, DecisionLog, EnforceMode, PermissionPolicy
from ._pool import OpenCodeRuntimePool
from ._runtime import OpenCodeRuntimeManager
from ._task import TaskManager, TaskState
from ._types import (
    A2ASSEEvent,
    EventMappingResult,
    PoolStats,
    RuntimeBinding,
    RuntimeHealth,
    RuntimeInstance,
    RuntimeState,
)
from ._workspace import OpenCodeWorkspaceBinder

__all__ = [
    "AdminAccountStore",
    "AdminAuthToken",
    "AdminHandler",
    "UserAccountStore",
    "UserAuthToken",
    "ArtifactManager",
    "AuditEntry",
    "AuditLogger",
    "ContextInjector",
    "ContextSnippet",
    "DecisionEntry",
    "DecisionLog",
    "EnforceMode",
    "EventStore",
    "InjectionResult",
    "MemoryContextInjector",
    "OpenCodeA2ABridge",
    "OpenCodeBridgeConfig",
    "OpenCodeContextInjector",
    "OpenCodeEventMapper",
    "OpenCodeRuntimeManager",
    "OpenCodeRuntimePool",
    "OpenCodeWorkspaceBinder",
    "PermissionPolicy",
    "PermissionProxy",
    "PermissionResult",
    "RAGContextInjector",
    "TaskManager",
    "TaskState",
    "TTSHook",
    "WorkspaceLock",
    "A2ASSEEvent",
    "EventMappingResult",
    "PoolStats",
    "RuntimeBinding",
    "RuntimeHealth",
    "RuntimeInstance",
    "RuntimeState",
]
