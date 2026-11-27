import json
import sys

import pytest

from dry_audit.semantic import candidates, review


def test_statement_retrieval_groups_equivalent_copies_and_includes_module_scope():
    source = {'probe.py': "tasks = select_tasks('evaluation', limit=12)",
              'trainer.py': "def before():\n    tasks = stratified_limit(evaluation_tasks(), limit)",
              'copy.py': "def run():\n    tasks = stratified_limit(evaluation_tasks(), limit)",
              'logging.py': "trace = open(log_path)"}
    pairs = candidates(source, 'probe.py', 1, 1)
    assert len(pairs) == 1
    assert sorted(len(group) for group in pairs[0]) == [1, 2]
    assert {u['path'] for group in pairs[0] for u in group} == {'probe.py', 'trainer.py', 'copy.py'}
    assert any(u['scope'] == '<module>' for group in pairs[0] for u in group)


@pytest.mark.parametrize('rows', [[], [{'id': 0, 'verdict': 'yes', 'reason': 'same'}],
                                  [{'id': False, 'verdict': 'same', 'reason': 'same'}]])
def test_invalid_verdict_is_an_error(rows):
    command = [sys.executable, '-c', 'import sys; print(sys.argv[1])', json.dumps(rows)]
    with pytest.raises(ValueError):
        review([[[], []]], command)


def test_judge_reads_cluster_evidence_and_returns_reviewable_proposal():
    pairs = candidates({'a.py': 'x = digest(data)', 'b.py': 'y = file_digest(data)'}, 'a.py', 1, 1)
    judge = """import json, sys
p = json.load(sys.stdin)
assert p['pairs'][0]['clusters'][0][0]['code']
print(json.dumps([dict(id=0, verdict='uncertain', reason='Need the digest definitions.')]))"""
    assert review(pairs, [sys.executable, '-c', judge])[0]['clusters'] == pairs[0]
