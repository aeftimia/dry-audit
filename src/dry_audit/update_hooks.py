"""Small invocation trigger; uv owns Git fetching, builds and tool environments."""
import argparse
from functools import cache
import os
from pathlib import Path
import subprocess
import sys


UPDATE_TIMEOUT = 30
RUN_TIMEOUT = 180
# 240 pairs may each need a separate 180-second custom judge call: two workers
# for detection and one for explanations. Allow 18 hours plus one hour of overhead.
SEMANTIC_RUN_TIMEOUT = 19 * 60 * 60
# module, development checkout, module source, source runner
SOURCES = {
    'dry-audit': ('dry_audit.update_hooks', '.claude/hooks/dry-audit', 'src/dry_audit/update_hooks.py', 'run.py'),
    # fallback-ok: These are the existing scanner's package/module names and paths, not a branch that substitutes successful results for errors.
    'no-silent-fallbacks': ('no_silent_fallbacks', '.claude/hooks/no-silent-fallbacks', 'no_silent_fallbacks.py', 'no_silent_fallbacks.py'),
}


@cache
def repository_variables():
    """Git lists the environment that belongs only to the invoking repository."""
    names = subprocess.run(['git', 'rev-parse', '--local-env-vars'], check=True, capture_output=True,
                           text=True, timeout=UPDATE_TIMEOUT).stdout.splitlines()
    return frozenset(names)


def command(arguments, *, check=True):
    # Package management and developer-checkout inspection run outside the
    # consumer. In a commit hook, git -C alone still uses its exported index.
    local_names = repository_variables()
    env = {key: value for key, value in os.environ.items() if key not in local_names}
    return subprocess.run(arguments, check=check, capture_output=True, text=True, timeout=UPDATE_TIMEOUT, env=env)


def managed_source(name):
    """Upgrade the registered Git-main tool with uv; missing tools remain errors."""
    module, _, _, _ = SOURCES[name]
    tool_root = Path(command(['uv', 'tool', 'dir']).stdout.strip()) / name
    interpreter = tool_root / 'bin/python'
    if not interpreter.is_file():
        raise FileNotFoundError(f'{name} is not installed with uv tool install; see INSTALL instructions')
    try:
        update = command(['uv', 'tool', 'upgrade', name], check=False)
    except subprocess.TimeoutExpired as error:
        print(f'hook-update: {name}: update timed out ({error}); running the installed tool', file=sys.stderr)
    else:
        if update.returncode:
            print(f'hook-update: {name}: update unavailable; running the installed tool\n{update.stderr}', file=sys.stderr)
        elif update.stderr:
            print(update.stderr.rstrip(), file=sys.stderr)
    # Locate through the tool's own interpreter, not an assumed site-packages path.
    locate = 'import importlib.util, sys; print(importlib.util.find_spec(sys.argv[1]).origin)'
    source = Path(command([str(interpreter), '-c', locate, module]).stdout.strip())
    if not source.is_file():
        raise FileNotFoundError(f'installed module is missing: {source}')
    return source, [str(tool_root / 'bin' / name)]


def selected_source(name):
    """Keep active development edits usable without rewriting their checkout."""
    _, relative, source, runner = SOURCES[name]
    developer = Path.home() / relative
    if developer.is_dir():
        dirty = command(['git', '-C', str(developer), 'status', '--porcelain']).stdout
        unpublished = command(['git', '-C', str(developer), 'rev-list', '--count', 'origin/main..HEAD']).stdout.strip()
        if dirty or int(unpublished):
            print(f'hook-update: {name}: using local development edits or unpublished commits at {developer}; '
                  'uv installation is unchanged',
                  file=sys.stderr)
            module = developer / source
            if not module.is_file():
                raise FileNotFoundError(f'development module is missing: {module}')
            return module, [sys.executable, str(developer / runner)]
    return managed_source(name)


def source_module(name):
    return selected_source(name)[0]


def run_hook(name, arguments):
    if name != 'dry-audit':
        managed_source('dry-audit')  # Refresh this trigger; the next console invocation imports the new version.
    _, runner = selected_source(name)
    timeout = SEMANTIC_RUN_TIMEOUT if name == 'dry-audit' and arguments[:1] == ['--semantic-hook'] else RUN_TIMEOUT
    # The scanner itself needs the consumer's exact staged index, including
    # a temporary index supplied by git commit --only or another caller.
    return subprocess.run([*runner, *arguments], check=False, timeout=timeout).returncode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('names', nargs='*', choices=list(SOURCES))
    args = parser.parse_args()
    names = args.names if args.names else list(SOURCES)
    for name in names:
        print(source_module(name))


if __name__ == '__main__':
    main()
