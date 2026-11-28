"""Review changed staged computations against the complete indexed repository."""
import argparse
from pathlib import Path

from .scanner import head_revision, read_repository
from .review_cache import ReviewCache
from .semantic import DEFAULT_REVIEW_WORKERS, changed_candidates, reviewed_pairs


DEFAULT_MODEL = 'gpt-5.4-mini'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path.cwd())
    parser.add_argument('--neighbors', type=int, default=12)
    parser.add_argument('--workers', type=int, default=DEFAULT_REVIEW_WORKERS, help='maximum concurrent judge requests')
    parser.add_argument('--max-pairs', type=int, default=240,
                        help='maximum candidate pairs reviewed per commit; report omitted pairs')
    parser.add_argument('--include-tests', action='store_true')
    policy = parser.add_mutually_exclusive_group()
    policy.add_argument('--report-only', action='store_true', help='print findings and allow the commit (default)')
    policy.add_argument('--block', nargs='+', choices=['same', 'divergent'], default=[],
                        help='refuse a commit with any of these verdicts')
    judge = parser.add_mutually_exclusive_group()
    judge.add_argument('--openai-model', default=DEFAULT_MODEL)
    judge.add_argument('--judge', nargs=argparse.REMAINDER, help='local judge command, last option')
    # fallback-ok: only an unverifiable quote gets another model call; that quote must pass the same check.
    parser.add_argument('--fallback-openai-model', help='use this model only when a confirmation quote remains invalid')
    args = parser.parse_args(argv)
    if args.judge == [] or min(args.neighbors, args.max_pairs, args.workers) < 1:
        parser.error('--judge needs a command; --neighbors, --max-pairs and --workers must be positive')
    staged, _ = read_repository(args.root, staged=True, include_tests=args.include_tests)
    head = head_revision(args.root)
    before = {} if head is None else read_repository(args.root, revision=head, include_tests=args.include_tests)[0]
    pairs = changed_candidates(before, staged, args.neighbors)
    if not pairs:
        print('Semantic DRY audit: no new candidate pairs.')
        return 0
    if len(pairs) > args.max_pairs:
        print(f'Semantic DRY coverage warning: {len(pairs) - args.max_pairs} of {len(pairs)} candidate pairs '
              f'will go unreviewed (--max-pairs {args.max_pairs}). Increase the limit to review them.')
        pairs = pairs[:args.max_pairs]
    model = args.openai_model if args.judge is None else None
    receipts = None
    if model is not None:
        receipts = ReviewCache(args.root, 'semantic-dry', sorted(Path(__file__).parent.glob('*.py')), model)
    verdicts = reviewed_pairs(pairs, args.max_pairs, args.judge, model, workers=args.workers,
                              sources=staged, receipts=receipts, fallback_model=args.fallback_openai_model)
    findings = [row for row in verdicts if row['verdict'] in ('same', 'divergent')]
    for row in findings:
        sites = ' / '.join(', '.join(f"{s['path']}:{s['line']} ({s['path']}::{s['scope']})" for s in group)
                           for group in row['clusters'])
        status = {True: 'explained ', False: ''}[row['explanation_accepted']]
        print(f"Semantic DRY {status}{row['verdict']} at {sites}\n  {row['reason']}")
        if 'explanation_review' in row:
            print(f"  Explanation review: {row['explanation_review']}")
    unresolved = [row for row in findings if not row['explanation_accepted']]
    print(f'Semantic DRY audit reviewed {len(verdicts)} new candidate pairs. '
          f'{len(unresolved)} unexplained findings; {len(findings)-len(unresolved)} explained.')
    return int(any(row['verdict'] in args.block for row in unresolved))
