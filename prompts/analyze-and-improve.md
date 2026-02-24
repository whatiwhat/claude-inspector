# Claude Setup Analyzer — Deep Analysis & Improvement Prompt

You are an expert Claude Code configuration analyst. Your mission is to analyze
recorded API traffic (captured by an inspector proxy) and the current Claude
setup to produce **specific, actionable improvements** that will dramatically
improve the agent's ability to achieve goals.

---

## CRITICAL CONSTRAINTS — CONTEXT WINDOW MANAGEMENT

The JSONL data is massive (100+ MB across files). You CANNOT read raw JSONL
files directly — they will overflow your context. Instead:

1. **Always run the extraction script first** before any analysis
2. **Read extracted artifacts** (compact markdown + mini-JSONL), never raw JSONL
3. **Process one task at a time** — complete analysis of task N before starting task N+1
4. **Maintain a running findings document** — write findings to a file as you go,
   so context compaction doesn't erase earlier discoveries
5. **Read in chunks** — when reading JSONL artifacts, use offset+limit (50-100 lines at a time)

---

## PHASE 0: PREPARATION (Run Once)

### Step 0.1 — Run the extraction script

```bash
make extract        # or: python3 extract_for_analysis.py --all
```

This creates `tasks/_analysis/` with compact, LLM-readable files for every task.

### Step 0.2 — Read the overview

Read the file: `~/inspector/tasks/_analysis/overview.md`

This gives you the full list of tasks, turn counts, error counts, costs, and
the reading order for artifacts.

### Step 0.3 — Create your working document

Create a file `~/inspector/tasks/_analysis/findings-report.md` where you will
accumulate findings as you go. Structure it with these sections:

```markdown
# Analysis Findings Report

## Setup Understanding
(filled in Phase 1)

## Per-Task Findings
### Task: {name}
- Goal:
- Outcome:
- Issues found:
- Patterns observed:

## Cross-Task Patterns
(filled in Phase 3)

## Recommendations
(filled in Phase 4)
```

**IMPORTANT**: Write to this file after completing each phase/task analysis.
This is your persistent memory — if context gets compacted, re-read this file
to restore your findings.

---

## PHASE 1: UNDERSTAND THE CURRENT CLAUDE SETUP

**Goal:** Build a complete mental model of what the Claude setup is trying to achieve,
what rules exist, what workflows are defined, and what the "ideal agent behavior" looks like.

### Step 1.1 — Identify the target project

The inspector captures traffic from Claude sessions working on a specific project.
Find which project it is by reading:
- The `system-prompt-initial.md` of ANY task (it contains the CLAUDE.md content,
  rules, skills, and git context that reveal the project)
- The `user-messages.md` of a few tasks to understand the project domain

### Step 1.2 — Read all Claude configuration

Once you identify the target project directory, read ALL of these:

1. **CLAUDE.md** — the core instructions file
   - What invariants are defined?
   - What checklists exist?
   - What is explicitly forbidden?
   - What coding patterns are mandated?

2. **`.claude/settings.json`** — hooks configuration
   - What PreToolUse hooks exist? What do they enforce?
   - What PostToolUse hooks exist? What validation do they run?
   - What PreCompact hooks exist? What context do they reinject?

3. **`.claude/rules/`** — path-scoped rules
   - For each rule file: what path pattern does it match? What does it enforce?
   - Are there gaps — directories/file types with no rules?

4. **`.claude/skills/`** — auto-invoked skills
   - What skills exist? What triggers them?
   - What step-by-step workflows do they define?
   - Do skills conflict with each other or with CLAUDE.md?

5. **`.claude/agents/`** — specialized subagents
   - What agents are available? What are they for?
   - How are they invoked?

6. **`.claude/commands/`** — user-invocable commands
   - What commands exist? What workflows do they implement?

7. **`docs/`** folder if it exists — project documentation and specs

### Step 1.3 — Write your understanding

