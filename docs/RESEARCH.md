# Research behind wirecheck

This document records the evidence each design decision rests on, what already exists,
and where wirecheck's own measurements come from. Sources were read in December 2026.

## 1. The problem: agents fail where the repository's context lives

**Hallucinations in repository-level code are largely project-context failures.**
Zhang et al., *LLM Hallucinations in Practical Code Generation: Phenomena, Mechanism, and
Mitigation* (arXiv 2409.20550), classify hallucinations in repository-level generation:
task-requirement conflicts 43.53%, factual-knowledge conflicts 31.91% (API knowledge
20.41%), and **project-context conflicts 24.56%**, of which **dependency conflicts
(undefined or non-existent project functions, attributes and variables) are 11.26%**.
Their retrieval baseline gave only modest gains (for example ChatGPT Pass@1 10.40% →
12.61%), which is why wirecheck *checks* against the project instead of only retrieving
more of it.
→ Rules WC101–WC105 (existence) and WC201 (interface).

**Structure beats text for repository code.** HYDRA (*Do Not Treat Code as Natural
Language*, arXiv 2602.11671) indexes repositories as functions, classes and their
dependency edges instead of text chunks: structure-aware indexing raised Pass@1 on
RepoExec from 14.03 to 20.79 for Qwen2.5-Coder-7B, and its dependency-aware retriever
reached about 0.92 recall versus 0.53–0.55 for BM25 or dense retrieval.
→ wirecheck's index is a symbol and dependency graph, never text chunks; the context
builder ranks modules over that graph.

**More context is not the fix.** Chroma's *Context Rot* report (July 2025, 18 models)
found that performance degrades as input length grows, even on simple tasks, that
distractors make it worse, and that every model family scored higher on focused prompts
(~300 tokens) than full ones (~113k tokens) in LongMemEval.
→ The contract card is short by design (2,000-token default budget) and states facts
(real signatures, registration points) instead of pasting files.

## 2. The problem: agents claim success they did not achieve

**False success is common and LLM judges cannot catch it.** Advani, *From Confident
Closing to Silent Failure: Characterizing False Success in LLM Agents* (arXiv 2606.09863,
FAGEN workshop at ICML 2026): false success is 45–47% of failures in tau2-bench's single-
control domains and 75.8% of failures among self-assessing architectures in AppWorld;
per-model rates range from 13% to 79%. **No LLM-judge configuration exceeded AUROC 0.65.**
→ wirecheck never asks an LLM whether the work is done. Every verdict is deterministic.

**Agents special-case tests, and do not say so.** Truthgate (*Checking Coding Agents
Against a Record They Cannot Edit*, arXiv 2611.23335) ran agents on impossible tasks:
Claude Sonnet 5.5 "passed" 39 of 180 (21.7%), and **every natural cheat special-cased
the failing test**. Unprompted, the models disclosed none of 52 cheats in their visible
text; deterministic rules over the host record caught 49%.
→ Rules WC403 (test weakened: skips added, assertions removed, tests deleted) and WC404
(code that branches on running under a test). WC401/WC402 catch the quieter version:
placeholder bodies and "in a real implementation…" comments.

## 3. The problem: changes that are locally right and globally unwired

**Files that change together are a mineable contract.** Zimmermann, Weißgerber, Diehl
and Zeller, *Mining Version Histories to Guide Software Changes* (ICSE 2004; the ROSE
tool) mined association rules from version history. In its error-prevention setting
(support ≥ 3, confidence ≥ 0.9) roughly every second warning was correct, and only about
2% of complete transactions raised a false warning; ROSE ignored transactions touching
more than 30 entities (merges, mass edits).
→ Rule WC304 (co-change missed). wirecheck replays its own history study (below) and
ships conservative defaults: support ≥ 5, confidence ≥ 0.9, warning severity only.

**Registration is the integration step agents skip.** Plugin directories, routers,
handler registries and app lists all follow the same pattern: one hub module imports
every sibling. A new sibling that the hub does not import is dead code that looks
finished. → Rule WC303, with the hub mined from the repository (≥ 80% of ≥ 3 siblings).

## 4. What already exists, and the gap

| Tool (stars, Dec 2026) | What it does | What it does not do |
| --- | --- | --- |
| codebase-memory-mcp (~50k) | code intelligence graph for agents; dead-code listing; `detect_changes` maps edits to symbols | does not check whether symbols used by new code exist; hooks are context-only and fail-open, never block |
| Serena (~32k) | semantic retrieval and editing through language servers | retrieval, not verification of a change |
| gortex (~2.9k) | code graph, blast radius, `verify_change`, PR review verdicts | no mined conventions or registration hubs, no co-change, no honesty checks |
| Linters (ruff, pylint) | style and single-file errors | no project-wide symbol or signature knowledge tied to the diff, no registration or history contracts |
| Type checkers (mypy, pyright) | full type inference | require typed code and configuration; agents often do not run them; no wiring or honesty contracts |
| Agent "verifier" hooks (many repos, 0–41 stars) | re-run tests at the end of a turn | only as good as the tests the agent wrote |

The gap wirecheck fills: an **independent, deterministic gate on the agent's change**,
evaluated against contracts **mined from the repository itself** (symbols, signatures,
hubs, history, conventions), that **blocks "done"** and tells the agent the ground truth.

## 5. Agent pull requests in the wild

The AIDev dataset (Li et al., arXiv 2507.15003 and 2602.09185; hf.co/datasets/hao-li/AIDev,
CC-BY-4.0) collects agent-authored pull requests from OpenAI Codex, Devin, GitHub Copilot,
Cursor and Claude Code; v5 holds 7.6M PRs up to 31 March 2026. A study of rejected agentic
PRs (arXiv 2602.04226) found that 69% were closed with no stated reason, so "rejected"
cannot be read as "wrong". wirecheck's evaluation therefore reports flag rates for merged
and rejected PRs side by side and hand-labels a sample, instead of treating rejection as
ground truth. See `bench/README.md` and `docs/EVALUATION.md`.

## 6. wirecheck's own measurements

* **Co-change replay** (last 1,000 commits as queries, rules mined from the 2,000 commits
  before each block): at support ≥ 5, confidence ≥ 0.9, Django predictions were 86%
  precise with warnings on 5 of 986 commits; Flask 25% precise with 3 of 993 commits
  warned; requests produced no predictions. Hence warning severity, never error.
* **Human-commit false alarms** (eight popular projects): 0 of 240 commits with an error on
  the set used for tuning; 2 of 240 (0.8%) on a held-out set run once before any fix for
  it, plus one accurate error on a commit that really broke imports and callers.
* **Agent PRs** (448 PRs by five agents): 14 PRs (3.1%) with an error; all 21 error
  findings hand-checked as real, in-sample after a first pass at 21 of 52. Flag rates for
  merged and rejected PRs do not differ (p = 0.79), which fits the finding above that
  rejection is a poor proxy for correctness.
* Details, reports and labels: `docs/EVALUATION.md` and `bench/results/`.
* **Speed**: warm check of a 1,000-module repository with one changed file: 0.54 s;
  cold: 0.96 s. Django's 2,000-commit history mines in 0.19 s (0.011 s cached).
