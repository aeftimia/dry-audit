from concurrent.futures import ThreadPoolExecutor
import subprocess
import sqlite3

import pytest

from dry_audit import review_cache
from dry_audit.review_cache import ReviewCache


def test_cache_preserves_denials_reviewer_identity_and_failures(tmp_path):
    subprocess.run(['git', 'init', '-q', tmp_path], check=True)
    policy = tmp_path / 'policy'
    policy.write_text('criteria')
    def receipts(model='judge'):
        return ReviewCache(tmp_path, 'test', [policy], model)
    calls = []
    def review():
        calls.append(1)
        return ['deny']
    with ThreadPoolExecutor(4) as pool:
        answers = list(pool.map(lambda _: receipts().run('one', [1, 2], review), range(4)))
    assert answers == [['deny']] * 4 and len(calls) == 1
    with pytest.raises(RuntimeError):
        receipts().run('one', [2, 1], lambda: (_ for _ in ()).throw(RuntimeError()))
    receipts().run('one', [2, 1], review)
    receipts('other').run('one', [1, 2], review)
    policy.write_text('revised')
    receipts().run('one', [1, 2], review)
    subprocess.run(['git', 'add', 'policy'], cwd=tmp_path, check=True)
    subprocess.run(['git', '-c', 'user.name=test', '-c', 'user.email=test@example.org',
                    'commit', '-qm', 'policy'], cwd=tmp_path, check=True)
    current = receipts()
    current.run('one', [1, 2], review)
    assert len(calls) == 4
    with sqlite3.connect(current.database) as db:
        db.execute("UPDATE reviews SET answer='true'")
    with pytest.raises(ValueError, match='invalid cached review'):
        current.run('one', [1, 2], review)


def test_lru_across_worktrees_and_nested_mapping_order(tmp_path, monkeypatch):
    root, peer = tmp_path/'repo', tmp_path/'peer'
    subprocess.run(['git', 'init', '-q', root], check=True)
    subprocess.run(['git', '-c', 'user.name=test', '-c', 'user.email=test@example.org',
                    'commit', '--allow-empty', '-qm', 'baseline'], cwd=root, check=True)
    subprocess.run(['git', 'worktree', 'add', '--detach', peer], cwd=root, check=True)
    monkeypatch.setattr(review_cache, 'MAX_ENTRIES', 2)
    first = ReviewCache(root, 'test', [__file__], 'model')
    second = ReviewCache(peer, 'test', [__file__], 'model')
    a = [{'b': 2, 'a': {'z': 3, 'x': 1}}, {'id': 2}]
    reordered = [{'a': {'x': 1, 'z': 3}, 'b': 2}, {'id': 2}]
    calls = []
    def check(cache, request):
        return cache.run('review', request, lambda: calls.append(1) or len(calls))
    assert check(first, a) == 1
    assert check(first, ['evict me']) == 2
    assert check(second, reordered) == 1
    assert check(second, list(reversed(a))) == 3
    assert check(first, a) == 1
    assert check(first, ['evict me']) == 4
