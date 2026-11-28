from contextlib import contextmanager
from threading import Event, Lock

import pytest

from dry_audit import semantic, semantic_comments


def examples(count):
    sources = {'peer.py': 'def training(data):\n    return train(data)\n'}
    peer = dict(path='peer.py', line=2, scope='training', code='return train(data)')
    pairs = []
    for index in range(count):
        path = f'replay_{index}.py'
        sources[path] = '# dry-ok: peer.py::training | These draws come from the holdout.\nrows = heldout(data)\n'
        site = dict(path=path, line=2, scope='<module>', code='rows = heldout(data)')
        pairs.append([[site], [peer]])
    return pairs, sources


def findings(batch):
    return [dict(id=i, clusters=pair, verdict='divergent', reason=pair[0][0]['path'])
            for i, pair in enumerate(batch)]


def decisions(batch):
    # A judge may return decisions in any order. Attach each finding to its own sites.
    return [dict(id=request['id'], accepted=True, reason=request['finding']) for request in reversed(batch)]


def test_warm_judgments_preserve_findings_order_and_explanations(tmp_path, monkeypatch):
    import subprocess
    from dry_audit.review_cache import ReviewCache

    subprocess.run(['git', 'init', '-q', tmp_path], check=True)
    cache = ReviewCache(tmp_path, 'semantic', [__file__], 'fixture')
    pairs, sources = examples(6)
    calls = []
    def review(batch, *args, **kwargs):
        calls.append('primary')
        return findings(batch)
    def explain(batch, *args, **kwargs):
        calls.append('explanation')
        return decisions(batch)
    monkeypatch.setattr(semantic, 'review', review)
    monkeypatch.setattr(semantic_comments, 'judge_explanations', explain)
    def run():
        return semantic.reviewed_pairs(pairs, len(pairs), ['fixture'], None, sources=sources, receipts=cache)
    cold = run()
    assert calls.count('primary') == calls.count('explanation') == 2
    calls.clear()
    assert run() == cold and not calls
    sources['replay_0.py'] = sources['replay_0.py'].replace('holdout', 'validation set')
    run()
    assert calls == ['explanation']


def test_shifted_batches_and_failed_confirmation_reuse_detection(tmp_path, monkeypatch):
    import subprocess
    from dry_audit import openai_review
    from dry_audit.review_cache import ReviewCache

    subprocess.run(['git', 'init', '-q', tmp_path], check=True)
    cache = ReviewCache(tmp_path, 'semantic', [__file__], 'fixture')
    pairs, _ = examples(16)
    calls = []
    bad_quote = True
    def ask(model, instruction, evidence, **kwargs):
        nonlocal bad_quote
        calls.append((instruction, len(evidence)))
        if instruction == semantic.INSTRUCTION:
            return [dict(id=item['id'], verdict='same', reason='same rule') for item in evidence]
        quote = 'bogus' if bad_quote else 'heldout(data)'
        bad_quote = False
        return [dict(id=item['id'], verdict='same', reason='confirmed', independently_implements_shared_rule=True,
                     left_expression=quote,
                     right_expression='train(data)') for item in evidence]
    monkeypatch.setattr(openai_review, 'ask', ask)
    monkeypatch.setenv('OPENAI_API_KEY', 'offline-fixture')
    def run(selected):
        return semantic.reviewed_pairs(selected, len(selected), None, 'fixture', workers=1, receipts=cache)
    rows = run(pairs[1:])
    assert calls[:2] == [(semantic.INSTRUCTION, 5), (semantic.CONFIRMATION, 5)]
    assert calls[2:7] == [(semantic.CONFIRMATION + semantic.QUOTE_RETRY, 1)] * 5
    calls.clear()
    shifted = run(pairs)
    assert calls == [(semantic.INSTRUCTION, 1), (semantic.CONFIRMATION, 1)]
    assert [r['clusters'] for r in shifted] == pairs
    assert shifted[1:] == rows
    calls.clear()
    assert run(pairs) == shifted and not calls