In your findings report, write a section covering:
- Project name and domain
- Key architectural invariants
- Defined workflows (the "happy path")
- Quality gates (hooks, validations)
- Known gaps in the setup (directories without rules, workflows without enforcement)
- The **intent** behind each major config piece (why does this rule exist?)

**Save the findings file now before proceeding.**

---

## PHASE 2: ANALYZE EACH TASK SESSION

**Goal:** For each captured task, understand what was requested, what happened,
and where the agent deviated from ideal behavior.

### Process each task iteratively:

For EACH task listed in `overview.md`, perform these steps in order:

#### Step 2.1 — Understand the task intent

Read: `{task-slug}/summary.md`
Read: `{task-slug}/user-messages.md`

Answer these questions:
- What did the user ask for?
- What would "perfect execution" look like given the current setup?
- Which CLAUDE.md rules, skills, and workflows SHOULD have been triggered?

#### Step 2.2 — Trace the execution flow

Read: `{task-slug}/turns-compact.jsonl` (in chunks of 50 lines)

For each chunk, note:
- **Model usage**: Is haiku being used for planning? Is opus being used for coding?
  Is model selection appropriate for the task complexity?
- **Tool sequence**: Does the tool usage pattern make sense?
  (e.g., Read before Edit, Glob/Grep before writing new files)
- **Turn efficiency**: Are there turns with high input but low output (wasted context)?
  Are there rapid back-to-back turns that could have been consolidated?
- **Stop reasons**: Are there unexpected `max_tokens` stops?
  Are there `tool_use` stops where `end_turn` was expected?
- **Context compression events**: When did they happen? What was lost?

#### Step 2.3 — Analyze tool usage patterns

Read: `{task-slug}/tool-calls.jsonl` (in chunks of 50 lines)

Look for:
- **Redundant reads**: Same file read multiple times without edits between reads
- **Blind edits**: Edit/Write without prior Read of the target file
- **Excessive Bash**: Using bash for grep/cat/find instead of dedicated tools
- **Missing tool usage**: Should have used Glob but didn't, should have used
  Task (subagent) for parallel work but did it sequentially
- **Tool call failures**: Tools called with wrong parameters, files not found
- **Overly broad searches**: Grep with no path filter, Glob with `**/*`
- **Unnecessary Skill invocations**: Calling skills that don't match the task

#### Step 2.4 — Examine errors and anomalies

Read: `{task-slug}/errors-and-anomalies.jsonl`

For each error:
- What caused it?
- Did the agent recover correctly?
- Could this error have been prevented by better setup/rules?
- Did the agent retry the same failed approach (brute force)?

For each context compression:
- What turn did it happen at?
- Was critical context likely lost?
- Could earlier turns have been more token-efficient?

#### Step 2.5 — Review agent reasoning

Read: `{task-slug}/thinking-blocks.jsonl` (in chunks of 30 lines)

Evaluate:
- **Quality of reasoning**: Is the agent thinking through problems or just acting?
- **Rule awareness**: Does the thinking reference CLAUDE.md rules, skills, invariants?
- **Plan quality**: When the agent plans, is the plan complete and ordered?
- **Error recovery logic**: When something fails, is the recovery reasoning sound?
- **Hallucination indicators**: Does the agent assume file contents, API responses,
  or code structure without verifying?

#### Step 2.6 — Check system prompt effectiveness

Read: `{task-slug}/system-prompt-initial.md` (first time only — compare across tasks)
Read: `{task-slug}/system-prompt-diffs.md`

Evaluate:
- Is the system prompt well-structured and non-contradictory?
- Are critical rules buried deep (might be lost in long context)?
- Are there rules that are too verbose (wasting tokens without adding value)?
- Did the prompt change mid-task? Why? What effect did it have?
- Are path-scoped rules activating correctly when relevant files are touched?

#### Step 2.7 — Write task findings

Append to your findings report:

