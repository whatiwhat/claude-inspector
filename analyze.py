#!/usr/bin/env python3
"""
Claude Inspector — Analysis Tool

Reads JSONL files captured by claude_inspector.py and produces analysis reports.

Usage:
    python3 analyze.py --list
    python3 analyze.py --latest --token-summary
    python3 analyze.py TASK_FILE --prompt-diff
    python3 analyze.py TASK_FILE --tools-used
    python3 analyze.py TASK_FILE --prompt-breakdown
    python3 analyze.py TASK_FILE --full-report
"""

import argparse
import difflib
import json
import os
import re
import sys
from pathlib import Path

TASKS_DIR = Path(os.environ.get("INSPECTOR_TASKS_DIR", str(Path.home() / "inspector" / "tasks")))

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def load_turns(path: Path) -> list[dict]:
    turns = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line:
                turns.append(json.loads(line))
    return turns


def find_latest() -> Path | None:
    jsonl_files = sorted(TASKS_DIR.glob("*.jsonl"), key=lambda p: p.stat().st_mtime)
    return jsonl_files[-1] if jsonl_files else None


def find_by_slug(slug: str) -> Path | None:
    """Find a JSONL file whose name contains the given slug (case-insensitive)."""
    slug_lower = slug.lower()
    # Exact match first
    candidates = [f for f in TASKS_DIR.glob("*.jsonl") if slug_lower in f.stem.lower()]
    if not candidates:
        return None
    # Return most recent match
    return sorted(candidates, key=lambda p: p.stat().st_mtime)[-1]


def estimate_tokens(text: str) -> int:
    """Rough token estimate: ~4 chars per token for English."""
    return len(text) // 4 if text else 0


def _section_split(system_prompt: str) -> dict[str, str]:
    """Split a system prompt into logical sections for breakdown analysis."""
    if not system_prompt:
        return {}

    sections: dict[str, str] = {}

    # Extract billing header
    m = re.match(r"(x-anthropic-billing-header:.*?\n)", system_prompt)
    if m:
        sections["billing_header"] = m.group(1)

    # Extract CLAUDE.md content
    m = re.search(
        r"Contents of [^\n]*CLAUDE\.md[^\n]*:\n(.*?)(?=\n# (?:currentDate|Environment)|$)",
        system_prompt,
        re.DOTALL,
    )
    if m:
        sections["claude_md"] = m.group(1).strip()

    # Extract skills list
    m = re.search(
        r"The following skills are available.*?</system-reminder>",
        system_prompt,
        re.DOTALL,
    )
    if m:
        sections["skills"] = m.group(0)

    # Extract currentDate context
    m = re.search(r"# currentDate.*?(?=</system-reminder>|$)", system_prompt, re.DOTALL)
    if m:
        sections["current_date"] = m.group(0)

    # Extract base system instructions (Claude Code identity + tool instructions)
    m = re.search(
        r"You are Claude Code.*?(?=<system-reminder>|# Environment|$)",
        system_prompt,
        re.DOTALL,
    )
    if m:
        sections["base_instructions"] = m.group(0).strip()

    # Extract git context (status, recent commits)
    m = re.search(r"((?:On branch|HEAD detached).*?Recent commits:.*?)(?=```|$)", system_prompt, re.DOTALL)
    if m:
        sections["git_context"] = m.group(1).strip()

    # Extract rules (path-scoped)
    rules = re.findall(
        r"Contents of [^\n]*\.claude/rules/[^\n]*:\n(.*?)(?=</system-reminder>|$)",
        system_prompt,
        re.DOTALL,
    )
    if rules:
        sections["rules"] = "\n---\n".join(r.strip() for r in rules)

    # Anything not captured goes to "other"
    accounted = sum(len(v) for v in sections.values())
    total = len(system_prompt)
    if total - accounted > 100:
        sections["other_unclassified"] = f"({total - accounted} chars not classified)"

    return sections


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def cmd_list(args):
    """List all captured task JSONL files."""
    files = sorted(TASKS_DIR.glob("*.jsonl"), key=lambda p: p.stat().st_mtime)
    if not files:
        print("No task files found in", TASKS_DIR)
        return
    print(f"{'FILE':<60} {'TURNS':>6} {'SIZE':>10}")
    print("-" * 80)
    for f in files:
        turns = sum(1 for _ in open(f))
        size = f.stat().st_size
        size_str = f"{size // 1024}KB" if size > 1024 else f"{size}B"
        print(f"{f.name:<60} {turns:>6} {size_str:>10}")


