# Changelog

## Unreleased
- `wirecheck` with no arguments answers "the agent says done, can I trust it?" from the Claude Code logs on your
  machine: how often a test passed, failed or never ran after the last code edit, and how often the agent looked
  at its own diff, per model and effort. `wirecheck trust --days N` sets the period (default 30). Without logs it
  still prints the help text.
- `wirecheck install statusline` shows the same answer for the current session in Claude Code's status bar. It
  makes a backup of `settings.json` and never replaces a status line you already have.
- `wirecheck trend` shows the agent's habits by week and by model from the same logs: tests after the last edit, looks
  at its own diff, reads per code edit, partial test runs, and test runs piped so that the exit status is lost. A
  change is listed only when five sessions stand on each side of it.
- "Tests pass" claims: Node's `ℹ pass 14` lines count, and the Jest or Vitest total decides over an unrelated
  `ERROR` in the output.

## 0.2.0
- "Tests pass" claims are judged on how agents really run tests. Runs through the PowerShell tool,
  `cd app` + newline + `pytest`, `timeout`, `coverage run`, `dotnet test` and similar runners now count; a subagent,
  an MCP command tool or an unknown script gives `unknown` instead of an error; editing the README after
  the tests no longer makes the run stale. "All tests pass" after only `-k`, `--lf` or one test file is now
  WC601. The failure modes come from anthropics/claude-code#104504.
- `wirecheck demo` checks a sample change before and after a fix in a temporary repository.
- `check --staged` reads imports, caller signatures, dependency manifests and rule settings
  from the Git index, including files outside a path filter.
- Report checks show backed, unknown, unbacked and contradicted claims in text, Markdown
  and JSON. They handle the first commit, reverted edits, zero failures, dry runs and
  missing results. A missing `--transcript` file is now a usage error.
- CLI, MCP and hooks skip Python indexing for clean or non-Python diffs while still checking
  reports. Parse cache entries distinguish test files from application code.
- New rule family **Claims**: WC601 unbacked-claim and WC602 contradicted-claim check the agent's own
  report against the diff and, in the Claude Code Stop hook, against the transcript (did a test run
  after the last edit, and did it pass). `check --report FILE|-`, `check --transcript FILE`, and a
  `report` argument on the MCP `wirecheck_check` tool.
- Claims study on 341 held-out agent PR descriptions, pre-registered; precision target not met;
  report and draft labels in `bench/results/claims_heldout.md`.
- Evaluation scripts read `gh` output as UTF-8 (Windows).
- CI runs the tests on Windows and macOS too; two hook tests no longer depend on the platform or on
  where the temp directory lives.
- WC201 knows attrs `__init__` names: private fields are passed without the leading underscore
  (`_host` -> `host=`), `alias=` is honoured, and `x = attr.ib()` fields without an annotation count.
- WC201 no longer counts `field(init=False)` (dataclasses and attrs) or the dataclass `_: KW_ONLY` marker
  as constructor parameters, so passing an `init=False` field is caught and the hint shows the real signature.
- WC201 catches too many positional arguments to dataclasses, attrs classes and NamedTuples, counting
  keyword-only fields (`_: KW_ONLY`, `kw_only=True` on the field or the decorator) as keyword-only.
- `check --format gitlab` writes a GitLab Code Quality report (#14).
- `wirecheck explain` without a rule lists every rule with its defaults (#17).
- Documentation pages for WC100 to WC105 (#18).

## 0.1.1 (2026-12-15)
- First release on PyPI (`pip install wirecheck`), published from GitHub Actions with trusted publishing.
- README hero image and badges; pull request template.

## 0.1.0 (2026-12-13)
First release.
- 27 contract rules in five families: existence, interface, wiring, honesty, style.
- `check`, `context`, `map`, `contracts`, `explain`, `install`, `hook`, `mcp` commands.
- Claude Code Stop and PostToolUse hooks, git pre-commit hook, GitHub Action with SARIF, MCP server.
- Co-change mining from git history (ROSE-style association rules).
- Evaluated on 448 agent pull requests and 480 human commits; reports and hand labels in
  `bench/results/`.
- Precision fixes found by those studies: monorepos with several packages of the same name,
  namespace distributions (`poetry-core` provides `poetry.core`), dependencies declared in
  sub-directories, extras and `.in`/`.lock` files, common import-name aliases, gettext's
  `_`, pyflakes `noqa: F821`, calls expected to raise `TypeError` in tests.
- Large repositories: a linear-time scan of config files and lazy cache loading (Azure SDK
  for Python: about 3 minutes cold, 36 s warm).
- A broken `pyproject.toml` in the checked repository is ignored with a warning.
