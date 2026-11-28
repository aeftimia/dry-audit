import json
import sys

import pytest

from dry_audit.semantic import candidates, review, review_batches


@pytest.mark.parametrize(('other', 'reviewed'), [
    ('return check(root)', False),
    ('return check(root, strict=True)', True),
    ('root = alternate\n    return check(root)', True),
    ('check = alternate\n    return check(root)', True),
])
def test_only_equivalent_resolved_forwarding_is_omitted(other, reviewed):
    source = {'gate.py': ('def check(root, strict=False):\n    return []\n'
                          'def local(root):\n    problems = check(root)\n'
                          f'def remote(root):\n    {other}\n')}
    assert bool(candidates(source, 'gate.py', 4, 2)) is reviewed


def test_repeated_measurement_through_one_local_helper_is_omitted():
    source = {'probe.py': 'def verify():\n'
                          '    def sample():\n        return backend.generate()\n'
                          '    first = sample()\n    load_other_model()\n    second = sample()\n'}
    assert not candidates(source, 'probe.py', 4, 2)
    rebound = {'probe.py': source['probe.py'].replace('load_other_model()', 'sample = other_sampler')}
    assert candidates(rebound, 'probe.py', 4, 2)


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


@pytest.mark.parametrize(('lookup', 'expected'), [('KINDS[mode]', True), ('KINDS[not mode]', False),
                                                   ('OTHER[mode]', False)])
def test_shared_mapping_has_one_encoding_owner(lookup, expected):
    from dry_audit.semantic import index_computations, shared_lookup_only

    source = {'protocol.py': "KINDS = {True: 'audit', False: 'accept'}\nOTHER = {}\n"
              "def prepare(mode):\n    return dict(kind=KINDS[mode])\n"
              f"def validate(mode):\n    expected = {lookup}\n"}
    groups = index_computations(source)
    assert shared_lookup_only([groups['return dict(kind=KINDS[mode])'], groups[f'expected = {lookup}']]) is expected


def test_missing_shared_obligation_cannot_block(monkeypatch):
    from dry_audit import openai_review

    proposed = dict(id=0, verdict='divergent', reason='The units differ.')
    confirmed = dict(proposed, independently_implements_shared_rule=False,
                     left_expression='groups', right_expression='groups * size')
    replies = iter([[proposed], [confirmed]])
    monkeypatch.setattr(openai_review, 'ask', lambda *args, **kwargs: next(replies))
    pair = [[dict(code='batch = groups')], [dict(code='total = groups * size')]]
    assert review([pair], model='test')[0]['verdict'] == 'independent'


def test_confirmation_must_identify_code_in_each_marked_cluster(monkeypatch):
    from dry_audit import openai_review

    detector = dict(id=0, verdict='same', reason='Both check membership.')
    confirmation = dict(detector, independently_implements_shared_rule=True,
                        left_expression='dirty_paths(root)', right_expression='dirty_paths(root)')
    replies = iter([[detector], [confirmation], [confirmation]])
    monkeypatch.setattr(openai_review, 'ask', lambda *args, **kwargs: next(replies))
    pair = [[dict(code="ROOT = Path.home() / 'out'")], [dict(code='dirty = dirty_paths(root)')]]
    with pytest.raises(ValueError, match='unverifiable left_expression.*after one retry'):
        review([pair], model='test')


def test_stronger_judge_only_repairs_invalid_quote(monkeypatch):
    from dry_audit import openai_review

    detector = dict(id=0, verdict='same', reason='Both check membership.')
    invalid = dict(detector, independently_implements_shared_rule=True,
                   left_expression='absent', right_expression='right')
    valid = dict(invalid, left_expression='left')
    calls = []
    replies = iter([[detector], [invalid], [invalid], [valid]])

    def fake_ask(model, *args, **kwargs):
        calls.append(model)
        return next(replies)

    monkeypatch.setattr(openai_review, 'ask', fake_ask)
    pair = [[dict(code='left')], [dict(code='right')]]
    assert review([pair], model='mini', fallback_model='strong')[0]['verdict'] == 'same'
    assert calls == ['mini', 'mini', 'mini', 'strong']


def test_preflight_rejects_oversized_inputs_and_excess_pairs():
    with pytest.raises(ValueError, match='byte'):
        review_batches([['x'*50000]], 1)
    with pytest.raises(ValueError, match='limit'):
        review_batches([[1], [2]], 1)


def test_judge_reads_cluster_evidence_and_returns_reviewable_proposal():
    pairs = candidates({'a.py': 'x = digest(data)', 'b.py': 'y = file_digest(data)'}, 'a.py', 1, 1)
    judge = """import json, sys
p = json.load(sys.stdin)
assert p['pairs'][0]['clusters'][0][0]['code']
print(json.dumps([dict(id=0, verdict='uncertain', reason='Need the digest definitions.')]))"""
    assert review(pairs, [sys.executable, '-c', judge])[0]['clusters'] == pairs[0]


