#!/usr/bin/env python3
"""
Extract compact analysis-ready data from raw JSONL inspector files.

Problem: Raw JSONL files are 6-31 MB each because every turn contains the full
system prompt (~30K chars), tool definitions (~50K chars), and verbose message
history.  An LLM cannot read these in a single context window.

Solution: This script pre-processes JSONL into compact markdown + mini-JSONL
that an LLM *can* ingest iteratively without losing critical details.

Output structure (written to tasks/_analysis/):
    _analysis/
    ├── overview.md                          # All tasks, key metrics, cost
    ├── {task-slug}/
    │   ├── summary.md                       # Compact per-task narrative
    │   ├── system-prompt-initial.md         # First system prompt (full)
    │   ├── system-prompt-diffs.md           # Unified diffs of prompt changes
    │   ├── tools-catalog.md                 # Tool definitions available
    │   ├── turns-compact.jsonl              # 1 line per turn, minimal fields
    │   ├── tool-calls.jsonl                 # Every tool_use with inputs
    │   ├── errors-and-anomalies.jsonl       # Errors, retries, compressions
    │   ├── thinking-blocks.jsonl            # All thinking/reasoning blocks
    │   └── user-messages.md                 # All user messages in order

Usage:
    python3 extract_for_analysis.py                # Process all task files
    python3 extract_for_analysis.py --task NAME    # Process specific task
    python3 extract_for_analysis.py --latest       # Process most recent
"""

import argparse
import difflib
import json
import os
import sys
from pathlib import Path
from datetime import datetime

TASKS_DIR = Path(os.environ.get("INSPECTOR_TASKS_DIR", str(Path.home() / "inspector" / "tasks")))
OUTPUT_DIR = TASKS_DIR / "_analysis"


def load_turns(path: Path) -> list[dict]:
    turns = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line:
                turns.append(json.loads(line))
    return turns


def truncate(text: str, max_len: int = 500) -> str:
    if not text or len(text) <= max_len:
        return text or ""
    return text[:max_len] + f"... [{len(text) - max_len} more chars]"


