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
from collections.abc import AsyncGenerator, Awaitable, Callable
from typing import Any

import httpx
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse
from starlette.types import ASGIApp

from ..._utils._common import _generate_id
from ...event import AgentEvent, EventType
from ..message_bus import MessageBus, MessageBusKeys
from ._artifact import ArtifactManager
from ._audit import AuditLogger
from ._config import OpenCodeBridgeConfig
from ._events import OpenCodeEventMapper
from ._permission import PermissionProxy
from ._runtime import OpenCodeRuntimeManager
from ._types import A2ASSEEvent, RuntimeState
from ._workspace import OpenCodeWorkspaceBinder

logger = logging.getLogger(__name__)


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
        """
        super().__init__(app)
        self._config = config or OpenCodeBridgeConfig()
        self._message_bus = message_bus
        self._runtime = runtime_manager or OpenCodeRuntimeManager(self._config)
        self._event_mapper = OpenCodeEventMapper()
        self._http_client: httpx.AsyncClient | None = None
        self._started = False
        # Audit & permission
        self._audit_logger = AuditLogger(self._config.audit_log_dir)
        self._permission_proxy: PermissionProxy | None = None
        if self._config.enable_permission_audit:
            blacklist = set(self._config.tool_blacklist) if self._config.tool_blacklist else None
            self._permission_proxy = PermissionProxy(
                self._audit_logger,
                blacklist=blacklist,
            )
        # Workspace & artifacts
        self._workspace_binder: OpenCodeWorkspaceBinder | None = None
        self._artifact_manager: ArtifactManager | None = None
        if self._config.workspace_root:
            self._workspace_binder = OpenCodeWorkspaceBinder(
                self._config.workspace_root,
            )
            self._artifact_manager = ArtifactManager(self._workspace_binder)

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
        if (
            self._config.auto_start_runtime
            and self._runtime.state == RuntimeState.STOPPED
        ):
            try:
                await self._runtime.acquire()
            except Exception:
                logger.exception("Failed to start OpenCode runtime")
        self._started = True
        logger.info(
            "OpenCodeA2ABridge started (a2a=%s, runtime=%s)",
            self._config.a2a_base_url,
            self._runtime.state.value,
        )

    async def shutdown(self) -> None:
        """Shut down the Bridge — close HTTP client and recycle runtime."""
        if not self._started:
            return
        if self._http_client:
            await self._http_client.aclose()
            self._http_client = None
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

        # Unknown sub-route — pass through
        return await call_next(request)

    # ------------------------------------------------------------------
    # Route handlers
    # ------------------------------------------------------------------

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

        # Build JSON-RPC request for opencode-a2a (A2A v1.0 method names)
        task_id = message.get("taskId") or body.get("task_id") or _generate_id()
        rpc_request = {
            "jsonrpc": "2.0",
            "method": "SendStreamingMessage",
            "id": f"bridge-{task_id}",
            "params": {
                "message": message,
            },
        }

        # Resolve MessageBus
        bus = self.message_bus
        events_key = MessageBusKeys.session_events(session_id)

        async def _sse_generator() -> AsyncGenerator[str, None]:
            """Relay A2A SSE → AgentEvent → AgentScope SSE.

            Includes heartbeat comments and initial-connection retry.
            """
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

            for attempt in range(max_retries):
                try:
                    a2a_iter = self._stream_a2a(rpc_request).__aiter__()
                    # Verify connection by awaiting the first event
                    first_event = await asyncio.wait_for(
                        a2a_iter.__anext__(),
                        timeout=self._config.health_check_timeout,
                    )
                    connected = True
                    # Audit tool calls in the raw A2A event
                    await self._audit_a2a_tool_call(first_event, session_id)
                    # Process first event
                    result = self._event_mapper.map_event(
                        first_event,
                        session_id=session_id,
                        reply_id=reply_id,
                        user_text=user_text,
                    )
                    for evt in result.events:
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
                        self._config.a2a_base_url, max_retries,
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
                    await self._audit_a2a_tool_call(a2a_event, session_id)

                    result = self._event_mapper.map_event(
                        a2a_event,
                        session_id=session_id,
                        reply_id=reply_id,
                        user_text=user_text,
                    )
                    for evt in result.events:
                        yield await self._publish_event(bus, events_key, evt)
                    if result.terminal:
                        terminal_emitted = True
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
                    end_event = self._event_mapper.create_reply_end(
                        session_id=session_id,
                        reply_id=reply_id,
                        finished_reason="completed",
                    )
                    yield await self._publish_event(bus, events_key, end_event)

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
    ) -> AsyncGenerator[AgentEvent, None]:
        """Stream AgentEvents from opencode-a2a without HTTP/SSE wrapping.

        This is the non-HTTP counterpart to ``_handle_message_stream``.
        It yields :class:`AgentEvent` objects that the caller (typically
        :class:`ChatService`) publishes to the MessageBus and uses to
        build a reply message.  The core A2A streaming logic — retry,
        heartbeat timeout, event mapping — is identical to the HTTP
        path; only the SSE formatting and direct MessageBus publishing
        are stripped (the caller handles those).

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

        # Build JSON-RPC request for opencode-a2a
        task_id = message.get("taskId") or _generate_id()
        rpc_request = {
            "jsonrpc": "2.0",
            "method": "SendStreamingMessage",
            "id": f"bridge-{task_id}",
            "params": {"message": message},
        }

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

        for attempt in range(max_retries):
            try:
                a2a_iter = self._stream_a2a(rpc_request).__aiter__()
                first_event = await asyncio.wait_for(
                    a2a_iter.__anext__(),
                    timeout=self._config.health_check_timeout,
                )
                connected = True
                await self._audit_a2a_tool_call(first_event, session_id)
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
                    self._config.a2a_base_url,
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

                await self._audit_a2a_tool_call(a2a_event, session_id)
                result = self._event_mapper.map_event(
                    a2a_event,
                    session_id=session_id,
                    reply_id=reply_id,
                    user_text=user_text,
                )
                for evt in result.events:
                    yield evt
                if result.terminal:
                    terminal_emitted = True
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
                yield self._event_mapper.create_reply_end(
                    session_id=session_id,
                    reply_id=reply_id,
                    finished_reason="completed",
                )

    async def _handle_agent_card(self, request: Request) -> Response:
        """Proxy the agent card from opencode-a2a."""
        if not self._http_client:
            return Response(
                content=json.dumps({"error": "bridge not started"}),
                status_code=503,
                media_type="application/json",
            )
        try:
            headers: dict[str, str] = {}
            if self._config.a2a_bearer_token:
                headers["Authorization"] = f"Bearer {self._config.a2a_bearer_token}"
            resp = await self._http_client.get(
                f"{self._config.a2a_base_url}/.well-known/agent-card.json",
                headers=headers,
            )
            return Response(
                content=resp.content,
                status_code=resp.status_code,
                media_type="application/json",
            )
        except httpx.ConnectError:
            return Response(
                content=json.dumps({"error": "opencode-a2a not reachable"}),
                status_code=503,
                media_type="application/json",
            )

    async def _handle_health(self) -> Response:
        """Return bridge health status."""
        health = await self._runtime.healthcheck()
        return Response(
            content=json.dumps({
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
        it as a JSON-RPC ``CancelTask`` request.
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
        try:
            resp = await self._http_client.post(
                f"{self._config.a2a_base_url}/",
                json=rpc_request,
                headers=self._config.a2a_headers,
            )
            return Response(
                content=resp.content,
                status_code=resp.status_code,
                media_type="application/json",
            )
        except httpx.ConnectError:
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

        try:
            if rest == "files" or rest == "files/":
                files = self._artifact_manager.list_files(session_id)
                return Response(
                    content=json.dumps({"files": files, "session_id": session_id}),
                    media_type="application/json",
                )

            if rest.startswith("download/"):
                file_path = rest[len("download/"):]
                content, media_type, filename = self._artifact_manager.read_file(
                    session_id, file_path,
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
                info = self._artifact_manager.file_info(session_id, file_path)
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

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _stream_a2a(
        self,
        rpc_request: dict[str, Any],
    ) -> AsyncGenerator[A2ASSEEvent, None]:
        """Send a JSON-RPC request to opencode-a2a and yield parsed SSE events."""
        if not self._http_client:
            raise RuntimeError("HTTP client not initialized")

        url = f"{self._config.a2a_base_url}/"
        async with self._http_client.stream(
            "POST",
            url,
            json=rpc_request,
            headers=self._config.a2a_headers,
        ) as resp:
            if resp.status_code != 200:
                body = await resp.aread()
                logger.error(
                    "A2A request failed: %s %s",
                    resp.status_code,
                    body[:200],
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
        """Publish event to MessageBus and return SSE data line."""
        event_dict = event.model_dump(mode="json")
        await bus.log_append(key, event_dict)
        await bus.publish(key, event_dict)
        return f"data: {json.dumps(event_dict, ensure_ascii=False)}\n\n"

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
    ) -> None:
        """Audit tool calls from an A2A ``artifact/update`` event.

        Extracts tool name and arguments from the raw A2A event data
        (which carries full tool call info) and passes them through
        the :class:`PermissionProxy` for blacklist checking and logging.
        """
        if not self._permission_proxy:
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
            await self._permission_proxy.audit_tool_call(
                session_id=session_id,
                tool_name=tool_name,
                tool_args=data,
            )
