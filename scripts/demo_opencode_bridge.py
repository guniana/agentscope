# -*- coding: utf-8 -*-
"""Demo script — showcase the full OpenCode Bridge flow.

This script demonstrates a complete interaction cycle:
  1. Check Bridge health
  2. Fetch the agent card (capabilities)
  3. Send a coding request via SSE message stream
  4. Display streamed events (text, tool calls, reasoning)
  5. List workspace files created by the agent
  6. Download a specific artifact
  7. Show audit log summary

Usage:
    # Prerequisites:
    #   - AgentScope server running (python run_server.py)
    #   - opencode-a2a adapter running (opencode-a2a serve)
    #   - opencode serve running (opencode serve)
    #
    # Run the demo:
    python scripts/demo_opencode_bridge.py
    python scripts/demo_opencode_bridge.py --prompt "Create a Python hello world script"
    python scripts/demo_opencode_bridge.py --base-url http://localhost:8000
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from typing import Any

import httpx

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

DEFAULT_BASE_URL = "http://localhost:8000"
DEFAULT_PROMPT = "Create a simple Python script that prints 'Hello from OpenCode!' and save it as hello.py"
OPencode_PREFIX = "/opencode"

# ANSI colors for terminal output
class C:
    RESET = "\033[0m"
    BOLD = "\033[1m"
    DIM = "\033[2m"
    RED = "\033[31m"
    GREEN = "\033[32m"
    YELLOW = "\033[33m"
    BLUE = "\033[34m"
    MAGENTA = "\033[35m"
    CYAN = "\033[36m"


def _url(path: str, base: str) -> str:
    return f"{base}{OPencode_PREFIX}/{path}"


# ---------------------------------------------------------------------------
# Demo steps
# ---------------------------------------------------------------------------

def step_health(base: str) -> dict[str, Any]:
    """Step 1: Check Bridge health."""
    print(f"\n{C.CYAN}{'='*60}{C.RESET}")
    print(f"{C.CYAN}Step 1: Health Check{C.RESET}")
    print(f"{C.CYAN}{'='*60}{C.RESET}")

    resp = httpx.get(_url("health", base), timeout=10.0)
    health = resp.json()
    mode = health.get("mode", "single")

    if mode == "pool":
        pool = health.get("pool", {})
        runtimes = health.get("runtimes", [])
        healthy = health.get("healthy", False)
        color = C.GREEN if healthy else C.YELLOW
        print(f"  Mode:               {color}pool{C.RESET}")
        print(f"  Healthy:            {'yes' if healthy else 'no'}")
        print(f"  Pool:               total={pool.get('total',0)}, "
              f"running={pool.get('running',0)}, "
              f"idle={pool.get('idle',0)}, "
              f"busy={pool.get('busy',0)}")
        for rt in runtimes:
            rt_color = C.GREEN if rt.get("state") == "running" else C.YELLOW
            print(f"    {rt_color}{rt.get('id','?')}{C.RESET}: "
                  f"{rt.get('state','?')} — {rt.get('detail','')}")
        a2a = healthy
    else:
        state = health.get("state", "unknown")
        a2a = health.get("a2a_reachable", False)
        oc = health.get("opencode_reachable", False)
        color = C.GREEN if state == "running" else C.YELLOW
        print(f"  Mode:               single")
        print(f"  State:              {color}{state}{C.RESET}")
        print(f"  A2A reachable:      {'yes' if a2a else 'no'}")
        print(f"  OpenCode reachable: {'yes' if oc else 'no'}")

    if not a2a:
        print(f"\n{C.YELLOW}Warning: opencode-a2a is not reachable.{C.RESET}")
        print(f"{C.YELLOW}Start it with: opencode-a2a serve{C.RESET}")
        print(f"{C.YELLOW}The demo will continue but SSE streaming will fail.{C.RESET}")

    return health


def step_agent_card(base: str) -> dict[str, Any]:
    """Step 2: Fetch agent card."""
    print(f"\n{C.CYAN}{'='*60}{C.RESET}")
    print(f"{C.CYAN}Step 2: Agent Card{C.RESET}")
    print(f"{C.CYAN}{'='*60}{C.RESET}")

    resp = httpx.get(_url("agent-card", base), timeout=10.0)
    if resp.status_code != 200:
        print(f"  {C.RED}Failed to fetch agent card (status={resp.status_code}){C.RESET}")
        return {}

    card = resp.json()
    print(f"  Name:         {card.get('name', '?')}")
    print(f"  Description:  {card.get('description', '?')[:80]}")
    print(f"  Version:      {card.get('version', '?')}")
    skills = card.get("skills", [])
    print(f"  Skills:       {len(skills)}")
    for skill in skills[:3]:
        print(f"    - {skill.get('name', '?')}: {skill.get('description', '?')[:60]}")
    if len(skills) > 3:
        print(f"    ... and {len(skills) - 3} more")

    return card


def step_message_stream(base: str, prompt: str) -> list[dict[str, Any]]:
    """Step 3: Send a message and stream the SSE response."""
    print(f"\n{C.CYAN}{'='*60}{C.RESET}")
    print(f"{C.CYAN}Step 3: Message Stream (SSE){C.RESET}")
    print(f"{C.CYAN}{'='*60}{C.RESET}")
    print(f"  {C.DIM}Prompt:{C.RESET} {prompt[:80]}{'...' if len(prompt) > 80 else ''}")
    print()

    payload = {
        "message": {
            "role": "user",
            "parts": [{"kind": "text", "text": prompt}],
        },
        "session_id": "demo-session-001",
    }

    events: list[dict[str, Any]] = []
    event_count = 0
    text_chunks: list[str] = []
    tool_calls: list[str] = []

    try:
        with httpx.stream(
            "POST",
            _url("message:stream", base),
            json=payload,
            timeout=300.0,
        ) as resp:
            if resp.status_code != 200:
                print(f"  {C.RED}Error: status={resp.status_code}{C.RESET}")
                return events

            buffer = ""
            for line in resp.iter_lines():
                if not line:
                    if buffer:
                        events.append(json.loads(buffer))
                        buffer = ""
                    continue
                if line.startswith(":"):
                    comment = line[1:].strip()
                    if comment == "heartbeat":
                        print(f"  {C.DIM}[heartbeat]{C.RESET}")
                    elif comment == "retry":
                        print(f"  {C.YELLOW}[retrying connection...]{C.RESET}")
                    continue
                if line.startswith("data: "):
                    buffer = line[6:]
                elif line.startswith("data:"):
                    buffer = line[5:]

    except httpx.ConnectError:
        print(f"  {C.RED}Cannot connect to server at {base}{C.RESET}")
        return events
    except Exception as e:
        print(f"  {C.RED}Stream error: {e}{C.RESET}")
        return events

    # Process and display events
    for evt in events:
        event_count += 1
        etype = evt.get("event_type", evt.get("type", "unknown"))

        if etype == "REPLY_START":
            print(f"  {C.GREEN}[REPLY_START]{C.RESET} reply_id={evt.get('reply_id', '?')[:12]}")
        elif etype == "TEXT_BLOCK_START":
            print(f"  {C.BLUE}[TEXT_START]{C.RESET}")
        elif etype == "TEXT_BLOCK_DELTA":
            delta = evt.get("delta", "")
            text_chunks.append(delta)
            print(f"  {C.BLUE}{delta}{C.RESET}", end="", flush=True)
        elif etype == "TEXT_BLOCK_END":
            print()
        elif etype == "THINKING_BLOCK_START":
            print(f"  {C.MAGENTA}[THINKING_START]{C.RESET}")
        elif etype == "THINKING_BLOCK_DELTA":
            print(f"  {C.MAGENTA}{evt.get('delta', '')}{C.RESET}", end="", flush=True)
        elif etype == "THINKING_BLOCK_END":
            print()
        elif etype == "TOOL_CALL_START":
            name = evt.get("tool_call_name", "?")
            tool_calls.append(name)
            print(f"  {C.YELLOW}[TOOL_CALL_START]{C.RESET} {name}")
        elif etype == "TOOL_CALL_END":
            print(f"  {C.YELLOW}[TOOL_CALL_END]{C.RESET}")
        elif etype == "TOOL_RESULT_TEXT_DELTA":
            print(f"  {C.DIM}[tool result] {evt.get('delta', '')[:80]}{C.RESET}")
        elif etype == "MODEL_CALL_START":
            print(f"  {C.DIM}[MODEL_CALL_START] model={evt.get('model_name', '?')}{C.RESET}")
        elif etype == "MODEL_CALL_END":
            inp = evt.get("input_tokens", 0)
            out = evt.get("output_tokens", 0)
            print(f"  {C.DIM}[MODEL_CALL_END] tokens: in={inp} out={out}{C.RESET}")
        elif etype == "REPLY_END":
            reason = evt.get("finished_reason", "?")
            print(f"  {C.GREEN}[REPLY_END]{C.RESET} reason={reason}")
        elif etype == "REQUIRE_USER_CONFIRM":
            print(f"  {C.RED}[REQUIRE_USER_CONFIRM]{C.RESET} — needs user input!")
        elif etype == "REQUIRE_EXTERNAL_EXECUTION":
            print(f"  {C.RED}[REQUIRE_EXTERNAL_EXECUTION]{C.RESET} — needs external tool!")
        else:
            print(f"  {C.DIM}[{etype}]{C.RESET}")

    print()
    print(f"  {C.BOLD}Summary:{C.RESET}")
    print(f"    Total events:  {event_count}")
    print(f"    Text chunks:   {len(text_chunks)}")
    print(f"    Tool calls:    {len(tool_calls)}")
    if tool_calls:
        print(f"      {', '.join(tool_calls)}")

    return events


def step_workspace(base: str) -> None:
    """Step 4-5: List and download workspace files."""
    print(f"\n{C.CYAN}{'='*60}{C.RESET}")
    print(f"{C.CYAN}Step 4: Workspace Files{C.RESET}")
    print(f"{C.CYAN}{'='*60}{C.RESET}")

    session_id = "demo-session-001"
    resp = httpx.get(_url(f"workspace/{session_id}/files", base), timeout=10.0)
    if resp.status_code == 503:
        print(f"  {C.YELLOW}Workspace not configured.{C.RESET}")
        return

    data = resp.json()
    files = data.get("files", [])
    print(f"  Session: {session_id}")
    print(f"  Files:   {len(files)}")
    for f in files[:10]:
        icon = "DIR " if f.get("is_dir") else "FILE"
        size = f.get("size", 0)
        path = f.get("path", "?")
        print(f"    {icon} {path} ({size} bytes)")
    if len(files) > 10:
        print(f"    ... and {len(files) - 10} more")

    # Try to download the first file
    file_files = [f for f in files if not f.get("is_dir")]
    if file_files:
        target = file_files[0]
        path = target["path"]
        print(f"\n  {C.CYAN}Downloading: {path}{C.RESET}")
        resp = httpx.get(
            _url(f"workspace/{session_id}/download/{path}", base),
            timeout=10.0,
        )
        if resp.status_code == 200:
            content = resp.content
            media_type = resp.headers.get("content-type", "?")
            print(f"    Size:       {len(content)} bytes")
            print(f"    Media type: {media_type}")
            # Show first 200 chars if text
            if media_type.startswith("text/"):
                preview = content.decode("utf-8", errors="replace")[:200]
                print(f"    Preview:    {preview}")
        else:
            print(f"    {C.RED}Download failed: status={resp.status_code}{C.RESET}")


def step_audit_summary() -> None:
    """Step 6: Show audit log summary."""
    print(f"\n{C.CYAN}{'='*60}{C.RESET}")
    print(f"{C.CYAN}Step 5: Audit Log Summary{C.RESET}")
    print(f"{C.CYAN}{'='*60}{C.RESET}")

    from pathlib import Path
    audit_file = Path("./logs/opencode-audit/opencode-audit.log")
    if not audit_file.exists():
        print(f"  {C.YELLOW}Audit log not found at {audit_file}{C.RESET}")
        return

    lines = audit_file.read_text(encoding="utf-8").strip().split("\n")
    print(f"  Log file: {audit_file}")
    print(f"  Entries:  {len(lines)}")

    # Count by event type
    by_type: dict[str, int] = {}
    denied = 0
    for line in lines:
        try:
            entry = json.loads(line)
            etype = entry.get("event_type", "unknown")
            by_type[etype] = by_type.get(etype, 0) + 1
            if entry.get("decision") == "deny":
                denied += 1
        except json.JSONDecodeError:
            continue

    print(f"  By type:  {by_type}")
    if denied:
        print(f"  {C.RED}Denied tool calls: {denied}{C.RESET}")
    else:
        print(f"  Denied tool calls: 0")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(description="OpenCode Bridge Demo")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help="Server URL")
    parser.add_argument("--prompt", default=DEFAULT_PROMPT, help="Prompt to send")
    args = parser.parse_args()

    base = args.base_url.rstrip("/")

    print(f"{C.BOLD}OpenCode Bridge — Demo{C.RESET}")
    print(f"  Server: {base}")
    print(f"  Time:   {time.strftime('%Y-%m-%d %H:%M:%S')}")

    # Run all steps
    step_health(base)
    step_agent_card(base)
    step_message_stream(base, args.prompt)
    step_workspace(base)
    step_audit_summary()

    print(f"\n{C.CYAN}{'='*60}{C.RESET}")
    print(f"{C.GREEN}Demo complete.{C.RESET}")
    print(f"{C.CYAN}{'='*60}{C.RESET}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
