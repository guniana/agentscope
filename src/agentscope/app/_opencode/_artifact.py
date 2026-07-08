# -*- coding: utf-8 -*-
"""Artifact manager for the OpenCode Bridge.

Provides file listing, metadata, and download capabilities for session
workspaces.  Wraps :class:`OpenCodeWorkspaceBinder` to add file read
operations with path traversal protection.

All file operations are scoped to the session's workspace directory —
attempts to access files outside the workspace boundary raise
``ValueError``.
"""

import logging
import mimetypes
from pathlib import Path

from ._workspace import OpenCodeWorkspaceBinder

logger = logging.getLogger(__name__)


class ArtifactManager:
    """Manage file artifacts in OpenCode session workspaces.

    Provides:
    - File listing with metadata (size, is_dir, relative path)
    - File download with automatic media type detection
    - Path traversal protection (all paths resolved and validated
      against the workspace boundary)
    """

    def __init__(self, workspace_binder: OpenCodeWorkspaceBinder) -> None:
        """Initialize the artifact manager.

        Args:
            workspace_binder: The workspace binder for path resolution.
        """
        self._binder = workspace_binder

    @property
    def binder(self) -> OpenCodeWorkspaceBinder:
        """The underlying workspace binder."""
        return self._binder

    def list_files(
        self,
        session_id: str,
        *,
        relative: bool = True,
    ) -> list[dict]:
        """List all files in a session's workspace.

        If the session-specific subdirectory is empty, falls back to
        listing from the workspace root (opencode-a2a uses a shared
        workspace root, not per-session subdirectories).

        Args:
            session_id: AgentScope session ID.
            relative: If True, return paths relative to the workspace root.

        Returns:
            List of file info dicts with ``path``, ``size``, and
            ``is_dir`` keys.
        """
        workspace_path = self._binder.resolve(session_id)
        files = self._binder.list_files(workspace_path, relative=relative)
        if files:
            return files
        # Fallback: list from the workspace root directly
        # (opencode-a2a stores files in the shared root, not per-session)
        return self._binder.list_files(str(self._binder.root), relative=relative)

    def read_file(
        self,
        session_id: str,
        file_path: str,
    ) -> tuple[bytes, str, str]:
        """Read a file from the session workspace.

        If the file is not found in the session-specific subdirectory,
        falls back to the workspace root (opencode-a2a uses a shared
        workspace root).

        Args:
            session_id: AgentScope session ID.
            file_path: Relative path to the file within the workspace.

        Returns:
            Tuple of ``(content_bytes, media_type, filename)``.

        Raises:
            FileNotFoundError: If the file does not exist.
            ValueError: If the path escapes the workspace boundary.
            IsADirectoryError: If the path points to a directory.
        """
        content, media_type, filename = self._read_file_from(
            self._binder.resolve(session_id), file_path,
        )
        if content is not None:
            return content, media_type, filename
        # Fallback: try from the workspace root
        content, media_type, filename = self._read_file_from(
            str(self._binder.root), file_path,
        )
        if content is not None:
            return content, media_type, filename
        raise FileNotFoundError(f"File not found: {file_path}")

    def _read_file_from(
        self,
        base_path: str,
        file_path: str,
    ) -> tuple[bytes | None, str, str]:
        """Try to read a file from ``base_path / file_path``.

        Returns ``(None, "", "")`` if the file does not exist.
        """
        full_path = Path(base_path) / file_path
        try:
            validated = self._binder.assert_inside(base_path, str(full_path))
        except ValueError:
            return None, "", ""
        path = Path(validated)
        if not path.exists() or path.is_dir():
            return None, "", ""
        content = path.read_bytes()
        media_type, _ = mimetypes.guess_type(str(path))
        if media_type is None:
            media_type = "application/octet-stream"
        logger.debug(
            "Read file: base=%s path=%s size=%d media_type=%s",
            base_path, file_path, len(content), media_type,
        )
        return content, media_type, path.name

    def file_info(
        self,
        session_id: str,
        file_path: str,
    ) -> dict:
        """Get metadata for a single file.

        If the file is not found in the session-specific subdirectory,
        falls back to the workspace root.

        Args:
            session_id: AgentScope session ID.
            file_path: Relative path to the file within the workspace.

        Returns:
            Dict with ``path``, ``size``, ``is_dir``, ``media_type`` keys.

        Raises:
            FileNotFoundError: If the file does not exist.
            ValueError: If the path escapes the workspace boundary.
        """
        info = self._file_info_from(
            self._binder.resolve(session_id), file_path,
        )
        if info is not None:
            return info
        # Fallback: try from the workspace root
        info = self._file_info_from(
            str(self._binder.root), file_path,
        )
        if info is not None:
            return info
        raise FileNotFoundError(f"File not found: {file_path}")

    def _file_info_from(
        self,
        base_path: str,
        file_path: str,
    ) -> dict | None:
        """Try to get file info from ``base_path / file_path``.

        Returns ``None`` if the file does not exist.
        """
        full_path = Path(base_path) / file_path
        try:
            validated = self._binder.assert_inside(base_path, str(full_path))
        except ValueError:
            return None
        path = Path(validated)
        if not path.exists():
            return None
        media_type, _ = mimetypes.guess_type(str(path))
        return {
            "path": file_path,
            "size": path.stat().st_size if path.is_file() else 0,
            "is_dir": path.is_dir(),
            "media_type": media_type or "application/octet-stream",
        }

    def cleanup(self, session_id: str) -> None:
        """Remove the workspace directory for a session.

        Args:
            session_id: AgentScope session ID.
        """
        self._binder.cleanup(session_id)
