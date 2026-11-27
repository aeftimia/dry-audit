"""Bounded, visible fast-forward updates for the owner's Git-sourced hooks."""
import argparse
import fcntl
import json
from pathlib import Path
import subprocess
import sys
import time


UPDATE_GIT_TIMEOUT = 20
LOCK_WAIT = 60
LOCK_POLL = 0.1
UPDATE_INTERVAL = 60
RUN_TIMEOUT = 180
MAIN_BRANCH = 'main'
SOURCES = {
    'dry-audit': ('https://github.com/aeftimia/dry-audit.git', '.claude/hooks/dry-audit', 'run.py'),
    # fallback-ok: This is the existing scanner's repository name and installation path, not an error-handling branch or substitute result.
    'no-silent-fallbacks': ('https://github.com/aeftimia/no-silent-fallbacks.git', '.claude/hooks/no-silent-fallbacks', 'no_silent_fallbacks.py'),
}


def git(checkout, *arguments, check=True):
    return subprocess.run(['git', '-C', str(checkout), *arguments], check=check,
                          capture_output=True, text=True, timeout=UPDATE_GIT_TIMEOUT)


def warn(message):
    print(f'hook-update: {message}', file=sys.stderr)


def ensure_source(name, *, home=None, force=False):
    """Update clean default-branch checkouts; report unavailable optional updates.

Missing installations, wrong origins and corrupt state fail. An unavailable update
never skips the audit: callers still execute installed code and propagate its status.
"""
    home = Path.home() if home is None else Path(home)
    expected_origin, relative, _ = SOURCES[name]
    checkout = home / relative
    if not checkout.is_dir():
        raise FileNotFoundError(f'install {expected_origin} at {checkout} before enabling this launcher')
    origin = git(checkout, 'remote', 'get-url', 'origin').stdout.strip()
    if origin != expected_origin:
        raise ValueError(f'refusing hook update from unexpected origin at {checkout}: {origin}')
    cache = home / '.cache' / 'hook-source-updates'
    cache.mkdir(parents=True, exist_ok=True)
    state_path = cache / f'{name}.json'
    with (cache / f'{name}.lock').open('a') as lock:
        deadline = time.monotonic() + LOCK_WAIT
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError as error:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f'timed out waiting for the {name} update lock') from error
                time.sleep(LOCK_POLL)
        if git(checkout, 'status', '--porcelain').stdout:
            warn(f'{name}: local changes present; leaving the checkout intact and using its local code')
            return checkout
        branch = MAIN_BRANCH
        local_branch = git(checkout, 'symbolic-ref', '--quiet', '--short', 'HEAD', check=False)
        if local_branch.returncode not in (0, 1):
            raise RuntimeError(local_branch.stderr)
        if local_branch.returncode == 1 or local_branch.stdout.strip() != branch:
            warn(f'{name}: not on the default branch {branch}; preserving and using the current checkout')
            return checkout
        now = time.time()
        if state_path.exists() and not force:
            state = json.loads(state_path.read_text())
            if set(state) != {'checked_at', 'warning'} or not isinstance(state['checked_at'], (int, float)):
                raise ValueError(f'invalid hook update state: {state_path}')
            if 0 <= now - state['checked_at'] < UPDATE_INTERVAL:
                if state['warning']:
                    warn(state['warning'])
                return checkout
        warning = ''
        before = git(checkout, 'rev-parse', 'HEAD').stdout.strip()
        try:
            git(checkout, 'fetch', '--no-tags', 'origin', f'+refs/heads/{branch}:refs/remotes/origin/{branch}')
        except (subprocess.SubprocessError, OSError) as error:
            # An update is optional; the caller still runs the installed scanner.
            warning = f'{name}: update unavailable ({error}); using installed revision {before}'
        else:
            ancestry = git(checkout, 'merge-base', '--is-ancestor', 'HEAD', f'origin/{branch}', check=False)
            if ancestry.returncode == 1:
                warning = f'{name}: local history is ahead or diverged; using {before} without resetting it'
            elif ancestry.returncode != 0:
                raise RuntimeError(ancestry.stderr)
            else:
                git(checkout, 'merge', '--ff-only', '--no-edit', f'origin/{branch}')
                after = git(checkout, 'rev-parse', 'HEAD').stdout.strip()
                if before != after:
                    warn(f'{name}: updated {before[:12]} -> {after[:12]} from origin/{branch}')
        if warning:
            warn(warning)
        temporary = state_path.with_suffix('.tmp')
        temporary.write_text(json.dumps({'checked_at': now, 'warning': warning}))
        temporary.replace(state_path)
    return checkout


def run_hook(name, arguments):
    ensure_source('dry-audit')  # Refresh the shared launcher too, including on a silent-checker invocation.
    checkout = ensure_source(name)
    # Missing dependencies or a scanner's failure remain nonzero subprocess exits.
    return subprocess.run([sys.executable, str(checkout / SOURCES[name][2]), *arguments], check=False,
                          timeout=RUN_TIMEOUT).returncode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('names', nargs='*', choices=list(SOURCES))
    parser.add_argument('--force', action='store_true', help='check now, ignoring the update interval')
    args = parser.parse_args()
    names = args.names if args.names else list(SOURCES)
    for name in names:
        print(ensure_source(name, force=args.force))


if __name__ == '__main__':
    main()