def test_exact_cluster_alone_returns_the_focus_site_and_all_other_copies_once():
    source = {'a.py': 'x = digest(data)', 'b.py': 'x = digest(data)\nx = digest(data)'}
    pairs = candidates(source, 'b.py', 2, 1)
    assert len(pairs) == 1
    assert [[(u['path'], u['line']) for u in group] for group in pairs[0]] == [
        [('b.py', 2)], [('a.py', 1), ('b.py', 1)]]


@pytest.mark.parametrize('statement, call', [
    ('from .functions import select as choose', 'choose'),
    ('import pkg.functions as helpers', 'helpers.select'),
])
def test_callee_evidence_follows_import_at_each_site(statement, call):
    source = {
        'src/pkg/functions.py': 'def select(data):\n    return data',
        'src/other/functions.py': 'def select(data):\n    return data',
        'src/pkg/probe.py': f'{statement}\nrows = {call}(data)',
        'unrelated.py': f'def shadow({call.split(".")[0]}):\n    rows = {call}(data)',
    }
    pair, = candidates(source, 'src/pkg/probe.py', 2, 1)
    imported, shadowed = pair
    assert [d['path'] for d in imported[0]['callees']] == ['src/pkg/functions.py']
    assert shadowed[0]['callees'] == []


def test_shadowed_module_import_is_not_an_argument_implementation():
    source = {
        'helper.py': 'def choose(data):\n    return data',
        'a.py': 'from helper import choose\nresult = choose(data)\ndef run(choose):\n    result = choose(data)',
    }
    pair, = candidates(source, 'a.py', 4, 1)
    assert pair[0][0]['callees'] == []
    assert pair[1][0]['callees'][0]['path'] == 'helper.py'


def test_launcher_edits_alone_do_not_schedule_pre_commit_pairs():
    from dry_audit.semantic import changed_candidates

    original = {'probe.py': 'tasks = select(rows, limit=12)',
                'train.py': 'tasks = select(rows, limit=24)',
                'run.sh': '#!/bin/bash\n# deadline: 10\n# Replay held-out draws.\n'
                          'log bootstrap\npython probe.py \\\n    --limit 12\n'}
    script = original['run.sh']
    logging = original | {'run.sh': script.replace('deadline: 10', 'deadline: 20').replace('log bootstrap', 'log install')}
    assert not changed_candidates(original, logging, 2)
    assert not changed_candidates(original, original | {'run.sh': script.replace('--limit 12', '--limit 24')}, 2)
    assert not changed_candidates(original, original | {'run.sh': script.replace('held-out draws', 'training draws')}, 2)


def test_evidence_includes_the_guard_after_settings_extraction():
    from dry_audit.semantic import index_computations

    source = {'launch.py': 'def launch(root):\n'
                           '    settings = driver_settings(os.environ)\n'
                           '    prepare(root)\n'
                           '    with lock(root):\n'
                           '        record, problems = checked_launch_record(root, settings=settings)\n'
                           '        if problems:\n'
                           '            raise ValueError(problems)\n'
                           "        settings = record['settings']\n"}
    site, = index_computations(source)['settings = driver_settings(os.environ)']
    assert 'checked_launch_record(root, settings=settings)' in site['context']
    assert 'raise ValueError(problems)' in site['context']
    assert "settings = record['settings']" in site['context']


def test_replay_evidence_includes_selection_definition_and_launcher_contract():
    sources = {'probe.py': 'from tasks import choose\nitems = choose(tasks, limit)',
               'trainer.py': 'items = balanced(tasks, limit)',
               'tasks.py': 'def choose(tasks, limit):\n    return tasks[:limit]',
               'run.sh': '# Replay the training evaluation\npython probe.py'}
    pairs = candidates(sources, 'probe.py', 2, 3)
    rows = [u for pair in pairs for group in pair for u in group if u['path'] == 'probe.py']
    assert rows and all('return tasks[:limit]' in u['callees'][0]['source'] for u in rows)
    assert rows[0]['launchers'][0]['header'][0] == '# Replay the training evaluation'


def test_full_scan_sees_the_current_caller_contract_with_unchanged_statements():
    from dry_audit.semantic import changed_candidates

    source = {'trial.py': 'def sample(tasks):\n    """Explore a sample."""\n    return tasks[:12]',
              'baseline.py': 'def evaluate(tasks):\n    return stratify(tasks, 12)'}
    after = dict(source, **{'trial.py': source['trial.py'].replace('Explore a sample.',
                                                                  'Replay the baseline evaluation.')})
    assert not changed_candidates(source, after, 1)
    pair, = changed_candidates({}, after, 1)
    caller, = [site for group in pair for site in group if site['path'] == 'trial.py']
    assert caller['scope_doc'] == 'Replay the baseline evaluation.'
