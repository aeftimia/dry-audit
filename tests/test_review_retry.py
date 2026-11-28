from concurrent.futures import ThreadPoolExecutor
import subprocess

import pytest

from dry_audit.review_retry import RetryReceipts


def test_resume_preserves_denials_scopes_and_failures(tmp_path):
    subprocess.run(['git', 'init', '-q', tmp_path], check=True)
    policy = tmp_path / 'policy'
    policy.write_text('criteria')
    def receipts(model='judge'):
        return RetryReceipts(tmp_path, 'test', ['snapshot'], [policy], model)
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
    current = receipts()
    current.run('one', [1, 2], review)
    assert len(calls) == 5
    receipt, = current.directory.glob('*.json')
    receipt.write_text('["wrong", ["allow"]]')
    with pytest.raises(ValueError, match='invalid review receipt'):
        current.run('one', [1, 2], review)
