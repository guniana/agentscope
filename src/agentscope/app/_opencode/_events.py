# -*- coding: utf-8 -*-
"""OpenCode Event Mapper — converts A2A SSE events to AgentEvent.

This module implements the mapping table defined in ``docs/L1-1-事件映射表.md``.
It parses JSON-RPC notifications (``artifact/update`` and ``status/update``)
from the opencode-a2a SSE stream and produces :class:`AgentEvent` instances
that can be published to the AgentScope :class:`MessageBus`.

Key design decisions:
- One A2A event may produce **zero, one, or multiple** AgentEvents.
- ``artifact/update`` events carry content blocks (text / reasoning / tool_call).
- ``status/update`` events carry state transitions, usage, progress, interrupts.
- The mapper tracks block state by artifact ID to emit START/DELTA/END triples.
"""

import logging
from typing import Any

from ..._utils._common import _generate_id
from ...event import (
    AgentEvent,
    CustomEvent,
    ExternalExecutionResultEvent,
    ModelCallEndEvent,
    ModelCallStartEvent,
    ReplyEndEvent,
    ReplyEndReason,
    ReplyStartEvent,
    RequireExternalExecutionEvent,
    RequireUserConfirmEvent,
    TextBlockDeltaEvent,
    TextBlockEndEvent,
    TextBlockStartEvent,
    ThinkingBlockDeltaEvent,
    ThinkingBlockEndEvent,
    ThinkingBlockStartEvent,
    ToolCallEndEvent,
    ToolCallStartEvent,
    ToolResultEndEvent,
    ToolResultStartEvent,
    ToolResultTextDeltaEvent,
    UserConfirmResultEvent,
)
from ...message import ToolCallBlock, ToolResultState
from ._types import A2ASSEEvent, EventMappingResult

logger = logging.getLogger(__name__)


