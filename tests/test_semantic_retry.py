import fcntl

import pytest

from dry_audit import openai_review, retry
from test_semantic_hook import git


@pytest.fixture
def staged(tmp_path, monkeypatch):
    git(tmp_path, 'init', '-q')
    for name in ('a.py', 'b.py'):
        (tmp_path / name).write_text('total = price * quantity\n')
    git(tmp_path, 'add', '.')
    monkeypatch.setenv('OPENAI_API_KEY', 'offline-test-only')
    monkeypatch.setattr(retry, 'version', lambda name: 'test-release')
    def answer(model, instruction, evidence, **kwargs):
        return [dict(id=item['id'], verdict='same', reason='Both compute total price.',
                     independently_implements_shared_rule=True, left_expression='price * quantity',
                     right_expression='price * quantity') for item in evidence]
    monkeypatch.setattr(openai_review, 'ask', answer)
    return ['--root', str(tmp_path), '--block', 'same', 'divergent']


def test_second_attempt_acknowledges_once_without_semantic_review(staged, monkeypatch, capsys):
    assert retry.main(staged) == 1
    output = capsys.readouterr().out
    assert 'Semantic DRY same' in output and 'Retrying the identical commit' in output
    with monkeypatch.context() as context:
        context.setattr(retry.semantic_hook, 'main', lambda args: pytest.fail('review reran'))
        assert retry.main(staged) == 0
        assert 'Acknowledged' in capsys.readouterr().out
    assert retry.main(staged) == 1


@pytest.mark.parametrize('changed', ['index', 'head', 'version', 'args', 'worktree'])
def test_changed_snapshot_or_policy_requires_first_attempt(staged, tmp_path, monkeypatch, changed):
    git(tmp_path, 'commit', '--allow-empty', '--only', '-qm', 'initial')
    assert retry.main(staged) == 1
    if changed == 'index':
        (tmp_path / 'notes.txt').write_text('unrelated staged content')
        git(tmp_path, 'add', 'notes.txt')
    elif changed == 'head':
        git(tmp_path, 'commit', '--allow-empty', '--only', '-qm', 'another baseline')
    elif changed == 'version':
        monkeypatch.setattr(retry, 'version', lambda name: 'next-release')
    elif changed == 'args':
        staged.extend(['--workers', '1'])
    else:
        peer = tmp_path / 'peer'
        git(tmp_path, 'worktree', 'add', '--detach', str(peer), 'HEAD')
        for name in ('a.py', 'b.py'):
            (peer / name).write_bytes((tmp_path / name).read_bytes())
        git(peer, 'add', '.')
        staged[1] = str(peer)
    assert retry.main(staged) == 1


def test_missing_credentials_malformed_verdict_and_concurrent_review_block(staged, tmp_path, monkeypatch):
    path = tmp_path / '.git' / 'semantic-dry-retry'
    with path.open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with pytest.raises(RuntimeError, match='Another semantic review'):
            retry.main(staged)
    assert not path.read_text()
    with monkeypatch.context() as context:
        context.setattr(openai_review, 'ask', lambda *a, **kw: [])
        with pytest.raises(ValueError, match='one verdict per pair'):
            retry.main(staged)
    assert not path.read_text()
    assert retry.main(staged) == 1
    monkeypatch.delenv('OPENAI_API_KEY')
    with pytest.raises(RuntimeError, match='OPENAI_API_KEY'):
        retry.main(staged)
    assert not path.read_text()


def test_index_change_during_review_cannot_create_receipt(staged, tmp_path, monkeypatch):
    def changed(args):
        (tmp_path / 'notes.txt').write_text('changed during review')
        git(tmp_path, 'add', 'notes.txt')
        return 1
    monkeypatch.setattr(retry.semantic_hook, 'main', changed)
    with pytest.raises(RuntimeError, match='changed during semantic review'):
        retry.main(staged)
    assert not (tmp_path / '.git' / 'semantic-dry-retry').read_text()
