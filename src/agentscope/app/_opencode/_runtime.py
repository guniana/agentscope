# -*- coding: utf-8 -*-
"""OpenCode Runtime Manager — process lifecycle for opencode serve + a2a.

In L1, a single runtime instance is managed. L2 will extend this to a
pool of runtimes with per-workspace isolation.

The manager starts two child processes:
1. ``opencode serve`` — the OpenCode backend (default port 4096)
2. ``opencode-a2a serve`` — the A2A adapter (default port 8000)

Health is verified by polling the A2A agent-card endpoint.
"""

import asyncio
import logging
import os
import signal
import sys
import time
from datetime import datetime, timezone

from ._config import OpenCodeBridgeConfig
from ._types import RuntimeHealth, RuntimeState

logger = logging.getLogger(__name__)


class OpenCodeRuntimeManager:
    """Manages the lifecycle of opencode serve + opencode-a2a processes.

    L1: single instance, auto-start on Bridge startup, auto-recycle on
    Bridge shutdown.
    """

    def __init__(self, config: OpenCodeBridgeConfig) -> None:
        self._config = config
        self._state = RuntimeState.STOPPED
        self._opencode_proc: asyncio.subprocess.Process | None = None
        self._a2a_proc: asyncio.subprocess.Process | None = None
        self._last_activity: float = 0.0

    @property
    def state(self) -> RuntimeState:
        """Current runtime state."""
        return self._state

    async def acquire(self) -> None:
        """Start the opencode serve + a2a process pair.

        Raises:
            RuntimeError: If processes cannot be started or health
                check times out.
        """
        if self._state in (RuntimeState.RUNNING, RuntimeState.STARTING):
            return

        self._state = RuntimeState.STARTING
        logger.info("Starting OpenCode runtime...")

        try:
            await self._start_opencode()
            await self._start_a2a()
            await self._wait_for_health()
            self._state = RuntimeState.RUNNING
            self._last_activity = time.monotonic()
            logger.info("OpenCode runtime is healthy and running")
        except Exception:
            self._state = RuntimeState.UNHEALTHY
            await self._kill_processes()
            raise

    async def recycle(self) -> None:
        """Stop and clean up all child processes."""
        if self._state == RuntimeState.STOPPED:
            return
        self._state = RuntimeState.RECYCLING
        logger.info("Recycling OpenCode runtime...")
        await self._kill_processes()
        self._state = RuntimeState.STOPPED
        logger.info("OpenCode runtime stopped")

    async def healthcheck(self) -> RuntimeHealth:
        """Check if the runtime is healthy.

        Returns:
            :class:`RuntimeHealth` with reachability details.
        """
        a2a_headers: dict[str, str] = {}
        if self._config.a2a_bearer_token:
            a2a_headers["Authorization"] = f"Bearer {self._config.a2a_bearer_token}"
        a2a_reachable = await self._check_url(
            f"{self._config.a2a_base_url}/.well-known/agent-card.json",
            headers=a2a_headers or None,
        )
        opencode_reachable = await self._check_url(
            self._config.opencode_serve_url,
        )

        if a2a_reachable and opencode_reachable:
            self._state = RuntimeState.RUNNING
        elif self._state == RuntimeState.RUNNING:
            self._state = RuntimeState.UNHEALTHY

        return RuntimeHealth(
            state=self._state,
            a2a_reachable=a2a_reachable,
            opencode_reachable=opencode_reachable,
            detail="ok" if a2a_reachable else "a2a unreachable",
            timestamp=datetime.now(timezone.utc).isoformat(),
        )

    def touch(self) -> None:
        """Update last activity timestamp (for idle timeout)."""
        self._last_activity = time.monotonic()

    # ------------------------------------------------------------------
    # Process management
    # ------------------------------------------------------------------

    async def _start_opencode(self) -> None:
        """Start the opencode serve process."""
        cmd = [
            sys.executable.replace("python", "opencode").replace(".exe", "")
            if sys.platform == "win32"
            else "opencode",
            "serve",
            "--hostname", self._config.opencode_serve_host,
            "--port", str(self._config.opencode_serve_port),
            "--log-level", self._config.opencode_serve_log_level,
        ]
        # On Windows, use the npm-installed binary directly
        if sys.platform == "win32":
            cmd[0] = "opencode"

        env = os.environ.copy()
        logger.info("Starting opencode serve: %s", " ".join(cmd))
        self._opencode_proc = await asyncio.create_subprocess_exec(
            *cmd,
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        logger.info("opencode serve started (pid=%s)", self._opencode_proc.pid)

    async def _start_a2a(self) -> None:
        """Start the opencode-a2a adapter process."""
        env = os.environ.copy()
        env["OPENCODE_BASE_URL"] = self._config.opencode_serve_url
        env["A2A_HOST"] = self._config.a2a_host
        env["A2A_PORT"] = str(self._config.a2a_port)
        env["A2A_PUBLIC_URL"] = self._config.a2a_public_url
        if self._config.a2a_bearer_token:
            env["A2A_STATIC_AUTH_CREDENTIALS"] = (
                f'[{{"scheme":"bearer","token":"{self._config.a2a_bearer_token}","principal":"automation"}}]'
            )
        env["A2A_TASK_STORE_DATABASE_URL"] = self._config.a2a_database_url
        if self._config.workspace_root:
            env["OPENCODE_WORKSPACE_ROOT"] = self._config.workspace_root

        cmd = ["opencode-a2a", "serve"]
        logger.info("Starting opencode-a2a: %s", " ".join(cmd))
        self._a2a_proc = await asyncio.create_subprocess_exec(
            *cmd,
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        logger.info("opencode-a2a started (pid=%s)", self._a2a_proc.pid)

    async def _wait_for_health(self) -> None:
        """Poll the A2A agent-card endpoint until it responds or timeout."""
        deadline = time.monotonic() + self._config.health_check_timeout
        interval = self._config.health_check_interval

        wait_headers: dict[str, str] = {}
        if self._config.a2a_bearer_token:
            wait_headers["Authorization"] = f"Bearer {self._config.a2a_bearer_token}"
        while time.monotonic() < deadline:
            healthy = await self._check_url(
                f"{self._config.a2a_base_url}/.well-known/agent-card.json",
                headers=wait_headers or None,
            )
            if healthy:
                return
            await asyncio.sleep(interval)

        raise RuntimeError(
            f"OpenCode runtime health check timed out after "
            f"{self._config.health_check_timeout}s",
        )

    async def _kill_processes(self) -> None:
        """Terminate all child processes."""
        for proc, name in [
            (self._a2a_proc, "opencode-a2a"),
            (self._opencode_proc, "opencode"),
        ]:
            if proc and proc.returncode is None:
                logger.info("Terminating %s (pid=%s)", name, proc.pid)
                try:
                    if sys.platform == "win32":
                        proc.terminate()
                    else:
                        proc.send_signal(signal.SIGTERM)
                    await asyncio.wait_for(proc.wait(), timeout=5.0)
                except asyncio.TimeoutError:
                    logger.warning("%s did not exit, killing", name)
                    proc.kill()
                    await proc.wait()
                except ProcessLookupError:
                    pass

        self._a2a_proc = None
        self._opencode_proc = None

    # ------------------------------------------------------------------
    # Health check helpers
    # ------------------------------------------------------------------

    async def _check_url(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
    ) -> bool:
        """Check if a URL responds with HTTP 200.

        Uses a simple socket connection to avoid httpx dependency in
        the runtime manager.
        """
        try:
            import httpx

            async with httpx.AsyncClient(timeout=3.0) as client:
                resp = await client.get(url, headers=headers or {})
                return resp.status_code == 200
        except Exception:
            return False
