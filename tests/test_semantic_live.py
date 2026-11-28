"""Set DRY_AUDIT_LIVE_MODEL to exercise the optional OpenAI judge on invented examples."""
import os

import pytest

from dry_audit.semantic import review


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
