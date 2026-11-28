"""Private receipts for completed reviews of one worktree's exact proposed commit."""
import fcntl
import hashlib
import json
from pathlib import Path
import subprocess
import sys


def digest(value):
    encoded = json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


class RetryReceipts:
    def __init__(self, root, guard, evidence, reviewer_files, model):
        def git(*args):
            return subprocess.run(['git', *args], cwd=root, check=True, capture_output=True,
                                  timeout=60).stdout

        git_dir = Path(git('rev-parse', '--absolute-git-dir').decode().rstrip('\n'))
        # Include non-source changes and honor alternate indexes. HEAD may be unborn.
        head = subprocess.run(['git', 'rev-parse', '--verify', '--quiet', 'HEAD'], cwd=root,
                              capture_output=True, timeout=60)
        if head.returncode not in (0, 1):
            head.check_returncode()
        index = hashlib.sha256(git('ls-files', '--stage', '-z')).hexdigest()
        revisions = [hashlib.sha256(Path(path).read_bytes()).hexdigest() for path in reviewer_files]
        self.scope = digest([head.stdout.hex(), index, evidence, revisions, model])
        self.directory = git_dir / 'review-retries' / guard / self.scope
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.guard = guard

    def run(self, stage, request, review):
        key = digest([stage, request])
        receipt = self.directory / (key + '.json')
        with receipt.with_suffix('.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if receipt.exists():
                checksum, answer = json.loads(receipt.read_text())
                if checksum != digest([self.scope, key, answer]):
                    raise ValueError(f'invalid review receipt: {receipt}')
                print(f'{self.guard} {stage}: reused validated review {key[:12]}', file=sys.stderr)
                return answer
            answer = review()
            temporary = receipt.with_suffix('.tmp')
            temporary.write_text(json.dumps([digest([self.scope, key, answer]), answer]))
            temporary.replace(receipt)
            return answer