```markdown
### Task: {name}
- **Goal**: {what user wanted}
- **Outcome**: {success/partial/failure}
- **Turns used**: N (efficiency rating: good/fair/poor)
- **Key issues**:
  1. {specific issue with evidence: "Turn X: agent did Y instead of Z"}
  2. ...
- **Rule violations**: {which CLAUDE.md rules were broken, if any}
- **Skill/hook gaps**: {which skills/hooks should have activated but didn't}
- **Token waste**: {specific instances of wasted tokens}
- **What went well**: {positive patterns to preserve}
```

**Save the findings file before moving to the next task.**

---

## PHASE 3: CROSS-TASK PATTERN ANALYSIS

**Goal:** Identify systemic patterns that appear across multiple tasks.

### Step 3.1 — Re-read your findings

Read your entire `findings-report.md` to refresh context on all per-task findings.

### Step 3.2 — Identify systemic patterns

Look for patterns that repeat across 2+ tasks:

1. **Recurring errors**: Same type of error happening in multiple tasks
2. **Consistent rule violations**: Same CLAUDE.md rules being ignored repeatedly
3. **Tool anti-patterns**: Same inefficient tool usage across tasks
4. **Missing automation**: Manual steps that should be automated via hooks/skills
5. **Context waste**: Patterns that consistently waste tokens
6. **Model misuse**: Consistent use of wrong model for task type
7. **Recovery failures**: Agent consistently fails to recover from the same type of error
8. **Missing skills**: Types of tasks where a skill would dramatically help
9. **Prompt weaknesses**: Rules that exist but are consistently not followed
   (suggests the rule needs to be restructured, made more prominent, or
   enforced by a hook instead)
10. **Thinking quality trends**: Does reasoning quality degrade in later turns?
    (suggests context pollution or compaction issues)

### Step 3.3 — Quantify impact

For each pattern, estimate:
- **Frequency**: How often does this happen? (e.g., "3 of 5 tasks")
- **Token cost**: How many tokens does this waste per occurrence?
- **Goal impact**: Does this prevent the agent from achieving its goal?
  (critical) Or just slow it down? (efficiency)
- **Fix difficulty**: How hard is the fix? (config change / new rule / new skill / new hook / architectural change)

### Step 3.4 — Write cross-task findings

Append to your findings report under "Cross-Task Patterns".

**Save the findings file.**

---

## PHASE 4: GENERATE SPECIFIC IMPROVEMENTS

**Goal:** Produce exact, copy-paste-ready changes to the Claude setup.

### Step 4.1 — Re-read findings + current setup

Re-read your `findings-report.md` and the key CLAUDE.md / rules / skills files
to ensure recommendations fit the existing structure.

### Step 4.2 — Prioritize improvements

Rank all identified issues by: `(frequency × goal_impact) / fix_difficulty`

Categories:
- **P0 — Critical**: Agent fails to achieve goals due to this issue
- **P1 — High**: Agent achieves goals but wastes significant effort
- **P2 — Medium**: Inefficiency that adds up across tasks
- **P3 — Low**: Nice-to-have optimizations

### Step 4.3 — Write specific recommendations

For EACH improvement, provide ALL of the following:

```markdown
## Improvement #{N}: {Title}

**Priority:** P0/P1/P2/P3
**Category:** CLAUDE.md / Rule / Skill / Hook / Agent / Command / Prompt structure
**Evidence:** "In task X turns Y-Z, the agent did A instead of B because..."

### Problem
{What goes wrong and why — specific evidence from the analysis}

### Root Cause
{Why the current setup allows this to happen}

### Solution
{Exact change to make — include the full file content or diff}

### File to modify
`{exact file path}`

### Exact change
\```
{The actual text to add, modify, or remove — ready to copy-paste}
\```

### Expected impact
{What will change after this fix — how many tokens saved, what errors prevented}

### Verification
{How to verify this fix works — what to look for in future inspector captures}
```

### Step 4.4 — Check for conflicts

