# -*- coding: utf-8 -*-
"""OpenCode Workspace Binder — workspace path resolution and validation.

Each AgentScope session that uses the OpenCode Bridge gets a dedicated
workspace directory. The binder resolves the workspace path for a given
session and enforces that all file operations stay inside the workspace
boundary (path traversal protection).
"""

import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)


class OpenCodeWorkspaceBinder:
    """Resolve and validate workspace paths for OpenCode sessions.

    The workspace root is configured via :attr:`OpenCodeBridgeConfig.workspace_root`.
    Each session gets a subdirectory named after its session ID.
    """

    def __init__(self, workspace_root: str) -> None:
        """Initialize the workspace binder.

        Args:
            workspace_root: Root directory for all OpenCode workspaces.
                Will be created if it does not exist.
        """
        self._root = Path(workspace_root).resolve()
        self._root.mkdir(parents=True, exist_ok=True)
        logger.info("WorkspaceBinder root=%s", self._root)

    @property
    def root(self) -> Path:
        """The workspace root directory."""
        return self._root

    def resolve(self, session_id: str) -> str:
        """Resolve the workspace path for a session.

        Creates the session workspace directory if it does not exist.

        Args:
            session_id: AgentScope session ID.

        Returns:
            Absolute path to the session workspace directory.
        """
        workspace_path = self._root / session_id
        workspace_path.mkdir(parents=True, exist_ok=True)
        return str(workspace_path)

    def assert_inside(self, workspace_path: str, target_path: str) -> str:
        """Assert that ``target_path`` is inside ``workspace_path``.

        Resolves both paths to their real (canonical) forms and checks
        that ``target_path`` is a subpath of ``workspace_path``.

        Args:
            workspace_path: The workspace root to check against.
            target_path: The path to validate.

        Returns:
            The resolved absolute path of ``target_path``.

        Raises:
            ValueError: If ``target_path`` escapes ``workspace_path``.
        """
        workspace_real = Path(workspace_path).resolve()
        target_real = Path(target_path).resolve()

        try:
            target_real.relative_to(workspace_real)
        except ValueError:
            raise ValueError(
                f"Path traversal detected: '{target_path}' resolves to "
                f"'{target_real}' which is outside workspace "
                f"'{workspace_real}'",
            ) from None

        return str(target_real)

    def list_files(
        self,
        workspace_path: str,
        *,
        relative: bool = True,
    ) -> list[dict]:
        """List all files in a workspace.

        Args:
            workspace_path: The workspace directory to list.
            relative: If True, return paths relative to the workspace.

        Returns:
            List of file info dicts with ``path``, ``size``, and
            ``is_dir`` keys.
        """
        workspace = Path(workspace_path).resolve()
        self.assert_inside(str(self._root), str(workspace))

        files: list[dict] = []
        for root, dirs, filenames in os.walk(workspace):
            for name in dirs + filenames:
                full_path = Path(root) / name
                rel_path = full_path.relative_to(workspace) if relative else full_path
                files.append({
                    "path": str(rel_path).replace("\\", "/"),
                    "size": full_path.stat().st_size if full_path.is_file() else 0,
                    "is_dir": full_path.is_dir(),
                })
        return files

    def cleanup(self, session_id: str) -> None:
        """Remove the workspace directory for a session.

        Args:
            session_id: AgentScope session ID.
        """
        workspace_path = self._root / session_id
        if workspace_path.exists():
            import shutil

            shutil.rmtree(workspace_path, ignore_errors=True)
            logger.info("Cleaned up workspace for session %s", session_id)
