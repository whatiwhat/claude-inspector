# Claude Inspector

Intercepts Claude Code API traffic via mitmproxy and captures every request/response into JSONL files. Gives you full visibility into system prompts, tool definitions, message history, token usage, and assistant responses — data not available in Claude's own session exports.

## Requirements

- Python 3.10+
- [mitmproxy](https://mitmproxy.org/)
- [Claude CLI](https://docs.anthropic.com/en/docs/claude-code)

## Install

### macOS

```bash
brew install mitmproxy
git clone https://github.com/whatiwhat/claude-inspector.git
cd claude-inspector
```

### Linux

```bash
pip install mitmproxy   # or: pipx install mitmproxy
git clone https://github.com/whatiwhat/claude-inspector.git
cd claude-inspector
```

### Generate the mitmproxy CA certificate

Run mitmproxy once to generate its CA certificate (needed for HTTPS interception):

```bash
mitmweb --listen-port 9147 --web-port 9148
# Wait 2 seconds, then Ctrl+C
# Certificate is now at ~/.mitmproxy/mitmproxy-ca-cert.pem
```

This only needs to be done once. The certificate is stored in `~/.mitmproxy/`.

## Quick Start

```bash
# 1. Start the proxy
make start

# 2. Launch Claude through the proxy
make claude

# 3. Use Claude normally. Tag tasks to segment captures:
#    Type: #task: fix login bug
#    Later: #task: end

# 4. Analyze the captured session
make report
```

## How It Works

```
Claude CLI ──► mitmproxy (:9147) ──► api.anthropic.com
                  │
                  ▼
           claude_inspector.py
                  │
                  ▼
         ~/inspector/tasks/*.jsonl
                  │
          ┌───────┼───────────┐
          ▼       ▼           ▼
      analyze.py  viewer.html  extract_for_analysis.py
      (CLI)       (browser)    (LLM-ready artifacts)
```

The proxy does not modify any traffic. Claude sees the same requests and responses as without the proxy.

## Task Boundaries

Tag conversations in Claude to segment captures into separate JSONL files:

| You type in Claude | Captured to |
|--------------------|-------------|
| `#task: fix login bug` | `2025-02-23_fix-login-bug.jsonl` |
| `#task: "short name" long description...` | `2025-02-23_short-name.jsonl` |
| `#task: end` | Closes current task |

Without a `#task:` marker, all traffic goes to `_default.jsonl`.

## What Gets Captured

Each API turn is one JSONL line containing:

| Field | Description |
|-------|-------------|
| `system_prompt` | Full untruncated system prompt |
| `tools` | All tool definitions with complete schemas |
| `new_messages` | Deduplicated messages (only new ones per turn) |
| `assistant_content` | Text, tool calls, thinking blocks |
| `usage` | `input_tokens`, `output_tokens`, `cache_read_input_tokens`, `cache_creation_input_tokens` |
| `model` | Model used for this turn |
| `stop_reason` | `end_turn`, `tool_use`, `max_tokens` |
| `request_headers` | HTTP headers including `x-*` and `anthropic-version` |
| `context_compressed` | Whether context was compacted before this turn |

## Commands

### Proxy

| Command | Description |
|---------|-------------|
| `make start` | Start mitmweb proxy on :9147 (web UI on :9148) |
| `make stop` | Stop mitmweb |
| `make restart` | Restart mitmweb (reloads addon code) |
| `make claude` | Launch Claude CLI through the proxy |

### Analysis (CLI)

All commands default to the latest task file.

| Command | Description |
|---------|-------------|
| `make list` | List all captured JSONL files with turn counts and sizes |
| `make report` | Full report: tokens + tools + prompt breakdown + prompt diff |
| `make tokens` | Token usage per turn (input, output, cache read/create, cost) |
| `make tools` | All tool calls with input previews |
| `make prompt-diff` | System prompt changes between turns |
| `make prompt-diff-verbose` | Full unified diff of prompt changes |
| `make prompt-breakdown` | System prompt section sizes (CLAUDE.md, rules, skills, etc.) |
| `make prompt-breakdown-verbose` | Sections with content preview |
| `make dump-latest` | Full dump of every turn: prompts, messages, responses |

Target a specific task:

```bash
make TASK=fix-login-bug dump                                        # by slug
make FILE=~/inspector/tasks/2025-02-23_fix-login-bug.jsonl analyze-file   # by path
```

### Browser Viewer

| Command | Description |
|---------|-------------|
| `make view` | Open `viewer.html` directly (drag-and-drop any JSONL file) |
| `make serve` | HTTP server at `localhost:7676` with SSE live streaming |

### Deep Analysis (LLM-ready extraction)

Extract compact analysis artifacts from raw JSONL for feeding into an LLM:

```bash
make extract                      # all tasks
make extract-latest               # latest task only
make TASK=slug extract-task       # by slug
make FILE=path/to.jsonl extract-file  # by file path
```

This produces per-task analysis directories under `~/inspector/tasks/_analysis/`:

```
_analysis/
├── overview.md                    # Cross-task metrics summary
└── {task-slug}/
    ├── summary.md                 # Metrics, cost, error count, tool usage
    ├── user-messages.md           # All user instructions (no tool results)
    ├── turns-compact.jsonl        # 1 line/turn: tokens, tools, previews
    ├── tool-calls.jsonl           # Every tool_use with truncated inputs
    ├── errors-and-anomalies.jsonl # Failures, context compressions
    ├── thinking-blocks.jsonl      # Agent reasoning traces
    ├── system-prompt-initial.md   # Full first system prompt
    ├── system-prompt-diffs.md     # Unified diffs of prompt changes
    └── tools-catalog.md           # Available tool definitions
```

An analysis prompt for LLM-driven session review is in `prompts/analyze-and-improve.md`. It walks through 4 phases: understand the setup, analyze each task, find cross-task patterns, and generate specific improvement recommendations.

## Configuration

| Setting | Default | Override |
|---------|---------|----------|
| Proxy port | `9147` | Edit `PROXY_PORT` in Makefile |
| Web UI port | `9148` | Edit `WEB_PORT` in Makefile |
| Viewer server port | `7676` | Edit `PORT` in `serve.py` |
| Tasks directory | `~/inspector/tasks/` | Set `INSPECTOR_TASKS_DIR` env var |

## Troubleshooting

### SSL certificate errors

```
Error: unable to verify the first certificate
```

The mitmproxy CA certificate is missing or not found. Check that `~/.mitmproxy/mitmproxy-ca-cert.pem` exists. If not, run `mitmweb` once to generate it (see Install section).

### Port already in use

```
Address already in use
```

Another process is using port 9147. Either stop it or change `PROXY_PORT` in the Makefile.

```bash
# Find what's using the port
# Linux:
ss -tlnp | grep 9147
# macOS:
lsof -i :9147
```

### mitmweb not found

Ensure mitmproxy is installed and on your PATH:

```bash
which mitmweb    # should print a path
```

If you installed it in a virtualenv, activate it first, or set `MITMWEB` in the Makefile to the full path.

### No data captured

Check that Claude is actually routing through the proxy. The `make claude` command sets `HTTPS_PROXY` automatically. If running Claude manually, export the env vars:

```bash
export HTTPS_PROXY=http://127.0.0.1:9147
export NODE_EXTRA_CA_CERTS=~/.mitmproxy/mitmproxy-ca-cert.pem
claude
```

## File Structure

```
inspector/
├── claude_inspector.py       # mitmproxy addon — captures traffic to JSONL
├── analyze.py                # CLI analysis tool (reports, diffs, dumps)
├── extract_for_analysis.py   # Pre-processes JSONL into LLM-readable artifacts
├── serve.py                  # HTTP server with SSE for browser viewer
├── viewer.html               # Browser UI for viewing JSONL (drag-and-drop)
├── Makefile                  # All convenience commands
└── prompts/
    └── analyze-and-improve.md  # LLM prompt for deep session analysis
```

## License

MIT