def extract_text_from_content(content, max_tool_result: int = 0) -> str:
    """Extract text from message content blocks.

    Args:
        max_tool_result: Max chars for tool_result content. 0 = omit entirely.
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict):
                if block.get("type") == "text":
                    parts.append(block.get("text", ""))
                elif block.get("type") == "tool_result":
                    if max_tool_result <= 0:
                        tool_id = block.get("tool_use_id", "?")
                        is_err = block.get("is_error", False)
                        label = "[tool_error]" if is_err else "[tool_result]"
                        parts.append(f"{label} (id={tool_id})")
                    else:
                        inner = block.get("content", "")
                        if isinstance(inner, list):
                            for b in inner:
                                if isinstance(b, dict) and b.get("type") == "text":
                                    parts.append(truncate(b.get("text", ""), max_tool_result))
                        elif isinstance(inner, str):
                            parts.append(truncate(inner, max_tool_result))
        return "\n".join(parts)
    return str(content)


def process_task(jsonl_path: Path) -> dict:
    """Process a single JSONL file and write analysis artifacts."""
    slug = jsonl_path.stem
    out_dir = OUTPUT_DIR / slug
    out_dir.mkdir(parents=True, exist_ok=True)

    turns = load_turns(jsonl_path)
    if not turns:
        return {"slug": slug, "turns": 0, "error": "empty file"}

    # ── Metrics accumulators ──
    total_input = 0
    total_output = 0
    total_cache_read = 0
    total_cache_create = 0
    models_used = set()
    tool_call_count = 0
    tool_counts = {}
    errors = []
    compressions = []
    thinking_blocks = []
    system_prompts = []  # (turn, prompt_text) for diff tracking
    user_messages = []
    compact_turns = []
    tool_calls_all = []

    task_name = turns[0].get("task_name", slug)
    task_description = turns[0].get("task_description", "")

    for t in turns:
        turn_num = t.get("turn", 0)
        usage = t.get("usage", {})
        inp = usage.get("input_tokens", 0)
        out = usage.get("output_tokens", 0)
        cr = usage.get("cache_read_input_tokens", 0)
        cc = usage.get("cache_creation_input_tokens", 0)
        total_input += inp
        total_output += out
        total_cache_read += cr
        total_cache_create += cc

        model = t.get("model", "unknown")
        models_used.add(model)
        stop_reason = t.get("stop_reason", "")

        # Track system prompt changes
        sp = t.get("system_prompt")
        if sp:
            if not system_prompts or sp != system_prompts[-1][1]:
                system_prompts.append((turn_num, sp))

        # Track context compression
        if t.get("context_compressed"):
            compressions.append({"turn": turn_num, "messages_total": t.get("messages_total", 0)})

        # Extract user messages from new_messages (omit tool_result content to keep compact)
        for msg in t.get("new_messages", []):
            if msg.get("role") == "user":
                text = extract_text_from_content(msg.get("content", ""), max_tool_result=0)
                if text.strip():
                    user_messages.append({"turn": turn_num, "text": text})

        # Extract assistant content
        assistant_text = ""
        turn_tool_calls = []
        turn_thinking = ""
        for block in t.get("assistant_content", []):
            btype = block.get("type", "")
            if btype == "text":
                assistant_text += block.get("text", "")
            elif btype == "tool_use":
                name = block.get("name", "?")
                tool_call_count += 1
                tool_counts[name] = tool_counts.get(name, 0) + 1
                call_record = {
                    "turn": turn_num,
                    "tool": name,
                    "id": block.get("id", ""),
                    "input": block.get("input", {}),
                }
                turn_tool_calls.append(call_record)
                tool_calls_all.append(call_record)
            elif btype == "thinking":
                turn_thinking = block.get("thinking", "")
                if turn_thinking:
                    thinking_blocks.append({
                        "turn": turn_num,
                        "thinking": turn_thinking,
                    })

        # Check for errors in tool results
        for msg in t.get("new_messages", []):
            if msg.get("role") == "user":
                content = msg.get("content", [])
                if isinstance(content, list):
                    for block in content:
                        if isinstance(block, dict) and block.get("is_error"):
                            errors.append({
                                "turn": turn_num,
                                "tool_use_id": block.get("tool_use_id", ""),
                                "error": extract_text_from_content(block.get("content", "")),
                            })

        # Build compact turn record
        compact = {
            "turn": turn_num,
            "model": model,
            "tokens_in": inp,
            "tokens_out": out,
            "cache_read": cr,
            "cache_create": cc,
            "stop": stop_reason,
            "time": t.get("timestamp_local", ""),
            "compressed": t.get("context_compressed", False),
            "msg_total": t.get("messages_total", 0),
            "assistant_text_preview": truncate(assistant_text, 300),
            "tool_calls": [{"tool": c["tool"], "input_preview": truncate(json.dumps(c["input"]), 200)} for c in turn_tool_calls],
            "thinking_preview": truncate(turn_thinking, 300),
            "has_errors": len([e for e in errors if e["turn"] == turn_num]) > 0,
        }
        compact_turns.append(compact)

    # ── Write artifacts ──

    # 1. Compact turns
    with open(out_dir / "turns-compact.jsonl", "w") as f:
        for ct in compact_turns:
            f.write(json.dumps(ct, ensure_ascii=False) + "\n")

    # 2. Tool calls (full inputs)
    with open(out_dir / "tool-calls.jsonl", "w") as f:
        for tc in tool_calls_all:
            # Truncate very large inputs (file contents, etc.) but keep structure
            tc_out = {**tc}
            inp = tc_out.get("input", {})
            if isinstance(inp, dict):
                tc_out["input"] = {}
                for k, v in inp.items():
                    if isinstance(v, str) and len(v) > 2000:
                        tc_out["input"][k] = v[:2000] + f"... [{len(v) - 2000} more chars]"
                    else:
                        tc_out["input"][k] = v
            f.write(json.dumps(tc_out, ensure_ascii=False) + "\n")

    # 3. Errors and anomalies
    anomalies = errors + [{"turn": c["turn"], "type": "context_compressed", **c} for c in compressions]
    anomalies.sort(key=lambda x: x.get("turn", 0))
    with open(out_dir / "errors-and-anomalies.jsonl", "w") as f:
        for a in anomalies:
            f.write(json.dumps(a, ensure_ascii=False) + "\n")

    # 4. Thinking blocks (truncated to 2000 chars each for analysis)
    with open(out_dir / "thinking-blocks.jsonl", "w") as f:
        for tb in thinking_blocks:
            tb_out = {**tb, "thinking": truncate(tb["thinking"], 2000)}
            f.write(json.dumps(tb_out, ensure_ascii=False) + "\n")

    # 5. System prompt initial (full)
    if system_prompts:
        with open(out_dir / "system-prompt-initial.md", "w") as f:
            f.write(f"# System Prompt — Turn {system_prompts[0][0]}\n\n")
            f.write(f"Length: {len(system_prompts[0][1])} chars\n\n")
            f.write("```\n")
            f.write(system_prompts[0][1])
            f.write("\n```\n")

    # 6. System prompt diffs
    if len(system_prompts) > 1:
        with open(out_dir / "system-prompt-diffs.md", "w") as f:
            f.write("# System Prompt Changes\n\n")
            for i in range(1, len(system_prompts)):
                prev_turn, prev_text = system_prompts[i - 1]
                curr_turn, curr_text = system_prompts[i]
                f.write(f"## Change at Turn {curr_turn} (was Turn {prev_turn})\n\n")
                f.write(f"- Previous: {len(prev_text)} chars\n")
                f.write(f"- Current: {len(curr_text)} chars\n")
                f.write(f"- Delta: {len(curr_text) - len(prev_text):+d} chars\n\n")
                diff = difflib.unified_diff(
                    prev_text.splitlines(keepends=True),
                    curr_text.splitlines(keepends=True),
                    fromfile=f"turn-{prev_turn}",
                    tofile=f"turn-{curr_turn}",
                    n=3,
                )
                diff_text = "".join(diff)
                f.write("```diff\n")
                f.write(diff_text if diff_text else "(no textual diff — possible whitespace change)\n")
                f.write("```\n\n")
    else:
        with open(out_dir / "system-prompt-diffs.md", "w") as f:
            f.write("# System Prompt Changes\n\nNo changes detected — system prompt was stable throughout the task.\n")

    # 7. Tools catalog
    tools = None
    for t in turns:
        if t.get("tools"):
            tools = t["tools"]
            break
    with open(out_dir / "tools-catalog.md", "w") as f:
        f.write("# Tools Available\n\n")
        if tools:
            f.write(f"Total: {len(tools)} tools\n\n")
            for tool in tools:
                name = tool.get("name", tool.get("type", "?"))
                desc = tool.get("description", "")
                schema = tool.get("input_schema", {})
                props = list(schema.get("properties", {}).keys()) if schema else []
                required = schema.get("required", []) if schema else []
                f.write(f"## {name}\n\n")
                # First 3 lines of description
                desc_lines = desc.strip().splitlines()
                for dl in desc_lines[:3]:
                    f.write(f"{dl}\n")
                if len(desc_lines) > 3:
                    f.write(f"... ({len(desc_lines) - 3} more lines)\n")
                f.write(f"\nParams: {', '.join(props)}\n")
                f.write(f"Required: {', '.join(required)}\n\n")
        else:
            f.write("No tools found in this task.\n")

    # 8. User messages
    with open(out_dir / "user-messages.md", "w") as f:
        f.write("# User Messages\n\n")
        for um in user_messages:
            f.write(f"## Turn {um['turn']}\n\n")
            f.write(um["text"])
            f.write("\n\n---\n\n")

    # 9. Summary
    cost_in = (total_input + total_cache_read + total_cache_create) * 15 / 1_000_000
    cost_out = total_output * 75 / 1_000_000
    total_cost = cost_in + cost_out
    cache_hit_rate = (total_cache_read / (total_input + total_cache_read + total_cache_create) * 100) if (total_input + total_cache_read + total_cache_create) > 0 else 0

    with open(out_dir / "summary.md", "w") as f:
        f.write(f"# Task: {task_name}\n\n")
        if task_description:
            f.write(f"**Description:** {task_description}\n\n")
        f.write(f"**File:** {jsonl_path.name}\n")
        f.write(f"**Turns:** {len(turns)}\n")
        f.write(f"**Models:** {', '.join(sorted(models_used))}\n")
        f.write(f"**Duration:** {turns[0].get('timestamp_local', '?')} → {turns[-1].get('timestamp_local', '?')}\n\n")

        f.write("## Token Usage\n\n")
        f.write(f"| Metric | Value |\n|---|---|\n")
        f.write(f"| Input tokens | {total_input:,} |\n")
        f.write(f"| Output tokens | {total_output:,} |\n")
        f.write(f"| Cache read | {total_cache_read:,} |\n")
        f.write(f"| Cache create | {total_cache_create:,} |\n")
        f.write(f"| Cache hit rate | {cache_hit_rate:.1f}% |\n")
        f.write(f"| Estimated cost | ${total_cost:.4f} |\n\n")

        f.write("## Tool Usage\n\n")
        f.write(f"Total tool calls: {tool_call_count}\n\n")
        if tool_counts:
            f.write("| Tool | Count |\n|---|---|\n")
            for name, count in sorted(tool_counts.items(), key=lambda x: -x[1]):
                f.write(f"| {name} | {count} |\n")
            f.write("\n")

        f.write("## Anomalies\n\n")
        f.write(f"- Errors: {len(errors)}\n")
        f.write(f"- Context compressions: {len(compressions)}\n")
        f.write(f"- System prompt changes: {len(system_prompts) - 1 if system_prompts else 0}\n\n")

        if errors:
            f.write("### Errors Detail\n\n")
            for e in errors[:20]:
                f.write(f"- **Turn {e['turn']}**: {truncate(e.get('error', ''), 200)}\n")
            if len(errors) > 20:
                f.write(f"- ... and {len(errors) - 20} more errors\n")
            f.write("\n")

        if compressions:
            f.write("### Context Compressions\n\n")
            for c in compressions:
                f.write(f"- Turn {c['turn']}: messages_total={c.get('messages_total', '?')}\n")
            f.write("\n")

    return {
        "slug": slug,
        "task_name": task_name,
        "turns": len(turns),
        "total_input": total_input,
        "total_output": total_output,
        "total_cache_read": total_cache_read,
        "total_cache_create": total_cache_create,
        "cost": total_cost,
        "cache_hit_rate": cache_hit_rate,
        "tool_calls": tool_call_count,
        "errors": len(errors),
        "compressions": len(compressions),
        "models": sorted(models_used),
        "prompt_changes": len(system_prompts) - 1 if system_prompts else 0,
    }


def write_overview(results: list[dict]):
    """Write the cross-task overview document."""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    total_cost = sum(r["cost"] for r in results)
    total_turns = sum(r["turns"] for r in results)
    total_errors = sum(r["errors"] for r in results)
    total_tool_calls = sum(r["tool_calls"] for r in results)

    with open(OUTPUT_DIR / "overview.md", "w") as f:
        f.write("# Inspector Analysis Overview\n\n")
        f.write(f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n")
        f.write(f"## Summary\n\n")
        f.write(f"- **Tasks analyzed:** {len(results)}\n")
        f.write(f"- **Total turns:** {total_turns}\n")
        f.write(f"- **Total tool calls:** {total_tool_calls}\n")
        f.write(f"- **Total errors:** {total_errors}\n")
        f.write(f"- **Total estimated cost:** ${total_cost:.4f}\n\n")

        f.write("## Tasks\n\n")
        f.write("| # | Task | Turns | Tools | Errors | Compressions | Cost | Models |\n")
        f.write("|---|------|-------|-------|--------|-------------|------|--------|\n")
        for i, r in enumerate(results, 1):
            f.write(f"| {i} | {r['task_name'][:40]} | {r['turns']} | {r['tool_calls']} | {r['errors']} | {r['compressions']} | ${r['cost']:.4f} | {', '.join(r['models'])} |\n")
        f.write("\n")

        f.write("## Analysis Artifacts\n\n")
        f.write("For each task, the following files are available:\n\n")
        f.write("| File | Purpose | How to use |\n")
        f.write("|------|---------|------------|\n")
        f.write("| `summary.md` | Key metrics and anomalies | Read FIRST for each task |\n")
        f.write("| `user-messages.md` | All user instructions | Understand task intent |\n")
        f.write("| `turns-compact.jsonl` | Minimal per-turn data | Scan for patterns |\n")
        f.write("| `tool-calls.jsonl` | All tool invocations | Analyze agent behavior |\n")
        f.write("| `errors-and-anomalies.jsonl` | Failures and compressions | Find problems |\n")
        f.write("| `thinking-blocks.jsonl` | Agent reasoning traces | Understand decisions |\n")
        f.write("| `system-prompt-initial.md` | First system prompt | Understand setup |\n")
        f.write("| `system-prompt-diffs.md` | Prompt changes over time | Track drift |\n")
        f.write("| `tools-catalog.md` | Available tools | Understand capabilities |\n")
        f.write("\n")

        f.write("## Reading Order for Analysis\n\n")
        f.write("1. Read `overview.md` (this file) for the big picture\n")
        f.write("2. For each task, read `summary.md` first\n")
        f.write("3. Read `user-messages.md` to understand what was requested\n")
        f.write("4. Scan `turns-compact.jsonl` to trace execution flow\n")
        f.write("5. Check `errors-and-anomalies.jsonl` for failures\n")
        f.write("6. Deep-dive into `tool-calls.jsonl` for specific tool patterns\n")
        f.write("7. Review `thinking-blocks.jsonl` for reasoning quality\n")
        f.write("8. Compare `system-prompt-initial.md` across tasks for setup consistency\n")


def main():
    parser = argparse.ArgumentParser(description="Extract compact analysis data from inspector JSONL files")
    parser.add_argument("file", nargs="?", type=Path, help="Direct path to a .jsonl file")
    parser.add_argument("--task", type=str, help="Process specific task by slug")
    parser.add_argument("--latest", action="store_true", help="Process most recent task only")
    parser.add_argument("--all", action="store_true", default=True, help="Process all tasks (default)")
    args = parser.parse_args()

    # Direct file path takes priority
    if args.file:
        if not args.file.exists():
            print(f"File not found: {args.file}", file=sys.stderr)
            sys.exit(1)
        files = [args.file]
    else:
        if not TASKS_DIR.exists():
            print(f"Tasks directory not found: {TASKS_DIR}", file=sys.stderr)
            sys.exit(1)

        files = sorted(TASKS_DIR.glob("*.jsonl"), key=lambda p: p.stat().st_mtime)
        if not files:
            print("No JSONL files found.", file=sys.stderr)
            sys.exit(1)

        if args.latest:
            files = [files[-1]]
        elif args.task:
            slug_lower = args.task.lower()
            files = [f for f in files if slug_lower in f.stem.lower()]
            if not files:
                print(f"No task matching '{args.task}'", file=sys.stderr)
                sys.exit(1)

    print(f"Processing {len(files)} task file(s)...\n")
    results = []
    for f in files:
        print(f"  → {f.name} ...", end=" ", flush=True)
        try:
            result = process_task(f)
            results.append(result)
            print(f"OK ({result['turns']} turns, {result['tool_calls']} tool calls, {result['errors']} errors)")
        except Exception as e:
            print(f"ERROR: {e}")
            results.append({"slug": f.stem, "task_name": f.stem, "turns": 0, "total_input": 0,
                            "total_output": 0, "total_cache_read": 0, "total_cache_create": 0,
                            "cost": 0, "cache_hit_rate": 0, "tool_calls": 0, "errors": 0,
                            "compressions": 0, "models": [], "prompt_changes": 0})

    write_overview(results)
    print(f"\nDone! Analysis written to: {OUTPUT_DIR}")
    print(f"Start by reading: {OUTPUT_DIR / 'overview.md'}")


if __name__ == "__main__":
    main()
