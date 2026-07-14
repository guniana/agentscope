# -*- coding: utf-8 -*-
"""Workspace-level distributed lock for OpenCode Bridge.

Provides serialised access to a single workspace directory across
multiple sessions and processes.  Built on top of
:meth:`MessageBus.acquire_lock` so it works with both
:class:`InMemoryMessageBus` (single-process) and
:class:`RedisMessageBus` (cross-process).

Usage::

    async with WorkspaceLock(message_bus, workspace_path):
        # Exclusive write access to the workspace
        ...
"""
import logging
from contextlib import asynccontextmanager
from typing import AsyncGenerator

from ..message_bus import MessageBus, MessageBusKeys

logger = logging.getLogger(__name__)


class WorkspaceLock:
    """Distributed lock for an OpenCode workspace directory.

    Wraps :meth:`MessageBus.acquire_lock` with a workspace-specific key
    so that all write operations against the same workspace (from
    different sessions) are serialised.

    The lock is reentrant per session: the same session can acquire the
    lock multiple times without deadlocking (the underlying
    ``acquire_lock`` may or may not be reentrant depending on the
    implementation, so callers should not rely on this).
    """

    def __init__(
        self,
        message_bus: MessageBus,
        ttl_secs: int = MessageBusKeys.WS_LOCK_TTL_SECS,
    ) -> None:
        """Initialize the workspace lock manager.

        Args:
            message_bus: The message bus to acquire locks through.
            ttl_secs: Lock lease TTL in seconds.  The underlying
                implementation renews the lease while the holder is
                alive, so this only matters for crash recovery.
        """
        self._bus = message_bus
        self._ttl = ttl_secs

    @asynccontextmanager
    async def acquire(self, workspace_path: str) -> AsyncGenerator[None, None]:
        """Acquire the workspace lock and yield.

        Blocks until the lock is acquired.  The lock is automatically
        released when the context exits.

        Args:
            workspace_path: Absolute or normalised workspace directory
                path.  The path is hashed to produce a fixed-length
                lock key.
        """
        key = MessageBusKeys.workspace_lock(workspace_path)
        logger.debug("Acquiring workspace lock for %s (key=%s)", workspace_path, key)
        async with self._bus.acquire_lock(key, ttl_secs=self._ttl):
            yield
        logger.debug("Released workspace lock for %s", workspace_path)

    async def is_locked(self, workspace_path: str) -> bool:
        """Check whether a workspace is currently locked.

        Args:
            workspace_path: Workspace directory path.

        Returns:
            ``True`` if some process holds the lock right now.
        """
        key = MessageBusKeys.workspace_lock(workspace_path)
        return await self._bus.is_locked(key)
