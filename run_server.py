# -*- coding: utf-8 -*-
"""Minimal startup script for AgentScope service with OpenCode Bridge.

Environment variables:
    REDIS_HOST        — Redis host (default: localhost)
    REDIS_PORT        — Redis port (default: 6379)
    QDRANT_URL        — Remote Qdrant URL (default: empty = in-memory)
    OPENCODE_SERVE_HOST — opencode serve host (default: 127.0.0.1)
    OPENCODE_SERVE_PORT — opencode serve port (default: 4096)
    A2A_HOST          — opencode-a2a host (default: 127.0.0.1)
    A2A_PORT          — opencode-a2a port (default: 8000)
    A2A_BEARER_TOKEN  — Bearer token for A2A auth (default: empty)
    AUTO_START_RUNTIME — True to auto-start opencode+a2a (default: false)
    SERVICE_PORT      — AgentScope service port (default: 8000)
    OPENCODE_MAX_RUNTIMES — Max concurrent runtimes (default: 1, set >1 for pool mode)
    OPENCODE_PREWARM_RUNTIMES — Runtimes to pre-start (default: 0)
    OPENCODE_RUNTIME_IDLE_TIMEOUT — Idle timeout in seconds (default: 600)
    OPENCODE_POOL_HEALTHCHECK_INTERVAL — Pool health check interval (default: 30)
    OPENCODE_PERMISSION_MODE — Permission mode: audit|enforce|ask (default: audit)
    OPENCODE_PERMISSION_RATE_LIMIT_PER_MIN — Max tool calls/min (default: 0)
    OPENCODE_ENABLE_PERMISSION_AUDIT — Enable audit logging (default: true)
    OPENCODE_ENABLE_CONTEXT_INJECTION — Enable context injection (default: false)
    OPENCODE_CONTEXT_MAX_HISTORY — Max history messages (default: 20)
    OPENCODE_CONTEXT_RAG_TOP_K — RAG top_k (default: 5)
    OPENCODE_ENABLE_TTS_HOOK — Enable TTS hook (default: false)
"""
import os

import uvicorn
from fastapi.middleware import Middleware
from fastapi.middleware.cors import CORSMiddleware

from agentscope.app import create_app
from agentscope.app._opencode import OpenCodeBridgeConfig
from agentscope.app.message_bus import InMemoryMessageBus, RedisMessageBus
from agentscope.app.rag.knowledge_base_manager import CollectionPerKbManager
from agentscope.app.storage import RedisStorage
from agentscope.app.workspace_manager import LocalWorkspaceManager
from agentscope.rag import QdrantStore

# --- Configuration from environment ---
redis_host = os.environ.get("REDIS_HOST", "localhost")
redis_port = int(os.environ.get("REDIS_PORT", "6379"))
service_port = int(os.environ.get("SERVICE_PORT", "8000"))

# Redis storage
storage = RedisStorage(host=redis_host, port=redis_port)

# Message bus — use Redis when available, fall back to in-memory
use_redis_bus = os.environ.get("USE_REDIS_MESSAGE_BUS", "true").lower() == "true"
if use_redis_bus:
    message_bus = RedisMessageBus(host=redis_host, port=redis_port)
    bus_type = "Redis"
else:
    message_bus = InMemoryMessageBus()
    bus_type = "InMemory"

# Local workspace manager — workspaces stored under ./workspaces
workspace_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "workspaces")
os.makedirs(workspace_dir, exist_ok=True)
workspace_manager = LocalWorkspaceManager(basedir=workspace_dir)

# Qdrant vector store — remote when QDRANT_URL is set, otherwise in-memory
qdrant_url = os.environ.get("QDRANT_URL", "")
if qdrant_url:
    qdrant_store = QdrantStore(url=qdrant_url)
    qdrant_desc = f"Qdrant @ {qdrant_url}"
else:
    qdrant_store = QdrantStore(location=":memory:")
    qdrant_desc = "QdrantStore (in-memory)"

