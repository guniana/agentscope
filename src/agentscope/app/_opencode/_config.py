# -*- coding: utf-8 -*-
"""OpenCode Bridge configuration model."""
from pydantic import BaseModel, Field


class OpenCodeBridgeConfig(BaseModel):
    """Configuration for the OpenCode A2A Bridge.

    All fields have sensible defaults for local development.
    Override via environment variables or direct construction.
    """

    # --- opencode serve ---
    opencode_serve_host: str = Field(
        default="127.0.0.1",
        description="Host for the opencode serve process.",
    )
    opencode_serve_port: int = Field(
        default=4096,
        description="Port for the opencode serve process.",
    )
    opencode_serve_log_level: str = Field(
        default="info",
        description="Log level for opencode serve.",
    )

    # --- opencode-a2a adapter ---
    a2a_host: str = Field(
        default="127.0.0.1",
        description="Bind host for opencode-a2a adapter.",
    )
    a2a_port: int = Field(
        default=8000,
        description="Bind port for opencode-a2a adapter.",
    )
    a2a_public_url: str = Field(
        default="http://127.0.0.1:8000",
        description="Publicly reachable URL for the A2A adapter.",
    )
    a2a_bearer_token: str = Field(
        default="",
        description="Bearer token for A2A authentication. "
        "If empty, no auth header is sent.",
    )
    a2a_database_url: str = Field(
        default="sqlite+aiosqlite:///./opencode-a2a.db",
        description="Database URL for A2A task store.",
    )

    # --- workspace ---
    workspace_root: str = Field(
        default="",
        description="Root directory for OpenCode workspaces. "
        "Each session gets a subdirectory under this path.",
    )

    # --- bridge ---
    route_prefix: str = Field(
        default="/opencode",
        description="URL prefix that the Bridge intercepts.",
    )
    request_timeout: float = Field(
        default=300.0,
        description="Timeout (seconds) for A2A streaming requests.",
    )
    heartbeat_interval: float = Field(
        default=30.0,
        description="Interval (seconds) between SSE heartbeat frames.",
    )

    # --- runtime lifecycle ---
    auto_start_runtime: bool = Field(
        default=True,
        description="Whether to automatically start opencode serve + a2a "
        "on Bridge startup.",
    )
    health_check_timeout: float = Field(
        default=30.0,
        description="Maximum seconds to wait for runtime health check.",
    )
    health_check_interval: float = Field(
        default=0.5,
        description="Polling interval for health checks during startup.",
    )
    idle_timeout: float = Field(
        default=600.0,
        description="Seconds of inactivity before auto-recycling runtime.",
    )

    # --- runtime pool (L2-1) ---
    max_runtimes: int = Field(
        default=1,
        description="Maximum number of concurrent runtime instances. "
        "Set to 1 for single-runtime mode (L1 backward compatible).",
    )
    opencode_port_range_start: int = Field(
        default=4096,
        description="Start of opencode serve port range (inclusive). "
        "Runtime N uses port start + N.",
    )
    opencode_port_range_end: int = Field(
        default=4125,
        description="End of opencode serve port range (inclusive). "
        "Caps the maximum allocatable port.",
    )
    a2a_port_range_start: int = Field(
        default=8000,
        description="Start of opencode-a2a port range (inclusive). "
        "Runtime N uses port start + N.",
    )
    a2a_port_range_end: int = Field(
        default=8029,
        description="End of opencode-a2a port range (inclusive). "
        "Caps the maximum allocatable port.",
    )
    runtime_idle_timeout: float = Field(
        default=600.0,
        description="Seconds of inactivity before auto-recycling an "
        "individual pool runtime.",
    )
    pool_healthcheck_interval: float = Field(
        default=30.0,
        description="Interval (seconds) between pool-level health checks "
        "and idle sweeps.",
    )
    prewarm_runtimes: int = Field(
        default=0,
        description="Number of runtimes to pre-start on pool startup. "
        "0 means lazy start (start on first acquire).",
    )

    # --- audit & permission ---
    audit_log_dir: str = Field(
        default="./logs/opencode-audit",
        description="Directory for audit log files.",
    )
    tool_blacklist: list[str] = Field(
        default_factory=list,
        description="Additional tool call patterns to deny (case-insensitive "
        "substring match against tool_name + args). "
        "A built-in default blacklist is always applied.",
    )
    enable_permission_audit: bool = Field(
        default=True,
        description="Whether to audit all tool calls through the Bridge.",
    )
    permission_mode: str = Field(
        default="audit",
        description="Permission enforcement mode: 'audit' (log only), "
        "'enforce' (deny blacklisted calls by cancelling task), "
        "'ask' (emit approval request).",
    )
    permission_rate_limit_per_min: int = Field(
        default=0,
        description="Max tool calls per minute per session (0 = unlimited). "
        "Exceeding this rate denies subsequent tool calls.",
    )

    # --- context injection (L2-5) ---
    enable_context_injection: bool = Field(
        default=False,
        description="Whether to inject conversation history and RAG context "
        "into A2A messages sent to opencode-a2a.",
    )
    context_max_history_messages: int = Field(
        default=20,
        description="Maximum number of prior messages to include in the "
        "conversation history context prefix.",
    )
    context_rag_top_k: int = Field(
        default=5,
        description="Default top_k for RAG retrieval when session config "
        "does not specify a value.",
    )
    context_rag_score_threshold: float | None = Field(
        default=None,
        description="Default minimum similarity score for RAG hits. "
        "None disables score filtering.",
    )

    # --- TTS hook (L2-5) ---
    enable_tts_hook: bool = Field(
        default=False,
        description="Whether to invoke the TTS post-processing hook after "
        "a successful reply.",
    )

    @property
    def opencode_serve_url(self) -> str:
        """Base URL for opencode serve."""
        return f"http://{self.opencode_serve_host}:{self.opencode_serve_port}"

    @property
    def a2a_base_url(self) -> str:
        """Base URL for opencode-a2a adapter."""
        return f"http://{self.a2a_host}:{self.a2a_port}"

    @property
    def a2a_headers(self) -> dict[str, str]:
        """HTTP headers for A2A requests (including auth)."""
        headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
        if self.a2a_bearer_token:
            headers["Authorization"] = f"Bearer {self.a2a_bearer_token}"
        return headers
