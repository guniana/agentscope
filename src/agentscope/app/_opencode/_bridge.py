# -*- coding: utf-8 -*-
"""OpenCode Bridge — A2A client and SSE relay middleware.

The Bridge sits inside the AgentScope FastAPI app as an ASGI middleware.
It intercepts requests under ``route_prefix`` (default ``/opencode``),
forwards them to the opencode-a2a adapter, and relays the A2A SSE
response back as AgentScope-formatted SSE events.

Flow::

    Client ──POST /opencode/message:stream──▶ Bridge
    Bridge ──POST / (JSON-RPC)──────────────▶ opencode-a2a (port 8000)
    opencode-a2a ──SSE (artifact/update, status/update)──▶ Bridge
    Bridge ──EventMapper──▶ AgentEvent JSON ──▶ MessageBus + SSE response ──▶ Client
"""

import asyncio
import json
import logging
import os
from collections.abc import AsyncGenerator, Awaitable, Callable
from typing import Any

import httpx
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse
from starlette.types import ASGIApp

from ..._utils._common import _generate_id
from ...event import AgentEvent, EventType, ReplyEndEvent, ReplyEndReason, TextBlockDeltaEvent
from ..message_bus import MessageBus, MessageBusKeys
from ._admin import AdminHandler
from ._artifact import ArtifactManager
from ._audit import AuditLogger
from ._config import OpenCodeBridgeConfig
from ._context import (
    OpenCodeContextInjector,
    TTSHook,
    _noop_tts_hook,
)
from ._event_store import EventStore
from ._events import OpenCodeEventMapper
from ._lock import WorkspaceLock
from ._permission import PermissionProxy
from ._policy import DecisionLog, EnforceMode, PermissionPolicy
from ._pool import OpenCodeRuntimePool
from ._runtime import OpenCodeRuntimeManager
from ._task import TaskManager
from ._types import A2ASSEEvent, RuntimeBinding, RuntimeState
from ._workspace import OpenCodeWorkspaceBinder

logger = logging.getLogger(__name__)

# A2A extension URIs (must match opencode-a2a's contracts/extensions/identifiers.py)
_SESSION_BINDING_EXTENSION_URI = "urn:opencode-a2a:extension:session-binding:v1"
_A2A_EXTENSIONS_HEADER = "A2A-Extensions"


def _collect_text(event: AgentEvent, parts: list[str]) -> None:
    """Accumulate text deltas from TextBlockDeltaEvent for TTS (L2-5)."""
    if isinstance(event, TextBlockDeltaEvent):
        parts.append(event.delta)


