# -*- coding: utf-8 -*-
"""Admin API handler for the OpenCode Bridge (L2-6).

Provides REST endpoints for managing runtimes, tasks, workspaces,
audit logs, and permission policies through the Bridge's route prefix.

All routes are under ``{route_prefix}/admin/`` and return JSON
responses.  The handler is instantiated by the Bridge and given
references to the pool, task manager, event store, permission policy,
audit logger, and artifact manager.

Routes::

    POST admin/auth/login                — admin login (returns JWT)
    GET  admin/auth/me                   — current admin info
    GET  admin/accounts                  — list admin accounts
    POST admin/accounts                  — create admin account
    PUT  admin/accounts/{id}             — update admin account
    DELETE admin/accounts/{id}           — delete admin account
    GET  admin/stats                     — dashboard overview
    GET  admin/runtimes                  — list all runtimes
    POST admin/runtimes/{id}/recycle     — recycle a runtime
    GET  admin/tasks                     — list all tasks
    POST admin/tasks/{id}/cancel         — cancel a task
    GET  admin/audit                     — query audit log entries
    GET  admin/decisions                 — query permission decisions
    GET  admin/policies                   — view current permission policy
    PUT  admin/policies                   — update permission policy
    GET  admin/workspaces                — list all workspaces
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote

from fastapi import Request
from fastapi.responses import Response

from ._admin_auth import get_account_store, get_token_manager
from ._user_auth import get_user_account_store

if TYPE_CHECKING:
    from ._audit import AuditLogger
    from ._config import OpenCodeBridgeConfig
    from ._permission import PermissionProxy
    from ._policy import PermissionPolicy
    from ._pool import OpenCodeRuntimePool
    from ._task import TaskManager
    from ._types import PoolStats

logger = logging.getLogger(__name__)


class AdminHandler:
    """Handle admin API requests for the OpenCode Bridge.

    Receives references to Bridge components at construction time
    and exposes ``handle()`` which dispatches to per-route methods.
    """

    def __init__(
        self,
        *,
        config: "OpenCodeBridgeConfig",
        runtime_pool: "OpenCodeRuntimePool | None" = None,
        task_manager: "TaskManager | None" = None,
        permission_policy: "PermissionPolicy | None" = None,
        audit_logger: "AuditLogger | None" = None,
        workspace_root: str = "",
    ) -> None:
        """Initialize the admin handler.

        Args:
            config: Bridge configuration.
            runtime_pool: Runtime pool (pool mode) or ``None``.
            task_manager: Task state manager or ``None``.
            permission_policy: Permission policy or ``None``.
            audit_logger: Audit logger or ``None``.
            workspace_root: Root directory for workspaces.
        """
        self._config = config
        self._pool = runtime_pool
        self._task_manager = task_manager
        self._policy = permission_policy
        self._audit_logger = audit_logger
        self._workspace_root = workspace_root

    async def handle(self, request: Request, sub_path: str) -> Response:
        """Dispatch an admin request to the appropriate handler.

        Args:
            request: The incoming FastAPI request.
            sub_path: The sub-path after ``{prefix}/`` (starts with ``admin/``).

        Returns:
            JSON ``Response``.
        """
        sub_path = unquote(sub_path)
        # Strip the leading "admin/" prefix
        rest = sub_path[len("admin/"):].rstrip("/") if sub_path.startswith("admin/") else sub_path.rstrip("/")

        # --- Public auth routes (no token required) ---
        try:
            # POST admin/auth/login
            if rest == "auth/login" and request.method == "POST":
                return await self._admin_login(request)

            # GET admin/auth/me — requires token (checked inside)
            if rest == "auth/me" and request.method == "GET":
                return await self._admin_me(request)

            # --- Admin account management (requires superadmin role) ---
            # GET admin/accounts
            if rest == "accounts" and request.method == "GET":
                payload = self._check_auth(request, require_role="superadmin")
                if payload is None:
                    return self._unauthorized()
                return await self._list_accounts()

            # POST admin/accounts
            if rest == "accounts" and request.method == "POST":
                payload = self._check_auth(request, require_role="superadmin")
                if payload is None:
                    return self._unauthorized()
                return await self._create_account(request)

            # PUT admin/accounts/{id}
            if rest.startswith("accounts/") and request.method == "PUT":
                payload = self._check_auth(request, require_role="superadmin")
                if payload is None:
                    return self._unauthorized()
                account_id = rest[len("accounts/"):]
                return await self._update_account(request, account_id)

            # DELETE admin/accounts/{id}
            if rest.startswith("accounts/") and request.method == "DELETE":
                payload = self._check_auth(request, require_role="superadmin")
                if payload is None:
                    return self._unauthorized()
                account_id = rest[len("accounts/"):]
                return await self._delete_account(account_id)

            # --- Protected admin routes (require valid token) ---
            payload = self._check_auth(request)
            if payload is None:
                return self._unauthorized()

            # GET admin/stats
            if rest == "stats" and request.method == "GET":
                return await self._get_stats()

            # GET admin/runtimes
            if rest == "runtimes" and request.method == "GET":
                return await self._list_runtimes()

            # POST admin/runtimes/{id}/recycle
            if rest.startswith("runtimes/") and rest.endswith("/recycle") and request.method == "POST":
                runtime_id = rest[len("runtimes/"):-len("/recycle")]
                return await self._recycle_runtime(runtime_id)

            # GET admin/tasks
            if rest == "tasks" and request.method == "GET":
                return await self._list_tasks(request)

            # POST admin/tasks/{id}/cancel
            if rest.startswith("tasks/") and rest.endswith("/cancel") and request.method == "POST":
                task_id = rest[len("tasks/"):-len("/cancel")]
                return await self._cancel_task(task_id)

            # GET admin/audit
            if rest == "audit" and request.method == "GET":
                return await self._query_audit(request)

            # GET admin/decisions
            if rest == "decisions" and request.method == "GET":
                return await self._query_decisions(request)

            # GET admin/policies
            if rest == "policies" and request.method == "GET":
                return await self._get_policies()

            # PUT admin/policies
            if rest == "policies" and request.method == "PUT":
                return await self._update_policies(request)

            # GET admin/workspaces
            if rest == "workspaces" and request.method == "GET":
                return await self._list_workspaces()

            # --- User management (requires superadmin role) ---
            # GET admin/users — list all user accounts
            if rest == "users" and request.method == "GET":
                payload = self._check_auth(request, require_role="superadmin")
                if payload is None:
                    return self._unauthorized()
                return await self._list_users()

            # POST admin/users — create a user account
            if rest == "users" and request.method == "POST":
                payload = self._check_auth(request, require_role="superadmin")
                if payload is None:
                    return self._unauthorized()
                return await self._create_user(request)

            # PUT admin/users/{id} — update a user account
            if rest.startswith("users/") and request.method == "PUT":
                payload = self._check_auth(request, require_role="superadmin")
                if payload is None:
                    return self._unauthorized()
                user_id = rest[len("users/"):]
                return await self._update_user(request, user_id)

            # DELETE admin/users/{id} — delete a user account
            if rest.startswith("users/") and request.method == "DELETE":
                payload = self._check_auth(request, require_role="superadmin")
                if payload is None:
                    return self._unauthorized()
                user_id = rest[len("users/"):]
                return await self._delete_user(user_id)

            return Response(
                content=json.dumps({"error": f"unknown admin route: {rest}"}),
                status_code=404,
                media_type="application/json",
            )
        except Exception:
            logger.exception("Admin handler error for route: %s", rest)
            return Response(
                content=json.dumps({"error": "internal error"}),
                status_code=500,
                media_type="application/json",
            )

    # ------------------------------------------------------------------
    # Stats
    # ------------------------------------------------------------------

    async def _get_stats(self) -> Response:
        """Return dashboard overview statistics."""
        stats: dict[str, Any] = {
            "runtime": {"mode": "single", "total": 0, "running": 0, "idle": 0, "busy": 0, "stopped": 0, "unhealthy": 0},
            "tasks": {"total": 0, "pending": 0, "running": 0, "completed": 0, "failed": 0, "cancelled": 0},
            "workspaces": {"count": 0},
            "permission": {"mode": "audit", "rate_limit_per_min": 0},
        }

        # Runtime stats
        if self._pool is not None:
            pool_stats = await self._pool.stats()
            stats["runtime"] = {
                "mode": "pool",
                "total": pool_stats.total,
                "running": pool_stats.running,
                "idle": pool_stats.idle,
                "busy": pool_stats.busy,
                "stopped": pool_stats.stopped,
                "unhealthy": pool_stats.unhealthy,
            }

        # Task stats
        if self._task_manager is not None:
            tasks = await self._task_manager.list_all()
            task_stats: dict[str, int] = {"total": len(tasks)}
            for state in ("pending", "running", "completed", "failed", "cancelled"):
                task_stats[state] = sum(1 for t in tasks if t.get("state") == state)
            stats["tasks"] = task_stats

        # Workspace count (count user workspaces under users/ + legacy dirs)
        if self._workspace_root and os.path.isdir(self._workspace_root):
            try:
                count = 0
                for e in os.listdir(self._workspace_root):
                    full = os.path.join(self._workspace_root, e)
                    if not os.path.isdir(full):
                        continue
                    if e == "users":
                        # Count individual user workspaces
                        try:
                            count += sum(
                                1 for u in os.listdir(full)
                                if os.path.isdir(os.path.join(full, u))
                            )
                        except OSError:
                            pass
                    else:
                        count += 1
                stats["workspaces"]["count"] = count
            except OSError:
                pass

        # Permission info
        if self._policy is not None:
            stats["permission"] = {
                "mode": self._policy.mode.value,
                "rate_limit_per_min": self._policy._rate_limit_per_min,
            }

        return Response(
            content=json.dumps(stats, ensure_ascii=False),
            media_type="application/json",
        )

    # ------------------------------------------------------------------
    # Runtimes
    # ------------------------------------------------------------------

    async def _list_runtimes(self) -> Response:
        """List all runtime instances."""
        if self._pool is None:
            return Response(
                content=json.dumps({"error": "runtime pool not configured", "runtimes": []}),
                status_code=200,
                media_type="application/json",
            )
        instances = await self._pool.list_runtimes()
        runtimes = []
        for inst in instances:
            runtimes.append({
                "id": inst.id,
                "port_offset": inst.port_offset,
                "workspace_path": inst.workspace_path,
                "session_id": inst.session_id,
                "state": inst.state.value,
                "last_activity": inst.last_activity,
            })
        return Response(
            content=json.dumps({"runtimes": runtimes, "count": len(runtimes)}, ensure_ascii=False),
            media_type="application/json",
        )

    async def _recycle_runtime(self, runtime_id: str) -> Response:
        """Recycle a specific runtime by ID."""
        if self._pool is None:
            return Response(
                content=json.dumps({"error": "runtime pool not configured"}),
                status_code=503,
                media_type="application/json",
            )
        await self._pool.recycle_runtime(runtime_id, reason="admin_request")
        return Response(
            content=json.dumps({"ok": True, "runtime_id": runtime_id, "action": "recycled"}),
            media_type="application/json",
        )

    # ------------------------------------------------------------------
    # Tasks
    # ------------------------------------------------------------------

    async def _list_tasks(self, request: Request) -> Response:
        """List all tasks, optionally filtered by state or session."""
        if self._task_manager is None:
            return Response(
                content=json.dumps({"error": "task manager not configured", "tasks": []}),
                status_code=200,
                media_type="application/json",
            )
        state_filter = request.query_params.get("state", "")
        session_filter = request.query_params.get("session_id", "")
        limit = int(request.query_params.get("limit", "200"))

        tasks = await self._task_manager.list_all()
        if state_filter:
            tasks = [t for t in tasks if t.get("state") == state_filter]
        if session_filter:
            tasks = [t for t in tasks if t.get("session_id") == session_filter]
        tasks = tasks[:limit]

        return Response(
            content=json.dumps({"tasks": tasks, "count": len(tasks)}, ensure_ascii=False),
            media_type="application/json",
        )

    async def _cancel_task(self, task_id: str) -> Response:
        """Cancel a specific task by ID."""
        if self._task_manager is None:
            return Response(
                content=json.dumps({"error": "task manager not configured"}),
                status_code=503,
                media_type="application/json",
            )
        record = await self._task_manager.get(task_id)
        if record is None:
            return Response(
                content=json.dumps({"error": f"task not found: {task_id}"}),
                status_code=404,
                media_type="application/json",
            )
        await self._task_manager.cancel(task_id)
        return Response(
            content=json.dumps({"ok": True, "task_id": task_id, "action": "cancelled"}),
            media_type="application/json",
        )

    # ------------------------------------------------------------------
    # Audit log
    # ------------------------------------------------------------------

    async def _query_audit(self, request: Request) -> Response:
        """Query audit log entries with optional filters.

        Query params:
            session_id — filter by session
            event_type — filter by event type (tool_call, security, etc.)
            limit — max entries (default 100)
        """
        if self._audit_logger is None:
            return Response(
                content=json.dumps({"error": "audit logger not configured", "entries": []}),
                status_code=200,
                media_type="application/json",
            )

        session_filter = request.query_params.get("session_id", "")
        event_type_filter = request.query_params.get("event_type", "")
        limit = int(request.query_params.get("limit", "100"))

        entries = await self._read_audit_logs(limit=limit * 5)

        # Apply filters
        if session_filter:
            entries = [e for e in entries if e.get("session_id") == session_filter]
        if event_type_filter:
            entries = [e for e in entries if e.get("event_type") == event_type_filter]
        entries = entries[:limit]

        return Response(
            content=json.dumps({"entries": entries, "count": len(entries)}, ensure_ascii=False),
            media_type="application/json",
        )

    async def _read_audit_logs(self, *, limit: int = 500) -> list[dict[str, Any]]:
        """Read and parse audit log files (JSON Lines).

        Reads the current log file and any rotated logs, returning
        entries in reverse chronological order (newest first).
        """
        if self._audit_logger is None:
            return []

        log_dir = self._audit_logger.log_dir
        entries: list[dict[str, Any]] = []

        # Collect all log files (current + rotated), newest first
        log_files: list[tuple[float, str]] = []
        try:
            for name in os.listdir(log_dir):
                full = os.path.join(log_dir, name)
                if os.path.isfile(full) and name.endswith(".log"):
                    mtime = os.path.getmtime(full)
                    log_files.append((mtime, full))
        except OSError:
            return []

        # Sort by mtime descending (newest first)
        log_files.sort(reverse=True)

        for _, filepath in log_files:
            if len(entries) >= limit:
                break
            try:
                with open(filepath, "r", encoding="utf-8") as f:
                    lines = f.readlines()
                # Read in reverse (newest entries are at the end of file)
                for line in reversed(lines):
                    if len(entries) >= limit:
                        break
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        entries.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
            except OSError:
                continue

        return entries

    # ------------------------------------------------------------------
    # Decisions
    # ------------------------------------------------------------------

    async def _query_decisions(self, request: Request) -> Response:
        """Query permission decisions across sessions.

        Query params:
            session_id — filter by session (required, as decisions are per-session)
            since — cursor to start after
            max_count — max entries (default 100)
        """
        if self._policy is None or self._policy.decision_log is None:
            return Response(
                content=json.dumps({"error": "decision log not configured"}),
                status_code=503,
                media_type="application/json",
            )

        session_id = request.query_params.get("session_id", "")
        if not session_id:
            # If no session_id, try to gather decisions from all known sessions
            # via the task manager's session list
            if self._task_manager is not None:
                tasks = await self._task_manager.list_all()
                session_ids = list({t.get("session_id", "") for t in tasks if t.get("session_id")})
                all_decisions: list[dict[str, Any]] = []
                for sid in session_ids:
                    since = request.query_params.get("since")
                    max_count = int(request.query_params.get("max_count", "50"))
                    entries = await self._policy.decision_log.query(
                        sid, since=since, max_count=max_count,
                    )
                    for eid, evt in entries:
                        all_decisions.append({"id": eid, "data": evt})
                return Response(
                    content=json.dumps({
                        "decisions": all_decisions,
                        "count": len(all_decisions),
                    }, ensure_ascii=False),
                    media_type="application/json",
                )
            return Response(
                content=json.dumps({"error": "session_id parameter required (or task manager not configured)"}),
                status_code=400,
                media_type="application/json",
            )

        since = request.query_params.get("since")
        max_count = int(request.query_params.get("max_count", "100"))
        entries = await self._policy.decision_log.query(
            session_id, since=since, max_count=max_count,
        )
        return Response(
            content=json.dumps({
                "session_id": session_id,
                "decisions": [{"id": eid, "data": evt} for eid, evt in entries],
                "count": len(entries),
            }, ensure_ascii=False),
            media_type="application/json",
        )

    # ------------------------------------------------------------------
    # Policies
    # ------------------------------------------------------------------

    async def _get_policies(self) -> Response:
        """Return the current permission policy configuration."""
        if self._policy is None:
            return Response(
                content=json.dumps({"error": "permission policy not configured"}),
                status_code=503,
                media_type="application/json",
            )
        proxy = self._policy.proxy
        policy_info = {
            "mode": self._policy.mode.value,
            "rate_limit_per_min": self._policy._rate_limit_per_min,
            "blacklist": sorted(proxy._blacklist) if hasattr(proxy, "_blacklist") and proxy._blacklist else [],
            "allowlist": sorted(proxy._allowlist) if hasattr(proxy, "_allowlist") and proxy._allowlist else [],
            "config": {
                "permission_mode": self._config.permission_mode,
                "tool_blacklist": self._config.tool_blacklist,
                "permission_rate_limit_per_min": self._config.permission_rate_limit_per_min,
                "enable_permission_audit": self._config.enable_permission_audit,
            },
        }
        return Response(
            content=json.dumps(policy_info, ensure_ascii=False),
            media_type="application/json",
        )

    async def _update_policies(self, request: Request) -> Response:
        """Update permission policy settings at runtime.

        Accepts a JSON body with any of:
            mode — "audit" | "enforce" | "ask"
            rate_limit_per_min — int
            blacklist — list[str] (replaces the blacklist)
            allowlist — list[str] (replaces the allowlist)
        """
        if self._policy is None:
            return Response(
                content=json.dumps({"error": "permission policy not configured"}),
                status_code=503,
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

        updated: dict[str, Any] = {}

        # Update mode
        new_mode = body.get("mode")
        if new_mode:
            from ._policy import EnforceMode
            try:
                self._policy._mode = EnforceMode(new_mode)
                updated["mode"] = new_mode
            except ValueError:
                return Response(
                    content=json.dumps({"error": f"invalid mode: {new_mode}"}),
                    status_code=400,
                    media_type="application/json",
                )

        # Update rate limit
        if "rate_limit_per_min" in body:
            rate = int(body["rate_limit_per_min"])
            self._policy._rate_limit_per_min = rate
            updated["rate_limit_per_min"] = rate

        # Update blacklist
        if "blacklist" in body:
            bl = body["blacklist"]
            if isinstance(bl, list):
                self._policy._proxy._blacklist = {str(p) for p in bl}
                updated["blacklist"] = sorted(self._policy._proxy._blacklist)

        # Update allowlist
        if "allowlist" in body:
            al = body["allowlist"]
            if isinstance(al, list):
                self._policy._proxy._allowlist = {str(p) for p in al} if al else None
                updated["allowlist"] = sorted(self._policy._proxy._allowlist) if self._policy._proxy._allowlist else []

        return Response(
            content=json.dumps({"ok": True, "updated": updated}, ensure_ascii=False),
            media_type="application/json",
        )

    # ------------------------------------------------------------------
    # Workspaces
    # ------------------------------------------------------------------

    async def _list_workspaces(self) -> Response:
        """List all workspace directories with basic stats.

        Supports two layout modes:
        - **User-isolated** (current): ``workspace_root/users/{user_id}/``
          Each user directory is listed as a separate workspace entry.
        - **Legacy session-based**: ``workspace_root/{session_id}/``
          Directories outside ``users/`` are listed as legacy workspaces.
        """
        if not self._workspace_root:
            return Response(
                content=json.dumps({"error": "workspace root not configured", "workspaces": []}),
                status_code=200,
                media_type="application/json",
            )
        if not os.path.isdir(self._workspace_root):
            return Response(
                content=json.dumps({"error": f"workspace root not found: {self._workspace_root}", "workspaces": []}),
                status_code=200,
                media_type="application/json",
            )

        workspaces: list[dict[str, Any]] = []

        def _scan_workspace(name: str, full: str, *, user_id: str = "") -> dict[str, Any]:
            """Scan a single workspace directory and return stats."""
            file_count = 0
            total_size = 0
            file_list: list[str] = []
            try:
                for root, _dirs, files in os.walk(full):
                    for f in files:
                        fp = os.path.join(root, f)
                        try:
                            total_size += os.path.getsize(fp)
                            file_count += 1
                            rel = os.path.relpath(fp, full)
                            file_list.append(rel.replace("\\", "/"))
                        except OSError:
                            pass
            except OSError:
                pass

            try:
                mtime = os.path.getmtime(full)
                mtime_iso = datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat()
            except OSError:
                mtime_iso = ""

            entry: dict[str, Any] = {
                "name": name,
                "path": full,
                "file_count": file_count,
                "total_size": total_size,
                "total_size_mb": round(total_size / (1024 * 1024), 2),
                "last_modified": mtime_iso,
                "files": file_list[:50],  # cap to avoid huge payloads
            }
            if user_id:
                entry["user_id"] = user_id
                entry["type"] = "user"
            else:
                entry["type"] = "session"
            return entry

        try:
            for name in os.listdir(self._workspace_root):
                full = os.path.join(self._workspace_root, name)
                if not os.path.isdir(full):
                    continue

                if name == "users":
                    # User-isolated layout: iterate each user's workspace
                    try:
                        user_entries = sorted(os.listdir(full))
                    except OSError:
                        user_entries = []
                    for uid in user_entries:
                        user_full = os.path.join(full, uid)
                        if not os.path.isdir(user_full):
                            continue
                        workspaces.append(
                            _scan_workspace(uid, user_full, user_id=uid)
                        )
                else:
                    # Legacy session-based workspace
                    workspaces.append(_scan_workspace(name, full))
        except OSError:
            pass

        # Sort by last_modified descending
        workspaces.sort(key=lambda w: w.get("last_modified", ""), reverse=True)

        return Response(
            content=json.dumps({"workspaces": workspaces, "count": len(workspaces)}, ensure_ascii=False),
            media_type="application/json",
        )

    # ------------------------------------------------------------------
    # Auth & Account management
    # ------------------------------------------------------------------

    @staticmethod
    def _check_auth(request: Request, *, require_role: str = "") -> dict[str, Any] | None:
        """Verify the JWT token from the Authorization header.

        Args:
            request: The incoming request.
            require_role: If set, the token's role must match.

        Returns:
            The token payload dict, or None if invalid.
        """
        token_mgr = get_token_manager()
        payload = token_mgr.extract_from_request(request)
        if payload is None:
            return None
        if require_role and payload.get("role") != require_role:
            return None
        return payload

    @staticmethod
    def _unauthorized() -> Response:
        """Return a 401 Unauthorized JSON response."""
        return Response(
            content=json.dumps({"error": "unauthorized"}),
            status_code=401,
            media_type="application/json",
        )

    async def _admin_login(self, request: Request) -> Response:
        """Handle admin login: verify credentials and return JWT token."""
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

        store = get_account_store()
        account = store.verify(username, password)
        if account is None:
            return Response(
                content=json.dumps({"error": "invalid credentials"}),
                status_code=401,
                media_type="application/json",
            )

        token_mgr = get_token_manager()
        token = token_mgr.create(account)
        return Response(
            content=json.dumps({
                "token": token,
                "account": account,
            }, ensure_ascii=False),
            media_type="application/json",
        )

    async def _admin_me(self, request: Request) -> Response:
        """Return the current admin account info from the token."""
        payload = self._check_auth(request)
        if payload is None:
            return self._unauthorized()
        store = get_account_store()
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

    async def _list_accounts(self) -> Response:
        """List all admin accounts."""
        store = get_account_store()
        accounts = store.list_accounts()
        return Response(
            content=json.dumps({"accounts": accounts, "count": len(accounts)}, ensure_ascii=False),
            media_type="application/json",
        )

    async def _create_account(self, request: Request) -> Response:
        """Create a new admin account."""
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
        role = body.get("role", "admin")
        display_name = body.get("display_name", "")
        if not username or not password:
            return Response(
                content=json.dumps({"error": "username and password required"}),
                status_code=400,
                media_type="application/json",
            )
        store = get_account_store()
        try:
            account = store.create_account(username, password, role=role, display_name=display_name)
        except ValueError as e:
            return Response(
                content=json.dumps({"error": str(e)}),
                status_code=409,
                media_type="application/json",
            )
        return Response(
            content=json.dumps({"account": account}, ensure_ascii=False),
            status_code=201,
            media_type="application/json",
        )

    async def _update_account(self, request: Request, account_id: str) -> Response:
        """Update an admin account (password, role, display_name)."""
        try:
            body = await request.json()
        except Exception:
            return Response(
                content=json.dumps({"error": "invalid JSON body"}),
                status_code=400,
                media_type="application/json",
            )
        store = get_account_store()
        try:
            account = store.update_account(
                account_id,
                password=body.get("password"),
                role=body.get("role"),
                display_name=body.get("display_name"),
            )
        except KeyError:
            return Response(
                content=json.dumps({"error": f"account not found: {account_id}"}),
                status_code=404,
                media_type="application/json",
            )
        return Response(
            content=json.dumps({"account": account}, ensure_ascii=False),
            media_type="application/json",
        )

    async def _delete_account(self, account_id: str) -> Response:
        """Delete an admin account."""
        store = get_account_store()
        deleted = store.delete_account(account_id)
        if not deleted:
            return Response(
                content=json.dumps({"error": f"account not found: {account_id}"}),
                status_code=404,
                media_type="application/json",
            )
        return Response(
            content=json.dumps({"ok": True, "deleted": account_id}),
            media_type="application/json",
        )

    # ------------------------------------------------------------------
    # User management (frontend users)
    # ------------------------------------------------------------------

    async def _list_users(self) -> Response:
        """List all user accounts."""
        store = get_user_account_store()
        users = store.list_accounts()
        return Response(
            content=json.dumps({"users": users, "count": len(users)}, ensure_ascii=False),
            media_type="application/json",
        )

    async def _create_user(self, request: Request) -> Response:
        """Create a new user account."""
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
        role = body.get("role", "user")
        display_name = body.get("display_name", "")
        if not username or not password:
            return Response(
                content=json.dumps({"error": "username and password required"}),
                status_code=400,
                media_type="application/json",
            )
        store = get_user_account_store()
        try:
            account = store.create_account(username, password, role=role, display_name=display_name)
        except ValueError as e:
            return Response(
                content=json.dumps({"error": str(e)}),
                status_code=409,
                media_type="application/json",
            )
        return Response(
            content=json.dumps({"account": account}, ensure_ascii=False),
            status_code=201,
            media_type="application/json",
        )

    async def _update_user(self, request: Request, user_id: str) -> Response:
        """Update a user account (password, role, display_name, active)."""
        try:
            body = await request.json()
        except Exception:
            return Response(
                content=json.dumps({"error": "invalid JSON body"}),
                status_code=400,
                media_type="application/json",
            )
        store = get_user_account_store()
        active = body.get("active")
        try:
            account = store.update_account(
                user_id,
                password=body.get("password"),
                role=body.get("role"),
                display_name=body.get("display_name"),
                active=active if isinstance(active, bool) else None,
            )
        except KeyError:
            return Response(
                content=json.dumps({"error": f"user not found: {user_id}"}),
                status_code=404,
                media_type="application/json",
            )
        return Response(
            content=json.dumps({"account": account}, ensure_ascii=False),
            media_type="application/json",
        )

    async def _delete_user(self, user_id: str) -> Response:
        """Delete a user account."""
        store = get_user_account_store()
        deleted = store.delete_account(user_id)
        if not deleted:
            return Response(
                content=json.dumps({"error": f"user not found: {user_id}"}),
                status_code=404,
                media_type="application/json",
            )
        return Response(
            content=json.dumps({"ok": True, "deleted": user_id}),
            media_type="application/json",
        )
