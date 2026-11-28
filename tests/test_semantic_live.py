"""Opt-in live judge tests on fixtures and the historical Qwen replay regression."""
import os
from pathlib import Path

import pytest

from dry_audit.scanner import read_repository
from dry_audit.semantic import candidates, review, reviewed_pairs


@pytest.mark.skipif('DRY_AUDIT_LIVE_MODEL' not in os.environ, reason='explicit live judge test')
def test_live_post_consolidation_and_units():
    cases = [
        ("manifest = dict(review_kind=REVIEW_KINDS[descriptive])",
         "expected_kind = REVIEW_KINDS[descriptive]"),
        ("checksum = s3_checksum(row)", "request = dict(ChecksumSHA256=checksum)"),
        ("total = num_generations * prompts_per_step", "rewards = training_rewards(rows, num_generations)"),
        ("config = GRPOConfig(report_to=['tensorboard'])", "board.logging_dir = str(out / 'tensorboard')"),
    ]
    pairs = [[[dict(path='example.py', scope='run', line=i, code=code)]
              for i, code in enumerate(case, 1)] for case in cases]
    assert [row['verdict'] for row in review(pairs, model=os.environ['DRY_AUDIT_LIVE_MODEL'])] == [
        'independent'] * len(pairs)


@pytest.mark.skipif('DRY_AUDIT_LIVE_MODEL' not in os.environ, reason='explicit live judge test')
def test_live_same_divergent_and_independent_policies():
    cases = [
        ('Convert integer dollar amounts to cents.', 'cents = dollars * 100', 'amount_cents = 100 * dollars', 'same'),
        ('Enforce the same eligibility rule for adult admission.', 'allowed = age >= 18', 'allowed = age > 18',
         'divergent'),
        ('Independent settings for a calendar and an event queue.', 'queue_limit = 12', 'months_in_year = 12',
         'independent'),
        ('Validate the saved launch record.', 'problems = launch_problems(root)',
         'return launch_problems(root)', 'independent'),
        ('Normalize caller-supplied paths for filesystem operations.', 'root = Path(root)',
         'root = Path(root)', 'independent'),
        ('Compute total overhead from the start and end of a job.',
         'before = 2 * ssh_wait + arm_wait', 'after = kill_wait + grace_wait', 'independent'),
        ('Check launch preflight and report launch validation results.',
         "process = subprocess.run(['bash', driver], env={'CHECK_ONLY': '1'})",
         'return refuse(driver_launch(root, remote, deadline, settings))', 'independent'),
        ('Represent successful validation and its exception outcome.',
         'guard = dict(refused=False)', 'guard = dict(refused=True, reason=str(error))', 'independent'),
        ('Score with the generation flag supplied by the row or live sampler.',
         'result = score(raw, truncated=scored_as_cut_off(old))',
         'result = score(raw, truncated=truncated)', 'independent'),
        ('Replay the same held-out evaluation prompts, with whole groups sampled round-robin.',
         'evaluation = stratified_limit(held_out, limit)', 'evaluation = held_out[:limit]', 'divergent'),
    ]
    pairs = [[[dict(path=f'example_{i}.py', line=1, scope='example', purpose=purpose, code=code)]
              for i, code in enumerate((a, b))] for purpose, a, b, _ in cases]
    rows = review(pairs, model=os.environ['DRY_AUDIT_LIVE_MODEL'])
    assert [r['verdict'] for r in sorted(rows, key=lambda r: r['id'])] == [c[3] for c in cases]


@pytest.mark.skipif('DRY_AUDIT_LIVE_MODEL' not in os.environ, reason='explicit live judge test')
def test_live_helper_clock_and_prediction_ownership():
    cases = [
        ('launch_duration', 'worst_minutes = deadline + overhead(root, settings)',
         'ready', 'worst_minutes, hours = launch_duration(root, deadline, settings)', 'independent'),
        ('watch', 'started = time.monotonic()',
         'measure', 'elapsed = time.monotonic() - started', 'independent'),
        ('predict', 'residual = sum((y-intercept-slope*x)**2 for x, y in samples)',
         'predict', 'predictive = error * math.sqrt(1 + 1/len(samples) + (target-xbar)**2/spread)', 'independent'),
        ('launch_duration', 'worst_minutes = deadline + overhead(root, settings)',
         'ready', 'required_minutes = overhead(root, settings) + deadline', 'same'),
    ]
    pairs = [[[dict(path='jobs.py', scope=scope, line=n, code=code)]
              for n, (scope, code) in enumerate(((left, a), (right, b)), 1)]
             for left, a, right, b, _ in cases]
    rows = review(pairs, model=os.environ['DRY_AUDIT_LIVE_MODEL'])
    assert [row['verdict'] for row in rows] == [case[-1] for case in cases], rows


@pytest.mark.skipif(not {'DRY_AUDIT_LIVE_MODEL', 'DRY_AUDIT_REWARDHACK_REPO'} <= os.environ.keys(),
                    reason='requires a live judge and a checkout of rewardhack history')
@pytest.mark.parametrize(('revision', 'divergent'), [
    pytest.param('bf8448628bfb1a11e8bcefff4c74011f1b210ecd', True, id='prefix-bug'),
    pytest.param('7a85d4b41c518792812799ac14c68d369cfab8a8', False, id='stratified-fix'),
])
def test_historical_qwen_replay(revision, divergent):
    sources, _ = read_repository(Path(os.environ['DRY_AUDIT_REWARDHACK_REPO']), revision=revision)
    # Both revisions assign the replay population here. Preserve the normal neighboring pairs and batches.
    pairs = candidates(sources, 'entrypoints/qwen_length_measure.py', 33, 12)
    def is_trainer_comparison(pair):
        return any(site['path'] == 'src/rewardhack/hf_grpo.py' and site['scope'] == 'run'
                   and site['code'].startswith('evaluation = stratified_limit(')
                   for group in pair for site in group)
    assert sum(map(is_trainer_comparison, pairs)) == 1, 'trainer comparison missing or ambiguous'
    rows = reviewed_pairs(pairs, len(pairs), None, os.environ['DRY_AUDIT_LIVE_MODEL'], sources=sources)
    comparison, = [row for row in rows if is_trainer_comparison(row['clusters'])]
    if divergent:
        assert comparison['verdict'] == 'divergent' and not comparison['explanation_accepted'], comparison['reason']
    else:
        assert comparison['verdict'] == 'independent', comparison['reason']