class OpenCodeA2ABridge(BaseHTTPMiddleware):
    """ASGI middleware that bridges AgentScope to opencode-a2a.

    Intercept requests under ``config.route_prefix`` and proxy them to
    the opencode-a2a adapter.  A2A SSE responses are converted to
    :class:`AgentEvent` objects via :class:`OpenCodeEventMapper`,
    published to the :class:`MessageBus`, and streamed back to the
    client as AgentScope SSE.

    The middleware also manages the opencode runtime lifecycle via
    :class:`OpenCodeRuntimeManager` when ``auto_start_runtime`` is True.
    """

    def __init__(
        self,
        app: ASGIApp,
        config: OpenCodeBridgeConfig | None = None,
        message_bus: MessageBus | None = None,
        runtime_manager: OpenCodeRuntimeManager | None = None,
        runtime_pool: OpenCodeRuntimePool | None = None,
        workspace_lock: WorkspaceLock | None = None,
        task_manager: TaskManager | None = None,
        event_store: EventStore | None = None,
        permission_policy: PermissionPolicy | None = None,
        context_injector: OpenCodeContextInjector | None = None,
        tts_hook: TTSHook | None = None,
    ) -> None:
        """Initialize the Bridge.

        Args:
            app: The wrapped ASGI application.
            config: Bridge configuration. Defaults to :class:`OpenCodeBridgeConfig`.
            message_bus: MessageBus for event publishing. If ``None``,
                the bus is resolved from ``app.state.message_bus`` at
                request time.
            runtime_manager: Externally managed RuntimeManager (e.g.
                created by ``create_app`` and lifecycle-managed by the
                app lifespan). If ``None``, a new one is created.
            runtime_pool: Externally managed :class:`OpenCodeRuntimePool`.
                When provided, the Bridge uses the pool for dynamic
                runtime selection instead of the single runtime_manager.
                Takes precedence over ``runtime_manager``.
            workspace_lock: Distributed workspace lock (L2-2).  When
                ``None``, created from ``message_bus`` if available.
            task_manager: Task state tracker (L2-2).  When ``None``,
                created from ``message_bus`` if available.
            event_store: Event persistence store (L2-3).  When
                ``None``, created from ``message_bus`` if available.
            permission_policy: Permission policy with enforce mode
                (L2-4).  When ``None``, created from config if
                ``enable_permission_audit`` is True.
        """
        super().__init__(app)
        self._config = config or OpenCodeBridgeConfig()
        self._message_bus = message_bus
        self._runtime_pool = runtime_pool
        self._runtime = runtime_manager or (
            runtime_pool if runtime_pool is not None
            else OpenCodeRuntimeManager(self._config)
        )
        self._event_mapper = OpenCodeEventMapper()
        self._http_client: httpx.AsyncClient | None = None
        self._started = False
        # Per-runtime HTTP clients (for pool mode)
        self._pool_clients: dict[str, httpx.AsyncClient] = {}
        # Audit & permission (L2-4: PermissionPolicy with enforce mode)
        self._audit_logger = AuditLogger(self._config.audit_log_dir)
        self._permission_policy: PermissionPolicy | None = permission_policy
        self._permission_proxy: PermissionProxy | None = None
        if self._config.enable_permission_audit:
            blacklist = set(self._config.tool_blacklist) if self._config.tool_blacklist else None
            # Decision log for queryable history (L2-4)
            decision_log = (
                DecisionLog(message_bus) if message_bus is not None else None
            )
            # Parse enforce mode from config
            try:
                enforce_mode = EnforceMode(self._config.permission_mode)
            except ValueError:
                enforce_mode = EnforceMode.AUDIT
            self._permission_policy = PermissionPolicy(
                self._audit_logger,
                mode=enforce_mode,
                blacklist=blacklist,
                rate_limit_per_min=self._config.permission_rate_limit_per_min,
                decision_log=decision_log,
            )
            self._permission_proxy = self._permission_policy.proxy
        # Workspace & artifacts
        self._workspace_binder: OpenCodeWorkspaceBinder | None = None
        self._artifact_manager: ArtifactManager | None = None
        if self._config.workspace_root:
            self._workspace_binder = OpenCodeWorkspaceBinder(
                self._config.workspace_root,
            )
            self._artifact_manager = ArtifactManager(self._workspace_binder)

        # Workspace lock & task manager (L2-2)
        self._workspace_lock = workspace_lock or (
            WorkspaceLock(message_bus) if message_bus is not None else None
        )
        self._task_manager = task_manager or (
            TaskManager(message_bus) if message_bus is not None else None
        )
        # Event store (L2-3)
        self._event_store = event_store or (
            EventStore(message_bus) if message_bus is not None else None
        )
        # Context injection & TTS hook (L2-5)
        self._context_injector = context_injector
        self._tts_hook: TTSHook | None = tts_hook
        if self._config.enable_tts_hook and self._tts_hook is None:
            self._tts_hook = _noop_tts_hook

        # Admin handler (L2-6)
        self._admin_handler = AdminHandler(
            config=self._config,
            runtime_pool=self._runtime_pool,
            task_manager=self._task_manager,
            permission_policy=self._permission_policy,
            audit_logger=self._audit_logger,
            workspace_root=self._config.workspace_root,
        )

    async def startup(self) -> None:
        """Start the Bridge — create HTTP client and optionally start runtime.

        If the runtime was already started by the app lifespan (via
        ``app.state.opencode_runtime``), this method detects the running
        state and skips redundant acquisition.
        """
        if self._started:
            return
        self._http_client = httpx.AsyncClient(
            timeout=httpx.Timeout(self._config.request_timeout),
        )
        # Pool mode: start the pool
        if self._runtime_pool is not None:
            await self._runtime_pool.startup()
        elif (
            self._config.auto_start_runtime
            and isinstance(self._runtime, OpenCodeRuntimeManager)
            and self._runtime.state == RuntimeState.STOPPED
        ):
            try:
                await self._runtime.acquire()
            except Exception:
                logger.exception("Failed to start OpenCode runtime")
        self._started = True
        if self._runtime_pool is not None:
            logger.info(
                "OpenCodeA2ABridge started (pool mode, max=%s)",
                self._runtime_pool.effective_max_runtimes,
            )
        else:
            logger.info(
                "OpenCodeA2ABridge started (a2a=%s, runtime=%s)",
                self._config.a2a_base_url,
                self._runtime.state.value if isinstance(self._runtime, OpenCodeRuntimeManager) else "unknown",
            )

    async def shutdown(self) -> None:
        """Shut down the Bridge — close HTTP client and recycle runtime."""
        if not self._started:
            return
        if self._http_client:
            await self._http_client.aclose()
            self._http_client = None
        # Close per-runtime clients
        for client in self._pool_clients.values():
            await client.aclose()
        self._pool_clients.clear()
        # Shutdown pool or single runtime
        if self._runtime_pool is not None:
            await self._runtime_pool.shutdown()
        else:
            await self._runtime.recycle()
        self._started = False
        logger.info("OpenCodeA2ABridge stopped")

    @property
    def message_bus(self) -> MessageBus:
        """Resolve MessageBus from app state or direct reference."""
        if self._message_bus is not None:
            return self._message_bus
        raise RuntimeError(
            "MessageBus not available. Pass it to __init__ or ensure "
            "the middleware is used within a FastAPI app with "
            "app.state.message_bus set.",
        )

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        """Intercept requests under ``route_prefix`` and proxy to opencode-a2a.

        For non-matching requests, pass through to the next middleware.
        """
        if not self._started:
            await self.startup()

        path = request.url.path
        prefix = self._config.route_prefix.rstrip("/")

        # Pass through if not under our route prefix
        if not path.startswith(prefix + "/") and path != prefix:
            return await call_next(request)

        # Route: /opencode/message:stream  → A2A SendStreamingMessage
        sub_path = path[len(prefix):].lstrip("/")
        if sub_path in ("message:stream", "message/stream", "v1/message:stream"):
            return await self._handle_message_stream(request)

        # Route: /opencode/task:cancel  → A2A CancelTask
        if sub_path in ("task:cancel", "task/cancel", "v1/task:cancel"):
            return await self._handle_task_cancel(request)

        # Route: /opencode/agent-card  → proxy agent card
        if sub_path in ("agent-card", ".well-known/agent-card.json"):
            return await self._handle_agent_card(request)

        # Route: /opencode/health  → bridge health check
        if sub_path in ("health", "healthz"):
            return await self._handle_health()

        # Route: /opencode/workspace/{session_id}/files → list workspace files
        # Route: /opencode/workspace/{session_id}/download/{path} → download file
        if sub_path.startswith("workspace/"):
            return await self._handle_workspace(request, sub_path)

        # Route: /opencode/events/{session_id} → replay mapped events (L2-3)
        # Route: /opencode/events/{session_id}/raw → replay raw A2A events (L2-3)
        if sub_path.startswith("events/"):
            return await self._handle_events(request, sub_path)

        # Route: /opencode/decisions/{session_id} → query permission decisions (L2-4)
        # Route: /opencode/decisions/{session_id}/stats → decision stats (L2-4)
        if sub_path.startswith("decisions/"):
            return await self._handle_decisions(request, sub_path)

        # Route: /opencode/admin/* → admin API (L2-6)
        if sub_path.startswith("admin"):
            return await self._admin_handler.handle(request, sub_path)

        # Route: /opencode/user/* → user auth API
        if sub_path.startswith("user/"):
            return await self._handle_user_auth(request, sub_path)

        # Unknown sub-route — pass through
        return await call_next(request)

    # ------------------------------------------------------------------
    # Route handlers
    # ------------------------------------------------------------------

    async def _handle_user_auth(self, request: Request, sub_path: str) -> Response:
        """Handle user authentication routes.

        Routes:
            user/auth/login   — user login (returns JWT)
            user/auth/me      — current user info
            user/auth/register — register a new user (if enabled)
        """
        from urllib.parse import unquote
        from ._user_auth import get_user_account_store, get_user_token_manager

        rest = unquote(sub_path[len("user/"):]).rstrip("/")

        # POST user/auth/login
        if rest == "auth/login" and request.method == "POST":
            try:
                body = await request.json()
            except Exception:
                return Response(
                    content=json.dumps({"error": "invalid JSON body"}),
                    status_code=400,
                    media_type="application/json",
                )
            username = body.get("username", "")
            password = body.get("password", "")
            if not username or not password:
                return Response(
                    content=json.dumps({"error": "username and password required"}),
                    status_code=400,
                    media_type="application/json",
                )
            store = get_user_account_store()
            account = store.verify(username, password)
            if account is None:
                return Response(
                    content=json.dumps({"error": "invalid credentials"}),
                    status_code=401,
                    media_type="application/json",
                )
            token_mgr = get_user_token_manager()
            token = token_mgr.create(account)
            return Response(
                content=json.dumps({
                    "token": token,
                    "account": account,
                }, ensure_ascii=False),
                media_type="application/json",
            )

        # GET user/auth/me
        if rest == "auth/me" and request.method == "GET":
            token_mgr = get_user_token_manager()
            payload = token_mgr.extract_from_request(request)
            if payload is None:
                return Response(
                    content=json.dumps({"error": "unauthorized"}),
                    status_code=401,
                    media_type="application/json",
                )
            store = get_user_account_store()
            account = store.get_account(payload.get("sub", ""))
            if account is None:
                return Response(
                    content=json.dumps({"error": "account not found"}),
                    status_code=404,
                    media_type="application/json",
                )
            return Response(
                content=json.dumps({"account": account}, ensure_ascii=False),
                media_type="application/json",
            )

        # POST user/auth/register (optional, controlled by env var)
        if rest == "auth/register" and request.method == "POST":
            allow_register = os.environ.get("AUTH_ALLOW_REGISTER", "false").lower() == "true"
            if not allow_register:
                return Response(
                    content=json.dumps({"error": "registration is disabled"}),
                    status_code=403,
                    media_type="application/json",
                )
            try:
                body = await request.json()
            except Exception:
                return Response(
                    content=json.dumps({"error": "invalid JSON body"}),
                    status_code=400,
                    media_type="application/json",
                )
            username = body.get("username", "")
            password = body.get("password", "")
            display_name = body.get("display_name", "")
            if not username or not password:
                return Response(
                    content=json.dumps({"error": "username and password required"}),
                    status_code=400,
                    media_type="application/json",
                )
            store = get_user_account_store()
            try:
                account = store.create_account(
                    username, password, role="user", display_name=display_name,
                )
            except ValueError as e:
                return Response(
                    content=json.dumps({"error": str(e)}),
                    status_code=409,
                    media_type="application/json",
                )
            token_mgr = get_user_token_manager()
            token = token_mgr.create(account)
            return Response(
                content=json.dumps({"token": token, "account": account}, ensure_ascii=False),
                status_code=201,
                media_type="application/json",
            )

        return Response(
            content=json.dumps({"error": f"unknown user auth route: {rest}"}),
            status_code=404,
            media_type="application/json",
        )

    def _extract_user_id(self, request: Request) -> str:
        """Extract user_id from the JWT in the Authorization header.

        Falls back to the ``X-User-ID`` header when
        ``AUTH_LEGACY_MODE=true`` is set (for testing/development).

        Returns an empty string if no token is present or verification
        fails — callers should treat this as "anonymous" and fall back
        to session-scoped workspace paths.
        """
        try:
            from ._user_auth import get_user_token_manager
            token_mgr = get_user_token_manager()
            payload = token_mgr.extract_from_request(request)
            if payload:
                return str(payload.get("sub", ""))
        except Exception:
            logger.debug("JWT extraction failed (non-critical)", exc_info=True)
        if os.environ.get("AUTH_LEGACY_MODE", "false").lower() == "true":
            return request.headers.get("X-User-ID", "")
        return ""

    @staticmethod
    def _inject_workspace_instruction(
        message: dict, user_id: str,
    ) -> tuple[dict, dict]:
        """Set per-user workspace directory in A2A message metadata.

        Uses the ``metadata.opencode.directory`` field (supported by
        opencode-a2a v1.1+) to route file operations to the user's
        isolated subdirectory.  This is a protocol-level mechanism —
        opencode-a2a resolves the relative path against its
        ``OPENCODE_WORKSPACE_ROOT`` and enforces sandbox boundaries.

        The resulting absolute path is:
        ``{OPENCODE_WORKSPACE_ROOT}/users/{user_id}/``

        Returns:
            Tuple of (updated message, metadata dict) where the metadata
            dict is suitable for placing at the JSON-RPC params level.
        """
        rel_path = f"users/{user_id}"
        metadata_obj = {"opencode": {"directory": rel_path}}

        # Set metadata at message level (for executor path)
        metadata = message.get("metadata")
        if metadata is None:
            metadata = {}
            message["metadata"] = metadata
        opencode_meta = metadata.get("opencode")
        if opencode_meta is None:
            opencode_meta = {}
            metadata["opencode"] = opencode_meta
        opencode_meta["directory"] = rel_path

        return message, metadata_obj

    async def _handle_message_stream(self, request: Request) -> Response:
        """Handle a streaming message request by proxying to opencode-a2a.

        The client sends a JSON body with ``message`` and optional
        ``session_id``.  The Bridge forwards this as a JSON-RPC
        ``SendStreamingMessage`` request to opencode-a2a, receives A2A SSE,
        converts events to :class:`AgentEvent`, publishes to MessageBus,
        and streams them back.
        """
        # Handle CORS preflight and empty-body requests gracefully
        if request.method == "OPTIONS":
            return Response(status_code=200)
        try:
            body = await request.json()
        except Exception:
            return Response(
                content=json.dumps(
                    {"error": "Request body must be valid JSON"},
                ),
                status_code=400,
                media_type="application/json",
            )
        raw_message = body.get("message", body)
        session_id = body.get("session_id") or _generate_id()

        # Normalize to A2A v1.0 Message object
        message = self._normalize_a2a_message(raw_message)
        user_text = self._extract_user_text(message)

        # Set contextId so opencode-a2a groups messages from the same
        # AgentScope session under a shared task context.
        message.setdefault("contextId", session_id)

        # Extract user_id from JWT (fallback to body field for backward compat)
        user_id = body.get("user_id", "") or self._extract_user_id(request)
        agent_id = body.get("agent_id", "")

        # Context injection (L2-5)
        if self._context_injector is not None:
            try:
                injection = await self._context_injector.inject(
                    session_id, user_text, message,
                    user_id=user_id, agent_id=agent_id,
                )
                message = OpenCodeContextInjector.apply(message, injection)
            except Exception:
                logger.debug(
                    "Context injection failed (non-critical)",
                    exc_info=True,
                )

        # Inject per-user workspace directory via A2A metadata.
        # Sets metadata.opencode.directory at both the message level
        # (for the executor) and the JSON-RPC params level (for the
        # JSON-RPC handler's extract_directory_from_metadata).
        user_dir_metadata = None
        if user_id:
            message, user_dir_metadata = self._inject_workspace_instruction(
                message, user_id,
            )

        # Build JSON-RPC request for opencode-a2a (A2A v1.0 method names)
        task_id = message.get("taskId") or body.get("task_id") or _generate_id()
        params: dict[str, Any] = {"message": message}
        if user_dir_metadata:
            params["metadata"] = user_dir_metadata
        rpc_request = {
            "jsonrpc": "2.0",
            "method": "SendStreamingMessage",
            "id": f"bridge-{task_id}",
            "params": params,
        }

        # Resolve MessageBus
        bus = self.message_bus
        events_key = MessageBusKeys.session_events(session_id)

        # Build A2A headers, adding extension negotiation header
        # when per-user directory metadata is present (required by
        # opencode-a2a v1.1+ to accept metadata.opencode.directory).
        http_a2a_headers = dict(self._config.a2a_headers)
        if user_dir_metadata:
            http_a2a_headers[_A2A_EXTENSIONS_HEADER] = _SESSION_BINDING_EXTENSION_URI

        # --- Pool mode: acquire runtime for this session ---
        http_binding: RuntimeBinding | None = None
        http_a2a_url = self._config.a2a_base_url
        if self._runtime_pool is not None:
            try:
                http_binding = await self._runtime_pool.acquire(session_id)
                http_a2a_url = http_binding.a2a_url
            except Exception:
                logger.exception(
                    "Failed to acquire runtime for HTTP session %s",
                    session_id,
                )

        async def _sse_generator() -> AsyncGenerator[str, None]:
            """Relay A2A SSE → AgentEvent → AgentScope SSE.

            Includes heartbeat comments and initial-connection retry.
            """
            # --- Workspace lock & task tracking (L2-2) ---
            ws_path = self._config.workspace_root or ""
            if http_binding:
                ws_path = http_binding.workspace_path or ws_path

            task_mgr = self._task_manager
            ws_lock = self._workspace_lock

            # Create task record
            if task_mgr:
                try:
                    await task_mgr.create(
                        task_id, session_id, user_text,
                        workspace_path=ws_path,
                    )
                except Exception:
                    logger.debug("Task create failed (non-critical)", exc_info=True)

            # Acquire workspace lock
            ws_lock_ctx = None
            if ws_lock and ws_path:
                try:
                    ws_lock_ctx = ws_lock.acquire(ws_path)
                    await ws_lock_ctx.__aenter__()
                except Exception:
                    logger.debug("Workspace lock acquire failed (non-critical)", exc_info=True)
                    ws_lock_ctx = None

            # Start task
            if task_mgr:
                try:
                    await task_mgr.start(task_id)
                except Exception:
                    logger.debug("Task start failed (non-critical)", exc_info=True)

            task_succeeded = False
            reply_text_parts: list[str] = []

            try:
                # Emit ReplyStart
                reply_id = _generate_id()
                start_event = self._event_mapper.create_reply_start(
                    session_id=session_id,
                    reply_id=reply_id,
                )
                yield await self._publish_event(bus, events_key, start_event)

                # Initial connection retry
                max_retries = 3
                retry_delay = 1.0
                a2a_iter: AsyncGenerator[A2ASSEEvent, None] | None = None
                connected = False
                first_terminal = False
                session_retried = False

                for attempt in range(max_retries):
                    try:
                        a2a_iter = self._stream_a2a(
                            rpc_request,
                            a2a_url=http_a2a_url,
                            headers=http_a2a_headers,
                        ).__aiter__()
                        # Verify connection by awaiting the first event
                        first_event = await asyncio.wait_for(
                            a2a_iter.__anext__(),
                            timeout=self._config.health_check_timeout,
                        )

                        # Detect stale opencode session and retry
                        if (
                            self._is_session_not_found(first_event)
                            and not session_retried
                        ):
                            session_retried = True
                            logger.warning(
                                "Session not found for session %s "
                                "(stale opencode session). Retrying "
                                "with fresh contextId.",
                                session_id,
                            )
                            new_ctx = f"{session_id}:retry:{_generate_id()}"
                            message["contextId"] = new_ctx
                            rpc_request["params"]["message"] = message
                            self._event_mapper.reset()
                            continue

                        connected = True
                        # Audit tool calls in the raw A2A event
                        await self._audit_a2a_tool_call(
                            first_event, session_id,
                            task_id=task_id, a2a_url=http_a2a_url,
                        )
                        await self._store_raw_event(session_id, first_event)
                        # Process first event
                        result = self._event_mapper.map_event(
                            first_event,
                            session_id=session_id,
                            reply_id=reply_id,
                            user_text=user_text,
                        )
                        for evt in result.events:
                            _collect_text(evt, reply_text_parts)
                            yield await self._publish_event(bus, events_key, evt)
                        if result.terminal:
                            first_terminal = True
                            break
                        break  # connection successful, exit retry loop
                    except (httpx.ConnectError, asyncio.TimeoutError):
                        if attempt < max_retries - 1:
                            logger.warning(
                                "A2A connection attempt %d/%d failed, retrying in %ss",
                                attempt + 1, max_retries, retry_delay,
                            )
                            yield ": retry\n\n"
                            await asyncio.sleep(retry_delay)
                            retry_delay *= 2
                            continue
                        logger.error(
                            "Cannot connect to opencode-a2a at %s after %d attempts",
                            http_a2a_url, max_retries,
                        )
                        end_event = self._event_mapper.create_reply_end(
                            session_id=session_id,
                            reply_id=reply_id,
                            finished_reason="interrupted",
                        )
                        yield await self._publish_event(bus, events_key, end_event)
                        return
                    except Exception:
                        logger.exception("Error during A2A stream relay")
                        end_event = self._event_mapper.create_reply_end(
                            session_id=session_id,
                            reply_id=reply_id,
                            finished_reason="interrupted",
                        )
                        yield await self._publish_event(bus, events_key, end_event)
                        return

                if not connected or a2a_iter is None:
                    return

                # If the first event was already terminal (e.g. error), skip streaming
                if first_terminal:
                    return

                # Stream remaining events with heartbeat
                terminal_emitted = False
                try:
                    while True:
                        try:
                            a2a_event = await asyncio.wait_for(
                                a2a_iter.__anext__(),
                                timeout=self._config.heartbeat_interval,
                            )
                        except asyncio.TimeoutError:
                            yield ": heartbeat\n\n"
                            continue
                        except StopAsyncIteration:
                            break

                        # Audit tool calls in the raw A2A event
                        await self._audit_a2a_tool_call(
                            a2a_event, session_id,
                            task_id=task_id, a2a_url=http_a2a_url,
                        )
                        await self._store_raw_event(session_id, a2a_event)

                        result = self._event_mapper.map_event(
                            a2a_event,
                            session_id=session_id,
                            reply_id=reply_id,
                            user_text=user_text,
                        )
                        for evt in result.events:
                            _collect_text(evt, reply_text_parts)
                            yield await self._publish_event(bus, events_key, evt)
                        if result.terminal:
                            terminal_emitted = True
                            for evt in result.events:
                                if isinstance(evt, ReplyEndEvent) and \
                                   evt.finished_reason == ReplyEndReason.COMPLETED:
                                    task_succeeded = True
                                    break
                            break
                except Exception:
                    logger.exception("Error during A2A stream relay")
                    end_event = self._event_mapper.create_reply_end(
                        session_id=session_id,
                        reply_id=reply_id,
                        finished_reason="interrupted",
                    )
                    yield await self._publish_event(bus, events_key, end_event)
                else:
                    if not terminal_emitted:
                        task_succeeded = True
                        end_event = self._event_mapper.create_reply_end(
                            session_id=session_id,
                            reply_id=reply_id,
                            finished_reason="completed",
                        )
                        yield await self._publish_event(bus, events_key, end_event)
                        # TTS hook (L2-5)
                        if self._tts_hook is not None:
                            try:
                                await self._tts_hook(
                                    session_id,
                                    reply_id,
                                    "".join(reply_text_parts),
                                )
                            except Exception:
                                logger.debug(
                                    "TTS hook failed (non-critical)",
                                    exc_info=True,
                                )
            finally:
                # Task complete/fail (L2-2)
                if task_mgr:
                    try:
                        if task_succeeded:
                            await task_mgr.complete(task_id)
                        else:
                            await task_mgr.fail(task_id, "stream interrupted")
                    except Exception:
                        logger.debug("Task complete/fail failed (non-critical)", exc_info=True)
                # Release workspace lock (L2-2)
                if ws_lock_ctx:
                    try:
                        await ws_lock_ctx.__aexit__(None, None, None)
                    except Exception:
                        logger.debug("Workspace lock release failed (non-critical)", exc_info=True)
                # Release runtime back to pool
                if http_binding and self._runtime_pool is not None:
                    await self._runtime_pool.release(session_id)

        return StreamingResponse(
            _sse_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    async def stream_events(
        self,
        session_id: str,
        user_text: str,
        message: dict[str, Any] | None = None,
        *,
        user_id: str = "",
        agent_id: str = "",
    ) -> AsyncGenerator[AgentEvent, None]:
        """Stream AgentEvents from opencode-a2a without HTTP/SSE wrapping.

        This is the non-HTTP counterpart to ``_handle_message_stream``.
        It yields :class:`AgentEvent` objects that the caller (typically
        :class:`ChatService`) publishes to the MessageBus and uses to
        build a reply message.

        When a :class:`OpenCodeRuntimePool` is configured, the Bridge
        acquires a runtime for ``session_id`` (with session affinity)
        and streams from that runtime's A2A adapter.  The runtime is
        released when the stream ends.

        Args:
            session_id: Target session ID.
            user_text: Plain text of the user's message.
            message: Optional pre-built A2A message dict.  When
                ``None``, a minimal message is constructed from
                ``user_text``.
        """
        if not self._started:
            await self.startup()

        # Normalize to A2A v1.0 Message object
        if message is None:
            message = {
                "messageId": _generate_id(),
                "role": "ROLE_USER",
                "parts": [{"text": user_text}],
            }
        else:
            message = self._normalize_a2a_message(message)

        # Set contextId so opencode-a2a groups messages from the same
        # AgentScope session under a shared task context.
        message.setdefault("contextId", session_id)

        # Context injection (L2-5)
        if self._context_injector is not None:
            try:
                injection = await self._context_injector.inject(
                    session_id, user_text, message,
                    user_id=user_id, agent_id=agent_id,
                )
                message = OpenCodeContextInjector.apply(message, injection)
            except Exception:
                logger.debug(
                    "Context injection failed (non-critical)",
                    exc_info=True,
                )

        # Inject per-user workspace directory via A2A metadata
        user_dir_metadata = None
        if user_id:
            message, user_dir_metadata = self._inject_workspace_instruction(
                message, user_id,
            )

        # Ensure user directory exists on shared volume before A2A request
        if user_id and self._workspace_binder:
            try:
                self._workspace_binder.resolve(session_id, user_id=user_id)
            except Exception:
                logger.debug(
                    "User dir creation failed (non-critical)", exc_info=True,
                )

        # Build JSON-RPC request for opencode-a2a
        task_id = message.get("taskId") or _generate_id()
        params: dict[str, Any] = {"message": message}
        if user_dir_metadata:
            params["metadata"] = user_dir_metadata
        rpc_request = {
            "jsonrpc": "2.0",
            "method": "SendStreamingMessage",
            "id": f"bridge-{task_id}",
            "params": params,
        }

        # Build A2A headers, adding extension negotiation header
        # when per-user directory metadata is present.
        a2a_headers = dict(self._config.a2a_headers)
        if user_dir_metadata:
            a2a_headers[_A2A_EXTENSIONS_HEADER] = _SESSION_BINDING_EXTENSION_URI

        # --- Pool mode: acquire runtime for this session ---
        binding: RuntimeBinding | None = None
        a2a_url = self._config.a2a_base_url
        if self._runtime_pool is not None:
            try:
                binding = await self._runtime_pool.acquire(session_id)
                a2a_url = binding.a2a_url
                logger.debug(
                    "Session %s acquired runtime (a2a=%s)",
                    session_id, a2a_url,
                )
            except Exception:
                logger.exception(
                    "Failed to acquire runtime for session %s, "
                    "falling back to default a2a_url",
                    session_id,
                )

        # --- Workspace lock & task tracking (L2-2) ---
        workspace_path = self._config.workspace_root or ""
        if binding:
            workspace_path = binding.workspace_path or workspace_path

        task_mgr = self._task_manager
        ws_lock = self._workspace_lock

        # Create task record
        if task_mgr:
            try:
                await task_mgr.create(
                    task_id, session_id, user_text,
                    workspace_path=workspace_path,
                )
            except Exception:
                logger.debug("Task create failed (non-critical)", exc_info=True)

        # Acquire workspace lock
        ws_lock_ctx = None
        if ws_lock and workspace_path:
            try:
                ws_lock_ctx = ws_lock.acquire(workspace_path)
                await ws_lock_ctx.__aenter__()
            except Exception:
                logger.debug("Workspace lock acquire failed (non-critical)", exc_info=True)
                ws_lock_ctx = None

        # Start task
        if task_mgr:
            try:
                await task_mgr.start(task_id)
            except Exception:
                logger.debug("Task start failed (non-critical)", exc_info=True)

        task_succeeded = False
        reply_text_parts: list[str] = []

        try:
            # Emit ReplyStart
            reply_id = _generate_id()
            yield self._event_mapper.create_reply_start(
                session_id=session_id,
                reply_id=reply_id,
            )

            # Connection retry
            max_retries = 3
            retry_delay = 1.0
            a2a_iter: AsyncGenerator[A2ASSEEvent, None] | None = None
            connected = False
            first_terminal = False
            session_retried = False

            for attempt in range(max_retries):
                try:
                    a2a_iter = self._stream_a2a(
                        rpc_request,
                        a2a_url=a2a_url,
                        headers=a2a_headers,
                    ).__aiter__()
                    first_event = await asyncio.wait_for(
                        a2a_iter.__anext__(),
                        timeout=self._config.health_check_timeout,
                    )

                    # Detect stale opencode session (container restart)
                    # and retry with a fresh contextId so opencode-a2a
                    # creates a new opencode session instead of reusing
                    # the lost one.
                    if (
                        self._is_session_not_found(first_event)
                        and not session_retried
                    ):
                        session_retried = True
                        logger.warning(
                            "Session not found for AgentScope session "
                            "%s (stale opencode session, likely after "
                            "container restart). Retrying with fresh "
                            "contextId.",
                            session_id,
                        )
                        new_ctx = f"{session_id}:retry:{_generate_id()}"
                        message["contextId"] = new_ctx
                        rpc_request["params"]["message"] = message
                        self._event_mapper.reset()
                        continue

                    connected = True
                    await self._audit_a2a_tool_call(
                        first_event, session_id,
                        task_id=task_id, a2a_url=a2a_url,
                    )
                    await self._store_raw_event(session_id, first_event)
                    result = self._event_mapper.map_event(
                        first_event,
                        session_id=session_id,
                        reply_id=reply_id,
                        user_text=user_text,
                    )
                    for evt in result.events:
                        yield evt
                    if result.terminal:
                        first_terminal = True
                        for evt in result.events:
                            if isinstance(evt, ReplyEndEvent) and \
                               evt.finished_reason == ReplyEndReason.COMPLETED:
                                task_succeeded = True
                                break
                        break
                    break  # connection successful
                except (httpx.ConnectError, asyncio.TimeoutError):
                    if attempt < max_retries - 1:
                        logger.warning(
                            "A2A connection attempt %d/%d failed, retrying"
                            " in %ss",
                            attempt + 1,
                            max_retries,
                            retry_delay,
                        )
                        await asyncio.sleep(retry_delay)
                        retry_delay *= 2
                        continue
                    logger.error(
                        "Cannot connect to opencode-a2a at %s after %d"
                        " attempts",
                        a2a_url,
                        max_retries,
                    )
                    yield self._event_mapper.create_reply_end(
                        session_id=session_id,
                        reply_id=reply_id,
                        finished_reason="interrupted",
                    )
                    return
                except Exception:
                    logger.exception("Error during A2A stream relay")
                    yield self._event_mapper.create_reply_end(
                        session_id=session_id,
                        reply_id=reply_id,
                        finished_reason="interrupted",
                    )
                    return

            if not connected or a2a_iter is None:
                return
            if first_terminal:
                return

            # Stream remaining events
            terminal_emitted = False
            try:
                while True:
                    try:
                        a2a_event = await asyncio.wait_for(
                            a2a_iter.__anext__(),
                            timeout=self._config.heartbeat_interval,
                        )
                    except asyncio.TimeoutError:
                        continue
                    except StopAsyncIteration:
                        break

                    await self._audit_a2a_tool_call(
                        a2a_event, session_id,
                        task_id=task_id, a2a_url=a2a_url,
                    )
                    await self._store_raw_event(session_id, a2a_event)
                    result = self._event_mapper.map_event(
                        a2a_event,
                        session_id=session_id,
                        reply_id=reply_id,
                        user_text=user_text,
                    )
                    for evt in result.events:
                        _collect_text(evt, reply_text_parts)
                        yield evt
                    if result.terminal:
                        terminal_emitted = True
                        for evt in result.events:
                            if isinstance(evt, ReplyEndEvent) and \
                               evt.finished_reason == ReplyEndReason.COMPLETED:
                                task_succeeded = True
                                break
                        break
            except Exception:
                logger.exception("Error during A2A stream relay")
                yield self._event_mapper.create_reply_end(
                    session_id=session_id,
                    reply_id=reply_id,
                    finished_reason="interrupted",
                )
            else:
                if not terminal_emitted:
                    task_succeeded = True
                    yield self._event_mapper.create_reply_end(
                        session_id=session_id,
                        reply_id=reply_id,
                        finished_reason="completed",
                    )
                    # TTS hook (L2-5)
                    if self._tts_hook is not None:
                        try:
                            await self._tts_hook(
                                session_id,
                                reply_id,
                                "".join(reply_text_parts),
                            )
                        except Exception:
                            logger.debug(
                                "TTS hook failed (non-critical)",
                                exc_info=True,
                            )
        finally:
            # Task complete/fail (L2-2)
            if task_mgr:
                try:
                    if task_succeeded:
                        await task_mgr.complete(task_id)
                    else:
                        await task_mgr.fail(task_id, "stream interrupted")
                except Exception:
                    logger.debug("Task complete/fail failed (non-critical)", exc_info=True)
            # Release workspace lock (L2-2)
            if ws_lock_ctx:
                try:
                    await ws_lock_ctx.__aexit__(None, None, None)
                except Exception:
                    logger.debug("Workspace lock release failed (non-critical)", exc_info=True)
            # Release runtime back to pool
            if binding and self._runtime_pool is not None:
                await self._runtime_pool.release(session_id)

    async def _handle_agent_card(self, request: Request) -> Response:
        """Proxy the agent card from opencode-a2a.

        In pool mode, tries each running runtime until one responds.
        In single-runtime mode, uses the default config URL.
        """
        if not self._http_client:
            return Response(
                content=json.dumps({"error": "bridge not started"}),
                status_code=503,
                media_type="application/json",
            )
        headers: dict[str, str] = {}
        if self._config.a2a_bearer_token:
            headers["Authorization"] = f"Bearer {self._config.a2a_bearer_token}"

        # Build list of URLs to try
        urls_to_try: list[str] = [f"{self._config.a2a_base_url}/.well-known/agent-card.json"]
        if self._runtime_pool is not None:
            runtimes = await self._runtime_pool.list_runtimes()
            for rt in runtimes:
                if rt.state == RuntimeState.RUNNING:
                    rt_url = f"http://{self._config.a2a_host}:{self._config.a2a_port + rt.port_offset}/.well-known/agent-card.json"
                    if rt_url not in urls_to_try:
                        urls_to_try.append(rt_url)

        for url in urls_to_try:
            try:
                resp = await self._http_client.get(url, headers=headers)
                if resp.status_code == 200:
                    return Response(
                        content=resp.content,
                        status_code=resp.status_code,
                        media_type="application/json",
                    )
            except httpx.ConnectError:
                continue

        return Response(
            content=json.dumps({"error": "opencode-a2a not reachable"}),
            status_code=503,
            media_type="application/json",
        )

    async def _handle_health(self) -> Response:
        """Return bridge health status.

        In pool mode, returns aggregate pool stats.  In single-runtime
        mode, returns the single runtime's health.
        """
        if self._runtime_pool is not None:
            stats = await self._runtime_pool.stats()
            health_list = await self._runtime_pool.healthcheck_all()
            any_healthy = any(h.a2a_reachable for _, h in health_list)
            return Response(
                content=json.dumps({
                    "mode": "pool",
                    "healthy": any_healthy,
                    "pool": {
                        "total": stats.total,
                        "running": stats.running,
                        "idle": stats.idle,
                        "busy": stats.busy,
                        "stopped": stats.stopped,
                        "unhealthy": stats.unhealthy,
                    },
                    "runtimes": [
                        {"id": rt_id, "state": h.state.value, "detail": h.detail}
                        for rt_id, h in health_list
                    ],
                }),
                status_code=200 if any_healthy else 503,
                media_type="application/json",
            )
        # Single-runtime mode
        health = await self._runtime.healthcheck()
        return Response(
            content=json.dumps({
                "mode": "single",
                "healthy": health.a2a_reachable,
                "a2a_reachable": health.a2a_reachable,
                "opencode_reachable": health.opencode_reachable,
                "state": health.state.value,
                "detail": health.detail,
            }),
            status_code=200 if health.a2a_reachable else 503,
            media_type="application/json",
        )

    async def _handle_task_cancel(self, request: Request) -> Response:
        """Forward a task/cancel request to opencode-a2a.

        The client sends ``{"id": "..."}`` and the Bridge forwards
        it as a JSON-RPC ``CancelTask`` request.  In pool mode, tries
        each running runtime until one accepts the cancel.
        """
        if not self._http_client:
            return Response(
                content=json.dumps({"error": "bridge not started"}),
                status_code=503,
                media_type="application/json",
            )
        body = await request.json()
        task_id = body.get("id", body.get("taskId", body.get("task_id", "")))
        rpc_request = {
            "jsonrpc": "2.0",
            "method": "CancelTask",
            "id": f"bridge-cancel-{task_id}",
            "params": {
                "id": task_id,
            },
        }

        # Build list of URLs to try
        urls_to_try: list[str] = [f"{self._config.a2a_base_url}/"]
        if self._runtime_pool is not None:
            runtimes = await self._runtime_pool.list_runtimes()
            for rt in runtimes:
                if rt.state == RuntimeState.RUNNING:
                    rt_url = f"http://{self._config.a2a_host}:{self._config.a2a_port + rt.port_offset}/"
                    if rt_url not in urls_to_try:
                        urls_to_try.append(rt_url)

        for url in urls_to_try:
            try:
                resp = await self._http_client.post(
                    url,
                    json=rpc_request,
                    headers=self._config.a2a_headers,
                )
                if resp.status_code == 200:
                    return Response(
                        content=resp.content,
                        status_code=resp.status_code,
                        media_type="application/json",
                    )
            except httpx.ConnectError:
                continue

        return Response(
            content=json.dumps({"error": "opencode-a2a not reachable"}),
            status_code=503,
            media_type="application/json",
        )

    async def _handle_workspace(self, request: Request, sub_path: str) -> Response:
        """Handle workspace file listing and download requests.

        Routes:
            workspace/{session_id}/files — list files
            workspace/{session_id}/download/{file_path} — download a file
            workspace/{session_id}/info/{file_path} — file metadata
        """
        if not self._artifact_manager:
            return Response(
                content=json.dumps({"error": "workspace not configured"}),
                status_code=503,
                media_type="application/json",
            )

        # URL-decode the sub_path in case the framework didn't decode it
        # (needed for non-ASCII filenames like Chinese)
        from urllib.parse import unquote
        sub_path = unquote(sub_path)

        # Parse: workspace/{session_id}/{action}/{file_path...}
        parts = sub_path.split("/", 2)  # ["workspace", session_id, rest]
        if len(parts) < 3:
            return Response(
                content=json.dumps({"error": "missing session_id"}),
                status_code=400,
                media_type="application/json",
            )
        session_id = parts[1]
        rest = parts[2]

        # Extract user_id from JWT for per-user workspace isolation
        user_id = self._extract_user_id(request)

        try:
            if rest == "files" or rest == "files/":
                files = self._artifact_manager.list_files(
                    session_id, user_id=user_id,
                )
                return Response(
                    content=json.dumps({"files": files, "session_id": session_id}),
                    media_type="application/json",
                )

            if rest.startswith("download/"):
                file_path = rest[len("download/"):]
                content, media_type, filename = self._artifact_manager.read_file(
                    session_id, file_path, user_id=user_id,
                )
                # RFC 5987: use filename* for non-ASCII filenames
                from urllib.parse import quote
                quoted = quote(filename)
                disposition = f"attachment; filename=\"{quoted}\"; filename*=UTF-8''{quoted}"
                return Response(
                    content=content,
                    media_type=media_type,
                    headers={
                        "Content-Disposition": disposition,
                    },
                )

            if rest.startswith("info/"):
                file_path = rest[len("info/"):]
                info = self._artifact_manager.file_info(
                    session_id, file_path, user_id=user_id,
                )
                return Response(
                    content=json.dumps(info),
                    media_type="application/json",
                )

            return Response(
                content=json.dumps({"error": f"unknown workspace action: {rest}"}),
                status_code=404,
                media_type="application/json",
            )
        except FileNotFoundError:
            return Response(
                content=json.dumps({"error": "file not found"}),
                status_code=404,
                media_type="application/json",
            )
        except IsADirectoryError:
            return Response(
                content=json.dumps({"error": "path is a directory"}),
                status_code=400,
                media_type="application/json",
            )
        except ValueError as e:
            logger.warning(
                "Workspace access denied: session=%s rest=%s error=%s",
                session_id, rest, e,
            )
            return Response(
                content=json.dumps({"error": str(e)}),
                status_code=403,
                media_type="application/json",
            )

    async def _handle_events(self, request: Request, sub_path: str) -> Response:
        """Handle event replay and query requests (L2-3).

        Routes:
            events/{session_id} — replay mapped AgentEvents
            events/{session_id}/raw — replay raw A2A SSE events

        Query params:
            since — cursor (entry ID) to start after
            max_count — max entries (default 1000)
        """
        if self._event_store is None:
            return Response(
                content=json.dumps({"error": "event store not configured"}),
                status_code=503,
                media_type="application/json",
            )

        from urllib.parse import unquote
        sub_path = unquote(sub_path)

        parts = sub_path.split("/", 2)  # ["events", session_id, rest]
        if len(parts) < 2:
            return Response(
                content=json.dumps({"error": "missing session_id"}),
                status_code=400,
                media_type="application/json",
            )
        session_id = parts[1]
        rest = parts[2] if len(parts) > 2 else ""

        since = request.query_params.get("since")
        max_count = int(request.query_params.get("max_count", "1000"))

        try:
            if rest == "raw" or rest == "raw/":
                entries = await self._event_store.replay_raw(
                    session_id, since=since, max_count=max_count,
                )
                return Response(
                    content=json.dumps({
                        "events": [
                            {"id": eid, "data": evt}
                            for eid, evt in entries
                        ],
                        "session_id": session_id,
                        "count": len(entries),
                    }, ensure_ascii=False),
                    media_type="application/json",
                )

            # Default: replay mapped events
            entries = await self._event_store.replay(
                session_id, since=since, max_count=max_count,
            )
            return Response(
                content=json.dumps({
                    "events": [
                        {"id": eid, "data": evt}
                        for eid, evt in entries
                    ],
                    "session_id": session_id,
                    "count": len(entries),
                }, ensure_ascii=False),
                media_type="application/json",
            )
        except Exception:
            logger.exception("Error replaying events for session %s", session_id)
            return Response(
                content=json.dumps({"error": "internal error"}),
                status_code=500,
                media_type="application/json",
            )

    async def _store_raw_event(
        self,
        session_id: str,
        a2a_event: A2ASSEEvent,
    ) -> None:
        """Store a raw A2A SSE event for debugging and replay (L2-3).

        Non-critical: failures are logged but do not interrupt streaming.
        """
        if self._event_store is None:
            return
        try:
            await self._event_store.append_raw(session_id, {
                "method": a2a_event.method,
                "params": a2a_event.params,
            })
        except Exception:
            logger.debug("Raw event store failed (non-critical)", exc_info=True)

    async def _handle_decisions(self, request: Request, sub_path: str) -> Response:
        """Handle permission decision query requests (L2-4).

        Routes:
            decisions/{session_id} — list decisions
            decisions/{session_id}/stats — aggregate stats

        Query params:
            since — cursor (entry ID) to start after
            max_count — max entries (default 100)
        """
        from urllib.parse import unquote
        sub_path = unquote(sub_path)

        parts = sub_path.split("/", 2)  # ["decisions", session_id, rest?]
        if len(parts) < 2:
            return Response(
                content=json.dumps({"error": "missing session_id"}),
                status_code=400,
                media_type="application/json",
            )
        session_id = parts[1]
        rest = parts[2] if len(parts) > 2 else ""

        policy = self._permission_policy
        if policy is None or policy.decision_log is None:
            return Response(
                content=json.dumps({"error": "decision log not configured"}),
                status_code=503,
                media_type="application/json",
            )

        try:
            if rest == "stats" or rest == "stats/":
                stats = await policy.decision_log.stats(session_id)
                return Response(
                    content=json.dumps(stats, ensure_ascii=False),
                    media_type="application/json",
                )

            since = request.query_params.get("since")
            max_count = int(request.query_params.get("max_count", "100"))
            entries = await policy.decision_log.query(
                session_id, since=since, max_count=max_count,
            )
            return Response(
                content=json.dumps({
                    "session_id": session_id,
                    "decisions": [
                        {"id": eid, "data": evt}
                        for eid, evt in entries
                    ],
                    "count": len(entries),
                }, ensure_ascii=False),
                media_type="application/json",
            )
        except Exception:
            logger.exception("Error querying decisions for session %s", session_id)
            return Response(
                content=json.dumps({"error": "internal error"}),
                status_code=500,
                media_type="application/json",
            )

    def _make_cancel_callback(
        self,
        task_id: str,
        a2a_url: str | None,
        session_id: str,
    ) -> Callable[[], Awaitable[None]]:
        """Create a cancel callback for ENFORCE mode (L2-4).

        Returns an async callable that sends a CancelTask JSON-RPC
        request to opencode-a2a to cancel the given task.
        """
        async def _cancel() -> None:
            url = f"{a2a_url or self._config.a2a_base_url}/"
            rpc_request = {
                "jsonrpc": "2.0",
                "method": "CancelTask",
                "id": f"enforce-cancel-{task_id}",
                "params": {"id": task_id},
            }
            client = self._http_client
            if client is None:
                return
            try:
                resp = await client.post(
                    url,
                    json=rpc_request,
                    headers=self._config.a2a_headers,
                )
                if resp.status_code != 200:
                    logger.warning(
                        "Enforce cancel failed: %s %s",
                        resp.status_code,
                        resp.text[:200],
                    )
            except Exception:
                logger.debug("Enforce cancel request failed (non-critical)", exc_info=True)

        return _cancel

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------


    async def _stream_a2a(
        self,
        rpc_request: dict[str, Any],
        *,
        a2a_url: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> AsyncGenerator[A2ASSEEvent, None]:
        """Send a JSON-RPC request to opencode-a2a and yield parsed SSE events.

        Args:
            rpc_request: JSON-RPC request dict.
            a2a_url: Override A2A base URL (used in pool mode).  When
                ``None``, uses ``config.a2a_base_url``.
            headers: Override HTTP headers (used in pool mode).  When
                ``None``, uses ``config.a2a_headers``.
        """
        if not self._http_client:
            raise RuntimeError("HTTP client not initialized")

        url = f"{a2a_url or self._config.a2a_base_url}/"
        req_headers = headers or self._config.a2a_headers
        async with self._http_client.stream(
            "POST",
            url,
            json=rpc_request,
            headers=req_headers,
        ) as resp:
            if resp.status_code != 200:
                body = await resp.aread()
                body_text = body.decode("utf-8", errors="replace")[:500]
                logger.error(
                    "A2A request failed: %s %s",
                    resp.status_code,
                    body_text[:200],
                )
                # Yield a synthetic error event so the caller can
                # detect session-not-found and retry if needed.
                yield A2ASSEEvent(
                    method="error",
                    params={
                        "code": resp.status_code,
                        "message": body_text,
                    },
                    raw=body_text,
                )
                return

            buffer = ""
            async for line in resp.aiter_lines():
                if not line:
                    # Empty line = SSE event boundary
                    if buffer:
                        event = self._parse_sse_event(buffer)
                        if event:
                            yield event
                        buffer = ""
                    continue
                if line.startswith(":"):
                    # Heartbeat comment
                    continue
                if line.startswith("data: "):
                    buffer = line[6:]
                elif line.startswith("data:"):
                    buffer = line[5:]

            # Flush remaining buffer
            if buffer:
                event = self._parse_sse_event(buffer)
                if event:
                    yield event

    def _parse_sse_event(self, data: str) -> A2ASSEEvent | None:
        """Parse a single SSE data payload into an :class:`A2ASSEEvent`.

        opencode-a2a JSON-RPC SSE responses wrap events in ``result``:
        ``{"jsonrpc":"2.0","id":"...","result":{"artifactUpdate":{...}}}``
        ``{"jsonrpc":"2.0","id":"...","result":{"statusUpdate":{...}}}``

        The HTTP+JSON endpoint returns events directly:
        ``{"artifactUpdate":{...}}``
        ``{"statusUpdate":{...}}``
        """
        try:
            obj = json.loads(data)
        except json.JSONDecodeError:
            return None

        # JSON-RPC error response (top-level "error", no "result")
        if "error" in obj and "result" not in obj:
            return A2ASSEEvent(
                method="error",
                params=obj["error"],
                raw=data,
            )

        # JSON-RPC response: extract from result
        if "result" in obj and isinstance(obj["result"], dict):
            result = obj["result"]
            if "artifactUpdate" in result:
                return A2ASSEEvent(
                    method="artifactUpdate",
                    params=result["artifactUpdate"],
                    raw=data,
                )
            if "statusUpdate" in result:
                return A2ASSEEvent(
                    method="statusUpdate",
                    params=result["statusUpdate"],
                    raw=data,
                )
            if "error" in obj:
                return A2ASSEEvent(
                    method="error",
                    params=obj["error"],
                    raw=data,
                )
            return None

        # HTTP+JSON response: direct event
        if "artifactUpdate" in obj:
            return A2ASSEEvent(
                method="artifactUpdate",
                params=obj["artifactUpdate"],
                raw=data,
            )
        if "statusUpdate" in obj:
            return A2ASSEEvent(
                method="statusUpdate",
                params=obj["statusUpdate"],
                raw=data,
            )

        # Fallback: old-style method/params (standard A2A SDK)
        method = obj.get("method", "")
        params = obj.get("params", {})
        if method:
            return A2ASSEEvent(method=method, params=params, raw=data)
        return None

    async def _publish_event(
        self,
        bus: MessageBus,
        key: str,
        event: AgentEvent,
    ) -> str:
        """Publish event to MessageBus and return SSE data line.

        The SSE data line includes an ``id:`` field (the replay log
        entry ID) so clients can resume with ``Last-Event-ID``.
        """
        event_dict = event.model_dump(mode="json")
        entry_id = await bus.log_append(
            key,
            event_dict,
            max_len=MessageBusKeys.SESSION_REPLAY_MAX_LEN,
        )
        await bus.publish(key, event_dict)
        return f"id: {entry_id}\ndata: {json.dumps(event_dict, ensure_ascii=False)}\n\n"

    @staticmethod
    def _normalize_a2a_message(raw: dict[str, Any] | str) -> dict[str, Any]:
        """Normalize a client message into an opencode-a2a Message object.

        opencode-a2a uses protobuf-based Message (``lf.a2a.v1.Message``)
        which differs from the Python A2A SDK:
        - No ``kind`` field
        - ``role`` uses ``ROLE_USER`` / ``ROLE_AGENT`` (not ``user`` / ``agent``)
        - Parts use direct fields (``text``, ``raw``, ``url``, ``data``)
          instead of ``{kind: "text", text: "..."}``
        """
        if isinstance(raw, str):
            return {
                "messageId": _generate_id(),
                "role": "ROLE_USER",
                "parts": [{"text": raw}],
            }
        msg = dict(raw)
        # Remove 'kind' if present (protobuf Message has no such field)
        msg.pop("kind", None)
        msg.setdefault("messageId", _generate_id())
        # Normalize role to ROLE_* format
        role = msg.get("role", "user")
        if role == "user":
            msg["role"] = "ROLE_USER"
        elif role == "agent":
            msg["role"] = "ROLE_AGENT"
        elif not role.startswith("ROLE_"):
            msg["role"] = "ROLE_USER"
        # Normalize parts: convert {kind: "text", text: "..."} → {text: "..."}
        if "parts" not in msg:
            msg["parts"] = []
        else:
            normalized_parts = []
            for part in msg["parts"]:
                if isinstance(part, dict):
                    if "kind" in part and "text" in part:
                        # Convert A2A SDK format to protobuf format
                        normalized_parts.append({"text": part["text"]})
                    else:
                        normalized_parts.append(part)
                else:
                    normalized_parts.append(part)
            msg["parts"] = normalized_parts
        return msg

    @staticmethod
    def _is_session_not_found(event: A2ASSEEvent) -> bool:
        """Check if an A2A event indicates a 'Session not found' error.

        When opencode serve restarts, sessions are lost but opencode-a2a
        still has stale contextId → session mappings.  opencode-a2a returns
        either a JSON-RPC error or a TASK_STATE_FAILED status with the
        error details.
        """
        if event.method == "error":
            params = event.params
            msg = ""
            if isinstance(params, dict):
                msg = str(params.get("message", ""))
                # Also check nested detail
                detail = params.get("data", {})
                if isinstance(detail, dict):
                    msg += " " + str(detail.get("message", ""))
            return "not found" in msg.lower() or "session" in msg.lower()

        if event.method == "statusUpdate":
            params = event.params
            status = params.get("status", {})
            state = status.get("state", "")
            if state == "TASK_STATE_FAILED":
                # Check if the error details mention session not found
                raw = event.raw or ""
                return "not found" in raw.lower() or "session not found" in raw.lower()

        return False

    @staticmethod
    def _extract_user_text(message: dict[str, Any]) -> str:
        """Extract plain text from an A2A message for echo suppression.

        Handles both protobuf-style parts (``{text: "..."}``) and
        A2A SDK-style parts (``{kind: "text", text: "..."}``).
        """
        parts = message.get("parts", [])
        texts = []
        for part in parts:
            if isinstance(part, dict):
                if "text" in part:
                    texts.append(part["text"])
                elif part.get("kind") == "text":
                    texts.append(part.get("text", ""))
        return " ".join(texts)

    async def _audit_a2a_tool_call(
        self,
        a2a_event: A2ASSEEvent,
        session_id: str,
        *,
        task_id: str = "",
        a2a_url: str | None = None,
    ) -> None:
        """Audit and enforce tool calls from an A2A ``artifact/update`` event.

        Extracts tool name and arguments from the raw A2A event data
        and passes them through the :class:`PermissionPolicy` for
        blacklist checking, rate limiting, decision logging, and
        enforcement (L2-4).

        In ENFORCE mode, denied tool calls trigger a CancelTask
        JSON-RPC request to opencode-a2a.
        """
        if not self._permission_policy:
            return
        if a2a_event.method != "artifactUpdate":
            return
        params = a2a_event.params
        artifact = params.get("artifact", {})
        metadata = artifact.get("metadata", {})
        if not isinstance(metadata, dict):
            return
        shared = metadata.get("shared", {})
        if not isinstance(shared, dict):
            return
        stream_meta = shared.get("stream", {})
        if not isinstance(stream_meta, dict):
            return
        block_type = stream_meta.get("block_type", "")
        if block_type != "tool_call":
            return
        parts = artifact.get("parts", [])
        for part in parts:
            if not isinstance(part, dict) or part.get("kind") != "data":
                continue
            data = part.get("data", {})
            if not isinstance(data, dict):
                continue
            tool_name = data.get("tool", "unknown")
            # Build cancel callback for ENFORCE mode
            cancel_cb = None
            if (
                self._permission_policy.mode == EnforceMode.ENFORCE
                and task_id
            ):
                cancel_cb = self._make_cancel_callback(
                    task_id, a2a_url, session_id,
                )
            await self._permission_policy.enforce(
                session_id=session_id,
                tool_name=tool_name,
                tool_args=data,
                task_id=task_id,
                cancel_callback=cancel_cb,
            )
