"""
Claude Code Inspector — mitmproxy addon

Captures Claude API traffic, detects task boundaries via #task: markers,
and writes per-task JSONL to ~/inspector/tasks/.

Load into mitmweb:
    mitmweb -s claude_inspector.py --listen-port 9147 --web-port 9148
"""

import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from mitmproxy import http

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

TASKS_DIR = Path(os.environ.get("INSPECTOR_TASKS_DIR", str(Path.home() / "inspector" / "tasks")))
TASK_MARKER_RE = re.compile(r"#task:\s*(.+)", re.IGNORECASE)
QUOTED_TITLE_RE = re.compile(r'^["\'](.+?)["\']')
API_HOST = "api.anthropic.com"
API_PATH = "/v1/messages"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _now_local(fmt: str = "%Y-%m-%d %H:%M:%S") -> str:
    return datetime.now().strftime(fmt)


def _date_prefix() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _slug(name: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "-", name.strip().lower()).strip("-")
    return s[:80] or "unnamed"


def _parse_task_marker(raw: str) -> tuple[str, str]:
    """Extract a short title from a #task: marker.

    Formats:
        #task: "explicit name" optional body...  → title = explicit name
        #task: short text                        → title = short text (as-is)
        #task: very long description here...     → title = first 6 words

    Returns (title_for_filename, full_raw_text).
    """
    raw = raw.strip()
    # Quoted title takes priority
    m = QUOTED_TITLE_RE.match(raw)
    if m:
        return m.group(1).strip(), raw
    # Short text — use as-is
    words = raw.split()
    if len(words) <= 6:
        return raw, raw
    # Long text — take first 6 words
    return " ".join(words[:6]), raw


def _format_system(system) -> str:
    """Flatten the system prompt field to a string."""
    if isinstance(system, str):
        return system
    if isinstance(system, list):
        parts = []
        for block in system:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(block.get("text", ""))
        return "\n\n".join(parts)
    return str(system)



def _summarize_tools(tools: list) -> str:
    if not tools:
        return "None"
    names = [t.get("name", t.get("type", "?")) for t in tools]
    return f"{len(names)} tools: {', '.join(names)}"


# ---------------------------------------------------------------------------
# SSE parser — reconstruct assistant message from event-stream body
# ---------------------------------------------------------------------------


def _parse_sse(raw: bytes) -> dict:
    text = raw.decode("utf-8", errors="replace")
    message: dict = {}
    content_blocks: dict[int, dict] = {}
    usage: dict = {}

    for line in text.splitlines():
        if not line.startswith("data: "):
            continue
        data_str = line[6:]
        try:
            event = json.loads(data_str)
        except json.JSONDecodeError:
            continue

        etype = event.get("type", "")

        if etype == "message_start":
            msg = event.get("message", {})
            message["id"] = msg.get("id", "")
            message["model"] = msg.get("model", "")
            usage = msg.get("usage", {})

        elif etype == "content_block_start":
            idx = event.get("index", 0)
            block = event.get("content_block", {})
            btype = block.get("type", "text")
            content_blocks[idx] = {"type": btype, "acc": ""}
            if btype == "tool_use":
                content_blocks[idx]["name"] = block.get("name", "")
                content_blocks[idx]["id"] = block.get("id", "")

        elif etype == "content_block_delta":
            idx = event.get("index", 0)
            delta = event.get("delta", {})
            dtype = delta.get("type", "")
            if idx in content_blocks:
                if dtype == "text_delta":
                    content_blocks[idx]["acc"] += delta.get("text", "")
                elif dtype == "input_json_delta":
                    content_blocks[idx]["acc"] += delta.get("partial_json", "")
                elif dtype == "thinking_delta":
                    content_blocks[idx]["acc"] += delta.get("thinking", "")

        elif etype == "message_delta":
            delta = event.get("delta", {})
            message["stop_reason"] = delta.get("stop_reason", "")
            u = event.get("usage", {})
            if u:
                usage.update(u)

    content = []
    for idx in sorted(content_blocks):
        b = content_blocks[idx]
        if b["type"] == "text":
            content.append({"type": "text", "text": b["acc"]})
        elif b["type"] == "tool_use":
            try:
                inp = json.loads(b["acc"]) if b["acc"] else {}
            except json.JSONDecodeError:
                inp = b["acc"]
            content.append({
                "type": "tool_use",
                "name": b.get("name", ""),
                "id": b.get("id", ""),
                "input": inp,
            })
        elif b["type"] == "thinking":
            content.append({"type": "thinking", "thinking": b["acc"]})

    message["content"] = content
    message["usage"] = usage
    return message


# ---------------------------------------------------------------------------
# Task tracker — manages JSONL per task
# ---------------------------------------------------------------------------


class TaskTracker:
    def __init__(self, name: str, base_path: Path, description: str = ""):
        self.name = name
        self.description = description
        self.jsonl_path = base_path.with_suffix(".jsonl")
        self.turn_count = 0

    def write_turn(self, record: dict):
        """Write a single turn record to JSONL."""
        self.turn_count += 1
        record["turn"] = self.turn_count
        record["timestamp_local"] = _now_local()
        if self.turn_count == 1 and self.name != "default":
            record["task_name"] = self.name
            record["task_description"] = self.description

        with open(self.jsonl_path, "a") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

        logging.info(
            f"[claude-inspector] Turn {self.turn_count} -> {self.jsonl_path.name}"
        )