def cmd_token_summary(args, turns: list[dict]):
    """Show token usage per turn as a table."""
    print(f"{'TURN':>5} {'MODEL':<25} {'INPUT':>8} {'OUTPUT':>8} {'CACHE_R':>8} {'CACHE_C':>8} {'STOP':<12} {'TIME'}")
    print("-" * 110)
    total_in = total_out = total_cr = total_cc = 0
    for t in turns:
        u = t.get("usage", {})
        inp = u.get("input_tokens", 0)
        out = u.get("output_tokens", 0)
        cr = u.get("cache_read_input_tokens", 0)
        cc = u.get("cache_creation_input_tokens", 0)
        total_in += inp
        total_out += out
        total_cr += cr
        total_cc += cc
        model = t.get("model", "?")[:25]
        stop = t.get("stop_reason", "")[:12]
        ts = t.get("timestamp_local", "")
        print(f"{t['turn']:>5} {model:<25} {inp:>8} {out:>8} {cr:>8} {cc:>8} {stop:<12} {ts}")
    print("-" * 110)
    print(f"{'TOTAL':>5} {'':<25} {total_in:>8} {total_out:>8} {total_cr:>8} {total_cc:>8}")
    # Cost estimate (rough: $15/M input, $75/M output for Opus)
    cost_in = (total_in + total_cr + total_cc) * 15 / 1_000_000
    cost_out = total_out * 75 / 1_000_000
    print(f"\nEstimated cost (Opus pricing): ~${cost_in + cost_out:.4f} (in: ${cost_in:.4f}, out: ${cost_out:.4f})")


def cmd_tools_used(args, turns: list[dict]):
    """List all tool calls across turns."""
    print(f"{'TURN':>5} {'TOOL':<35} {'INPUT PREVIEW'}")
    print("-" * 100)
    tool_counts: dict[str, int] = {}
    for t in turns:
        for block in t.get("assistant_content", []):
            if block.get("type") == "tool_use":
                name = block.get("name", "?")
                inp = block.get("input", {})
                tool_counts[name] = tool_counts.get(name, 0) + 1
                # Show a useful preview of the input
                if isinstance(inp, dict):
                    preview_parts = []
                    for k, v in inp.items():
                        vs = str(v)
                        if len(vs) > 60:
                            vs = vs[:57] + "..."
                        preview_parts.append(f"{k}={vs}")
                    preview = ", ".join(preview_parts)
                else:
                    preview = str(inp)
                if len(preview) > 80:
                    preview = preview[:77] + "..."
                print(f"{t['turn']:>5} {name:<35} {preview}")
    print()
    print("Tool usage summary:")
    for name, count in sorted(tool_counts.items(), key=lambda x: -x[1]):
        print(f"  {name:<35} {count:>4}x")


def cmd_prompt_diff(args, turns: list[dict]):
    """Show how the system prompt changed between turns."""
    prev_prompt = None
    prev_turn = 0
    for t in turns:
        prompt = t.get("system_prompt")
        if prompt is None:
            continue
        if prev_prompt is None:
            print(f"=== Turn {t['turn']}: Initial system prompt ({len(prompt)} chars, ~{estimate_tokens(prompt)} tokens) ===\n")
            if args.verbose:
                print(prompt)
            else:
                lines = prompt.splitlines()
                print(f"  ({len(lines)} lines — use --verbose to see full text)")
            prev_prompt = prompt
            prev_turn = t["turn"]
            continue

        if prompt == prev_prompt:
            continue

        # Show diff
        print(f"\n=== Turn {t['turn']}: System prompt CHANGED (was turn {prev_turn}) ===")
        print(f"  Previous: {len(prev_prompt)} chars, ~{estimate_tokens(prev_prompt)} tokens")
        print(f"  Current:  {len(prompt)} chars, ~{estimate_tokens(prompt)} tokens")
        print(f"  Delta:    {len(prompt) - len(prev_prompt):+d} chars\n")

        prev_lines = prev_prompt.splitlines(keepends=True)
        curr_lines = prompt.splitlines(keepends=True)
        diff = difflib.unified_diff(
            prev_lines,
            curr_lines,
            fromfile=f"turn-{prev_turn}",
            tofile=f"turn-{t['turn']}",
            n=2,
        )
        diff_text = "".join(diff)
        if diff_text:
            # Show limited diff unless verbose
            diff_lines = diff_text.splitlines()
            if not args.verbose and len(diff_lines) > 60:
                for line in diff_lines[:30]:
                    print(line)
                print(f"  ... ({len(diff_lines) - 40} diff lines omitted, use --verbose) ...")
                for line in diff_lines[-10:]:
                    print(line)
            else:
                print(diff_text)

        prev_prompt = prompt
        prev_turn = t["turn"]