def test_cached_evidence_tracks_source_changes_but_reports_current_locations(tmp_path, monkeypatch):
    import subprocess
    from copy import deepcopy
    from dry_audit import openai_review
    from dry_audit.review_cache import ReviewCache

    subprocess.run(['git', 'init', '-q', tmp_path], check=True)
    cache = ReviewCache(tmp_path, 'semantic', [__file__], 'fixture')
    pairs, _ = examples(1)
    site = pairs[0][0][0]
    site.update(end_line=2, context='if active: rows = heldout(data)',
                callees=[dict(path='helper.py', line=9, source='def heldout(data): return data[:12]')],
                launchers=[dict(path='run.sh', header=['# Match all evaluation draws.'], invocations=[])])
    calls = []
    def ask(model, instruction, evidence, **kwargs):
        calls.append(instruction)
        row = dict(id=0, verdict='divergent', reason='Different selection policy.')
        if instruction == semantic.CONFIRMATION:
            row.update(independently_implements_shared_rule=True, left_expression='heldout(data)',
                       right_expression='train(data)')
        return [row]
    monkeypatch.setattr(openai_review, 'ask', ask)
    def run(batch):
        return semantic.review(batch, model='fixture', receipts=cache)[0]
    run(pairs)
    site.update(line=15, end_line=15)
    site['callees'][0]['line'] += 5
    calls.clear()
    warm = run(pairs)
    assert not calls and warm['verdict'] == 'divergent'
    assert warm['clusters'][0][0]['line'] == 15
    assert warm['clusters'][0][0]['callees'][0]['line'] == 14
    for field in ('code', 'context', 'callees', 'launchers'):
        edited = deepcopy(pairs)
        target = edited[0][0][0]
        if field == 'callees':
            target[field][0]['source'] += '[::-1]'
        elif field == 'launchers':
            target[field][0]['header'] = ['# Replay training draws.']
        else:
            target[field] += ' if enabled else []'
        calls.clear()
        run(edited)
        assert calls == [semantic.INSTRUCTION, semantic.CONFIRMATION], field


@pytest.mark.parametrize('workers', [1, 2])
def test_pipeline_shares_worker_slots_and_keeps_pair_order(monkeypatch, workers):
    pairs, sources = examples(15)
    slow_started, later_explained = Event(), Event()
    lock = Lock()
    active = peak = 0

    @contextmanager
    def model_call():
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            yield
        finally:
            with lock:
                active -= 1

    def review(batch, command=None, *, model=None, session=None):
        with model_call():
            if workers == 2:
                if batch[0] == pairs[0]:
                    slow_started.set()
                    assert later_explained.wait(5), 'a slow primary blocked completed batches from being explained'
                else:
                    assert slow_started.wait(5), 'the primary reviews did not overlap'
            return findings(batch)

    def explain(batch, command, model, session=None):
        with model_call():
            if all(request['clusters'] != pairs[0] for request in batch):
                later_explained.set()
            return decisions(batch)

    monkeypatch.setattr(semantic, 'review', review)
    monkeypatch.setattr(semantic_comments, 'judge_explanations', explain)
    rows = semantic.reviewed_pairs(pairs, len(pairs), ['mock'], None, workers=workers, sources=sources)
    assert peak == workers
    assert [row['clusters'] for row in rows] == pairs
    assert all(row['explanation_accepted'] for row in rows)
    assert [row['explanation_review'] for row in rows] == [pair[0][0]['path'] for pair in pairs]


@pytest.mark.parametrize('failure_stage', ['primary', 'explanation'])
def test_worker_failure_stops_further_model_calls(monkeypatch, failure_stage):
    pairs, sources = examples(15)
    calls = []

    def enter(stage):
        calls.append(stage)
        if stage == failure_stage:
            raise RuntimeError(f'{stage} judge failed')

    def review(batch, command=None, *, model=None, session=None):
        enter('primary')
        return findings(batch)

    def explain(batch, command, model, session=None):
        enter('explanation')
        return decisions(batch)

    monkeypatch.setattr(semantic, 'review', review)
    monkeypatch.setattr(semantic_comments, 'judge_explanations', explain)
    with pytest.raises(RuntimeError, match=f'{failure_stage} judge failed'):
        semantic.reviewed_pairs(pairs, len(pairs), ['mock'], None, workers=1, sources=sources)
    assert calls[-1] == failure_stage
    assert calls.count(failure_stage) == 1
