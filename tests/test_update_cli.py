from pathlib import Path

from dry_audit import update_hooks


def test_force_updates_both_sources_without_names(monkeypatch, capsys):
    calls = []
    def ensure(name, *, force):
        calls.append((name, force))
        return Path('/installed') / name
    monkeypatch.setattr(update_hooks, 'ensure_source', ensure)
    monkeypatch.setattr(update_hooks.sys, 'argv', ['update-hooks', '--force'])
    update_hooks.main()
    assert calls == [(name, True) for name in update_hooks.SOURCES]
    assert '/installed/dry-audit' in capsys.readouterr().out
