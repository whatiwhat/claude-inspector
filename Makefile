SHELL := /bin/bash
PYTHON := python3
MITMWEB := $(shell command -v mitmweb 2>/dev/null || echo mitmweb)
ADDON := $(CURDIR)/claude_inspector.py
ANALYZE := $(CURDIR)/analyze.py
EXTRACT := $(CURDIR)/extract_for_analysis.py
VIEWER := $(CURDIR)/viewer.html
TASKS_DIR := $(HOME)/inspector/tasks
PROXY_PORT := 9147
WEB_PORT := 9148

.PHONY: help start stop claude list analyze tokens tools prompt-diff prompt-breakdown report clean view serve

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | sort | awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m%-20s\033[0m %s\n", $$1, $$2}'

# ---------------------------------------------------------------------------
# Proxy management
# ---------------------------------------------------------------------------

start: ## Start mitmweb proxy with inspector addon
	@if command -v ss >/dev/null 2>&1; then \
		ss -tlnp 2>/dev/null | grep -q ':$(PROXY_PORT)' && running=1 || running=0; \
	else \
		lsof -i :$(PROXY_PORT) -sTCP:LISTEN >/dev/null 2>&1 && running=1 || running=0; \
	fi; \
	if [ "$$running" = "1" ]; then \
		echo "Proxy already running on port $(PROXY_PORT)"; \
	else \
		$(MITMWEB) -s $(ADDON) --listen-port $(PROXY_PORT) --web-port $(WEB_PORT) & \
		sleep 2; \
		echo "mitmweb started — proxy :$(PROXY_PORT), web UI :$(WEB_PORT)"; \
	fi

stop: ## Stop mitmweb proxy
	@pkill -f mitmweb && echo "mitmweb stopped" || echo "mitmweb not running"

restart: stop ## Restart mitmweb proxy
	@sleep 1
	@$(MAKE) start

claude: ## Launch claude CLI through the proxy
	HTTPS_PROXY=http://127.0.0.1:$(PROXY_PORT) \
	NODE_EXTRA_CA_CERTS=~/.mitmproxy/mitmproxy-ca-cert.pem \
	claude --dangerously-skip-permissions

# ---------------------------------------------------------------------------
# Analysis commands (default: --latest)
# ---------------------------------------------------------------------------

list: ## List all captured task JSONL files
	@$(PYTHON) $(ANALYZE) --list

analyze: ## Full report on the latest task (alias for report)
	@$(PYTHON) $(ANALYZE) --latest --full-report

report: ## Full report on the latest task
	@$(PYTHON) $(ANALYZE) --latest --full-report

tokens: ## Token usage summary for the latest task
	@$(PYTHON) $(ANALYZE) --latest --token-summary

tools: ## Tool calls for the latest task
	@$(PYTHON) $(ANALYZE) --latest --tools-used

prompt-diff: ## System prompt changes across turns (latest task)
	@$(PYTHON) $(ANALYZE) --latest --prompt-diff

prompt-diff-verbose: ## System prompt changes with full diff (latest task)
	@$(PYTHON) $(ANALYZE) --latest --prompt-diff --verbose

prompt-breakdown: ## System prompt section sizes (latest task)
	@$(PYTHON) $(ANALYZE) --latest --prompt-breakdown

prompt-breakdown-verbose: ## System prompt sections with content (latest task)
	@$(PYTHON) $(ANALYZE) --latest --prompt-breakdown --verbose

# ---------------------------------------------------------------------------
# Dump all prompts for a task: make TASK=commit-everything dump
# ---------------------------------------------------------------------------

dump: ## Verbose dump of all prompts for a task (TASK=slug)
	@if [ -z "$(TASK)" ]; then \
		echo "Usage: make TASK=commit-everything dump"; \
		echo ""; \
		echo "Available tasks:"; \
		$(PYTHON) $(ANALYZE) --list; \
	else \
		$(PYTHON) $(ANALYZE) --task $(TASK) --dump-prompts; \
	fi

dump-latest: ## Verbose dump of all prompts for the latest task
	@$(PYTHON) $(ANALYZE) --latest --dump-prompts

# ---------------------------------------------------------------------------
# Target a specific file: make FILE=path/to/task.jsonl analyze-file
# ---------------------------------------------------------------------------

analyze-file: ## Full report on a specific file (FILE=path/to/task.jsonl)
	@$(PYTHON) $(ANALYZE) $(FILE) --full-report

tokens-file: ## Token summary for a specific file
	@$(PYTHON) $(ANALYZE) $(FILE) --token-summary

# ---------------------------------------------------------------------------
# Browser viewer
# ---------------------------------------------------------------------------

view: ## Open the browser viewer (drag-and-drop JSONL files)
	@echo "Opening viewer in browser..."
	@xdg-open $(VIEWER) 2>/dev/null || open $(VIEWER) 2>/dev/null || echo "Open $(VIEWER) in your browser"

serve: ## Serve viewer + tasks dir on localhost:7676 (with live streaming)
	@$(PYTHON) $(CURDIR)/serve.py

# ---------------------------------------------------------------------------
# Deep analysis (extract + LLM-ready artifacts)
# ---------------------------------------------------------------------------

extract: ## Extract compact analysis artifacts from all JSONL files
	@$(PYTHON) $(EXTRACT) --all

extract-latest: ## Extract analysis for the latest task only
	@$(PYTHON) $(EXTRACT) --latest

extract-task: ## Extract analysis for a specific task (TASK=slug)
	@$(PYTHON) $(EXTRACT) --task $(TASK)

extract-file: ## Extract analysis for a specific JSONL file (FILE=path/to/file.jsonl)
	@if [ -z "$(FILE)" ]; then \
		echo "Usage: make FILE=path/to/task.jsonl extract-file"; \
		echo ""; \
		echo "Available tasks:"; \
		$(PYTHON) $(ANALYZE) --list; \
	else \
		$(PYTHON) $(EXTRACT) $(FILE); \
	fi

# ---------------------------------------------------------------------------
# Maintenance
# ---------------------------------------------------------------------------

clean: ## Remove all captured task files (asks for confirmation)
	@echo "This will delete all files in $(TASKS_DIR)"
	@read -p "Are you sure? [y/N] " confirm && [ "$$confirm" = "y" ] && rm -rf $(TASKS_DIR)/* && echo "Cleaned." || echo "Cancelled."
