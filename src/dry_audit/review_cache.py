"""Bounded, repository-local cache of validated model reviews."""
from contextlib import closing
import fcntl
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys


MAX_ENTRIES = 1024  # per guard across this repository's worktrees
LOCK_STRIPES = 64


def digest(value):
    encoded = json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


class ReviewCache:
    def __init__(self, root, guard, reviewer_files, model):
        git_dir = subprocess.run(['git', 'rev-parse', '--path-format=absolute', '--git-common-dir'],
                                 cwd=root, check=True, capture_output=True, text=True, timeout=30).stdout.rstrip('\n')
        revisions = [hashlib.sha256(Path(path).read_bytes()).hexdigest() for path in reviewer_files]
        self.reviewer = digest([model, revisions])
        self.guard = guard
        self.directory = Path(git_dir) / 'review-cache' / guard
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.database = self.directory / 'reviews.sqlite3'
        with closing(sqlite3.connect(self.database, timeout=30)) as db:
            db.execute('CREATE TABLE IF NOT EXISTS reviews (key TEXT UNIQUE, answer TEXT, checksum TEXT)')

    def key(self, stage, request):
        return digest([self.reviewer, stage, request])

    def keys(self):
        """Planning hint only. run() rechecks existence and integrity under the lock."""
        with closing(sqlite3.connect(self.database, timeout=30)) as db:
            return {row[0] for row in db.execute('SELECT key FROM reviews')}

    def run(self, stage, request, review):
        key = self.key(stage, request)
        stripe = int(key[:8], 16) % LOCK_STRIPES
        with (self.directory / f'{stripe}.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with closing(sqlite3.connect(self.database, timeout=30)) as db:
                # A hit moves to the newest rowid. Release the database write lock before a model call.
                with db:
                    db.execute('BEGIN IMMEDIATE')
                    hit = db.execute('SELECT answer, checksum FROM reviews WHERE key=?', (key,)).fetchone()
                    if hit is not None:
                        encoded, checksum = hit
                        if checksum != digest([key, encoded]):
                            raise ValueError(f'invalid cached review in {self.database} for {key}')
                        db.execute('INSERT OR REPLACE INTO reviews VALUES (?, ?, ?)', (key, encoded, checksum))
                        print(f'{self.guard} {stage}: cache hit {key[:12]}', file=sys.stderr)
                        return json.loads(encoded)
                print(f'{self.guard} {stage}: cache miss {key[:12]}', file=sys.stderr)
                answer = review()
                encoded = json.dumps(answer, allow_nan=False)
                with db:
                    db.execute('INSERT INTO reviews VALUES (?, ?, ?)', (key, encoded, digest([key, encoded])))
                    db.execute('DELETE FROM reviews WHERE rowid IN '
                               '(SELECT rowid FROM reviews ORDER BY rowid DESC LIMIT -1 OFFSET ?)', (MAX_ENTRIES,))
                return answer