# OpenCode Bridge configuration
# Use the same workspace root as opencode-a2a (OPENCODE_WORKSPACE_ROOT env var)
# so that files created by OpenCode are visible in the workspace panel.
opencode_workspace = os.environ.get(
    "OPENCODE_WORKSPACE_ROOT",
    os.path.join(workspace_dir, "opencode"),
)
os.makedirs(opencode_workspace, exist_ok=True)
opencode_config = OpenCodeBridgeConfig(
    opencode_serve_host=os.environ.get("OPENCODE_SERVE_HOST", "127.0.0.1"),
    opencode_serve_port=int(os.environ.get("OPENCODE_SERVE_PORT", "4096")),
    a2a_host=os.environ.get("A2A_HOST", "127.0.0.1"),
    a2a_port=int(os.environ.get("A2A_PORT", "8000")),
    a2a_bearer_token=os.environ.get("A2A_BEARER_TOKEN", ""),
    auto_start_runtime=os.environ.get("AUTO_START_RUNTIME", "false").lower() == "true",
    workspace_root=opencode_workspace,
    # Pool configuration (L2-1)
    max_runtimes=int(os.environ.get("OPENCODE_MAX_RUNTIMES", "1")),
    prewarm_runtimes=int(os.environ.get("OPENCODE_PREWARM_RUNTIMES", "0")),
    runtime_idle_timeout=float(os.environ.get("OPENCODE_RUNTIME_IDLE_TIMEOUT", "600")),
    pool_healthcheck_interval=float(os.environ.get("OPENCODE_POOL_HEALTHCHECK_INTERVAL", "30")),
    # Permission & audit (L2-3)
    permission_mode=os.environ.get("OPENCODE_PERMISSION_MODE", "audit"),
    permission_rate_limit_per_min=int(os.environ.get("OPENCODE_PERMISSION_RATE_LIMIT_PER_MIN", "0")),
    enable_permission_audit=os.environ.get("OPENCODE_ENABLE_PERMISSION_AUDIT", "true").lower() == "true",
    # Context injection (L2-5)
    enable_context_injection=os.environ.get("OPENCODE_ENABLE_CONTEXT_INJECTION", "false").lower() == "true",
    context_max_history_messages=int(os.environ.get("OPENCODE_CONTEXT_MAX_HISTORY", "20")),
    context_rag_top_k=int(os.environ.get("OPENCODE_CONTEXT_RAG_TOP_K", "5")),
    # TTS hook (L2-5)
    enable_tts_hook=os.environ.get("OPENCODE_ENABLE_TTS_HOOK", "false").lower() == "true",
)

app = create_app(
    storage=storage,
    message_bus=message_bus,
    workspace_manager=workspace_manager,
    knowledge_base_manager=CollectionPerKbManager(
        storage=storage,
        vector_store=qdrant_store,
    ),
    opencode_config=opencode_config,
    extra_middlewares=[
        Middleware(
            CORSMiddleware,
            allow_origins=["*"],
            allow_methods=["*"],
            allow_headers=["*"],
        ),
    ],
)

# --- Serve admin panel (if built) ---
_admin_dist = os.path.join(os.path.dirname(os.path.abspath(__file__)), "admin_panel")
if os.path.isdir(_admin_dist):
    from fastapi.staticfiles import StaticFiles

    app.mount(
        "/admin",
        StaticFiles(directory=_admin_dist, html=True),
        name="admin_panel",
    )
    print(f"  Admin Panel: http://localhost:{service_port}/admin/")

if __name__ == "__main__":
    print(f"AgentScope service starting on http://0.0.0.0:{service_port}")
    print(f"  Storage: Redis @ {redis_host}:{redis_port}")
    print(f"  MessageBus: {bus_type}")
    print(f"  Workspace: {workspace_dir}")
    print(f"  KnowledgeBase: {qdrant_desc}")
    print(f"  OpenCode Bridge: route=/opencode, auto_start={opencode_config.auto_start_runtime}")
    print(f"  OpenCode Pool: max_runtimes={opencode_config.max_runtimes}, prewarm={opencode_config.prewarm_runtimes}")
    print(f"  A2A: {opencode_config.a2a_base_url}")
    print(f"  OpenCode: {opencode_config.opencode_serve_url}")
    print(f"  Permission: mode={opencode_config.permission_mode}, audit={opencode_config.enable_permission_audit}, rate_limit={opencode_config.permission_rate_limit_per_min}/min")
    print(f"  Context Injection: enabled={opencode_config.enable_context_injection}, max_history={opencode_config.context_max_history_messages}, rag_top_k={opencode_config.context_rag_top_k}")
    print(f"  TTS Hook: enabled={opencode_config.enable_tts_hook}")
    print(f"  Docs: http://localhost:{service_port}/docs")
    uvicorn.run("run_server:app", host="0.0.0.0", port=service_port, reload=False)
