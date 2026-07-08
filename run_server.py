# -*- coding: utf-8 -*-
"""Minimal startup script for AgentScope service with OpenCode Bridge.

Environment variables:
    REDIS_HOST        — Redis host (default: localhost)
    REDIS_PORT        — Redis port (default: 6379)
    OPENCODE_SERVE_HOST — opencode serve host (default: 127.0.0.1)
    OPENCODE_SERVE_PORT — opencode serve port (default: 4096)
    A2A_HOST          — opencode-a2a host (default: 127.0.0.1)
    A2A_PORT          — opencode-a2a port (default: 8000)
    A2A_BEARER_TOKEN  — Bearer token for A2A auth (default: empty)
    AUTO_START_RUNTIME — True to auto-start opencode+a2a (default: false)
    SERVICE_PORT      — AgentScope service port (default: 8000)
"""
import os

import uvicorn
from fastapi.middleware import Middleware
from fastapi.middleware.cors import CORSMiddleware

from agentscope.app import create_app
from agentscope.app._opencode import OpenCodeBridgeConfig
from agentscope.app.message_bus import InMemoryMessageBus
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

# Local workspace manager — workspaces stored under ./workspaces
workspace_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "workspaces")
os.makedirs(workspace_dir, exist_ok=True)
workspace_manager = LocalWorkspaceManager(basedir=workspace_dir)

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
)

app = create_app(
    storage=storage,
    message_bus=InMemoryMessageBus(),
    workspace_manager=workspace_manager,
    knowledge_base_manager=CollectionPerKbManager(
        storage=storage,
        vector_store=QdrantStore(location=":memory:"),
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

if __name__ == "__main__":
    print(f"AgentScope service starting on http://0.0.0.0:{service_port}")
    print(f"  Storage: Redis @ {redis_host}:{redis_port}")
    print(f"  MessageBus: InMemory")
    print(f"  Workspace: {workspace_dir}")
    print(f"  KnowledgeBase: QdrantStore (in-memory)")
    print(f"  OpenCode Bridge: route=/opencode, auto_start={opencode_config.auto_start_runtime}")
    print(f"  A2A: {opencode_config.a2a_base_url}")
    print(f"  OpenCode: {opencode_config.opencode_serve_url}")
    print(f"  Docs: http://localhost:{service_port}/docs")
    uvicorn.run("run_server:app", host="0.0.0.0", port=service_port, reload=False)
