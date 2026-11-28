# dry-audit

Find repeated policy constants and Python functions that could share an implementation.
The scanner uses AST fingerprints, scope-aware local renaming, and expression-sorted
anti-unification. It reports candidates for review, with source evidence and explicit
substitutions. It does not rewrite code or claim behavioral equivalence.

## Run

Requires Python 3.12 or newer. Install from a reviewed release tag or commit:

```bash
python -m pip install 'git+https://github.com/aeftimia/dry-audit@v0.3.0'
dry-audit --root /path/to/repository
dry-audit --root /path/to/repository --json
dry-audit --root /path/to/repository --revision HEAD~1 --json
```

An ordinary audit reports candidates and returns zero. `--check` returns one if
there are candidates. Read/parse/configuration errors fail the command. No model
calls, source execution, network requests, or source changes occur during an audit.

## Pre-commit

### Experimental semantic review

`dry-audit-semantic` indexes the selected Git snapshot locally. For a focused Python file
it groups identical assignment and return expressions, ranks neighboring groups by shared
identifier and literal terms weighted by rarity, and prints the pairs as JSON. Use
`--line` to narrow a replay to one statement. The report includes each member's file,
line, enclosing scope and adjacent source, with bounded excerpts from resolvable local
callees and headers of shell launchers referencing the focus script. The optional judge receives the retrieved
evidence and proposes same-policy or divergent-policy matches, with a reason.

```bash
dry-audit-semantic --root . --staged --focus entrypoints/probe.py
dry-audit-semantic --root . --revision HEAD~1 --focus entrypoints/probe.py --line 33
dry-audit-semantic --root . --staged --focus entrypoints/probe.py --openai-model MODEL
dry-audit-semantic --root . --full-scan
dry-audit-semantic --root . --full-scan --openai-model gpt-5.4-mini
```

`--full-scan` selects every indexed computation in the working tree, including on
a clean checkout. Use `--staged` or `--revision REV` to choose another snapshot.
The first full-scan example prints ranked pairs locally. The second reviews all
retrieved pairs and uses the repository's shared review cache. Use `--max-pairs N`
to refuse a model run that would exceed your budget before making any requests.

The built-in judge uses the OpenAI SDK and reads `OPENAI_API_KEY`. An alternative judge command
can follow `--judge`; it reads one JSON request on stdin and writes a JSON array
of verdicts. Model mode checks the total pair count and per-batch input size before
dispatch. Use `--max-pairs` to set the total. Invalid or missing verdicts fail the run.
Run `DRY_AUDIT_LIVE_MODEL=MODEL pytest tests/test_semantic_live.py` to test the
configured OpenAI connection and its verdicts on invented code. The command is advisory.
It rebuilds its local index per invocation, covers selected forms of Python statements,
and has no guarantee that related computations rank within the chosen neighbor count.
Review source before transmitting candidates to an external judge.

To test the historical Qwen bug, set `DRY_AUDIT_REWARDHACK_REPO` to a local rewardhack
checkout containing its history and `DRY_AUDIT_LIVE_MODEL` to the judge under test.
Run `pytest tests/test_semantic_live.py -k historical_qwen`. This sends the retrieved
source evidence for both pinned revisions to the judge. The prefix-selection bug
should produce a blocking divergence and the corrected stratified replay should clear it.

### Staged semantic hook

Register `dry-audit-semantic` from this repository's pre-commit manifest.
It runs `dry-audit --semantic-hook` against the full index and HEAD. The managed
equivalent is `dry-audit --run-hook dry-audit --hook-args --semantic-hook`.
Every pair must include a computation added or edited in the staged index relative
to HEAD. Its counterpart can be anywhere in the indexed repository. The hook
counts normalized statements per file and scope, so an additional copy qualifies.
Formatting, nearby comments and deletions alone do not reopen unchanged pairs.
Use the standalone full scan for a change that affects only a launcher, an enclosing
condition or the contract of an unchanged caller.
The first commit uses an empty baseline. Tests are excluded unless `--include-tests`
is set. Unsupported statements and related code outside the ranked neighborhood
remain coverage limits.