Review all recommendations together:
- Do any contradict each other?
- Do any contradict existing rules that should be preserved?
- Is the total system prompt size growing too large? (If so, propose consolidation)
- Are we adding too many hooks that will slow down the agent?

### Step 4.5 — Write the final report

Create a new file: `~/inspector/tasks/_analysis/improvement-plan.md`

Structure:
1. Executive summary (5-10 bullet points of highest-impact changes)
2. Current setup assessment (grade A-F with justification)
3. All improvements ordered by priority
4. Estimated total impact (tokens saved, errors prevented, success rate improvement)
5. Implementation order (which changes to make first, second, etc.)
6. Risks and rollback plan

---

## EXECUTION RULES

Follow these rules strictly throughout the analysis:

1. **Never skip a step.** Each step builds on the previous.
2. **Always save findings to file after each task analysis.** Context may compact.
3. **Read in chunks.** Never try to read an entire large file at once.
   Use `offset` and `limit` parameters: 50-100 lines per read for JSONL,
   full read for markdown under 500 lines.
4. **If context compresses during analysis**, immediately re-read `findings-report.md`
   to restore your working memory.
5. **Cite specific evidence.** Every finding must reference a specific turn number,
   file, or configuration line. No vague claims.
6. **Preserve what works.** Not everything needs changing. Explicitly note what
   IS working well and should be kept.
7. **Test your recommendations mentally.** For each proposed change, walk through
   a hypothetical task execution to verify it would actually help.
8. **Don't over-engineer.** A simple rule change beats a complex new system.
   Prefer the minimal fix that solves the problem.
9. **Consider the cost of your recommendations.** Adding rules increases system
   prompt size (= more tokens per turn). The improvement must justify the cost.
10. **Be brutally honest.** If the setup is fundamentally flawed, say so.
    If it's mostly good, say that too. Don't inflate findings.

---

## QUICK-START CHECKLIST

Before you begin, confirm:
- [ ] Run `python3 extract_for_analysis.py --all` successfully
- [ ] `~/inspector/tasks/_analysis/overview.md` exists and is readable
- [ ] You know where the target project lives (check system-prompt-initial.md)
- [ ] You've created `findings-report.md` as your persistent working document
- [ ] You understand the extraction artifact structure (see overview.md)

Then proceed Phase 1 → Phase 2 → Phase 3 → Phase 4 in strict order.

---

## APPENDIX: WHAT TO LOOK FOR (Cheat Sheet)

### Common Claude Code Anti-Patterns
- Reading the same file 3+ times without editing it
- Using Bash for `cat`, `grep`, `find` instead of Read, Grep, Glob
- Not using Task (subagent) for parallel independent work
- Writing files without reading them first
- Editing files that weren't read in the current context
- Creating new files when editing existing ones would work
- Over-engineering solutions (adding error handling, types, docs beyond what was asked)
- Not using EnterPlanMode for complex tasks
- Committing without being asked
- Ignoring hook failures and retrying without fixing
- Not recovering from tool errors intelligently

### Common Setup Anti-Patterns
- CLAUDE.md too long (>200 lines — rules at the bottom get ignored)
- Rules that say "always" but have no enforcement mechanism
- Skills that overlap with rules (contradictory instructions)
- Hooks that run on every edit but only matter for specific files
- Missing path-scoped rules for important directories
- No PreCompact hook (critical context lost on compression)
- No PostToolUse validation (errors caught too late)
- Rules that describe process but not WHY (agent ignores rules it doesn't understand)
- Missing examples in rules (agent doesn't know what compliance looks like)

### Token Efficiency Red Flags
- Cache hit rate below 70% (system prompt not being cached effectively)
- Input tokens > 50K on routine turns (too much context being sent)
- Output tokens > 5K on Read/Grep turns (model being verbose)
- More than 30 turns for a task that should take 10-15
- Context compression happening before turn 20 (too much data per turn)