# ---------------------------------------------------------------------------
# Main addon
# ---------------------------------------------------------------------------


class ClaudeInspector:
    def __init__(self):
        self.buffers: dict[int, bytearray] = {}
        self.prev_msg_count: int = 0
        self.current_task: TaskTracker | None = None
        self.seen_task_marker: str | None = None  # track the active marker to avoid re-triggering
        TASKS_DIR.mkdir(parents=True, exist_ok=True)
        logging.info(f"[claude-inspector] Output dir: {TASKS_DIR}")

    def _get_or_create_default_task(self) -> TaskTracker:
        if self.current_task is None:
            path = TASKS_DIR / "_default"
            self.current_task = TaskTracker("default", path)
        return self.current_task

    def _start_task(self, raw_marker: str) -> TaskTracker:
        title, full_text = _parse_task_marker(raw_marker)
        slug = _slug(title)
        base = TASKS_DIR / f"{_date_prefix()}_{slug}"
        # Avoid overwriting
        if base.with_suffix(".jsonl").exists():
            i = 2
            while (TASKS_DIR / f"{_date_prefix()}_{slug}_{i}").with_suffix(".jsonl").exists():
                i += 1
            base = TASKS_DIR / f"{_date_prefix()}_{slug}_{i}"
        self.current_task = TaskTracker(title, base, description=full_text)
        self.prev_msg_count = 0
        logging.info(f"[claude-inspector] New task: {title} -> {base.name}")
        return self.current_task

    def _check_task_marker(self, messages: list) -> None:
        """Scan the last real user text message for #task: marker.

        Only triggers a new task when the marker text changes from what
        we've already seen — prevents re-triggering on every API call
        since the full message history (including the original #task:
        message) is resent each time.
        """
        for msg in reversed(messages):
            if msg.get("role") != "user":
                continue
            content = msg.get("content", "")
            text = ""
            if isinstance(content, str):
                text = content
            elif isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "text":
                        text += block.get("text", "")
            if not text.strip():
                continue
            match = TASK_MARKER_RE.search(text)
            if match:
                raw_marker = match.group(1).strip()
                if raw_marker.lower() == "end":
                    if self.seen_task_marker is not None:
                        logging.info("[claude-inspector] Task ended")
                        self.current_task = None
                        self.seen_task_marker = None
                elif raw_marker != self.seen_task_marker:
                    # New marker we haven't seen before — start a new task
                    self.seen_task_marker = raw_marker
                    self._start_task(raw_marker)
                # else: same marker as before, do nothing
            break

    def responseheaders(self, flow: http.HTTPFlow) -> None:
        if flow.request.pretty_host != API_HOST:
            return
        if API_PATH not in flow.request.path:
            return

        flow_id = id(flow)
        self.buffers[flow_id] = bytearray()

        def accumulate(data: bytes) -> bytes:
            if data:
                self.buffers[flow_id].extend(data)
            return data

        flow.response.stream = accumulate

    def response(self, flow: http.HTTPFlow) -> None:
        if flow.request.pretty_host != API_HOST:
            return
        if API_PATH not in flow.request.path:
            return

        flow_id = id(flow)
        raw_response = bytes(self.buffers.pop(flow_id, b""))

        try:
            req_body = json.loads(flow.request.text or "{}")
        except json.JSONDecodeError:
            logging.warning("[claude-inspector] Failed to parse request body")
            return

        messages = req_body.get("messages", [])
        system_raw = req_body.get("system")
        tools = req_body.get("tools", [])

        self._check_task_marker(messages)

        assistant = _parse_sse(raw_response)
        if not assistant.get("content"):
            return

        # Deduplicate messages
        current_count = len(messages)
        new_start = self.prev_msg_count
        context_compressed = False
        if current_count < self.prev_msg_count:
            new_start = 0
            context_compressed = True
        new_messages = messages[new_start:]
        self.prev_msg_count = current_count

        system_str = _format_system(system_raw) if system_raw else None

        record = {
            "timestamp": _now_iso(),
            "model": assistant.get("model", req_body.get("model", "")),
            "message_id": assistant.get("id", ""),
            "stop_reason": assistant.get("stop_reason", ""),
            "usage": assistant.get("usage", {}),
            "context_compressed": context_compressed,
            # Full untruncated data
            "system_prompt": system_str,
            "system_prompt_raw": system_raw,
            "tools": tools,
            "tools_summary": _summarize_tools(tools),
            "messages_total": current_count,
            "messages_new_start": new_start,
            "new_messages": new_messages,
            "assistant_content": assistant.get("content", []),
            # Raw HTTP details
            "request_headers": dict(flow.request.headers),
            "request_params": {
                k: v for k, v in req_body.items()
                if k not in ("messages", "system", "tools")
            },
            "response_headers": dict(flow.response.headers) if flow.response else {},
        }

        task = self._get_or_create_default_task()
        task.write_turn(record)


addons = [ClaudeInspector()]