def cmd_prompt_breakdown(args, turns: list[dict]):
    """Break the system prompt into sections and show their sizes."""
    # Use the first turn that has a system prompt
    prompt = None
    turn_num = 0
    for t in turns:
        if t.get("system_prompt"):
            prompt = t["system_prompt"]
            turn_num = t["turn"]
            break

    if not prompt:
        print("No system prompt found in any turn.")
        return

    print(f"System prompt breakdown (Turn {turn_num}, {len(prompt)} chars, ~{estimate_tokens(prompt)} tokens):\n")

    sections = _section_split(prompt)
    total_chars = len(prompt)

    print(f"{'SECTION':<30} {'CHARS':>8} {'~TOKENS':>8} {'%':>6}")
    print("-" * 56)
    classified = 0
    for name, content in sorted(sections.items(), key=lambda x: -len(x[1])):
        chars = len(content)
        tokens = estimate_tokens(content)
        pct = chars / total_chars * 100 if total_chars else 0
        classified += chars
        print(f"{name:<30} {chars:>8} {tokens:>8} {pct:>5.1f}%")

    print("-" * 56)
    print(f"{'TOTAL':<30} {total_chars:>8} {estimate_tokens(prompt):>8} 100.0%")

    # Tool definitions size
    tools = None
    for t in turns:
        if t.get("tools"):
            tools = t["tools"]
            break
    if tools:
        tools_json = json.dumps(tools)
        print(f"\nTool definitions: {len(tools)} tools, {len(tools_json)} chars, ~{estimate_tokens(tools_json)} tokens")
        print("(Tool definitions are sent in every API call but are NOT part of the system prompt)")

    if args.verbose:
        print("\n--- Section contents ---\n")
        for name, content in sections.items():
            if name == "other_unclassified":
                continue
            print(f"\n### {name} ({len(content)} chars)")
            print(content[:2000])
            if len(content) > 2000:
                print(f"... ({len(content) - 2000} more chars)")



def cmd_dump_prompts(args, turns: list[dict]):
    """Verbose dump of every turn: full system prompt, user messages, assistant response, tool calls."""
    for t in turns:
        usage = t.get("usage", {})
        inp = usage.get("input_tokens", 0)
        out = usage.get("output_tokens", 0)
        cr = usage.get("cache_read_input_tokens", 0)
        cc = usage.get("cache_creation_input_tokens", 0)
        stop = t.get("stop_reason", "")
        model = t.get("model", "?")

        print("=" * 100)
        print(f"TURN {t['turn']}  |  {t.get('timestamp_local', '?')}  |  {model}")
        print(f"Tokens: input={inp}  output={out}  cache_read={cr}  cache_create={cc}  stop={stop}")
        if t.get("context_compressed"):
            print("*** CONTEXT WAS COMPRESSED ***")
        print(f"Messages in request: {t.get('messages_total', '?')} total, new from index {t.get('messages_new_start', '?')}")
        print("=" * 100)

        # System prompt — always show full
        system = t.get("system_prompt")
        if system:
            print(f"\n{'─' * 40} SYSTEM PROMPT ({len(system)} chars) {'─' * 40}\n")
            print(system)

        # Tool definitions
        tools = t.get("tools", [])
        if tools:
            print(f"\n{'─' * 40} TOOLS ({len(tools)} defined) {'─' * 40}\n")
            for tool in tools:
                name = tool.get("name", tool.get("type", "?"))
                desc = tool.get("description", "")
                schema = tool.get("input_schema", {})
                print(f"  {name}")
                if desc:
                    # Show first 2 lines of description
                    desc_lines = desc.strip().splitlines()
                    for dl in desc_lines[:2]:
                        print(f"    {dl}")
                    if len(desc_lines) > 2:
                        print(f"    ... ({len(desc_lines) - 2} more lines)")
                if schema and schema.get("properties"):
                    props = list(schema["properties"].keys())
                    required = schema.get("required", [])
                    print(f"    params: {', '.join(props)}  required: {', '.join(required)}")
                print()

        # New messages (user + assistant from previous turns if visible)
        new_msgs = t.get("new_messages", [])
        if new_msgs:
            print(f"\n{'─' * 40} NEW MESSAGES ({len(new_msgs)}) {'─' * 40}\n")
            for i, msg in enumerate(new_msgs):
                role = msg.get("role", "?")
                content = msg.get("content", "")
                print(f"  [{role}]")
                if isinstance(content, str):
                    print(f"  {content}\n")
                elif isinstance(content, list):
                    for block in content:
                        if isinstance(block, dict):
                            btype = block.get("type", "?")
                            if btype == "text":
                                text = block.get("text", "")
                                print(f"  {text}\n")
                            elif btype == "tool_use":
                                print(f"  [tool_use] {block.get('name', '?')}")
                                inp_str = json.dumps(block.get("input", {}), indent=2)
                                for line in inp_str.splitlines():
                                    print(f"    {line}")
                                print()
                            elif btype == "tool_result":
                                tool_id = block.get("tool_use_id", "?")
                                is_err = block.get("is_error", False)
                                inner = block.get("content", "")
                                if isinstance(inner, list):
                                    inner = "\n".join(
                                        b.get("text", "")
                                        for b in inner
                                        if isinstance(b, dict) and b.get("type") == "text"
                                    )
                                label = "tool_error" if is_err else "tool_result"
                                print(f"  [{label}] id={tool_id}")
                                print(f"  {inner}\n")
                            elif btype == "thinking":
                                thinking = block.get("thinking", "")
                                print(f"  [thinking] {thinking[:200]}{'...' if len(thinking) > 200 else ''}\n")

        # Assistant response
        assistant_content = t.get("assistant_content", [])
        if assistant_content:
            print(f"\n{'─' * 40} ASSISTANT RESPONSE {'─' * 40}\n")
            for block in assistant_content:
                btype = block.get("type", "?")
                if btype == "text":
                    print(block.get("text", ""))
                elif btype == "tool_use":
                    name = block.get("name", "?")
                    inp = block.get("input", {})
                    print(f"\n  >> Tool call: {name}")
                    inp_str = json.dumps(inp, indent=2)
                    for line in inp_str.splitlines():
                        print(f"     {line}")
                elif btype == "thinking":
                    thinking = block.get("thinking", "")
                    print(f"\n  [thinking] {thinking}")

        print("\n")


