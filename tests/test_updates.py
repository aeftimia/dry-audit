import json
from pathlib import Path
from types import SimpleNamespace
import subprocess

import pytest

from dry_audit import update_hooks as updates


@pytest.fixture
def source(tmp_path, monkeypatch):
    checkout = tmp_path / updates.SOURCES['dry-audit'][1]
    checkout.mkdir(parents=True)
    calls = []
    answers = {
        ('remote', 'get-url', 'origin'): updates.SOURCES['dry-audit'][0],
        ('status', '--porcelain'): '',
        ('symbolic-ref', '--quiet', '--short', 'HEAD'): 'main',
        ('rev-parse', 'HEAD'): 'a' * 40,
        ('fetch', '--no-tags', 'origin', '+refs/heads/main:refs/remotes/origin/main'): '',
        ('merge-base', '--is-ancestor', 'HEAD', 'origin/main'): '',
        ('merge', '--ff-only', '--no-edit', 'origin/main'): '',
    }

    def git(path, *args, check=True):
        assert path == checkout
        calls.append(args)
        answer = answers[args]
        if isinstance(answer, BaseException):
            raise answer
        if isinstance(answer, int):
            return SimpleNamespace(returncode=answer, stdout='', stderr='test failure')
        return SimpleNamespace(returncode=0, stdout=answer, stderr='')

    monkeypatch.setattr(updates, 'git', git)
    return tmp_path, checkout, calls, answers


def test_fast_forward_and_throttling(source):
    home, checkout, calls, _ = source
    assert updates.ensure_source('dry-audit', home=home) == checkout
    assert ('merge', '--ff-only', '--no-edit', 'origin/main') in calls
    calls.clear()
    updates.ensure_source('dry-audit', home=home)
    assert not any(call[0] == 'fetch' for call in calls)
    updates.ensure_source('dry-audit', home=home, force=True)
    assert any(call[0] == 'fetch' for call in calls)


def test_dirty_checkout_is_not_modified(source, capsys):
    home, checkout, calls, answers = source
    answers['status', '--porcelain'] = ' M source.py'
    assert updates.ensure_source('dry-audit', home=home) == checkout
    assert not any(call[0] in ('fetch', 'merge') for call in calls)
    assert 'local changes' in capsys.readouterr().err


def test_divergence_and_nondefault_branches_are_preserved(source, capsys):
    home, _, calls, answers = source
    answers['merge-base', '--is-ancestor', 'HEAD', 'origin/main'] = 1
    updates.ensure_source('dry-audit', home=home)
    assert not any(call[0] == 'merge' for call in calls)
    assert 'ahead or diverged' in capsys.readouterr().err
    answers['symbolic-ref', '--quiet', '--short', 'HEAD'] = 'work-in-progress'
    updates.ensure_source('dry-audit', home=home, force=True)
    assert 'not on the default branch' in capsys.readouterr().err


def test_network_failure_is_visible_and_returns_the_installed_source(source, capsys):
    home, checkout, _, answers = source
    answers['fetch', '--no-tags', 'origin', '+refs/heads/main:refs/remotes/origin/main'] = subprocess.TimeoutExpired('git', 20)
    assert updates.ensure_source('dry-audit', home=home) == checkout
    assert 'update unavailable' in capsys.readouterr().err
    updates.ensure_source('dry-audit', home=home)
    assert 'update unavailable' in capsys.readouterr().err


def test_missing_installation_wrong_origin_and_corrupt_state_fail(source):
    home, _, _, answers = source
    with pytest.raises(FileNotFoundError):
        updates.ensure_source('no-silent-fallbacks', home=home)
    answers['remote', 'get-url', 'origin'] = 'https://example.invalid/untrusted'
    with pytest.raises(ValueError, match='unexpected origin'):
        updates.ensure_source('dry-audit', home=home)
    answers['remote', 'get-url', 'origin'] = updates.SOURCES['dry-audit'][0]
    state = home / '.cache/hook-source-updates/dry-audit.json'
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps({'unknown': 1}))
    with pytest.raises(ValueError, match='invalid hook update state'):
        updates.ensure_source('dry-audit', home=home)


def test_runner_propagates_scan_failure(monkeypatch):
    monkeypatch.setattr(updates, 'ensure_source', lambda name: Path('/installed/dry-audit'))
    def run(command, **kwargs):
        assert command[1:] == ['/installed/dry-audit/run.py', '--staged', '--check']
        assert kwargs['timeout'] == updates.RUN_TIMEOUT
        return SimpleNamespace(returncode=1)
    monkeypatch.setattr(updates.subprocess, 'run', run)
    assert updates.run_hook('dry-audit', ['--staged', '--check']) == 1


def test_merge_failure_stops_instead_of_running_possibly_partial_code(source):
    home, _, _, answers = source
    answers['merge', '--ff-only', '--no-edit', 'origin/main'] = subprocess.CalledProcessError(1, 'git merge')
    with pytest.raises(subprocess.CalledProcessError):
        updates.ensure_source('dry-audit', home=home)


@pytest.mark.parametrize('name', list(updates.SOURCES))
def test_actual_push_is_picked_up_and_dirty_edits_survive(tmp_path, monkeypatch, capsys, name):
    origin, developer, home = (tmp_path / part for part in ('origin.git', 'developer', 'home'))
    relative = updates.SOURCES[name][1]
    installed = home / relative
    installed.parent.mkdir(parents=True)
    def command(*args):
        return subprocess.run(['git', *map(str, args)], check=True, capture_output=True, text=True, timeout=30)
    command('init', '--bare', '-b', 'main', origin)
    command('clone', origin, developer)
    command('-C', developer, 'config', 'user.name', 'Test')
    command('-C', developer, 'config', 'user.email', 'test@example.invalid')
    command('-C', developer, 'config', 'commit.gpgsign', 'false')
    def publish(value):
        (developer / 'source.txt').write_text(value)
        command('-C', developer, 'add', '.')
        command('-C', developer, 'commit', '-qm', f'Version {value}')
        command('-C', developer, 'push', 'origin', 'main')
    publish('one')
    command('clone', origin, installed)
    monkeypatch.setitem(updates.SOURCES, name, (str(origin), relative, updates.SOURCES[name][2]))
    updates.ensure_source(name, home=home)
    publish('two')
    updates.ensure_source(name, home=home, force=True)
    assert (installed / 'source.txt').read_text() == 'two'
    assert 'updated' in capsys.readouterr().err
    (installed / 'source.txt').write_text('local edit')
    publish('three')
    updates.ensure_source(name, home=home, force=True)
    assert (installed / 'source.txt').read_text() == 'local edit'
    assert 'local changes' in capsys.readouterr().err
