# dry-audit

Find repeated policy constants and Python functions that could share an implementation.
The scanner uses AST fingerprints, scope-aware local renaming, and expression-sorted
anti-unification. It reports candidates for review, with source evidence and explicit
substitutions. It does not rewrite code or claim behavioral equivalence.

## Run

Requires Python 3.12 or newer. Install from a reviewed release tag or commit:

```bash
python -m pip install 'git+https://github.com/aeftimia/dry-audit@v0.2.0'
dry-audit --root /path/to/repository
dry-audit --root /path/to/repository --json
dry-audit --root /path/to/repository --revision HEAD~1 --json
```

An ordinary audit reports candidates and returns zero. `--check` returns one if
there are candidates. Read/parse/configuration errors fail the command. No model
calls, source execution, network requests, or source changes occur during an audit.

## Pre-commit

```yaml
repos:
  - repo: https://github.com/aeftimia/dry-audit
    rev: v0.2.0  # Prefer the release's commit SHA in a consuming project.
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

## Opt-in automatic updates for the owner's hooks

The package also provides `dry_audit.update_hooks`, a shared checkout updater for
`aeftimia/dry-audit` and `aeftimia/no-silent-fallbacks`. Its source registry names
their HTTPS origins and installations under `~/.claude/hooks/`. Install the checkouts
there before enabling an updating launcher. The standard remote pre-commit example
above remains pinned; consumers wanting automatic updates use a local launcher
that calls `ensure_source` before loading either scanner. `run_hook(name, arguments)`
supplies the subprocess runner. This repository's consumer integration uses that mode.
For an existing global silent-checker command, replace just its Python script and
arguments with `~/.claude/hooks/dry-audit/run.py --run-hook no-silent-fallbacks`,
preserving its interpreter, environment setup and stdin. This also refreshes the
shared launcher on silent-checker invocations.

Updates happen on the next hook invocation after a push to upstream `main`, subject
to the bounded polling interval in `update_hooks.py`. There is no background service
or Git post-push hook. The updater verifies the configured origin, uses a process
lock and bounded Git commands, fetches `main`, and only fast-forwards a clean local
`main`. It does not reset, stash, switch branches or discard local commits. Dirty,
detached, feature-branch, ahead and diverged checkouts are preserved with a visible
message. Successful changes report the old and new commit IDs.

If fetching is unavailable, a visible warning names the installed revision and
the normal audit still runs; its exit status is never replaced by success. Missing
installations, wrong origins, corrupt state and failed merges stop the launcher.
The checkout runner currently requires only Python because runtime dependencies
are empty; a future missing dependency will fail visibly rather than skip the audit.

To check both checkouts immediately, bypassing only the polling interval:

```bash
PYTHONPATH="$HOME/.claude/hooks/dry-audit/src" python -m dry_audit.update_hooks --force
```

Automatic updates explicitly trust code pushed to these repositories' `main`
branches. Use the pinned remote hook instead when reproducible tool versions are
more important than picking up changes on the next invocation.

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
