# Evaluation

Scripts and data are in [`bench/`](../bench/README.md); per-study reports are in
[`bench/results/`](../bench/results/README.md).

## Code checks

All numbers are reproducible with the scripts in [`bench/`](../bench/README.md). Brackets are
95% Wilson intervals.

**False alarms on human commits.** Reviewed, merged commits from eight popular projects
(requests, Flask, Click, HTTPX, FastAPI, pydantic, Django, Poetry) should almost never
draw an error, so every error there is treated as a false alarm until shown otherwise.

| set | commits | commits with an error | any finding |
| --- | --- | --- | --- |
| tuning set (used while fixing false alarms) | 240 | 0.0% [0.0, 1.6] (0) | 7.9% (19) |
| held-out set (never looked at before this run) | 240 | 1.2% [0.4, 3.6] (3) | 10.4% (25) |

Of the three held-out commits, one was right: a pydantic work-in-progress commit that
deleted `pydantic/color.py` while `pydantic/v1/_hypothesis_plugin.py` still imported it,
and removed `Field(include=...)` while six tests still passed it. The other two were false
alarms (a Django test that makes a bad call on purpose inside `assertRaisesMessage(TypeError)`,
and a pydantic line using a Python 3.15 builtin behind `# noqa: F821`). **Measured
held-out false-alarm rate: 2 of 240 commits, 0.8% [0.2, 3.0].** Both patterns are fixed
since, with regression tests, so that set is no longer held out.

**Real agent pull requests.** 448 closed Python PRs by Copilot, Claude Code, Codex,
Devin and Cursor (213 merged, 235 rejected), sampled with the agent identities used by the
AIDev dataset. All 448 ran.

| agent | PRs | PRs with an error |
| --- | --- | --- |
| Claude Code | 120 | 4 |
| Codex | 84 | 5 |
| Copilot | 120 | 2 |
| Cursor | 58 | 2 |
| Devin | 66 | 1 |
| all | 448 | 14 (3.1% [1.9, 5.2]) |

Every one of the 21 error findings was checked by hand in the source, and all 21 are real
([labels](../bench/results/labels_agent_prs.csv)). Some examples:

* Two merged Cursor PRs to tree-sitter-analyzer build `Variable(value=...)` and
  `Import(import_type=...)`, fields those classes do not have. The `TypeError` is caught by
  an `except Exception`, so the extractor quietly returns nothing.
* A Codex PR to iPhotron calls `_clamp` without importing it; the next PR added the import.
* A Devin PR to agentops deletes `agentops.legacy.Session` while the tests still use it.
* Codex PRs skip existing tests (marin, llm-subtrans) or branch on `PYTEST_CURRENT_TEST`
  inside the product code (uv-secure).
* Claude Code PRs add modules that nothing imports (OpenPipe ART, agentready).

Read these numbers with two cautions. First, the precision is in-sample: on the first pass
over these same PRs only 21 of 52 errors were real (40% [28, 54]); the 31 false alarms came
from six patterns (monorepos with several packages of the same name, dependencies declared
in sub-directories, extras and `.in`/`.lock` files, import names that differ from the
package name, gettext's `_`, a CLI `test` sub-command), which are fixed and covered by
tests. The held-out human commits above are the honest check on false alarms. Second,
merged and rejected PRs were flagged at about the same rate (2.8% vs 3.4%, Fisher p = 0.79),
so a flag does not predict rejection: reviewers merged some of these mistakes. Warnings
were not hand-labelled. Full report: [bench/results](../bench/results/README.md).

**Adversarial suite.** An independent tester wrote 14 failing cases (5 false alarms on
correct code, 9 misses); all are fixed and kept as regression tests.

**Speed.** 1,000-module repo, one changed file: 0.96 s cold, 0.54 s warm. Django's
2,000-commit history mines in 0.19 s. The Azure SDK for Python (44,000 `.py` files) takes
about 3 minutes cold and 36 s warm, with a peak of about 5 GB of memory.

## Claims in agent reports

The checker reads diff lines and paths across languages. It skips unchecked
template boxes, plans, negations, problem sections, quotes and code. On 341 held-out agent PR
descriptions it flagged 9 claims: 3 real mismatches, 0 true claims called false, 6 sentences it should
not have read as claims (since fixed). The pre-registered precision target was **not** met; details
and draft labels in [bench/results/claims_heldout.md](../bench/results/claims_heldout.md).