With candidate pairs, the hook sends the selected evidence to `gpt-5.4-mini` using
`OPENAI_API_KEY`. Configure `--openai-model` for another model, or pass a
local command after `--judge`. No candidates means no judge invocation.
`--fallback-openai-model MODEL` calls a stronger model only for a pair whose
confirmation quote remains unverifiable after the primary model's retry. The
stronger model's quote must pass the same exact-site check or the hook fails.
The default policy reports same and divergent computations. Pre-commit
uses verbose output so warnings appear even when the commit succeeds.
Set hook `args: [--block, same, divergent]` to stop independent implementations
of a shared rule, whether they currently agree or diverge. An accepted scoped
`dry-ok` explanation clears either verdict. Missing credentials, malformed
verdicts, and a single pair exceeding the byte limit fail both policies.

For a two-attempt OpenAI hook, use the installed command
`dry-audit-semantic-retry --block same divergent` with the same model and
review options. The first attempt prints all findings and blocks. A second
attempt acknowledges those findings once when HEAD, the entire staged Git
tree, hook version, source and arguments match. It skips semantic review and
the remaining commit hooks run normally. Each worktree records its own
acknowledgment. The underlying model review cache is shared across worktrees.
Review errors do not issue an acknowledgment. Local `--judge` commands use
the ordinary semantic hook policy.

The default reviews up to 240 pairs per commit, prioritizing exact copies and
then closest neighbors, and prints the omitted count if more qualify. The hook
groups up to five pairs per 48,000-byte request. The OpenAI judge sends proposed
findings through a confirmation pass that checks ownership of the rule and
requires a matching source expression from each cluster. A partial structured
response retries only the missing pair IDs once, then reports any remaining gap.
The staged hook shares a bounded SQLite review cache between this repository's
worktrees. It looks up the complete ordered batch after selecting candidates.
Detection and confirmation use the marked code, context, callee definitions
and launcher contracts. Moving unchanged evidence to another line can reuse its
review. Diagnostics and explanation matching use the current source locations.
A ranked list can shift when a pair is added or removed. The hook keeps intact
cached batches together when choosing request boundaries, preserving selection,
order and request limits. Detection, validated confirmation and explanation
have separate entries. A failed confirmation leaves detection available for
the next attempt and still blocks the current review. Changes to evidence, model, or reviewer code
cause misses. The cache evicts the least recently used entries. Hook output
records hits, misses and provider-reported token usage for live requests.
Detection, confirmation, and explanation
requests share a worker pool and an OpenAI client for the run. Each batch's
explanations can start as soon as its primary verdicts arrive. Output remains in
candidate order. Use `--workers` to set the concurrency ceiling for both passes
combined. API rate limits can reduce the effective concurrency below that ceiling.
The official OpenAI Python SDK reuses one connection pool. The first request
discovers available capacity. Subsequent requests reserve request and token
budget using the returned headers; absent usable limits, the client sends one
request at a time. Temporary throttling pauses the whole session. The judge
honors `Retry-After`, bounds its retries, and propagates authentication and
billing errors. Other processes using the same project can still consume quota.
Set `--neighbors` and `--max-pairs` to tune coverage and call volume.

### Explanations for semantic findings

A consumer can configure the staged semantic hook to stop on unresolved divergence.
An intentional difference can be documented on the first line of a flagged statement
or on a comment line immediately above it:

```python
# dry-ok: src/study.py::collect | The study uses training rows to keep the replay's evaluation cohort held out.
rows = heldout(data)
```

Use the peer path and scope printed by the hook. For findings involving multiple
occurrences, the explanations must cover every cross-cluster pair. A second judge
assesses the explanations against both implementations and the original verdict.
The first judge sees the code with these comments removed. A rejected explanation
leaves the finding open. This convention applies to semantic findings only.

### Structural hook