class OpenCodeEventMapper:
    """Maps A2A SSE events from opencode-a2a to :class:`AgentEvent`.

    The mapper tracks block state (which artifact IDs have been seen)
    to correctly emit ``START`` / ``DELTA`` / ``END`` event triples.
    """

    def __init__(self) -> None:
        self._seen_artifacts: set[str] = set()
        self._artifact_block_ids: dict[str, str] = {}

    def reset(self) -> None:
        """Clear all internal state for a new streaming session."""
        self._seen_artifacts.clear()
        self._artifact_block_ids.clear()

    def map_event(
        self,
        a2a_event: A2ASSEEvent,
        *,
        session_id: str,
        reply_id: str,
        user_text: str = "",
    ) -> EventMappingResult:
        """Map a single A2A SSE event to AgentEvent(s).

        Args:
            a2a_event: Parsed A2A SSE event.
            session_id: AgentScope session ID.
            reply_id: AgentScope reply ID.
            user_text: Original user message text (for echo suppression).

        Returns:
            :class:`EventMappingResult` with events to publish.
        """
        if a2a_event.method == "artifactUpdate":
            return self._map_artifact_update(
                a2a_event.params,
                session_id=session_id,
                reply_id=reply_id,
            )
        if a2a_event.method == "statusUpdate":
            return self._map_status_update(
                a2a_event.params,
                session_id=session_id,
                reply_id=reply_id,
            )
        if a2a_event.method == "error":
            return self._map_error(
                a2a_event.params,
                session_id=session_id,
                reply_id=reply_id,
            )
        return EventMappingResult(skip=True)

    # ------------------------------------------------------------------
    # artifact/update
    # ------------------------------------------------------------------

    def _map_artifact_update(
        self,
        params: dict[str, Any],
        *,
        session_id: str,
        reply_id: str,
    ) -> EventMappingResult:
        """Map an ``artifact/update`` event to text/reasoning/tool events."""
        artifact = params.get("artifact", {})
        artifact_id = artifact.get("artifactId", "")
        parts = artifact.get("parts", [])
        append = params.get("append", False)
        last_chunk = params.get("lastChunk")

        # Extract block_type from metadata
        metadata = artifact.get("metadata", {})
        shared = metadata.get("shared", {}) if isinstance(metadata, dict) else {}
        stream_meta = shared.get("stream", {}) if isinstance(shared, dict) else {}
        block_type = stream_meta.get("block_type", "text")

        events: list[AgentEvent] = []
        is_new = artifact_id not in self._seen_artifacts
        self._seen_artifacts.add(artifact_id)

        for part in parts:
            part_events = self._map_part(
                part=part,
                block_type=block_type,
                artifact_id=artifact_id,
                is_new=is_new,
                append=append,
                reply_id=reply_id,
            )
            events.extend(part_events)

        terminal = last_chunk is True
        if terminal:
            end_event = self._create_block_end(
                artifact_id=artifact_id,
                block_type=block_type,
                reply_id=reply_id,
            )
            if end_event:
                events.append(end_event)

        return EventMappingResult(events=events, terminal=terminal)

    def _map_part(
        self,
        part: dict[str, Any],
        *,
        block_type: str,
        artifact_id: str,
        is_new: bool,
        append: bool,
        reply_id: str,
    ) -> list[AgentEvent]:
        """Map a single A2A part to AgentEvent(s)."""
        events: list[AgentEvent] = []

        if block_type == "text":
            text = part.get("text", "")
            if not text:
                return []
            block_id = self._get_block_id(artifact_id, "text")
            if is_new or not append:
                events.append(TextBlockStartEvent(
                    reply_id=reply_id,
                    block_id=block_id,
                ))
            events.append(TextBlockDeltaEvent(
                reply_id=reply_id,
                block_id=block_id,
                delta=text,
            ))

        elif block_type == "reasoning":
            text = part.get("text", "")
            if not text:
                return []
            block_id = self._get_block_id(artifact_id, "reasoning")
            if is_new or not append:
                events.append(ThinkingBlockStartEvent(
                    reply_id=reply_id,
                    block_id=block_id,
                ))
            events.append(ThinkingBlockDeltaEvent(
                reply_id=reply_id,
                block_id=block_id,
                delta=text,
            ))

        elif block_type == "tool_call":
            data = part.get("data", {})
            tool_call_id = data.get("call_id", _generate_id())
            tool_name = data.get("tool", "unknown")
            status = data.get("status", "")
            block_id = self._get_block_id(artifact_id, "tool_call")

            if is_new or not append:
                events.append(ToolCallStartEvent(
                    reply_id=reply_id,
                    tool_call_id=tool_call_id,
                    tool_call_name=tool_name,
                ))
            else:
                # Tool result update
                output = data.get("output", "")
                if output:
                    events.append(ToolResultTextDeltaEvent(
                        reply_id=reply_id,
                        tool_call_id=tool_call_id,
                        delta=str(output),
                    ))
                if status in ("completed", "error"):
                    state = ToolResultState.SUCCESS if status == "completed" else ToolResultState.ERROR
                    events.append(ToolResultEndEvent(
                        reply_id=reply_id,
                        tool_call_id=tool_call_id,
                        state=state,
                    ))
            # End the tool call block
            if status in ("completed", "error"):
                events.append(ToolCallEndEvent(
                    reply_id=reply_id,
                    tool_call_id=tool_call_id,
                ))

        return events

    def _create_block_end(
        self,
        *,
        artifact_id: str,
        block_type: str,
        reply_id: str,
    ) -> AgentEvent | None:
        """Create an END event for a block."""
        block_id = self._get_block_id(artifact_id, block_type)
        if block_type == "text":
            return TextBlockEndEvent(reply_id=reply_id, block_id=block_id)
        if block_type == "reasoning":
            return ThinkingBlockEndEvent(reply_id=reply_id, block_id=block_id)
        return None

    # ------------------------------------------------------------------
    # status/update
    # ------------------------------------------------------------------

    def _map_status_update(
        self,
        params: dict[str, Any],
        *,
        session_id: str,
        reply_id: str,
    ) -> EventMappingResult:
        """Map a ``status/update`` event to lifecycle/usage/progress events."""
        status = params.get("status", {})
        state = status.get("state", "")
        metadata = params.get("metadata", {})
        shared = metadata.get("shared", {}) if isinstance(metadata, dict) else {}

        events: list[AgentEvent] = []
        terminal = False

        # --- state transitions ---
        # opencode-a2a uses TASK_STATE_* enum values
        if state == "TASK_STATE_WORKING":
            progress = shared.get("progress", {})
            if progress and progress.get("type") == "step-start":
                events.append(ModelCallStartEvent(
                    reply_id=reply_id,
                    model_name="opencode",
                ))
            # interrupt resolved → back to working
            interrupt = shared.get("interrupt", {})
            if interrupt and interrupt.get("phase") == "resolved":
                events.extend(self._map_interrupt_resolved(
                    interrupt=interrupt,
                    reply_id=reply_id,
                ))

        elif state == "TASK_STATE_COMPLETED":
            terminal = True
            # Emit ModelCallEnd if usage is present but not yet emitted
            usage = shared.get("usage", {})
            if usage:
                events.append(ModelCallEndEvent(
                    reply_id=reply_id,
                    input_tokens=usage.get("input_tokens", 0),
                    output_tokens=usage.get("output_tokens", 0),
                ))
            events.append(ReplyEndEvent(
                session_id=session_id,
                reply_id=reply_id,
                finished_reason=ReplyEndReason.COMPLETED,
            ))

        elif state == "TASK_STATE_FAILED":
            terminal = True
            events.append(ReplyEndEvent(
                session_id=session_id,
                reply_id=reply_id,
                finished_reason=ReplyEndReason.INTERRUPTED,
            ))

        elif state == "TASK_STATE_INPUT_REQUIRED":
            interrupt = shared.get("interrupt", {})
            if interrupt:
                events.extend(self._map_interrupt_asked(
                    interrupt=interrupt,
                    reply_id=reply_id,
                ))

        # --- progress (step-finish emits ModelCallEnd with usage) ---
        progress = shared.get("progress", {})
        if progress and progress.get("type") == "step-finish":
            usage = shared.get("usage", {})
            events.append(ModelCallEndEvent(
                reply_id=reply_id,
                input_tokens=usage.get("input_tokens", 0),
                output_tokens=usage.get("output_tokens", 0),
            ))

        return EventMappingResult(events=events, terminal=terminal)

    def _map_interrupt_asked(
        self,
        interrupt: dict[str, Any],
        *,
        reply_id: str,
    ) -> list[AgentEvent]:
        """Map an interrupt in the ``asked`` phase.

        - ``type=permission`` → :class:`RequireUserConfirmEvent`
        - ``type=question`` → :class:`RequireExternalExecutionEvent`
        """
        interrupt_type = interrupt.get("type", "permission")
        details = interrupt.get("details", {})
        request_id = interrupt.get("request_id", _generate_id())

        tool_calls: list[ToolCallBlock] = []
        if interrupt_type == "permission":
            tool_calls.append(ToolCallBlock(
                id=request_id,
                name=details.get("permission", "unknown"),
                arguments={},
            ))
            return [RequireUserConfirmEvent(
                reply_id=reply_id,
                tool_calls=tool_calls,
            )]

        # question type → external execution
        tool_calls.append(ToolCallBlock(
            id=request_id,
            name=details.get("tool", "external"),
            arguments=details.get("args", {}),
        ))
        return [RequireExternalExecutionEvent(
            reply_id=reply_id,
            tool_calls=tool_calls,
        )]

    def _map_interrupt_resolved(
        self,
        interrupt: dict[str, Any],
        *,
        reply_id: str,
    ) -> list[AgentEvent]:
        """Map an interrupt in the ``resolved`` phase.

        - ``type=permission`` → :class:`UserConfirmResultEvent`
        - ``type=question`` → :class:`ExternalExecutionResultEvent`
          (emitted as :class:`CustomEvent` since A2A doesn't carry
          full tool result blocks)
        """
        interrupt_type = interrupt.get("type", "permission")
        resolution = interrupt.get("resolution", "replied")
        request_id = interrupt.get("request_id", _generate_id())

        if interrupt_type == "permission":
            confirmed = resolution == "replied"
            tool_call = ToolCallBlock(
                id=request_id,
                name="unknown",
                arguments={},
            )
            from ...event import ConfirmResult
            return [UserConfirmResultEvent(
                reply_id=reply_id,
                confirm_results=[ConfirmResult(
                    confirmed=confirmed,
                    tool_call=tool_call,
                )],
            )]

        # question resolved → CustomEvent (A2A lacks full result data)
        return [CustomEvent(
            name="external_execution_result",
            value={
                "request_id": request_id,
                "resolution": resolution,
            },
        )]

    # ------------------------------------------------------------------
    # error
    # ------------------------------------------------------------------

    def _map_error(
        self,
        params: dict[str, Any],
        *,
        session_id: str,
        reply_id: str,
    ) -> EventMappingResult:
        """Map a JSON-RPC error event to a text block + terminal reply end.

        Surfaces the error message to the user as a text block so they
        can see what went wrong (e.g. "Session not found", "rate limit
        exceeded", etc.).
        """
        message = params.get("message", str(params)) if isinstance(params, dict) else str(params)
        block_id = _generate_id()
        events: list[AgentEvent] = [
            TextBlockStartEvent(reply_id=reply_id, block_id=block_id),
            TextBlockDeltaEvent(
                reply_id=reply_id,
                block_id=block_id,
                delta=f"[Error] {message}",
            ),
            TextBlockEndEvent(reply_id=reply_id, block_id=block_id),
            ReplyEndEvent(
                session_id=session_id,
                reply_id=reply_id,
                finished_reason=ReplyEndReason.INTERRUPTED,
            ),
        ]
        return EventMappingResult(events=events, terminal=True)

    # ------------------------------------------------------------------
    # Factory methods for synthetic events
    # ------------------------------------------------------------------

    def create_reply_start(
        self,
        *,
        session_id: str,
        reply_id: str,
    ) -> ReplyStartEvent:
        """Create a synthetic REPLY_START event."""
        self.reset()
        return ReplyStartEvent(
            session_id=session_id,
            reply_id=reply_id,
            name="opencode",
            role="assistant",
        )

    def create_reply_end(
        self,
        *,
        session_id: str,
        reply_id: str,
        finished_reason: str = "completed",
    ) -> ReplyEndEvent:
        """Create a synthetic REPLY_END event."""
        reason = ReplyEndReason.COMPLETED
        if finished_reason == "interrupted":
            reason = ReplyEndReason.INTERRUPTED
        elif finished_reason == "exceed_max_iters":
            reason = ReplyEndReason.EXCEED_MAX_ITERS
        return ReplyEndEvent(
            session_id=session_id,
            reply_id=reply_id,
            finished_reason=reason,
        )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _get_block_id(self, artifact_id: str, block_type: str) -> str:
        """Get or create a stable block ID for an artifact + block type."""
        key = f"{artifact_id}:{block_type}"
        if key not in self._artifact_block_ids:
            self._artifact_block_ids[key] = _generate_id()
        return self._artifact_block_ids[key]