def cmd_full_report(args, turns: list[dict]):
    """Print a combined summary of all analysis."""
    print("=" * 80)
    print("FULL REPORT")
    print(f"File: {args.file.name}")
    print(f"Turns: {len(turns)}")
    print("=" * 80)

    print("\n## TOKEN SUMMARY\n")
    cmd_token_summary(args, turns)

    print("\n\n## TOOLS USED\n")
    cmd_tools_used(args, turns)

    print("\n\n## SYSTEM PROMPT BREAKDOWN\n")
    cmd_prompt_breakdown(args, turns)

    print("\n\n## SYSTEM PROMPT CHANGES\n")
    cmd_prompt_diff(args, turns)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main():
    parser = argparse.ArgumentParser(
        description="Analyze Claude API traffic captured by claude_inspector.py"
    )
    parser.add_argument("file", nargs="?", type=Path, help="Path to a task .jsonl file")
    parser.add_argument("--latest", action="store_true", help="Use the most recently modified JSONL file")
    parser.add_argument("--task", type=str, help="Find task file by title slug (e.g. 'commit-everything')")
    parser.add_argument("--verbose", "-v", action="store_true", help="Show full content instead of summaries")

    cmds = parser.add_argument_group("commands")
    cmds.add_argument("--list", action="store_true", help="List all captured task files")
    cmds.add_argument("--token-summary", action="store_true", help="Token usage per turn")
    cmds.add_argument("--tools-used", action="store_true", help="List all tool calls")
    cmds.add_argument("--prompt-diff", action="store_true", help="Show system prompt changes across turns")
    cmds.add_argument("--prompt-breakdown", action="store_true", help="Break system prompt into sections with sizes")
    cmds.add_argument("--dump-prompts", action="store_true", help="Full verbose dump of every turn: system prompt, messages, tools, response")
    cmds.add_argument("--full-report", action="store_true", help="Run all analysis commands")

    args = parser.parse_args()

    if args.list:
        cmd_list(args)
        return

    # Resolve file
    if args.task:
        args.file = find_by_slug(args.task)
        if not args.file:
            print(f"No task file matching '{args.task}' found in {TASKS_DIR}", file=sys.stderr)
            sys.exit(1)
        print(f"Using: {args.file.name}\n")
    elif args.latest:
        args.file = find_latest()
        if not args.file:
            print("No JSONL files found in", TASKS_DIR, file=sys.stderr)
            sys.exit(1)
        print(f"Using: {args.file.name}\n")
    elif args.file is None:
        # No file and no --list — show help
        parser.print_help()
        return

    if not args.file.exists():
        print(f"File not found: {args.file}", file=sys.stderr)
        sys.exit(1)

    turns = load_turns(args.file)
    if not turns:
        print("No turns found in file.")
        return

    # Default to full-report if no command specified
    ran = False
    if args.token_summary:
        cmd_token_summary(args, turns)
        ran = True
    if args.tools_used:
        cmd_tools_used(args, turns)
        ran = True
    if args.prompt_diff:
        cmd_prompt_diff(args, turns)
        ran = True
    if args.prompt_breakdown:
        cmd_prompt_breakdown(args, turns)
        ran = True
    if args.dump_prompts:
        cmd_dump_prompts(args, turns)
        ran = True
    if args.full_report:
        cmd_full_report(args, turns)
        ran = True

    if not ran:
        cmd_full_report(args, turns)


if __name__ == "__main__":
    main()
