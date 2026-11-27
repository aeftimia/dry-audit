import pytest

from dry_audit import cli, update_hooks


def test_hook_arguments_are_forwarded_and_failure_is_preserved(monkeypatch):
    received = []
    def run(name, arguments):
        received.append((name, arguments))
        return 2
    monkeypatch.setattr(update_hooks, 'run_hook', run)
    monkeypatch.setattr(cli, '__name__', 'dry_audit.cli')
    monkeypatch.setattr(update_hooks.sys, 'argv', ['dry-audit', '--run-hook', 'no-silent-fallbacks',
                                                 '--hook-args', 'scan', '--judge', '.'])
    assert cli.main() == 2
    assert received == [('no-silent-fallbacks', ['scan', '--judge', '.'])]


def test_hook_arguments_without_target_fail(monkeypatch):
    monkeypatch.setattr(update_hooks.sys, 'argv', ['dry-audit', '--hook-args', 'scan'])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
