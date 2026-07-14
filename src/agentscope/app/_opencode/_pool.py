# -*- coding: utf-8 -*-
"""OpenCode Runtime Pool — multi-runtime workspace isolation.

Manages a pool of :class:`OpenCodeRuntimeManager` instances, each running
``opencode serve`` + ``opencode-a2a`` on different ports with its own
workspace directory.  Sessions acquire a runtime, use it for streaming,
and release it when done.
"""
import asyncio
import logging
import os
import time
from datetime import datetime, timezone

from ._config import OpenCodeBridgeConfig
from ._runtime import OpenCodeRuntimeManager
from ._types import PoolStats, RuntimeBinding, RuntimeHealth, RuntimeInstance, RuntimeState

logger = logging.getLogger(__name__)


class OpenCodeRuntimePool:
    """Manages a pool of OpenCode runtime instances.

    Each runtime runs on different ports (base + offset) with its own
    workspace directory.  Session affinity, idle recycling, and
    background health checks are built in.

    When ``config.max_runtimes == 1`` (default), the pool behaves like
    a single-runtime manager — backward compatible with L1.
    """

    def __init__(self, config: OpenCodeBridgeConfig) -> None:
        self._config = config
        self._managers: dict[str, OpenCodeRuntimeManager] = {}
        self._instances: dict[str, RuntimeInstance] = {}
        self._session_map: dict[str, str] = {}
        self._lock = asyncio.Lock()
        self._healthcheck_task: asyncio.Task | None = None
        self._started = False

    @property
    def started(self) -> bool:
        return self._started

    @property
    def effective_max_runtimes(self) -> int:
        """Max runtimes capped by available port ranges."""
        max_oc = self._config.opencode_port_range_end - self._config.opencode_port_range_start + 1
        max_a2a = self._config.a2a_port_range_end - self._config.a2a_port_range_start + 1
        return max(1, min(self._config.max_runtimes, max_oc, max_a2a))

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def startup(self) -> None:
        """Start the pool — pre-warm runtimes and begin health sweep."""
        if self._started:
            return
        self._started = True
        logger.info(
            "OpenCodeRuntimePool starting (max=%d, prewarm=%d)",
            self.effective_max_runtimes,
            self._config.prewarm_runtimes,
        )
        prewarm = min(self._config.prewarm_runtimes, self.effective_max_runtimes)
        for i in range(prewarm):
            try:
                await self._create_runtime(i)
            except Exception:
                logger.exception("Failed to pre-warm runtime index %d", i)
        self._healthcheck_task = asyncio.create_task(
            self._healthcheck_loop(),
            name="opencode-pool-healthcheck",
        )

    async def shutdown(self) -> None:
        """Shut down the pool — recycle all runtimes."""
        if not self._started:
            return
        self._started = False
        if self._healthcheck_task:
            self._healthcheck_task.cancel()
            try:
                await self._healthcheck_task
            except asyncio.CancelledError:
                pass
            self._healthcheck_task = None
        async with self._lock:
            for rt_id, manager in list(self._managers.items()):
                try:
                    await manager.recycle()
                except Exception:
                    logger.exception("Error recycling %s during shutdown", rt_id)
            self._managers.clear()
            self._instances.clear()
            self._session_map.clear()
        logger.info("OpenCodeRuntimePool stopped")

    # ------------------------------------------------------------------
    # Acquire / Release
    # ------------------------------------------------------------------

    async def acquire(
        self,
        session_id: str,
        workspace_path: str | None = None,
    ) -> RuntimeBinding:
        """Acquire a runtime for the given session.

        Session affinity: if the session already has a bound runtime
        that is still running, return it.  Otherwise, find a free
        running runtime, or start a new one.
        """
        if not self._started:
            await self.startup()

        async with self._lock:
            # 1. Session affinity
            existing_rt = self._session_map.get(session_id)
            if existing_rt and existing_rt in self._managers:
                inst = self._instances[existing_rt]
                if inst.state == RuntimeState.RUNNING:
                    inst.last_activity = time.monotonic()
                    return self._managers[existing_rt].binding()
                # Stale binding — clear it
                inst.session_id = None
                del self._session_map[session_id]

            # 2. Find a free running runtime
            for rt_id, inst in self._instances.items():
                if inst.session_id is None and inst.state == RuntimeState.RUNNING:
                    inst.session_id = session_id
                    inst.last_activity = time.monotonic()
                    self._session_map[session_id] = rt_id
                    return self._managers[rt_id].binding()

            # 3. Find a stopped slot and restart it
            for rt_id, inst in self._instances.items():
                if inst.session_id is None and inst.state in (
                    RuntimeState.STOPPED, RuntimeState.UNHEALTHY,
                ):
                    return await self._start_slot(rt_id, session_id, workspace_path)

            # 4. Create a new slot
            if len(self._instances) < self.effective_max_runtimes:
                return await self._create_and_bind(session_id, workspace_path)

        # 5. Pool exhausted
        raise RuntimeError(
            f"OpenCode runtime pool exhausted: {len(self._instances)}/"
            f"{self.effective_max_runtimes} runtimes in use",
        )

    async def release(self, session_id: str) -> None:
        """Release the runtime bound to the given session.

        The runtime stays running for affinity and is recycled by the
        idle sweep after ``runtime_idle_timeout`` seconds.
        """
        async with self._lock:
            rt_id = self._session_map.pop(session_id, None)
            if rt_id is None:
                return
            inst = self._instances.get(rt_id)
            if inst:
                inst.session_id = None
                inst.last_activity = time.monotonic()

    # ------------------------------------------------------------------
    # Inspection
    # ------------------------------------------------------------------

    async def list_runtimes(self) -> list[RuntimeInstance]:
        """Return metadata for all runtime instances."""
        async with self._lock:
            return list(self._instances.values())

    async def get_binding(self, session_id: str) -> RuntimeBinding | None:
        """Return the binding for a session without acquiring."""
        async with self._lock:
            rt_id = self._session_map.get(session_id)
            if rt_id and rt_id in self._managers:
                return self._managers[rt_id].binding()
            return None

    async def stats(self) -> PoolStats:
        """Return aggregate pool statistics."""
        async with self._lock:
            return self._compute_stats()

    async def healthcheck_all(self) -> list[tuple[str, RuntimeHealth]]:
        """Check health of all runtimes."""
        async with self._lock:
            managers = list(self._managers.items())
        results: list[tuple[str, RuntimeHealth]] = []
        for rt_id, manager in managers:
            try:
                health = await manager.healthcheck()
                async with self._lock:
                    if rt_id in self._instances:
                        self._instances[rt_id].state = health.state
                results.append((rt_id, health))
            except Exception:
                logger.exception("Health check failed for %s", rt_id)
                async with self._lock:
                    if rt_id in self._instances:
                        self._instances[rt_id].state = RuntimeState.UNHEALTHY
                results.append((rt_id, RuntimeHealth(
                    state=RuntimeState.UNHEALTHY,
                    detail="healthcheck error",
                    timestamp=datetime.now(timezone.utc).isoformat(),
                )))
        return results

    async def recycle_runtime(self, runtime_id: str, reason: str = "") -> None:
        """Recycle a specific runtime by ID."""
        async with self._lock:
            inst = self._instances.get(runtime_id)
            if inst is None:
                return
            if inst.session_id:
                self._session_map.pop(inst.session_id, None)
                inst.session_id = None
            inst.state = RuntimeState.RECYCLING
            manager = self._managers.get(runtime_id)
        if manager:
            try:
                await manager.recycle()
            except Exception:
                logger.exception("Error recycling runtime %s", runtime_id)
        async with self._lock:
            if runtime_id in self._instances:
                self._instances[runtime_id].state = RuntimeState.STOPPED
        logger.info("Recycled runtime %s (reason: %s)", runtime_id, reason)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _compute_stats(self) -> PoolStats:
        running = sum(1 for i in self._instances.values() if i.state == RuntimeState.RUNNING)
        idle = sum(1 for i in self._instances.values() if i.state == RuntimeState.RUNNING and i.session_id is None)
        return PoolStats(
            total=len(self._instances),
            running=running,
            idle=idle,
            busy=running - idle,
            stopped=sum(1 for i in self._instances.values() if i.state == RuntimeState.STOPPED),
            unhealthy=sum(1 for i in self._instances.values() if i.state == RuntimeState.UNHEALTHY),
        )

    def _workspace_for(self, index: int, custom: str | None) -> str:
        """Compute workspace path for a runtime index."""
        if custom:
            return custom
        base = self._config.workspace_root or "./workspaces/opencode"
        ws = os.path.join(base, f"rt-{index}")
        os.makedirs(ws, exist_ok=True)
        return ws

    async def _create_runtime(self, index: int) -> RuntimeInstance:
        """Create and start a new runtime instance (caller holds lock)."""
        rt_id = f"rt-{index}"
        ws = self._workspace_for(index, None)
        manager = OpenCodeRuntimeManager(
            self._config,
            port_offset=index,
            workspace_path=ws,
            runtime_id=rt_id,
        )
        inst = RuntimeInstance(
            id=rt_id,
            port_offset=index,
            workspace_path=ws,
            state=RuntimeState.STARTING,
        )
        self._managers[rt_id] = manager
        self._instances[rt_id] = inst
        try:
            await manager.acquire()
            inst.state = RuntimeState.RUNNING
            inst.last_activity = time.monotonic()
        except Exception:
            inst.state = RuntimeState.UNHEALTHY
            logger.exception("Failed to start runtime %s", rt_id)
            raise
        return inst

    async def _start_slot(
        self,
        rt_id: str,
        session_id: str,
        workspace_path: str | None,
    ) -> RuntimeBinding:
        """Restart a stopped/unhealthy slot (caller holds lock)."""
        inst = self._instances[rt_id]
        manager = self._managers[rt_id]
        # Update workspace if a specific one was requested
        if workspace_path and workspace_path != inst.workspace_path:
            manager = OpenCodeRuntimeManager(
                self._config,
                port_offset=inst.port_offset,
                workspace_path=workspace_path,
                runtime_id=rt_id,
            )
            self._managers[rt_id] = manager
            inst.workspace_path = workspace_path
        inst.state = RuntimeState.STARTING
        try:
            binding = await manager.acquire()
            inst.state = RuntimeState.RUNNING
            inst.session_id = session_id
            inst.last_activity = time.monotonic()
            self._session_map[session_id] = rt_id
            logger.info("Session %s restarted runtime %s", session_id, rt_id)
            return binding
        except Exception:
            inst.state = RuntimeState.UNHEALTHY
            logger.exception("Failed to restart runtime %s", rt_id)
            raise

    async def _create_and_bind(
        self,
        session_id: str,
        workspace_path: str | None,
    ) -> RuntimeBinding:
        """Create a new runtime slot and bind it (caller holds lock)."""
        index = len(self._instances)
        rt_id = f"rt-{index}"
        ws = self._workspace_for(index, workspace_path)
        manager = OpenCodeRuntimeManager(
            self._config,
            port_offset=index,
            workspace_path=ws,
            runtime_id=rt_id,
        )
        inst = RuntimeInstance(
            id=rt_id,
            port_offset=index,
            workspace_path=ws,
            session_id=session_id,
            state=RuntimeState.STARTING,
        )
        self._managers[rt_id] = manager
        self._instances[rt_id] = inst
        try:
            binding = await manager.acquire()
            inst.state = RuntimeState.RUNNING
            inst.last_activity = time.monotonic()
            self._session_map[session_id] = rt_id
            logger.info(
                "Session %s created runtime %s (index=%d)",
                session_id, rt_id, index,
            )
            return binding
        except Exception:
            inst.state = RuntimeState.UNHEALTHY
            logger.exception("Failed to create runtime %s", rt_id)
            raise

    async def _healthcheck_loop(self) -> None:
        """Background sweep: health check + idle recycling."""
        while self._started:
            try:
                await asyncio.sleep(self._config.pool_healthcheck_interval)
                if not self._started:
                    break
                await self._sweep()
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("Error in pool healthcheck loop")

    async def _sweep(self) -> None:
        """One pass of health check + idle recycling."""
        now = time.monotonic()
        idle_timeout = self._config.runtime_idle_timeout

        # Collect candidates for recycling (outside lock to avoid
        # blocking acquire during long health checks)
        async with self._lock:
            to_check: list[tuple[str, OpenCodeRuntimeManager]] = []
            to_recycle_idle: list[str] = []
            for rt_id, inst in self._instances.items():
                if inst.state == RuntimeState.RUNNING:
                    to_check.append((rt_id, self._managers[rt_id]))
                    if (
                        inst.session_id is None
                        and now - inst.last_activity > idle_timeout
                    ):
                        to_recycle_idle.append(rt_id)

        # Recycle idle runtimes
        for rt_id in to_recycle_idle:
            logger.info("Recycling idle runtime %s (timeout=%ss)", rt_id, idle_timeout)
            await self.recycle_runtime(rt_id, "idle_timeout")

        # Health check running runtimes
        for rt_id, manager in to_check:
            try:
                health = await manager.healthcheck()
                async with self._lock:
                    if rt_id in self._instances:
                        self._instances[rt_id].state = health.state
                if health.state == RuntimeState.UNHEALTHY:
                    logger.warning(
                        "Runtime %s unhealthy: %s", rt_id, health.detail,
                    )
                    # Unbind any session using it
                    async with self._lock:
                        inst = self._instances.get(rt_id)
                        if inst and inst.session_id:
                            self._session_map.pop(inst.session_id, None)
                            inst.session_id = None
            except Exception:
                logger.exception("Health check failed for %s", rt_id)
                async with self._lock:
                    if rt_id in self._instances:
                        self._instances[rt_id].state = RuntimeState.UNHEALTHY
