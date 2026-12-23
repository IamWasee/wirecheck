# Pre-registration v2: claim verification on fresh agent pull requests

Written and committed **before** any v2 PR was collected or read. The v1 held-out split was
used to fix false alarms (see `bench/results/claims_heldout.md`), so it can no longer test the
checker; v2 uses new PRs from a later time window and from repositories v1 never saw.

## Frozen checker
`src/wirecheck/claims.py` as of commit `6fafc70` (the parent of the commit that adds this
file). It is not changed until the v2 run is reported. Any later change gets a v3.

## Data (collected by `bench/collect_claims_v2.py`)
* Closed pull requests **created 2026-11-15 to 2026-12-14** by the same five agents, found with
  the same identity rules as v1 (`bench/collect_agent_prs.py: identify`).
* **Source held-out:** PRs from any repository in `bench/data/agent_prs.jsonl` are dropped.
* Same repository filter as v1: public, not a fork, primary language Python, 50+ stars.
* PR filter: 1 to 40 changed files, at least one non-test, non-doc `.py` file (from the PR's
  file list on the GitHub API, not a clone).
* At most one PR per repository per agent/outcome bucket. Target **60 merged + 60 rejected per
  agent** (up to 600). Candidates are shuffled with seed 11 before the target is applied.
  Fewer is fine if search runs out; the counts are reported.
* All PRs are evaluation data: there is no development split in v2.

## Measures, labels, hypotheses
Unchanged from `PREREG.md`, so the two runs are comparable:
* **H1:** precision of flagged claims (`false` / (`true` + `false`)) at least 0.80 with a 95%
  Wilson lower bound of at least 0.65; the strict figure (excluded counted wrong) next to it.
* **H2:** flagged PR vs rejected PR, Fisher exact, two-sided, alpha 0.05.
* Descriptive: share of PRs flagged, overall and per agent.
* Keyword baseline and the two ablations, as in v1.
* Draft recall on 40 random PRs (seed 7), if time allows; otherwise reported as not done.

## Power note, stated before the run
v1 flagged 2.6% of PRs. At that rate 600 PRs give about 15 flags. If fewer than about 10 flags
are judged `true`/`false`, the Wilson lower bound cannot reach 0.65 even at 100% precision; the
result is then reported as **inconclusive on H1**, not as a pass.

## Labels
Drafts by Claude for Naman: not independent. Every flagged claim is exported with its link for
a blind independent re-label. Nothing is called validated before that.

## Deviation, 2026-12-23 (before any v2 result was computed)
`src/wirecheck/claims.py` changed after `6fafc70`: claim verdicts, then how test runs are read from
a transcript. The plan said the file would not change until v2 was reported. The v2 run therefore uses
the frozen checker from a checkout of `6fafc70`, and says nothing about later versions. The stored
sample holds 156 pull requests, not 600, and none by Codex: the search ran out of candidates that
passed the filters (counts in `bench/data/agent_prs_v2_stats.json`).