```yaml
repos:
  - repo: https://github.com/aeftimia/dry-audit
    rev: v0.3.0  # Prefer the release's commit SHA in a consuming project.
    hooks:
      - id: dry-audit
```

The hook runs `dry-audit --staged --new-only --check`. It reads **index blobs**, not
the working tree or filenames passed by pre-commit. A staged duplicate is therefore
still detected if its working copy has already been fixed. A complete snapshot is
checked, so extracting a helper and replacing its callers can be one atomic change.
The hook runs even on commits with no source changes and refuses unresolved index
conflicts. It never follows source symlinks.

`--new-only` compares candidates with a scan of `HEAD` using the same detector and
thresholds. The first commit has an empty baseline. Finding identities include the
rule, member paths, roles and source text, but exclude line numbers. An unchanged
group can shift lines without becoming new; changing it or adding another member
requires review again. Existing duplication is deliberately grandfathered for an
incremental rollout. Run without `--new-only` for a full backlog audit.

There is no unchecked exception comment or baseline file. This release does not
implement LLM adjudication. To resolve a new finding, consolidate genuinely shared
logic or make independent policy definitions explicit. Review the evidence before
changing behavior merely to satisfy a syntactic detector. Like other local Git
hooks, this is a development guardrail, not a security boundary.

## What it detects

* `constant-repeat`: equal typed scalars assigned to the same policy-like name,
  or to the same callee's policy keyword.
* `constant-drift`: differing values in those roles. This is suspected drift;
  independent policies may legitimately have different values.
* `literal-repeat`: repeated substantial single-line strings in definitions and
  keyword arguments, including model IDs or revisions under different names.
* `function-clone`: whole Python functions with identical ASTs, possibly after
  renaming local bindings. Comments and leading docstrings are disregarded.
* `function-generalization`: shared function structure with differing expression
  subtrees replaced by metavariables. The report includes a schematic template,
  both substitutions, repeated use counts, local dependencies, shared node count,
  and shared fraction.

For example, two functions that write `dumps([row])` and `dumps(rows)`, then flush
the same sink, can share the template:

```python
def function(LOCAL_0, LOCAL_1):
    LOCAL_0.write(dumps(PARAMETER_0))
    LOCAL_0.flush()
```

The substitutions are `[LOCAL_1]` and `LOCAL_1`. A wrapper calling the batch-writing
helper is worth reviewing. The template is schematic, not an executable refactor.

Repeated **ordered pairs** of differing subtrees reuse one metavariable:
`f(1, 1)` and `f(2, 2)` generalize to `f(PARAMETER_0, PARAMETER_0)`.
`f(1, 1)` and `f(2, 3)` need two distinct metavariables. A substitution can recreate
either input AST exactly; tests check this reconstruction property.

Anti-unification here is restricted to expression holes. Statements, assignment
targets, control-flow layout and function signatures remain structural. Differing
scalar AST fields are lifted to their nearest expression ancestor. Canonical local
reference sequences must agree inside a hole: a binding mismatch cannot be hidden
by replacing a larger expression. Structural mismatches without an admissible
expression ancestor reject the pair.

Candidate indexing uses signatures and statement skeletons. Pairs are then scored
by the actual shared AST nodes after removing holes. The CLI exposes
`--min-clone-nodes`, `--min-shared-fraction`, and `--max-parameters`; defaults live
once in `scanner.py`. The minimum node count applies to both full functions and
their shared generalization. Similarity is not transitive, so generalized findings
are pairs, not connected-component clusters that could join incompatible functions.

**Evaluation order matters.** A hole containing a call, attribute access, or local
expression is not necessarily safe to evaluate once at helper entry. Repeated
effectful expressions may need evaluation at every original occurrence. Reports
retain substitutions and use counts for this reason. No automatic fusion occurs.

## Coverage and limits

