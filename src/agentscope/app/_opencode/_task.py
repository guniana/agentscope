# -*- coding: utf-8 -*-
"""Task state manager for OpenCode Bridge.

Tracks the lifecycle of OpenCode streaming tasks (one per chat message
sent through the Bridge).  Task state is persisted in the
:class:`MessageBus` registry so it survives process restarts and is
visible to the admin dashboard.

State machine::

    pending → running → completed
                    ↘ failed
                    ↘ cancelled
"""
import json
import logging
import time
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any

from ..message_bus import MessageBus, MessageBusKeys

logger = logging.getLogger(__name__)


class TaskState(StrEnum):
    """Lifecycle state of an OpenCode task."""

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class TaskManager:
    """Manages OpenCode task state records.

    Each task is identified by its ``task_id`` (which maps to the A2A
    JSON-RPC ``id``).  State is stored as a JSON string in the
    :class:`MessageBus` registry under
    :meth:`MessageBusKeys.opencode_tasks`.

    The registry is a Redis Hash when using :class:`RedisMessageBus`,
    so all tasks can be listed in O(1) with ``registry_getall``.
    """

    def __init__(
        self,
        message_bus: MessageBus,
        ttl_secs: int = MessageBusKeys.OC_TASKS_TTL_SECS,
    ) -> None:
        """Initialize the task manager.

        Args:
            message_bus: The message bus for registry operations.
            ttl_secs: TTL for the task registry namespace.  Individual
                task records are soft-deleted (state set to
                ``completed``/``failed``) rather than expunged, so the
                TTL only matters for cleanup after long idle periods.
        """
        self._bus = message_bus
        self._ttl = ttl_secs
        self._ns = MessageBusKeys.opencode_tasks()

    async def create(
        self,
        task_id: str,
        session_id: str,
        user_text: str = "",
        runtime_id: str = "",
        workspace_path: str = "",
    ) -> dict[str, Any]:
        """Create a new task record in ``pending`` state.

        Args:
            task_id: Unique task identifier (A2A JSON-RPC id).
            session_id: AgentScope session ID.
            user_text: The user's message text (truncated for storage).
            runtime_id: Runtime instance ID handling this task.
            workspace_path: Workspace directory path.

        Returns:
            The created task record dict.
        """
        now = datetime.now(timezone.utc).isoformat()
        record: dict[str, Any] = {
            "task_id": task_id,
            "session_id": session_id,
            "state": TaskState.PENDING.value,
            "user_text": user_text[:200],
            "runtime_id": runtime_id,
            "workspace_path": workspace_path,
            "created_at": now,
            "updated_at": now,
            "error": "",
        }
        await self._bus.registry_set(
            self._ns,
            task_id,
            json.dumps(record),
            ttl_secs=self._ttl,
        )
        logger.info(
            "Task %s created (session=%s, runtime=%s)",
            task_id, session_id, runtime_id,
        )
        return record

    async def start(self, task_id: str) -> None:
        """Transition a task to ``running`` state."""
        record = await self._get(task_id)
        if record is None:
            logger.warning("Task %s not found for start()", task_id)
            return
        record["state"] = TaskState.RUNNING.value
        record["updated_at"] = datetime.now(timezone.utc).isoformat()
        await self._save(task_id, record)

    async def complete(self, task_id: str) -> None:
        """Transition a task to ``completed`` state."""
        record = await self._get(task_id)
        if record is None:
            return
        record["state"] = TaskState.COMPLETED.value
        record["updated_at"] = datetime.now(timezone.utc).isoformat()
        await self._save(task_id, record)
        logger.info("Task %s completed", task_id)

    async def fail(self, task_id: str, error: str = "") -> None:
        """Transition a task to ``failed`` state."""
        record = await self._get(task_id)
        if record is None:
            return
        record["state"] = TaskState.FAILED.value
        record["error"] = error[:500]
        record["updated_at"] = datetime.now(timezone.utc).isoformat()
        await self._save(task_id, record)
        logger.warning("Task %s failed: %s", task_id, error[:100])

    async def cancel(self, task_id: str) -> None:
        """Transition a task to ``cancelled`` state."""
        record = await self._get(task_id)
        if record is None:
            return
        record["state"] = TaskState.CANCELLED.value
        record["updated_at"] = datetime.now(timezone.utc).isoformat()
        await self._save(task_id, record)
        logger.info("Task %s cancelled", task_id)

    async def get(self, task_id: str) -> dict[str, Any] | None:
        """Get a single task record."""
        return await self._get(task_id)

    async def list_all(self) -> list[dict[str, Any]]:
        """List all task records."""
        all_records = await self._bus.registry_getall(self._ns)
        tasks: list[dict[str, Any]] = []
        for raw in all_records.values():
            try:
                tasks.append(json.loads(raw))
            except json.JSONDecodeError:
                continue
        # Sort by created_at descending
        tasks.sort(key=lambda t: t.get("created_at", ""), reverse=True)
        return tasks

    async def list_by_session(self, session_id: str) -> list[dict[str, Any]]:
        """List all tasks for a specific session."""
        all_tasks = await self.list_all()
        return [t for t in all_tasks if t.get("session_id") == session_id]

    async def list_by_state(self, state: TaskState) -> list[dict[str, Any]]:
        """List all tasks in a specific state."""
        all_tasks = await self.list_all()
        return [t for t in all_tasks if t.get("state") == state.value]

    async def delete(self, task_id: str) -> None:
        """Delete a task record."""
        await self._bus.registry_del(self._ns, task_id)
        logger.debug("Task %s deleted", task_id)

    async def sweep_stale(self, max_age_secs: int = 3600) -> int:
        """Mark tasks stuck in ``running`` for too long as ``failed``.

        Args:
            max_age_secs: Maximum age in seconds for a running task
                before it's considered stale.

        Returns:
            Number of tasks swept.
        """
        running = await self.list_by_state(TaskState.RUNNING)
        now = time.time()
        swept = 0
        for task in running:
            updated = task.get("updated_at", "")
            try:
                updated_dt = datetime.fromisoformat(updated)
                age = now - updated_dt.timestamp()
            except (ValueError, TypeError):
                continue
            if age > max_age_secs:
                await self.fail(
                    task["task_id"],
                    f"Task timed out (stale for {int(age)}s)",
                )
                swept += 1
        if swept:
            logger.warning("Swept %d stale tasks", swept)
        return swept

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _get(self, task_id: str) -> dict[str, Any] | None:
        """Get a task record by ID."""
        all_records = await self._bus.registry_getall(self._ns)
        raw = all_records.get(task_id)
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return None

    async def _save(self, task_id: str, record: dict[str, Any]) -> None:
        """Save a task record."""
        await self._bus.registry_set(
            self._ns,
            task_id,
            json.dumps(record),
            ttl_secs=self._ttl,
        )
