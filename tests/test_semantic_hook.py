"""Exercise the production hook against real staged Git blobs with a local judge."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from dry_audit.semantic import changed_candidates


SOURCE = Path(__file__).resolve().parents[1] / 'src'
JUDGE = """import json, sys
p = json.load(sys.stdin)
assert all('clusters' in item for item in p['pairs'])
print(json.dumps([dict(id=item['id'], verdict='divergent', reason='The prefix omits balanced groups.')
                  for item in p['pairs']]))"""


def git(root, *args):
    return subprocess.run(['git', '-c', 'user.name=Tester', '-c', 'user.email=test@example.com',
                           *args], cwd=root, check=True, capture_output=True, text=True, timeout=10)


def hook(root, *args, judge=JUDGE):
    return subprocess.run([sys.executable, '-m', 'dry_audit', '--semantic-hook', '--root', str(root),
                           *args, '--judge', sys.executable, '-c', judge],
                          env=os.environ | {'PYTHONPATH': str(SOURCE)}, text=True, capture_output=True, timeout=30)


def test_staged_hook_uses_unmodified_neighbor_and_reports_actionable_locations(tmp_path):
    git(tmp_path, 'init', '-q')
    (tmp_path / 'train.py').write_text('tasks = balanced_select(dataset)\n')
    git(tmp_path, 'add', '.')
    git(tmp_path, 'commit', '-qm', 'baseline')
    (tmp_path / 'replay.py').write_text('tasks = dataset[:count]\n')
    git(tmp_path, 'add', 'replay.py')
    # Both on-disk files now disagree with the complete index used by the hook.
    (tmp_path / 'train.py').unlink()
    (tmp_path / 'replay.py').write_text('pass\n')
    warn = hook(tmp_path)
    assert warn.returncode == 0, warn.stderr
    assert 'Semantic DRY divergent' in warn.stdout and 'replay.py:1' in warn.stdout and 'train.py:1' in warn.stdout
    block = hook(tmp_path, '--block', 'divergent')
    assert block.returncode == 1 and 'prefix omits' in block.stdout, block.stderr
    same = hook(tmp_path, '--block', 'same', 'divergent',
                judge=JUDGE.replace("verdict='divergent'", "verdict='same'"))
    assert same.returncode == 1 and 'Semantic DRY same' in same.stdout, same.stderr
    shared = hook(tmp_path, '--block', 'same', 'divergent',
                  judge=JUDGE.replace("verdict='divergent'", "verdict='independent'"))
    assert shared.returncode == 0, shared.stderr
    malformed = hook(tmp_path, '--report-only', judge='print("[]")')
    assert malformed.returncode != 0 and 'one verdict per pair' in malformed.stderr


def test_old_copies_and_shifted_lines_have_no_model_cost_but_another_copy_triggers(tmp_path):
    git(tmp_path, 'init', '-q')
    for name in ('a.py', 'b.py'):
        (tmp_path / name).write_text('items = digest(data)\n')
    git(tmp_path, 'add', '.')
    assert hook(tmp_path, '--block', 'divergent').returncode == 1  # unborn HEAD
    git(tmp_path, 'commit', '-qm', 'baseline')
    (tmp_path / 'a.py').write_text('\nitems = digest(data)\n')
    (tmp_path / 'test_x.py').write_text('items = digest(data)\n')
    git(tmp_path, 'add', '.')
    skipped = hook(tmp_path, judge='raise Exception("must not call judge")')
    assert skipped.returncode == 0 and 'no new candidate' in skipped.stdout, skipped.stderr
    (tmp_path / 'c.py').write_text('items = digest(data)\n')
    git(tmp_path, 'add', '.')
    fresh = hook(tmp_path, '--block', 'divergent')
    assert fresh.returncode == 1 and 'c.py:1' in fresh.stdout
    assert '1 new candidate' in fresh.stdout


def test_callee_edit_selects_its_new_code_and_removed_explanation_alone_selects_nothing():
    original = {'a.py': 'from helper import digest\nitems = digest(data)  # dry-ok: b.py::<module> — independent fixture',
                'b.py': 'items = digest(data)', 'helper.py': 'def digest(data):\n    return data'}
    changed = changed_candidates(original, original | {'helper.py': 'def digest(data):\n    return list(data)'}, 2)
    assert changed and all(any(u['path'] == 'helper.py' for g in p for u in g) for p in changed)
    without_comment = original | {'a.py': 'from helper import digest\nitems = digest(data)'}
    assert not changed_candidates(original, without_comment, 2)


def test_changed_enclosing_condition_leaves_unchanged_statements_to_full_scan():
    source = {'a.py': 'def fee(x):\n    if x > 0:\n        return x * 2',
              'b.py': 'def double(x):\n    return x * 2'}
    edited = source | {'a.py': source['a.py'].replace('x > 0', 'x < 0')}
    assert not changed_candidates(source, edited, 12)
    pair, = changed_candidates({}, edited, 12)
    assert {site['path'] for cluster in pair for site in cluster} == set(source)


def test_new_code_only_keeps_old_neighbors_and_excludes_old_pairs(tmp_path):
    git(tmp_path, 'init', '-q')
    path = tmp_path / 'total.py'
    path.write_text('net = value * rate\ntax = value * rate\n')
    git(tmp_path, 'add', '.')
    git(tmp_path, 'commit', '-qm', 'baseline')
    path.write_text('# adjusted formatting\nnet = (value * rate)\ntax = value * rate\n')
    git(tmp_path, 'add', '.')
    args = ['--block', 'divergent']
    empty = hook(tmp_path, *args, judge='raise AssertionError("unexpected review")')
    assert empty.returncode == 0 and 'no new candidate pairs' in empty.stdout
    with path.open('a') as out:
        out.write('gross = value * rate\n')
    git(tmp_path, 'add', '.')
    result = hook(tmp_path, *args)
    assert result.returncode == 1 and 'reviewed 2 new candidate pairs' in result.stdout
    findings = [line for line in result.stdout.splitlines() if line.startswith('Semantic DRY divergent at')]
    assert len(findings) == 2 and all('total.py:4' in line for line in findings)


def test_new_code_only_counts_additional_copies_and_edited_statements():
    before = {'cost.py': 'x = rate * price\ny = rate * price\n'}
    copied = {'cost.py': before['cost.py'] + 'x = rate * price\n'}
    pairs = changed_candidates(before, copied, 12)
    assert any(a[0]['code'] == b[0]['code'] == 'x = rate * price' for a, b in pairs)
    assert not changed_candidates(copied, before, 12)
    edited = {'cost.py': before['cost.py'].replace('y = rate * price', 'y = rate * price + fee')}
    pair, = changed_candidates(before, edited, 12)
    assert {group[0]['code'] for group in pair} == {'x = rate * price', 'y = rate * price + fee'}


def test_pair_quota_reports_omissions_and_checks_reviewed_pairs(tmp_path):
    git(tmp_path, 'init', '-q')
    (tmp_path / 'a.py').write_text('value = digest(data)\nitems = digest(rows)\nresult = digest(items)\n')
    git(tmp_path, 'add', '.')
    limited = hook(tmp_path, '--max-pairs', '1', '--block', 'divergent')
    assert limited.returncode == 1, limited.stderr
    assert '2 of 3 candidate pairs will go unreviewed' in limited.stdout
    assert '1 new candidate' in limited.stdout and 'a.py::<module>' in limited.stdout


def test_full_scan_on_clean_checkout_previews_and_reviews_existing_pairs(tmp_path):
    git(tmp_path, 'init', '-q')
    (tmp_path / 'prices.py').write_text('net = price * units\ngross = price * units\n')
    git(tmp_path, 'add', '.')
    git(tmp_path, 'commit', '-qm', 'baseline')
    assert 'no new candidate pairs' in hook(tmp_path).stdout

    command = [sys.executable, '-m', 'dry_audit.semantic', '--root', str(tmp_path), '--full-scan']
    def run(*args):
        return subprocess.run([*command, *args], capture_output=True, text=True, timeout=30,
                              env=os.environ | {'PYTHONPATH': str(SOURCE)})
    preview = run('--revision', 'HEAD')
    assert preview.returncode == 0 and len(json.loads(preview.stdout)['pairs']) == 1
    reviewed = run('--staged', '--judge', sys.executable, '-c', JUDGE)
    assert reviewed.returncode == 0 and json.loads(reviewed.stdout)['verdicts'][0]['verdict'] == 'divergent'
    assert run('--line', '1').returncode == 2


@pytest.mark.parametrize('argv', [('--neighbors', '0'), ('--max-pairs', '0')])
def test_invalid_limits_fail_even_before_a_commit(tmp_path, argv):
    git(tmp_path, 'init', '-q')
    assert hook(tmp_path, *argv).returncode == 2