Python analysis handles named scalar assignments and literal keyword arguments.
It does not resolve imported names, units, computed constants or data flow.
Repeated writes to a Python binding are not treated as policy constant definitions;
repeated long string values can still be candidates. Equal numbers with unrelated
names are not grouped. Booleans and null values are excluded from policy constants.

Renaming preserves binding relationships, external name spellings, operators and
literals. Imports, global/nonlocal declarations, nested scopes, comprehensions and
pattern matching restrict the enclosing function to exact matching, with coverage
diagnostics. Nested functions are inspected separately. Recursive calls are not
normalized to a common function name. Identical external names in different modules
can resolve differently; structural similarity cannot establish equivalence.

Shell and `.env` support is a deliberately small lexical subset: complete lines of
literal assignments separated by spaces or semicolons, optionally prefixed by
`export`, `local`, or `readonly`. Expansions, arrays and shell workflow clones are
not analyzed. Assignment-looking lines inside heredocs or multiline strings can
produce candidates. Shell writes are counted conservatively by name within a file.
Formats such as TOML, requirements files and documentation are not scanned.

Tests and vendor directories are excluded by default. `--include-tests` includes
test expectations as candidates, although independent expectations often belong in
tests. An equality test guarding an intentional cross-language copy does not yet
automatically justify that copy. Different calls to the same API can also have
independent policies. These are review limits, not semantic proof obligations this
version can discharge. A report with no findings is not proof of DRYness.

## Opt-in automatic updates with uv

For the owner's invocation-triggered setup, install both tools from their main
branches using uv's isolated tool environments:

```bash
uv tool install --from git+https://github.com/aeftimia/dry-audit.git@main dry-audit
uv tool install --from git+https://github.com/aeftimia/no-silent-fallbacks.git@main no-silent-fallbacks
```

`dry_audit.update_hooks` is a small trigger around **uv tool upgrade**, not a
checkout updater. uv handles Git fetching, dependency resolution, building,
environment locking and installation. Hook invocations check for upgrades, so a
push is picked up on the next invocation when connectivity permits. There is no
polling cache, background service, reset, stash or merge of a development checkout.

A global silent-checker command can use `dry-audit --run-hook no-silent-fallbacks`,
retaining its environment setup and stdin. That upgrades the shared trigger and
the target scanner, then propagates the scanner's exit status. A project adapter
can load the installed updater module and use `source_module(name)` for the
silent-checker Python API, or `run_hook(name, arguments)` for a subprocess.

Registered development checkouts under `~/.claude/hooks/` with uncommitted edits or
commits ahead of their locally recorded `origin/main`
remain usable through an explicit diagnostic; no upgrade rewrites them. Clean
development checkouts are left alone, and the managed installation is used.
This supports active hook development without overwriting another agent's work.

An unavailable upgrade prints a warning and runs the already installed tool.
A missing installation, missing uv, failed module lookup or failed scanner is an
error, never a successful audit. Commands have finite timeouts. This opt-in mode
trusts code pushed to the installed tools' recorded upstream branches.

The normal remote pre-commit hook above remains pinned. For that mode, the standard
updater is `pre-commit autoupdate --bleeding-edge --freeze`; it updates the consuming
configuration's revision. Use it when explicit revision changes and reproducibility
are preferable to invocation-time updates.

## Library and development

```python
from dry_audit import audit, anti_unify

report = audit({"a.py": "LIMIT = 8123\n", "b.py": "LIMIT = 8123\n"})
```

`anti_unify(left_ast, right_ast)` returns a generalization with `template`,
`substitutions`, and `instantiate(side)` for side zero or one. It returns `None`
when no admissible expression-sorted generalization exists.

```bash
python -m pip install -e '.[dev]'
python -m pytest -q
python -m ruff check .
```

The suite covers repeated holes, reconstruction, orphan-hole pruning, typed
literals, binding identity, structural rejection, thresholds, staged/unstaged
differences, first commits, deletions, renames and source symlinks. Report ordering
is deterministic. Audit functions accept complete in-memory snapshots so future
edit-tool integrations can reuse the same engine.
