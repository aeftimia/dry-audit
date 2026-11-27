import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from dry_audit.scanner import read_repository


def git(root, *args):
    return subprocess.run(['git', *args], cwd=root, check=True, capture_output=True, text=True, timeout=30).stdout


@pytest.fixture
def repository(tmp_path):
    git(tmp_path, 'init', '-q')
    git(tmp_path, 'config', 'user.name', 'Test')
    git(tmp_path, 'config', 'user.email', 'test@example.invalid')
    git(tmp_path, 'config', 'commit.gpgsign', 'false')
    (tmp_path / 'a.py').write_text('LIMIT = 8123\n')
    git(tmp_path, 'add', 'a.py')
    git(tmp_path, 'commit', '-qm', 'Initial policy')
    return tmp_path


def hook(root):
    environment = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / 'src'))
    return subprocess.run([sys.executable, '-m', 'dry_audit', '--root', str(root), '--staged', '--new-only',
                           '--check', '--json'], capture_output=True, text=True, env=environment, timeout=30)


def test_hook_reads_staged_content_even_when_working_copy_was_fixed(repository):
    (repository / 'b.py').write_text('LIMIT = 8123\n')
    git(repository, 'add', 'b.py')
    (repository / 'b.py').write_text('from a import LIMIT\n')
    done = hook(repository)
    assert done.returncode == 1, done.stderr
    assert len(json.loads(done.stdout)['findings']) == 1
    git(repository, 'add', 'b.py')
    assert hook(repository).returncode == 0


def test_existing_findings_are_not_new_but_an_extra_copy_is(repository):
    (repository / 'b.py').write_text('LIMIT = 8123\n')
    git(repository, 'add', 'b.py')
    git(repository, 'commit', '-qm', 'Existing duplicate fixture')
    (repository / 'a.py').write_text('# line shift\nLIMIT = 8123\n')
    git(repository, 'add', 'a.py')
    done = hook(repository)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)['existing_candidates'] == 1
    (repository / 'c.py').write_text('LIMIT = 8123\n')
    git(repository, 'add', 'c.py')
    assert hook(repository).returncode == 1


def test_first_commit_has_empty_baseline(tmp_path):
    git(tmp_path, 'init', '-q')
    for name in ('a.py', 'b.py'):
        (tmp_path / name).write_text('LIMIT = 8123\n')
    git(tmp_path, 'add', '.')
    assert hook(tmp_path).returncode == 1


def test_untracked_and_unstaged_errors_do_not_enter_index_scan(repository):
    (repository / 'a.py').write_text('invalid(')
    (repository / 'untracked.py').write_text('invalid(')
    assert hook(repository).returncode == 0
    git(repository, 'add', 'a.py')
    done = hook(repository)
    assert done.returncode != 0 and 'SyntaxError' in done.stderr


def test_deletion_removes_duplication_and_index_rename_keeps_contents(repository):
    (repository / 'b.py').write_text('LIMIT = 8123\n')
    git(repository, 'add', 'b.py')
    git(repository, 'commit', '-qm', 'Existing duplicate fixture')
    git(repository, 'rm', 'b.py')
    git(repository, 'mv', 'a.py', 'renamed.py')
    sources, _ = read_repository(repository, staged=True)
    assert sources == {'renamed.py': 'LIMIT = 8123\n'}
    assert hook(repository).returncode == 0


def test_staged_and_historical_symlinks_are_rejected(repository):
    (repository / 'link.py').symlink_to('a.py')
    git(repository, 'add', 'link.py')
    with pytest.raises(ValueError, match='symlink'):
        read_repository(repository, staged=True)
    git(repository, 'commit', '-qm', 'Symlink fixture')
    with pytest.raises(ValueError, match='symlink'):
        read_repository(repository, revision='HEAD')


def test_unresolved_index_conflicts_fail(repository):
    sha = git(repository, 'rev-parse', 'HEAD:a.py').strip()
    entries = ''.join(f'100644 {sha} {stage}\tconflict.py\n' for stage in (1, 2, 3))
    subprocess.run(['git', 'update-index', '--index-info'], cwd=repository, input=entries,
                   text=True, check=True, capture_output=True, timeout=30)
    with pytest.raises(ValueError, match='unresolved index conflict'):
        read_repository(repository, staged=True)
