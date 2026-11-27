from pathlib import Path
from types import SimpleNamespace
import subprocess

import pytest

from dry_audit import update_hooks as updates


@pytest.fixture
def managed(tmp_path, monkeypatch):
    tools = tmp_path / 'tools'
    interpreter = tools / 'dry-audit/bin/python'
    interpreter.parent.mkdir(parents=True)
    interpreter.touch()
    module = tmp_path / 'installed.py'
    module.write_text('# installed source\n')
    calls = []
    status = {'code': 0, 'error': None}
    def command(arguments, *, check=True):
        calls.append(arguments)
        if arguments == ['uv', 'tool', 'dir']:
            return SimpleNamespace(stdout=str(tools), stderr='', returncode=0)
        if arguments == ['uv', 'tool', 'upgrade', 'dry-audit']:
            if status['error'] is not None:
                raise status['error']
            return SimpleNamespace(stdout='', stderr='upgrade diagnostic', returncode=status['code'])
        assert arguments[0] == str(interpreter)
        assert arguments[-1] == 'dry_audit.update_hooks'
        return SimpleNamespace(stdout=str(module), stderr='', returncode=0)
    monkeypatch.setattr(updates, 'command', command)
    return tools, module, calls, status


def test_uv_owns_upgrading_and_the_tool_interpreter_locates_source(managed):
    tools, module, calls, _ = managed
    assert updates.managed_source('dry-audit') == (module, [str(tools / 'dry-audit/bin/dry-audit')])
    assert ['uv', 'tool', 'upgrade', 'dry-audit'] in calls
    assert not any(call[0] == 'git' for call in calls)


@pytest.mark.parametrize('timeout', [False, True])
def test_unavailable_upgrade_is_visible_and_uses_installed_tool(managed, capsys, timeout):
    _, module, _, status = managed
    status['code'] = 1
    if timeout:
        status['error'] = subprocess.TimeoutExpired('uv', updates.UPDATE_TIMEOUT)
    assert updates.managed_source('dry-audit')[0] == module
    assert 'running the installed tool' in capsys.readouterr().err


def test_missing_installation_or_module_fails(managed):
    tools, module, _, _ = managed
    module.unlink()
    with pytest.raises(FileNotFoundError, match='module is missing'):
        updates.managed_source('dry-audit')
    (tools / 'dry-audit/bin/python').unlink()
    with pytest.raises(FileNotFoundError, match='not installed'):
        updates.managed_source('dry-audit')


@pytest.mark.parametrize(('dirty', 'ahead'), [(' M code.py', '0'), ('', '1')])
def test_developer_edits_are_explicit_and_never_mutated(tmp_path, monkeypatch, capsys, dirty, ahead):
    _, relative, source, runner = updates.SOURCES['dry-audit']
    checkout = tmp_path / relative
    module = checkout / source
    module.parent.mkdir(parents=True)
    module.write_text('# local edit\n')
    monkeypatch.setattr(updates.Path, 'home', lambda: tmp_path)
    def command(arguments, *, check=True):
        answers = {('status', '--porcelain'): dirty, ('rev-list', '--count', 'origin/main..HEAD'): ahead}
        assert arguments[:3] == ['git', '-C', str(checkout)]
        return SimpleNamespace(stdout=answers[tuple(arguments[3:])], stderr='', returncode=0)
    monkeypatch.setattr(updates, 'command', command)
    assert updates.selected_source('dry-audit') == (module, [updates.sys.executable, str(checkout / runner)])
    assert module.read_text() == '# local edit\n'
    assert 'using local development edits' in capsys.readouterr().err


def test_runner_propagates_failure_and_refreshes_its_own_package(monkeypatch):
    calls = []
    monkeypatch.setattr(updates, 'managed_source', lambda name: calls.append(name))
    monkeypatch.setattr(updates, 'selected_source', lambda name: (Path('/module.py'), ['/installed/scanner']))
    def run(command, **kwargs):
        assert command == ['/installed/scanner', '--check']
        assert kwargs['timeout'] == updates.RUN_TIMEOUT
        return SimpleNamespace(returncode=2)
    monkeypatch.setattr(updates.subprocess, 'run', run)
    assert updates.run_hook('no-silent-fallbacks', ['--check']) == 2
    assert calls == ['dry-audit']


def test_update_command_defaults_to_both_sources(monkeypatch, capsys):
    calls = []
    def source(name):
        calls.append(name)
        return Path('/installed') / name
    monkeypatch.setattr(updates, 'source_module', source)
    monkeypatch.setattr(updates.sys, 'argv', ['update-hooks'])
    updates.main()
    assert calls == list(updates.SOURCES)
    assert '/installed/dry-audit' in capsys.readouterr().out


def test_real_commit_hook_inspects_foreign_checkout_and_preserves_consumers_partial_index(tmp_path):
    import os
    import shlex
    import sys

    developer = tmp_path / 'developer'
    consumer = tmp_path / 'consumer'
    def git(root, *args):
        return subprocess.run(['git', '-c', 'user.name=Tester', '-c', 'user.email=test@example.com', *args],
                              cwd=root, check=True, capture_output=True, text=True, timeout=20)
    for root, filename in [(developer, 'module.py'), (consumer, 'selected.py')]:
        root.mkdir()
        git(root, 'init', '-q')
        (root / filename).write_text('first\n')
        git(root, 'add', '.')
        git(root, 'commit', '-qm', 'initial')
    git(developer, 'update-ref', 'refs/remotes/origin/main', 'HEAD')
    (consumer / 'selected.py').write_text('second\n')
    # If the consumer blob is absent from the other checkout, the old git
    # status fails outright. Supply the blob to reproduce the false-dirty case.
    git(developer, 'hash-object', '-w', str(consumer / 'selected.py'))
    (consumer / 'excluded.py').write_text('should remain staged separately\n')
    git(consumer, 'add', 'excluded.py')

    source = Path(updates.__file__).resolve().parents[1]
    body = tmp_path / 'hook.py'
    body.write_text("""import os, subprocess, sys
from pathlib import Path
from dry_audit import update_hooks as u
repo = Path(sys.argv[1])
assert Path(os.environ['GIT_INDEX_FILE']).is_absolute()
u.SOURCES['dry-audit'] = ('unused', str(repo), 'module.py', 'development-runner.py')
def inspect(command):
    return subprocess.run(command, capture_output=True, text=True, check=True, timeout=10).stdout
# Reproduce the original false dirty result. --no-optional-locks prevents
# this demonstration from refreshing the consumer's index in the wrong tree.
assert inspect(['git', '--no-optional-locks', '-C', str(repo), 'status', '--porcelain'])
scanner = "import subprocess; assert subprocess.check_output(['git','diff','--cached','--name-only'], text=True).splitlines() == ['selected.py']"
u.managed_source = lambda name: (repo/'module.py', [sys.executable, '-c', scanner])
raise SystemExit(u.run_hook('dry-audit', []))
""")
    hook = consumer / '.git/hooks/pre-commit'
    hook.write_text('#!/bin/sh\nexec ' + shlex.join([sys.executable, str(body), str(developer)]) + '\n')
    hook.chmod(0o755)
    proc = subprocess.run(['git', '-c', 'user.name=Tester', '-c', 'user.email=test@example.com',
                           'commit', '--only', '-qm', 'selected change', '--', 'selected.py'], cwd=consumer,
                          env=os.environ | {'PYTHONPATH': str(source)}, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    assert git(consumer, 'diff', '--cached', '--name-only').stdout.splitlines() == ['excluded.py']
    assert git(developer, 'status', '--porcelain').stdout == ''
