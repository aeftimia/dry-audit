"""Allow a second commit attempt to acknowledge a completed OpenAI semantic review."""
import argparse
import fcntl
import hashlib
from importlib.metadata import version
import os
from pathlib import Path
import subprocess
import sys

from dry_audit import semantic_hook
from dry_audit.review_cache import digest
from dry_audit.scanner import head_revision


def git_output(root, *args):
    return subprocess.run(['git', *args], cwd=root, check=True, capture_output=True,
                          text=True, timeout=30).stdout.strip()


def snapshot(root):
    return head_revision(root), git_output(root, 'write-tree')


def main(argv=None):
    args = sys.argv[1:] if argv is None else list(argv)
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('--root', type=Path, default=Path.cwd())
    parser.add_argument('--judge', nargs=argparse.REMAINDER)
    options, _ = parser.parse_known_args(args)
    if options.judge is not None or any(arg in ('-h', '--help') for arg in args):
        return semantic_hook.main(args)

    root = options.root
    git_dir = Path(git_output(root, 'rev-parse', '--absolute-git-dir'))
    package = Path(semantic_hook.__file__).parent
    sources = {str(p.relative_to(package)): hashlib.sha256(p.read_bytes()).hexdigest()
               for p in sorted(package.rglob('*.py'))}
    with (git_dir / 'semantic-dry-retry').open('a+') as receipt:
        try:
            fcntl.flock(receipt, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError('Another semantic review is running in this worktree. Retry after it finishes.') from error
        before = snapshot(root)
        key = digest([before, version('dry-audit'), sources, args])
        receipt.seek(0)
        previous = receipt.read()
        receipt.seek(0)
        receipt.truncate()
        if previous == key:
            if 'OPENAI_API_KEY' not in os.environ or not os.environ['OPENAI_API_KEY'].strip():
                raise RuntimeError('OPENAI_API_KEY is required to acknowledge this OpenAI review')
            print(f'Acknowledged the previous semantic DRY findings for staged tree {before[1][:12]}.')
            return 0

        # Only a completed review returns 1 for configured blocking findings.
        # Judge, credential, Git and malformed-response failures raise instead.
        result = semantic_hook.main(args)
        if snapshot(root) != before:
            raise RuntimeError('HEAD or the staged tree changed during semantic review. Retry the current snapshot.')
        if result == 1:
            receipt.write(key)
            print(f'Semantic DRY blocked staged tree {before[1][:12]}. Review the findings above. '
                  'Retrying the identical commit acknowledges these findings once without another semantic review.')
        return result
